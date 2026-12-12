"""Board geometry, the board review, the design brief and the state of a design run."""

from __future__ import annotations

import datetime
import json
import math
import struct
import tempfile
import unittest
from pathlib import Path

from hwdesign import boardreview, brief, flow, geom2d
from hwdesign.altium import pcbgeom
from hwdesign.geom2d import Shape

from .builders import _properties, _text_records, build_compound_file

UNITS = 10000.0 / 0.0254


def units(value_mm: float) -> int:
    return int(round(value_mm * UNITS))


# ----------------------------------------------------------------------------- a small board, in memory


def make_board() -> pcbgeom.Board:
    """A 40 x 30 mm board with its origin at the lower left corner and nothing on it."""
    return pcbgeom.Board(
        path="memory", origin_mil=(0.0, 0.0), outline=[(0, 0), (40, 0), (40, 30), (0, 30)], cutouts=[], nets=[], components=[],
        pads=[], vias=[], tracks=[], arcs=[], texts=[], regions=[], copper_layers=2, warnings=[],
    )


def add_part(board, designator, x, y, pads, footprint="0603_R", side="top", height=0.5, body=True):
    """``pads``: (name, net, dx, dy, width, height, hole) relative to the part."""
    component = pcbgeom.Component(index=len(board.components), designator=designator, footprint=footprint, side=side, x=x, y=y,
                                  rotation=0.0, height=height, has_body=body)
    board.components.append(component)
    for name, net, dx, dy, width, pad_height, hole in pads:
        pad = pcbgeom.Pad(component=component.index, owner=designator, name=name, net=net, x=x + dx, y=y + dy,
                          layer=74 if hole else (1 if side == "top" else 32), top=(width, pad_height), bottom=(width, pad_height),
                          hole=hole, shape_top=2, shape_bottom=2, rotation=0.0, plated=True)
        board.pads.append(pad)
        component.pads.append(pad)
    return component


def chip(board, designator, x, y, first_net, second_net):
    return add_part(board, designator, x, y, [("1", first_net, -0.8, 0, 0.9, 1.0, 0), ("2", second_net, 0.8, 0, 0.9, 1.0, 0)])


def track(board, net, start, end, width=0.3, layer=1):
    board.tracks.append(pcbgeom.Track(net=net, layer=layer, start=start, end=end, width=width, component=-1, in_polygon=False, keepout=False))


def text(board, content, x, y, component=-1, designator=False, height=0.8, stroke=0.15, rotation=0.0):
    width = len(content) * height * 0.9 + stroke
    board.texts.append(pcbgeom.Text(content=content, layer=33, component=component, x=x, y=y, height=height, rotation=rotation, stroke=stroke,
                                    is_designator=designator, is_comment=False, truetype=False, inverted=False, mirrored=False,
                                    box_width=width, box_height=height + stroke))


def kinds(report, severity=None):
    return sorted({finding["check"] for finding in report["findings"] if severity is None or finding["severity"] == severity})


class GeometryTests(unittest.TestCase):
    def test_distances(self):
        self.assertAlmostEqual(geom2d.segment_distance((0, 0), (10, 0), (5, 2), (5, 8)), 2.0)
        self.assertEqual(geom2d.segment_distance((0, 0), (10, 0), (5, -1), (5, 1)), 0.0)
        square = geom2d.rectangle((0, 0), 2, 2)
        self.assertTrue(geom2d.contains(square, (0.5, 0.5)))
        self.assertFalse(geom2d.contains(square, (1.5, 0.5)))
        self.assertAlmostEqual(geom2d.polygon_distance(square, geom2d.rectangle((4, 0), 2, 2)), 2.0)
        self.assertEqual(geom2d.polygon_distance(square, geom2d.rectangle((0, 0), 0.5, 0.5)), 0.0)

    def test_shapes(self):
        pad = Shape.pad((0, 0), 2.0, 1.0, 0.0, round_ends=False)
        via = Shape.circle((2.0, 0), 1.0)
        self.assertAlmostEqual(pad.distance(via), 0.5)
        wire = Shape.track((-5, 2), (5, 2), 0.4)
        self.assertAlmostEqual(pad.distance(wire), 1.3)
        turned = Shape.pad((0, 0), 2.0, 1.0, 90.0, round_ends=False)
        self.assertAlmostEqual(turned.box[3], 1.0, places=6)
        oval = Shape.pad((0, 0), 2.0, 1.0, 0.0, round_ends=True)
        self.assertAlmostEqual(oval.distance(Shape.circle((0, 2), 1.0)), 1.0)
        self.assertAlmostEqual(via.distance_to_path([(0, -5), (10, -5), (10, 5), (0, 5)]), 1.5)

    def test_arc_points_end_on_the_arc(self):
        points = geom2d.arc_points((0, 0), 2.0, 180.0, 270.0)
        self.assertAlmostEqual(points[0][0], -2.0)
        self.assertAlmostEqual(points[-1][1], -2.0)
        self.assertTrue(all(abs(math.hypot(x, y) - 2.0) < 1e-9 for x, y in points))


class BoardReviewTests(unittest.TestCase):
    def test_a_clean_board_has_no_findings(self):
        board = make_board()
        chip(board, "R1", 10, 10, "A", "B")
        chip(board, "R2", 14, 10, "B", "C")
        track(board, "B", (10.8, 10), (13.2, 10))
        text(board, "R1", 9.0, 11.2, component=0, designator=True)
        text(board, "R2", 13.0, 11.2, component=1, designator=True)
        report = boardreview.review_board(board, {"fiducials_min": 0})
        self.assertEqual(report["findings"], [])

    def test_vias_tracks_and_gaps(self):
        board = make_board()
        chip(board, "R1", 10, 10, "A", "B")
        chip(board, "R2", 12.6, 10, "C", "D")                      # 0.1 mm from R1
        chip(board, "C1", 39.0, 15, "A", "GND")                    # at the right edge
        board.vias.append(pcbgeom.Via("B", 10.8, 10.9, 0.6, 0.3, False, False))      # on the pad of R1.2
        track(board, "X", (10, 5), (10, 15), width=0.15)           # between the pads of R1, and narrow
        report = boardreview.review_board(board, {"via_hole_min": 0.5, "track_width_min": 0.254, "fiducials_min": 0})
        found = kinds(report, "error")
        for expected in ("via_hole", "via_at_pad", "track_width", "track_between_pads", "part_gap", "part_at_edge"):
            self.assertIn(expected, found)

    def test_corners_and_stray_segments(self):
        board = make_board()
        track(board, "N", (5, 5), (10, 5))
        track(board, "N", (10, 5), (10, 10))                       # right angle
        track(board, "N", (10, 10), (12, 12))
        track(board, "N", (12, 12), (11.95, 12.0))                 # stray piece that folds back: sharper than a right angle
        track(board, "N", (20, 5), (23, 6))                        # neither straight nor 45 degrees
        report = boardreview.review_board(board, {"fiducials_min": 0})
        self.assertEqual(report["notes"]["routing"]["right_angle_corners"], 1)
        self.assertEqual(report["notes"]["routing"]["acute_corners"], 1)
        self.assertGreaterEqual(report["notes"]["routing"]["off_angle_segments"], 1)
        self.assertIn("short_segment", kinds(report))


    def test_what_is_hidden_or_held_is_not_reported(self):
        board = make_board()
        add_part(board, "P1", 20, 15, [("1", "N", 0, 0, 2.0, 2.2, 0.9)], footprint="XH01")
        track(board, "N", (20.0, 15.0), (20.03, 13.9))             # a slanted join of 1.1 mm from the middle of the pad to its edge: inside the pad
        track(board, "N", (20.03, 13.9), (20.03, 8.0))
        track(board, "N", (20.03, 8.0), (20.1, 7.93))              # a jog of 0.1 mm, held at both ends
        track(board, "N", (20.1, 7.93), (20.1, 5.0))
        track(board, "N", (12.0, 6.0), (20.1, 6.0))                # ends on the middle of the last one: a T, and no stray piece
        routing = boardreview.review_board(board, {"fiducials_min": 0})["notes"]["routing"]
        self.assertEqual((routing["off_angle_segments"], routing["short_segments"]), (0, 0))
        track(board, "N", (30.0, 6.0), (30.0, 6.0002))             # a track of no length
        track(board, "N", (12.0, 6.0), (12.0, 6.15))               # a short piece whose far end hangs free
        report = boardreview.review_board(board, {"fiducials_min": 0})
        messages = [finding["message"] for finding in report["findings"] if finding["check"] == "short_segment"]
        self.assertEqual(len(messages), 2)
        self.assertTrue(any("track of no length" in message for message in messages))
        self.assertTrue(any("with a free end" in message for message in messages))

    def test_a_fiducial_under_the_rail_of_the_conveyor(self):
        board = make_board()                                       # 40 x 30 mm
        chip(board, "R1", 20, 15, "A", "B")
        mark = add_part(board, "FID1", 6, 4.4, [("1", "", 0, 0, 1.0, 1.0, 0)], footprint="FID", body=False)
        mark.pads[0].mask_expansion = 0.5                          # the opening reaches from 3.4 to 5.4 mm above the bottom edge
        limits = {"fiducials_min": 0, "rail_margin": 5.0, "rail_sides": ["bottom", "top"]}
        found = [finding["message"] for finding in boardreview.review_board(board, limits)["findings"] if finding["check"] == "conveyor_side"]
        self.assertEqual(len(found), 1)
        self.assertIn("fiducial FID1: the opening of its mark reaches to 3.40 mm from the bottom edge", found[0])
        mark.pads[0].y = mark.y = 6.2                              # the opening begins 5.2 mm from the edge
        self.assertEqual([f for f in boardreview.review_board(board, limits)["findings"] if f["check"] == "conveyor_side"], [])
        sides = {"fiducials_min": 0, "rail_margin": 5.0, "rail_sides": ["left", "right"]}
        self.assertEqual([f for f in boardreview.review_board(board, sides)["findings"] if f["check"] == "conveyor_side"], [])   # 5 mm from the left edge

    def test_a_corner_on_a_pad_is_not_a_corner(self):
        board = make_board()
        chip(board, "R1", 10, 10, "N", "B")
        track(board, "N", (5, 10), (9.2, 10))
        track(board, "N", (9.2, 10), (9.2, 15))
        report = boardreview.review_board(board, {"fiducials_min": 0})
        self.assertEqual(report["notes"]["routing"]["right_angle_corners"], 0)

    def test_clearance_and_its_exceptions(self):
        board = make_board()
        chip(board, "R1", 10, 10, "A", "B")
        track(board, "C", (5, 10.65), (15, 10.65), width=0.2)      # 0.05 mm above the pads
        limits = {"clearance_min": 0.2, "fiducials_min": 0}
        self.assertIn("clearance", kinds(boardreview.review_board(board, limits)))
        self.assertNotIn("clearance", kinds(boardreview.review_board(board, limits, exceptions={"R1": 0.04})))

    def test_pin_names_are_compared_with_nets(self):
        board = make_board()
        add_part(board, "P1", 20, 10, [("1", "GND", -2.54, 0, 1.6, 1.6, 0.9), ("2", "SCL_OUT", 0, 0, 1.6, 1.6, 0.9), ("3", "SDA_OUT", 2.54, 0, 1.6, 1.6, 0.9)], footprint="XH03")
        text(board, "GND", 16.5, 12.0, height=0.75)
        text(board, "SDA", 19.0, 12.0, height=0.75)                # stands at pin 2, which is SCL
        text(board, "SCL", 21.6, 12.0, height=0.75)
        report = boardreview.review_board(board, {"fiducials_min": 0})
        wrong = [finding["message"] for finding in report["findings"] if finding["check"] == "legend"]
        self.assertEqual(len(wrong), 2)
        self.assertIn("'SDA' is printed at pin 2 of P1", wrong[0] + wrong[1])
        board.texts[1].content, board.texts[2].content = "SCL", "SDA"
        self.assertNotIn("legend", kinds(boardreview.review_board(board, {"fiducials_min": 0})))

    def test_a_name_beside_a_part_without_that_net_is_left_alone(self):
        board = make_board()
        add_part(board, "P1", 20, 10, [("1", "NetP1_1", -1.27, 0, 1.6, 1.6, 0.9), ("2", "NetP1_2", 1.27, 0, 1.6, 1.6, 0.9)], footprint="XH02")
        text(board, "TX", 18.2, 12.0, height=0.75)
        self.assertNotIn("legend", kinds(boardreview.review_board(board, {"fiducials_min": 0})))

    def test_silkscreen(self):
        board = make_board()
        chip(board, "R1", 10, 10, "A", "B")
        chip(board, "R2", 10, 14, "C", "D")
        text(board, "R1", 9.0, 9.8, component=0, designator=True)           # on its own pads
        text(board, "R2", 8.9, 10.9, component=1, designator=True)          # between the two, nearer to R1
        report = boardreview.review_board(board, {"fiducials_min": 0})
        self.assertIn("silk_on_pad", kinds(report, "error"))
        self.assertIn("designator_ambiguous", kinds(report, "warning"))
        board.texts.pop()
        self.assertIn("designator_missing", kinds(boardreview.review_board(board, {"fiducials_min": 0})))

    def test_a_name_left_behind_by_a_moved_part_lies_on_its_outline(self):
        from hwdesign.layout import place

        board = make_board()
        point = add_part(board, "TP1", 20, 15, [("1", "VBAT", 0, 0, 1.5, 1.5, 0)], footprint="TP_1.5")
        corners = [(18.4, 13.4), (21.6, 13.4), (21.6, 16.6), (18.4, 16.6)]
        for start, end in zip(corners, corners[1:] + corners[:1]):                      # the outline of the part, in silk
            board.tracks.append(pcbgeom.Track(net="", layer=33, start=start, end=end, width=0.15, component=point.index, in_polygon=False, keepout=False))
        text(board, "VBAT", 22.3, 14.6)                                     # the name of the test point: a text of its own, beside it
        self.assertEqual(boardreview.review_board(board, {"fiducials_min": 0})["findings"], [])
        moved = place.moved(board, {"TP1": {"x": 20.8}})                    # the part moves 0.8 mm: its outline goes with it, the name stays
        report = boardreview.review_board(moved, {"fiducials_min": 0})
        self.assertEqual(kinds(report, "error"), ["silk_on_outline"])
        self.assertIn("text 'VBAT' is on the outline of TP1", report["findings"][0]["message"])
        board.tracks.append(pcbgeom.Track(net="", layer=33, start=(22.0, 14.5), end=(30.0, 14.5), width=0.15, component=-1, in_polygon=False, keepout=False))
        report = boardreview.review_board(board, {"fiducials_min": 0})      # a free line drawn through the text
        self.assertIn("text 'VBAT' is on a line of the silkscreen", report["findings"][0]["message"])

    def test_parts_inside_another_footprint_are_alternates(self):
        board = make_board()
        add_part(board, "U3", 20, 15, [(str(index), "", dx, dy, 1.5, 1.5, 1.0) for index, (dx, dy) in enumerate([(-8, -6), (8, -6), (8, 6), (-8, 6)], 1)], footprint="MODULE")
        chip(board, "R10", 20, 15, "A", "B")
        chip(board, "R11", 22.6, 15, "C", "D")
        report = boardreview.review_board(board, {"fiducials_min": 0})
        self.assertEqual(report["notes"]["parts_inside_another_footprint"], {"U3": ["R10", "R11"]})
        self.assertEqual([f["message"][:11] for f in report["findings"] if f["check"] == "part_gap"], ["R10 and R11"])

    def test_mechanics(self):
        board = make_board()
        add_part(board, "C2", 10, 10, [("1", "A", -1, 0, 1, 1, 0), ("2", "GND", 1, 0, 1, 1, 0)], height=11.0)
        add_part(board, "H1", 30, 20, [("1", "", 0, 0, 5.0, 5.0, 3.2)], footprint="HOLE", body=False)
        board.pads[-1].plated = False
        track(board, "A", (28, 20), (28, 25))                      # 2 mm from the centre of a 3.2 mm hole
        limits = {"height_zones": [{"name": "under the lid", "box": [0, 0, 40, 30], "max_height": 8.0}], "fiducials_min": 3, "testpoint_nets": ["A"]}
        report = boardreview.review_board(board, limits)
        found = kinds(report)
        for expected in ("height", "screw_head", "fiducials", "test_point"):
            self.assertIn(expected, found)

    def test_the_conveyor_needs_two_opposite_sides_free(self):
        board = make_board()                                       # 40 x 30 mm
        chip(board, "R1", 20, 15, "A", "B")                        # in the middle: every side free
        report = boardreview.review_board(board, {"rail_margin": 5.0, "fiducials_min": 0})
        self.assertNotIn("conveyor_side", kinds(report))
        self.assertEqual(report["notes"]["conveyor_sides_possible"], [["left", "right"], ["bottom", "top"]])
        chip(board, "R2", 3, 15, "A", "B")                         # in the left strip
        report = boardreview.review_board(board, {"rail_margin": 5.0, "fiducials_min": 0})
        self.assertEqual(report["notes"]["conveyor_sides_possible"], [["bottom", "top"]])
        named = boardreview.review_board(board, {"rail_margin": 5.0, "rail_sides": ["left", "right"], "fiducials_min": 0})
        self.assertEqual([f["message"][:2] for f in named["findings"] if f["check"] == "conveyor_side"], ["R2"])
        chip(board, "R3", 20, 3, "A", "B")                         # and one in the bottom strip: no pair is left
        report = boardreview.review_board(board, {"rail_margin": 5.0, "fiducials_min": 0})
        self.assertIn("conveyor_side", kinds(report, "error"))
        self.assertEqual(report["notes"]["free_strip_by_side"]["left"]["nearest_part"], "R2")
        add_part(board, "FID1", 1.5, 28, [("1", "", 0, 0, 1, 1, 0)], footprint="FIDUCIAL", body=False)
        self.assertEqual(boardreview.review_board(board, {"rail_margin": 5.0})["notes"]["free_strip_by_side"]["top"]["nearest_part"], "R1")

    def test_track_width_for_a_current(self):
        self.assertAlmostEqual(boardreview.required_track_width(1.0), 0.30, places=1)
        self.assertGreater(boardreview.required_track_width(3.0), boardreview.required_track_width(1.0) * 4)
        board = make_board()
        track(board, "+5V", (5, 5), (25, 5), width=0.3)
        report = boardreview.review_board(board, {"net_currents": {"+5V": 2.0}, "fiducials_min": 0})
        self.assertIn("track_current", kinds(report, "warning"))


# ----------------------------------------------------------------------------- the reader, on a file


def _pad_record(name: str, layer: int, net: int, component: int, x: float, y: float, size, hole: float, rotation: float) -> bytes:
    geometry = bytearray(110)
    geometry[0] = layer
    struct.pack_into("<H", geometry, 3, net)
    struct.pack_into("<H", geometry, 5, 0xFFFF)
    struct.pack_into("<H", geometry, 7, component)
    struct.pack_into("<9i", geometry, 13, units(x), units(y), units(size[0]), units(size[1]), units(size[0]), units(size[1]), units(size[0]), units(size[1]), units(hole))
    geometry[49:52] = bytes([2, 2, 2])
    struct.pack_into("<d", geometry, 52, rotation)
    geometry[60] = 1
    struct.pack_into("<i", geometry, 90, units(0.05))
    geometry[102] = 1
    blocks = [bytes([len(name)]) + name.encode("ascii"), b"\x00", b"\x03|&|0", b"\x00", bytes(geometry), b""]
    return b"\x02" + b"".join(struct.pack("<I", len(block)) + block for block in blocks)


def _single(record_type: int, body: bytes) -> bytes:
    return bytes([record_type]) + struct.pack("<I", len(body)) + body


def _track_record(layer: int, net: int, start, end, width: float, component: int = 0xFFFF) -> bytes:
    body = bytearray(45)
    body[0] = layer
    struct.pack_into("<HHH", body, 3, net, 0xFFFF, component)
    struct.pack_into("<5i", body, 13, units(start[0]), units(start[1]), units(end[0]), units(end[1]), units(width))
    return _single(4, bytes(body))


def _via_record(net: int, x: float, y: float, diameter: float, hole: float) -> bytes:
    body = bytearray(40)
    struct.pack_into("<H", body, 3, net)
    struct.pack_into("<4i", body, 13, units(x), units(y), units(diameter), units(hole))
    body[29], body[30] = 1, 32
    return _single(3, bytes(body))


def _text_record(content: str, layer: int, component: int, x: float, y: float, height: float, rotation: float, designator: bool) -> bytes:
    block = bytearray(252)
    block[0] = layer
    struct.pack_into("<H", block, 7, component)
    struct.pack_into("<3i", block, 13, units(x), units(y), units(height))
    struct.pack_into("<d", block, 27, rotation)
    struct.pack_into("<i", block, 36, units(0.15))
    block[41] = 1 if designator else 0
    struct.pack_into("<i", block, 115, -1)
    struct.pack_into("<2i", block, 124, units(2.0), units(1.0))
    string = bytes([len(content)]) + content.encode("ascii")
    return b"\x05" + struct.pack("<I", len(block)) + bytes(block) + struct.pack("<I", len(string)) + string


class BoardReaderTests(unittest.TestCase):
    def test_primitives_are_read_with_their_places(self):
        board_record = {
            "ORIGINX": "1000mil", "ORIGINY": "1000mil",
            "VX0": "1000mil", "VY0": "1000mil", "KIND0": "0",
            "VX1": "3000mil", "VY1": "1000mil", "KIND1": "0",
            "VX2": "3000mil", "VY2": "2000mil", "KIND2": "0",
            "VX3": "1000mil", "VY3": "2000mil", "KIND3": "0",
        }
        origin_mm = 25.4
        streams = {
            "Board6/Data": _text_records([board_record]),
            "Nets6/Data": _text_records([{"NAME": "GND"}, {"NAME": "SIG"}]),
            "Components6/Data": _text_records([{"SOURCEDESIGNATOR": "R1", "PATTERN": "0603_R", "X": "1500mil", "Y": "1500mil", "LAYER": "TOP", "ROTATION": "90", "HEIGHT": "20mil", "NAMEON": "TRUE"}]),
            "Pads6/Data": _pad_record("1", 1, 0, 0, origin_mm + 12.7, origin_mm + 11.9, (0.9, 1.0), 0.0, 90.0)
            + _pad_record("2", 1, 1, 0, origin_mm + 12.7, origin_mm + 13.5, (0.9, 1.0), 0.0, 90.0),
            "Vias6/Data": _via_record(0, origin_mm + 5.0, origin_mm + 5.0, 1.0, 0.5),
            "Tracks6/Data": _track_record(1, 1, (origin_mm + 12.7, origin_mm + 13.5), (origin_mm + 20.0, origin_mm + 13.5), 0.3)
            + _track_record(33, 0xFFFF, (origin_mm + 11.0, origin_mm + 11.0), (origin_mm + 14.4, origin_mm + 14.4), 0.15, component=0),
            "Texts6/Data": _text_record("R1", 33, 0, origin_mm + 15.0, origin_mm + 12.0, 0.8, 90.0, True),
        }
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "board.PcbDoc"
            path.write_bytes(build_compound_file(streams))
            board = pcbgeom.read_board(path)
            report = boardreview.review(path, {"fiducials_min": 0})
        self.assertEqual(board.warnings, [])
        self.assertEqual(board.size(), (50.8, 25.4))
        part = board.components[0]
        self.assertEqual((part.designator, part.side, part.x, part.y, part.rotation, part.height), ("R1", "top", 12.7, 12.7, 90.0, 0.508))
        self.assertEqual([(pad.name, pad.net, pad.x, pad.y) for pad in part.pads], [("1", "GND", 12.7, 11.9), ("2", "SIG", 12.7, 13.5)])
        self.assertAlmostEqual(part.pads[0].shape("top").box[2] - part.pads[0].shape("top").box[0], 1.0, places=6)    # turned by 90 degrees
        self.assertEqual((board.vias[0].net, board.vias[0].x, board.vias[0].diameter, board.vias[0].hole), ("GND", 5.0, 1.0, 0.5))
        self.assertEqual((board.tracks[0].net, board.tracks[0].start, board.tracks[0].end, board.tracks[0].width), ("SIG", (12.7, 13.5), (20.0, 13.5), 0.3))
        self.assertEqual(part.drawn_box, (11.0, 11.0, 14.4, 14.4))
        name = board.texts[0]
        self.assertEqual((name.content, name.is_designator, name.x, name.y, name.height, name.rotation), ("R1", True, 15.0, 12.0, 0.8, 90.0))
        self.assertEqual(report["board"]["parts"], 1)

    def test_an_arc_in_the_outline_becomes_corners(self):
        record = {"VX0": "0mil", "VY0": "100mil", "KIND0": "1", "CX0": "100mil", "CY0": "100mil", "R0": "100mil", "SA0": "180", "EA0": "270",
                  "VX1": "100mil", "VY1": "0mil", "KIND1": "0", "VX2": "500mil", "VY2": "0mil", "KIND2": "0", "VX3": "500mil", "VY3": "500mil", "KIND3": "0",
                  "VX4": "0mil", "VY4": "500mil", "KIND4": "0"}
        outline = pcbgeom._outline(record, lambda x, y: (round(x * 0.0254, 4), round(y * 0.0254, 4)))
        self.assertGreater(len(outline), 10)
        self.assertAlmostEqual(outline[0][0], 0.0)
        self.assertAlmostEqual(outline[0][1], 2.54)
        self.assertFalse(geom2d.contains(outline, (0.2, 0.2)))      # the rounded corner is cut off
        self.assertTrue(geom2d.contains(outline, (1.0, 1.0)))


# ----------------------------------------------------------------------------- brief and run


PRESETS = {"small": {"limits": {"via_hole_min": 0.5}, "decisions": {"fabrication.via": {"value": "0.5 mm hole", "note": "stated"}}}}


class BriefTests(unittest.TestCase):
    def test_a_new_brief_is_open_and_a_preset_only_proposes(self):
        new = brief.new_brief("demo", "small", PRESETS)
        report = brief.check(new, "pcb")
        self.assertFalse(report["ready"])
        self.assertEqual([row["id"] for row in report["proposed"]], ["fabrication.via"])
        self.assertEqual(len(report["open"]), len(brief.DECISIONS) - 1)
        self.assertEqual(brief.review_limits(new), {"via_hole_min": 0.5})
        with self.assertRaises(brief.BriefError):
            brief.new_brief("demo", "unknown", PRESETS)

    def test_the_schematic_can_start_before_the_board_is_decided(self):
        new = brief.new_brief("demo", "", {})
        for identifier, stage, _question, _limits in brief.DECISIONS:
            if stage == "schematic":
                brief.set_decision(new, identifier, value="agreed")
        self.assertTrue(brief.check(new, "schematic")["ready"])
        self.assertFalse(brief.check(new, "pcb")["ready"])

    def test_decisions_are_closed_in_three_ways(self):
        new = brief.new_brief("demo", "small", PRESETS)
        brief.set_decision(new, "power.battery", status="not_applicable")
        brief.set_decision(new, "interfaces.pin_allocation", status="designer", note="free for the best layout")
        brief.set_decision(new, "product.function", value="logs sensors")
        self.assertEqual(brief.confirm(new, ["fabrication.via"]), ["fabrication.via"])
        report = brief.check(new, "pcb")
        self.assertEqual(report["counts"]["decided"], 2)
        self.assertEqual([row["id"] for row in report["designer"]], ["interfaces.pin_allocation"])
        with self.assertRaises(brief.BriefError):
            brief.set_decision(new, "product.quantity", status="decided")
        with self.assertRaises(brief.BriefError):
            brief.set_decision(new, "no.such.decision", value="x")

    def test_a_decision_with_a_number_wants_its_limit(self):
        new = brief.new_brief("demo", "", {})
        brief.set_decision(new, "fabrication.clearance", value="0.254 mm")
        self.assertEqual(brief.check(new, "pcb")["limits_missing"], [{"id": "fabrication.clearance", "limit": "clearance_min"}])
        brief.set_limit(new, "clearance_min", 0.254)
        self.assertEqual(brief.check(new, "pcb")["limits_missing"], [])
        with self.assertRaises(brief.BriefError):
            brief.set_limit(new, "no_such_limit", 1)

    def test_it_is_written_and_read_back(self):
        new = brief.new_brief("demo", "small", PRESETS)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "brief.json"
            brief.save(new, path)
            again = brief.load(path)
            self.assertEqual(again["decisions"]["fabrication.via"]["status"], "proposed")
            path.write_text(json.dumps({"something": 1}), encoding="utf-8")
            with self.assertRaises(brief.BriefError):
                brief.load(path)
        self.assertIn("| `fabrication.via`", brief.render_brief(new))

    def test_every_limit_named_by_a_decision_exists(self):
        for identifier, _stage, _question, limits in brief.DECISIONS:
            for limit in limits:
                self.assertIn(limit, boardreview.DEFAULT_LIMITS, identifier)

    def test_the_presets_of_the_repository_are_valid(self):
        for name, preset in brief.load_presets().items():
            for limit in preset.get("limits", {}):
                self.assertIn(limit, boardreview.DEFAULT_LIMITS, name)
            for identifier in preset.get("decisions", {}):
                self.assertIn(identifier, brief.BY_ID, name)


class FlowTests(unittest.TestCase):
    def test_nothing_is_passed_before_the_start(self):
        state = flow.new_state("demo")
        with self.assertRaises(flow.FlowError):
            flow.record(state, "sheets_drawn", "passed", "ten sheets")
        flow.record(state, "brief_closed", "passed", "brief check: ready", when="2026-01-01T08:00:00")
        flow.record(state, "start_given", "passed", "'start the design'", when="2026-01-01T09:00:00")
        flow.record(state, "sheets_drawn", "passed", "ten sheets", when="2026-01-01T11:00:00")
        self.assertTrue(flow.passed(state, "sheets_drawn"))
        self.assertEqual(flow.status(state)["next"]["gate"], "parts_in_library")

    def test_a_gate_needs_evidence(self):
        state = flow.new_state("demo")
        with self.assertRaises(flow.FlowError):
            flow.record(state, "brief_closed", "passed", "  ")
        with self.assertRaises(flow.FlowError):
            flow.record(state, "no_such_gate", "passed", "x")

    def test_times_and_reopening(self):
        state = flow.new_state("demo")
        first = datetime.datetime(2026, 1, 1, 8, 0, 0)
        clock = iter((first + datetime.timedelta(hours=hour)).isoformat() for hour in range(40))
        for gate in flow.GATE_IDS[: flow.GATE_IDS.index("in_sync") + 1]:
            flow.record(state, gate, "passed", "shown", when=next(clock))
        report = flow.status(state)
        self.assertEqual(report["started"], "2026-01-01T09:00:00")
        self.assertEqual(report["hours_from_start_to_reviewed_board"], 15.0)
        self.assertEqual(report["durations"][0], {"stage": "library", "hours": 2.0})
        self.assertEqual(report["next"]["gate"], "handed_over")
        reopened = flow.reopen_after(state, "routed", "a connector changed its pin order")
        self.assertEqual(reopened[0], "routed")
        self.assertIn("in_sync", reopened)
        self.assertEqual(flow.status(state)["next"]["gate"], "routed")
        self.assertIsNone(flow.status(state)["hours_from_start_to_reviewed_board"])
        self.assertIn("NEXT: routed", flow.render_status(flow.status(state)))

    def test_every_gate_belongs_to_a_stage_once(self):
        self.assertEqual(len(flow.GATE_IDS), len(set(flow.GATE_IDS)))
        self.assertEqual(flow.STAGES, ["brief", "library", "schematic", "placement", "routing", "silkscreen", "review", "handover"])


if __name__ == "__main__":
    unittest.main()
