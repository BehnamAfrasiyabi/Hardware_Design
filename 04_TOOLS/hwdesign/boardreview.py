"""A senior designer's look at a finished board, as far as it can be measured from the saved file.

``review(path, limits)`` reads a .PcbDoc as it was saved (no Altium needed) and looks for what a reviewer looks
for after the design-rule check has passed: vias in or against pads, tracks between the pads of a small part,
corners and stray segments, parts too close to each other or to the edge, text over pads, a designator that reads
as another part's, a pin name that stands at the wrong pin, missing 3D bodies, fiducials and test points, parts
too tall for their place, copper under a screw head, a supply track too narrow for its current.

The limits are the engineer's, not the factory's: they come from the design brief of the project (``brief.py``),
else from ``DEFAULT_LIMITS``. A finding is a place to look at, with its measure; whether it is a fault is decided
by the reviewer, who either corrects it or accepts it with a reason. Lengths are millimetres from the board origin.
"""

from __future__ import annotations

import fnmatch
import math
import re
from collections import Counter, defaultdict
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from . import geom2d
from .altium import pcbgeom
from .altium.pcbdoc import LAYER_BOTTOM, LAYER_MULTI, LAYER_TOP, read_property_records
from .altium.records import dimension_to_mm
from .cfb import CompoundFile
from .geom2d import Grid, Shape

DEFAULT_LIMITS = {
    "clearance_min": 0.2,          # copper of different nets
    "track_width_min": 0.2,
    "via_hole_min": 0.3,
    "via_to_pad_min": 0.2,         # via copper to the copper of a soldered pad
    "part_gap_min": 0.25,          # pad copper of one part to pad copper of the next
    "edge_part_min": 0.5,          # pad copper to the board edge, parts that are not edge parts
    "edge_copper_min": 0.3,        # tracks and vias to the board edge
    "pour_nets": [],               # nets joined by a pour or plane that the file does not show; nets with poured copper are found by themselves
    "rail_margin": 0.0,            # machine assembly: strip along two opposite sides that the conveyor holds, free of parts (5 mm is usual)
    "rail_sides": [],              # ["left", "right"] or ["bottom", "top"]; empty with a margin set: any opposite pair will do
    "silk_height_min": 0.7,
    "silk_stroke_min": 0.12,
    "silk_to_pad_min": 0.1,        # printed text to the solder mask opening of a pad
    "silk_to_silk_min": 0.1,
    "mask_expansion": 0.05,
    "designator_reach_max": 4.0,   # a designator this far from its own part is not read as its name
    "legend_reach": 4.5,           # a pin name is looked for within this distance of a pad
    "silk_tolerance": 0.03,        # text boxes are slightly larger than the ink
    "short_segment": 0.2,
    "pad_entry_tolerance": 0.1,    # a track that touches a pad of its net goes to the middle of that pad, to within this; 0: not looked at
    "pad_entry_large_pad": 5.0,    # mm2: on a pad at least this large an entry off the middle is a place to look, not a breach
    "jog_offset_max": 1.0,         # a sideways step of a track smaller than this is reported; 0: not looked at
    "fiducials_min": 3,
    "assembly_sides": ["top", "bottom"],
    "smallest_passive": "",        # "0603": anything smaller among R, C, L is reported
    "edge_parts": ["J*", "P*", "USB*", "CN*", "X*", "SW*", "BT*", "ANT*"],
    "connectors": ["J*", "P*", "USB*", "CN*", "X*"],
    "no_designator": ["FID*", "TP*", "H*", "MH*", "LOGO*"],
    "no_body": ["FID*", "TP*", "H*", "MH*", "LOGO*"],
    "fiducial_parts": ["FID*"],    # their marks must stay outside the strips of the conveyor sides
    "nested_parts": {},            # {"U3": ["U2", "R10"]}: parts laid inside another footprint on purpose
    "clearance_exceptions": {},    # {"U5": 0.15}: parts whose own pitch needs a smaller gap
    "net_currents": {},            # {"+5V": 1.5}: amperes, for the width of the tracks of a net
    "copper_oz": 1.0,
    "temperature_rise": 10.0,
    "height_zones": [],            # [{"name": "under the lid", "box": [x1, y1, x2, y2], "max_height": 12.0}]
    "testpoint_nets": [],
    "screw_head_factor": 1.9,      # head diameter of a mounting screw as a multiple of its hole
    "mounting_hole_min": 2.5,
}

CHIP_SIZES = ["01005", "0201", "0402", "0603", "0805", "1206", "1210", "1812", "2010", "2512"]
ENTRY_CORE = 0.3      # mm: the strip along the middle of a track by which its meeting with a pad is judged

# what a printed pin name says about the net of the pad it stands at
LEGENDS: List[Tuple[Tuple[str, ...], str]] = [
    (("GND", "0V", "G"), r"GND|^0V$|VSS"),
    (("3.3V", "3V3", "+3.3V", "+3V3", "3.3"), r"3\.3V|3V3"),
    (("5V", "+5V"), r"(?<![\d.])5V|VUSB|VBUS"),
    (("12V", "+12V"), r"(?<![\d.])12V"),
    (("24V", "+24V"), r"(?<![\d.])24V"),
    (("VIN", "VIN+"), r"VIN"),
    (("SDA",), r"SDA"),
    (("SCL",), r"SCL"),
    (("SCK", "CLK"), r"SCK|CLK"),
    (("MOSI",), r"MOSI"),
    (("MISO",), r"MISO"),
    (("TX", "TXD"), r"TX"),
    (("RX", "RXD"), r"RX"),
    (("D+", "DP"), r"D\+|DP$|_P$"),
    (("D-", "DM", "DN"), r"D-|DM$|DN$|_N$"),
    (("A", "RS485A"), r"485_?A|_A$|^A$"),
    (("B", "RS485B"), r"485_?B|_B$|^B$"),
]


def _matches(name: str, patterns: Iterable[str]) -> bool:
    return any(fnmatch.fnmatchcase(name.upper(), pattern.upper()) for pattern in patterns)


def _point(x: float, y: float) -> List[float]:
    return [round(x, 3), round(y, 3)]


class _Findings:
    def __init__(self) -> None:
        self.items: List[dict] = []

    def add(self, check: str, severity: str, message: str, at=None, measure: Optional[float] = None, **more) -> None:
        finding = {"check": check, "severity": severity, "message": message}
        if at is not None:
            finding["at"] = _point(*at)
        if measure is not None:
            finding["measure"] = round(measure, 3)
        finding.update(more)
        self.items.append(finding)


def required_track_width(current: float, copper_oz: float = 1.0, temperature_rise: float = 10.0) -> float:
    """Width in mm of an outer-layer track for a current, after IPC-2221 (I = 0.048 dT^0.44 A^0.725, A in mil^2)."""
    area = (current / (0.048 * temperature_rise**0.44)) ** (1.0 / 0.725)
    return area / (1.378 * copper_oz) * 0.0254


def rule_exceptions(path) -> Dict[str, float]:
    """Parts for which the board's own clearance rules allow a smaller gap: {designator: gap in mm}."""
    exceptions: Dict[str, float] = {}
    try:
        records = read_property_records(CompoundFile(path).read_or_empty("Rules6/Data"), prefix_bytes=2)
    except Exception:  # noqa: BLE001 - the rules are a help here, not a requirement
        return exceptions
    for record in records:
        if record.get("RULEKIND") != "Clearance" or record.get("ENABLED", "TRUE").upper() == "FALSE":
            continue
        scope = record.get("SCOPE1EXPRESSION", "")
        parts = re.findall(r"InComponent\('([^']+)'\)", scope)
        if not parts or re.sub(r"InComponent\('[^']+'\)|\bOr\b|[()\s]", "", scope):
            continue
        gap = dimension_to_mm(record.get("GAP"), 4)
        if gap:
            for part in parts:
                exceptions[part] = min(gap, exceptions.get(part, gap))
    return exceptions


# --------------------------------------------------------------------------- copper


def _copper(board: pcbgeom.Board, side: str) -> List[Tuple[Shape, dict]]:
    layer = LAYER_TOP if side == "top" else LAYER_BOTTOM
    items: List[Tuple[Shape, dict]] = []
    for pad in board.pads:
        if pad.on_side(side):
            items.append((pad.shape(side), {"kind": "pad", "net": pad.net, "owner": pad.owner, "name": f"{pad.owner or 'free pad'}.{pad.name}", "pad": pad}))
    for track in board.tracks:
        if track.layer == layer and not track.keepout and not track.in_polygon:
            owner = board.components[track.component].designator if track.component >= 0 else ""
            items.append((track.shape(), {"kind": "track", "net": track.net, "owner": owner, "name": f"track {track.net or '(no net)'}", "track": track}))
    for via in board.vias:
        items.append((via.shape(), {"kind": "via", "net": via.net, "owner": "", "name": f"via {via.net or '(no net)'}", "via": via}))
    return items


def _check_sizes(board, limits, findings) -> None:
    small = Counter()
    for via in board.vias:
        if via.hole < limits["via_hole_min"] - 1e-6:
            small[(via.hole, via.diameter)] += 1
    for (hole, diameter), count in sorted(small.items()):
        findings.add("via_hole", "error", f"{count} via(s) with a {hole:g} mm hole ({diameter:g} mm pad): smaller than {limits['via_hole_min']:g} mm", measure=hole, count=count)
    narrow: Dict[Tuple[str, float], List] = defaultdict(list)
    for track in board.tracks:
        if track.layer in (LAYER_TOP, LAYER_BOTTOM) and track.component < 0 and not track.in_polygon and not track.keepout:
            if track.width < limits["track_width_min"] - 1e-6:
                narrow[(track.net, track.width)].append(track)
    for (net, width), tracks in sorted(narrow.items()):
        findings.add("track_width", "error", f"net {net or '(no net)'}: {len(tracks)} track(s) {width:g} mm wide, below {limits['track_width_min']:g} mm",
                     at=tracks[0].start, measure=width, count=len(tracks))


def _check_clearance(board, limits, exceptions, findings) -> None:
    limit = limits["clearance_min"]
    seen = set()
    for side in ("top", "bottom"):
        items = _copper(board, side)
        grid = Grid(2.0)
        for shape, item in items:
            grid.add(shape, item)
        for index, (shape, item) in enumerate(items):
            for other_index in grid.near(shape, limit):
                if other_index <= index:
                    continue
                other_shape, other = items[other_index]
                if item["net"] and item["net"] == other["net"]:
                    continue
                if item["kind"] == "pad" and other["kind"] == "pad" and item["owner"] == other["owner"]:
                    continue
                if item["owner"] and item["owner"] == other["owner"] and "track" in (item["kind"], other["kind"]):
                    continue    # copper drawn inside a footprint against its own pads
                allowed = limit
                for owner in (item["owner"], other["owner"]):
                    if owner in exceptions:
                        allowed = min(allowed, exceptions[owner])
                gap = shape.distance(other_shape)
                if gap >= allowed - 1e-4:
                    continue
                if item["kind"] == "via" and other["kind"] == "via":
                    key = ("via", item["via"].x, item["via"].y, other["via"].x, other["via"].y)
                    if key in seen:
                        continue
                    seen.add(key)
                centre = shape.centre()
                findings.add("clearance", "error", f"{item['name']} to {other['name']} on the {side} layer: {gap:.3f} mm, below {allowed:g} mm",
                             at=centre, measure=gap, side=side)


def _check_vias_at_pads(board, limits, findings) -> None:
    limit = limits["via_to_pad_min"]
    for side in ("top", "bottom"):
        grid = Grid(2.0)
        pads = [pad for pad in board.pads if pad.on_side(side) and pad.hole <= 0]
        for pad in pads:
            grid.add(pad.shape(side), pad)
        for via in board.vias:
            shape = via.shape()
            for index in grid.near(shape, limit):
                pad_shape, pad = grid.items[index]
                gap = shape.distance(pad_shape)
                if gap >= limit - 1e-4:
                    continue
                where = "inside" if gap == 0 and pad_shape.distance(Shape.circle((via.x, via.y), 0.01)) == 0 else ("touching" if gap == 0 else f"{gap:.3f} mm from")
                findings.add("via_at_pad", "error", f"via {via.net or '(no net)'} is {where} pad {pad.owner}.{pad.name} ({pad.net or 'no net'}) on the {side} side; wanted {limit:g} mm",
                             at=(via.x, via.y), measure=gap, side=side)


def _check_between_pads(board, findings) -> None:
    for component in board.components:
        pads = [pad for pad in component.pads if pad.hole <= 0 and pad.on_side(component.side)]
        if len(component.pads) != 2 or len(pads) != 2:
            continue
        first, second = pads
        distance = math.hypot(second.x - first.x, second.y - first.y)
        if distance < 0.3:
            continue
        ux, uy = (second.x - first.x) / distance, (second.y - first.y) / distance
        first_box, second_box = first.shape(component.side).box, second.shape(component.side).box
        # half extent of each pad along the axis between them, and the smaller extent across it
        along = [abs(ux) * (box[2] - box[0]) / 2 + abs(uy) * (box[3] - box[1]) / 2 for box in (first_box, second_box)]
        across = min(abs(uy) * (box[2] - box[0]) + abs(ux) * (box[3] - box[1]) for box in (first_box, second_box))
        gap = distance - along[0] - along[1]
        if gap <= 0.05:
            continue
        start = (first.x + ux * (along[0] + 0.02), first.y + uy * (along[0] + 0.02))
        end = (second.x - ux * (along[1] + 0.02), second.y - uy * (along[1] + 0.02))
        corridor = Shape.track(start, end, max(across * 0.6, 0.05))
        layer = LAYER_TOP if component.side == "top" else LAYER_BOTTOM
        for track in board.tracks:
            if track.layer != layer or track.component >= 0 or track.in_polygon or track.keepout:
                continue
            if track.net and track.net in (first.net, second.net):
                continue
            shape = track.shape()
            if shape.box_gap(corridor) > 0 or shape.distance(corridor) > 0:
                continue
            findings.add("track_between_pads", "error", f"track {track.net or '(no net)'} runs between the pads of {component.designator} ({component.footprint})",
                         at=((start[0] + end[0]) / 2, (start[1] + end[1]) / 2))
            break


def _check_corners(board, limits, findings) -> dict:
    by_net: Dict[Tuple[int, str], List] = defaultdict(list)
    for track in board.tracks:
        if track.layer in (LAYER_TOP, LAYER_BOTTOM) and track.component < 0 and not track.in_polygon and not track.keepout and track.net:
            by_net[(track.layer, track.net)].append(track)
    landings: Dict[Tuple[str, str], List[Shape]] = defaultdict(list)
    for pad in board.pads:
        for side in ("top", "bottom"):
            if pad.on_side(side):
                landings[(side, pad.net)].append(pad.shape(side))
    for via in board.vias:
        for side in ("top", "bottom"):
            landings[(side, via.net)].append(via.shape())
    right, acute, off_angle, short, degenerate = [], [], [], [], []
    for (layer, net), tracks in by_net.items():
        side = "top" if layer == LAYER_TOP else "bottom"
        targets = landings.get((side, net), [])

        def landing(point) -> List[int]:
            dot = Shape.circle(point, 0.002)
            return [index for index, target in enumerate(targets) if target.box_gap(dot) == 0 and target.distance(dot) == 0]

        def lands(point) -> bool:
            return bool(landing(point))

        def hidden_in_a_pad(track) -> bool:
            """Both ends on the copper of one pad or via: the piece lies inside it and is not seen on the board."""
            return bool(set(landing(track.start)) & set(landing(track.end)))

        def held(point, own) -> bool:
            """Whether an end of a track touches a pad, a via or another track of its net."""
            if lands(point):
                return True
            return any(other is not own and other.length() > 0.01 and geom2d.point_segment_distance(point, other.start, other.end) <= 0.005 for other in tracks)

        nodes: Dict[Tuple[float, float], List] = defaultdict(list)
        for track in tracks:
            length = track.length()
            if length < 0.01:
                degenerate.append((length, track, side))    # a point: nothing of it is copper, but it is litter in the data
                continue
            for here, there in ((track.start, track.end), (track.end, track.start)):
                nodes[(round(here[0], 3), round(here[1], 3))].append(((there[0] - here[0]) / length, (there[1] - here[1]) / length, track))
            angle = math.degrees(math.atan2(track.end[1] - track.start[1], track.end[0] - track.start[0])) % 45.0
            if min(angle, 45.0 - angle) > 1.0 and not hidden_in_a_pad(track) and not (lands(track.start) and lands(track.end) and length < 1.0):
                off_angle.append((length, track, side))
            if length < limits["short_segment"] and not (held(track.start, track) and held(track.end, track)):
                short.append((length, track, side))      # a short piece is a jog when both ends are held, stray when one hangs free
        for point, arms in nodes.items():
            if len(arms) != 2 or lands(point):
                continue
            cosine = max(-1.0, min(1.0, arms[0][0] * arms[1][0] + arms[0][1] * arms[1][1]))
            angle = math.degrees(math.acos(cosine))
            if angle < 89.0:
                acute.append((angle, point, net, side))
            elif angle < 91.0:
                right.append((angle, point, net, side))
    for angle, point, net, side in sorted(acute, key=lambda row: row[0])[:40]:
        findings.add("corner", "error", f"net {net}: corner of {angle:.0f} degrees on the {side} layer (sharper than a right angle)", at=point, measure=angle, side=side)
    if len(acute) > 40:
        findings.add("corner", "note", f"{len(acute) - 40} more acute corners not listed")
    for angle, point, net, side in right[:60]:
        findings.add("corner", "warning", f"net {net}: right-angle corner on the {side} layer", at=point, measure=angle, side=side)
    for length, track, side in sorted(off_angle, key=lambda row: -row[0])[:60]:
        findings.add("off_angle", "warning", f"net {track.net}: segment of {length:.2f} mm that is neither straight nor at 45 degrees ({side} layer)",
                     at=track.start, measure=length, side=side)
    for length, track, side in sorted(short, key=lambda row: row[0])[:60]:
        findings.add("short_segment", "warning", f"net {track.net}: stray segment of {length:.3f} mm with a free end ({side} layer)", at=track.start, measure=length, side=side)
    for length, track, side in degenerate[:60]:
        findings.add("short_segment", "warning", f"net {track.net}: track of no length ({side} layer): delete it", at=track.start, measure=length, side=side)
    return {"right_angle_corners": len(right), "acute_corners": len(acute), "off_angle_segments": len(off_angle), "short_segments": len(short) + len(degenerate)}


def _routed(board) -> Dict[Tuple[int, str], List]:
    by_net: Dict[Tuple[int, str], List] = defaultdict(list)
    for track in board.tracks:
        if track.layer in (LAYER_TOP, LAYER_BOTTOM) and track.component < 0 and not track.in_polygon and not track.keepout and track.net:
            by_net[(track.layer, track.net)].append(track)
    return by_net


def line_offset(point, start, end) -> float:
    """How far a point lies from the line through a segment, however far the segment itself reaches."""
    dx, dy = end[0] - start[0], end[1] - start[1]
    length = math.hypot(dx, dy)
    if length < 1e-9:
        return math.hypot(point[0] - start[0], point[1] - start[1])
    return abs((point[0] - start[0]) * dy - (point[1] - start[1]) * dx) / length


def _carried_on(track, centre, tracks, tolerance: float) -> bool:
    """Whether a segment that points at a centre and stops before it is carried on to it by the next piece of the track."""
    near = min((track.start, track.end), key=lambda end: math.hypot(end[0] - centre[0], end[1] - centre[1]))
    for other in tracks:
        if other is track or other.length() < 0.01:
            continue
        if min(math.hypot(end[0] - near[0], end[1] - near[1]) for end in (other.start, other.end)) > 0.005:
            continue
        if line_offset(centre, other.start, other.end) <= tolerance and geom2d.point_segment_distance(centre, other.start, other.end) <= tolerance:
            return True
    return False


def goes_to(track, centre, tracks, tolerance: float = 0.1) -> bool:
    """Whether a segment goes to a centre: its line passes through it, and it ends there or its next piece does."""
    if line_offset(centre, track.start, track.end) > tolerance:
        return False
    return geom2d.point_segment_distance(centre, track.start, track.end) <= tolerance or _carried_on(track, centre, tracks, tolerance)


def _lands(board: pcbgeom.Board, side: str) -> List[List]:
    """The pads of one side as lands: pads of one part and one net whose copper overlaps are one land (the two
    variants of a module drawn into one footprint), every other pad is a land of its own."""
    by_part: Dict[Tuple[str, str], List] = defaultdict(list)
    lands: List[List] = []
    for pad in board.pads:
        if not pad.net or not pad.on_side(side):
            continue
        if pad.owner:
            by_part[(pad.owner, pad.net)].append(pad)
        else:
            lands.append([pad])
    for pads in by_part.values():
        remaining = list(pads)
        while remaining:
            land = [remaining.pop(0)]
            grew = True
            while grew:
                grew = False
                for other in list(remaining):
                    if any(member.shape(side).distance(other.shape(side)) == 0 for member in land):
                        land.append(other)
                        remaining = [pad for pad in remaining if pad is not other]
                        grew = True
            lands.append(land)
    return lands


def _tied(track, land, shapes, others, tracks) -> bool:
    """Whether a segment on a land comes, within three pieces, from another pad of the same part: a pin tied to its
    thermal pad, not a track brought to the land from elsewhere."""
    def on(point, shape) -> bool:
        dot = Shape.circle(point, 0.002)
        return shape.box_gap(dot) == 0 and shape.distance(dot) == 0

    for end in (track.start, track.end):
        node, last = end, track
        for _ in range(4):
            if any(on(node, shape) for shape in others):
                return True
            if last is not track and any(on(node, shape) for shape in shapes):
                break
            following = [piece for piece in tracks if piece is not last and piece.length() >= 0.01
                         and min(math.hypot(tip[0] - node[0], tip[1] - node[1]) for tip in (piece.start, piece.end)) <= 0.005]
            if len(following) != 1:
                break
            piece = following[0]
            node = piece.end if math.hypot(piece.start[0] - node[0], piece.start[1] - node[1]) <= 0.005 else piece.start
            last = piece
    return False


def pad_entries(board: pcbgeom.Board, tolerance: float = 0.1) -> List[dict]:
    """Routed segments that touch a pad of their net without going to the middle of it.

    A track meets a pad from the front, from the side or at 45 degrees, and it ends in the middle of the pad: its
    line passes through the centre. ``off_centre``: the copper of the segment touches the pad and its line misses
    the centre by ``offset`` (a track along the side of a part, a bend at the edge of a pad). ``short_of_centre``:
    the line points at the centre and the segment stops ``offset`` before it, with no next piece that carries it
    on. Each row: ``{"kind", "pad", "net", "side", "offset", "at": centre of the pad, "area": of the pad, "track",
    "tie"}``; ``tie``: the segment comes from another pad of the same part (a pin tied to its thermal pad).

    A track is judged by its middle strip (``ENTRY_CORE`` wide at most): a supply track as wide as the pad it feeds
    covers the corners of that pad wherever it bends, and what is seen is where its middle runs. Pads of one part
    and one net that overlap are one land: its middle is the centre of any of them or of the land as a whole.
    """
    tracks = _routed(board)
    found = []
    for side in ("top", "bottom"):
        layer = LAYER_TOP if side == "top" else LAYER_BOTTOM
        for land in _lands(board, side):
            first = land[0]
            same_net = tracks.get((layer, first.net), [])
            if not same_net:
                continue
            shapes = [pad.shape(side) for pad in land]
            middles = [(pad.x, pad.y) for pad in land]
            area = max(size[0] * size[1] for size in (pad.top if (side == "top" or pad.layer != LAYER_MULTI) else pad.bottom for pad in land))
            if len(land) > 1:
                boxes = [shape.box for shape in shapes]
                left, low = min(box[0] for box in boxes), min(box[1] for box in boxes)
                right, high = max(box[2] for box in boxes), max(box[3] for box in boxes)
                middles.append(((left + right) / 2.0, (low + high) / 2.0))
                area = (right - left) * (high - low)
            others = None
            for track in same_net:
                if track.length() < 0.01:
                    continue
                copper = Shape.track(track.start, track.end, min(track.width, ENTRY_CORE))
                if not any(shape.box_gap(copper) == 0 and shape.distance(copper) == 0 for shape in shapes):
                    continue
                worst = None
                for middle in middles:
                    if goes_to(track, middle, same_net, tolerance):
                        worst = None                   # drawn to this middle, in one piece or in two
                        break
                    offset = line_offset(middle, track.start, track.end)
                    reach = geom2d.point_segment_distance(middle, track.start, track.end)
                    measure = (offset, "off_centre", middle) if offset > tolerance else (reach, "short_of_centre", middle)
                    if worst is None or measure[0] < worst[0]:
                        worst = measure
                if worst is None:
                    continue
                if others is None:
                    others = [pad.shape(side) for pad in board.pads if first.owner and pad.owner == first.owner and pad.on_side(side)
                              and not any(pad is member for member in land)]
                found.append({
                    "kind": worst[1], "pad": f"{first.owner}.{first.name}", "net": first.net, "side": side, "offset": round(worst[0], 3),
                    "at": worst[2], "area": round(area, 3), "track": track, "tie": _tied(track, land, shapes, others, same_net),
                })
    return found


def jogs(board: pcbgeom.Board, offset_max: float = 1.0) -> List[dict]:
    """Sideways steps of a track: a short piece between two runs of the same heading.

    ``offset`` is how far the second run lies beside the line of the first. A step is not a fault where it brings a
    track to the middle of a pad; anywhere else the track can be drawn straight, or a part moved a little.
    Each row: ``{"net", "side", "offset", "length", "at", "to", "before", "after"}`` (lengths of the two runs).
    """
    landings: Dict[Tuple[str, str], List[Shape]] = defaultdict(list)
    for pad in board.pads:
        for side in ("top", "bottom"):
            if pad.on_side(side):
                landings[(side, pad.net)].append(pad.shape(side))
    for via in board.vias:
        for side in ("top", "bottom"):
            landings[(side, via.net)].append(via.shape())
    found = []
    for (layer, net), tracks in _routed(board).items():
        side = "top" if layer == LAYER_TOP else "bottom"
        targets = landings.get((side, net), [])

        def lands(point) -> bool:
            dot = Shape.circle(point, 0.002)
            return any(target.box_gap(dot) == 0 and target.distance(dot) == 0 for target in targets)

        nodes: Dict[Tuple[float, float], List] = defaultdict(list)
        for track in tracks:
            if track.length() < 0.01:
                continue
            first, second = (round(track.start[0], 3), round(track.start[1], 3)), (round(track.end[0], 3), round(track.end[1], 3))
            nodes[first].append((second, track))
            nodes[second].append((first, track))
        for track in tracks:
            length = track.length()
            if length < 0.01:
                continue
            first, second = (round(track.start[0], 3), round(track.start[1], 3)), (round(track.end[0], 3), round(track.end[1], 3))
            if len(nodes[first]) != 2 or len(nodes[second]) != 2 or lands(first) or lands(second):
                continue
            before = next(item for item in nodes[first] if item[1] is not track)
            after = next(item for item in nodes[second] if item[1] is not track)
            run_in = math.hypot(first[0] - before[0][0], first[1] - before[0][1])
            run_out = math.hypot(after[0][0] - second[0], after[0][1] - second[1])
            if run_in < 0.01 or run_out < 0.01:
                continue
            heading_in = ((first[0] - before[0][0]) / run_in, (first[1] - before[0][1]) / run_in)
            heading_out = ((after[0][0] - second[0]) / run_out, (after[0][1] - second[1]) / run_out)
            if heading_in[0] * heading_out[0] + heading_in[1] * heading_out[1] < 0.999:
                continue
            offset = abs(heading_in[0] * (second[1] - first[1]) - heading_in[1] * (second[0] - first[0]))
            if 0.005 < offset <= offset_max:
                found.append({"net": net, "side": side, "offset": round(offset, 3), "length": round(length, 3), "at": first, "to": second,
                              "before": round(run_in, 3), "after": round(run_out, 3)})
    return found


def _check_entries(board, limits, findings, notes) -> None:
    tolerance = limits["pad_entry_tolerance"]
    if tolerance and tolerance > 0:
        every = pad_entries(board, tolerance)
        # a pin tied to the thermal pad beside it meets that pad wherever the pin stands: not an entry to judge
        rows = [row for row in every if not (row["tie"] and row["area"] >= limits["pad_entry_large_pad"])]
        if len(every) > len(rows):
            notes["pins_tied_to_a_large_pad"] = len(every) - len(rows)
        for row in sorted(rows, key=lambda item: (item["area"] >= limits["pad_entry_large_pad"], -item["offset"]))[:120]:
            severity = "warning" if row["area"] >= limits["pad_entry_large_pad"] else "error"
            if row["kind"] == "off_centre":
                message = f"track {row['net']} meets pad {row['pad']} {row['offset']:.2f} mm off its middle ({row['side']} layer): a track goes to the middle of a pad, from the front, the side or at 45 degrees"
            else:
                message = f"track {row['net']} stops {row['offset']:.2f} mm short of the middle of pad {row['pad']} ({row['side']} layer)"
            findings.add("pad_entry", severity, message, at=row["at"], measure=row["offset"], side=row["side"], pad=row["pad"])
        if len(rows) > 120:
            findings.add("pad_entry", "note", f"{len(rows) - 120} more entries off the middle of a pad not listed")
        notes["pad_entries_off_the_middle"] = {"segments": len(rows), "pads": len({row["pad"] for row in rows})}
    reach = limits["jog_offset_max"]
    if reach and reach > 0:
        steps = jogs(board, reach)
        for step in sorted(steps, key=lambda item: item["offset"])[:60]:
            findings.add("jog", "warning", f"net {step['net']}: sideways step of {step['offset']:.2f} mm in a track on the {step['side']} layer: draw it straight, or move a part a little",
                         at=step["at"], measure=step["offset"], side=step["side"])
        notes["sideways_steps"] = len(steps)


def _check_currents(board, limits, findings, notes) -> None:
    table = []
    for net, current in sorted(limits["net_currents"].items()):
        tracks = [t for t in board.tracks if t.net == net and t.layer in (LAYER_TOP, LAYER_BOTTOM) and t.component < 0 and not t.in_polygon and not t.keepout]
        needed = required_track_width(float(current), limits["copper_oz"], limits["temperature_rise"])
        if not tracks:
            table.append({"net": net, "current_a": current, "needed_mm": round(needed, 3), "narrowest_mm": None})
            continue
        narrowest = min(track.width for track in tracks)
        thin = [track for track in tracks if track.width < needed * 0.98]
        table.append({"net": net, "current_a": current, "needed_mm": round(needed, 3), "narrowest_mm": narrowest,
                      "length_below_mm": round(sum(track.length() for track in thin), 2)})
        if thin:
            worst = min(thin, key=lambda track: track.width)
            findings.add("track_current", "warning", f"net {net} carries {current:g} A and needs {needed:.2f} mm (IPC-2221, {limits['copper_oz']:g} oz, +{limits['temperature_rise']:g} K): "
                         f"{len(thin)} segment(s), {sum(t.length() for t in thin):.1f} mm long, are narrower (narrowest {narrowest:g} mm): see whether they carry the whole current",
                         at=worst.start, measure=narrowest)
    if table:
        notes["net_currents"] = table


def _copper_layer(layer: int) -> bool:
    return 1 <= layer <= 32


def net_groups(board: pcbgeom.Board, skip_nets: Iterable[str] = ()) -> Dict[str, List[List[str]]]:
    """Pads of each net in groups that copper joins: {net: [[pad names], ...]}, nets in one piece left out.

    Copper of the same net is joined where it touches on a layer: pads, tracks, arcs, fills and solid regions. A via
    and a through-hole pad join every layer. A net that has a pour (a polygon of its own) is not judged: the pour
    connects what tracks do not. Internal planes are not read: on a board with planes a net fed by a plane shows
    as pieces.
    """
    skip = set(skip_nets) | set(board.pour_nets)
    every_layer = object()
    items: Dict[str, List[Tuple[object, Shape, Optional[str], int]]] = defaultdict(list)    # net -> (layer, shape, pad name, node)
    nodes: Dict[str, int] = defaultdict(int)

    def add(net: str, layer, shape: Shape, name: Optional[str] = None, node: Optional[int] = None) -> int:
        if node is None:
            node = nodes[net]
            nodes[net] += 1
        items[net].append((layer, shape, name, node))
        return node

    for pad in board.pads:
        if not pad.net or pad.net in skip:
            continue
        name = f"{pad.owner or 'free'}.{pad.name}"
        if pad.layer == LAYER_MULTI:
            node = add(pad.net, LAYER_TOP, pad.shape("top"), name)
            add(pad.net, LAYER_BOTTOM, pad.shape("bottom"), name, node)
            add(pad.net, every_layer, Shape.circle((pad.x, pad.y), max(pad.hole, 0.2)), name, node)
        elif _copper_layer(pad.layer):
            add(pad.net, pad.layer, pad.shape("top" if pad.layer == LAYER_TOP else "bottom"), name)
    for track in board.tracks:
        if track.net and track.net not in skip and _copper_layer(track.layer) and not track.keepout:
            add(track.net, track.layer, track.shape())
    for arc in board.arcs:
        if arc.net and arc.net not in skip and _copper_layer(arc.layer) and not arc.keepout:
            points = geom2d.arc_points(arc.centre, arc.radius, arc.start_angle, arc.end_angle, 10.0)
            node = None
            for first, second in zip(points[:-1], points[1:]):
                node = add(arc.net, arc.layer, Shape.track(first, second, arc.width), None, node)
    for fill in board.fills:
        if fill.net and fill.net not in skip and _copper_layer(fill.layer) and not fill.keepout:
            add(fill.net, fill.layer, Shape(polygon=fill.corners))
    for region in board.regions:
        if region.net and region.net not in skip and _copper_layer(region.layer) and not region.keepout and not region.board_cutout:
            add(region.net, region.layer, Shape(polygon=region.outline))
    for via in board.vias:
        if via.net and via.net not in skip:
            add(via.net, every_layer, via.shape())
    broken: Dict[str, List[List[str]]] = {}
    for net, members in items.items():
        parent = list(range(nodes[net]))

        def find(index: int) -> int:
            while parent[index] != index:
                parent[index] = parent[parent[index]]
                index = parent[index]
            return index

        grid = Grid(2.0)
        for layer, shape, _name, node in members:
            grid.add(shape, (layer, node))
        for position, (shape, (layer, node)) in enumerate(grid.items):
            for other_position in grid.near(shape, 0.002):
                if other_position <= position:
                    continue
                other_shape, (other_layer, other_node) = grid.items[other_position]
                if layer is not every_layer and other_layer is not every_layer and layer != other_layer:
                    continue
                if find(node) != find(other_node) and shape.distance(other_shape) <= 0.002:
                    parent[find(node)] = find(other_node)
        groups: Dict[int, set] = defaultdict(set)
        for _layer, _shape, name, node in members:
            if name:
                groups[find(node)].add(name)
        if len(groups) > 1:
            broken[net] = sorted((sorted(group) for group in groups.values()), key=lambda group: (-len(group), group))
    return broken


def _check_connectivity(board, limits, findings, notes) -> None:
    broken = net_groups(board, limits["pour_nets"])
    inner = any(1 < track.layer < 32 for track in board.tracks) or any(39 <= region.layer <= 54 for region in board.regions)
    for net, groups in sorted(broken.items()):
        smallest = groups[-1]
        findings.add("unrouted", "warning" if inner else "error",
                     f"net {net} is in {len(groups)} pieces: {', '.join(smallest[:4])}{' ...' if len(smallest) > 4 else ''} "
                     f"not joined to {', '.join(groups[0][:3])}{' ...' if len(groups[0]) > 3 else ''}"
                     + (" (the board has inner layers; planes are not read)" if inner else ""), count=len(groups))
    notes["nets_in_pieces"] = len(broken)
    if board.pour_nets:
        notes["nets_joined_by_pours_not_judged"] = list(board.pour_nets)


# --------------------------------------------------------------------------- parts


def _pad_shapes(component, side=None) -> List[Shape]:
    side = side or component.side
    return [pad.shape(side) for pad in component.pads if pad.on_side(side)]


def _nested(board, limits) -> Dict[str, set]:
    """Parts that lie inside the footprint of another part: named in the limits or found by their place."""
    nested: Dict[str, set] = defaultdict(set)
    for host, guests in limits["nested_parts"].items():
        nested[host].update(guests)
    boxes = {c.designator: c.pad_box() for c in board.components}
    for host in board.components:
        host_box = boxes.get(host.designator)
        if not host_box or len(host.pads) < 4:
            continue
        for guest in board.components:
            guest_box = boxes.get(guest.designator)
            if guest is host or not guest_box or guest.side != host.side:
                continue
            if host_box[0] <= guest_box[0] and host_box[1] <= guest_box[1] and host_box[2] >= guest_box[2] and host_box[3] >= guest_box[3]:
                if (host_box[2] - host_box[0]) * (host_box[3] - host_box[1]) > 2.0 * max((guest_box[2] - guest_box[0]) * (guest_box[3] - guest_box[1]), 0.01):
                    nested[host.designator].add(guest.designator)
    return nested


def _check_parts(board, limits, findings, notes) -> None:
    nested = _nested(board, limits)
    if nested:
        notes["parts_inside_another_footprint"] = {host: sorted(guests) for host, guests in sorted(nested.items())}

    def together(first: str, second: str) -> bool:
        # a part and the footprint it lies in are alternates; the parts inside keep their gaps to each other
        return second in nested.get(first, ()) or first in nested.get(second, ())

    limit = limits["part_gap_min"]
    gaps = []
    for side in ("top", "bottom"):
        grid = Grid(4.0)
        parts = []
        for component in board.components:
            box = component.pad_box() if component.side == side else None
            if box:
                grid.add(Shape(polygon=[(box[0], box[1]), (box[2], box[1]), (box[2], box[3]), (box[0], box[3])]), component)
                parts.append(component)
        for index, (shape, component) in enumerate(grid.items):
            for other_index in grid.near(shape, max(limit, 1.0)):
                if other_index <= index:
                    continue
                other = grid.items[other_index][1]
                if together(component.designator, other.designator):
                    continue
                gap = min(a.distance(b) for a in _pad_shapes(component) for b in _pad_shapes(other))
                gaps.append((gap, component.designator, other.designator, side, shape.centre()))
    gaps.sort(key=lambda row: row[0])
    notes["tightest_part_gaps"] = [{"parts": [first, second], "gap_mm": round(gap, 3)} for gap, first, second, _side, _at in gaps[:8]]
    for gap, first, second, side, at in gaps:
        if gap >= limit - 1e-4:
            break
        findings.add("part_gap", "error", f"{first} and {second}: {gap:.3f} mm between their pads, below {limit:g} mm", at=at, measure=gap, side=side)

    for component in board.components:
        if component.side not in limits["assembly_sides"]:
            findings.add("assembly_side", "error", f"{component.designator} is on the {component.side} side; parts are to be on {' and '.join(limits['assembly_sides'])} only", at=(component.x, component.y))
        if limits["smallest_passive"] and re.match(r"^(R|C|L|FB)\d", component.designator):
            sizes = [size for size in CHIP_SIZES if re.search(rf"(?<!\d){size}(?!\d)", component.footprint)]
            if sizes and limits["smallest_passive"] in CHIP_SIZES and CHIP_SIZES.index(sizes[0]) < CHIP_SIZES.index(limits["smallest_passive"]):
                findings.add("package_size", "error", f"{component.designator} is a {sizes[0]} part; the smallest wanted is {limits['smallest_passive']}", at=(component.x, component.y))
        if not component.has_body and not _matches(component.designator, limits["no_body"]):
            findings.add("no_3d_body", "warning", f"{component.designator} ({component.footprint}) has no 3D body", at=(component.x, component.y))

    fiducials = [c for c in board.components if c.designator.upper().startswith(("FID", "FD")) or "FIDUCIAL" in c.footprint.upper()]
    notes["fiducials"] = len(fiducials)
    if limits["fiducials_min"] and len(fiducials) < limits["fiducials_min"]:
        findings.add("fiducials", "warning", f"{len(fiducials)} fiducial(s) on the board; {limits['fiducials_min']} are wanted for machine assembly")
    for net in limits["testpoint_nets"]:
        if not any(pad.net == net and pad.owner.upper().startswith("TP") for pad in board.pads):
            findings.add("test_point", "warning", f"no test point on net {net}")


def _check_edges(board, limits, findings, notes) -> None:
    if len(board.outline) < 3:
        findings.add("outline", "error", "the board has no outline that could be read")
        return
    paths = [board.outline] + list(board.cutouts)
    box = geom2d.bounds(board.outline)

    def edge_distance(shape: Shape) -> float:
        # a shape well inside the bounding box of a rectangular board is far from the edge: skip the exact work
        return min(shape.distance_to_path(path) for path in paths)

    def inside(point) -> bool:
        return geom2d.contains(board.outline, point) and not any(geom2d.contains(cutout, point) for cutout in board.cutouts)

    nearest = []
    for component in board.components:
        shapes = _pad_shapes(component)
        if not shapes:
            continue
        if not all(inside(shape.centre()) for shape in shapes):
            findings.add("outside_board", "error", f"{component.designator} has a pad outside the board outline or inside a cut-out", at=(component.x, component.y))
            continue
        if _matches(component.designator, limits["edge_parts"]):
            continue
        distance = min(edge_distance(shape) for shape in shapes)
        nearest.append((distance, component.designator))
        if distance < limits["edge_part_min"] - 1e-4:
            findings.add("part_at_edge", "error", f"{component.designator}: pad {distance:.2f} mm from the board edge, below {limits['edge_part_min']:g} mm", at=(component.x, component.y), measure=distance)
    nearest.sort(key=lambda row: row[0])
    notes["parts_nearest_the_edge"] = [{"part": name, "distance_mm": round(distance, 2)} for distance, name in nearest[:6]]
    limit = limits["edge_copper_min"]
    margin = limit + 0.01
    close = []
    for track in board.tracks:
        if track.layer in (LAYER_TOP, LAYER_BOTTOM) and track.component < 0 and not track.in_polygon and not track.keepout:
            shape = track.shape()
            if _near_any_edge(shape, paths, box, margin):
                distance = edge_distance(shape)
                if distance < limit - 1e-4:
                    close.append((distance, f"track {track.net or '(no net)'}", shape.centre()))
    for via in board.vias:
        shape = via.shape()
        if _near_any_edge(shape, paths, box, margin):
            distance = edge_distance(shape)
            if distance < limit - 1e-4:
                close.append((distance, f"via {via.net or '(no net)'}", (via.x, via.y)))
    for distance, name, at in sorted(close, key=lambda row: row[0])[:40]:
        findings.add("copper_at_edge", "error", f"{name}: {distance:.2f} mm from the board edge, below {limit:g} mm", at=at, measure=distance)


SIDES = ("left", "right", "bottom", "top")
OPPOSITE_PAIRS = (("left", "right"), ("bottom", "top"))


def _check_rails(board, limits, findings, notes) -> None:
    """Machine assembly: the conveyor holds the board by two opposite sides, and no part may stand in those strips.

    The sides are those of the rectangle round the outline. Every part counts, connectors too; parts without a
    body (test points) do not. A fiducial counts by the opening of its mark: the rail covers the strip, and a mark
    under it cannot be seen by the machine (SMEMA: no nearer to the edge than the transport clearance plus the
    clear area of the mark). With no sides named, the review looks for a pair that is free.
    """
    if len(board.outline) < 3:
        return
    left, bottom, right, top = geom2d.bounds(board.outline)
    nearest: Dict[str, List[Tuple[float, str]]] = {side: [] for side in SIDES}
    marks: Dict[str, List[Tuple[float, str]]] = {side: [] for side in SIDES}
    for component in board.components:
        box = component.body_box()
        if not box:
            continue
        if _matches(component.designator, limits["fiducial_parts"]) and component.pads:
            openings = [pad.shape(component.side, grow=pad.mask_expansion if pad.mask_expansion > 0 else limits["mask_expansion"]).box for pad in component.pads]
            box = (min(b[0] for b in openings), min(b[1] for b in openings), max(b[2] for b in openings), max(b[3] for b in openings))
            target = marks
        elif _matches(component.designator, limits["no_body"]):
            continue
        else:
            target = nearest
        distances = {"left": box[0] - left, "right": right - box[2], "bottom": box[1] - bottom, "top": top - box[3]}
        for side, distance in distances.items():
            target[side].append((distance, component.designator))
    for side in SIDES:
        nearest[side].sort(key=lambda row: row[0])
    notes["free_strip_by_side"] = {
        side: {"mm": round(rows[0][0], 2), "nearest_part": rows[0][1]} for side, rows in nearest.items() if rows
    }
    margin = float(limits["rail_margin"] or 0.0)
    if margin <= 0:
        return

    def offenders(side: str) -> List[Tuple[float, str]]:
        return [row for row in nearest[side] if row[0] < margin - 1e-4]

    wanted = [side for side in limits["rail_sides"] if side in SIDES]
    if wanted:
        for side in wanted:
            rows = offenders(side)
            for distance, name in rows[:25]:
                findings.add("conveyor_side", "error", f"{name} reaches to {distance:.2f} mm from the {side} edge; the conveyor sides keep {margin:g} mm free of parts", measure=distance)
            if len(rows) > 25:
                findings.add("conveyor_side", "note", f"{len(rows) - 25} more parts in the {side} strip")
            for distance, name in sorted(marks[side]):
                if distance < margin - 1e-4:
                    findings.add("conveyor_side", "error", f"fiducial {name}: the opening of its mark reaches to {distance:.2f} mm from the {side} edge; "
                                 f"the rail of the conveyor covers {margin:g} mm there and hides it", measure=distance)
        return
    free_pairs = [pair for pair in OPPOSITE_PAIRS if not offenders(pair[0]) and not offenders(pair[1])]
    if free_pairs:
        notes["conveyor_sides_possible"] = [list(pair) for pair in free_pairs]
        return
    best = min(OPPOSITE_PAIRS, key=lambda pair: len(offenders(pair[0])) + len(offenders(pair[1])))
    summary = ", ".join(f"{side} {nearest[side][0][0]:.1f} mm ({nearest[side][0][1]})" for side in SIDES if nearest[side])
    findings.add("conveyor_side", "error", f"no two opposite sides keep {margin:g} mm free of parts for the conveyor: {summary}. "
                 f"Nearest to a free pair: {best[0]} and {best[1]} ({len(offenders(best[0])) + len(offenders(best[1]))} parts in the strips); "
                 f"otherwise the panel needs rails", measure=min(nearest[best[0]][0][0], nearest[best[1]][0][0]) if nearest[best[0]] and nearest[best[1]] else None)


def _near_any_edge(shape: Shape, paths, box, margin: float) -> bool:
    """False only when the shape is surely further than ``margin`` from every edge (cheap test on boxes)."""
    for path in paths:
        path_box = box if path is paths[0] else geom2d.bounds(path)
        if path is paths[0]:
            # inside the outline: near when close to the bounding box side, or when the outline is not a rectangle
            if len(path) > 5:
                return True
            if shape.box[0] - path_box[0] < margin or path_box[2] - shape.box[2] < margin or shape.box[1] - path_box[1] < margin or path_box[3] - shape.box[3] < margin:
                return True
        else:
            if not (shape.box[2] < path_box[0] - margin or shape.box[0] > path_box[2] + margin or shape.box[3] < path_box[1] - margin or shape.box[1] > path_box[3] + margin):
                return True
    return False


def _check_mechanics(board, limits, findings, notes) -> None:
    for zone in limits["height_zones"]:
        x1, y1, x2, y2 = zone["box"]
        for component in board.components:
            if x1 <= component.x <= x2 and y1 <= component.y <= y2 and component.height > float(zone["max_height"]) + 1e-6:
                findings.add("height", "error", f"{component.designator} is {component.height:g} mm tall in the zone '{zone.get('name', '')}' (at most {zone['max_height']:g} mm)",
                             at=(component.x, component.y), measure=component.height)
    unknown = [c.designator for c in board.components if c.height <= 0 and not _matches(c.designator, limits["no_body"])]
    if unknown:
        notes["parts_without_a_height"] = unknown[:40]
    tallest = sorted(((c.height, c.designator) for c in board.components if c.height > 0), reverse=True)[:6]
    notes["tallest_parts"] = [{"part": name, "height_mm": height} for height, name in tallest]

    holes = [pad for pad in board.pads if pad.hole >= limits["mounting_hole_min"] and (not pad.net or not pad.plated) and len(board.components[pad.component].pads if pad.component >= 0 else [pad]) <= 2]
    notes["mounting_holes"] = [{"at": _point(pad.x, pad.y), "hole_mm": pad.hole} for pad in holes]
    for hole in holes:
        head = Shape.circle((hole.x, hole.y), hole.hole * limits["screw_head_factor"])
        offenders = set()
        for pad in board.pads:
            if pad is hole or (pad.component >= 0 and pad.component == hole.component):
                continue
            for side in ("top", "bottom"):
                if pad.on_side(side) and head.box_gap(pad.shape(side)) == 0 and head.distance(pad.shape(side)) == 0:
                    offenders.add(pad.owner or "a free pad")
        for track in board.tracks:
            if track.layer in (LAYER_TOP, LAYER_BOTTOM) and track.component < 0 and not track.in_polygon and not track.keepout and track.net:
                shape = track.shape()
                if head.box_gap(shape) == 0 and head.distance(shape) == 0:
                    offenders.add(f"a track of {track.net}")
        for via in board.vias:
            if head.distance(via.shape()) == 0:
                offenders.add(f"a via of {via.net or 'no net'}")
        if offenders:
            findings.add("screw_head", "error", f"under the head of the screw in the {hole.hole:g} mm hole ({hole.hole * limits['screw_head_factor']:.1f} mm across): {', '.join(sorted(offenders)[:6])}",
                         at=(hole.x, hole.y))


# --------------------------------------------------------------------------- silkscreen


def _overlay(side: str) -> int:
    return pcbgeom.LAYER_TOP_OVERLAY if side == "top" else pcbgeom.LAYER_BOTTOM_OVERLAY


def _printed_texts(board) -> List[pcbgeom.Text]:
    printed = []
    for text in board.texts:
        if text.layer not in (pcbgeom.LAYER_TOP_OVERLAY, pcbgeom.LAYER_BOTTOM_OVERLAY) or not text.content.strip():
            continue
        if text.component >= 0:
            component = board.components[text.component]
            if text.is_designator and not component.designator_shown:
                continue
            if text.is_comment and not component.comment_shown:
                continue
        printed.append(text)
    return printed


def _box_shape(box) -> Shape:
    return Shape(polygon=[(box[0], box[1]), (box[2], box[1]), (box[2], box[3]), (box[0], box[3])])


def _check_silk(board, limits, findings, notes) -> None:
    printed = _printed_texts(board)
    nested = _nested(board, limits)
    boxes = {id(text): Shape(polygon=text.box()) for text in printed}
    shown = {text.component for text in printed if text.is_designator}
    hidden = []
    for component in board.components:
        if _matches(component.designator, limits["no_designator"]) or not component.pads:
            continue
        if component.index not in shown:
            hidden.append(component.designator)
    if hidden:
        findings.add("designator_missing", "warning", f"{len(hidden)} part(s) without a printed designator: {', '.join(hidden[:12])}{' ...' if len(hidden) > 12 else ''}", count=len(hidden))

    for side in ("top", "bottom"):
        layer = _overlay(side)
        texts = [text for text in printed if text.layer == layer]
        if not texts:
            continue
        pad_grid = Grid(2.0)
        for pad in board.pads:
            if pad.on_side(side):
                pad_grid.add(pad.shape(side, grow=pad.mask_expansion if pad.mask_manual else limits["mask_expansion"]), pad)
        text_grid = Grid(3.0)
        for text in texts:
            text_grid.add(boxes[id(text)], text)
        part_grid = Grid(4.0)    # other parts by their pads only: a round or L-shaped outline has empty corners
        for component in board.components:
            box = component.pad_box() if component.side == side else None
            if box:
                part_grid.add(_box_shape(box), component)
        line_grid = Grid(3.0)    # what is drawn in silk: the outlines of the parts, and free lines
        for track in board.tracks:
            if track.layer == layer and not track.keepout and track.length() > 0:
                line_grid.add(Shape.track(track.start, track.end, track.width), track.component)
        for arc in board.arcs:
            if arc.layer == layer and not arc.keepout:
                points = pcbgeom.arc_points(arc.centre, arc.radius, arc.start_angle, arc.end_angle)
                for start, end in zip(points[:-1], points[1:]):
                    line_grid.add(Shape.track(start, end, arc.width), arc.component)
        for index, text in enumerate(texts):
            shape = boxes[id(text)]
            label = f"designator {text.content}" if text.is_designator else f"text '{text.content}'"
            if text.height < limits["silk_height_min"] - 1e-6 or (not text.truetype and text.stroke < limits["silk_stroke_min"] - 1e-6):
                findings.add("silk_size", "warning", f"{label}: {text.height:g} mm high, stroke {text.stroke:g} mm (wanted at least {limits['silk_height_min']:g} / {limits['silk_stroke_min']:g})",
                             at=(text.x, text.y), measure=text.height)
            for pad_index in pad_grid.near(shape, limits["silk_to_pad_min"]):
                pad_shape, pad = pad_grid.items[pad_index]
                gap = shape.distance(pad_shape)
                if gap < limits["silk_to_pad_min"] - limits["silk_tolerance"]:
                    findings.add("silk_on_pad", "error", f"{label} is {'on' if gap == 0 else f'{gap:.2f} mm from'} the opening of pad {pad.owner}.{pad.name}", at=(text.x, text.y), measure=gap, side=side)
                    break
            for other_index in text_grid.near(shape, limits["silk_to_silk_min"]):
                if other_index <= index:
                    continue
                other = texts[other_index]
                gap = shape.distance(boxes[id(other)])
                if gap < limits["silk_to_silk_min"] - limits["silk_tolerance"]:
                    other_label = f"designator {other.content}" if other.is_designator else f"text '{other.content}'"
                    findings.add("silk_on_silk", "error", f"{label} and {other_label} are {'on each other' if gap == 0 else f'{gap:.2f} mm apart'}", at=(text.x, text.y), measure=gap, side=side)
            for line_index in line_grid.near(shape, limits["silk_to_silk_min"]):
                line_shape, owner = line_grid.items[line_index]
                gap = shape.distance(line_shape)
                if gap < limits["silk_to_silk_min"] - limits["silk_tolerance"]:
                    whose = f"the outline of {board.components[owner].designator}" if owner >= 0 else "a line of the silkscreen"
                    findings.add("silk_on_outline", "error", f"{label} is {'on' if gap == 0 else f'{gap:.2f} mm from'} {whose}: a name printed beside a part is a text of its own "
                                 "and stays behind when the part is moved", at=(text.x, text.y), measure=gap, side=side)
                    break
            if text.is_designator and text.component >= 0:
                own = board.components[text.component]
                own_box = own.body_box()
                if own_box and own.side == side:
                    centre = shape.centre()
                    dot = Shape.circle(centre, 0.001)
                    own_gap = dot.distance(_box_shape(own_box))
                    if own_gap > limits["designator_reach_max"]:
                        findings.add("designator_far", "warning", f"designator {text.content} stands {own_gap:.1f} mm from its part", at=(text.x, text.y), measure=own_gap, side=side)
                    elif own_gap > 0:
                        for part_index in part_grid.near(dot, own_gap):
                            other_shape, other = part_grid.items[part_index]
                            if other is own or not other.designator or own.designator in nested.get(other.designator, ()):
                                continue
                            other_gap = dot.distance(other_shape)
                            if other_gap + 0.3 < own_gap and not _matches(other.designator, limits["no_designator"]):
                                findings.add("designator_ambiguous", "warning", f"designator {text.content} is nearer to {other.designator} ({other_gap:.2f} mm) than to its own part ({own_gap:.2f} mm)",
                                             at=(text.x, text.y), measure=own_gap - other_gap, side=side)
                                break
    notes["printed_texts"] = len(printed)


def _legend_pattern(content: str) -> Optional[str]:
    word = content.strip().upper().replace(" ", "")
    for words, pattern in LEGENDS:
        if word in words:
            return pattern
    return None


def _check_legends(board, limits, findings, notes) -> None:
    """A pin name printed on the board must stand at the pad that carries that net.

    The part a name belongs to is the one whose pad is nearest to the text, a pad in line with the text first.
    When that part has a pad on a net the name describes, that nearest pad must be such a pad (or a neighbour no
    further away than a fitting one). A name beside a part that has no such net is not a pin name and is left alone.
    """
    # a pin name belongs to a connector, a module or a test point, never to the two pads of a small part beside it
    pads = [
        pad
        for pad in board.pads
        if pad.component >= 0 and (pad.hole > 0 or len(board.components[pad.component].pads) != 2)
    ]
    grid = Grid(3.0)
    for pad in pads:
        grid.add(Shape.circle((pad.x, pad.y), 0.01), pad)
    checked = 0
    for text in _printed_texts(board):
        if text.is_designator or text.is_comment:
            continue
        pattern = _legend_pattern(text.content)
        if not pattern:
            continue
        centre = Shape(polygon=text.box()).centre()
        near = [grid.items[index][1] for index in grid.near(Shape.circle(centre, 0.01), limits["legend_reach"])]
        if not near:
            continue
        # a name in a row of names stands in line with its pin: a pad in line with the text wins over a nearer one that is not
        in_line = [other for other in near if min(abs(other.x - centre[0]), abs(other.y - centre[1])) <= 0.4]
        pad = min(in_line or near, key=lambda other: math.hypot(other.x - centre[0], other.y - centre[1]))
        component = board.components[pad.component]
        fitting = [other for other in component.pads if re.search(pattern, other.net.upper())]
        if not fitting:
            continue
        checked += 1
        if pad in fitting:
            continue
        distance = math.hypot(pad.x - centre[0], pad.y - centre[1])
        nearest_fit = min(fitting, key=lambda other: math.hypot(other.x - centre[0], other.y - centre[1]))
        if math.hypot(nearest_fit.x - centre[0], nearest_fit.y - centre[1]) <= distance + 0.3:
            continue
        findings.add("legend", "error", f"'{text.content}' is printed at pin {pad.name} of {component.designator}, which is {pad.net or 'not connected'}; "
                     f"{nearest_fit.net} is pin {nearest_fit.name}", at=(text.x, text.y))
    notes["pin_names_compared_with_nets"] = checked


# --------------------------------------------------------------------------- entry


def review(path, limits: Optional[dict] = None) -> dict:
    """Review a saved board. Returns {"file", "limits", "board", "findings", "problems", "notes"}."""
    board = pcbgeom.read_board(path)
    return review_board(board, limits, rule_exceptions(path))


def review_board(board: pcbgeom.Board, limits: Optional[dict] = None, exceptions: Optional[Dict[str, float]] = None) -> dict:
    """Review a board that is already in memory: one read from a file, or one built from a plan before it is drawn."""
    merged = {**DEFAULT_LIMITS, **{key: value for key, value in (limits or {}).items() if value is not None}}
    unknown = sorted(set(limits or {}) - set(DEFAULT_LIMITS))
    findings = _Findings()
    notes: dict = {}
    if unknown:
        notes["limits_not_understood"] = unknown
    if board.warnings:
        notes["reader_warnings"] = board.warnings
    exceptions = {**(exceptions or {}), **merged["clearance_exceptions"]}
    if exceptions:
        notes["smaller_clearance_allowed_at"] = exceptions
    _check_sizes(board, merged, findings)
    _check_clearance(board, merged, exceptions, findings)
    _check_vias_at_pads(board, merged, findings)
    _check_between_pads(board, findings)
    _check_connectivity(board, merged, findings, notes)
    notes["routing"] = _check_corners(board, merged, findings)
    _check_entries(board, merged, findings, notes)
    _check_currents(board, merged, findings, notes)
    _check_parts(board, merged, findings, notes)
    _check_edges(board, merged, findings, notes)
    _check_rails(board, merged, findings, notes)
    _check_mechanics(board, merged, findings, notes)
    _check_silk(board, merged, findings, notes)
    _check_legends(board, merged, findings, notes)
    size = board.size()
    return {
        "file": board.path,
        "limits": merged,
        "board": {
            "size_mm": list(size) if size else None,
            "parts": len(board.components),
            "pads": len(board.pads),
            "vias": len(board.vias),
            "tracks": len([t for t in board.tracks if t.layer in (LAYER_TOP, LAYER_BOTTOM) and t.component < 0 and not t.in_polygon]),
            "cutouts": len(board.cutouts),
        },
        "findings": findings.items,
        "problems": [finding for finding in findings.items if finding["severity"] == "error"],
        "notes": notes,
    }


def render_review(report: dict, examples: int = 6) -> str:
    """The review as text: one block per kind of finding, the worst first."""
    lines = [f"Board review of {report['file']}"]
    board = report["board"]
    size = board["size_mm"]
    lines.append(f"  {size[0]:g} x {size[1]:g} mm, " if size else "  no outline, ")
    lines[-1] += f"{board['parts']} parts, {board['pads']} pads, {board['vias']} vias, {board['tracks']} routed tracks, {board['cutouts']} cut-out(s)"
    groups: Dict[str, List[dict]] = defaultdict(list)
    for finding in report["findings"]:
        groups[finding["check"]].append(finding)
    order = {"error": 0, "warning": 1, "note": 2}
    counted = Counter(finding["severity"] for finding in report["findings"])
    lines.append(f"  {counted.get('error', 0)} to correct or accept, {counted.get('warning', 0)} to look at")
    for check, items in sorted(groups.items(), key=lambda pair: (min(order[item["severity"]] for item in pair[1]), pair[0])):
        severity = min((item["severity"] for item in items), key=order.get)
        lines.append("")
        lines.append(f"[{severity}] {check}: {len(items)}")
        for item in items[:examples]:
            place = f"  at ({item['at'][0]:g}, {item['at'][1]:g})" if "at" in item else ""
            lines.append(f"    {item['message']}{place}")
        if len(items) > examples:
            lines.append(f"    ... and {len(items) - examples} more (--json lists all)")
    if report["notes"]:
        lines.append("")
        lines.append("Notes")
        for key, value in report["notes"].items():
            lines.append(f"  {key.replace('_', ' ')}: {value}")
    return "\n".join(lines) + "\n"
