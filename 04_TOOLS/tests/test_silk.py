"""The silkscreen kit: text sizes, the surface a text must keep clear of, the designator placer."""

from __future__ import annotations

import unittest

from hwdesign import boardreview, geom2d
from hwdesign.altium import pcbgeom

from .test_review_brief_flow import add_part, chip, make_board, text, track

try:
    import numpy as np

    from hwdesign.layout import silk
except ImportError:  # pragma: no cover - the kit is optional
    silk = None


def overlap(first, second) -> bool:
    return first[0] < second[2] and second[0] < first[2] and first[1] < second[3] and second[1] < first[3]


def populated_board() -> pcbgeom.Board:
    """Two chips side by side, one upright, a connector at the lower edge and a via."""
    board = make_board()                                            # 40 x 30 mm
    chip(board, "R1", 10, 15, "A", "B")
    chip(board, "R2", 13.4, 15, "B", "C")
    part = add_part(board, "C1", 25, 15, [("1", "A", 0, -0.8, 1.0, 0.9, 0), ("2", "GND", 0, 0.8, 1.0, 0.9, 0)], footprint="0603_C")
    part.rotation = 90.0
    add_part(board, "P1", 20, 2.5, [("1", "A", -1.27, 0, 1.6, 1.6, 0.9), ("2", "GND", 1.27, 0, 1.6, 1.6, 0.9)], footprint="XH02")
    board.vias.append(pcbgeom.Via("B", 11.7, 17.0, 1.0, 0.5, True, True))
    return board


@unittest.skipIf(silk is None, "numpy is needed for the silkscreen kit")
class TextSizeTests(unittest.TestCase):
    def test_a_stroke_text_has_the_size_altium_gives_it(self):
        left, bottom, right, top = silk.stroke_extent("R1", 0.8, 0.15)
        self.assertAlmostEqual(right - left, 1.25, delta=0.25)                      # two characters of 0.8 mm
        self.assertAlmostEqual(top - bottom, 0.8 * 1.0 + 0.15, delta=0.12)
        wider = silk.stroke_extent("R10", 0.8, 0.15)
        self.assertGreater(wider[2] - wider[0], right - left + 0.4)
        self.assertEqual(silk.stroke_extent("  ", 1.0, 0.1)[1], -0.05)              # nothing but spaces still has a size

    def test_turning_and_placing(self):
        self.assertEqual(silk.rotate_box((0, 0, 4, 1), 90), (-1, 0, 0, 4))
        self.assertEqual(silk.rotate_box((0, 0, 4, 1), 180), (-4, -1, 0, 0))
        with self.assertRaises(ValueError):
            silk.rotate_box((0, 0, 4, 1), 45)
        for rotation in (0, 90, 180, 270):
            placed = silk.Text("C12", 0.8, 0.15, rotation, "default").at_centre(20.0, 10.0)
            box = placed.box
            self.assertAlmostEqual((box[0] + box[2]) / 2, 20.0, places=6)
            self.assertAlmostEqual((box[1] + box[3]) / 2, 10.0, places=6)
            self.assertEqual(placed.width > placed.depth, rotation % 180 == 0)
        self.assertAlmostEqual(silk.box_gap((0, 0, 1, 1), (2, 0, 3, 1)), 1.0)
        self.assertLess(silk.box_gap((0, 0, 2, 2), (1, 1, 3, 3)), 0)

    def test_a_polygon_is_filled_like_its_outline_says(self):
        raster = silk.Raster((0.0, 0.0, 10.0, 10.0), 0.1)
        corners = [(1.0, 1.0), (9.0, 2.0), (6.0, 5.0), (8.0, 9.0), (2.0, 7.0)]      # not convex
        mask = raster.empty()
        raster.polygon(mask, corners)
        wrong = 0
        for row in range(3, raster.rows, 7):
            for column in range(2, raster.columns, 5):
                point = (column * 0.1, row * 0.1)
                if geom2d.point_path_distance(point, corners + corners[:1]) > 0.11:  # away from the outline the answer is certain
                    wrong += bool(mask[row, column]) != geom2d.contains(corners, point)
        self.assertEqual(wrong, 0)
        self.assertAlmostEqual(mask.sum() * 0.01, 36.5, delta=0.5)                  # its area in square millimetres
        grown = raster.empty()
        raster.polygon(grown, corners, grow=0.5)
        self.assertGreater(grown.sum(), mask.sum())
        self.assertTrue((grown | ~mask).all())


@unittest.skipIf(silk is None, "numpy is needed for the silkscreen kit")
class SurfaceTests(unittest.TestCase):
    def setUp(self):
        self.board = populated_board()
        track(self.board, "", (30.0, 20.0), (36.0, 20.0), width=0.2, layer=33)     # a printed line
        text(self.board, "REV A", 30.0, 25.0)                                       # a printed title
        self.surface = silk.Surface(self.board, side="top")

    def test_what_a_text_must_keep_clear_of(self):
        problems = self.surface.problems
        self.assertEqual(problems((18.0, 22.0, 20.0, 23.0)), [])                    # free board
        self.assertTrue(any(reason.startswith("mask opening") for reason in problems((8.9, 15.6, 9.4, 16.2))))    # the corner of the pad of R1
        self.assertIn("under R1", problems((9.0, 14.8, 11.0, 15.2)))
        self.assertEqual([reason for reason in problems((9.9, 14.9, 10.1, 15.1), allow_bodies=("R1",)) if reason.startswith("under")], [])
        self.assertTrue(any(reason.startswith("edge") for reason in problems((0.1, 10.0, 1.5, 11.0))))
        self.assertTrue(any(reason.startswith("silk") for reason in problems((31.0, 20.1, 33.0, 21.0))))            # on the printed line
        self.assertTrue(any(reason.startswith("silk") for reason in problems((30.5, 25.2, 32.0, 25.6))))            # on the title
        self.assertTrue(any(reason.startswith("via hole") for reason in problems((11.5, 16.9, 12.0, 17.1))))
        self.assertEqual(problems((11.0, 17.6, 12.4, 17.9)), [])                    # on the pad of the tented via, clear of its hole

    def test_a_cut_out_is_an_edge(self):
        self.board.cutouts = [[(18, 21), (22, 21), (22, 24), (18, 24)]]
        surface = silk.Surface(self.board)
        self.assertTrue(any(reason.startswith("edge") for reason in surface.problems((18.5, 22.0, 20.0, 23.0))))

    def test_limits_and_open_parts(self):
        with self.assertRaises(KeyError):
            silk.Surface(self.board, limits={"silk_to_everything": 1})
        wide = silk.Surface(self.board, limits={"silk_to_edge": 2.0})
        self.assertTrue(any(reason.startswith("edge") for reason in wide.problems((1.0, 10.0, 1.5, 11.0))))
        opened = silk.Surface(self.board, open_parts=("R1",))
        self.assertNotIn("R1", opened.part_names)
        self.assertNotIn("under R1", opened.problems((9.9, 14.9, 10.1, 15.1)))
        self.assertEqual([entry.role for entry in silk.texts_of(self.board)], ["name"])


@unittest.skipIf(silk is None, "numpy is needed for the silkscreen kit")
class PlacerTests(unittest.TestCase):
    def test_designators_are_placed_beside_their_own_parts(self):
        board = populated_board()
        surface = silk.Surface(board)
        placer = silk.Placer(surface)
        result = placer.run(silk.designator_jobs(board))
        self.assertEqual(sorted(result), ["C1", "P1", "R1", "R2"])
        self.assertEqual(placer.failed, {})
        boxes = {name: placed.box for name, placed in result.items()}
        for name, box in boxes.items():
            self.assertEqual(surface.problems(box), [], name)
            own = surface.part_boxes[name]
            for other, other_box in surface.part_boxes.items():
                if other != name:
                    self.assertLessEqual(silk.box_gap(box, own), silk.box_gap(box, other_box) + 0.05, f"{name} against {other}")
            for other, other_box in boxes.items():
                if other != name:
                    self.assertFalse(overlap(box, other_box), f"{name} on {other}")
        self.assertEqual(result["C1"].rotation, 90)                                 # an upright part carries an upright name ...
        self.assertEqual(result["R1"].rotation % 180, 0)                            # ... a lying one a lying name
        self.assertEqual(result["R1"].height, 0.8)

    def test_designators_can_keep_their_angle(self):
        board = populated_board()
        text(board, "C1", 26.2, 14.0, component=2, designator=True, rotation=0.0)    # lies beside an upright part
        jobs = {job["key"]: job for job in silk.designator_jobs(board, rotations="keep")}
        self.assertEqual(jobs["C1"]["rotations"], (0,))
        placed = silk.Placer(silk.Surface(board)).run(jobs.values())
        self.assertEqual(placed["C1"].rotation, 0)
        payload = __import__("hwdesign.layout.plan", fromlist=["plan"]).silk_payload(board, silk.placements(placed))
        self.assertEqual(len(payload["designators"]), 4)
        self.assertTrue(payload["designators"][0]["set"].startswith("X="))
        self.assertNotIn("Rotation", payload["designators"][0]["set"])               # the bridge does not write the angle of a designator
        with self.assertRaises(ValueError):
            silk.designator_jobs(board, rotations="free")


    def test_the_plan_is_what_the_reviewer_reads(self):
        board = populated_board()
        placer = silk.Placer(silk.Surface(board))
        rows = silk.placements(placer.run(silk.designator_jobs(board)))
        self.assertEqual({row["key"] for row in rows}, {"C1", "P1", "R1", "R2"})
        planned = silk.with_texts(board, rows)
        report = boardreview.review_board(planned, {"fiducials_min": 0})
        self.assertEqual([finding["message"] for finding in report["findings"] if finding["check"].startswith(("silk", "designator"))], [])
        for row in rows:                                                            # the box planned is the box read back
            printed = next(entry for entry in planned.texts if entry.is_designator and entry.content == row["text"])
            corners = printed.box()
            seen = (min(p[0] for p in corners), min(p[1] for p in corners), max(p[0] for p in corners), max(p[1] for p in corners))
            for planned_value, seen_value in zip(row["box"], seen):
                self.assertAlmostEqual(planned_value, seen_value, delta=0.03)

    def test_a_name_keeps_a_word_space_and_a_text_without_room_is_reported(self):
        board = populated_board()
        surface = silk.Surface(board)
        first = silk.Placer(surface).run([silk.designator_job("R1")])["R1"]
        left, bottom, right, top = first.box
        heading = silk.Fixed((right + 0.2, bottom, right + 3.0, top), 0, "name", "P9")      # a name of another part on the same line
        moved = silk.Placer(surface, fixed=[heading]).run([silk.designator_job("R1")])["R1"]
        self.assertNotEqual(tuple(round(value, 2) for value in moved.box), tuple(round(value, 2) for value in first.box))
        gap = silk.Placer.reading_gap(moved.box, moved.rotation, heading.box, heading.rotation)
        self.assertTrue(gap is None or gap >= silk.Placer.WORD_SPACE_OTHER - 1e-6)

        crowded = make_board()
        chip(crowded, "R1", 20, 15, "A", "B")
        for index, (dx, dy) in enumerate([(-3.2, 0), (3.2, 0), (0, 1.9), (0, -1.9), (-3.2, 1.9), (3.2, 1.9), (-3.2, -1.9), (3.2, -1.9),
                                           (0, 3.8), (0, -3.8), (-3.2, 3.8), (3.2, 3.8), (-3.2, -3.8), (3.2, -3.8)]):
            add_part(crowded, f"C{index + 1}", 20 + dx, 15 + dy, [("1", "X", -0.8, 0, 1.4, 1.7, 0), ("2", "Y", 0.8, 0, 1.4, 1.7, 0)])
        placer = silk.Placer(silk.Surface(crowded))
        placer.run([silk.designator_job("R1")])
        self.assertEqual(sorted(placer.failed), ["R1"])
        with self.assertRaises(KeyError):
            silk.Placer(silk.Surface(crowded)).run([silk.designator_job("Q7")])


if __name__ == "__main__":
    unittest.main()
