"""Tracks brought to the middle of the pads they end on: the correction of a routed board, as a plan.

The engineer's rule (``boardreview.pad_entries``): a track meets a pad from the front, from the side or at 45
degrees and ends in the middle of the pad; it does not run along the side of a part, and no bend lies where its
copper touches the pad. A board that was routed to "any point of the pad copper" is corrected pad by pad:

    fixer = Fixer(board, clearance=0.254, exceptions={"U5": 0.15})
    report = fixer.fix_all()                # per pad: "fixed", or "left" with the reason
    fixer.board                              # the board as it will be: review it before anything is drawn
    fixer.deleted, fixer.placed              # the difference for the live board

For each track that touches a pad off its middle, the piece from a corner before the pad is taken up and drawn
again with at most three segments on the 45-degree grid: straight on when the line already points at the centre,
one 45-degree bend when the bend stays clear of the pad, else a 45-degree step and a straight entry (the way the
engineer corrects it by hand). Of the corners before the pad the one is used that leaves the fewest bends. A
candidate is taken only if it keeps the clearance to every other net and to the board edge, meets no other
pad of its own net off the middle, and passes through every point where something else of the net is joined to
the pieces it replaces (a branch that leaves the run between its corners). What cannot be drawn this way is
left and named: there a part has to move, or the track is drawn by hand in the same plan (``cut``, ``draw``,
``move_via``).

A step drawn well is still a step. Before the tracks are corrected, the parts are put where their tracks are
straight: ``nudge`` tries, for each small part named, the moves that put a pad on the line of its track
(``shifts_that_straighten``) and keeps one that leaves fewer corners, the clearance and the gap to the
neighbours; a group of parts that has to shift together is moved by the designer (``place.moved``).
"""

from __future__ import annotations

import dataclasses
import math
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from .. import boardreview, geom2d
from . import place
from ..altium import pcbgeom
from ..altium.pcbdoc import LAYER_BOTTOM, LAYER_MULTI, LAYER_TOP
from ..geom2d import Grid, Point, Shape

SQRT_HALF = math.sqrt(0.5)
DIRECTIONS = ((1.0, 0.0), (SQRT_HALF, SQRT_HALF), (0.0, 1.0), (-SQRT_HALF, SQRT_HALF), (-1.0, 0.0), (-SQRT_HALF, -SQRT_HALF), (0.0, -1.0), (SQRT_HALF, -SQRT_HALF))
MINIMUM_SEGMENT = 0.15      # mm: no piece shorter than this is drawn
ENTRY_EXTRA = (0.35, 0.2, 0.6, 0.05, 1.0)   # mm of straight track before the pad, beyond what keeps the bend clear of it
BEND_CLEAR = (0.15, 0.05)   # mm between the copper of a bend and the pad; the second is tried where the first leaves no room
HAIR = 0.02                 # mm: a track that misses the line to a centre by less is drawn straight to the centre
LONG_PAD = 1.8              # a pad at least this many times as long as it is wide is a pin: met along or across, not at 45 degrees


def heading(start: Point, end: Point) -> Optional[int]:
    """Which of the eight directions a segment runs in (0: +x, 2: +y, counter-clockwise), or None off the 45-degree grid."""
    dx, dy = end[0] - start[0], end[1] - start[1]
    length = math.hypot(dx, dy)
    if length < 1e-6:
        return None
    angle = math.degrees(math.atan2(dy, dx)) % 360.0
    index = int(round(angle / 45.0)) % 8
    return index if abs(((angle - index * 45.0 + 180.0) % 360.0) - 180.0) <= 1.0 else None


def _key(point: Point) -> Tuple[float, float]:
    return (round(point[0], 3), round(point[1], 3))


def _solve(first: int, second: int, dx: float, dy: float) -> Optional[Tuple[float, float]]:
    """Lengths along two directions that add up to (dx, dy)."""
    ax, ay = DIRECTIONS[first]
    bx, by = DIRECTIONS[second]
    determinant = ax * by - ay * bx
    if abs(determinant) < 1e-9:
        return None
    return ((dx * by - dy * bx) / determinant, (ax * dy - ay * dx) / determinant)


def paths(anchor: Point, centre: Point, first: Sequence[int], entry_lengths, minimum: float = MINIMUM_SEGMENT) -> List[List[Point]]:
    """Every way from ``anchor`` to ``centre`` with one, two or three segments on the 45-degree grid and 45-degree bends.

    ``first``: the directions the first segment may take; ``entry_lengths(direction)``: lengths to try for the last
    segment of a three-segment path.
    """
    found: List[List[Point]] = []
    dx, dy = centre[0] - anchor[0], centre[1] - anchor[1]
    direct = heading(anchor, centre)
    span = math.hypot(dx, dy)
    if direct is not None and direct in first and span >= 0.02:
        # the end is put exactly on the centre; the anchor may lie a hair off the line (pads of a pitch in mils against
        # tracks on a metric grid): up to HAIR, and never more than half a degree off the grid
        miss = boardreview.line_offset(centre, anchor, (anchor[0] + DIRECTIONS[direct][0], anchor[1] + DIRECTIONS[direct][1]))
        if miss <= min(HAIR, span * math.tan(math.radians(0.5))):
            found.append([anchor, centre])
    for one in first:
        for turn in (-1, 1):
            two = (one + turn) % 8
            lengths = _solve(one, two, dx, dy)
            if lengths and lengths[0] >= minimum and lengths[1] >= minimum:
                found.append([anchor, (anchor[0] + lengths[0] * DIRECTIONS[one][0], anchor[1] + lengths[0] * DIRECTIONS[one][1]), centre])
    for last in range(8):
        for length in entry_lengths(last):
            target = (centre[0] - length * DIRECTIONS[last][0], centre[1] - length * DIRECTIONS[last][1])
            for middle in ((last - 1) % 8, (last + 1) % 8):
                for one in first:
                    if (middle - one) % 8 not in (1, 7):
                        continue
                    lengths = _solve(one, middle, target[0] - anchor[0], target[1] - anchor[1])
                    if lengths and lengths[0] >= minimum and lengths[1] >= minimum:
                        bend = (anchor[0] + lengths[0] * DIRECTIONS[one][0], anchor[1] + lengths[0] * DIRECTIONS[one][1])
                        found.append([anchor, bend, target, centre])
    return found


class Fixer:
    """Plans the correction of the pad entries of a board. The board given is not changed: ``self.board`` is the plan."""

    def __init__(self, board: pcbgeom.Board, clearance: float = 0.2, exceptions: Optional[Dict[str, float]] = None, tolerance: float = 0.1,
                 edge: float = 0.3, protect: Iterable[str] = (), depth: int = 3, large_pad: float = 0.0,
                 keep_out: Optional[Dict[str, Sequence[Tuple[float, float, float, float]]]] = None) -> None:
        """``protect``: pads ("R1.1") that are left as they are, with the track drawn to them; ``large_pad``: pads of at
        least this area (mm2) are left to the designer (a wide supply track into a large pad is drawn by hand); 0: every
        pad is tried. ``keep_out``: ``{"top": [(left, bottom, right, top), ...], "bottom": [...]}``: boxes no new track
        enters, such as the ground under a radio module, whose pads a track must reach from outside."""
        self.board = dataclasses.replace(board, tracks=list(board.tracks), vias=list(board.vias))
        self.clearance = clearance
        self.exceptions = dict(exceptions or {})
        self.tolerance = tolerance
        self.edge = edge
        self.protect = set(protect)
        self.depth = depth
        self.large_pad = large_pad
        self.deleted: List[pcbgeom.Track] = []
        self.placed: List[pcbgeom.Track] = []
        self.moved_vias: List[Tuple[pcbgeom.Via, pcbgeom.Via]] = []      # (as it stood, as it is planned)
        self._grid: Dict[int, Grid] = {}
        self._dead: set = set()
        self._index: Dict[int, int] = {}
        self._via_index: Dict[Tuple[int, int], int] = {}
        self._edges = [path for path in [board.outline] + list(board.cutouts) if path and len(path) >= 3]
        self._keep_out: Dict[int, List[Shape]] = {LAYER_TOP: [], LAYER_BOTTOM: []}
        for side, boxes in (keep_out or {}).items():
            for left, low, right, high in boxes:
                self._keep_out[LAYER_TOP if side == "top" else LAYER_BOTTOM].append(
                    Shape(polygon=[(left, low), (right, low), (right, high), (left, high)]))
        for layer, side in ((LAYER_TOP, "top"), (LAYER_BOTTOM, "bottom")):
            grid = Grid(2.0)
            for shape, item in boardreview._copper(self.board, side):
                index = grid.add(shape, item)
                if item["kind"] == "track":
                    self._index[id(item["track"])] = index
                elif item["kind"] == "via":
                    self._via_index[(layer, id(item["via"]))] = index
            self._grid[layer] = grid

    # ------------------------------------------------------------ the board as it is planned
    def _routed(self, layer: int, net: str) -> List[pcbgeom.Track]:
        return [track for track in self.board.tracks
                if track.layer == layer and track.net == net and track.component < 0 and not track.in_polygon and not track.keepout]

    def _remove(self, track: pcbgeom.Track) -> None:
        for index, other in enumerate(self.board.tracks):
            if other is track:
                del self.board.tracks[index]
                break
        if id(track) in self._index:
            self._dead.add((track.layer, self._index[id(track)]))
        if any(track is other for other in self.placed):
            self.placed = [other for other in self.placed if other is not track]
        else:
            self.deleted.append(track)

    def _add(self, net: str, layer: int, start: Point, end: Point, width: float) -> pcbgeom.Track:
        track = pcbgeom.Track(net=net, layer=layer, start=(round(start[0], 4), round(start[1], 4)), end=(round(end[0], 4), round(end[1], 4)),
                              width=width, component=-1, in_polygon=False, keepout=False)
        self.board.tracks.append(track)
        self.placed.append(track)
        self._index[id(track)] = self._grid[layer].add(track.shape(), {"kind": "track", "net": net, "owner": "", "name": f"track {net}", "track": track})
        return track

    def _restore(self, track: pcbgeom.Track, was_placed: bool) -> None:
        self.board.tracks.append(track)
        if id(track) in self._index:
            self._dead.discard((track.layer, self._index[id(track)]))
        if was_placed:
            self.placed.append(track)
        else:
            self.deleted = [other for other in self.deleted if other is not track]

    def _pieces(self, net: str) -> int:
        """In how many groups the tracks alone join the pads of a net (a pour is not counted: it may fill differently)."""
        board = self.board
        alone = dataclasses.replace(
            board, pour_nets=[], pads=[pad for pad in board.pads if pad.net == net], tracks=[track for track in board.tracks if track.net == net],
            vias=[via for via in board.vias if via.net == net], arcs=[arc for arc in board.arcs if arc.net == net],
            fills=[fill for fill in board.fills if fill.net == net], regions=[region for region in board.regions if region.net == net],
        )
        return len(boardreview.net_groups(alone).get(net, [None]))

    # ------------------------------------------------------------------------- measures
    @staticmethod
    def _touches(shape: Shape, start: Point, end: Point, width: float) -> bool:
        """Whether the middle strip of a track lies on a pad: how ``boardreview.pad_entries`` judges it."""
        core = Shape.track(start, end, min(width, boardreview.ENTRY_CORE))
        return shape.box_gap(core) == 0 and shape.distance(core) == 0

    def _aimed(self, track: pcbgeom.Track, centre: Point) -> bool:
        return (boardreview.line_offset(centre, track.start, track.end) <= self.tolerance
                and geom2d.point_segment_distance(centre, track.start, track.end) <= self.tolerance)

    def _clear(self, shape: Shape, net: str, layer: int) -> bool:
        if any(shape.box_gap(area) == 0 and shape.distance(area) == 0 for area in self._keep_out[layer]):
            return False
        grid = self._grid[layer]
        for index in grid.near(shape, self.clearance):
            if (layer, index) in self._dead:
                continue
            other_shape, other = grid.items[index]
            if other["net"] and other["net"] == net:
                continue
            allowed = min(self.clearance, self.exceptions.get(other["owner"], self.clearance))
            if shape.distance(other_shape) < allowed - 1e-4:
                return False
        return all(shape.distance_to_path(path) >= self.edge - 1e-4 for path in self._edges)

    def _edge_of_pad(self, shape: Shape, centre: Point, direction: int) -> float:
        """How far the pad reaches from its centre against ``direction``: where a track coming that way crosses its edge."""
        ux, uy = DIRECTIONS[direction]
        low, high = 0.0, 0.02
        while shape.distance(Shape.circle((centre[0] - high * ux, centre[1] - high * uy), 0.002)) == 0 and high < 20.0:
            low, high = high, high * 2.0
        for _ in range(24):
            middle = (low + high) / 2.0
            if shape.distance(Shape.circle((centre[0] - middle * ux, centre[1] - middle * uy), 0.002)) == 0:
                low = middle
            else:
                high = middle
        return high

    def _landing(self, point: Point, net: str, side: str, but: pcbgeom.Pad) -> Optional[Point]:
        """The centre of another pad or of a via of the net that this point lies on."""
        dot = Shape.circle(point, 0.002)
        for pad in self.board.pads:
            if pad is not but and pad.net == net and pad.on_side(side) and pad.shape(side).distance(dot) == 0:
                return (pad.x, pad.y)
        for via in self.board.vias:
            if via.net == net and via.shape().distance(dot) == 0:
                return (via.x, via.y)
        return None

    def _kept(self, track: pcbgeom.Track, side: str) -> bool:
        """Whether a track ends on a protected pad: it is part of what was drawn there by hand and is not taken up."""
        if not self.protect:
            return False
        for pad in self.board.pads:
            if f"{pad.owner}.{pad.name}" in self.protect and pad.net == track.net and pad.on_side(side):
                shape = pad.shape(side)
                if any(shape.distance(Shape.circle(end, 0.002)) == 0 for end in (track.start, track.end)):
                    return True
        return False

    # --------------------------------------------------------------------- one pad
    def _anchors(self, tracks: List[pcbgeom.Track], removed: List[pcbgeom.Track], start: Point, net: str, side: str, pad: pcbgeom.Pad, width: float):
        """Corners before the pad, the nearest first: ``(point, heading into it or None, branch headings, more to remove, old corners left)``.

        The walk goes outward along the track while it is a plain run of the same width: it stops at a junction, at
        a pad or a via, and at a free end.
        """
        found = []
        extra: List[pcbgeom.Track] = []
        node = start
        came = None                      # heading of the piece between this node and the pad, pointing to the pad
        corners: List[int] = []          # for each anchor: 1 when the old track bends there
        for _ in range(self.depth + 1):
            landing = self._landing(node, net, side, pad)
            others = [track for track in tracks if not any(track is gone for gone in removed + extra)
                      and (_key(track.start) == _key(node) or _key(track.end) == _key(node)) and track.length() >= 0.01]
            if landing is not None:
                found.append((landing, None, [], list(extra)))
                corners.append(0)
                break
            if len(others) != 1:
                branches = [heading(node, track.end if _key(track.start) == _key(node) else track.start) for track in others]
                found.append((node, None, [branch for branch in branches if branch is not None], list(extra)))
                corners.append(0)
                break
            following = others[0]
            far = following.end if _key(following.start) == _key(node) else following.start
            into = heading(far, node)
            found.append((node, into, [], list(extra)))
            corners.append(1 if came is not None and into is not None and into != came else 0)
            if into is None or abs(following.width - width) > 1e-6 or self._kept(following, side):
                break
            extra.append(following)
            node, came = far, into
        # corners of the old track that stay when the anchor of that index is used: those beyond it
        return [anchor + (sum(corners[index + 1:]),) for index, anchor in enumerate(found)]

    def _joints(self, pieces: List[pcbgeom.Track], gone: List[pcbgeom.Track], anchor: Point, tracks: List[pcbgeom.Track], pad: pcbgeom.Pad,
                side: str, shape: Shape) -> List[Point]:
        """Where something else of the net is joined to pieces that are to be taken up.

        The end of another track that lies on one of them (a branch that leaves a run between its corners), and the
        middle of a via or of another pad whose copper they pass over. What is drawn instead has to pass through
        every one of these points, or the net would fall apart. Not counted: what is joined at the anchor (the new
        track starts there), and the end of a track that lies on a pad or a via (that copper joins it).
        """
        points: List[Point] = []
        lands = [(other.shape(side), (other.x, other.y), other is pad) for other in self.board.pads if other.net == pad.net and other.on_side(side)]
        lands += [(via.shape(), (via.x, via.y), False) for via in self.board.vias if via.net == pad.net]
        own = [land for land, _centre, is_pad in lands if is_pad or land.distance(shape) == 0]      # the pad, and a twin that overlaps it

        def add(point: Point) -> None:
            if math.hypot(point[0] - anchor[0], point[1] - anchor[1]) > 0.005 and not any(
                    math.hypot(point[0] - known[0], point[1] - known[1]) <= 0.005 for known in points):
                points.append(point)

        for piece in pieces:
            core = Shape.track(piece.start, piece.end, min(piece.width, boardreview.ENTRY_CORE))
            for other in tracks:
                if other.length() < 0.01 or any(other is one for one in gone):
                    continue
                for end in (other.start, other.end):
                    if geom2d.point_segment_distance(end, piece.start, piece.end) <= 0.005:
                        dot = Shape.circle(end, 0.002)
                        if not any(land.distance(dot) == 0 for land, _centre, _is_pad in lands):
                            add(end)
            for land, centre, _is_pad in lands:
                if any(land is mine for mine in own):
                    continue
                if land.box_gap(core) == 0 and land.distance(core) == 0:
                    add(centre)
        return points

    def _candidate(self, pad: pcbgeom.Pad, side: str, shape: Shape, anchor: Point, into: Optional[int], branches: List[int], width: float,
                   others: List[Tuple[Shape, Point]], joints: Sequence[Point] = ()):
        """The best way from an anchor to the middle of the pad: ``(slant, bends, swerve, length, points)`` or None.

        ``slant`` is 1 for a 45-degree entry into a long pad (the pin of a connector or of an IC): such a pad is met
        along its length or square across it wherever that can be drawn, and at 45 degrees only when nothing else can.
        ``joints``: points the way has to pass through (``_joints``).
        """
        layer = LAYER_TOP if side == "top" else LAYER_BOTTOM
        centre = (pad.x, pad.y)
        size = pad.top if (side == "top" or pad.layer != LAYER_MULTI) else pad.bottom
        long_pad = min(size) > 0 and max(size) / min(size) >= LONG_PAD
        if into is not None:
            first = [into, (into + 1) % 8, (into - 1) % 8]
        else:
            first = [direction for direction in range(8) if all(min((direction - branch) % 8, (branch - direction) % 8) >= 2 for branch in branches)]
        for bend_clear in BEND_CLEAR:
            def entry_lengths(direction: int) -> List[float]:
                reach = self._edge_of_pad(shape, centre, direction) + min(width, boardreview.ENTRY_CORE) / 2.0 + bend_clear
                return [reach + extra for extra in ENTRY_EXTRA]

            best = None
            for points in paths(anchor, centre, first, entry_lengths):
                segments = list(zip(points[:-1], points[1:]))
                if any(min(geom2d.point_segment_distance(joint, start, end) for start, end in segments) > 0.005 for joint in joints):
                    continue
                good = True
                for index, (start, end) in enumerate(segments):
                    copper = Shape.track(start, end, width)
                    core = Shape.track(start, end, min(width, boardreview.ENTRY_CORE))
                    if index < len(segments) - 1 and shape.distance(core) < bend_clear:
                        good = False
                        break
                    for other_shape, other_centre in others:
                        if other_shape.box_gap(core) == 0 and other_shape.distance(core) == 0 and not (
                                boardreview.line_offset(other_centre, start, end) <= self.tolerance
                                and geom2d.point_segment_distance(other_centre, start, end) <= self.tolerance):
                            good = False
                            break
                    if not good or not self._clear(copper, pad.net, layer):
                        good = False
                        break
                if not good:
                    continue
                headings = [heading(start, end) for start, end in segments]
                # each piece against the one before it; the first against the run that comes into the anchor, where there is one
                earlier = [into] + headings[:-1] if into is not None else headings[:-1]
                later = headings if into is not None else headings[1:]
                turns = [((after - before + 4) % 8) - 4 for before, after in zip(earlier, later) if before is not None and after is not None]
                bends = sum(1 for turn in turns if turn)
                swerve = abs(sum(turns))            # a step keeps its heading (0); a hump or a rounded corner turns the track
                length = sum(math.hypot(end[0] - start[0], end[1] - start[1]) for start, end in segments)
                slant = 1 if long_pad and headings[-1] is not None and headings[-1] % 2 else 0
                if best is None or (slant, bends, swerve, length) < best[:4]:
                    best = (slant, bends, swerve, length, points)
            if best is not None:
                return best
        return None

    def fix_pad(self, pad: pcbgeom.Pad, side: str) -> Optional[dict]:
        """Correct the entries of one pad on one side. None: nothing to correct; else ``{"pad", "side", "status", ...}``."""
        layer = LAYER_TOP if side == "top" else LAYER_BOTTOM
        shape = pad.shape(side)
        centre = (pad.x, pad.y)
        name = f"{pad.owner}.{pad.name}"
        tracks = self._routed(layer, pad.net)
        touching = [track for track in tracks if track.length() >= 0.01 and self._touches(shape, track.start, track.end, track.width)]
        bad = [track for track in touching if not self._aimed(track, centre)]
        if not bad:
            return None
        if name in self.protect:
            return {"pad": name, "side": side, "status": "left", "why": "protected: left as it is drawn"}
        width, height = pad.top if (side == "top" or pad.layer != LAYER_MULTI) else pad.bottom
        if self.large_pad and width * height >= self.large_pad:
            return {"pad": name, "side": side, "status": "left", "why": "a large pad: its tracks are drawn by hand"}

        def on_pad(point: Point, width: float) -> bool:
            return shape.distance(Shape.circle(point, min(width, boardreview.ENTRY_CORE))) == 0

        hidden = [track for track in touching if on_pad(track.start, track.width) and on_pad(track.end, track.width)]
        others = [(other.shape(side), (other.x, other.y)) for other in self.board.pads if other is not pad and other.net == pad.net and other.on_side(side)]
        plans = []
        failed = []
        for track in bad:
            if any(track is piece for piece in hidden):
                continue
            ends = [end for end in (track.start, track.end) if not on_pad(end, track.width)]
            arms = []
            for end in ends:
                best = None
                for anchor, into, branches, extra, corners_left in self._anchors(tracks, hidden + bad, end, pad.net, side, pad, track.width):
                    joints = self._joints([track] + extra, hidden + bad + extra, anchor, tracks, pad, side, shape)
                    if len(ends) == 2:              # a track that crosses the pad: each half keeps what is joined on its side
                        far = ends[1] if end is ends[0] else ends[0]
                        joints = [joint for joint in joints if math.hypot(joint[0] - end[0], joint[1] - end[1]) <= math.hypot(joint[0] - far[0], joint[1] - far[1])]
                    candidate = self._candidate(pad, side, shape, anchor, into, branches, track.width, others, joints)
                    if candidate is None:
                        continue
                    cost = (candidate[0], candidate[1] + corners_left, candidate[2], len(extra), candidate[3])
                    if best is None or cost < best[0]:
                        best = (cost, candidate[4], extra)
                arms.append(best)
            if ends and all(arm is not None for arm in arms):
                plans.append((track, arms))
            else:
                failed.append(track)
        if not plans and failed:
            return {"pad": name, "side": side, "status": "left", "why": f"no clean way to the middle for {len(failed)} track(s): a part has to move or the track to be drawn by hand"}
        removed: List[Tuple[pcbgeom.Track, bool]] = []

        def take(track: pcbgeom.Track) -> None:
            if not any(track is gone for gone, _was_placed in removed):
                removed.append((track, any(track is other for other in self.placed)))
                self._remove(track)

        pieces_before = self._pieces(pad.net)
        placed = []
        for track, arms in plans:
            take(track)
            for _cost, points, extra in arms:
                for piece in extra:
                    take(piece)
                for start, end in zip(points[:-1], points[1:]):
                    placed.append(self._add(pad.net, layer, start, end, track.width))
        if not failed:
            for piece in hidden:
                take(piece)
        if self._pieces(pad.net) > pieces_before:
            # the track that was taken up also joined another pad: drawn anew to this pad alone, it would cut the net
            for track in placed:
                self._remove(track)
            for track, was_placed in removed:
                self._restore(track, was_placed)
            return {"pad": name, "side": side, "status": "left", "why": "the track also joins other pads: drawn to the middle of this one it would leave them apart; "
                    "put the pads on one line (move a part) or draw the track by hand"}
        return {"pad": name, "side": side, "status": "fixed" if not failed else "partly", "removed": len(removed), "placed": len(placed),
                "why": f"{len(failed)} track(s) left as they were" if failed else ""}

    def fix_all(self, pads: Optional[Iterable[str]] = None, rounds: int = 3) -> List[dict]:
        """Correct every pad that has an entry off its middle (or the pads named). Returns one row per pad and side touched."""
        wanted = set(pads) if pads is not None else None
        report: Dict[Tuple[str, str], dict] = {}
        for _ in range(rounds):
            changed = False
            flagged = {(row["pad"], row["side"]) for row in boardreview.pad_entries(self.board, self.tolerance)}
            for pad in list(self.board.pads):
                name = f"{pad.owner}.{pad.name}"
                for side in ("top", "bottom"):
                    if (name, side) not in flagged or (wanted is not None and name not in wanted):
                        continue
                    result = self.fix_pad(pad, side)
                    if result is None:
                        continue
                    earlier = report.get((name, side))
                    if result["status"] in ("fixed", "partly"):
                        changed = True
                        if earlier and earlier["status"] in ("fixed", "partly"):
                            result["removed"] += earlier["removed"]
                            result["placed"] += earlier["placed"]
                    report[(name, side)] = result
            if not changed:
                break
        self.tidy()
        return [report[key] for key in sorted(report)]

    def tidy(self) -> Dict[str, int]:
        """What is left on the pads after tracks were drawn anew or a part was moved a little.

        ``swept``: a piece that lies on one pad and ends where nothing else is (the first piece of a track that now
        starts elsewhere), or lies under another track from end to end, is taken up. ``snapped``: a track whose line
        passes through the middle of a pad and whose end lies a little before or beyond it (the part moved along the
        track) is drawn to the middle exactly, where the clearance allows it.
        """
        swept = snapped = 0
        for layer in (LAYER_TOP, LAYER_BOTTOM):
            for net in sorted({track.net for track in self.board.tracks if track.net}):
                tracks = self._routed(layer, net)
                for track in tracks:
                    if any(self._kept(track, side) for side in ("top", "bottom")):
                        continue
                    under = any(other is not track and not any(other is gone for gone in self.deleted)
                                and other.width >= track.width - 1e-6 and other.length() > track.length() + 1e-6
                                and all(geom2d.point_segment_distance(end, other.start, other.end) <= 0.005 for end in (track.start, track.end))
                                for other in self._routed(layer, net))
                    if under:
                        self._remove(track)
                        swept += 1
        for task in ("sweep", "snap"):
            for side, layer in (("top", LAYER_TOP), ("bottom", LAYER_BOTTOM)):
                for pad in list(self.board.pads):
                    if not pad.net or not pad.on_side(side) or f"{pad.owner}.{pad.name}" in self.protect:
                        continue
                    shape = pad.shape(side)
                    centre = (pad.x, pad.y)

                    def on(point: Point) -> bool:
                        return shape.distance(Shape.circle(point, 0.002)) == 0

                    def met(point: Point, but: pcbgeom.Track) -> bool:
                        return any(other is not but and geom2d.point_segment_distance(point, other.start, other.end) <= 0.005
                                   for other in self._routed(layer, pad.net))

                    for track in self._routed(layer, pad.net):
                        if self._kept(track, side):
                            continue
                        ends = (track.start, track.end)
                        if task == "sweep":
                            if not all(on(end) for end in ends):
                                continue
                            idle = any(math.hypot(end[0] - centre[0], end[1] - centre[1]) > HAIR and not met(end, track) for end in ends)
                            covered = any(other is not track and other.width >= track.width - 1e-6 and other.length() > track.length()
                                          and all(geom2d.point_segment_distance(end, other.start, other.end) <= 0.005 for end in ends)
                                          for other in self._routed(layer, pad.net))
                            if idle or covered or track.length() < 0.005:
                                before = self._pieces(pad.net)
                                was_placed = any(track is other for other in self.placed)
                                self._remove(track)
                                if self._pieces(pad.net) > before:
                                    self._restore(track, was_placed)
                                else:
                                    swept += 1
                            continue
                        for index, end in enumerate(ends):
                            gap = math.hypot(end[0] - centre[0], end[1] - centre[1])
                            if not on(end) or gap <= 0.002 or gap > 1.5 * self.tolerance or met(end, track):
                                continue
                            if boardreview.line_offset(centre, track.start, track.end) > 0.002:
                                continue
                            other = ends[1 - index]
                            if math.hypot(other[0] - centre[0], other[1] - centre[1]) < MINIMUM_SEGMENT:
                                continue
                            if not self._clear(Shape.track(other, centre, track.width), pad.net, layer):
                                continue
                            self._remove(track)
                            self._add(pad.net, layer, other, centre, track.width)
                            snapped += 1
                            break
        return {"swept": swept, "snapped": snapped}

    # ------------------------------------------------------------- drawn by hand, in the same plan
    def cut(self, net: str, side: str = "top", box: Optional[Tuple[float, float, float, float]] = None) -> int:
        """Take up the routed tracks of a net on one side, all of them or those that lie inside a box. Returns how many."""
        layer = LAYER_TOP if side == "top" else LAYER_BOTTOM

        def inside(point: Point) -> bool:
            return box is None or (box[0] - 1e-6 <= point[0] <= box[2] + 1e-6 and box[1] - 1e-6 <= point[1] <= box[3] + 1e-6)

        taken = [track for track in self._routed(layer, net) if inside(track.start) and inside(track.end)]
        for track in taken:
            self._remove(track)
        return len(taken)

    def centre(self, pad_name: str) -> Point:
        """The centre of a pad named as "R5.2"."""
        owner, _, name = pad_name.rpartition(".")
        for pad in self.board.pads:
            if pad.owner == owner and pad.name == name:
                return (pad.x, pad.y)
        raise KeyError(f"no pad {pad_name}")

    def draw(self, net: str, points: Sequence, width: float, side: str = "top") -> List[pcbgeom.Track]:
        """Draw a track through the points given; a point is ``(x, y)`` or the name of a pad, whose centre is meant."""
        layer = LAYER_TOP if side == "top" else LAYER_BOTTOM
        places = [self.centre(point) if isinstance(point, str) else (float(point[0]), float(point[1])) for point in points]
        drawn = []
        for start, end in zip(places[:-1], places[1:]):
            if math.hypot(end[0] - start[0], end[1] - start[1]) >= 0.005:
                drawn.append(self._add(net, layer, start, end, width))
        return drawn

    def move_via(self, net: str, at: Point, to: Point) -> pcbgeom.Via:
        """Move the via of a net that stands at ``at`` (within 0.01 mm) to ``to``. Its tracks are not moved: cut and draw them."""
        for index, via in enumerate(self.board.vias):
            if via.net == net and math.hypot(via.x - at[0], via.y - at[1]) <= 0.01:
                break
        else:
            raise KeyError(f"no via of {net} at {at}")
        moved = dataclasses.replace(via, x=round(float(to[0]), 4), y=round(float(to[1]), 4))
        self.board.vias[index] = moved
        for layer in (LAYER_TOP, LAYER_BOTTOM):
            if (layer, id(via)) in self._via_index:
                self._dead.add((layer, self._via_index[(layer, id(via))]))
            self._via_index[(layer, id(moved))] = self._grid[layer].add(
                moved.shape(), {"kind": "via", "net": net, "owner": "", "name": f"via {net or '(no net)'}", "via": moved})
        for position, (first, last) in enumerate(self.moved_vias):
            if last is via:
                self.moved_vias[position] = (first, moved)
                break
        else:
            self.moved_vias.append((via, moved))
        return moved


# --------------------------------------------------------------- how straight the tracks of a part are


def entry_corners(board: pcbgeom.Board, pad: pcbgeom.Pad, side: str, reach: float = 4.0, tolerance: float = 0.1) -> Tuple[int, int]:
    """How a pad is met: ``(tracks that touch it off its middle, corners of its tracks within ``reach`` of the pad)``.

    A link drawn straight to the next pad has no corner; a 45-degree entry has one; a step before the pad has two.
    """
    layer = LAYER_TOP if side == "top" else LAYER_BOTTOM
    shape = pad.shape(side)
    centre = (pad.x, pad.y)
    tracks = [track for track in board.tracks if track.layer == layer and track.net == pad.net and track.component < 0
              and not track.in_polygon and not track.keepout and track.length() >= 0.01]
    off = 0
    corners = 0
    for track in tracks:
        if not Fixer._touches(shape, track.start, track.end, track.width):
            continue
        if not boardreview.goes_to(track, centre, tracks, tolerance):
            off += 1
        for end, other in ((track.start, track.end), (track.end, track.start)):
            if shape.distance(Shape.circle(end, min(track.width, boardreview.ENTRY_CORE))) == 0:
                continue                               # this end lies on the pad: the track leaves by its other end
            travelled = math.hypot(end[0] - centre[0], end[1] - centre[1])
            node, came, last = end, heading(other, end), track
            while travelled < reach:
                following = [piece for piece in tracks if piece is not last and (_key(piece.start) == _key(node) or _key(piece.end) == _key(node))]
                if len(following) != 1:
                    break
                far = following[0].end if _key(following[0].start) == _key(node) else following[0].start
                onward = heading(node, far)
                if came is not None and onward is not None and onward != came:
                    corners += 1
                travelled += following[0].length()
                node, came, last = far, onward, following[0]
    return off, corners


def part_cost(board: pcbgeom.Board, designator: str, reach: float = 4.0, tolerance: float = 0.1) -> Tuple[int, int]:
    """``(entries off the middle, corners near the pads)`` over all pads of one part."""
    off = corners = 0
    for pad in board.pads:
        if pad.owner != designator or not pad.net:
            continue
        for side in ("top", "bottom"):
            if pad.on_side(side):
                found = entry_corners(board, pad, side, reach, tolerance)
                off += found[0]
                corners += found[1]
    return off, corners


def shifts_that_straighten(board: pcbgeom.Board, designator: str, largest: float = 0.6, tolerance: float = 0.1) -> List[Tuple[float, float]]:
    """Small moves of a part that would put one of its pads on the line of a track that comes to it.

    For every track that reaches a pad of the part: the move that brings the centre of the pad onto the line of
    the run before the pad, and, where the track comes straight from another pad or a via, the move that puts the
    two centres on one line of the 45-degree grid. Moves of two pads are also offered together.
    """
    single: List[Tuple[float, float]] = []

    def offer(dx: float, dy: float) -> None:
        if 0.002 < math.hypot(dx, dy) <= largest and not any(abs(dx - x) < 0.002 and abs(dy - y) < 0.002 for x, y in single):
            single.append((round(dx, 4), round(dy, 4)))

    for pad in board.pads:
        if pad.owner != designator or not pad.net:
            continue
        centre = (pad.x, pad.y)
        for side in ("top", "bottom"):
            if not pad.on_side(side):
                continue
            layer = LAYER_TOP if side == "top" else LAYER_BOTTOM
            shape = pad.shape(side)
            tracks = [track for track in board.tracks if track.layer == layer and track.net == pad.net and track.component < 0
                      and not track.in_polygon and not track.keepout and track.length() >= 0.01]
            others = [(other.x, other.y, other.shape(side)) for other in board.pads if other is not pad and other.net == pad.net and other.on_side(side)]
            others += [(via.x, via.y, via.shape()) for via in board.vias if via.net == pad.net]
            for track in tracks:
                if not Fixer._touches(shape, track.start, track.end, track.width):
                    continue
                # onto the line of every run within three corners of the pad
                node, last = None, track
                for end in (track.start, track.end):
                    if shape.distance(Shape.circle(end, min(track.width, boardreview.ENTRY_CORE))) > 0:
                        node = end
                runs = [(track.start, track.end)]
                while node is not None and len(runs) < 4:
                    following = [piece for piece in tracks if piece is not last and (_key(piece.start) == _key(node) or _key(piece.end) == _key(node))]
                    if len(following) != 1:
                        break
                    far = following[0].end if _key(following[0].start) == _key(node) else following[0].start
                    runs.append((node, far))
                    node, last = far, following[0]
                for start, end in runs:
                    length = math.hypot(end[0] - start[0], end[1] - start[1])
                    ux, uy = (end[0] - start[0]) / length, (end[1] - start[1]) / length
                    across = (centre[0] - start[0]) * -uy + (centre[1] - start[1]) * ux
                    offer(across * uy, -across * ux)
                # onto a line with the pad or via the track comes from
                for end in (track.start, track.end):
                    for x, y, other_shape in others:
                        if other_shape.distance(Shape.circle(end, 0.002)) == 0:
                            dx, dy = centre[0] - x, centre[1] - y
                            offer(0.0, -dy)
                            offer(-dx, 0.0)
                            offer(math.copysign(abs(dy), dx) - dx, 0.0)        # on a diagonal: the same distance both ways
                            offer(0.0, math.copysign(abs(dx), dy) - dy)
    combined = list(single)
    for index, first in enumerate(single):
        for second in single[index + 1:]:
            if abs(first[0] * second[0] + first[1] * second[1]) < 1e-6:          # at right angles: each leaves the other as it is
                total = (round(first[0] + second[0], 4), round(first[1] + second[1], 4))
                if math.hypot(*total) <= largest and total not in combined:
                    combined.append(total)
    return combined


def _placement_holds(trial: pcbgeom.Board, before: pcbgeom.Board, designator: str, clearance: float, exceptions: Dict[str, float], part_gap: float,
                     via_gap: Optional[float] = None) -> bool:
    """Whether a moved part still keeps its distance: pads to the copper of other nets, to the pads of other parts and
    to vias of any net (a gap that was already smaller than wanted may stay as it was, not shrink)."""
    via_gap = clearance if via_gap is None else via_gap

    def smallest(board: pcbgeom.Board) -> Tuple[float, float, bool]:
        gap_to_parts = gap_to_vias = float("inf")
        clear = True
        for side in ("top", "bottom"):
            own = [(pad.shape(side), pad) for pad in board.pads if pad.owner == designator and pad.on_side(side)]
            if not own:
                continue
            for shape, item in boardreview._copper(board, side):
                if item["owner"] == designator:
                    continue
                for own_shape, pad in own:
                    if own_shape.box_gap(shape) > max(part_gap, clearance, via_gap) + 0.01:
                        continue
                    gap = own_shape.distance(shape)
                    if item["kind"] == "pad" and item["owner"]:
                        gap_to_parts = min(gap_to_parts, gap)
                    if item["kind"] == "via" and pad.hole <= 0:
                        gap_to_vias = min(gap_to_vias, gap)
                    if not (item["net"] and item["net"] == pad.net):
                        allowed = min(clearance, exceptions.get(item["owner"], clearance), exceptions.get(designator, clearance))
                        if gap < allowed - 1e-4:
                            clear = False
        return gap_to_parts, gap_to_vias, clear

    parts_before, vias_before, _ = smallest(before)
    parts_after, vias_after, clear = smallest(trial)
    return (clear and (parts_after >= part_gap - 1e-4 or parts_after >= parts_before - 1e-4)
            and (vias_after >= via_gap - 1e-4 or vias_after >= vias_before - 1e-4))


def nudge(board: pcbgeom.Board, parts: Iterable[str], clearance: float = 0.2, exceptions: Optional[Dict[str, float]] = None, part_gap: float = 0.25,
          tolerance: float = 0.1, largest: float = 0.6, edge: float = 0.3, rounds: int = 2, protect: Iterable[str] = (),
          keep_out: Optional[Dict[str, Sequence[Tuple[float, float, float, float]]]] = None) -> Tuple[pcbgeom.Board, Dict[str, dict], List[dict]]:
    """Small parts moved a little where that lets their tracks be drawn straighter.

    For each part the entries of its pads are planned as they stand and after each move ``shifts_that_straighten``
    offers; a move is kept when it leaves fewer corners near the pads (or fewer entries off the middle), keeps the
    clearance and the gap to the neighbours, and leaves no net apart. Returns ``(the board with the parts moved,
    {designator: {"x", "y"}}, a row per move)``. The tracks are not drawn here: run ``Fixer`` on the board returned.
    """
    exceptions = dict(exceptions or {})
    current = board
    moves: Dict[str, dict] = {}
    log: List[dict] = []
    for _ in range(rounds):
        changed = False
        for designator in parts:
            part = current.component(designator)
            if part is None:
                continue
            names = [f"{designator}.{pad.name}" for pad in part.pads]
            nets = sorted({pad.net for pad in part.pads if pad.net})

            def planned(model: pcbgeom.Board):
                fixer = Fixer(model, clearance, exceptions, tolerance, edge, protect=protect, keep_out=keep_out)
                pieces = {net: fixer._pieces(net) for net in nets}
                fixer.fix_all(names)
                return part_cost(fixer.board, designator, tolerance=tolerance), {net: fixer._pieces(net) for net in nets}, pieces

            base_cost, base_pieces, _ = planned(current)
            if base_cost == (0, 0):
                continue
            best = (base_cost, 0.0, None)
            for dx, dy in shifts_that_straighten(current, designator, largest, tolerance):
                trial = place.moved(current, {designator: {"x": part.x + dx, "y": part.y + dy}})
                if not _placement_holds(trial, current, designator, clearance, exceptions, part_gap):
                    continue
                cost, pieces, _ = planned(trial)
                if any(pieces[net] > base_pieces[net] for net in nets):
                    continue
                if (cost, math.hypot(dx, dy)) < best[:2]:
                    best = (cost, math.hypot(dx, dy), (dx, dy))
            if best[2] is not None:
                dx, dy = best[2]
                current = place.moved(current, {designator: {"x": part.x + dx, "y": part.y + dy}})
                moves[designator] = {"x": round(part.x + dx, 4), "y": round(part.y + dy, 4)}
                log.append({"part": designator, "dx": dx, "dy": dy, "before": base_cost, "after": best[0]})
                changed = True
        if not changed:
            break
    return current, moves, log
