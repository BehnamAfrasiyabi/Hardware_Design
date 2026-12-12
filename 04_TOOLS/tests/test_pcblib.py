"""Footprints read from a library file, two saves of a library, and a placed part against its footprint."""

from __future__ import annotations

import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from hwdesign import libdb, mcp_server
from hwdesign.altium import pcbgeom, pcblib
from hwdesign.cli import main

from .builders import BoardBuilder, LibraryBuilder

LONG_NAME = "SOT-23 / a name longer than a storage can hold"
MODELS = (("{M1}", "can.step", b"one"), ("{M2}", "chip.step", b"two"))


def library(path: Path, height_mil: float = 0.0, pad_x: float = 1.0, body_id: str = "{A}", cache_state: int = 1, models=MODELS) -> Path:
    """Two footprints: a capacitor with an embedded model, and a transistor with an extruded body."""
    builder = LibraryBuilder()
    capacitor = builder.footprint("CAP-D", height_mil=height_mil, description="Electrolytic, 6.3 mm")
    capacitor.pad("1", -pad_x, 0.0, size_mm=(1.6, 1.0), cache_state=cache_state).pad("2", pad_x, 0.0, size_mm=(1.6, 1.0), cache_state=cache_state)
    capacitor.line(33, (-2.0, 1.5), (2.0, 1.5)).line(33, (-2.0, -1.5), (2.0, -1.5)).arc(33, (0.0, 0.0), 1.2)
    capacitor.region(33, [(2.2, 0.5), (2.6, 0.5), (2.4, 0.9)])
    capacitor.body(model="can.step", model_id="{M1}", checksum="3", embedded=True, overall_mil=212.8)
    transistor = builder.footprint(LONG_NAME, height_mil=43.3)
    transistor.pad("1", -0.95, -1.0).pad("2", 0.95, -1.0).pad("3", 0.0, 1.0, mask_mm=0.05)
    transistor.fill(35, (-0.3, -0.3), (0.3, 0.3))
    transistor.body(model_id=body_id, checksum=body_id, embedded=False)       # extruded: Altium writes a new id with every save
    for model_id, name, data in models:
        builder.model(model_id, name, data)
    return builder.write(path)


def board_with_capacitor(path: Path, second_pad=(10.0, 6.0), body: bool = True, height_mil=303.1496, extra_parts: bool = False, drawn: bool = True) -> Path:
    """C1 from CAP-D at (10, 5), turned by 90 degrees: every object where the footprint puts it.

    ``drawn`` False: the silkscreen of an older footprint, one line where the library now has two, a circle and a mark.
    """
    builder = BoardBuilder()
    part = builder.component("C1", "CAP-D", 10.0, 5.0, rotation=90.0, height_mil=height_mil)
    builder.pad(part, "1", "VIN", at=(10.0, 4.0), size_mm=(1.6, 1.0), rotation=90.0, shape=2)
    builder.pad(part, "2", "GND", at=second_pad, size_mm=(1.6, 1.0), rotation=90.0, shape=2)
    builder.track("", 0.2, 0, layer=33, component=part, start=(8.5, 3.0), end=(8.5, 7.0))
    if drawn:
        builder.track("", 0.2, 0, layer=33, component=part, start=(11.5, 7.0), end=(11.5, 3.0))  # drawn the other way round: the same line
        builder.arc(33, (10.0, 5.0), 1.2, component=part)
        builder.region(33, [(9.5, 7.2), (9.5, 7.6), (9.1, 7.4)], component=part)
    builder.region(1, [(0.0, 0.0), (5.0, 0.0), (5.0, 5.0)], polygon=0)                           # copper of a pour: not the part's
    if body:
        builder.body(part, model="can.step")
    if extra_parts:
        builder.component("Q1", "SOT-89", 20.0, 5.0)                                             # a footprint the library does not hold
        builder.component("R1", "0603_R", 30.0, 5.0, library="Resistor.PcbLib")                  # a library the folder does not hold
    return builder.write(path)


class LibraryTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.before = library(self.folder / "before.PcbLib")

    def test_a_footprint_is_found_by_its_name_and_read_with_what_it_holds(self):
        self.assertEqual(pcblib.names(self.before), ["CAP-D", LONG_NAME])              # the storage of the second is cut and has no slash
        self.assertEqual(pcblib.names(self.before), sorted(libdb.footprint_names(self.before)))
        self.assertEqual(pcblib.heights(self.before), {"CAP-D": 0.0, LONG_NAME: 1.0998})
        footprint = pcblib.read(self.before, "CAP-D")
        self.assertEqual([(pad["name"], pad["x"], pad["y"], pad["size"]) for pad in footprint.pads], [("1", -1.0, 0.0, (1.6, 1.0)), ("2", 1.0, 0.0, (1.6, 1.0))])
        self.assertEqual((len(footprint.tracks), len(footprint.arcs), len(footprint.regions), footprint.unread), (2, 1, 1, []))
        self.assertEqual(footprint.regions[0]["outline"], [(2.2, 0.5), (2.6, 0.5), (2.4, 0.9)])
        self.assertEqual((footprint.bodies[0]["model"], footprint.bodies[0]["embedded"], footprint.bodies[0]["overall"]), ("can.step", True, 5.4051))
        other = pcblib.read(self.before, LONG_NAME)
        self.assertEqual([(pad["name"], pad["mask_manual"], pad["mask_expansion"]) for pad in other.pads], [("1", False, 0.0), ("2", False, 0.0), ("3", True, 0.05)])
        self.assertEqual(len(other.fills[0]["corners"]), 4)
        summary = pcblib.summary(footprint)
        self.assertEqual((summary["pads"], summary["lines_by_layer"], summary["bodies"][0]["model"]), (["1", "2"], {"33": 2}, "can.step"))
        with self.assertRaises(KeyError):
            pcblib.read(self.before, "0603_R")

    def test_a_save_is_judged_by_what_the_footprints_hold(self):
        # Altium saved the library after one height was set: the other footprint got a new id for its extruded
        # body and another cache state of its pads, and the embedded models stand in another order.
        after = library(self.folder / "after.PcbLib", height_mil=303.1496, body_id="{B}", cache_state=0, models=tuple(reversed(MODELS)))
        report = pcblib.changes(self.before, after)
        self.assertFalse(report["same"])
        self.assertEqual(report["fields"], {"CAP-D": {"height": [0.0, 7.7]}})
        self.assertEqual((report["contents"], report["added"], report["removed"]), ({}, [], []))
        self.assertEqual(report["models"], {"before": 2, "after": 2, "gone": [], "new": [], "other_bytes": []})
        self.assertIn("CAP-D: height 0.0 -> 7.7", pcblib.render_changes(report))
        rewritten = library(self.folder / "rewritten.PcbLib", body_id="{C}", cache_state=0, models=tuple(reversed(MODELS)))
        self.assertNotEqual(rewritten.read_bytes(), self.before.read_bytes())
        self.assertTrue(pcblib.changes(self.before, rewritten)["same"])                # other bytes, the same footprints

    def test_what_a_save_must_not_change_is_named(self):
        after = library(self.folder / "after.PcbLib", pad_x=1.1, models=MODELS[:1] + (("{M3}", "new.step", b"three"),))
        report = pcblib.changes(self.before, after)
        self.assertEqual(report["contents"], {"CAP-D": ["pads"]})
        self.assertEqual((report["models"]["gone"], report["models"]["new"]), (["chip.step"], ["new.step"]))
        builder = LibraryBuilder()
        builder.footprint("CAP-D").pad("1", -1.0, 0.0)
        report = pcblib.changes(self.before, builder.write(self.folder / "fewer.PcbLib"))
        self.assertEqual(report["removed"], [LONG_NAME])
        self.assertIn("removed: " + LONG_NAME, pcblib.render_changes(report))


class PlacedTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.libraries = self.folder / "library"
        self.library = library(self.libraries / "PCBlib.PcbLib", height_mil=303.1496)
        self.footprint = pcblib.read(self.library, "CAP-D")

    def placed(self, **options) -> dict:
        board = pcbgeom.read_board(board_with_capacitor(self.folder / "Board.PcbDoc", **options))
        return pcblib.placed_differences(board, "C1", self.footprint)

    def test_a_part_as_its_library_draws_it(self):
        report = self.placed()
        self.assertEqual((report["differs"], report["details"]), ([], {}))
        self.assertNotIn("height", report)
        self.assertNotIn("body", report)

    def test_where_a_part_differs_from_its_library(self):
        report = self.placed(second_pad=(10.0, 6.1))
        self.assertEqual(report["differs"], ["pads"])
        self.assertEqual((report["details"]["pads"]["library"], report["details"]["pads"]["board"]), (2, 2))
        report = self.placed(drawn=False)
        self.assertEqual(report["differs"], ["tracks", "arcs", "regions"])
        self.assertEqual((report["details"]["tracks"]["library"], report["details"]["tracks"]["board"]), (2, 1))
        report = self.placed(height_mil=None, body=False)                                # the board has no height for the part
        self.assertEqual((report["differs"], report["height"]), ([], [0.0, 7.7]))
        self.assertEqual(report["body"], "the library footprint has a 3D body, the part has none")
        with self.assertRaises(KeyError):
            pcblib.placed_differences(pcbgeom.read_board(self.folder / "Board.PcbDoc"), "C9", self.footprint)

    def test_every_part_of_a_board_against_the_library_folder(self):
        board = board_with_capacitor(self.folder / "Board.PcbDoc", extra_parts=True)
        self.assertEqual(pcblib.source_libraries(board)["R1"], ("0603_R", "Resistor.PcbLib"))
        report = pcblib.review_placed(board, self.libraries)
        self.assertEqual((report["parts"], report["same"], report["different"]), (3, 1, []))
        self.assertEqual(report["not_found"], {"Q1": "no footprint SOT-89 in PCBlib.PcbLib", "R1": "library Resistor.PcbLib is not in the folder"})
        moved = board_with_capacitor(self.folder / "Moved.PcbDoc", second_pad=(10.0, 6.1), height_mil=200)
        report = pcblib.review_placed(moved, self.libraries, designators=["C1"])
        self.assertEqual((report["parts"], report["same"], len(report["different"])), (1, 0, 1))
        text = pcblib.render_placed(report)
        self.assertIn("C1 (CAP-D, PCBlib.PcbLib): other pads; height 5.08 mm on the board, 7.7 mm in the library", text)


def command(*arguments):
    """The command line run in this process: (exit code, what it printed, what it said of an error)."""
    output, errors = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
        try:
            code = main(list(arguments))
        except SystemExit as exit_request:
            code = exit_request.code
    return code, output.getvalue(), errors.getvalue()


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.libraries = self.folder / "library"
        self.library = library(self.libraries / "PCBlib.PcbLib", height_mil=303.1496)

    def test_review_footprints(self):
        board = board_with_capacitor(self.folder / "Board.PcbDoc")
        code, output, _ = command("review", "footprints", str(board), "--libraries", str(self.libraries))
        self.assertEqual(code, 0)
        self.assertIn("1 parts: 1 equal to their library footprint, 0 not, 0 without one", output)
        older = board_with_capacitor(self.folder / "Older.PcbDoc", drawn=False, height_mil=None)
        code, output, _ = command("review", "footprints", str(older), "--libraries", str(self.libraries), "--part", "C1")
        self.assertEqual(code, 3)
        self.assertIn("C1 (CAP-D, PCBlib.PcbLib): other tracks, arcs, regions; height 0.0 mm on the board, 7.7 mm in the library", output)
        code, _, errors = command("review", "footprints", str(board), "--libraries", str(self.folder / "nowhere"))
        self.assertEqual((code, "not a folder" in errors), (2, True))

    def test_the_review_is_offered_to_an_mcp_client(self):
        older = board_with_capacitor(self.folder / "Older.PcbDoc", drawn=False)
        arguments = {"board": str(older), "libraries": str(self.libraries), "part": "C1"}
        result = mcp_server.call_tool("footprints_review", arguments, self.folder / "workspace")
        self.assertFalse(result["isError"])
        self.assertIn("C1 (CAP-D, PCBlib.PcbLib): other tracks, arcs, regions", result["content"][0]["text"])

    def test_review_saves_of_a_library(self):
        before = library(self.folder / "before.PcbLib")
        code, output, _ = command("review", "saves", str(before), str(self.library))
        self.assertEqual(code, 3)
        self.assertIn("CAP-D: height 0.0 -> 7.7", output)
        code, output, _ = command("review", "saves", str(before), str(library(self.folder / "again.PcbLib", body_id="{Z}", cache_state=0)))
        self.assertEqual((code, "no footprint differs in what it holds" in output), (0, True))


if __name__ == "__main__":
    unittest.main()
