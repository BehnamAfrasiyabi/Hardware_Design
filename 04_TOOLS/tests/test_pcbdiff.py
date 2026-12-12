"""Two saves of a board compared by what they hold."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from hwdesign import mcp_server
from hwdesign.altium import pcbdiff
from hwdesign.cli import main

from .builders import BoardBuilder

VARIANT = "0A1B2C3D-0000-0000-0000-000000000001"
PARAMETERS = {"Manufacturer": "Maker", "Supplier_Part_Number": "C0000"}


def save(path: Path, parts_first: str = "C2", cut: bool = False, c2_id: str = "IDC2OLD1", c2_at=(10.0, 5.0), c2_height=None, via_at=(14.0, 8.0),
         parameters_in: str = "", class_members=("C2", "U1"), with_model: bool = True, with_body: bool = True, pour_corner=(30.0, 20.0)) -> Path:
    """A board with two parts, one routed net, a class, parameters, a pour and an embedded model.

    ``parts_first``: which part the file lists first (Altium changes that order between saves); ``cut``: the track
    of VIN in three collinear pieces and a piece of no length, as Altium leaves a net it has edited.
    """
    builder = BoardBuilder()
    order = ["C2", "U1"] if parts_first == "C2" else ["U1", "C2"]
    index = {}
    for name in order:
        if name == "C2":
            index[name] = builder.component("C2", "CAP-D", c2_at[0], c2_at[1], rotation=180.0, part_id=c2_id, height_mil=c2_height)
        else:
            index[name] = builder.component("U1", "HSOP8", 20.0, 5.0, part_id="IDU1OLD1")
    builder.pad(index["C2"], "1", "VIN", at=(c2_at[0] + 1.0, c2_at[1]), size_mm=(1.6, 1.0), shape=2)
    builder.pad(index["C2"], "2", "GND", at=(c2_at[0] - 1.0, c2_at[1]), size_mm=(1.6, 1.0), shape=2)
    builder.pad(index["U1"], "1", "VIN", at=(20.0, 4.0), mask_mm=0.05)
    builder.track("", 0.2, 0, layer=33, component=index["C2"], start=(c2_at[0] - 2.0, c2_at[1] + 1.5), end=(c2_at[0] + 2.0, c2_at[1] + 1.5))
    if cut:
        builder.track("VIN", 0.5, 0, start=(11.0, 5.0), end=(14.0, 5.0))
        builder.track("VIN", 0.5, 0, start=(17.0, 5.0), end=(14.0, 5.0))             # drawn from its other end
        builder.track("VIN", 0.5, 0, start=(17.0, 5.0), end=(20.0, 5.0))
        builder.track("VIN", 0.5, 0, start=(14.0, 5.0), end=(14.0, 5.0))             # a piece of no length
    else:
        builder.track("VIN", 0.5, 0, start=(11.0, 5.0), end=(20.0, 5.0))
    builder.track("VIN", 0.5, 0, start=(14.0, 5.0), end=(14.0, 8.0))
    builder.track("GND", 0.3, 0, polygon=0, start=(1.0, 1.0), end=(2.0, 1.0))        # copper of a hatched pour
    builder.via("VIN", 1.0, 0.5, at=via_at)
    builder.region(1, [(0.0, 0.0), pour_corner, (0.0, 20.0)], polygon=0)
    builder.polygon("GND")
    builder.rule("Clearance", gap="10mil")
    builder.component_class("Power", class_members)
    builder.parameters(c2_id, index["C2"], PARAMETERS, variant=parameters_in)
    if with_body:
        builder.body(index["C2"], model="can.step")
    if with_model:
        builder.model("{M1}", "can.step", b"model bytes")
    builder.model("{M2}", "chip.step", b"other bytes")
    return builder.write(path)


class JoinedTests(unittest.TestCase):
    def test_pieces_of_one_line_are_one_piece(self):
        pieces, specks = pcbdiff.joined([((0, 0), (4, 0)), ((6, 0), (4, 0)), ((6, 0), (10, 0)), ((4, 0), (4, 0))])
        self.assertEqual((pieces, specks), ([((0, 0), (10, 0))], 1))
        pieces, _ = pcbdiff.joined([((0, 0), (4, 4)), ((2, 2), (7, 7))])                # overlapping on a slanted line
        self.assertEqual(pieces, [((0, 0), (7, 7))])
        pieces, _ = pcbdiff.joined([((0, 0), (4, 0)), ((10, 0), (6, 0)), ((4, 0), (6, 0))])   # the piece in the middle comes last
        self.assertEqual(pieces, [((0, 0), (10, 0))])

    def test_what_is_not_one_line_stays_apart(self):
        pieces, _ = pcbdiff.joined([((0, 0), (4, 0)), ((5, 0), (9, 0))])                  # a gap
        self.assertEqual(len(pieces), 2)
        pieces, _ = pcbdiff.joined([((0, 0), (4, 0)), ((4, 0), (8, 4)), ((0, 0.2), (4, 0.2))])   # a bend, and a parallel line
        self.assertEqual(len(pieces), 3)

    def test_a_short_piece_lies_on_the_long_line_it_was_cut_from(self):
        # the end of the short piece was rounded to the grid of the file: its own direction is off by a degree
        pieces, _ = pcbdiff.joined([((0.0, 0.0), (100.0, 37.0)), ((100.0, 37.0), (100.02, 37.0078))])
        self.assertEqual(len(pieces), 1)


class SavesTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.before = save(self.folder / "before.PcbDoc")

    def changes(self, **options) -> dict:
        return pcbdiff.changes(self.before, save(self.folder / "after.PcbDoc", **options))

    def test_the_same_board_written_anew_is_the_same(self):
        report = self.changes(parts_first="U1", cut=True, c2_id="IDC2NEW2")
        self.assertTrue(report["same"], pcbdiff.render(report))
        self.assertEqual((report["objects"]["routed tracks"]["before"], report["objects"]["routed tracks"]["after"]), (2, 2))
        self.assertIn("placed anew (the part has a new id): C2", report["notes"])
        self.assertIn("routed pieces of no length: 0 before, 1 after", report["notes"])
        self.assertIn("nothing differs", pcbdiff.render(report))

    def test_a_height_alone(self):
        report = self.changes(c2_height=303.1496)
        self.assertFalse(report["same"])
        self.assertEqual(report["parts"]["changed"], {"C2": {"HEIGHT": [None, "303.15mil"]}})
        self.assertTrue(all(not kind["only_before"] and not kind["only_after"] for kind in report["objects"].values()))
        self.assertIn("part C2: HEIGHT None -> '303.15mil'", pcbdiff.render(report))

    def test_what_moved_is_named_with_its_owner(self):
        report = self.changes(c2_at=(10.0, 6.0), via_at=(15.0, 8.0))
        self.assertEqual(sorted(report["parts"]["changed"]["C2"]), ["Y"])
        counts = {kind: (entry["only_before"], entry["only_after"]) for kind, entry in report["objects"].items() if entry["only_before"] or entry["only_after"]}
        self.assertEqual(counts, {"pads": (2, 2), "vias": (1, 1), "footprint lines": (1, 1)})   # the copper of the net was left where it was
        self.assertTrue(report["objects"]["pads"]["examples_before"][0].startswith("('C2', '1', 'VIN', (11.0, 5.0)"))

    def test_parameters_in_a_variant_are_not_the_parts_own(self):
        # the bridge wrote the parameters into the set of the current variant; the part was no member of its class any more
        report = self.changes(parameters_in=VARIANT, class_members=("U1",))
        self.assertEqual(report["parameters"]["C2"]["gone"], ["Manufacturer", "Supplier_Part_Number"])
        self.assertEqual(report["parameters"]["C2"]["in_a_variant_after"], ["Manufacturer", "Supplier_Part_Number"])
        self.assertEqual(report["classes"], {"Power (component)": {"gone": ["C2"], "new": []}})
        text = pcbdiff.render(report)
        self.assertIn("parameters of C2: 2 gone, 2 held in a variant's set (were 0)", text)
        self.assertIn("class Power (component): lost C2", text)

    def test_models_bodies_and_pours(self):
        report = self.changes(with_model=False, with_body=False, pour_corner=(31.0, 20.0))
        self.assertEqual(report["models"]["gone"], ["can.step"])
        self.assertEqual((report["objects"]["3D bodies"]["only_before"], report["objects"]["3D bodies"]["only_after"]), (1, 0))
        self.assertEqual((report["objects"]["poured regions"]["only_before"], report["objects"]["poured regions"]["only_after"]), (1, 1))
        self.assertEqual(report["objects"]["regions"]["before"], 0)                    # the copper of a pour is not counted with the drawn regions
        self.assertEqual(report["objects"]["poured tracks"]["before"], 1)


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
        self.before = save(self.folder / "before.PcbDoc")

    def test_review_saves_says_what_an_edit_changed(self):
        same = save(self.folder / "same.PcbDoc", parts_first="U1", cut=True)
        code, output, _ = command("review", "saves", str(self.before), str(same))
        self.assertEqual(code, 0)
        self.assertIn("nothing differs in what is compared", output)
        edited = save(self.folder / "edited.PcbDoc", c2_height=303.1496, via_at=(15.0, 8.0))
        code, output, _ = command("review", "saves", str(self.before), str(edited), "--examples", "1")
        self.assertEqual(code, 3)                                                      # a difference is an exit code a script can act on
        self.assertIn("part C2: HEIGHT None -> '303.15mil'", output)
        self.assertIn("vias: 1 -> 1; 1 only before, 1 only after", output)
        code, output, _ = command("review", "saves", str(self.before), str(edited), "--json")
        self.assertEqual(json.loads(output)["parts"]["changed"]["C2"]["HEIGHT"], [None, "303.15mil"])

    def test_the_comparison_is_offered_to_an_mcp_client(self):
        edited = save(self.folder / "edited.PcbDoc", c2_height=303.1496)
        result = mcp_server.call_tool("saves_compare", {"before": str(self.before), "after": str(edited)}, self.folder / "workspace")
        self.assertFalse(result["isError"])                                            # a difference is a result, not a failure
        self.assertIn("part C2: HEIGHT None -> '303.15mil'", result["content"][0]["text"])
        missing = mcp_server.call_tool("saves_compare", {"before": str(self.before)}, self.folder / "workspace")
        self.assertEqual((missing["isError"], missing["content"][0]["text"]), (True, "missing argument: after"))

    def test_review_saves_wants_two_files_of_one_kind(self):
        code, _, errors = command("review", "saves", str(self.before), str(self.folder / "missing.PcbDoc"))
        self.assertEqual((code, "not found" in errors), (2, True))
        other = self.folder / "Library.PcbLib"
        other.write_bytes(self.before.read_bytes())
        code, _, errors = command("review", "saves", str(self.before), str(other))
        self.assertEqual((code, "two saves of one board" in errors), (2, True))


if __name__ == "__main__":
    unittest.main()
