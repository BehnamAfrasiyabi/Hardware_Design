"""Circuit patterns and the parts library index."""

import tempfile
import unittest
from pathlib import Path

from hwdesign import corpus, library
from hwdesign.library import parse_value
from hwdesign.patterns import build_patterns, find_patterns, render_pattern, summarize
from hwdesign.xlsx import Workbook

from .builders import make_project, write_xlsx


class PatternTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(tempfile.mkdtemp())
        cls.projects = [
            corpus.extract_project(make_project(root, "Alpha"), "alpha"),
            corpus.extract_project(make_project(root, "Beta"), "beta"),
            corpus.extract_project(make_project(root, "NoBoard", with_board=False), "noboard"),
        ]
        cls.store = build_patterns(cls.projects)
        cls.regulator = next(pattern for pattern in cls.store["patterns"] if pattern["id"] == "alpha:U1")

    def test_only_parts_worth_a_pattern_are_anchors(self):
        self.assertEqual(sorted(pattern["id"] for pattern in self.store["patterns"]), ["alpha:U1", "beta:U1"])
        self.assertEqual(self.store["projects_without_board"], ["noboard"])

    def test_pattern_identifies_the_part(self):
        regulator = self.regulator
        self.assertEqual((regulator["part"], regulator["lib_ref"], regulator["sheet"], regulator["kind"]), ("TPS5430DDA", "TPS5430", "Alpha_Power", "ic"))
        self.assertEqual(regulator["footprint"], "HSOP8")
        self.assertEqual(regulator["pin_count"], 5)

    def test_feedback_divider_is_read_from_the_netlist(self):
        feedback = next(pin for pin in self.regulator["pins"] if pin["name"] == "VSENSE")
        self.assertEqual((feedback["pin"], feedback["net"], feedback["net_kind"]), ("4", "NetR1_1", "signal"))
        connections = {(item["ref"], item["part"], item["relation"]) for item in feedback["connects"]}
        self.assertEqual(connections, {("R1", "10K[1%]", "to rail +3.3V"), ("R2", "5.9K[1%]", "to GND")})

    def test_series_parts_and_switch_node(self):
        boot = next(pin for pin in self.regulator["pins"] if pin["name"] == "BOOT")
        self.assertEqual([(item["ref"], item["relation"]) for item in boot["connects"]], [("C1", "in series to NetC1_2")])
        switch = next(pin for pin in self.regulator["pins"] if pin["name"] == "PH")
        self.assertEqual({(item["ref"], item["relation"]) for item in switch["connects"]}, {("C1", "in series to NetC1_1"), ("L1", "to rail +3.3V")})

    def test_decoupling_is_found_by_net_and_distance(self):
        supply = next(pin for pin in self.regulator["pins"] if pin["name"] == "VIN")
        self.assertEqual(supply["net_kind"], "power")
        self.assertEqual(len(supply["connects"]), 1)
        capacitor = supply["connects"][0]
        self.assertEqual((capacitor["ref"], capacitor["part"], capacitor["relation"]), ("C2", "10uF[50V]", "decoupling to ground"))
        self.assertEqual(capacitor["distance_mm"], 3.6)  # U1 at (10, 10), C2 at (12, 7)
        ground = next(pin for pin in self.regulator["pins"] if pin["name"] == "GND")
        self.assertEqual((ground["net_kind"], ground["connects"]), ("ground", []))

    def test_support_parts_list(self):
        self.assertEqual([item["ref"] for item in self.regulator["support_parts"]], ["C1", "C2", "L1", "R1", "R2"])

    def test_search_and_grouping(self):
        self.assertEqual(len(find_patterns(self.store, "buck")), 2)
        self.assertEqual(len(find_patterns(self.store, "tps5430 hsop8")), 2)
        self.assertEqual(find_patterns(self.store, "tps5430", kind="connector"), [])
        self.assertEqual(find_patterns(self.store, "rs485"), [])
        groups = summarize(find_patterns(self.store, "buck"))
        self.assertEqual(len(groups), 1)
        self.assertEqual((groups[0]["part"], groups[0]["uses"], groups[0]["projects"]), ("TPS5430DDA", 2, ["alpha", "beta"]))

    def test_rendering_is_readable(self):
        text = render_pattern(self.regulator)
        self.assertIn("### TPS5430DDA  (U1, sheet Alpha_Power, project alpha)", text)
        self.assertIn("4 VSENSE", text)
        self.assertIn("- R2.1 5.9K[1%] [0805_R], to GND", text)
        self.assertIn("- C2.1 10uF[50V] [0805_C], decoupling to ground, 3.6 mm away", text)


class ValueTests(unittest.TestCase):
    def test_spellings_of_the_same_value_agree(self):
        for text in ("10k", "10K", "10kΩ", "10 kOhm", "10K0", "10000", "10k 1%"):
            self.assertAlmostEqual(parse_value(text), 10000.0, msg=text)
        for text in ("100nF", "100n", "0.1uF", "0.1µF", "100 nF", "100nF, 50V"):
            self.assertAlmostEqual(parse_value(text), 1e-7, msg=text)

    def test_multiplier_as_decimal_point(self):
        self.assertAlmostEqual(parse_value("4K7"), 4700.0)
        self.assertAlmostEqual(parse_value("4R7"), 4.7)
        self.assertAlmostEqual(parse_value("2u2"), 2.2e-6)
        self.assertAlmostEqual(parse_value("0R"), 0.0)
        self.assertAlmostEqual(parse_value("0Ω"), 0.0)

    def test_mega_and_milli_are_told_apart(self):
        self.assertAlmostEqual(parse_value("1M"), 1e6)
        self.assertAlmostEqual(parse_value("10mΩ"), 0.01)
        self.assertAlmostEqual(parse_value("1Meg"), 1e6)

    def test_a_following_rating_is_not_read_as_decimals(self):
        self.assertAlmostEqual(parse_value("100n 50V"), 1e-7)

    def test_text_that_is_not_a_value(self):
        for text in ("", None, "SRN6045TA-3R3Y", "X7R", "1.5KE6.8A"):
            self.assertIsNone(parse_value(text), text)


class LibraryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = Path(tempfile.mkdtemp())
        cls.workspace = cls.folder / "workspace"
        header = ["PartNumber", "Value", "Tolerance", "Package", "Library Ref", "Footprint Ref", "Power_Rating_W", "Record_Status"]
        resistors = [header] + [
            ["RC0603FR-0710KL", "10kΩ", "±1%", "0603", "Resistor", "0603_R", 0.1, "verify datasheet"],
            ["RC0402FR-0710KL", "10K", "±1%", "0402", "Resistor", "0402_R", 0.0625, "verify datasheet"],
            ["RC0603JR-0710KL", "10k", "±5%", "0603", "Resistor", "0603_R", 0.1, "verify datasheet"],
            ["RC0603FR-074K7L", "4K7", "±1%", "0603", "Resistor", "0603_R", 0.1, "verify datasheet"],
            ["", "", "", "", "", "", "", ""],
        ]
        capacitors = [["PartNumber", "Value", "Dielectric", "Package", "Library Ref", "Footprint Ref"]] + [
            ["GRM155R71C104KA88", "100nF", "X7R", "0402", "Capacitor", "0402_C"],
            ["GRM188R61C106MA73", "10µF", "X5R", "0603", "Capacitor", "0603_C"],
        ]
        cls.database = write_xlsx(cls.folder / "Parts.xlsx", {"Resistors": resistors, "Capacitors": capacitors, "Notes": [["ignore me"]]})
        cls.link = cls.folder / "Parts.DbLib"
        cls.link.write_text(
            "[DatabaseLinks]\n"
            f"LibraryDatabasePath={cls.database}\nLibraryDatabaseType=Microsoft Excel\n"
            "[Table1]\nTableName=Resistors$\nEnabled=True\n"
            "[Table2]\nTableName=Capacitors$\nEnabled=True\n"
            "[Table3]\nTableName=Notes$\nEnabled=False\n",
            encoding="utf-8",
        )
        cls.summary = library.build_index(cls.link, cls.workspace)

    def test_workbook_reader(self):
        with Workbook(self.database) as workbook:
            self.assertEqual(workbook.sheet_names, ["Resistors", "Capacitors", "Notes"])
            rows = list(workbook.rows("Resistors"))
        self.assertEqual(rows[0][:3], ["PartNumber", "Value", "Tolerance"])
        self.assertEqual(rows[1][6], "0.1")
        self.assertEqual(rows[2][6], "0.0625")

    def test_only_enabled_tables_are_indexed_and_blank_rows_dropped(self):
        self.assertEqual([(table["table"], table["rows"]) for table in self.summary["tables"]], [("Resistors", 4), ("Capacitors", 2)])
        self.assertEqual([table["table"] for table in library.list_tables(self.workspace)], ["Capacitors", "Resistors"])

    def test_value_search_matches_every_spelling(self):
        result = library.find_parts(self.workspace, table="Resistors", value="10k")
        self.assertEqual(result["matches"], 3)
        self.assertEqual({part["PartNumber"] for part in result["parts"]}, {"RC0603FR-0710KL", "RC0402FR-0710KL", "RC0603JR-0710KL"})

    def test_filters_combine(self):
        result = library.find_parts(self.workspace, table="Resistors", value="10K", where={"package": "0603"}, contains={"Tolerance": "1%"})
        self.assertEqual([part["PartNumber"] for part in result["parts"]], ["RC0603FR-0710KL"])
        self.assertEqual(result["parts"][0]["Footprint Ref"], "0603_R")
        self.assertEqual(result["parts"][0]["Library Ref"], "Resistor")

    def test_search_across_tables_and_by_text(self):
        result = library.find_parts(self.workspace, text="x5r 0603")
        self.assertEqual([part["PartNumber"] for part in result["parts"]], ["GRM188R61C106MA73"])
        result = library.find_parts(self.workspace, value="100n")
        self.assertEqual([(part["table"], part["PartNumber"]) for part in result["parts"]], [("Capacitors", "GRM155R71C104KA88")])
        # A column that only one table has simply does not match in the others.
        result = library.find_parts(self.workspace, where={"Dielectric": "X7R"})
        self.assertEqual(result["matches"], 1)

    def test_limit_and_count(self):
        result = library.find_parts(self.workspace, table="Resistors", limit=2)
        self.assertEqual((result["matches"], result["shown"]), (4, 2))

    def test_errors_name_what_is_wrong(self):
        with self.assertRaises(KeyError):
            library.find_parts(self.workspace, table="Inductors")
        with self.assertRaises(KeyError):
            library.find_parts(self.workspace, table="Resistors", where={"Colour": "red"})
        with self.assertRaises(ValueError):
            library.find_parts(self.workspace, value="not a value")
        with self.assertRaises(FileNotFoundError):
            library.find_parts(self.folder / "empty", value="10k")


if __name__ == "__main__":
    unittest.main()
