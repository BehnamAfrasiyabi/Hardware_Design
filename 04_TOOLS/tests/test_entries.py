"""How a track meets a pad: what the review finds, and what the fixer and a small move of a part make of it."""

from __future__ import annotations

import unittest

from hwdesign import boardreview
from hwdesign.altium import pcbgeom
from hwdesign.layout import entries, place

from .test_review_brief_flow import add_part, chip, kinds, make_board, track

QUIET = {"fiducials_min": 0}


def rows_of(found):
    return [(row["kind"], row["pad"], row["offset"]) for row in found]


def routed(board, net):
    return [(piece.start, piece.end) for piece in board.tracks if piece.net == net and piece.component < 0]


def last_heading(board, net):
    piece = [piece for piece in board.tracks if piece.net == net][-1]
    return entries.heading(piece.start, piece.end)


class PadEntryReviewTests(unittest.TestCase):
    """R1 stands at (10, 10): its pad 2 of net B is 0.9 x 1.0 mm with its middle at (10.8, 10)."""

    def board(self):
        board = make_board()
        chip(board, "R1", 10, 10, "A", "B")
        return board

    def test_a_track_along_the_side_of_a_pad_is_off_its_middle(self):
        board = self.board()
        track(board, "B", (11.0, 10.4), (15.0, 10.4))
        self.assertEqual(rows_of(boardreview.pad_entries(board)), [("off_centre", "R1.2", 0.4)])
        report = boardreview.review_board(board, QUIET)
        self.assertEqual(kinds(report, "error"), ["pad_entry"])
        self.assertEqual(report["notes"]["pad_entries_off_the_middle"], {"segments": 1, "pads": 1})
        finding = next(finding for finding in report["findings"] if finding["check"] == "pad_entry")
        self.assertIn("0.40 mm off its middle", finding["message"])
        self.assertEqual((tuple(finding["at"]), finding["pad"]), ((10.8, 10), "R1.2"))

    def test_a_track_that_stops_before_the_middle_is_short_of_it(self):
        board = self.board()
        track(board, "B", (15.0, 10.0), (11.1, 10.0))
        self.assertEqual(rows_of(boardreview.pad_entries(board)), [("short_of_centre", "R1.2", 0.3)])
        self.assertIn("stops 0.30 mm short of the middle of pad R1.2", boardreview.review_board(board, QUIET)["findings"][0]["message"])
        track(board, "B", (11.1, 10.0), (10.8, 10.0))                 # the next piece carries it on to the middle
        self.assertEqual(boardreview.pad_entries(board), [])

    def test_from_the_front_the_side_and_at_45_degrees(self):
        for start in ((15.0, 10.0), (10.8, 14.0), (10.8, 6.0), (13.8, 13.0), (13.8, 7.0)):
            board = self.board()
            track(board, "B", start, (10.8, 10.0))
            self.assertEqual(boardreview.pad_entries(board), [], start)
            self.assertNotIn("pad_entry", kinds(boardreview.review_board(board, QUIET)))

    def test_a_bend_on_the_pad_is_an_entry_off_the_middle(self):
        board = self.board()
        track(board, "B", (15.0, 10.3), (11.5, 10.3))
        track(board, "B", (11.5, 10.3), (11.2, 10.0))                 # the bend lies on the copper of the pad
        track(board, "B", (11.2, 10.0), (10.8, 10.0))
        self.assertEqual([row["kind"] for row in boardreview.pad_entries(board)], ["off_centre"])

    def test_the_limit_can_be_switched_off(self):
        board = self.board()
        track(board, "B", (11.0, 10.4), (15.0, 10.4))
        report = boardreview.review_board(board, dict(QUIET, pad_entry_tolerance=0))
        self.assertEqual(kinds(report, "error"), [])
        self.assertNotIn("pad_entries_off_the_middle", report["notes"])

    def test_two_pads_of_one_part_that_overlap_are_one_land(self):
        board = make_board()
        add_part(board, "U1", 20, 15, [
            ("1", "VIN", 0.0, 0.0, 2.0, 1.5, 0),                     # the pad of one variant of a module
            ("1", "VIN", 0.6, 0.0, 2.0, 1.5, 0),                     # the pad of the other variant, 0.6 mm beside it
            ("2", "GND", 0.0, -4.0, 2.0, 1.5, 0),
        ], footprint="MODULE")
        for x in (20.0, 20.3, 20.6):                                  # either middle, or the middle of the land as a whole
            board.tracks.clear()
            track(board, "VIN", (x, 15.0), (x, 20.0))
            self.assertEqual(boardreview.pad_entries(board), [], x)
        board.tracks.clear()
        track(board, "VIN", (21.2, 15.0), (21.2, 20.0))
        found = boardreview.pad_entries(board)
        self.assertEqual(rows_of(found), [("off_centre", "U1.1", 0.6)])
        self.assertEqual((found[0]["at"], found[0]["area"]), ((20.6, 15.0), 3.9))     # measured from the nearest middle; the land is 2.6 x 1.5

    def test_a_pin_tied_to_its_thermal_pad_is_not_judged_and_a_large_pad_is_a_warning(self):
        board = make_board()
        add_part(board, "U2", 20, 15, [
            ("9", "GND", 0.0, 0.0, 3.0, 2.0, 0),                     # the thermal pad: 6 mm2
            ("4", "GND", -1.0, -1.7, 0.3, 0.8, 0),                    # a pin of the same net below it
            ("5", "OUT", 1.0, -1.7, 0.3, 0.8, 0),
        ], footprint="SON")
        track(board, "GND", (19.0, 13.3), (19.0, 14.5), width=0.25)  # the pin straight up into the thermal pad, 1.0 off its middle
        found = boardreview.pad_entries(board)
        self.assertEqual([(row["pad"], row["offset"], row["tie"]) for row in found], [("U2.9", 1.0, True)])
        report = boardreview.review_board(board, QUIET)
        self.assertNotIn("pad_entry", kinds(report))
        self.assertEqual(report["notes"]["pins_tied_to_a_large_pad"], 1)
        track(board, "GND", (21.0, 15.6), (25.0, 15.6), width=0.25)  # a track from elsewhere, 0.6 off the middle of the large pad
        report = boardreview.review_board(board, QUIET)
        self.assertEqual((kinds(report, "error"), kinds(report, "warning")), ([], ["designator_missing", "pad_entry"]))
        self.assertEqual(kinds(boardreview.review_board(board, dict(QUIET, pad_entry_large_pad=10.0)), "error"), ["pad_entry"])


class SidewaysStepTests(unittest.TestCase):
    def test_a_small_step_between_two_runs_is_reported(self):
        board = make_board()
        track(board, "N", (5.0, 5.0), (10.0, 5.0))
        track(board, "N", (10.0, 5.0), (10.3, 5.3))                   # a step of 0.3 mm
        track(board, "N", (10.3, 5.3), (15.0, 5.3))
        track(board, "M", (5.0, 9.0), (10.0, 9.0))
        track(board, "M", (10.0, 9.0), (12.0, 11.0))                  # a change of lane of 2 mm: not a small step
        track(board, "M", (12.0, 11.0), (17.0, 11.0))
        found = boardreview.jogs(board)
        self.assertEqual([(step["net"], step["offset"], step["at"], step["to"]) for step in found], [("N", 0.3, (10.0, 5.0), (10.3, 5.3))])
        self.assertEqual((found[0]["before"], found[0]["after"]), (5.0, 4.7))
        self.assertEqual(sorted(step["net"] for step in boardreview.jogs(board, 2.5)), ["M", "N"])
        report = boardreview.review_board(board, QUIET)
        self.assertEqual((kinds(report, "error"), kinds(report, "warning"), report["notes"]["sideways_steps"]), ([], ["jog"], 1))
        report = boardreview.review_board(board, dict(QUIET, jog_offset_max=0))
        self.assertEqual((kinds(report), "sideways_steps" in report["notes"]), ([], False))

    def test_a_step_that_ends_on_a_via_or_a_corner_is_none(self):
        board = make_board()
        track(board, "N", (5.0, 5.0), (10.0, 5.0))
        track(board, "N", (10.0, 5.0), (10.3, 5.3))
        track(board, "N", (10.3, 5.3), (15.0, 5.3))
        board.vias.append(pcbgeom.Via("N", 10.3, 5.3, 1.0, 0.5, False, False))      # the track changes layer where the step ends
        self.assertEqual(boardreview.jogs(board), [])
        corner = make_board()
        track(corner, "N", (5.0, 5.0), (10.0, 5.0))
        track(corner, "N", (10.0, 5.0), (10.3, 5.3))
        track(corner, "N", (10.3, 5.3), (10.3, 9.0))                  # the track turns: a rounded corner, not a step
        self.assertEqual(boardreview.jogs(corner), [])


class FixerTests(unittest.TestCase):
    def board(self):
        board = make_board()
        chip(board, "R1", 10, 10, "A", "B")
        track(board, "B", (15.0, 10.4), (11.0, 10.4))                 # along the upper side of pad R1.2
        return board

    def test_an_entry_along_the_side_is_drawn_to_the_middle(self):
        board = self.board()
        fixer = entries.Fixer(board, clearance=0.254)
        self.assertEqual(fixer.fix_all(), [{"pad": "R1.2", "side": "top", "status": "fixed", "removed": 1, "placed": 2, "why": ""}])
        self.assertEqual(routed(fixer.board, "B"), [((15.0, 10.4), (14.6, 10.0)), ((14.6, 10.0), (10.8, 10))])     # one bend, far from the pad
        self.assertEqual((len(fixer.deleted), len(fixer.placed)), (1, 2))
        self.assertEqual(boardreview.pad_entries(fixer.board), [])
        self.assertEqual(kinds(boardreview.review_board(fixer.board, QUIET), "error"), [])
        self.assertEqual(routed(board, "B"), [((15.0, 10.4), (11.0, 10.4))])       # the board given is as it was
        self.assertIsNone(entries.Fixer(fixer.board, clearance=0.254).fix_pad(fixer.board.pads[1], "top"))        # nothing left to correct

    def test_what_is_protected_or_large_is_left_and_named(self):
        fixer = entries.Fixer(self.board(), clearance=0.254, protect=["R1.2"])
        self.assertEqual(fixer.fix_all(), [{"pad": "R1.2", "side": "top", "status": "left", "why": "protected: left as it is drawn"}])
        self.assertEqual((fixer.deleted, fixer.placed), ([], []))
        coil = make_board()
        add_part(coil, "L1", 20, 15, [("1", "SW", -2.0, 0, 2.0, 3.0, 0), ("2", "OUT", 2.0, 0, 2.0, 3.0, 0)], footprint="IND")
        track(coil, "SW", (18.0, 16.2), (12.0, 16.2), width=0.5)
        left = entries.Fixer(coil, clearance=0.254, large_pad=5.0).fix_all()
        self.assertEqual((left[0]["status"], left[0]["why"]), ("left", "a large pad: its tracks are drawn by hand"))
        self.assertEqual(entries.Fixer(coil, clearance=0.254).fix_all()[0]["status"], "fixed")                    # every pad is tried unless a size is given

    def test_no_way_that_keeps_the_clearance_is_said_so(self):
        board = self.board()
        track(board, "X", (11.9, 5.0), (11.9, 10.05))                 # another net ends just under the line to the middle
        track(board, "X", (11.6, 10.75), (16.0, 10.75))               # and another runs above the track
        fixer = entries.Fixer(board, clearance=0.254)
        result = fixer.fix_all()
        self.assertEqual(result[0]["status"], "left")
        self.assertIn("no clean way to the middle for 1 track(s)", result[0]["why"])
        self.assertEqual(routed(fixer.board, "B"), [((15.0, 10.4), (11.0, 10.4))])

    def test_a_box_that_no_new_track_enters(self):
        fixer = entries.Fixer(self.board(), clearance=0.254, keep_out={"top": [(11.5, 9.0, 16.0, 10.2)]})         # the straight way in is closed
        self.assertEqual(fixer.fix_all()[0]["status"], "fixed")
        for start, end in routed(fixer.board, "B"):
            self.assertFalse(11.5 <= start[0] <= 16.0 and start[1] <= 10.2 + 0.15, (start, end))
        self.assertEqual(last_heading(fixer.board, "B"), 5)           # down and to the left, at 45 degrees into the middle
        self.assertEqual(boardreview.pad_entries(fixer.board), [])

    def test_a_pin_is_met_square_and_a_small_pad_may_be_met_at_45_degrees(self):
        chip_part = make_board()
        add_part(chip_part, "R9", 20, 15, [("1", "SIG", 0.0, 0.0, 1.0, 1.0, 0), ("2", "OTHER", 1.8, 0.0, 1.0, 1.0, 0)])
        track(chip_part, "SIG", (17.8, 17.5), (19.9, 15.4), width=0.25)                # comes at 45 degrees and lands beside the middle
        fixer = entries.Fixer(chip_part, clearance=0.2)
        self.assertEqual(fixer.fix_all()[0]["status"], "fixed")
        self.assertEqual(routed(fixer.board, "SIG"), [((17.8, 17.5), (17.8, 17.2)), ((17.8, 17.2), (20.0, 15.0))])
        self.assertEqual((last_heading(fixer.board, "SIG"), boardreview.jogs(fixer.board)), (7, []))              # one bend and no step
        pin = make_board()
        add_part(pin, "U1", 20, 15, [("1", "SIG", 0.0, 0.0, 0.3, 1.5, 0), ("2", "OTHER", 0.65, 0.0, 0.3, 1.5, 0)], footprint="SOP")
        track(pin, "SIG", (17.8, 17.5), (19.9, 15.4), width=0.25)
        fixer = entries.Fixer(pin, clearance=0.2)
        self.assertEqual(fixer.fix_all()[0]["status"], "fixed")
        self.assertEqual(last_heading(fixer.board, "SIG"), 0)         # the pad is five times as long as wide: met square across it
        self.assertEqual(boardreview.pad_entries(fixer.board), [])

    def test_a_branch_that_leaves_the_run_stays_joined(self):
        board = make_board()
        chip(board, "R1", 8, 8, "A", "SIG")
        chip(board, "R2", 30, 20, "SIG", "B")
        add_part(board, "P1", 8, 22, [("1", "SIG", 0, 0, 1.6, 1.6, 0.9), ("2", "GND", 2.54, 0, 1.6, 1.6, 0.9)], footprint="XH02")
        track(board, "SIG", (8.8, 8.0), (8.8, 20.5), width=0.25)      # R1.2 upward
        track(board, "SIG", (8.8, 20.5), (8.0, 21.3), width=0.25)     # a bend at the edge of the pad of P1.1
        track(board, "SIG", (8.0, 21.3), (8.0, 22.0), width=0.25)
        track(board, "SIG", (8.8, 19.0), (29.2, 19.0), width=0.25)    # a branch that leaves the run between its corners
        track(board, "SIG", (29.2, 19.0), (29.2, 20.0), width=0.25)
        self.assertEqual(rows_of(boardreview.pad_entries(board)), [("off_centre", "P1.1", 0.495)])
        fixer = entries.Fixer(board, clearance=0.25)
        self.assertEqual([(row["pad"], row["status"]) for row in fixer.fix_all()], [("P1.1", "fixed")])
        self.assertNotIn("SIG", boardreview.net_groups(fixer.board))                    # the shortest way would have left the branch behind
        self.assertTrue(any(start == (8.8, 8.0) and end[0] == 8.8 and end[1] >= 19.0 for start, end in routed(fixer.board, "SIG")))
        self.assertEqual(boardreview.pad_entries(fixer.board), [])

    def test_what_a_small_move_leaves_on_the_pads_is_tidied(self):
        board = make_board()
        chip(board, "R1", 10, 10, "A", "B")
        track(board, "B", (10.8, 10.0), (15.0, 10.0))
        moved = place.moved(board, {"R1": {"x": 9.88}})               # the part moved 0.12 mm along its track
        self.assertEqual(rows_of(boardreview.pad_entries(moved)), [("short_of_centre", "R1.2", 0.12)])
        fixer = entries.Fixer(moved, clearance=0.254)
        self.assertEqual(fixer.tidy(), {"swept": 0, "snapped": 1})
        self.assertEqual(routed(fixer.board, "B"), [((15.0, 10.0), (10.68, 10.0))])
        leftovers = make_board()
        chip(leftovers, "R1", 10, 10, "A", "B")
        track(leftovers, "B", (10.8, 10.0), (15.0, 10.0))
        track(leftovers, "B", (10.8, 10.0), (11.1, 10.3))             # the first piece of a track that now starts elsewhere
        track(leftovers, "B", (11.0, 10.0), (14.0, 10.0), width=0.2)  # a narrower piece under the track from end to end
        fixer = entries.Fixer(leftovers, clearance=0.254)
        self.assertEqual(fixer.tidy(), {"swept": 2, "snapped": 0})
        self.assertEqual((routed(fixer.board, "B"), len(fixer.deleted)), ([((10.8, 10.0), (15.0, 10.0))], 2))

    def test_tracks_and_a_via_drawn_by_hand_in_the_same_plan(self):
        board = make_board()
        chip(board, "R1", 10, 10, "A", "B")
        board.vias.append(pcbgeom.Via("B", 13.0, 10.3, 1.0, 0.5, False, False))
        track(board, "B", (10.8, 10.0), (12.7, 10.0))
        track(board, "B", (12.7, 10.0), (13.0, 10.3))
        fixer = entries.Fixer(board, clearance=0.254)
        self.assertEqual(fixer.cut("B", box=(12.0, 9.0, 14.0, 11.0)), 1)              # only the piece that lies inside the box
        self.assertEqual(fixer.cut("B"), 1)
        moved = fixer.move_via("B", (13.0, 10.3), (13.0, 10.0))
        self.assertEqual((moved.x, moved.y, board.vias[0].y), (13.0, 10.0, 10.3))
        drawn = fixer.draw("B", ["R1.2", (13.0, 10.0)], 0.3)          # a pad is named, a point is given
        self.assertEqual([(piece.start, piece.end) for piece in drawn], [((10.8, 10), (13.0, 10.0))])
        self.assertEqual(fixer.centre("R1.2"), (10.8, 10))
        self.assertEqual([(before.y, after.y) for before, after in fixer.moved_vias], [(10.3, 10.0)])
        self.assertEqual((len(fixer.deleted), len(fixer.placed)), (2, 1))
        self.assertEqual(boardreview.review_board(fixer.board, QUIET)["problems"], [])
        fixer.move_via("B", (13.0, 10.0), (13.5, 10.0))               # moved twice: still one row, from where it stood at first
        self.assertEqual([(before.x, before.y, after.x) for before, after in fixer.moved_vias], [(13.0, 10.3, 13.5)])
        with self.assertRaises(KeyError):
            fixer.move_via("B", (30.0, 10.0), (31.0, 10.0))
        with self.assertRaises(KeyError):
            fixer.centre("R7.1")

    def test_the_directions_and_the_ways_between_two_points(self):
        self.assertEqual([entries.heading((0, 0), end) for end in ((1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1), (0, -1), (1, -1))], list(range(8)))
        self.assertIsNone(entries.heading((0, 0), (3, 1)))
        self.assertIsNone(entries.heading((0, 0), (0, 0)))
        found = entries.paths((17.8, 17.5), (20.0, 15.0), list(range(8)), lambda direction: [1.0])
        shapes = [[entries.heading(start, end) for start, end in zip(points[:-1], points[1:])] for points in found]
        self.assertEqual(shapes, [[6, 7], [7, 6], [6, 7, 0], [0, 7, 6], [7, 6, 7]])
        self.assertEqual(entries.paths((0.0, 0.0), (3.0, 0.0), [0], lambda direction: [])[0], [(0.0, 0.0), (3.0, 0.0)])


class NudgeTests(unittest.TestCase):
    def board(self):
        board = make_board()
        chip(board, "R1", 10, 10, "A", "B")
        chip(board, "R2", 17, 10.3, "B", "C")
        track(board, "B", (16.2, 10.3), (11.0, 10.3))                 # from the middle of R2.1 to the side of R1.2, 0.3 above its middle
        return board

    def test_a_part_is_moved_onto_the_line_of_its_track(self):
        board = self.board()
        self.assertEqual(entries.part_cost(board, "R1"), (1, 0))
        self.assertEqual(entries.shifts_that_straighten(board, "R1"), [(0.0, 0.3)])
        alone = entries.Fixer(board, clearance=0.254)
        alone.fix_all()
        self.assertEqual(entries.part_cost(alone.board, "R1"), (0, 2))               # without the move: a step before the pad
        moved, moves, log = entries.nudge(board, ["R1", "Q7"], clearance=0.254, part_gap=0.6)      # a part that is not there is passed over
        self.assertEqual(moves, {"R1": {"x": 10.0, "y": 10.3}})
        self.assertEqual([(row["part"], row["dx"], row["dy"], row["before"], row["after"]) for row in log], [("R1", 0.0, 0.3, (0, 2), (0, 0))])
        self.assertEqual(board.component("R1").y, 10)                                 # the board given is as it was
        fixer = entries.Fixer(moved, clearance=0.254)
        fixer.fix_all()
        self.assertEqual(routed(fixer.board, "B"), [((16.2, 10.3), (10.8, 10.3))])   # one straight track from middle to middle
        report = boardreview.review_board(fixer.board, QUIET)
        self.assertEqual((report["problems"], boardreview.jogs(fixer.board)), ([], []))

    def test_a_neighbour_too_near_keeps_the_part_where_it_is(self):
        board = self.board()
        chip(board, "C9", 10, 11.4, "X", "Y")                         # 0.4 mm above R1: the move would leave 0.1 mm
        _moved, moves, log = entries.nudge(board, ["R1"], clearance=0.254, part_gap=0.6)
        self.assertEqual((moves, log), ({}, []))


if __name__ == "__main__":
    unittest.main()
