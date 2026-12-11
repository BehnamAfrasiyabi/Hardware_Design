"""A planned sheet sent through a bridge that is played by the test, and the saved sheet checked against the plan."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from hwdesign.schematic import draw
from hwdesign.schematic import plan as planning

from .builders import SheetBuilder
from .test_netlist import at, label, power, wire
from .test_schematic_plan import catalog, power_sheet


class PlayedBridge:
    """Takes the requests as the bridge would and writes the sheet they make when it is saved."""

    def __init__(self, plan, lose_wire: bool = False, shift_part: str = ""):
        self.plan = plan
        self.lose_wire = lose_wire
        self.shift_part = shift_part
        self.tools = []
        self.placed = {"rows": [], "symbols": [], "wires": [], "power": [], "labels": [], "ports": [], "no_erc": []}

    def call(self, tool, arguments, timeout):
        self.tools.append(tool)
        if tool == "sch_place_dblib_rows":
            self.placed["rows"] += arguments["rows"]
            return {"rows": [{"key": row["key"], "designator": row["designator"], "placed": True, "database_linked": True} for row in arguments["rows"]]}
        if tool == "sch_place_components":
            self.placed["symbols"] += arguments["placements"]
            return {"placed": len(arguments["placements"])}
        if tool == "sch_place_wires":
            wires = arguments["wires"][1:] if self.lose_wire else arguments["wires"]
            self.placed["wires"] += wires
            return {"placed": len(wires)}
        key = {"sch_place_power_port": "power", "sch_place_net_label": "labels", "sch_place_port": "ports", "sch_place_no_erc": "no_erc"}[tool]
        self.placed[key] += arguments["items"]
        return {}

    def save(self, path):
        sheet = SheetBuilder()
        for row in self.placed["rows"] + self.placed["symbols"]:
            planned = self.plan.parts[row["designator"]]
            shift = 100 if row["designator"] == self.shift_part else 0
            index = sheet.add({"RECORD": 1, "LIBREFERENCE": planned.lib_ref, "CURRENTPARTID": 1, "PARTCOUNT": 2, "UNIQUEID": "UID" + row["designator"],
                               "DESIGNITEMID": row.get("key", planned.lib_ref), "DATABASETABLENAME": row.get("table", ""),
                               "LOCATION.X": row["x"] // 10, "LOCATION.Y": row["y"] // 10})
            sheet.add({"RECORD": 34, "NAME": "Designator", "TEXT": row["designator"]}, index)
            for number, ends in planned.pins().items():
                x, y = ends[0]
                sheet.add({"RECORD": 2, "DESIGNATOR": number, "NAME": number, "OWNERPARTID": 1, "PINLENGTH": 0, "PINCONGLOMERATE": 0,
                           "LOCATION.X": (x + shift) // 10, "LOCATION.Y": y // 10}, index)
            models = sheet.add({"RECORD": 44}, index)
            sheet.add({"RECORD": 45, "MODELNAME": planned.footprint, "MODELTYPE": "PCBLIB", "ISCURRENT": "T"}, models)
        for item in self.placed["wires"]:
            wire(sheet, (item["x1"], item["y1"]), (item["x2"], item["y2"]))
        for item in self.placed["power"]:
            power(sheet, item["text"], item["x"], item["y"])
        for item in self.placed["labels"]:
            label(sheet, item["text"], item["x"], item["y"])
        for item in self.placed["ports"]:
            sheet.add(at({"RECORD": 18, "NAME": item["name"], "WIDTH": item["width"] // 10, "STYLE": 0}, item["x"], item["y"]))
        for item in self.placed["no_erc"]:
            sheet.add(at({"RECORD": 22}, item["x"], item["y"]))
        sheet.write(Path(path))


class DrawTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.path = self.folder / "Power.SchDoc"
        self.sheet = power_sheet(catalog())
        self.sheet.add("TP", "TP", 7000, 7000)                                      # a part that is not bought: a library symbol
        self.sheet.nc("TP1.1")
        self.sheet.nc("TP1.2")

    def test_the_requests_of_a_sheet(self):
        requests = draw.sheet_requests(self.sheet, self.path, "D:/Lib/Parts.DbLib")
        self.assertEqual(requests["rows"][0], {"key": "REG33", "table": "Regulators$", "x": 5000, "y": 6000, "rotation": 0, "designator": "U1"})
        self.assertEqual(requests["symbols"][0]["footprint"], "TP_SMD")
        self.assertEqual(requests["ports"], [{"name": "+3V3", "x": 6300, "y": 6000, "style": "right", "io_type": "output", "width": 600}])
        self.assertIn({"text": "GND", "x": 5300, "y": 5200, "style": "gnd_power", "orientation": 3}, requests["power_ports"])
        self.assertEqual(len(requests["no_erc"]), 2)
        tee = planning.Plan(catalog(), "Tee", "Tee")
        tee.wire((1000, 1000), (3000, 1000))
        tee.wire((2000, 1000), (2000, 2000))                                        # ends in the middle of the first wire
        self.assertEqual(draw.split_segments(tee), [((1000, 1000), (2000, 1000)), ((2000, 1000), (2000, 2000)), ((2000, 1000), (3000, 1000))])

    def test_a_sheet_is_drawn_and_read_back(self):
        bridge = PlayedBridge(self.sheet)
        report = draw.draw_sheet(self.sheet, bridge.call, bridge.save, self.path, "D:/Lib/Parts.DbLib")
        self.assertEqual(bridge.tools, ["sch_place_dblib_rows", "sch_place_components", "sch_place_wires", "sch_place_power_port", "sch_place_port", "sch_place_no_erc"])
        self.assertEqual((report["parts"]["rows"], report["parts"]["symbols"], report["connections"]["wires"]), (2, 1, 6))
        self.assertEqual(draw.check_parts(self.sheet, self.path), [])
        self.assertEqual(draw.check_netlist(self.sheet, self.path), [])

    def test_a_lost_wire_and_a_part_out_of_place_stop_the_drawing(self):
        bridge = PlayedBridge(self.sheet, lose_wire=True)
        with self.assertRaises(draw.DrawError) as failure:
            draw.draw_sheet(self.sheet, bridge.call, bridge.save, self.path)
        self.assertIn("the sheet differs from the plan", str(failure.exception))
        bridge = PlayedBridge(self.sheet, shift_part="R1")
        with self.assertRaises(draw.DrawError) as failure:
            draw.draw_sheet(self.sheet, bridge.call, bridge.save, self.path)
        self.assertIn("pin R1.1: planned (5800, 5800), drawn [(5900, 5800)]", str(failure.exception))
        self.assertNotIn("sch_place_wires", bridge.tools)                           # nothing is wired on parts that are out of place

    def test_a_plan_with_a_problem_is_not_drawn(self):
        self.sheet.expect["GND"].append("U1.3")
        bridge = PlayedBridge(self.sheet)
        with self.assertRaises(draw.DrawError):
            draw.draw_sheet(self.sheet, bridge.call, bridge.save, self.path)
        self.assertEqual(bridge.tools, [])

    def test_the_top_sheet(self):
        top = planning.TopPlan(catalog(), "Top", "Block diagram")
        top.symbol("PWR", "Power", 2000, 5000, 4000, 7000)
        top.symbol("LOAD", "Load.SchDoc", 6000, 5000, 8000, 7000)
        top.entry("PWR", "+3V3", "output", "right", 500)
        top.entry("LOAD", "VDD", "input", "left", 500)
        top.wire("PWR.+3V3", "LOAD.VDD")
        requests = draw.sheet_requests(top, self.folder / "Top.SchDoc")
        self.assertEqual([item["sheet_file_name"] for item in requests["sheet_symbols"]], ["Power.SchDoc", "Load.SchDoc"])
        self.assertEqual(requests["sheet_entries"][0], {"sheet_name": "PWR", "entry_name": "+3V3", "io_type": "output", "side": "right", "distance_from_top": 500})
        self.assertEqual(requests["wires"], [{"x1": 4000, "y1": 6500, "x2": 6000, "y2": 6500}])
        sent = []
        draw.place_connections(requests, lambda tool, arguments, timeout: sent.append(tool) or {"placed": 1})
        self.assertEqual(sent, ["sch_place_sheet_symbol", "sch_place_sheet_entry", "sch_place_wires"])


if __name__ == "__main__":
    unittest.main()
