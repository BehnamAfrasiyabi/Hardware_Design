"""Net lists without Altium: one sheet, sheets joined by their scope, a board, and where two net lists differ."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from hwdesign.altium import netlist, pcbgeom

from .builders import SheetBuilder, _text_records, build_compound_file, write_project_file
from .test_cli_mcp import run
from .test_review_brief_flow import _pad_record, add_part, chip, make_board

DIRECTIONS = {"E": (0, (1, 0)), "N": (1, (0, 1)), "W": (2, (-1, 0)), "S": (3, (0, -1))}


def part(sheet: SheetBuilder, designator: str, pins, footprint: str = "0603_R", kind: int = 0) -> int:
    """A part whose pins end at given points: ``pins`` = [(number, x, y, direction the pin points to)], in mil."""
    index = sheet.add({"RECORD": 1, "LIBREFERENCE": "PART", "CURRENTPARTID": 1, "PARTCOUNT": 2, "UNIQUEID": "UID" + designator,
                       "LOCATION.X": 0, "LOCATION.Y": 0, "COMPONENTKIND": kind})
    sheet.add({"RECORD": 34, "NAME": "Designator", "TEXT": designator}, index)
    for number, x, y, direction in pins:
        code, (dx, dy) = DIRECTIONS[direction]
        length = 100
        sheet.add({"RECORD": 2, "DESIGNATOR": number, "NAME": number, "ELECTRICAL": 4, "OWNERPARTID": 1, "PINLENGTH": length // 10,
                   "PINCONGLOMERATE": code, "LOCATION.X": (x - dx * length) // 10, "LOCATION.Y": (y - dy * length) // 10}, index)
    if footprint:
        models = sheet.add({"RECORD": 44}, index)
        sheet.add({"RECORD": 45, "MODELNAME": footprint, "MODELTYPE": "PCBLIB", "ISCURRENT": "T"}, models)
    return index


def wire(sheet: SheetBuilder, *points) -> None:
    record = {"RECORD": 27, "LOCATIONCOUNT": len(points)}
    for number, (x, y) in enumerate(points, start=1):
        record[f"X{number}"] = x // 10
        record[f"Y{number}"] = y // 10
    sheet.add(record)


def at(record: dict, x: int, y: int) -> dict:
    return {**record, "LOCATION.X": x // 10, "LOCATION.Y": y // 10}


def label(sheet, name, x, y):
    sheet.add(at({"RECORD": 25, "TEXT": name}, x, y))


def power(sheet, name, x, y):
    sheet.add(at({"RECORD": 17, "TEXT": name, "STYLE": 4}, x, y))


def port(sheet, name, x, y, width=500):
    sheet.add(at({"RECORD": 18, "NAME": name, "IOTYPE": 3, "WIDTH": width // 10, "STYLE": 0}, x, y))


def symbol(sheet, file_name, x, y, entries, width=1000, height=1000):
    """A sheet symbol with its top left corner at (x, y); ``entries`` = [(name, side 0 left / 1 right, hundreds of mil from the top)]."""
    index = sheet.add(at({"RECORD": 15, "XSIZE": width // 10, "YSIZE": height // 10}, x, y))
    sheet.add({"RECORD": 33, "TEXT": file_name}, index)
    for name, side, distance in entries:
        sheet.add({"RECORD": 16, "NAME": name, "SIDE": side, "DISTANCEFROMTOP": distance}, index)


def one_sheet(folder: Path) -> Path:
    """R1.2 - wire - R2.1 with a label; a T branch to C1.1; ground by a port on a pin and by a wire; a crossing wire."""
    sheet = SheetBuilder()
    part(sheet, "R1", [("1", 1000, 2000, "W"), ("2", 1400, 2000, "E")])
    part(sheet, "R2", [("1", 3000, 2000, "W"), ("2", 3400, 2000, "E")])
    part(sheet, "C1", [("1", 2000, 1500, "N"), ("2", 2000, 1100, "S")], footprint="0603_C")
    part(sheet, "R3", [("1", 2500, 2500, "N"), ("2", 2500, 1200, "S")])           # its wire crosses SIG without a junction
    part(sheet, "TP1", [("1", 5000, 5000, "E")], footprint="TP")                  # alone
    wire(sheet, (1400, 2000), (3000, 2000))
    wire(sheet, (2000, 2000), (2000, 1500))                                       # ends on the first wire: a T
    wire(sheet, (2500, 2500), (2500, 1200))                                       # crosses it
    wire(sheet, (2000, 1100), (2000, 900))
    label(sheet, "SIG", 1600, 2000)
    label(sheet, "NOWHERE", 6000, 6000)
    power(sheet, "GND", 2000, 900)
    power(sheet, "GND", 3400, 2000)                                               # straight on the pin
    power(sheet, "+5V", 1000, 2000)
    return sheet.write(folder / "One.SchDoc")


def hierarchy(folder: Path, top: bool = True, names=("OUT", "IN")) -> list:
    """Two sheets joined through a top sheet: A drives through its port, B receives; both have a local label LOCAL."""
    first = SheetBuilder()
    part(first, "R1", [("1", 1000, 1000, "W"), ("2", 1400, 1000, "E")])
    part(first, "R5", [("1", 1000, 3000, "W"), ("2", 1400, 3000, "E")])
    wire(first, (1400, 1000), (2000, 1000))
    port(first, names[0], 2000, 1000)
    power(first, "+3V3", 1000, 1000)
    wire(first, (1400, 3000), (1800, 3000))
    label(first, "LOCAL", 1500, 3000)
    power(first, "GND", 1000, 3000)
    first.write(folder / "A.SchDoc")

    second = SheetBuilder()
    part(second, "R2", [("1", 1000, 1000, "W"), ("2", 1400, 1000, "E")])
    part(second, "R6", [("1", 1000, 3000, "W"), ("2", 1400, 3000, "E")])
    port(second, names[1], 500, 1000)                                             # its right end is on the pin
    power(second, "GND", 1400, 1000)
    wire(second, (1400, 3000), (1800, 3000))
    label(second, "LOCAL", 1500, 3000)
    power(second, "+3V3", 1000, 3000)
    second.write(folder / "B.SchDoc")
    sheets = [folder / "A.SchDoc", folder / "B.SchDoc"]
    if top:
        block = SheetBuilder()
        symbol(block, "A.SchDoc", 1000, 3000, [(names[0], 1, 5)])                 # entry at (2000, 2500)
        symbol(block, "B", 3000, 3000, [(names[1], 0, 5)])                        # named without .SchDoc; entry at (3000, 2500)
        wire(block, (2000, 2500), (3000, 2500))
        block.write(folder / "Top.SchDoc")
        sheets.insert(0, folder / "Top.SchDoc")
    return sheets


def write_board(path: Path, parts: dict) -> Path:
    """``parts``: {designator: (footprint, {pad: net})}."""
    nets = sorted({net for _footprint, pads in parts.values() for net in pads.values() if net})
    components, pads = [], b""
    for index, (designator, (footprint, pad_nets)) in enumerate(parts.items()):
        components.append({"SOURCEDESIGNATOR": designator, "PATTERN": footprint, "X": f"{1500 + 200 * index}mil", "Y": "1500mil", "LAYER": "TOP",
                           "ROTATION": "0", "HEIGHT": "20mil", "NAMEON": "TRUE"})
        for number, (pad, net) in enumerate(pad_nets.items()):
            pads += _pad_record(pad, 1, nets.index(net) if net else 0xFFFF, index, 40.0 + 5 * index, 40.0 + 2 * number, (0.9, 1.0), 0.0, 0.0)
    board_record = {"ORIGINX": "1000mil", "ORIGINY": "1000mil"}
    for corner, (x, y) in enumerate([(1000, 1000), (5000, 1000), (5000, 4000), (1000, 4000)]):
        board_record.update({f"VX{corner}": f"{x}mil", f"VY{corner}": f"{y}mil", f"KIND{corner}": "0"})
    streams = {
        "Board6/Data": _text_records([board_record]),
        "Nets6/Data": _text_records([{"NAME": net} for net in nets]),
        "Components6/Data": _text_records(components),
        "Pads6/Data": pads,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(build_compound_file(streams))
    return path


class SheetNetlistTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())

    def test_wires_labels_power_ports_and_junctions(self):
        result = netlist.sheet_netlist(one_sheet(self.folder))
        nets = {name: sorted(f"{designator}.{pin}" for designator, pin, _name in pins) for name, pins in result["nets"].items()}
        self.assertEqual(nets["SIG"], ["C1.1", "R1.2", "R2.1"])                    # the T joins, the crossing does not
        self.assertEqual(nets["GND"], ["C1.2", "R2.2"])
        self.assertNotIn("R3.1", nets["SIG"])
        self.assertEqual(result["pin_net"][("R1", "1")], "+5V")
        self.assertEqual([pin["designator"] for pin in result["unconnected_pins"]], ["TP1"])
        self.assertEqual([entry["text"] for entry in result["floating_labels"]], ["NOWHERE"])

    def test_a_junction_joins_crossing_wires(self):
        sheet = SheetBuilder()
        part(sheet, "R1", [("1", 1000, 2000, "W"), ("2", 1400, 2000, "E")])
        part(sheet, "R3", [("1", 2500, 2500, "N"), ("2", 2500, 1200, "S")])
        wire(sheet, (1400, 2000), (3000, 2000))
        wire(sheet, (2500, 2500), (2500, 1200))
        path = sheet.write(self.folder / "Crossing.SchDoc")
        self.assertEqual(netlist.join_sheets([path])["nets"], {"NetR3_1": ["R3.1", "R3.2"]})
        sheet.add(at({"RECORD": 29}, 2500, 2000))
        path = sheet.write(self.folder / "Junction.SchDoc")
        self.assertEqual(netlist.join_sheets([path])["nets"], {"NetR1_2": ["R1.2", "R3.1", "R3.2"]})

    def test_a_hierarchy_joins_through_entries_and_keeps_labels_local(self):
        joined = netlist.join_sheets(hierarchy(self.folder))
        self.assertEqual(joined["scope"], "hierarchical")
        self.assertEqual(joined["nets"]["IN"], ["R1.2", "R2.1"])                   # port OUT of A is entry OUT, wired to entry IN, port IN of B
        self.assertEqual(joined["aliases"]["IN"], ["OUT"])
        self.assertEqual(joined["nets"]["+3V3"], ["R1.1", "R6.1"])                 # power ports are one net everywhere
        self.assertEqual(joined["nets"]["GND"], ["R2.2", "R5.1"])
        self.assertNotIn("LOCAL", joined["nets"])                                  # one pin on each sheet: two local nets of one pin
        self.assertEqual(joined["notes"], [])

    def test_the_scope_decides_what_one_name_joins(self):
        sheets = hierarchy(self.folder, top=False, names=("LINK", "LINK"))
        flat = netlist.join_sheets(sheets)
        self.assertEqual(flat["scope"], "flat")                                    # ports and no sheet entry
        self.assertEqual(flat["nets"]["LINK"], ["R1.2", "R2.1"])
        self.assertNotIn("LOCAL", flat["nets"])
        self.assertEqual(netlist.join_sheets(sheets, scope="global")["nets"]["LOCAL"], ["R5.2", "R6.2"])
        strict = netlist.join_sheets(sheets, scope="strict")
        self.assertNotIn("+3V3", strict["nets"])                                   # power ports local: one pin each
        self.assertTrue(any("no sheet entry above" in note for note in strict["notes"]))
        with self.assertRaises(ValueError):
            netlist.join_sheets(sheets, scope="everything")

    def test_what_is_not_resolved_is_said(self):
        sheet = SheetBuilder()
        part(sheet, "R1", [("1", 1000, 2000, "W"), ("2", 1400, 2000, "E")])
        sheet.add({"RECORD": 215})
        path = sheet.write(self.folder / "Harness.SchDoc")
        self.assertTrue(any(note.startswith("NOT RESOLVED: signal harnesses") for note in netlist.join_sheets([path])["notes"]))


class CompareTests(unittest.TestCase):
    def test_each_kind_of_difference(self):
        first = {"A": ["R1.1", "R2.1"], "B": ["R3.1", "R4.1"], "C": ["R5.1", "R6.1", "R7.1"], "D": ["R8.1", "R9.1"], "E": ["R10.1", "R11.1"],
                 "NetR12_1": ["R12.1", "R13.1"], "G": ["R14.1", "R15.1"], "H": ["R16.1", "R17.1"]}
        second = {"A": ["R1.1", "R2.1"], "B": ["R3.1", "R4.1", "C9.1"], "C1": ["R5.1", "R6.1"], "C2": ["R7.1", "C8.1"],
                  "DE": ["R8.1", "R9.1", "R10.1", "R11.1"], "NetR13_1": ["R12.1", "R13.1"], "G2": ["R14.1", "R15.1"], "X": ["Q1.1", "Q2.1"]}
        found = {record["kind"]: record for record in netlist.differences(first, second)}
        self.assertEqual(sorted(found), ["extra", "merged", "missing", "name", "pins", "split"])
        self.assertEqual(found["pins"]["only_second"], ["C9.1"])
        self.assertEqual(found["split"]["second"], ["C1", "C2"])
        self.assertEqual(found["merged"]["first"], ["D", "E"])
        self.assertEqual(found["missing"]["first"], ["H"])
        self.assertEqual(found["extra"]["second"], ["X"])
        self.assertEqual((found["name"]["first"], found["name"]["second"]), (["G"], ["G2"]))    # generated names are no difference
        sentences = netlist.compare(first, second, "the sheets", "the board")
        self.assertEqual(len(sentences), 6)
        self.assertIn("net B has other pins; only in the board: C9.1", sentences)
        self.assertIn("nets D, E of the sheets are one net DE in the board (D: R8.1, R9.1; E: R10.1, R11.1)", sentences)

    def test_pins_that_changed_places_are_named(self):
        first = {"SDA": ["U1.1", "P4.3", "R1.1"], "SCL": ["U1.2", "P4.4", "R2.1"]}
        second = {"SDA": ["U1.1", "P4.4", "R1.1"], "SCL": ["U1.2", "P4.3", "R2.1"]}      # two pins of the connector exchanged
        (record,) = netlist.differences(first, second)
        self.assertEqual(record["kind"], "mixed")
        self.assertEqual(record["moved"], [("P4.4", "SCL", "SDA"), ("P4.3", "SDA", "SCL")])
        (sentence,) = netlist.compare(first, second, "the plan", "the sheets")
        self.assertIn("P4.4 is on SCL in the plan and on SDA in the sheets", sentence)


    def test_names_aliases_and_single_pins(self):
        first = {"OUT": ["R1.2", "R2.1"], "LONELY": ["TP1.1"]}
        second = {"IN": [("R1", "2"), ("R2", "1")]}                                 # pins as pairs are read too
        self.assertEqual(len(netlist.compare(first, second)), 1)
        self.assertEqual(netlist.compare(first, second, names=False), [])
        self.assertEqual(netlist.compare(first, second, aliases={"OUT": ["IN"]}), [])
        self.assertEqual(netlist.compare(first, {"OUT": ["R1.2", "R2.1"], "LONELY": ["TP1.1"]}), [])
        self.assertEqual(netlist.compare(first, {"OUT": ["R1.2", "R2.1"]}), [])     # a net of one pin is no net

    def test_parts(self):
        sheets = {"R1": {"footprint": "0603_R", "count": 1}, "R2": {"footprint": "0603_r", "count": 1}, "R3": {"footprint": "0603_R", "count": 2},
                  "U1": {"footprint": "SOT-23", "count": 1}, "BT1": {"footprint": "", "count": 1}, "J1": {"footprint": "USB-C", "count": 1}}
        board = {"R1": {"footprint": "0603_R"}, "R2": {"footprint": "0603_R"}, "R3": {"footprint": "0603_R"}, "U1": {"footprint": "SOT-23-5"},
                 "FID1": {"footprint": "FID"}}
        result = netlist.compare_parts(sheets, board)
        self.assertEqual(len(result["problems"]), 4)
        text = " | ".join(result["problems"])
        for expected in ("R3 is used 2 times", "U1: footprint SOT-23 in the sheets, SOT-23-5 on the board", "BT1 has no footprint in the sheets and is not on the board",
                         "J1 (USB-C) of the sheets is not on the board"):
            self.assertIn(expected, text)
        self.assertEqual(result["notes"], ["only on the board (1): FID1"])

    def test_the_board_gives_its_nets(self):
        board = make_board()
        chip(board, "R1", 10, 10, "A", "B")
        chip(board, "R2", 14, 10, "B", "")
        add_part(board, "FID1", 3, 3, [("1", "", 0, 0, 1.0, 1.0, 0)], footprint="FID")
        self.assertEqual(netlist.board_netlist(board), {"A": ["R1.1"], "B": ["R1.2", "R2.1"]})
        self.assertEqual(netlist.board_parts(board)["FID1"], {"footprint": "FID", "pads": 1})


class SourcesAndCommandLineTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        hierarchy(self.folder / "Sheets")
        self.board_parts = {
            "R1": ("0603_R", {"1": "+3V3", "2": "OUT"}), "R2": ("0603_R", {"1": "OUT", "2": "GND"}),
            "R5": ("0603_R", {"1": "GND", "2": ""}), "R6": ("0603_R", {"1": "+3V3", "2": ""}), "FID1": ("FID", {"1": ""}),
        }
        write_board(self.folder / "Layout" / "Board.PcbDoc", self.board_parts)
        self.project = write_project_file(self.folder / "Demo.PrjPcb", ["Sheets\\Top.SchDoc", "Sheets\\A.SchDoc", "Sheets\\B.SchDoc", "Layout\\Board.PcbDoc"])

    def test_a_project_alone_is_compared_with_its_board(self):
        report = netlist.compare_sources(self.project)
        self.assertEqual(report["problems"], [])                                    # the board calls the net OUT: one of its names
        self.assertEqual((report["first"]["nets"], report["first"]["parts"], report["second"]["parts"]), (3, 4, 5))
        self.assertEqual(report["notes"], ["only on board Board (1): FID1"])
        self.assertEqual(pcbgeom.read_board(self.folder / "Layout" / "Board.PcbDoc").warnings, [])

    def test_a_changed_board_is_reported(self):
        parts = dict(self.board_parts)
        parts["R2"] = ("0805_R", {"1": "OTHER", "2": "GND"})
        del parts["R6"]
        board = write_board(self.folder / "Layout" / "Changed.PcbDoc", parts)
        report = netlist.compare_sources(self.project, board)
        text = " | ".join(report["problems"])
        self.assertIn("R2: footprint 0603_R in the sheets of Demo, 0805_R on board Changed", text)
        self.assertIn("R6 (0603_R) of the sheets of Demo is not on board Changed", text)
        self.assertIn("net IN of the sheets of Demo is 2 nets in board Changed (OTHER: R2.1; OUT: R1.2)", text)
        self.assertIn("net +3V3 has other pins; only in the sheets of Demo: R6.1", text)
        code, output, _errors = run("netlist", "compare", str(self.project), str(board))
        self.assertEqual(code, 3)
        self.assertIn("difference(s):", output)

    def test_the_command_line(self):
        code, output, _errors = run("netlist", "compare", str(self.project))
        self.assertEqual(code, 0)
        self.assertIn("no difference in nets, pins, parts and footprints", output)
        code, output, _errors = run("netlist", "show", str(self.project))
        self.assertEqual(code, 0)
        self.assertIn("IN (also OUT): R1.2 R2.1", output)
        self.assertIn("scope hierarchical", output)
        code, output, _errors = run("netlist", "show", str(self.folder / "Layout" / "Board.PcbDoc"), "--part", "R1")
        self.assertEqual((code, output.split()[-4:]), (0, ["1", "+3V3", "2", "OUT"]))
        code, output, _errors = run("netlist", "show", str(self.project), "--net", "GND", "--json")
        self.assertEqual(json.loads(output)["nets"], {"GND": ["R2.2", "R5.1"]})
        code, _output, errors = run("netlist", "show", str(self.project), "--net", "NOPE")
        self.assertEqual(code, 2)
        self.assertIn("no such net", errors)

    def test_the_mcp_tools(self):
        from hwdesign import mcp_server

        result = mcp_server.call_tool("netlist_compare", {"first": str(self.project)}, self.folder / "workspace")
        self.assertFalse(result["isError"])
        self.assertIn("no difference in nets", result["content"][0]["text"])
        shown = mcp_server.call_tool("netlist_show", {"source": str(self.project), "part": "R2"}, self.folder / "workspace")
        self.assertIn("IN", shown["content"][0]["text"])
        self.assertTrue(mcp_server.call_tool("netlist_compare", {}, self.folder / "workspace")["isError"])


    def test_a_planned_list_is_a_source(self):
        planned = self.folder / "planned.json"
        planned.write_text(json.dumps({"nets": {"LINK": ["R1.2", "R2.1"], "+3V3": ["R1.1", "R6.1"], "GND": ["R2.2", "R5.1", "R9.1"]}}), encoding="utf-8")
        code, output, _errors = run("netlist", "compare", str(planned), str(self.project))
        self.assertEqual(code, 3)
        self.assertIn("net LINK of list planned is called IN in the sheets of Demo", output)
        self.assertIn("net GND has other pins; only in list planned: R9.1", output)
        code, output, _errors = run("netlist", "compare", str(planned), str(self.project), "--ignore-names")
        self.assertNotIn("is called", output)
        code, _output, errors = run("netlist", "compare", str(planned))
        self.assertEqual(code, 2)
        self.assertIn("give two sources", errors)


if __name__ == "__main__":
    unittest.main()
