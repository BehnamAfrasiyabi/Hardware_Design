"""The file readers: compound file, schematic, board, project and DbLib."""

import tempfile
import unittest
from pathlib import Path

from hwdesign.altium import read_dblib, read_pcbdoc, read_prjpcb, read_schdoc
from hwdesign.altium.records import dimension_to_mm, parse_properties, sch_coordinate_mil
from hwdesign.cfb import CompoundFile, CompoundFileError

from .builders import BoardBuilder, SheetBuilder, build_compound_file, make_project


class CompoundFileTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())

    def _write(self, streams):
        path = self.folder / "container.bin"
        path.write_bytes(build_compound_file(streams))
        return path

    def test_small_and_large_streams_round_trip(self):
        small = b"small stream kept in the mini stream"
        large = bytes(range(256)) * 40  # 10 240 bytes: stored in regular sectors
        exact = b"x" * 4096  # exactly at the cutoff: regular sectors
        compound = CompoundFile(self._write({"Small": small, "Large": large, "Exact": exact, "Empty": b""}))
        self.assertEqual(compound.read("Small"), small)
        self.assertEqual(compound.read("Large"), large)
        self.assertEqual(compound.read("Exact"), exact)
        self.assertEqual(compound.read("Empty"), b"")
        self.assertEqual(compound.names(), ["Empty", "Exact", "Large", "Small"])

    def test_streams_inside_storages_are_addressed_by_path(self):
        compound = CompoundFile(self._write({"Board6/Data": b"board", "Nets6/Data": b"nets" * 2000, "FileHeader": b"header"}))
        self.assertEqual(compound.read("Board6/Data"), b"board")
        self.assertEqual(compound.read("Nets6/Data"), b"nets" * 2000)
        self.assertTrue(compound.exists("FileHeader"))
        self.assertFalse(compound.exists("Vias6/Data"))
        self.assertEqual(compound.read_or_empty("Vias6/Data"), b"")
        self.assertEqual(sorted(compound.storages), ["Board6", "Nets6"])

    def test_many_streams_need_several_fat_sectors(self):
        streams = {f"S{index}": bytes([index % 251]) * (5000 + index) for index in range(40)}
        compound = CompoundFile(self._write(streams))
        for name, data in streams.items():
            self.assertEqual(compound.read(name), data)

    def test_a_file_that_is_not_a_compound_file_is_refused(self):
        path = self.folder / "text.SchDoc"
        path.write_bytes(b"this is plain text, not an OLE container" * 20)
        with self.assertRaises(CompoundFileError):
            CompoundFile(path)

    def test_missing_stream_names_the_stream(self):
        compound = CompoundFile(self._write({"FileHeader": b"x"}))
        with self.assertRaises(KeyError) as raised:
            compound.read("Nope")
        self.assertIn("Nope", str(raised.exception))


class RecordTests(unittest.TestCase):
    def test_keys_are_upper_cased_and_utf8_variant_wins(self):
        record = parse_properties("|Record=4|Text=caf?|%UTF8%Text=café|".encode("utf-8") + b"\x00")
        self.assertEqual(record["RECORD"], "4")
        self.assertEqual(record["TEXT"], "café")

    def test_dimensions(self):
        self.assertEqual(dimension_to_mm("10mil"), 0.254)
        self.assertEqual(dimension_to_mm("0.5mm"), 0.5)
        self.assertEqual(dimension_to_mm("19.685mil"), 0.5)
        self.assertIsNone(dimension_to_mm("Relief"))
        self.assertIsNone(dimension_to_mm(None))

    def test_schematic_coordinates_are_in_units_of_ten_mil_with_fraction(self):
        self.assertEqual(sch_coordinate_mil({"LOCATION.X": "178"}, "LOCATION.X"), 1780.0)
        self.assertEqual(sch_coordinate_mil({"LOCATION.X": "10", "LOCATION.X_FRAC": "50000"}, "LOCATION.X"), 105.0)


class SchematicTests(unittest.TestCase):
    def setUp(self):
        folder = Path(tempfile.mkdtemp())
        sheet = SheetBuilder(size_style=1, snap_grid=10, template="A3_Temp.SchDot")
        sheet.title(Title="Power supply", Revision="*")
        sheet.component(
            "R6", "Resistor SMD", "Resistor.SchLib", "=Value+Tolerance",
            {"Value": "10K", "Tolerance": "[1%]", "Package": "0805"}, "0805_R", pins=[("1", "A"), ("2", "B")],
        )
        sheet.component("U4", "TPS5430", "Regulator.SchLib", "TPS5430DDA", {"Package": "HSOP8"}, "HSOP8", pins=[("7", "VIN"), ("8", "PH")])
        sheet.power_port("GND", 4, 3)
        sheet.power_port("+3.3V", 2, 1)
        sheet.net_label("SPI0_MISO")
        sheet.port("USB", harness="USB")
        sheet.sheet_symbol("U_Power", "Power.SchDoc", entries=["EN"])
        sheet.wire(5)
        self.sheet = read_schdoc(sheet.write(folder / "Demo_Power.SchDoc"))

    def test_sheet_settings(self):
        settings = self.sheet["sheet"]
        self.assertEqual(settings["size"], "A3")
        self.assertEqual(settings["snap_grid_mil"], 100.0)
        self.assertEqual(settings["visible_grid_mil"], 100.0)
        self.assertEqual(settings["template"], "A3_Temp.SchDot")
        self.assertEqual(settings["system_font"], {"name": "Arial", "size": 10})
        self.assertEqual(settings["orientation"], "landscape")

    def test_component_fields_parameters_and_models(self):
        resistor = next(component for component in self.sheet["components"] if component["designator"] == "R6")
        self.assertEqual(resistor["lib_ref"], "Resistor SMD")
        self.assertEqual(resistor["library"], "Resistor.SchLib")
        self.assertEqual(resistor["library_kind"], "schlib")
        self.assertEqual(resistor["comment"], "=Value+Tolerance")
        self.assertEqual(resistor["comment_text"], "10K[1%]")
        self.assertEqual(resistor["parameters"], {"Value": "10K", "Tolerance": "[1%]", "Package": "0805"})
        self.assertEqual(resistor["footprint"], "0805_R")
        self.assertEqual([(pin["number"], pin["name"]) for pin in resistor["pins"]], [("1", "A"), ("2", "B")])

    def test_power_ports_labels_ports_and_symbols(self):
        self.assertEqual(
            [(port["net"], port["style"], port["rotation"]) for port in self.sheet["power_ports"]],
            [("GND", "power_ground", 270), ("+3.3V", "bar", 90)],
        )
        self.assertEqual([label["text"] for label in self.sheet["net_labels"]], ["SPI0_MISO"])
        self.assertEqual(self.sheet["ports"][0]["harness"], "USB")
        symbol = self.sheet["sheet_symbols"][0]
        self.assertEqual((symbol["designator"], symbol["file"], symbol["entries"][0]["name"]), ("U_Power", "Power.SchDoc", "EN"))

    def test_title_parameters_are_sheet_level_only(self):
        self.assertEqual(self.sheet["title_parameters"], {"Title": "Power supply", "Revision": "*"})

    def test_counts_and_styles(self):
        self.assertEqual(self.sheet["counts"]["wires"], 5)
        self.assertEqual(self.sheet["counts"]["components"], 2)
        self.assertEqual(self.sheet["wire_styles"], [{"color": "#000080", "line_width": 1, "count": 5}])
        self.assertEqual(self.sheet["font_usage"]["net_label"], {"Times New Roman 10": 1})
        self.assertEqual(self.sheet["color_usage"]["net_label"], {"#800000": 1})


class BoardTests(unittest.TestCase):
    def setUp(self):
        folder = Path(tempfile.mkdtemp())
        board = BoardBuilder(width_mm=50, height_mm=30)
        board.two_layer_stack()
        board.rule("Clearance", GAP="10mil")
        board.rule("Width", MINLIMIT="10mil", PREFEREDWIDTH="19.685mil", MAXLIMIT="196.8504mil")
        resistor = board.component("R1", "0805_R", 10, 5, rotation=90.0, lib_ref="Resistor SMD")
        chip = board.component("U1", "SOIC-8", 20, 5, layer="BOTTOM")
        board.pad(resistor, "1", "+5V")
        board.pad(resistor, "2", "SIG")
        board.pad(chip, "1", "SIG")
        board.pad(chip, "4", "GND", hole_mm=1.0)
        board.pad(chip, "8", "")
        board.track("SIG", 0.5, 10)
        board.track("SIG", 0.5, 30)
        board.track("+5V", 1.0, 20, layer=32)
        board.track("", 0.2, 500, layer=33)
        board.track("GND", 0.3, 500, component=chip)
        board.track("GND", 0.3, 500, polygon=0)
        board.track("GND", 0.3, 500, keepout=True)
        board.via("GND", 0.9, 0.5)
        board.via("GND", 0.9, 0.5, tented=True)
        board.via("+5V", 0.6, 0.3)
        board.polygon("GND", "TOP")
        board.text("REV A", height_mm=1.5)
        self.board = read_pcbdoc(board.write(folder / "Demo.PcbDoc"))

    def test_outline_and_stackup(self):
        self.assertEqual((self.board["board"]["width_mm"], self.board["board"]["height_mm"]), (50.0, 30.0))
        stack = self.board["stackup"]
        self.assertEqual(stack["copper_layers"], 2)
        self.assertAlmostEqual(stack["thickness_mm"], 1.599, places=2)
        self.assertEqual([layer["type"] for layer in stack["layers"]], ["overlay", "solder_mask", "copper", "dielectric", "copper", "solder_mask", "overlay"])
        self.assertEqual(stack["layers"][3]["material"], "FR-4")

    def test_components(self):
        resistor, chip = self.board["components"]
        self.assertEqual((resistor["designator"], resistor["footprint"], resistor["rotation"], resistor["layer"]), ("R1", "0805_R", 90.0, "top"))
        self.assertEqual((resistor["x_mm"], resistor["y_mm"]), (10.0, 5.0))
        self.assertEqual((chip["layer"], chip["unique_id"], chip["mount"]), ("bottom", "UIDU1", "smd"))
        self.assertEqual(chip["pad_count"], 3)

    def test_only_routed_copper_is_counted_as_tracks(self):
        tracks = self.board["tracks"]
        self.assertEqual(tracks["primitive_count"], 7)
        self.assertEqual(tracks["routed_count"], 3)
        self.assertEqual(tracks["by_width"], [
            {"width_mm": 0.5, "count": 2, "length_mm": 40.0},
            {"width_mm": 1.0, "count": 1, "length_mm": 20.0},
        ])
        self.assertEqual(tracks["by_net"], {"SIG": {"0.5": 40.0}, "+5V": {"1": 20.0}})
        self.assertEqual(set(tracks["by_layer"]), {"Top Layer", "Bottom Layer"})

    def test_vias(self):
        vias = self.board["vias"]
        self.assertEqual(vias["count"], 3)
        self.assertEqual((vias["sizes"][0]["diameter_mm"], vias["sizes"][0]["hole_mm"], vias["sizes"][0]["count"]), (0.9, 0.5, 2))
        self.assertEqual((vias["sizes"][0]["from_layer"], vias["sizes"][0]["to_layer"]), ("Top Layer", "Bottom Layer"))
        self.assertEqual((vias["tented_top"], vias["tented_bottom"]), (1, 1))

    def test_netlist_comes_from_pads(self):
        self.assertEqual(self.board["netlist"], {"+5V": ["R1.1"], "SIG": ["R1.2", "U1.1"], "GND": ["U1.4"]})
        pads = self.board["pads"]
        self.assertEqual((pads["count"], pads["smd"], pads["through_hole"], pads["unconnected"]), (5, 4, 1, 1))
        self.assertEqual(pads["drills"], [{"hole_mm": 1.0, "count": 1}])

    def test_rules_polygons_and_text(self):
        clearance = next(rule for rule in self.board["rules"] if rule["kind"] == "Clearance")
        self.assertEqual((clearance["scope1"], clearance["enabled"], clearance["values"]["GAP"]), ("All", True, "10mil"))
        polygon = self.board["polygons"][0]
        self.assertEqual((polygon["name"], polygon["net"], polygon["hatch"], polygon["layer"]), ("GND_L01_P001", "GND", "Solid", "TOP"))
        texts = self.board["texts"]
        self.assertEqual(texts["designator_styles"][0]["height_mm"], 0.762)
        self.assertEqual(texts["designator_styles"][0]["count"], 2)
        self.assertEqual(texts["free_texts"], [{"text": "REV A", "layer": "Top Overlay", "height_mm": 1.5}])
        self.assertEqual(self.board["warnings"], [])

    def test_a_damaged_stream_is_reported_and_the_rest_is_kept(self):
        folder = Path(tempfile.mkdtemp())
        board = BoardBuilder()
        board.two_layer_stack()
        board.component("R1", "0805_R", 1, 1)
        board.tracks.append(b"\x09\x05\x00\x00\x00hello")  # not a track record
        result = read_pcbdoc(board.write(folder / "Broken.PcbDoc"))
        self.assertEqual(len(result["components"]), 1)
        self.assertEqual(result["stackup"]["copper_layers"], 2)
        self.assertEqual(result["tracks"]["routed_count"], 0)
        self.assertTrue(any(warning.startswith("tracks:") for warning in result["warnings"]))


class ProjectAndLibraryLinkTests(unittest.TestCase):
    def test_project_documents_and_options(self):
        project_file = make_project(Path(tempfile.mkdtemp()))
        project = read_prjpcb(project_file)
        kinds = [document["kind"] for document in project["documents"]]
        self.assertEqual(kinds, ["schematic", "schematic", "pcb", "output_job", "output_job"])
        self.assertTrue(all(document["exists"] for document in project["documents"]))
        self.assertEqual(project["documents"][0]["path"], "Schematics/Demo_BlockDiagram.SchDoc")
        self.assertEqual(project["netlist_options"]["HierarchyMode"], "0")
        self.assertTrue(project["documents"][0]["component_class_per_sheet"])

    def test_dblib_resolves_a_moved_database_beside_it(self):
        folder = Path(tempfile.mkdtemp())
        (folder / "Parts.xlsx").write_bytes(b"placeholder")
        link = folder / "Parts.DbLib"
        link.write_text(
            "[DatabaseLinks]\n"
            "ConnectionString=Provider=X;Data Source=Z:\\gone\\Parts.xlsx;Extended Properties=\"Excel 8.0\"\n"
            "LibraryDatabaseType=Microsoft Excel\nLibraryDatabasePath=Z:\\gone\\Parts.xlsx\nDatabasePathRelative=0\n"
            "[Table1]\nTableName=Resistors$\nEnabled=True\n"
            "[Table2]\nTableName=Resistors$_xlnm#_FilterDatabase\nEnabled=False\n"
            "[Table3]\nTableName=Old$\nEnabled=False\n"
            "[FieldMap1]\nOptions=FieldName=Resistors$.Library Ref|TableNameOnly=Resistors$|FieldNameOnly=Library Ref|ParameterName=[Library Ref]\n",
            encoding="utf-8",
        )
        result = read_dblib(link)
        self.assertEqual(Path(result["database_path"]), folder / "Parts.xlsx")
        self.assertEqual(result["tables"], [
            {"table": "Resistors$", "sheet": "Resistors", "enabled": True},
            {"table": "Old$", "sheet": "Old", "enabled": False},
        ])
        self.assertEqual(result["field_map"], {"Resistors": {"Library Ref": "[Library Ref]"}})


if __name__ == "__main__":
    unittest.main()
