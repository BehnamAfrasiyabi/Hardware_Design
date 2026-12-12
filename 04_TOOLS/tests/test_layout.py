"""The routing kit: a world built from a board, a searched and a drawn track, the plan as a board, its difference."""

from __future__ import annotations

import math
import unittest

from hwdesign import boardreview
from hwdesign.altium import pcbgeom

from .test_review_brief_flow import add_part, chip, make_board, track

try:
    import numpy  # noqa: F401

    from hwdesign.layout import entries, plan, route, world
except ImportError:  # pragma: no cover - the kit is optional
    route = None


def small_board() -> pcbgeom.Board:
    board = make_board()                                            # 40 x 30 mm
    chip(board, "R1", 8, 8, "A", "SIG")
    chip(board, "R2", 30, 20, "SIG", "B")
    chip(board, "C1", 19, 14, "X", "Y")                             # in the way of a straight line
    add_part(board, "P1", 8, 22, [("1", "SIG", 0, 0, 1.6, 1.6, 0.9), ("2", "GND", 2.54, 0, 1.6, 1.6, 0.9)], footprint="XH02")
    return board


@unittest.skipIf(route is None, "numpy is needed for the routing kit")
class RoutingKitTests(unittest.TestCase):
    def test_the_world_knows_the_board(self):
        board = small_board()
        router = world.build(board, clearance=0.25, default_width=0.25, edge_clearance=0.5)
        self.assertEqual(len(router.pads), 8)
        self.assertEqual(sorted(router.bodies), ["C1", "R1", "R2"])                  # the connector has no body between its pads
        column, row = router.cell(0.2, 15.0)
        self.assertEqual(router.owner[route.TOP, row, column], -1)                  # 0.2 mm from the edge: closed
        column, row = router.cell(20.0, 5.0)
        self.assertEqual(router.owner[route.TOP, row, column], 0)
        self.assertTrue(world.polygon_mask(router, [(10, 10), (20, 10), (20, 20), (10, 20)])[router.cell(15, 15)[1], router.cell(15, 15)[0]])

    def test_a_cut_out_is_closed(self):
        board = small_board()
        board.cutouts = [[(18, 3), (22, 3), (22, 7), (18, 7)]]
        router = world.build(board, edge_clearance=0.3)
        column, row = router.cell(20.0, 5.0)
        self.assertEqual(router.owner[route.BOTTOM, row, column], -1)

    def test_a_net_is_searched_and_the_plan_is_clean(self):
        board = small_board()
        router = world.build(board, clearance=0.25, default_width=0.25)
        result = router.route_net("SIG")
        self.assertEqual(result["failed"], [])
        self.assertEqual(result["connected"], 2)
        planned = plan.as_board(board, router)
        self.assertNotIn("SIG", boardreview.net_groups(planned))
        limits = {"clearance_min": 0.25, "track_width_min": 0.25, "fiducials_min": 0}
        report = boardreview.review_board(planned, limits)
        # the search ends a track on the copper of a pad: what is left to do is to bring it to the middle
        self.assertEqual({f["check"] for f in report["findings"] if f["severity"] == "error"}, {"pad_entry"})
        fixer = entries.Fixer(planned, clearance=0.25)
        self.assertEqual({row["status"] for row in fixer.fix_all()}, {"fixed"})
        self.assertNotIn("SIG", boardreview.net_groups(fixer.board))
        report = boardreview.review_board(fixer.board, limits)
        self.assertEqual([f["message"] for f in report["findings"] if f["severity"] == "error"], [])
        for _net, _layer, x1, y1, x2, y2, _width in router.tracks:                  # every segment straight or at 45 degrees
            angle = math.degrees(math.atan2(y2 - y1, x2 - x1)) % 45.0
            self.assertLess(min(angle, 45.0 - angle), 0.01)
        for piece in fixer.board.tracks:
            self.assertIsNotNone(entries.heading(piece.start, piece.end))

    def test_a_drawn_track_is_checked(self):
        board = small_board()
        router = world.build(board, clearance=0.25, default_width=0.25)
        pen = route.Pen(8.8, 8.0).go("E", x=12.0).go("NE", y=12.0)
        router.draw("SIG", route.TOP, pen.points, 0.3)
        self.assertEqual(len(router.tracks), 2)
        problems = router.draw("SIG", route.TOP, [(12.0, 14.0), (26.0, 14.0)], 0.3)     # straight through the pads of C1
        self.assertTrue(problems)
        self.assertEqual(len(router.tracks), 2)                                     # refused: nothing was added
        with self.assertRaises(ValueError):                                         # neither straight nor at 45 degrees
            router.draw("SIG", route.TOP, [(12.0, 20.0), (15.0, 21.0)], 0.3)

    def test_the_difference_keeps_what_is_already_there(self):
        board = small_board()
        track(board, "SIG", (8.8, 8.0), (12.0, 8.0), width=0.25)
        router = world.build(board, clearance=0.25, default_width=0.25, copper=True)
        self.assertEqual(plan.difference(board, router)["unchanged_tracks"], 1)
        router.add_track("SIG", route.TOP, [(12.0, 8.0), (14.0, 10.0)], 0.25)
        change = plan.difference(board, router)
        self.assertEqual((len(change["delete_tracks"]), len(change["place_tracks"]), change["unchanged_tracks"]), (0, 1, 1))
        rows = plan.payload(board, change["place_tracks"], [{"net": "SIG", "x": 14.0, "y": 10.0, "diameter": 1.0, "hole": 0.5}])
        self.assertAlmostEqual(rows["tracks"][0]["x1"], 12.0 / 0.0254, places=3)
        self.assertEqual(rows["tracks"][0]["layer"], "TopLayer")
        self.assertAlmostEqual(rows["vias"][0]["hole_size"], 0.5 / 0.0254, places=3)
        self.assertEqual((rows["tracks"][0]["net_name"], rows["vias"][0]["net"]), ("SIG", "SIG"))    # the two tools name the net differently
        self.assertNotIn("net_name", rows["vias"][0])

    def test_the_join_at_a_pad_has_no_odd_angle(self):
        joined = route.Router._join_end((59.07, 43.85), [(59.1, 43.9), (59.1, 50.0), (60.0, 50.9)])
        self.assertEqual(joined[0], (59.07, 43.85))
        self.assertAlmostEqual(joined[1][0], 59.1, places=3)                        # onto the line of the first leg
        self.assertAlmostEqual(joined[1][1] - joined[0][1], joined[1][0] - joined[0][0], places=3)   # by a 45 degree step
        self.assertEqual(route.Router._join_end((5.0, 5.0), [(5.0, 5.0), (6.0, 5.0)]), [(5.0, 5.0), (6.0, 5.0)])


class PlacementTests(unittest.TestCase):
    def test_a_part_moves_with_what_its_footprint_owns(self):
        from hwdesign.layout import place

        board = small_board()
        part = board.component("R1")                                                # at (8, 8), pads at 7.2 and 8.8
        board.tracks.append(pcbgeom.Track(net="", layer=33, start=(7.0, 8.6), end=(9.0, 8.6), width=0.15, component=part.index, in_polygon=False, keepout=False))
        part.drawn_box = (7.0, 7.4, 9.0, 8.6)
        planned = place.moved(board, {"R1": {"x": 20.0, "y": 10.0, "rotation": 90}, "C1": {"y": 20.0}})
        moved = planned.component("R1")
        self.assertEqual((moved.x, moved.y, moved.rotation), (20.0, 10.0, 90.0))
        self.assertEqual([(pad.name, pad.x, pad.y) for pad in moved.pads], [("1", 20.0, 9.2), ("2", 20.0, 10.8)])
        self.assertEqual(moved.drawn_box, (19.4, 9.0, 20.6, 11.0))
        line = next(track for track in planned.tracks if track.component == part.index)
        self.assertEqual((line.start, line.end), ((19.4, 9.0), (19.4, 11.0)))
        self.assertEqual(planned.component("C1").y, 20.0)
        self.assertEqual((part.x, part.y, part.pads[0].x), (8, 8, 7.2))             # the board given is as it was
        self.assertIn("SIG", boardreview.net_groups(planned))
        rows = place.payload(board, {"R1": {"x": 20.0, "y": 10.0, "rotation": 90}, "C1": {"y": 20.0}})
        self.assertEqual(rows[0], {"designator": "R1", "x": round(20.0 / 0.0254, 4), "y": round(10.0 / 0.0254, 4), "rotation": 90.0})
        self.assertNotIn("rotation", rows[1])
        with self.assertRaises(KeyError):
            place.moved(board, {"Q9": {"x": 1}})


class ConnectivityTests(unittest.TestCase):
    def test_a_missing_link_is_named(self):
        board = small_board()
        track(board, "SIG", (8.8, 8.0), (8.0, 8.8))
        track(board, "SIG", (8.0, 8.8), (8.0, 22.0))                                # R1.2 to P1.1, bottom to top: through the hole
        broken = boardreview.net_groups(board)
        self.assertEqual(broken["SIG"], [["P1.1", "R1.2"], ["R2.1"]])
        report = boardreview.review_board(board, {"fiducials_min": 0})
        self.assertIn("unrouted", {finding["check"] for finding in report["problems"]})
        board.pour_nets = ["SIG"]
        self.assertNotIn("SIG", boardreview.net_groups(board))

    def test_a_via_joins_the_layers(self):
        board = make_board()
        chip(board, "R1", 10, 10, "N", "A")
        chip(board, "R2", 20, 10, "B", "N")
        track(board, "N", (9.2, 10), (9.2, 14), layer=1)
        track(board, "N", (9.2, 14), (20.8, 14), layer=32)
        track(board, "N", (20.8, 14), (20.8, 10), layer=1)
        self.assertIn("N", boardreview.net_groups(board))
        board.vias.append(pcbgeom.Via("N", 9.2, 14, 1.0, 0.5, False, False))
        board.vias.append(pcbgeom.Via("N", 20.8, 14, 1.0, 0.5, False, False))
        self.assertNotIn("N", boardreview.net_groups(board))


if __name__ == "__main__":
    unittest.main()
