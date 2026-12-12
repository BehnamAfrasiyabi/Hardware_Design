"""Check the readers against real Altium projects, when some are available.

Set ``HWD_SAMPLE_PROJECTS`` to a folder that holds Altium projects:

    set HWD_SAMPLE_PROJECTS=D:\\path\\to\\projects
    python -m unittest discover -s 04_TOOLS/tests -t 04_TOOLS

The synthetic tests prove the tools agree with themselves. This one proves
they agree with files Altium wrote. It asserts properties any sound project
has, never the content of a particular design, and it writes nothing outside
a temporary folder.

Set ``HWD_SAMPLE_LIBRARIES`` to a folder of footprint libraries (.PcbLib) and
every footprint in it is read to its last record.
"""

import os
import tempfile
import unittest
from pathlib import Path

from hwdesign import corpus, libdb
from hwdesign.altium import pcbdiff, pcblib
from hwdesign.mine import mine
from hwdesign.observe import observe_project
from hwdesign.patterns import build_project_patterns

SAMPLES = os.environ.get("HWD_SAMPLE_PROJECTS", "")
LIBRARIES = os.environ.get("HWD_SAMPLE_LIBRARIES", "")


@unittest.skipUnless(SAMPLES and Path(SAMPLES).is_dir(), "set HWD_SAMPLE_PROJECTS to a folder of Altium projects")
class RealProjectTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workspace = Path(tempfile.mkdtemp()) / "workspace"
        cls.result = corpus.build_corpus([SAMPLES], cls.workspace)
        cls.projects = corpus.load_projects(cls.workspace)

    def test_projects_are_found_and_read_without_problems(self):
        self.assertTrue(self.projects, f"no .PrjPcb under {SAMPLES}")
        for project in self.projects:
            with self.subTest(project=project["id"]):
                self.assertEqual(project["errors"], [])
                self.assertGreater(project["summary"]["sheets"], 0)

    def test_schematic_content_is_plausible(self):
        for project in self.projects:
            for sheet in project["sheets"]:
                with self.subTest(project=project["id"], sheet=sheet["name"]):
                    self.assertGreater(sheet["sheet"]["snap_grid_mil"], 0)
                    self.assertTrue(sheet["sheet"]["fonts"])
                    for component in sheet["components"]:
                        self.assertTrue(component["lib_ref"])
                        self.assertTrue(component["unique_id"])

    def test_board_components_trace_back_to_the_schematic(self):
        for project in self.projects:
            for board in project["boards"]:
                with self.subTest(project=project["id"], board=board["name"]):
                    components = board["components"]
                    self.assertTrue(components)
                    self.assertTrue(all(component["designator"] for component in components))
                    linked = sum(1 for component in components if component["sheet"])
                    self.assertGreater(linked / len(components), 0.85)

    def test_board_geometry_is_plausible(self):
        for project in self.projects:
            for board in project["boards"]:
                with self.subTest(project=project["id"], board=board["name"]):
                    self.assertGreaterEqual(board["stackup"]["copper_layers"], 1)
                    self.assertGreater(board["board"]["width_mm"], 1)
                    self.assertLess(board["board"]["width_mm"], 1000)
                    for row in board["tracks"]["by_width"]:
                        self.assertGreater(row["width_mm"], 0.02)
                        self.assertLess(row["width_mm"], 25)
                    for size in board["vias"]["sizes"]:
                        self.assertGreater(size["diameter_mm"], size["hole_mm"])
                        self.assertGreater(size["hole_mm"], 0.05)

    def test_netlist_names_real_nets_and_real_parts(self):
        for project in self.projects:
            for board in project["boards"]:
                with self.subTest(project=project["id"], board=board["name"]):
                    designators = {component["designator"] for component in board["components"]}
                    nets = set(board["nets"])
                    self.assertTrue(board["netlist"])
                    for net, pins in board["netlist"].items():
                        self.assertIn(net, nets)
                        for pin in pins:
                            self.assertIn(pin.rpartition(".")[0], designators)

    def test_routed_vias_match_the_routing_via_rule(self):
        """The commonest via should lie inside the limits of the board's own via rule."""
        from hwdesign.altium.records import dimension_to_mm
        from hwdesign.observe import default_rule

        for project in self.projects:
            for board in project["boards"]:
                rule = default_rule(board["rules"], "RoutingVias")
                if rule is None or not board["vias"]["sizes"]:
                    continue
                with self.subTest(project=project["id"], board=board["name"]):
                    commonest = board["vias"]["sizes"][0]
                    low = dimension_to_mm(rule["values"].get("MINWIDTH"))
                    high = dimension_to_mm(rule["values"].get("MAXWIDTH"))
                    if low is not None and high is not None:
                        self.assertGreaterEqual(commonest["diameter_mm"], low - 0.001)
                        self.assertLessEqual(commonest["diameter_mm"], high + 0.001)

    def test_observations_mining_and_patterns_run(self):
        for project in self.projects:
            with self.subTest(project=project["id"]):
                self.assertTrue(observe_project(project))
                for pattern in build_project_patterns(project):
                    self.assertTrue(pattern["pins"])
        proposals = mine(self.projects)
        self.assertTrue(proposals["candidates"])

    def test_a_board_does_not_differ_from_itself(self):
        """Every object of a board finds its like: nothing the comparison of two saves reads is unstable."""
        boards = sorted(Path(SAMPLES).rglob("*.PcbDoc"), key=lambda path: path.stat().st_size)[:3]
        for board in boards:
            with self.subTest(board=board.name):
                report = pcbdiff.changes(board, board)
                self.assertTrue(report["same"], pcbdiff.render(report))
                self.assertGreater(report["objects"]["pads"]["before"], 0)


@unittest.skipUnless(LIBRARIES and Path(LIBRARIES).is_dir(), "set HWD_SAMPLE_LIBRARIES to a folder of footprint libraries")
class RealLibraryTests(unittest.TestCase):
    def test_every_footprint_is_read_to_its_last_record(self):
        libraries = sorted(Path(LIBRARIES).rglob("*.PcbLib"))
        self.assertTrue(libraries, f"no .PcbLib under {LIBRARIES}")
        for path in libraries:
            with self.subTest(library=path.name):
                names = pcblib.names(path)
                self.assertEqual(names, sorted(libdb.footprint_names(path)))          # the same footprints as the library's own table
                heights = pcblib.heights(path)
                self.assertTrue(all(0.0 <= height < 100.0 for height in heights.values()))
                report = pcblib.changes(path, path)
                self.assertTrue(report["same"])
                self.assertEqual(report["unread"], {})


if __name__ == "__main__":
    unittest.main()
