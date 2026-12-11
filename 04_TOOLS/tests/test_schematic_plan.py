"""Symbols read from a library, a sheet planned as data, the planned sheets joined into one net list."""

from __future__ import annotations

import json
import struct
import tempfile
import unittest
from pathlib import Path

from hwdesign.altium import netlist, schlib
from hwdesign.schematic import plan as planning

from .builders import _properties, build_compound_file


def _record(payload: bytes, kind: int = 0) -> bytes:
    return len(payload).to_bytes(3, "little") + bytes([kind]) + payload


def _pin(designator: str, name: str, x: int, y: int, length: int, orientation: int, part: int = 1, electrical: int = 4, hidden: bool = False, mode: int = 0) -> bytes:
    """A pin as a library stores it (tens of mils)."""
    flags = orientation | (4 if hidden else 0) | 0x20
    payload = struct.pack("<i", 2) + b"\x00" + struct.pack("<h", part) + bytes([mode]) + bytes(4) + b"\x00" + b"\x01" + bytes([electrical, flags])
    payload += struct.pack("<3h", length, x, y) + bytes(4) + bytes([len(name)]) + name.encode("ascii") + bytes([len(designator)]) + designator.encode("ascii") + bytes(3)
    return _record(payload, kind=1)


def write_library(path: Path) -> Path:
    resistor = b"".join([
        _record(_properties({"RECORD": 1, "LibReference": "RES", "ComponentDescription": "Resistor", "PartCount": 2, "DisplayModeCount": 1})),
        _record(_properties({"RECORD": 14, "OwnerPartId": 1, "Location.X": 0, "Location.Y": -4, "Corner.X": 20, "Corner.Y": 4})),
        _pin("1", "A", 0, 0, 10, 2),
        _pin("2", "B ", 20, 0, 10, 0),
        _record(_properties({"RECORD": 34, "Text": "R?", "Name": "Designator"})),
        _record(_properties({"RECORD": 41, "Text": "=Value", "Name": "Comment"})),
        _record(_properties({"RECORD": 45, "ModelName": "0603_R", "ModelType": "PCBLIB"})),
    ])
    gate = b"".join([
        _record(_properties({"RECORD": 1, "LibReference": "GATE/2", "PartCount": 3})),
        _record(_properties({"RECORD": 6, "OwnerPartId": 1, "LocationCount": 3, "X1": 0, "Y1": 0, "X2": 30, "Y2": -20, "X3": 0, "Y3": -40})),
        _record(_properties({"RECORD": 6, "OwnerPartId": 2, "LocationCount": 2, "X1": 0, "Y1": 0, "X2": 90, "Y2": 90})),
        _pin("1", "IN", 0, -20, 20, 2),
        _pin("3", "OUT", 30, -20, 20, 0, electrical=2),
        _pin("4", "IN", 0, -20, 20, 2, part=2),
        _pin("7", "GND", 10, -40, 20, 3, part=0, electrical=7, hidden=True),
        _pin("9", "ALT", 0, -20, 20, 2, mode=1),
        _record(_properties({"RECORD": 2, "Designator": "8", "Name": "TXT", "OwnerPartId": 1, "PinLength": 10, "PinConglomerate": 1, "Location.X": 10, "Location.Y": 0})),
    ])
    streams = {"FileHeader": _properties({"HEADER": "Protel for Windows - Schematic Library Editor Binary File Version 5.0"}), "RES/Data": resistor, "GATE_2/Data": gate}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(build_compound_file(streams))
    return path


class LibraryReaderTests(unittest.TestCase):
    def test_symbols_pins_and_bodies(self):
        folder = Path(tempfile.mkdtemp())
        path = write_library(folder / "Parts.SchLib")
        library = schlib.read_schlib(path)
        self.assertEqual([symbol["lib_ref"] for symbol in library["symbols"]], ["GATE/2", "RES"])
        gate, resistor = library["symbols"]
        self.assertEqual((resistor["designator"], resistor["comment"], resistor["footprints"], resistor["parts"], resistor["body"]),
                         ("R?", "=Value", ["0603_R"], 1, [0, -40, 200, 40]))
        first, second = resistor["pins"]
        self.assertEqual((first["designator"], first["name"], first["x_mil"], first["length_mil"], first["orientation"]), ("1", "A", 0, 100, 2))
        self.assertEqual(second["name"], "B")                                        # trailing blanks of a name are dropped
        self.assertEqual((schlib.pin_end(first), schlib.pin_end(second)), ((-100, 0), (300, 0)))
        self.assertEqual(gate["parts"], 2)
        self.assertEqual(gate["body"], [0, -400, 300, 0])                           # part 1 only: the line of part 2 is not its body
        by_number = {pin["designator"]: pin for pin in gate["pins"]}
        self.assertEqual((by_number["7"]["hidden"], by_number["7"]["part"], by_number["7"]["electrical"]), (True, 0, 7))
        self.assertEqual(by_number["9"]["display_mode"], 1)
        self.assertEqual(schlib.pin_end(by_number["8"]), (100, 100))                # a pin stored as text is read too
        table = schlib.symbol_table([folder])
        self.assertEqual(sorted(table), [("Parts.SchLib", "GATE/2"), ("Parts.SchLib", "RES")])


    def test_the_pins_of_a_symbol_on_the_command_line(self):
        from .test_cli_mcp import run

        folder = Path(tempfile.mkdtemp())
        path = write_library(folder / "Parts.SchLib")
        code, output, _errors = run("lib", "pins", str(path), "res")
        self.assertEqual(code, 0)
        self.assertIn("RES (Parts.SchLib): 1 part(s), body [0, -40, 200, 40] mil, footprints 0603_R", output)
        self.assertIn("(-100, 0)", output)
        code, output, _errors = run("lib", "pins", str(path), "GATE/2", "--json")
        self.assertEqual(json.loads(output)["pins"][0]["end_mil"], [-200, -200])
        code, _output, errors = run("lib", "pins", str(path), "nothing")
        self.assertEqual(code, 2)
        self.assertIn("0 symbols match", errors)


def catalog() -> planning.Catalog:
    def pin(number, name, x, y, length, orientation, part=1):
        return {"designator": number, "name": name, "x_mil": x, "y_mil": y, "length_mil": length, "orientation": orientation, "part": part, "display_mode": 0}

    symbols = {
        ("R.SchLib", "RES"): {"pins": [pin("1", "1", 0, 0, 100, 2), pin("2", "2", 200, 0, 100, 0)], "body": [0, -40, 200, 40]},
        ("IC.SchLib", "REG"): {"pins": [pin("1", "VIN", 0, 0, 200, 2), pin("2", "GND", 300, -400, 200, 3), pin("3", "VOUT", 600, 0, 200, 0),
                                        pin("4", "F\\B", 600, -200, 200, 0), pin("9", "OTHER", 0, 0, 200, 2, part=2)], "body": [0, -400, 600, 100]},
    }
    rows = {
        "RC0603-10K": ("Resistors", {"PartNumber": "RC0603-10K", "Library Path": "D:\\Lib\\SchLib\\R.SchLib", "Library Ref": "RES",
                                     "Footprint Ref": "0603_R", "Footprint Path": "D:\\Lib\\PcbLib\\R.PcbLib"}),
        "REG33": ("Regulators", {"PartNumber": "REG33", "Library Path": "D:\\Lib\\SchLib\\IC.SchLib", "Library Ref": "REG",
                                 "Footprint Ref": "SOT-223", "Footprint Path": "D:\\Lib\\PcbLib\\IC.PcbLib"}),
        "LOST": ("Regulators", {"PartNumber": "LOST", "Library Path": "D:\\Lib\\SchLib\\IC.SchLib", "Library Ref": "NOT DRAWN"}),
    }
    return planning.Catalog(symbols, rows, kinds={"R10K": ("RC0603-10K", None), "REG": ("REG33", "3V3 regulator"), "GONE": ("NOT-A-ROW", None)},
                            symbol_kinds={"TP": ("R.SchLib", "RES", "TP_SMD", "Connector.PcbLib", "TP")})


def power_sheet(parts: planning.Catalog, designators=None) -> planning.Plan:
    sheet = planning.Plan(parts, "Power", "Power supply", designators=designators)
    sheet.add("U", "REG", 5000, 6000)                    # VIN ends at (4800, 6000), GND at (5300, 5400), VOUT at (5800, 6000), FB at (5800, 5800)
    sheet.add_at("R", "R10K", 1, "U1.FB")                # pin 1 of the resistor straight on the feedback pin
    sheet.wire("U1.VIN", (4500, 6000))
    sheet.rail("+12V", (4500, 6000), rise=200)
    sheet.gnd("U1.GND", drop=200)
    sheet.wire("R1.2", (6400, 5800))
    sheet.gnd((6400, 5800), drop=200)
    sheet.wire("U1.VOUT", (6300, 6000))
    sheet.io("+3V3", (6300, 6000), "output", side="right")
    sheet.expect = {"+12V": ["U1.1"], "GND": ["U1.2", "R1.2"], "+3V3": ["U1.3"], "_fb": ["U1.4", "R1.1"]}
    return sheet


class PlanTests(unittest.TestCase):
    def test_kinds_and_pin_ends(self):
        parts = catalog()
        regulator = planning.Part(parts, "U1", "REG", 5000, 6000)
        self.assertEqual((regulator.table, regulator.key, regulator.library, regulator.footprint, regulator.footprint_library, regulator.comment),
                         ("Regulators$", "REG33", "IC.SchLib", "SOT-223", "IC.PcbLib", "3V3 regulator"))
        self.assertEqual((regulator.pin(1), regulator.pin("3"), regulator.pin_by_name("fb")), ((4800, 6000), (5800, 6000), (5800, 5800)))
        self.assertNotIn("9", regulator.pins())                                     # a pin of another part of the symbol
        turned = planning.Part(parts, "R1", "RC0603-10K", 1000, 1000, rotation=90)  # a part number is a kind too
        self.assertEqual((turned.pin(1), turned.pin(2)), ((1000, 900), (1000, 1300)))
        mirrored = planning.Part(parts, "U2", "REG", 0, 0, mirrored=True)
        self.assertEqual(mirrored.pin(1), (200, 0))
        self.assertEqual(planning.Part(parts, "TP1", "TP", 0, 0).footprint, "TP_SMD")
        self.assertEqual(planning.origin_for(parts, "R10K", 2, (3000, 2000)), (2700, 2000))
        for missing in ("GONE", "LOST", "UNHEARD"):
            with self.assertRaises(KeyError):
                parts.resolve(missing)

    def test_a_sheet_that_is_drawn_as_expected_has_no_problem(self):
        sheet = power_sheet(catalog())
        self.assertEqual(sheet.parts["R1"].pin(1), sheet.parts["U1"].pin(4))
        nets, problems = sheet.netlist()
        self.assertEqual(problems, [])
        self.assertEqual(nets["GND"], ["R1.2", "U1.2"])
        self.assertEqual(sheet.check(), [])

    def test_what_a_plan_gets_wrong_is_said(self):
        sheet = power_sheet(catalog())
        sheet.wires.pop()                                                           # the output wire is gone: the port hangs, the pin is open
        problems = " | ".join(sheet.check())
        self.assertIn("io +3V3 at (6300, 6000) touches nothing", problems)
        self.assertIn("net +3V3 is expected and not drawn", problems)
        self.assertIn("pin U1.3 is not connected and has no No-ERC mark", problems)

        sheet = power_sheet(catalog())
        sheet.nc("U1.VOUT")
        sheet.wires.pop()
        sheet.ios.clear()
        del sheet.expect["+3V3"]
        self.assertEqual(sheet.check(), [])                                         # left open on purpose, and marked

        sheet = power_sheet(catalog())
        sheet.wire((4500, 6000), (4500, 5200), (5300, 5200))                        # the supply onto the ground wire
        self.assertTrue(any(problem.startswith("short between ['+12V', 'GND']") for problem in sheet.check()))

        sheet = power_sheet(catalog())
        sheet.wire((7050, 7000), (7050, 7300))
        sheet.wire((7000, 20000), (7000, 20100))
        problems = " | ".join(sheet.check())
        self.assertIn("off the 100 mil grid", problems)
        self.assertIn("outside the usable area of the A3 sheet", problems)
        with self.assertRaises(ValueError):
            sheet.wires.append([(0, 0), (100, 300)])
            sheet.segments()

    def test_designators_follow_the_reading_order(self):
        parts = catalog()
        sheet = planning.Plan(parts, "Sheet", "Order")
        sheet.add("R", "R10K", 6000, 5000)                                          # planned first, stands on the right
        sheet.add("R", "R10K", 2000, 5000)
        sheet.expect = {"_a": ["R1.1"], "_b": ["R2.1"]}
        sheet.block("only", "Block", 1000, 4000, 8000, 6000)
        sheet.note("n", "only", "info", 1200, 5800, ["<R1> is the right one"])
        mapping = sheet.renumber(planning.Designators())
        self.assertEqual(mapping, {"R2": "R1", "R1": "R2"})
        self.assertEqual(sheet.parts["R1"].x, 2000)
        self.assertEqual(sheet.expect, {"_a": ["R2.1"], "_b": ["R1.1"]})
        self.assertEqual(sheet.notes["n"]["lines"], ["R2 is the right one"])


class PlannedProjectTests(unittest.TestCase):
    def setUp(self):
        self.parts = catalog()
        numbers = planning.Designators()
        self.power = power_sheet(self.parts, numbers)
        self.load = planning.Plan(self.parts, "Load", "Load", designators=numbers)
        self.load.add("R", "R10K", 3000, 5000)                                      # R2: ends at (2900, 5000) and (3300, 5000)
        self.load.io("VDD", "R2.1", "input", side="left")
        self.load.gnd("R2.2", drop=200)
        self.load.expect = {"VDD": ["R2.1"], "GND": ["R2.2"]}
        self.top = planning.TopPlan(self.parts, "Top", "Block diagram", designators=numbers)
        self.top.symbol("PWR", "Power.SchDoc", 2000, 5000, 4000, 7000)
        self.top.symbol("LOAD", "Load.SchDoc", 6000, 5000, 8000, 7000)
        self.top.entry("PWR", "+3V3", "output", "right", 500)
        self.top.entry("LOAD", "VDD", "input", "left", 500)
        self.top.wire("PWR.+3V3", "LOAD.VDD")
        self.top.expect = {"_supply": ["PWR.+3V3", "LOAD.VDD"]}

    def test_the_sheets_are_joined_as_altium_joins_them(self):
        plans = [self.top, self.power, self.load]
        self.assertEqual(planning.check_all(plans), {})
        joined = planning.planned_netlist(plans)
        self.assertEqual(joined["scope"], "hierarchical")
        self.assertEqual(joined["nets"]["+3V3"], ["R2.1", "U1.3"])                  # through port, entry, wire, entry, port
        self.assertEqual(joined["aliases"]["+3V3"], ["VDD"])
        self.assertEqual(joined["nets"]["GND"], ["R1.2", "R2.2", "U1.2"])           # ground is one net on every sheet
        self.assertEqual(joined["nets"]["NetR1_1"], ["R1.1", "U1.4"])
        self.assertNotIn("+12V", joined["nets"])                                    # one pin: no net
        self.assertEqual(joined["parts"]["U1"]["footprint"], "SOT-223")
        self.assertEqual(joined["notes"], [])

    def test_the_planned_list_is_compared_like_any_other(self):
        folder = Path(tempfile.mkdtemp())
        path = planning.save_planned([self.top, self.power, self.load], folder / "planned.json")
        loaded = netlist.load(path)
        self.assertEqual((loaded["kind"], sorted(loaded["parts"])), ("list", ["R1", "R2", "U1"]))
        drawn = folder / "drawn.json"
        nets = json.loads(path.read_text(encoding="utf-8"))["nets"]
        nets["VDD"] = nets.pop("+3V3")                                              # the drawing calls the net by its other name ...
        nets["GND"] = [pin for pin in nets["GND"] if pin != "R2.2"]                 # ... and has left a ground pin open
        drawn.write_text(json.dumps({"nets": nets}), encoding="utf-8")
        report = netlist.compare_sources(path, drawn)
        self.assertEqual(report["problems"], ["net GND has other pins; only in list planned: R2.2"])

    def test_a_designator_on_two_sheets_and_a_missing_port(self):
        twice = planning.Plan(self.parts, "Twice", "Twice")
        twice.add("R", "R10K", 3000, 5000)                                          # its own counter: R1 again
        twice.nc("R1.1")
        twice.nc("R1.2")
        found = planning.check_all([self.power, twice])
        self.assertEqual(found, {"Twice": ["R1 is also on sheet Power"]})
        self.top.sheet_symbols["LOAD"]["entries"][0]["name"] = "VCC"
        self.top.expect = {"_supply": ["PWR.+3V3", "LOAD.VCC"]}
        joined = planning.planned_netlist([self.top, self.power, self.load])
        self.assertTrue(any("sheet entry VCC of Load.SchDoc has no port of that name" in note for note in joined["notes"]))
        self.assertTrue(any("port VDD has no sheet entry above it" in note for note in joined["notes"]))


if __name__ == "__main__":
    unittest.main()
