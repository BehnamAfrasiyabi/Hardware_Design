"""Every primitive of an Altium board with its place (.PcbDoc), for geometric checks.

``pcbdoc.read_pcbdoc`` describes a board by statistics. This reader returns the objects themselves: the outline
with its arcs, parts, pads, vias, tracks, arcs, texts with their boxes, regions (cut-outs, keep-outs) and which
parts carry a 3D body. Lengths are millimetres from the board's own origin, the numbers Altium's status bar shows;
angles are degrees, counter-clockwise.

The file is read as it was saved, without Altium. A stream that cannot be read is named in ``Board.warnings`` and
the rest is still returned.
"""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from ..cfb import CompoundFile
from ..geom2d import Point, Shape, arc_points, bounds, box_from_origin, rectangle, rotate
from .pcbdoc import LAYER_BOTTOM, LAYER_MULTI, LAYER_TOP, NO_INDEX, _pascal_string, iter_primitives, read_property_records
from .records import as_float, as_int, clean_text, dimension_to_mil, dimension_to_mm

UNITS_PER_MM = 10000.0 / 0.0254
LAYER_TOP_OVERLAY = 33
LAYER_BOTTOM_OVERLAY = 34
LAYER_KEEP_OUT = 56
RECORD_REGION = 11
RECORD_BODY = 12
SHAPE_ROUND = 1
SHAPE_RECTANGLE = 2
SHAPE_OCTAGON = 3


@dataclass
class Component:
    index: int
    designator: str
    footprint: str
    side: str
    x: float
    y: float
    rotation: float
    height: float
    description: str = ""
    designator_shown: bool = True
    comment_shown: bool = False
    has_body: bool = False
    pads: List["Pad"] = field(default_factory=list)
    drawn_box: Optional[Tuple[float, float, float, float]] = None

    def pad_box(self) -> Optional[Tuple[float, float, float, float]]:
        boxes = [pad.shape(self.side).box for pad in self.pads if pad.on_side(self.side)]
        if not boxes:
            return None
        return (min(box[0] for box in boxes), min(box[1] for box in boxes), max(box[2] for box in boxes), max(box[3] for box in boxes))

    def body_box(self) -> Optional[Tuple[float, float, float, float]]:
        """The pads together with what the footprint draws on the silkscreen: the room the part takes on the board."""
        boxes = [box for box in (self.pad_box(), self.drawn_box) if box]
        if not boxes:
            return None
        return (min(box[0] for box in boxes), min(box[1] for box in boxes), max(box[2] for box in boxes), max(box[3] for box in boxes))


@dataclass
class Pad:
    component: int
    owner: str
    name: str
    net: str
    x: float
    y: float
    layer: int
    top: Tuple[float, float]
    bottom: Tuple[float, float]
    hole: float
    shape_top: int
    shape_bottom: int
    rotation: float
    plated: bool
    mask_expansion: float = 0.0
    mask_manual: bool = False

    def on_side(self, side: str) -> bool:
        if self.layer == LAYER_MULTI:
            return True
        return (self.layer == LAYER_TOP) == (side == "top")

    def shape(self, side: str, grow: float = 0.0) -> Shape:
        """The copper of the pad on one side of the board, optionally grown on every side."""
        width, height = self.top if (side == "top" or self.layer != LAYER_MULTI) else self.bottom
        kind = self.shape_top if (side == "top" or self.layer != LAYER_MULTI) else self.shape_bottom
        if width <= 0 or height <= 0:
            width = height = max(self.hole, 0.01)
        return Shape.pad((self.x, self.y), width + 2 * grow, height + 2 * grow, self.rotation, round_ends=kind == SHAPE_ROUND)


@dataclass
class Via:
    net: str
    x: float
    y: float
    diameter: float
    hole: float
    tented_top: bool
    tented_bottom: bool

    def shape(self, grow: float = 0.0) -> Shape:
        return Shape.circle((self.x, self.y), self.diameter + 2 * grow)


@dataclass
class Track:
    net: str
    layer: int
    start: Point
    end: Point
    width: float
    component: int
    in_polygon: bool
    keepout: bool

    def shape(self) -> Shape:
        return Shape.track(self.start, self.end, self.width)

    def length(self) -> float:
        return ((self.end[0] - self.start[0]) ** 2 + (self.end[1] - self.start[1]) ** 2) ** 0.5


@dataclass
class Arc:
    net: str
    layer: int
    centre: Point
    radius: float
    start_angle: float
    end_angle: float
    width: float
    component: int
    keepout: bool


@dataclass
class Fill:
    net: str
    layer: int
    corners: List[Point]
    component: int
    keepout: bool


@dataclass
class Text:
    content: str
    layer: int
    component: int
    x: float
    y: float
    height: float
    rotation: float
    stroke: float
    is_designator: bool
    is_comment: bool
    truetype: bool
    inverted: bool
    mirrored: bool
    box_width: float
    box_height: float

    def box(self) -> List[Point]:
        """Corners of the printed text. Stroke text is stored with one stroke width of margin, which is taken off."""
        width, height = self.box_width, self.box_height
        origin = (self.x, self.y)
        if width <= 0 or height <= 0:
            width = max(len(self.content), 1) * self.height * 0.97
            height = self.height
        elif not self.truetype:
            width = max(width - self.stroke, self.height * 0.5)
            height = max(height - self.stroke, self.height)
            dx, dy = rotate((-self.stroke / 2.0, -self.stroke / 2.0), self.rotation)
            origin = (self.x + dx, self.y + dy)
        if self.mirrored:
            width = -width
        return box_from_origin(origin, width, height, self.rotation)


@dataclass
class Region:
    layer: int
    net: str
    component: int
    keepout: bool
    board_cutout: bool
    name: str
    outline: List[Point]
    holes: List[List[Point]]
    in_polygon: bool = False      # copper a pour made: it is made anew with every repour


@dataclass
class Board:
    path: str
    origin_mil: Tuple[float, float]
    outline: List[Point]
    cutouts: List[List[Point]]
    nets: List[str]
    components: List[Component]
    pads: List[Pad]
    vias: List[Via]
    tracks: List[Track]
    arcs: List[Arc]
    texts: List[Text]
    regions: List[Region]
    copper_layers: int
    warnings: List[str]
    pour_nets: List[str] = field(default_factory=list)
    fills: List[Fill] = field(default_factory=list)

    def size(self) -> Optional[Tuple[float, float]]:
        if not self.outline:
            return None
        box = bounds(self.outline)
        return (round(box[2] - box[0], 3), round(box[3] - box[1], 3))

    def component(self, designator: str) -> Optional[Component]:
        for component in self.components:
            if component.designator == designator:
                return component
        return None


def _net(names: List[str], index: int) -> str:
    return names[index] if index != NO_INDEX and index < len(names) else ""


def _outline(board: Dict[str, str], place) -> List[Point]:
    """The board shape as corners; an arc edge is replaced by points along it."""
    indexes = sorted(int(key[2:]) for key in board if re.fullmatch(r"VX\d+", key))
    points: List[Point] = []
    for position, index in enumerate(indexes):
        x = dimension_to_mil(board.get(f"VX{index}"))
        y = dimension_to_mil(board.get(f"VY{index}"))
        if x is None or y is None:
            continue
        start = place(x, y)
        if as_int(board.get(f"KIND{index}")) != 1:
            points.append(start)
            continue
        centre_x = dimension_to_mil(board.get(f"CX{index}")) or 0.0
        centre_y = dimension_to_mil(board.get(f"CY{index}")) or 0.0
        radius = dimension_to_mm(board.get(f"R{index}")) or 0.0
        following = indexes[(position + 1) % len(indexes)]
        end = place(dimension_to_mil(board.get(f"VX{following}")) or 0.0, dimension_to_mil(board.get(f"VY{following}")) or 0.0)
        along = arc_points(place(centre_x, centre_y), radius, as_float(board.get(f"SA{index}")), as_float(board.get(f"EA{index}")))
        # the arc is stored counter-clockwise; the outline may run through it the other way
        if _far(along[0], start) > _far(along[-1], start):
            along.reverse()
        along = [(round(x, 4), round(y, 4)) for x, y in along]
        points.extend(along[:-1] if _far(along[-1], end) < 0.01 else along)
    return points


def _far(first: Point, second: Point) -> float:
    return abs(first[0] - second[0]) + abs(first[1] - second[1])


def _wide_strings(stream: bytes) -> Dict[int, str]:
    strings: Dict[int, str] = {}
    offset = 0
    while offset + 8 <= len(stream):
        index, length = struct.unpack_from("<II", stream, offset)
        offset += 8
        strings[index] = stream[offset : offset + length].decode("utf-16-le", errors="replace").rstrip("\x00")
        offset += length
    return strings


def _region_blocks(stream: bytes, record_type: int):
    offset = 0
    while offset + 5 <= len(stream):
        kind = stream[offset]
        length = struct.unpack_from("<I", stream, offset + 1)[0]
        block = stream[offset + 5 : offset + 5 + length]
        offset += 5 + length
        if kind == record_type and len(block) >= 22:
            yield block


def _region_properties(block: bytes) -> Tuple[Dict[str, str], int]:
    length = struct.unpack_from("<I", block, 18)[0]
    text = block[22 : 22 + length].decode("latin-1", errors="replace").strip("\x00")
    properties = {}
    for part in text.split("|"):
        key, separator, value = part.partition("=")
        if separator:
            properties[key.strip().upper()] = value
    return properties, 22 + length


def read_board(path) -> Board:
    """Read a saved .PcbDoc into a ``Board``."""
    path = Path(path)
    compound = CompoundFile(path)
    warnings: List[str] = []

    def stream(name: str) -> bytes:
        return compound.read_or_empty(name)

    def guarded(label: str, default, reader):
        try:
            return reader()
        except Exception as error:  # noqa: BLE001 - one bad stream must not hide the rest
            warnings.append(f"{label}: {type(error).__name__}: {error}")
            return default

    board_records = guarded("board", [], lambda: read_property_records(stream("Board6/Data")))
    board = board_records[0] if board_records else {}
    origin = (dimension_to_mil(board.get("ORIGINX")) or 0.0, dimension_to_mil(board.get("ORIGINY")) or 0.0)

    def place(x_mil: float, y_mil: float) -> Point:
        return (round((x_mil - origin[0]) * 0.0254, 4), round((y_mil - origin[1]) * 0.0254, 4))

    def units(x: int, y: int) -> Point:
        return place(x / 10000.0, y / 10000.0)

    def length(value: int) -> float:
        return round(value / UNITS_PER_MM, 4)

    nets = [clean_text(record.get("NAME")) for record in guarded("nets", [], lambda: read_property_records(stream("Nets6/Data")))]
    copper_layers = len([key for key in board if re.fullmatch(r"LAYER\d+COPTHICK", key)])

    components: List[Component] = []
    for index, record in enumerate(guarded("components", [], lambda: read_property_records(stream("Components6/Data")))):
        x, y = place(dimension_to_mil(record.get("X")) or 0.0, dimension_to_mil(record.get("Y")) or 0.0)
        components.append(
            Component(
                index=index,
                designator=clean_text(record.get("SOURCEDESIGNATOR")),
                footprint=clean_text(record.get("PATTERN")),
                side="bottom" if record.get("LAYER", "").upper() == "BOTTOM" else "top",
                x=x,
                y=y,
                rotation=round(as_float(record.get("ROTATION")), 3),
                height=dimension_to_mm(record.get("HEIGHT"), 3) or 0.0,
                description=clean_text(record.get("SOURCEDESCRIPTION")),
                designator_shown=record.get("NAMEON", "TRUE").upper() != "FALSE",
                comment_shown=record.get("COMMENTON", "FALSE").upper() == "TRUE",
            )
        )

    def owner(index: int) -> str:
        return components[index].designator if index != NO_INDEX and index < len(components) else ""

    def read_pads() -> List[Pad]:
        data = stream("Pads6/Data")
        pads: List[Pad] = []
        offset = 0
        while offset < len(data):
            if data[offset] != 2:
                raise ValueError(f"unexpected pad record type {data[offset]} at byte {offset}")
            offset += 1
            blocks = []
            for _ in range(6):
                size = struct.unpack_from("<I", data, offset)[0]
                offset += 4
                blocks.append(data[offset : offset + size])
                offset += size
            geometry = blocks[4]
            if len(geometry) < 61:
                continue
            net_index = struct.unpack_from("<H", geometry, 3)[0]
            component_index = struct.unpack_from("<H", geometry, 7)[0]
            x, y, top_x, top_y, _mid_x, _mid_y, bottom_x, bottom_y, hole = struct.unpack_from("<9i", geometry, 13)
            pad = Pad(
                component=component_index if component_index < len(components) else -1,
                owner=owner(component_index),
                name=_pascal_string(blocks[0]),
                net=_net(nets, net_index),
                x=units(x, y)[0],
                y=units(x, y)[1],
                layer=geometry[0],
                top=(length(top_x), length(top_y)),
                bottom=(length(bottom_x), length(bottom_y)),
                hole=length(hole),
                shape_top=geometry[49],
                shape_bottom=geometry[51],
                rotation=round(struct.unpack_from("<d", geometry, 52)[0], 3),
                plated=bool(geometry[60]),
            )
            if len(geometry) >= 103:
                pad.mask_expansion = length(struct.unpack_from("<i", geometry, 90)[0])
                pad.mask_manual = geometry[102] == 2
            pads.append(pad)
            if pad.component >= 0:
                components[pad.component].pads.append(pad)
        return pads

    def read_vias() -> List[Via]:
        vias = []
        for body in iter_primitives(stream("Vias6/Data"), 3):
            if len(body) < 29:
                continue
            x, y, diameter, hole = struct.unpack_from("<4i", body, 13)
            position = units(x, y)
            vias.append(Via(_net(nets, struct.unpack_from("<H", body, 3)[0]), position[0], position[1], length(diameter), length(hole), bool(body[1] & 0x20), bool(body[1] & 0x40)))
        return vias

    def read_tracks() -> List[Track]:
        tracks = []
        for body in iter_primitives(stream("Tracks6/Data"), 4):
            if len(body) < 33:
                continue
            net_index, polygon_index, component_index = struct.unpack_from("<HHH", body, 3)
            x1, y1, x2, y2, width = struct.unpack_from("<5i", body, 13)
            tracks.append(
                Track(
                    net=_net(nets, net_index),
                    layer=body[0],
                    start=units(x1, y1),
                    end=units(x2, y2),
                    width=length(width),
                    component=component_index if component_index < len(components) else -1,
                    in_polygon=polygon_index != NO_INDEX,
                    keepout=body[2] == 2,
                )
            )
        return tracks

    def read_arcs() -> List[Arc]:
        arcs = []
        for body in iter_primitives(stream("Arcs6/Data"), 1):
            if len(body) < 45:
                continue
            net_index = struct.unpack_from("<H", body, 3)[0]
            component_index = struct.unpack_from("<H", body, 7)[0]
            x, y, radius = struct.unpack_from("<3i", body, 13)
            start_angle, end_angle = struct.unpack_from("<2d", body, 25)
            arcs.append(
                Arc(
                    net=_net(nets, net_index),
                    layer=body[0],
                    centre=units(x, y),
                    radius=length(radius),
                    start_angle=start_angle,
                    end_angle=end_angle,
                    width=length(struct.unpack_from("<i", body, 41)[0]),
                    component=component_index if component_index < len(components) else -1,
                    keepout=body[2] == 2,
                )
            )
        return arcs

    def read_fills() -> List[Fill]:
        fills = []
        for body in iter_primitives(stream("Fills6/Data"), 6):
            if len(body) < 37:
                continue
            component_index = struct.unpack_from("<H", body, 7)[0]
            x1, y1, x2, y2 = struct.unpack_from("<4i", body, 13)
            first, second = units(x1, y1), units(x2, y2)
            centre = ((first[0] + second[0]) / 2.0, (first[1] + second[1]) / 2.0)
            corners = rectangle(centre, abs(second[0] - first[0]), abs(second[1] - first[1]), struct.unpack_from("<d", body, 29)[0])
            fills.append(Fill(_net(nets, struct.unpack_from("<H", body, 3)[0]), body[0], corners, component_index if component_index < len(components) else -1, body[2] == 2))
        return fills

    def read_texts() -> List[Text]:
        wide = _wide_strings(stream("WideStrings6/Data"))
        data = stream("Texts6/Data")
        texts = []
        offset = 0
        while offset < len(data):
            if data[offset] != 5:
                raise ValueError(f"unexpected text record type {data[offset]} at byte {offset}")
            offset += 1
            size = struct.unpack_from("<I", data, offset)[0]
            offset += 4
            block = data[offset : offset + size]
            offset += size
            text_size = struct.unpack_from("<I", data, offset)[0]
            offset += 4
            content = _pascal_string(data[offset : offset + text_size])
            offset += text_size
            if len(block) < 44:
                continue
            x, y, height = struct.unpack_from("<3i", block, 13)
            component_index = struct.unpack_from("<H", block, 7)[0]
            box_width = box_height = 0.0
            inverted = False
            if len(block) >= 132:
                inverted = bool(block[110])
                wide_index = struct.unpack_from("<i", block, 115)[0]
                if wide.get(wide_index):
                    content = wide[wide_index]
                box_width, box_height = (length(value) for value in struct.unpack_from("<2i", block, 124))
            position = units(x, y)
            texts.append(
                Text(
                    content=content,
                    layer=block[0],
                    component=component_index if component_index < len(components) else -1,
                    x=position[0],
                    y=position[1],
                    height=length(height),
                    rotation=round(struct.unpack_from("<d", block, 27)[0] % 360.0, 3),
                    stroke=length(struct.unpack_from("<i", block, 36)[0]),
                    is_designator=bool(block[41]),
                    is_comment=bool(block[40]),
                    truetype=block[43] == 1,
                    inverted=inverted,
                    mirrored=bool(block[35]),
                    box_width=box_width,
                    box_height=box_height,
                )
            )
        return texts

    def read_regions() -> List[Region]:
        regions = []
        for block in _region_blocks(stream("Regions6/Data"), RECORD_REGION):
            properties, position = _region_properties(block)
            hole_count = struct.unpack_from("<H", block, 14)[0]
            outlines = []
            for _ in range(hole_count + 1):
                if position + 4 > len(block):
                    break
                count = struct.unpack_from("<I", block, position)[0]
                position += 4
                if position + 16 * count > len(block):
                    break
                outlines.append([units(*struct.unpack_from("<2d", block, position + 16 * index)) for index in range(count)])
                position += 16 * count
            if not outlines or len(outlines[0]) < 3:
                continue
            component_index = struct.unpack_from("<H", block, 7)[0]
            regions.append(
                Region(
                    layer=block[0],
                    net=_net(nets, struct.unpack_from("<H", block, 3)[0]),
                    component=component_index if component_index < len(components) else -1,
                    keepout=block[2] == 2,
                    board_cutout=properties.get("ISBOARDCUTOUT", "").upper() == "TRUE",
                    name=properties.get("NAME", ""),
                    outline=outlines[0],
                    holes=outlines[1:],
                    in_polygon=struct.unpack_from("<H", block, 5)[0] != NO_INDEX,
                )
            )
        return regions

    def mark_bodies() -> None:
        for block in _region_blocks(stream("ComponentBodies6/Data"), RECORD_BODY):
            component_index = struct.unpack_from("<H", block, 7)[0]
            if component_index < len(components):
                components[component_index].has_body = True

    pads = guarded("pads", [], read_pads)
    vias = guarded("vias", [], read_vias)
    tracks = guarded("tracks", [], read_tracks)
    arcs = guarded("arcs", [], read_arcs)
    texts = guarded("texts", [], read_texts)
    regions = guarded("regions", [], read_regions)
    fills = guarded("fills", [], read_fills)
    guarded("3D bodies", None, mark_bodies)
    pour_nets = guarded(
        "polygons",
        [],
        lambda: sorted({_net(nets, as_int(record.get("NET"), NO_INDEX)) for record in read_property_records(stream("Polygons6/Data"))} - {""}),
    )
    for text in texts:
        if text.is_designator and text.component >= 0 and text.content:
            components[text.component].designator = text.content
    for pad in pads:
        if pad.component >= 0:
            pad.owner = components[pad.component].designator
    drawn: Dict[int, List[Point]] = {}
    for track in tracks:
        if track.component >= 0 and track.layer in (LAYER_TOP_OVERLAY, LAYER_BOTTOM_OVERLAY):
            drawn.setdefault(track.component, []).extend([track.start, track.end])
    for arc in arcs:
        if arc.component >= 0 and arc.layer in (LAYER_TOP_OVERLAY, LAYER_BOTTOM_OVERLAY):
            drawn.setdefault(arc.component, []).extend(
                [(arc.centre[0] - arc.radius, arc.centre[1] - arc.radius), (arc.centre[0] + arc.radius, arc.centre[1] + arc.radius)]
            )
    for index, points in drawn.items():
        components[index].drawn_box = bounds(points)

    return Board(
        path=str(path),
        origin_mil=origin,
        outline=guarded("outline", [], lambda: _outline(board, place)),
        cutouts=[region.outline for region in regions if region.board_cutout],
        nets=nets,
        components=components,
        pads=pads,
        vias=vias,
        tracks=tracks,
        arcs=arcs,
        texts=texts,
        regions=regions,
        copper_layers=copper_layers,
        warnings=warnings,
        pour_nets=pour_nets,
        fills=fills,
    )
