"""The approved profile and the style checker."""

import json
import tempfile
import unittest
from pathlib import Path

from hwdesign import corpus, profile
from hwdesign.check import OUTCOME_MANUAL, OUTCOME_NOT_APPLICABLE, OUTCOME_PASS, OUTCOME_VIOLATION, check_project, render_check
from hwdesign.mine import STATUS_APPROVED, STATUS_PROJECT_ONLY, STATUS_REJECTED, STATUS_REPEATED, mine

from .builders import make_project


class ProfileTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(tempfile.mkdtemp())
        cls.projects = [corpus.extract_project(make_project(root, name), name.lower()) for name in ("Alpha", "Beta", "Gamma")]
        cls.proposals = mine(cls.projects)

    def setUp(self):
        self.profile = profile.empty_profile()

    def test_approval_copies_the_rule_without_project_data(self):
        changed = profile.approve(self.profile, self.proposals, ["SCH.POWER.GROUND_STYLE"], by="Behnam", note="my standard")
        self.assertEqual(changed, ["SCH.POWER.GROUND_STYLE"])
        rule = profile.decisions(self.profile)["SCH.POWER.GROUND_STYLE"]
        self.assertEqual((rule["status"], rule["expected"], rule["source"]), (STATUS_APPROVED, "power_ground", "mined"))
        self.assertEqual(rule["history"][0]["by"], "Behnam")
        self.assertEqual(set(rule["evidence"]), {"support", "total", "ratio", "unit", "projects_agree", "projects_total"})

        # Nothing that names a project, a sheet or a part may reach the published profile.
        published = json.dumps(self.profile) + profile.render_markdown(self.profile)
        for private in ("alpha", "beta", "gamma", "Alpha_Power", "by_project", "exceptions"):
            self.assertNotIn(private, published)

    def test_a_rule_whose_value_is_names_from_the_projects_is_marked(self):
        profile.approve(self.profile, self.proposals, ["SCH.COMP.LIBRARY", "SCH.POWER.GROUND_STYLE"], by="Behnam")
        rules = profile.decisions(self.profile)
        self.assertTrue(rules["SCH.COMP.LIBRARY"]["carries_names"])
        self.assertFalse(rules["SCH.POWER.GROUND_STYLE"]["carries_names"])
        markdown = profile.render_markdown(self.profile)
        self.assertIn("Resistor.SchLib. ‡ |", markdown)
        self.assertIn("Ground nets use the power port style: power_ground. |", markdown)

    def test_a_decision_needs_a_name(self):
        with self.assertRaises(profile.ProfileError):
            profile.approve(self.profile, self.proposals, ["SCH.POWER.GROUND_STYLE"], by="  ")

    def test_unknown_rule_is_refused(self):
        with self.assertRaises(profile.ProfileError):
            profile.approve(self.profile, self.proposals, ["NO.SUCH.RULE"], by="Behnam")

    def test_an_open_question_cannot_be_approved_as_it_stands(self):
        root = Path(tempfile.mkdtemp())
        mixed = [
            corpus.extract_project(make_project(root, "One"), "one"),
            corpus.extract_project(make_project(root, "Two", snap_grid=5), "two"),
        ]
        proposals = mine(mixed)
        with self.assertRaises(profile.ProfileError) as raised:
            profile.approve(self.profile, proposals, ["SCH.SHEET.SNAP_GRID_MIL"], by="Behnam")
        self.assertIn("style set", str(raised.exception))
        rule = profile.set_expected(self.profile, proposals, "SCH.SHEET.SNAP_GRID_MIL", "100", by="Behnam", note="always 100")
        self.assertEqual((rule["expected"], rule["status"], rule["source"]), (100.0, STATUS_APPROVED, "engineer"))
        self.assertEqual(rule["statement"], "The schematic snap grid is 100 mil.")

    def test_reject_and_project_only_are_kept_with_their_reason(self):
        profile.reject(self.profile, self.proposals, ["SCH.COMP.LIBRARY_KIND"], by="Behnam", reason="moving to the DbLib")
        profile.limit_to_project(self.profile, self.proposals, ["PCB.VIA.SIZE_MM@L2"], by="Behnam")
        rules = profile.decisions(self.profile)
        self.assertEqual(rules["SCH.COMP.LIBRARY_KIND"]["status"], STATUS_REJECTED)
        self.assertEqual(rules["PCB.VIA.SIZE_MM@L2"]["status"], STATUS_PROJECT_ONLY)
        text = profile.render_markdown(self.profile)
        self.assertIn("## Rejected candidates", text)
        self.assertIn("Reason: moving to the DbLib", text)
        self.assertIn("## Limited to one project", text)
        self.assertIn("## No approved rules yet", text)

    def test_set_replaces_a_list_value(self):
        rule = profile.set_expected(self.profile, self.proposals, "SCH.SHEET.SIZE", "A4, A3", by="Behnam")
        self.assertEqual(rule["expected"], ["A4", "A3"])
        rule = profile.set_expected(self.profile, self.proposals, "SCH.SHEET.SIZE", '["A4"]', by="Behnam")
        self.assertEqual(rule["expected"], ["A4"])
        self.assertEqual(len(rule["history"]), 2)

    def test_explicit_instruction_is_recorded_and_marked_unchecked(self):
        rule = profile.add_explicit(self.profile, "layout.decoupling", "Place 100 nF within 2 mm of each supply pin.", by="Behnam")
        self.assertEqual((rule["id"], rule["checkable"], rule["status"]), ("LAYOUT.DECOUPLING", False, STATUS_APPROVED))
        with self.assertRaises(profile.ProfileError):
            profile.add_explicit(self.profile, "LAYOUT.DECOUPLING", "again", by="Behnam")
        text = profile.render_markdown(self.profile)
        self.assertIn("| `LAYOUT.DECOUPLING` | Place 100 nF within 2 mm of each supply pin. | no | stated by the engineer |", text)

    def test_save_writes_json_and_markdown_and_counts_revisions(self):
        folder = Path(tempfile.mkdtemp())
        profile.approve(self.profile, self.proposals, ["SCH.POWER.GROUND_STYLE", "PCB.RULE.CLEARANCE.GAP"], by="Behnam")
        profile.save_profile(self.profile, folder / "style_profile.json", folder / "style_profile.md")
        profile.save_profile(self.profile, folder / "style_profile.json", folder / "style_profile.md")
        loaded = profile.load_profile(folder / "style_profile.json")
        self.assertEqual(loaded["revision"], 2)
        self.assertEqual([rule["id"] for rule in loaded["rules"]], ["PCB.RULE.CLEARANCE.GAP", "SCH.POWER.GROUND_STYLE"])
        markdown = (folder / "style_profile.md").read_text(encoding="utf-8")
        self.assertIn("Revision 2", markdown)
        self.assertIn("| `PCB.RULE.CLEARANCE.GAP` | Default electrical clearance is 0.254 mm. † | yes |", markdown)
        self.assertIn("† Same as Altium's default", markdown)


class CheckTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(tempfile.mkdtemp())
        # Five examples: a per-prefix rule needs at least ten parts of that prefix.
        names = ("Alpha", "Beta", "Gamma", "Delta", "Epsilon")
        examples = [corpus.extract_project(make_project(root, name), name.lower()) for name in names]
        cls.proposals = mine(examples)
        cls.profile = profile.empty_profile()
        approved = [
            "SCH.SHEET.SNAP_GRID_MIL", "SCH.POWER.GROUND_STYLE", "SCH.COMP.COMMENT@R", "SCH.COMP.PARAMETERS@R",
            "SCH.COMP.PREFIX_BY_SYMBOL", "PCB.RULE.CLEARANCE.GAP", "PCB.ROUTE.POWER_WIDTH_MM@L2", "PRJ.FOLDER.SCHEMATIC",
        ]
        profile.approve(cls.profile, cls.proposals, approved, by="Behnam")
        profile.add_explicit(cls.profile, "LAYOUT.RETURN_PATH", "Keep a solid ground under every switching loop.", by="Behnam")
        cls.root = root

    def _check(self, **changes):
        folder = Path(tempfile.mkdtemp())
        project = corpus.extract_project(make_project(folder, "New", **changes), "new")
        return check_project(project, self.profile["rules"])

    def test_a_design_that_follows_the_profile_passes(self):
        report = self._check()
        outcomes = {result["id"]: result["outcome"] for result in report["results"]}
        self.assertEqual(report["summary"].get(OUTCOME_VIOLATION, 0), 0, render_check(report))
        self.assertEqual(outcomes["SCH.SHEET.SNAP_GRID_MIL"], OUTCOME_PASS)
        self.assertEqual(outcomes["LAYOUT.RETURN_PATH"], OUTCOME_MANUAL)

    def test_departures_are_located(self):
        report = self._check(snap_grid=5, resistor_comment="=Value", ground_style=5, schematic_folder="Sch")
        results = {result["id"]: result for result in report["results"]}
        self.assertEqual(results["SCH.SHEET.SNAP_GRID_MIL"]["outcome"], OUTCOME_VIOLATION)
        self.assertEqual(results["SCH.SHEET.SNAP_GRID_MIL"]["violations"], 2)
        self.assertEqual(results["SCH.SHEET.SNAP_GRID_MIL"]["examples"][0], {"where": "New_BlockDiagram", "found": "50"})
        self.assertEqual(results["SCH.POWER.GROUND_STYLE"]["examples"][0]["found"], "signal_ground")
        self.assertEqual(
            sorted(example["where"] for example in results["SCH.COMP.COMMENT@R"]["examples"]), ["New_Power: R1", "New_Power: R2"]
        )
        self.assertEqual(results["PRJ.FOLDER.SCHEMATIC"]["examples"][0]["found"], "Sch")
        self.assertEqual(results["PCB.RULE.CLEARANCE.GAP"]["outcome"], OUTCOME_PASS)
        text = render_check(report)
        self.assertIn("SCH.SHEET.SNAP_GRID_MIL: The schematic snap grid is 100 mil.", text)
        self.assertIn("To review by eye", text)

    def test_board_rules_do_not_apply_without_a_board(self):
        report = self._check(with_board=False)
        outcomes = {result["id"]: result["outcome"] for result in report["results"]}
        self.assertEqual(outcomes["PCB.RULE.CLEARANCE.GAP"], OUTCOME_NOT_APPLICABLE)
        self.assertEqual(outcomes["PCB.ROUTE.POWER_WIDTH_MM@L2"], OUTCOME_NOT_APPLICABLE)

    def test_only_wanted_statuses_are_checked(self):
        folder = Path(tempfile.mkdtemp())
        project = corpus.extract_project(make_project(folder, "New"), "new")
        undecided = [candidate for candidate in self.proposals["candidates"] if candidate["status"] == STATUS_REPEATED]
        approved_only = check_project(project, self.profile["rules"] + undecided)
        with_candidates = check_project(project, self.profile["rules"] + undecided, (STATUS_APPROVED, STATUS_REPEATED))
        self.assertEqual(len(approved_only["results"]), 9)
        self.assertGreater(len(with_candidates["results"]), 9)

    def test_missing_required_parameter_is_named(self):
        folder = Path(tempfile.mkdtemp())
        project = corpus.extract_project(make_project(folder, "New"), "new")
        for sheet in project["sheets"]:
            for component in sheet["components"]:
                if component["designator"] == "R2":
                    del component["parameters"]["Tolerance"]
        results = {result["id"]: result for result in check_project(project, self.profile["rules"])["results"]}
        self.assertEqual(results["SCH.COMP.PARAMETERS@R"]["examples"], [{"where": "New_Power: R2", "found": "missing Tolerance"}])


if __name__ == "__main__":
    unittest.main()
