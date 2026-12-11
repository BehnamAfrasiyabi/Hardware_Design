"""Ground on two layers: regions of a mask, the model of the pours, a tie from a lone pad, the stitching pattern."""

from __future__ import annotations

import math
import unittest

from .test_review_brief_flow import chip, make_board, track

try:
    import numpy as np

    from hwdesign.layout import ground, route, silk, world
except ImportError:  # pragma: no cover - the kit is optional
    ground = None


def ringed_board():
    """A chip with a ground pad inside a closed ring of another net, and a second ground pad outside the ring."""
    board = make_board()                                            # 40 x 30 mm
    chip(board, "C1", 20, 15, "SIG", "GND")
    chip(board, "C2", 33, 6, "OTHER", "GND")
    for start, end in (((15, 10), (25, 10)), ((25, 10), (25, 20)), ((25, 20), (15, 20)), ((15, 20), (15, 10))):
        track(board, "RING", start, end, width=0.3)
    return board


@unittest.skipIf(ground is None, "numpy is needed for the routing kit")
class RegionTests(unittest.TestCase):
    def test_growing_and_shrinking(self):
        mask = np.zeros((9, 9), dtype=bool)
        mask[3:6, 3:6] = True
        self.assertEqual(int(ground.dilate(mask).sum()), 25)
        self.assertEqual(int(ground.erode(mask).sum()), 1)
        self.assertEqual(int(ground.erode(np.ones((4, 4), dtype=bool)).sum()), 4)   # the edge of the picture is empty beyond
        neck = np.zeros((7, 12), dtype=bool)
        neck[1:6, 1:5] = True
        neck[1:6, 7:11] = True
        neck[3, 5:7] = True                                                         # two fields joined by a neck of one cell
        opened = ground.dilate(ground.erode(neck, 1), 1) & neck
        self.assertFalse(opened[3, 5])
        self.assertTrue(opened[3, 2])

    def test_regions_without_scipy_are_those_with_it(self):
        generator = np.random.default_rng(7)
        mask = generator.random((60, 80)) > 0.55
        saved = ground._ndimage
        try:
            ground._ndimage = None
            labelled, count = ground.label_regions(mask)
        finally:
            ground._ndimage = saved
        self.assertTrue(((labelled > 0) == mask).all())
        # two cells that touch, corners included, carry one number; every number is one connected piece
        for dy, dx in ((0, 1), (1, 0), (1, 1), (1, -1)):
            first = labelled[: 60 - dy, max(-dx, 0) : 80 - max(dx, 0)]
            second = labelled[dy:, max(dx, 0) : 80 + min(dx, 0)]
            both = (first > 0) & (second > 0)
            self.assertTrue((first[both] == second[both]).all())
        pieces = 0
        seen = np.zeros(mask.shape, dtype=bool)
        for row, column in zip(*np.nonzero(mask)):
            if seen[row, column]:
                continue
            pieces += 1
            stack = [(row, column)]
            seen[row, column] = True
            while stack:
                r, c = stack.pop()
                for nr in (r - 1, r, r + 1):
                    for nc in (c - 1, c, c + 1):
                        if 0 <= nr < 60 and 0 <= nc < 80 and mask[nr, nc] and not seen[nr, nc]:
                            seen[nr, nc] = True
                            stack.append((nr, nc))
        self.assertEqual(count, pieces)
        if saved is not None:
            self.assertEqual(ground.label_regions(mask)[1], pieces)


@unittest.skipIf(ground is None, "numpy is needed for the routing kit")
class GroundTests(unittest.TestCase):
    def setUp(self):
        self.board = ringed_board()
        self.router = world.build(self.board, clearance=0.25, default_width=0.25, copper=True)

    def test_pads_the_plane_does_not_reach_are_named_and_tied(self):
        model = ground.model(self.router, self.board)
        self.assertEqual(sorted(model["isolated"]), ["C1.2", "C2.2"])               # nothing joins the top copper to the bottom plane yet
        self.assertGreater(int(model["main_bottom"].sum()), int(model["main_top"].sum()))
        tie = ground.tie_to_plane(self.router, self.board, "C1.2")
        self.assertIsNotNone(tie["via"])
        self.assertLessEqual(tie["length"], 6.0)
        via_x, via_y = tie["via"]
        self.assertTrue(15.3 < via_x < 24.7 and 10.3 < via_y < 19.7)                # inside the ring: the track cannot leave it
        self.assertTrue(ground.clear_of_solder(self.router, via_x, via_y))
        self.assertIn(("GND", via_x, via_y), [(via[0], round(via[1], 2), round(via[2], 2)) for via in self.router.vias])
        self.assertEqual(ground.model(self.router, self.board)["isolated"], ["C2.2"])
        again = ground.tie_to_plane(self.router, self.board, "C1.2")                # the via that is there serves
        self.assertTrue(again["reused"])

    def test_a_via_keeps_a_web_of_mask_to_a_pad(self):
        self.assertFalse(ground.clear_of_solder(self.router, 21.5, 15.0))           # 0.25 mm from the copper of C1.2
        self.assertTrue(ground.clear_of_solder(self.router, 22.2, 15.0))

    def test_stitching_ties_the_layers_in_a_regular_pattern(self):
        surface = silk.Surface(self.board)
        points = ground.stitch(self.router, self.board, surface, pitch=8.0, commit=True)
        self.assertGreaterEqual(len(points), 8)
        self.assertEqual(len(self.router.vias), len(points))
        for index, (x, y) in enumerate(points):
            self.assertTrue(1.3 <= x <= 38.7 and 1.3 <= y <= 28.7)
            for other_x, other_y in points[:index]:
                self.assertGreaterEqual(math.hypot(x - other_x, y - other_y), 2.0 - 1e-6)
            self.assertEqual(surface.problems((x - 0.5, y - 0.5, x + 0.5, y + 0.5)), [])     # clear of parts, print, openings and the edge
            for (ax, ay), (bx, by) in (((15, 10), (25, 10)), ((25, 10), (25, 20)), ((25, 20), (15, 20)), ((15, 20), (15, 10))):
                self.assertGreaterEqual(route._point_segment_distance(x, y, ax, ay, bx, by), 0.5 + 0.15 + 0.25 - 0.08)
        self.assertNotIn("C2.2", ground.model(self.router, self.board)["isolated"])  # the copper outside the ring now reaches the plane
        fewer = ground.stitch(world.build(self.board, clearance=0.25, default_width=0.25, copper=True), self.board, pitch=16.0)
        self.assertLess(len(fewer), len(points))

    def test_a_staggered_grid(self):
        points = ground.grid_points(0, 0, 16, 7, 8.0)
        self.assertEqual(points, [(0.0, 0.0), (8.0, 0.0), (16.0, 0.0), (4.0, 6.928), (12.0, 6.928)])


if __name__ == "__main__":
    unittest.main()
