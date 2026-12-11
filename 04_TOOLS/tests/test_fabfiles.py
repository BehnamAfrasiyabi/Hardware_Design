"""The review of fabrication files: Gerber and drill readers, and the checks made on them."""

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from hwdesign import fabfiles
from hwdesign.cli import main

HEADER = "%FSLAX43Y43*%\n%MOMM*%\n"


def units(value: float) -> str:
    return str(int(round(value * 1000)))


def gerber(*body: str, header: str = HEADER) -> str:
    return header + "\n".join(body) + "\nM02*\n"


def flash(code: int, *points) -> str:
    return "\n".join([f"D{code}*"] + [f"X{units(x)}Y{units(y)}D03*" for x, y in points])


def line(code: int, *points) -> str:
    first, rest = points[0], points[1:]
    return "\n".join([f"D{code}*", f"X{units(first[0])}Y{units(first[1])}D02*"] + [f"X{units(x)}Y{units(y)}D01*" for x, y in rest])


def region(*points, clear: bool = False) -> str:
    first = points[0]
    body = ["G36*", f"X{units(first[0])}Y{units(first[1])}D02*"]
    body += [f"X{units(x)}Y{units(y)}D01*" for x, y in points[1:] + (first,)]
    body += ["D02*", "G37*"]
    if clear:
        return "\n".join(["%LPC*%"] + body + ["%LPD*%"])
    return "\n".join(body)


def rectangle(x1, y1, x2, y2):
    return ((x1, y1), (x2, y1), (x2, y2), (x1, y2))


def outline(x1=0.0, y1=0.0, x2=20.0, y2=10.0) -> str:
    """Four separate strokes, as a CAD program writes the edges of a board."""
    corners = [(x1, y1), (x2, y1), (x2, y2), (x1, y2), (x1, y1)]
    return gerber("%ADD10C,0.100*%", *[line(10, start, end) for start, end in zip(corners, corners[1:])])


def drill(hits, tools, plated=True, slots=()) -> str:
    lines = ["M48", ";FILE_FORMAT=4:3", "METRIC,LZ", f";TYPE={'PLATED' if plated else 'NON_PLATED'}"]
    lines += [f"T{number:02d}F00S00C{diameter:.3f}" for number, diameter in tools.items()]
    lines.append("%")

    def coordinate(value: float) -> str:
        return f"{int(round(value * 1000)):07d}".rstrip("0") or "0"

    for number in tools:
        lines.append(f"T{number:02d}")
        for tool, x, y in hits:
            if tool == number:
                lines.append(f"X{coordinate(x)}Y{coordinate(y)}")
        for tool, x1, y1, x2, y2 in slots:
            if tool == number:
                lines += [f"G00X{coordinate(x1)}Y{coordinate(y1)}", "M15", f"G01X{coordinate(x2)}Y{coordinate(y2)}", "M16"]
    lines.append("M30")
    return "\n".join(lines) + "\n"


class BoardFiles:
    """A small two-layer board written as the files of a fabrication package."""

    def __init__(self):
        self.folder = Path(tempfile.mkdtemp())
        self.files = {
            "board.GKO": outline(),
            "board.GTL": gerber("%ADD10C,1.000*%", flash(10, (5, 5))),
            "board.GBL": gerber("%ADD10C,1.000*%", flash(10, (5, 5))),
            "board.GTS": gerber("%ADD10C,0.100*%"),
            "board.GBS": gerber("%ADD10C,0.100*%"),
            "board.GTP": gerber("%ADD10C,0.100*%"),
            "board-Plated.TXT": drill([(1, 5, 5)], {1: 0.5}),
        }

    def write(self) -> Path:
        for name, text in self.files.items():
            (self.folder / name).write_text(text)
        return self.folder

    def review(self, **limits) -> dict:
        return fabfiles.review(self.write(), limits or None)


def messages(report: dict) -> list:
    return [f"{problem['check']}: {problem['message']}" for problem in report["problems"]]


class GerberReaderTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())

    def read(self, text: str) -> fabfiles.Layer:
        path = self.folder / "layer.GTL"
        path.write_text(text)
        return fabfiles.read_gerber(path)

    def test_flashes_strokes_and_regions_come_out_in_millimetres(self):
        layer = self.read(gerber(
            "%ADD10C,0.500*%", "%ADD11R,2.000X1.000*%", "%ADD12O,3.000X1.000*%",
            flash(10, (1, 2)), flash(11, (4, 5), (6.5, 5)), flash(12, (9, 9)),
            line(10, (0, 0), (10, 0), (10, 3.25)),
            region(*rectangle(1, 1, 2, 3)),
        ))
        self.assertEqual([(item.x, item.y) for item in layer.flashes], [(1.0, 2.0), (4.0, 5.0), (6.5, 5.0), (9.0, 9.0)])
        self.assertEqual(layer.flashes[1].aperture.width, 2.0)
        self.assertEqual(layer.flashes[1].aperture.height, 1.0)
        self.assertEqual(layer.flashes[3].aperture.radius, 0.5)  # an obround is a box with fully rounded ends
        self.assertEqual(layer.strokes[0].points, [(0.0, 0.0), (10.0, 0.0), (10.0, 3.25)])
        self.assertEqual(layer.strokes[0].width, 0.5)
        self.assertEqual(layer.regions[0].box, (1.0, 1.0, 2.0, 3.0))
        self.assertEqual(layer.unknown, [])

    def test_inch_files_are_converted(self):
        layer = self.read("%FSLAX24Y24*%\n%MOIN*%\n%ADD10C,0.0500*%\nD10*\nX10000Y20000D03*\nM02*\n")
        self.assertAlmostEqual(layer.flashes[0].x, 25.4)
        self.assertAlmostEqual(layer.flashes[0].y, 50.8)
        self.assertAlmostEqual(layer.flashes[0].aperture.width, 1.27)

    def test_arcs_become_points_on_the_circle(self):
        layer = self.read(gerber("%ADD10C,0.100*%", "D10*", "X2000Y0D02*", "G75*", "G03*", "X0Y2000I-2000J0D01*"))
        points = layer.strokes[0].points
        self.assertEqual(points[0], (2.0, 0.0))
        self.assertEqual(points[-1], (0.0, 2.0))
        for x, y in points:
            self.assertAlmostEqual((x * x + y * y) ** 0.5, 2.0, places=6)
        self.assertGreater(len(points), 10)

    def test_the_macro_apertures_altium_describes_in_a_comment_are_rounded_rectangles(self):
        layer = self.read(gerber(
            "G04:AMPARAMS|DCode=20|XSize=1.016mm|YSize=0.889mm|CornerRadius=0.222mm|HoleSize=0mm|Usage=FLASHONLY|Rotation=90.000|XOffset=0mm|YOffset=0mm|HoleType=Round|Shape=RoundedRectangle|*",
            "%AMROUNDEDRECTD20*\n21,1,1.016,0.445,0,0,90.0*\n1,1,0.444,0.286,-0.222*\n%",
            "%ADD20ROUNDEDRECTD20*%",
            flash(20, (3, 3)),
        ))
        aperture = layer.flashes[0].aperture
        self.assertEqual((aperture.shape, aperture.width, aperture.height, aperture.radius, aperture.rotation), ("box", 1.016, 0.889, 0.222, 90.0))
        self.assertFalse(aperture.approximate)
        # turned by 90 degrees the pad is 0.889 wide and 1.016 high
        self.assertLess(fabfiles._flash_distance(layer.flashes[0], 3.0, 3.5), 0)
        self.assertGreater(fabfiles._flash_distance(layer.flashes[0], 3.5, 3.0), 0)

    def test_a_clear_object_is_kept_with_its_place_in_the_file(self):
        layer = self.read(gerber(region(*rectangle(0, 0, 4, 4)), region(*rectangle(1, 1, 2, 2), clear=True), region(*rectangle(6, 6, 7, 7))))
        self.assertEqual([(item.dark, item.order) for item in layer.regions], [(True, 1), (False, 2), (True, 3)])

    def test_a_file_that_is_no_gerber_is_refused(self):
        path = self.folder / "notes.GTL"
        path.write_text("just text")
        with self.assertRaises(fabfiles.FabFileError):
            fabfiles.read_gerber(path)


class DrillReaderTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())

    def read(self, name: str, text: str):
        path = self.folder / name
        path.write_text(text)
        return fabfiles.read_drill(path)

    def test_leading_zero_format_of_altium(self):
        holes = self.read("b-Plated.TXT", "M48\n;FILE_FORMAT=4:3\nMETRIC,LZ\n;TYPE=PLATED\nT01F00S00C0.500\n%\nT01\nX0009Y0029\nX0017\nX0131997Y0032\nM30\n")
        self.assertEqual([(hole.x, hole.y) for hole in holes], [(9.0, 29.0), (17.0, 29.0), (131.997, 32.0)])
        self.assertTrue(all(hole.plated and hole.diameter == 0.5 for hole in holes))

    def test_trailing_zero_format_and_decimal_points(self):
        holes = self.read("b.DRL", "M48\nMETRIC,TZ\nT1C0.8\n%\nT1\nX12500Y-3000\nX1.5Y2.25\nM30\n")
        self.assertEqual([(hole.x, hole.y) for hole in holes], [(12.5, -3.0), (1.5, 2.25)])

    def test_routed_and_drilled_slots(self):
        holes = self.read("b-Slots.TXT", "M48\n;FILE_FORMAT=4:3\nMETRIC,LZ\nT02F00S00C0.600\n%\nG90\nG05\nT02\nG00X0112925Y0041175\nM15\nG01Y0041875\nM16\nX001Y001G85X002Y001\nM17\nM30\n")
        self.assertEqual([(hole.x, hole.y, hole.x2, hole.y2) for hole in holes], [(112.925, 41.175, 112.925, 41.875), (10.0, 10.0, 20.0, 10.0)])
        self.assertTrue(all(hole.is_slot for hole in holes))

    def test_plating_comes_from_the_file_or_from_its_name(self):
        declared = self.read("holes.TXT", "M48\nMETRIC,LZ\n;TYPE=NON_PLATED\nT01C3.200\n%\nT01\nX0010Y0010\nM30\n")
        named = self.read("board-NonPlated.TXT", "M48\nMETRIC,LZ\nT01C3.200\n%\nT01\nX0010Y0010\nM30\n")
        plain = self.read("board.TXT", "M48\nMETRIC,LZ\nT01C3.200\n%\nT01\nX0010Y0010\nM30\n")
        self.assertEqual([declared[0].plated, named[0].plated, plain[0].plated], [False, False, True])

    def test_a_file_without_header_is_refused(self):
        path = self.folder / "pick.TXT"
        path.write_text("Designator Comment\nR1 10k\n")
        with self.assertRaises(fabfiles.FabFileError):
            fabfiles.read_drill(path)


class ReviewTests(unittest.TestCase):
    def test_a_sound_board_has_no_finding(self):
        report = BoardFiles().review()
        self.assertEqual(report["problems"], [])
        self.assertEqual(report["notes"]["board_size"], [20.0, 10.0])
        self.assertEqual(report["notes"]["outline_contours"], [[0.0, 0.0, 20.0, 10.0]])
        self.assertEqual(report["notes"]["smallest_annular_ring"], {"0.5 mm hole, bottom": 0.25, "0.5 mm hole, top": 0.25})
        self.assertEqual(report["notes"]["holes"], [{"diameter": 0.5, "kind": "round", "plating": "plated", "count": 1}])

    def test_a_filled_region_in_the_outline_file_is_found(self):
        board = BoardFiles()
        board.files["board.GKO"] = outline().replace("M02*", region(*rectangle(12, 2, 18, 8)) + "\nM02*")
        found = messages(board.review())
        self.assertEqual(len(found), 1)
        self.assertIn("filled region in the outline file", found[0])

    def test_an_open_outline_is_found_and_a_cut_out_is_counted(self):
        board = BoardFiles()
        corners = [(0, 0), (20, 0), (20, 10), (0, 10)]  # the fourth side is missing
        slot = [(4, 4), (8, 4), (8, 6), (4, 6), (4, 4)]
        board.files["board.GKO"] = gerber("%ADD10C,0.100*%", *[line(10, a, b) for a, b in zip(corners, corners[1:])], *[line(10, a, b) for a, b in zip(slot, slot[1:])])
        report = board.review()
        self.assertEqual(sorted(messages(report)), ["outline: contour not closed: 1 line end(s) meet here"] * 2)
        self.assertEqual(len(report["notes"]["outline_contours"]), 2)

    def test_a_thin_ring_on_one_layer_is_found(self):
        board = BoardFiles()
        board.files["board.GBL"] = gerber("%ADD10C,0.600*%", flash(10, (5, 5)))
        found = messages(board.review())
        self.assertEqual(found, ["drill: annular ring 0.050 mm round a 0.5 mm hole on the bottom copper"])
        self.assertEqual(messages(board.review(min_annular_ring=0.05)), [])

    def test_a_plated_hole_without_a_pad_is_found(self):
        board = BoardFiles()
        board.files["board-Plated.TXT"] = drill([(1, 5, 5), (1, 12, 5)], {1: 0.5})
        self.assertEqual(messages(board.review()), [
            "drill: plated hole 0.5 mm without a pad on the top copper",
            "drill: plated hole 0.5 mm without a pad on the bottom copper",
        ])

    def test_a_slot_is_measured_at_its_ends(self):
        board = BoardFiles()
        for name in ("board.GTL", "board.GBL"):
            board.files[name] = gerber("%ADD10C,1.000*%", "%ADD11O,2.400X1.200*%", flash(10, (5, 5)), flash(11, (12, 5)))
        board.files["board-Slots-Plated.TXT"] = drill([], {2: 0.6}, slots=[(2, 11.4, 5, 12.6, 5)])
        report = board.review()
        self.assertEqual(report["problems"], [])
        self.assertEqual(report["notes"]["smallest_annular_ring"]["0.6 mm slot, top"], 0.3)

    def test_paste_over_a_hole_is_found_and_paste_on_a_plated_slot_is_only_reported(self):
        board = BoardFiles()
        for name in ("board.GTL", "board.GBL"):
            board.files[name] = gerber("%ADD10C,1.000*%", "%ADD11O,2.400X1.200*%", "%ADD12R,3.000X2.000*%", flash(12, (5, 5)), flash(11, (12, 5)))
        board.files["board.GTP"] = gerber("%ADD11O,2.400X1.200*%", "%ADD12R,2.000X1.200*%", flash(12, (5, 5)), flash(11, (12, 5)))
        board.files["board-Slots-Plated.TXT"] = drill([], {2: 0.6}, slots=[(2, 11.4, 5, 12.6, 5)])
        report = board.review()
        self.assertEqual(messages(report), ["paste: top paste over a 0.5 mm hole: the paste goes into the hole"])
        self.assertEqual(report["notes"]["plated_slots_with_paste"], [[12.0, 5.0]])

    def test_paste_beside_a_hole_must_keep_its_distance(self):
        board = BoardFiles()
        board.files["board.GTP"] = gerber("%ADD12R,1.000X1.000*%", flash(12, (5.8, 5)))  # 0.05 mm from the hole edge
        self.assertEqual(messages(board.review()), ["paste: top paste 0.050 mm from a 0.5 mm hole: the paste goes into the hole"])
        board.files["board.GTP"] = gerber("%ADD12R,1.000X1.000*%", flash(12, (5.9, 5)))  # 0.15 mm
        self.assertEqual(messages(board.review()), [])

    def test_a_via_inside_a_pad_opening_is_found(self):
        board = BoardFiles()
        board.files["board.GTS"] = gerber("%ADD12R,3.000X2.000*%", flash(12, (5.6, 5)))
        self.assertEqual(messages(board.review()), ["mask: 0.5 mm via hole inside a top mask opening: it takes the solder of that pad"])

    def test_an_island_of_mask_over_the_via_clears_the_finding(self):
        board = BoardFiles()
        island = [(5 + 0.4 * x, 5 + 0.4 * y) for x, y in ((1, 0), (0.7, 0.7), (0, 1), (-0.7, 0.7), (-1, 0), (-0.7, -0.7), (0, -1), (0.7, -0.7))]
        board.files["board.GTS"] = gerber(region(*rectangle(3, 3.5, 7, 6.5)), region(*island, clear=True))
        self.assertEqual(messages(board.review()), [])
        # the same island drawn BEFORE the opening erases nothing
        board.files["board.GTS"] = gerber(region(*island, clear=True), region(*rectangle(3, 3.5, 7, 6.5)))
        self.assertEqual(len(messages(board.review())), 1)

    def test_an_opening_too_near_a_via_is_found_and_the_via_s_own_opening_is_counted(self):
        board = BoardFiles()
        board.files["board.GTS"] = gerber("%ADD12R,1.000X1.000*%", "%ADD13C,0.700*%", flash(12, (5.8, 5)), flash(13, (5, 5)))
        report = board.review()
        self.assertEqual(messages(report), ["mask: top mask opening 0.050 mm from a 0.5 mm via hole: no web of mask between pad and hole"])
        self.assertEqual(report["notes"]["via_holes_with_their_own_mask_opening"], {"top": 1})

    def test_large_holes_are_not_taken_as_vias(self):
        board = BoardFiles()
        board.files["board-Plated.TXT"] = drill([(1, 5, 5)], {1: 0.9})
        for name in ("board.GTL", "board.GBL"):
            board.files[name] = gerber("%ADD10C,1.800*%", flash(10, (5, 5)))
        board.files["board.GTS"] = gerber("%ADD12R,3.000X2.000*%", flash(12, (5.6, 5)))
        self.assertEqual(messages(board.review()), [])

    def test_missing_files_are_reported(self):
        board = BoardFiles()
        del board.files["board.GKO"], board.files["board-Plated.TXT"], board.files["board.GBL"]
        self.assertEqual(sorted(messages(board.review())), [
            "drill: no drill file in the folder",
            "files: no bottom copper file in the folder",
            "outline: no outline file (GKO or GM1) in the folder",
        ])

    def test_a_mechanical_layer_serves_as_outline_when_there_is_no_keep_out_file(self):
        board = BoardFiles()
        board.files["board.GM1"] = board.files.pop("board.GKO")
        report = board.review()
        self.assertEqual(report["problems"], [])
        self.assertTrue(report["files"]["layers"]["outline"].endswith("board.GM1"))


class CommandTests(unittest.TestCase):
    def run_command(self, *arguments):
        output = io.StringIO()
        with redirect_stdout(output):
            code = main(list(arguments))
        return code, output.getvalue()

    def test_the_command_prints_the_review_and_says_by_its_exit_code_whether_something_was_found(self):
        board = BoardFiles()
        code, text = self.run_command("fab", "review", str(board.write()))
        self.assertEqual(code, 0)
        self.assertIn("Board 20 x 10 mm, 0 cut-out contour(s)", text)
        self.assertIn("No finding.", text)
        board.files["board.GBL"] = gerber("%ADD10C,0.600*%", flash(10, (5, 5)))
        code, text = self.run_command("fab", "review", str(board.write()))
        self.assertEqual(code, 3)
        self.assertIn("[drill] annular ring 0.050 mm round a 0.5 mm hole on the bottom copper at (5, 5)", text)
        code, text = self.run_command("fab", "review", str(board.folder), "--min-ring", "0.05")
        self.assertEqual(code, 0)

    def test_json_output(self):
        code, text = self.run_command("fab", "review", str(BoardFiles().write()), "--json")
        report = json.loads(text)
        self.assertEqual(code, 0)
        self.assertEqual(report["problems"], [])
        self.assertEqual(report["limits"]["min_annular_ring"], 0.15)

    def test_a_folder_that_does_not_exist(self):
        code, _text = self.run_command("fab", "review", str(Path(tempfile.mkdtemp()) / "nothing"))
        self.assertEqual(code, 2)

    def test_an_agent_can_ask_for_the_review_over_mcp(self):
        from hwdesign import mcp_server

        board = BoardFiles()
        board.files["board.GTS"] = gerber("%ADD12R,3.000X2.000*%", flash(12, (5.6, 5)))
        workspace = Path(tempfile.mkdtemp())
        self.assertIn("fabrication_review", [tool["name"] for tool in mcp_server.TOOLS])
        found = mcp_server.call_tool("fabrication_review", {"folder": str(board.write())}, workspace)
        self.assertFalse(found["isError"])  # findings are a result, not a failure
        self.assertIn("via hole inside a top mask opening", found["content"][0]["text"])
        missing = mcp_server.call_tool("fabrication_review", {}, workspace)
        self.assertTrue(missing["isError"])


if __name__ == "__main__":
    unittest.main()
