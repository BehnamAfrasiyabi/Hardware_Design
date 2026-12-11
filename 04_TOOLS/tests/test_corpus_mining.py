"""Corpus building, observations and mining."""

import tempfile
import unittest
from pathlib import Path

from hwdesign import corpus
from hwdesign.mine import (
    STATUS_PROPOSED,
    STATUS_REPEATED,
    _aggregate_equals,
    _aggregate_includes,
    _aggregate_mapping,
    _aggregate_one_of,
    mine,
    render_report,
)
from hwdesign.observe import (
    DEFAULT_NOTE,
    SPECS,
    Observation,
    copper_weight,
    diff_pair_suffixes,
    is_placeholder,
    net_label_case,
    observe_project,
    rail_name_form,
    unit_system,
    value_format,
)

from .builders import make_project


def _entries(project_values):
    """Build aggregator input from {project: [values]}."""
    return [
        (project, Observation("test.key", value, f"{project}#{index}"))
        for project, values in project_values.items()
        for index, value in enumerate(values)
    ]


class ClassificationTests(unittest.TestCase):
    def test_resistor_value_forms(self):
        self.assertEqual(value_format("R", "10K"), "number + R/K/M (for example 10K)")
        self.assertEqual(value_format("R", "0R"), "number + R/K/M (for example 10K)")
        self.assertEqual(value_format("R", "4.7k"), "number + lower-case r/k (for example 10k)")
        self.assertEqual(value_format("R", "4K7"), "multiplier as decimal point (for example 4K7)")
        self.assertEqual(value_format("R", "220 Ω"), "with an ohm unit (for example 10kΩ)")
        self.assertEqual(value_format("R", "10kΩ"), "with an ohm unit (for example 10kΩ)")
        self.assertEqual(value_format("R", "100"), "bare number (for example 100)")
        self.assertTrue(value_format("R", "4.7K, 1%").endswith("then rating or tolerance in the same field"))
        self.assertTrue(value_format("R", "39Ω  2W").startswith("with an ohm unit"))
        self.assertEqual(value_format("R", ""), "empty")

    def test_capacitor_and_inductor_value_forms(self):
        self.assertEqual(value_format("C", "100nF"), "number + prefix + F, u for micro (for example 100nF)")
        self.assertEqual(value_format("C", "10µF"), "number + prefix + F, µ for micro (for example 100nF)")
        self.assertEqual(value_format("C", "100nf"), "number + prefix + lower-case f (for example 100nf)")
        self.assertEqual(value_format("C", "100n"), "number + prefix, no unit (for example 100n)")
        self.assertEqual(value_format("C", "4n7"), "prefix as decimal point (for example 4n7)")
        self.assertTrue(value_format("C", "10uF, 100V , X7R").endswith("then rating or tolerance in the same field"))
        self.assertEqual(value_format("L", "2.2uH"), "number + prefix + H, u for micro (for example 100nH)")
        self.assertEqual(value_format("L", "SRN6045TA-3R3Y"), "other (for example a part number)")

    def test_rail_and_label_forms(self):
        self.assertEqual(rail_name_form("+3.3V"), "+<volts>V (for example +3.3V)")
        self.assertEqual(rail_name_form("+3V3"), "+<volts>V<decimal> (for example +3V3)")
        self.assertEqual(rail_name_form("+5V_USB"), "+<volts>V_<name> (for example +5V_USB)")
        self.assertEqual(rail_name_form("VDD3V3"), "V<name> (for example VDD3V3, VBUS)")
        self.assertEqual(rail_name_form("HDMI_5V"), "<name>_<volts>V (for example HDMI_5V)")
        self.assertEqual(rail_name_form("BAT"), "other")
        self.assertEqual(net_label_case("SPI0_MISO"), "UPPER_CASE")
        self.assertEqual(net_label_case("FAN_Control"), "Mixed_Case")
        self.assertEqual(net_label_case("Board heatsink NTC"), "names with spaces")
        self.assertEqual(net_label_case("1234"), "digits and symbols only")

    def test_differential_pairs_are_found_by_their_partner(self):
        names = ["USB_D_P", "USB_D_N", "HDMI0_CLK_P", "HDMI0_CLK_N", "IN+", "IN-", "RESET_N", "ENP"]
        self.assertEqual(sorted(diff_pair_suffixes(names)), ["+ / -", "_P / _N", "_P / _N"])

    def test_unit_system_reads_round_numbers(self):
        self.assertEqual(unit_system({0.5: 800, 1.0: 100, 0.254: 300}), "metric (mm)")
        self.assertEqual(unit_system({0.127: 900, 0.3048: 300, 0.254: 10}), "imperial (mil)")
        self.assertEqual(unit_system({0.5: 100, 0.254: 100}), "mixed mm and mil")
        # 12.7 mm is 500 mil: round in both systems, so it says nothing.
        self.assertEqual(unit_system({12.7: 100}), "undetermined")
        self.assertEqual(unit_system({}), "undetermined")

    def test_copper_weight_ignores_small_thickness_differences(self):
        self.assertEqual(copper_weight(0.035), "1 oz")
        self.assertEqual(copper_weight(0.03556), "1 oz")
        self.assertEqual(copper_weight(0.0175), "0.5 oz")
        self.assertEqual(copper_weight(None), "unknown")

    def test_title_block_placeholders(self):
        for value in ("", "*", "-", "ORGANIZATION", "Address 1", "--/--/--", None):
            self.assertTrue(is_placeholder(value), value)
        for value in ("Example Electronics", "1.2", "Power supply"):
            self.assertFalse(is_placeholder(value), value)


class AggregatorTests(unittest.TestCase):
    spec = SPECS["sch.sheet.snap_grid_mil"]

    def test_equals_passes_when_projects_agree(self):
        outcome = _aggregate_equals(self.spec, "", _entries({"a": [100] * 9 + [50], "b": [100] * 5, "c": [100] * 5}))
        self.assertTrue(outcome["passes"])
        self.assertEqual(outcome["expected"], 100)
        self.assertEqual((outcome["agree"], outcome["projects"]), (3, 3))
        self.assertEqual(outcome["exceptions"], [{"project": "a", "where": "a#9", "value": "50"}])

    def test_equals_fails_when_one_big_project_dominates(self):
        # 90 % of the instances agree, but they all come from one project of three.
        outcome = _aggregate_equals(self.spec, "", _entries({"a": [100] * 90, "b": [50] * 5, "c": [50] * 5}))
        self.assertGreaterEqual(outcome["ratio"], 0.8)
        self.assertFalse(outcome["passes"])

    def test_one_of_keeps_values_above_the_share_threshold(self):
        spec = SPECS["sch.sheet.size"]
        outcome = _aggregate_one_of(spec, "", _entries({"a": ["A4"] * 60 + ["A3"] * 38 + ["A0"] * 2}))
        self.assertEqual(outcome["expected"], ["A3", "A4"])
        self.assertEqual(outcome["exceptions"][0]["value"], "A0")

    def test_includes_requires_items_present_almost_everywhere_ignoring_case(self):
        spec = SPECS["sch.comp.parameters"]
        observations = (
            [frozenset({"Value", "Package", "Link"})] * 9
            + [frozenset({"Value", "Package"})] * 2
            + [frozenset({"value", "Package"})] * 8
            + [frozenset({"Package"})]
        )
        outcome = _aggregate_includes(spec, "R", _entries({"a": observations}))
        # "Link" is on fewer than 90 % of the parts; "Value" and "value" are one
        # parameter, reported under its more common spelling.
        self.assertEqual(outcome["expected"], ["Package", "Value"])
        self.assertTrue(outcome["passes"])
        self.assertEqual(len(outcome["exceptions"]), 1)

    def test_mapping_keeps_consistent_keys_and_reports_the_rest(self):
        spec = SPECS["sch.comp.prefix_by_symbol"]
        values = [("Resistor SMD", "R")] * 20 + [("LED SMD", "LED")] * 5 + [("Diode", "D")] * 3 + [("Diode", "LED")] * 2 + [("Rare", "X")] * 2
        outcome = _aggregate_mapping(spec, "", _entries({"a": values}))
        self.assertEqual(outcome["expected"], {"LED SMD": "LED", "Resistor SMD": "R"})
        self.assertEqual(outcome["distribution"][0][0], "Diode")
        self.assertEqual(outcome["exceptions"], [])


class CorpusAndMiningTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = Path(tempfile.mkdtemp())
        cls.workspace = Path(tempfile.mkdtemp()) / "workspace"
        make_project(cls.root, "Alpha")
        make_project(cls.root, "Beta", schematic_folder="Schematics")
        make_project(cls.root, "Gamma", snap_grid=5, resistor_comment="=Value", with_board=False)
        # Altium's archive copy of a project must not be picked up as another project.
        make_project(cls.root / "Alpha" / "Project Outputs for Alpha", "Alpha")
        cls.result = corpus.build_corpus([cls.root], cls.workspace)
        cls.projects = corpus.load_projects(cls.workspace)

    def test_discovery_skips_generated_copies(self):
        self.assertEqual([entry["id"] for entry in self.result["built"]], ["alpha", "beta", "gamma"])

    def test_record_joins_sheets_and_board(self):
        alpha = corpus.load_project(self.workspace, "alpha")
        self.assertEqual(alpha["summary"], {"sheets": 2, "components": 6, "boards": 1, "copper_layers": [2], "board_size_mm": [[50.0, 30.0]]})
        self.assertEqual(alpha["hierarchy"]["top_sheets"], ["Alpha_BlockDiagram"])
        self.assertEqual(alpha["hierarchy"]["children"], {"Alpha_BlockDiagram": ["Alpha_Power"]})
        self.assertEqual(alpha["power_nets"], ["+3.3V", "+5V", "GND"])
        self.assertEqual(alpha["ground_nets"], ["GND"])
        self.assertEqual(alpha["errors"], [])
        placed = {component["designator"]: component["sheet"] for component in alpha["boards"][0]["components"]}
        self.assertEqual(placed["U1"], "Alpha_Power")
        self.assertEqual(placed["FID1"], "")  # exists on the board only

    def test_rebuild_keeps_identifier_and_role(self):
        corpus.set_role(self.workspace, "beta", corpus.ROLE_REFERENCE)
        again = corpus.build_corpus([self.root / "Beta"], self.workspace)
        self.assertEqual([(entry["id"], entry["role"]) for entry in again["built"]], [("beta", "reference")])
        self.assertEqual(len(corpus.load_index(self.workspace)["projects"]), 3)
        corpus.set_role(self.workspace, "beta", corpus.ROLE_EXAMPLE)

    def test_only_examples_are_loaded_for_mining(self):
        corpus.set_role(self.workspace, "gamma", corpus.ROLE_EXCLUDED)
        try:
            self.assertEqual([project["id"] for project in corpus.load_projects(self.workspace)], ["alpha", "beta"])
        finally:
            corpus.set_role(self.workspace, "gamma", corpus.ROLE_EXAMPLE)

    def test_a_missing_document_is_reported_not_fatal(self):
        root = Path(tempfile.mkdtemp())
        project_file = make_project(root, "Holes")
        (root / "Holes" / "Layout" / "Holes.PcbDoc").unlink()
        record = corpus.extract_project(project_file)
        self.assertEqual(record["summary"]["boards"], 0)
        self.assertEqual(record["errors"], [{"document": "Layout/Holes.PcbDoc", "error": "file listed in the project is missing"}])

    def test_observations_cover_schematic_and_board(self):
        observations = observe_project(corpus.load_project(self.workspace, "alpha"))
        by_key = {}
        for observation in observations:
            by_key.setdefault(observation.key, []).append(observation)
        self.assertEqual({o.value for o in by_key["sch.sheet.snap_grid_mil"]}, {100.0})
        self.assertEqual({o.value for o in by_key["sch.power.ground_style"]}, {"power_ground"})
        self.assertEqual({(o.value, o.context) for o in by_key["sch.comp.comment"] if o.context == "R"}, {("=Value+Tolerance", "R")})
        self.assertEqual({o.value for o in by_key["pcb.rule.clearance.gap"]}, {0.254})
        self.assertEqual({o.value for o in by_key["pcb.rule.width.preferedwidth"]}, {0.5})  # the board-wide rule, not Width_Power
        power = {(o.value, o.weight) for o in by_key["pcb.route.power_width_mm"]}
        self.assertEqual(power, {(1.0, 30.0), (1.0, 15.0)})
        self.assertEqual({o.value for o in by_key["pcb.via.size_mm"]}, {"0.9/0.5", "1/0.5"})
        self.assertEqual({o.value for o in by_key["pcb.polygon.ground_pour_layers"]}, {"Bottom + Top"})
        self.assertEqual({o.value for o in by_key["sch.net_label.diff_pair_suffix"]}, {"_P / _N"})
        self.assertEqual({o.context for o in by_key["pcb.stack.thickness_mm"]}, {"L2"})

    def test_mining_separates_shared_conventions_from_disagreements(self):
        proposals = mine(self.projects)
        candidates = {candidate["id"]: candidate for candidate in proposals["candidates"]}
        questions = {question["id"]: question for question in proposals["questions"]}

        style = candidates["SCH.POWER.GROUND_STYLE"]
        self.assertEqual((style["expected"], style["status"], style["confidence"]), ("power_ground", STATUS_REPEATED, "HIGH"))
        self.assertEqual((style["evidence"]["projects_agree"], style["evidence"]["projects_total"]), (3, 3))

        # Two projects use a 100 mil grid and one uses 50: not a convention, a question.
        self.assertNotIn("SCH.SHEET.SNAP_GRID_MIL", candidates)
        self.assertEqual(questions["SCH.SHEET.SNAP_GRID_MIL"]["evidence"]["by_project"]["gamma"]["value"], "50")

        # Seen on the two projects that have a board.
        clearance = candidates["PCB.RULE.CLEARANCE.GAP"]
        self.assertEqual((clearance["expected"], clearance["evidence"]["projects_total"]), (0.254, 2))
        self.assertEqual(clearance["note"], DEFAULT_NOTE)
        self.assertEqual(candidates["PCB.RULE.WIDTH.PREFEREDWIDTH"]["note"], "")

        self.assertEqual(candidates["SCH.SHEET.TEMPLATE_BY_SIZE"]["expected"], {"A3": "A3_Temp.SchDot", "A4": "A4_Temp.SchDot"})
        self.assertEqual(candidates["PRJ.OUTPUT_JOBS"]["expected"], ["Assembly.OutJob", "Fabrication.OutJob"])

    def test_a_single_project_only_proposes(self):
        proposals = mine([project for project in self.projects if project["id"] == "alpha"])
        statuses = {candidate["status"] for candidate in proposals["candidates"]}
        self.assertEqual(statuses, {STATUS_PROPOSED})

    def test_report_lists_candidates_questions_and_earlier_decisions(self):
        proposals = mine(self.projects)
        decided = {"SCH.POWER.GROUND_STYLE": {"status": "APPROVED", "expected": "power_ground"}}
        report = render_report(proposals, decided)
        self.assertIn("| `SCH.POWER.GROUND_STYLE` | Ground nets use the power port style: power_ground. |", report)
        self.assertIn("| HIGH | APPROVED |", report)
        self.assertIn("### Open questions", report)
        self.assertIn("`SCH.SHEET.SNAP_GRID_MIL`", report)
        self.assertIn("Same as Altium's default", report)
        # Values that are names taken from the projects are pointed out before anyone approves them.
        self.assertIn("Resistor.SchLib. ‡ |", report)
        self.assertIn("‡ The value is made of names from your projects", report)


if __name__ == "__main__":
    unittest.main()
