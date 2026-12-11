"""Silkscreen: the size of a text before it is placed, where a text may lie, and a placer for designators.

Three things are kept apart:

* **text sizes**: ``stroke_extent`` gives the ink box of a text in one of Altium's stroke fonts from measured glyph
  tables (``stroke_fonts.json``: advance, ink and height of every character per unit of text height);
  ``truetype_ink`` measures a TrueType text with the font file itself (needs Pillow). Altium holds both kinds of
  text by the lower left corner of the ink at rotation 0 and turns them about that point.
* **the surface** (``Surface``): what a text must keep clear of on one side of a board read with
  ``pcbgeom.read_board``: solder mask openings, silk that is already there, the board edge and cut-outs, via holes,
  and the bodies of parts. It answers ``problems(box)`` for any box, in words.
* **the placer** (``Placer``): puts each designator, or a name such as that of a test point, beside the part it
  belongs to: readable, nearer to its own part than to any other, turned the way the part lies, and never so close
  to another text on the same line that the two read as one word. The text with the fewest free places goes first;
  one that finds none takes its neighbours' texts away, places itself and lets them look again.

Everything is in millimetres from the board origin (x to the right, y up); rotations are 0, 90, 180 or 270 degrees.
The result is a plan (``placements``): it is reviewed as data and then written to the board. Needs numpy; scipy,
when installed, gives exact distances and makes the surface several times quicker to build.
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np

from ..altium import pcbgeom
from .route import _ndimage, spread

FONTS = json.loads(Path(__file__).with_name("stroke_fonts.json").read_text(encoding="utf-8"))
EM_PER_HEIGHT = FONTS["truetype"]["em_per_height"]    # Altium scales a TrueType font so that ascent + descent is the text height
TRUETYPE_FILES = {
    ("Times New Roman", False, False): "times.ttf",
    ("Times New Roman", False, True): "timesi.ttf",
    ("Times New Roman", True, False): "timesbd.ttf",
    ("Times New Roman", True, True): "timesbi.ttf",
    ("Arial", False, False): "arial.ttf",
    ("Arial", False, True): "ariali.ttf",
    ("Arial", True, False): "arialbd.ttf",
    ("Arial", True, True): "arialbi.ttf",
}

DEFAULT_LIMITS = {
    "silk_to_pad": 0.15,        # text to a solder mask opening
    "silk_to_silk": 0.15,
    "silk_to_edge": 0.35,
    "silk_to_hole": 0.25,       # text to the hole of a via (the pad of a tented via may lie under text)
    "mask_expansion": 0.06,     # where a pad does not say its own
}

Box = Tuple[float, float, float, float]    # left, bottom, right, top


# ------------------------------------------------------------------ text sizes


def stroke_extent(text: str, height: float, stroke: float, font: str = "default") -> Box:
    """Ink box of a stroke text relative to its anchor at rotation 0: (left, bottom, right, top).

    ``font`` is ``default`` or ``sans_serif`` (Altium's stroke fonts). A character the table lacks is taken as "0".
    """
    table = FONTS[font]
    position = 0.0
    left = right = bottom = top = None
    for character in text:
        glyph = table.get(character) or table["0"]
        if glyph["ink"] > 0 or character != " ":
            glyph_left = position + glyph["left"] * height
            glyph_right = glyph_left + max(glyph["ink"], 0.0) * height
            left = glyph_left if left is None else min(left, glyph_left)
            right = glyph_right if right is None else max(right, glyph_right)
            bottom = glyph["bottom"] * height if bottom is None else min(bottom, glyph["bottom"] * height)
            top = glyph["top"] * height if top is None else max(top, glyph["top"] * height)
        position += glyph["advance"] * height
    if left is None:    # nothing but spaces
        left, right, bottom, top = 0.0, position, 0.0, height
    half = stroke / 2
    return (left - half, bottom - half, right + half, top + half)


def truetype_file(font: str = "Times New Roman", bold: bool = False, italic: bool = False) -> str:
    """The file of a TrueType font: a path given as ``font``, or a known family looked up in the system's font folder."""
    if os.path.isfile(font):
        return font
    name = TRUETYPE_FILES.get((font, bold, italic))
    if name is None:
        raise KeyError(f"no font file known for {font} (bold={bold}, italic={italic}): give the path of the .ttf as font")
    folders = [os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts"), "/usr/share/fonts/truetype/msttcorefonts", "/Library/Fonts"]
    for folder in folders:
        path = os.path.join(folder, name)
        if os.path.isfile(path):
            return path
    raise FileNotFoundError(f"{name} not found in {', '.join(folders)}")


def truetype_ink(text: str, height: float, bold: bool = False, italic: bool = False, font: str = "Times New Roman") -> Tuple[float, float]:
    """Width and height of the ink of one line of TrueType text at this text height. Needs Pillow."""
    from PIL import ImageFont

    face = ImageFont.truetype(truetype_file(font, bold, italic), 1000)
    left, top, right, bottom = face.getbbox(text)
    scale = EM_PER_HEIGHT * height / 1000.0
    return (right - left) * scale, (bottom - top) * scale


def rotate_box(box: Box, rotation: float) -> Box:
    """A box given relative to the anchor at rotation 0, turned by 0, 90, 180 or 270 degrees about the anchor."""
    left, bottom, right, top = box
    rotation = int(round(rotation)) % 360
    if rotation == 0:
        return (left, bottom, right, top)
    if rotation == 90:
        return (-top, left, -bottom, right)
    if rotation == 180:
        return (-right, -top, -left, -bottom)
    if rotation == 270:
        return (bottom, -right, top, -left)
    raise ValueError(f"rotation {rotation}: a text of the silkscreen stands at 0, 90, 180 or 270 degrees")


def anchor_for(box_relative: Box, rotation: float, target_left: float, target_bottom: float) -> Tuple[float, float]:
    """The anchor that puts the turned ink box with its lower left corner on the target point."""
    left, bottom, _right, _top = rotate_box(box_relative, rotation)
    return target_left - left, target_bottom - bottom


def box_gap(first: Box, second: Box) -> float:
    """Distance between two boxes (negative when they overlap)."""
    gap_x = max(first[0] - second[2], second[0] - first[2])
    gap_y = max(first[1] - second[3], second[1] - first[3])
    if gap_x <= 0 and gap_y <= 0:
        return max(gap_x, gap_y)
    return math.hypot(max(gap_x, 0.0), max(gap_y, 0.0))


class Text:
    """A stroke text placed by the lower left corner or by the centre of its ink. ``x``, ``y`` is Altium's anchor."""

    def __init__(self, text: str, height: float = 0.8, stroke: float = 0.15, rotation: float = 0, font: str = "sans_serif", role: str = "name"):
        self.text = text
        self.height = height
        self.stroke = stroke
        self.rotation = int(rotation) % 360
        self.font = font
        self.role = role
        self.owner = ""
        self.side = ""
        self.relative = stroke_extent(text, height, stroke, font)
        turned = rotate_box(self.relative, self.rotation)
        self.width = turned[2] - turned[0]
        self.depth = turned[3] - turned[1]
        self.x = self.y = 0.0

    def at_corner(self, left: float, bottom: float) -> "Text":
        self.x, self.y = anchor_for(self.relative, self.rotation, left, bottom)
        return self

    def at_centre(self, centre_x: float, centre_y: float) -> "Text":
        return self.at_corner(centre_x - self.width / 2, centre_y - self.depth / 2)

    @property
    def box(self) -> Box:
        left, bottom, right, top = rotate_box(self.relative, self.rotation)
        return (self.x + left, self.y + bottom, self.x + right, self.y + top)


class Block:
    """An inverted TrueType label: a filled rectangle with the text cut out of it."""

    def __init__(self, text: str, width: float, depth: float, height: float = 1.8, rotation: float = 0, bold: bool = False, italic: bool = True,
                 font: str = "Times New Roman"):
        self.text = text
        self.rect_width = width          # along the text
        self.rect_depth = depth          # across the text
        self.height = height
        self.rotation = int(rotation) % 360
        self.bold = bold
        self.italic = italic
        self.font = font
        self.role = "block"
        self.owner = ""
        lines = text.split("\n")
        inks = [truetype_ink(line, height, bold, italic, font) for line in lines]
        self.ink_width = max(ink[0] for ink in inks)
        self.ink_depth = sum(ink[1] for ink in inks) + (len(lines) - 1) * 0.35 * height
        self.x = self.y = 0.0

    def _turned(self) -> Box:
        return rotate_box((0.0, 0.0, self.rect_width, self.rect_depth), self.rotation)

    def at_corner(self, left: float, bottom: float) -> "Block":
        """Lower left corner of the rectangle as it lies on the board."""
        turned = self._turned()
        self.x, self.y = left - turned[0], bottom - turned[1]
        return self

    def at_centre(self, centre_x: float, centre_y: float) -> "Block":
        turned = self._turned()
        return self.at_corner(centre_x - (turned[2] - turned[0]) / 2, centre_y - (turned[3] - turned[1]) / 2)

    @property
    def box(self) -> Box:
        left, bottom, right, top = self._turned()
        return (self.x + left, self.y + bottom, self.x + right, self.y + top)

    @property
    def margins(self) -> Tuple[float, float]:
        """Room between the ink and the rectangle, along and across the text: negative when the text does not fit."""
        return (self.rect_width - self.ink_width) / 2, (self.rect_depth - self.ink_depth) / 2


# ------------------------------------------------------------------ rasters


class Raster:
    """Boolean pictures of an area at a fixed cell size; a cell is taken where its centre is covered."""

    def __init__(self, bounds: Box, grid: float = 0.05):
        self.grid = grid
        self.x0, self.y0, self.x1, self.y1 = bounds
        self.columns = int(round((self.x1 - self.x0) / grid)) + 1
        self.rows = int(round((self.y1 - self.y0) / grid)) + 1

    def empty(self, kind=bool) -> np.ndarray:
        return np.zeros((self.rows, self.columns), dtype=kind)

    def _range(self, low: float, high: float, origin: float, count: int) -> Tuple[int, int]:
        first = max(0, int(math.floor((low - origin) / self.grid + 0.5)))
        last = min(count - 1, int(math.floor((high - origin) / self.grid + 0.5)))
        return first, last

    def window(self, box: Box) -> Tuple[slice, slice]:
        left, bottom, right, top = box
        c1, c2 = self._range(left, right, self.x0, self.columns)
        r1, r2 = self._range(bottom, top, self.y0, self.rows)
        return slice(r1, r2 + 1), slice(c1, c2 + 1)

    def _points(self, rows: slice, columns: slice):
        xs = self.x0 + np.arange(columns.start, columns.stop) * self.grid
        ys = self.y0 + np.arange(rows.start, rows.stop) * self.grid
        return np.meshgrid(xs, ys)

    def box(self, mask: np.ndarray, left: float, bottom: float, right: float, top: float, grow: float = 0.0, value=True) -> None:
        rows, columns = self.window((left - grow, bottom - grow, right + grow, top + grow))
        if rows.stop > rows.start and columns.stop > columns.start:
            mask[rows, columns] = value

    def disc(self, mask: np.ndarray, centre_x: float, centre_y: float, radius: float) -> None:
        rows, columns = self.window((centre_x - radius, centre_y - radius, centre_x + radius, centre_y + radius))
        if rows.stop <= rows.start or columns.stop <= columns.start:
            return
        grid_x, grid_y = self._points(rows, columns)
        mask[rows, columns] |= np.hypot(grid_x - centre_x, grid_y - centre_y) <= radius

    def segment(self, mask: np.ndarray, ax: float, ay: float, bx: float, by: float, width: float) -> None:
        half = width / 2
        rows, columns = self.window((min(ax, bx) - half, min(ay, by) - half, max(ax, bx) + half, max(ay, by) + half))
        if rows.stop <= rows.start or columns.stop <= columns.start:
            return
        grid_x, grid_y = self._points(rows, columns)
        dx, dy = bx - ax, by - ay
        length_squared = dx * dx + dy * dy
        if length_squared == 0:
            distance = np.hypot(grid_x - ax, grid_y - ay)
        else:
            along = np.clip(((grid_x - ax) * dx + (grid_y - ay) * dy) / length_squared, 0.0, 1.0)
            distance = np.hypot(grid_x - (ax + along * dx), grid_y - (ay + along * dy))
        mask[rows, columns] |= distance <= half

    def arc(self, mask: np.ndarray, centre_x: float, centre_y: float, radius: float, start: float, end: float, width: float, step: float = 3.0) -> None:
        sweep = (end - start) % 360
        if sweep == 0:
            sweep = 360.0
        count = max(2, int(sweep / step) + 1)
        angles = np.radians(start + np.linspace(0.0, sweep, count))
        points = [(centre_x + radius * math.cos(angle), centre_y + radius * math.sin(angle)) for angle in angles]
        for first, second in zip(points, points[1:]):
            self.segment(mask, first[0], first[1], second[0], second[1], width)

    def polygon(self, mask: np.ndarray, corners: Sequence[Tuple[float, float]], grow: float = 0.0, value=True) -> None:
        """A filled polygon (even-odd rule), optionally grown on every side.

        Every edge marks, in each row it passes, the last cell to its left; a running exclusive-or from the right
        then fills the rows. The work is the rows of the edges plus the cells of the window.
        """
        if len(corners) < 3:
            return
        xs = [point[0] for point in corners]
        ys = [point[1] for point in corners]
        rows, columns = self.window((min(xs) - grow, min(ys) - grow, max(xs) + grow, max(ys) + grow))
        height, width = rows.stop - rows.start, columns.stop - columns.start
        if height <= 0 or width <= 0:
            return
        marks = np.zeros((height, width + 1), dtype=bool)    # one more column: "everything in this row is to the left"
        row_y = self.y0 + np.arange(rows.start, rows.stop) * self.grid
        for (x1, y1), (x2, y2) in zip(corners, list(corners[1:]) + [corners[0]]):
            if y1 == y2:
                continue
            passed = np.nonzero((y1 > row_y) != (y2 > row_y))[0]
            if passed.size == 0:
                continue
            at_x = x1 + (row_y[passed] - y1) * (x2 - x1) / (y2 - y1)
            last_left = np.ceil((at_x - self.x0) / self.grid - 1e-9).astype(np.int64) - 1 - columns.start    # last cell whose centre is left of the edge
            inside_window = last_left >= 0
            np.logical_xor.at(marks, (passed[inside_window], np.minimum(last_left[inside_window], width)), True)
        inside = np.logical_xor.accumulate(marks[:, ::-1], axis=1)[:, ::-1][:, :width]
        if value is True:
            mask[rows, columns] |= inside
        else:
            mask[rows, columns][inside] = value
        if grow > 0 and value is True:
            for (x1, y1), (x2, y2) in zip(corners, list(corners[1:]) + [corners[0]]):
                self.segment(mask, x1, y1, x2, y2, 2 * grow)

    def shape(self, mask: np.ndarray, shape, grow: float = 0.0) -> None:
        """A ``geom2d.Shape``: a polygon or a capsule."""
        if shape.polygon is not None:
            self.polygon(mask, shape.polygon, grow)
        else:
            self.segment(mask, shape.start[0], shape.start[1], shape.end[0], shape.end[1], 2 * (shape.radius + grow))

    def distance(self, mask: np.ndarray, limit: float) -> np.ndarray:
        """Millimetres from every cell to the nearest True cell, not counted beyond ``limit``.

        Without scipy the distance is known only as "nearer than the limit or not": cells nearer get 0.
        """
        if _ndimage is not None:
            if not mask.any():
                return np.full(mask.shape, limit, dtype=np.float32)
            return np.minimum(_ndimage.distance_transform_edt(~mask) * self.grid, limit).astype(np.float32)
        result = np.full(mask.shape, limit, dtype=np.float32)
        result[spread(mask, limit / self.grid)] = 0.0
        return result


# ------------------------------------------------------------------ the surface


class Surface:
    """What silkscreen text must keep clear of on one side of a board.

    ``board``: a ``pcbgeom.Board``. ``replace``: a function that says of a text already on the board whether it is
    about to be placed anew (by default the designators), so that it is not an obstacle to itself. ``open_parts``:
    parts whose body other texts may lie on (a module footprint that carries other parts, a board-sized outline).
    ``body_shapes``: for a part that does not fill its box, its body as ``[("disc", x, y, radius), ("box", left,
    bottom, right, top)]``. ``limits``: see ``DEFAULT_LIMITS``.
    """

    def __init__(self, board, side: str = "top", grid: float = 0.05, limits: Optional[dict] = None, replace=None, open_parts: Iterable[str] = (),
                 body_shapes: Optional[Dict[str, list]] = None):
        self.board = board
        self.side = side
        self.limits = {**DEFAULT_LIMITS, **(limits or {})}
        unknown = set(self.limits) - set(DEFAULT_LIMITS)
        if unknown:
            raise KeyError(f"unknown limit(s) {', '.join(sorted(unknown))}; known: {', '.join(DEFAULT_LIMITS)}")
        if not board.outline:
            raise ValueError("the board has no outline: a text cannot be kept on a board whose edge is unknown")
        left, bottom, right, top = _bounds(board.outline)
        self.raster = raster = Raster((left - 1.0, bottom - 1.0, right + 1.0, top + 1.0), grid)
        overlay = pcbgeom.LAYER_TOP_OVERLAY if side == "top" else pcbgeom.LAYER_BOTTOM_OVERLAY
        replace = replace or (lambda text: text.is_designator)
        body_shapes = body_shapes or {}
        open_parts = set(open_parts)

        self.openings = raster.empty()
        for pad in board.pads:
            if pad.on_side(side):
                expansion = pad.mask_expansion if pad.mask_expansion > 0 else self.limits["mask_expansion"]
                raster.shape(self.openings, pad.shape(side), expansion)
        self.via_pads = raster.empty()
        self.via_holes = raster.empty()
        for via in board.vias:
            raster.disc(self.via_pads, via.x, via.y, via.diameter / 2)
            raster.disc(self.via_holes, via.x, via.y, via.hole / 2 + 0.05)

        self.silk = raster.empty()
        for track in board.tracks:
            if track.layer == overlay:
                raster.segment(self.silk, track.start[0], track.start[1], track.end[0], track.end[1], track.width)
        for arc in board.arcs:
            if arc.layer == overlay:
                raster.arc(self.silk, arc.centre[0], arc.centre[1], arc.radius, arc.start_angle, arc.end_angle, arc.width)
        for fill in board.fills:
            if fill.layer == overlay:
                raster.polygon(self.silk, fill.corners)
        for region in board.regions:
            if region.layer == overlay and not region.keepout:
                raster.polygon(self.silk, region.outline)
        for text in board.texts:
            if text.layer == overlay and text.content.strip() and _shown(board, text) and not replace(text):
                raster.polygon(self.silk, text.box())

        self.inside = raster.empty()
        raster.polygon(self.inside, board.outline)
        for cutout in board.cutouts:
            hole = raster.empty()
            raster.polygon(hole, cutout)
            self.inside &= ~hole

        self.bodies = raster.empty(np.int32)       # index + 1 of the part whose body covers the cell
        self.part_names: List[str] = []
        self.part_boxes: Dict[str, Box] = {}
        self.pad_boxes: Dict[str, Box] = {}
        self.loose = set()                         # parts whose box says little about where they are
        for component in board.components:
            if component.side != side or not component.designator:
                continue
            box = component.body_box()
            if box is None:
                continue
            name = component.designator
            self.part_boxes[name] = box
            self.pad_boxes[name] = component.pad_box() or box
            if name in open_parts:
                continue
            self.part_names.append(name)
            index = len(self.part_names)
            if name in body_shapes:
                shape = raster.empty()
                for kind, *numbers in body_shapes[name]:
                    if kind == "disc":
                        raster.disc(shape, *numbers)
                    else:
                        raster.box(shape, *numbers)
                self.bodies[shape] = index
                self.loose.add(name)
            else:
                raster.box(self.bodies, box[0], box[1], box[2], box[3], value=index)
        self.placed = raster.empty()               # silk added by this plan (texts, blocks, graphics)
        self.refresh()

    def refresh(self) -> None:
        """Distance maps for the clearance tests: after the obstacles have changed."""
        limits = self.limits
        reach = max(limits["silk_to_pad"], limits["silk_to_silk"], limits["silk_to_edge"], limits["silk_to_hole"]) + 2 * self.raster.grid
        self.distance_openings = self.raster.distance(self.openings, reach if _ndimage is not None else limits["silk_to_pad"])
        self.distance_silk = self.raster.distance(self.silk | self.placed, reach if _ndimage is not None else limits["silk_to_silk"])
        self.distance_edge = self.raster.distance(~self.inside, reach if _ndimage is not None else limits["silk_to_edge"])
        self.distance_holes = self.raster.distance(self.via_holes, reach if _ndimage is not None else limits["silk_to_hole"] - 0.05)

    def window(self, box: Box) -> Tuple[slice, slice]:
        return self.raster.window(box)

    def clearances(self, box: Box) -> Dict[str, float]:
        """Smallest distance from a box to each kind of obstacle (not counted beyond the largest limit)."""
        rows, columns = self.window(box)
        if rows.stop <= rows.start or columns.stop <= columns.start:
            return {"opening": 0.0, "silk": 0.0, "edge": 0.0, "via_hole": 0.0}
        return {
            "opening": float(self.distance_openings[rows, columns].min()),
            "silk": float(self.distance_silk[rows, columns].min()),
            "edge": float(self.distance_edge[rows, columns].min()),
            "via_hole": float(self.distance_holes[rows, columns].min()),
        }

    def problems(self, box: Box, allow_bodies: Iterable[str] = ()) -> List[str]:
        """Why a text may not lie in this box; empty when it may."""
        found = []
        limits = self.limits
        values = self.clearances(box)
        if values["opening"] < limits["silk_to_pad"] - 1e-6:
            found.append(f"mask opening {values['opening']:.2f}")
        if values["silk"] < limits["silk_to_silk"] - 1e-6:
            found.append(f"silk {values['silk']:.2f}")
        if values["edge"] < limits["silk_to_edge"] - 1e-6:
            found.append(f"edge {values['edge']:.2f}")
        if values["via_hole"] < limits["silk_to_hole"] - 0.05 - 1e-6:
            found.append(f"via hole {values['via_hole']:.2f}")
        rows, columns = self.window(box)
        under = set(np.unique(self.bodies[rows, columns]).tolist()) - {0}
        allowed = set(allow_bodies)
        names = sorted(self.part_names[index - 1] for index in under if self.part_names[index - 1] not in allowed)
        if names:
            found.append("under " + ",".join(names[:4]))
        return found

    def add(self, item) -> None:
        """Count a placed text or block as silk from now on (``refresh`` makes it an obstacle of the distance maps)."""
        left, bottom, right, top = item.box
        self.raster.box(self.placed, left, bottom, right, top)

    def add_segment(self, ax: float, ay: float, bx: float, by: float, width: float) -> None:
        self.raster.segment(self.placed, ax, ay, bx, by, width)


def _point_box_distance(point: Tuple[float, float], box: Box) -> float:
    dx = max(box[0] - point[0], 0.0, point[0] - box[2])
    dy = max(box[1] - point[1], 0.0, point[1] - box[3])
    return math.hypot(dx, dy)


def _bounds(points) -> Box:
    xs = [point[0] for point in points]
    ys = [point[1] for point in points]
    return (min(xs), min(ys), max(xs), max(ys))


def _shown(board, text) -> bool:
    """Whether a text is printed at all: the designator and the comment of a part can be switched off."""
    if 0 <= text.component < len(board.components):
        component = board.components[text.component]
        if text.is_designator:
            return component.designator_shown
        if text.is_comment:
            return component.comment_shown
    return True


class Fixed:
    """A text that is already on the board, as the placer sees it: its box, how it runs, what it is and whose."""

    def __init__(self, box: Box, rotation: float = 0, role: str = "name", owner: str = ""):
        self.box = tuple(box)
        self.rotation = int(round(rotation)) % 360
        self.role = role
        self.owner = owner


def texts_of(board, side: str = "top", replace=None) -> List[Fixed]:
    """The printed texts of one side that stay where they are (by default everything but the designators):
    give them to ``Placer`` as ``fixed`` so that a designator keeps a word space from them."""
    overlay = pcbgeom.LAYER_TOP_OVERLAY if side == "top" else pcbgeom.LAYER_BOTTOM_OVERLAY
    replace = replace or (lambda text: text.is_designator)
    found = []
    for text in board.texts:
        if text.layer != overlay or not text.content.strip() or not _shown(board, text) or replace(text) or text.inverted:
            continue
        if int(round(text.rotation)) % 90:
            continue
        owner = board.components[text.component].designator if 0 <= text.component < len(board.components) else ""
        found.append(Fixed(_bounds(text.box()), text.rotation, "name", owner))
    return found


# ------------------------------------------------------------------ the placer


class Placer:
    """Puts a text beside the part it belongs to: readable, clear of pads and of other silk, nearer to its own
    part than to any other, turned the way the part lies. Designators and the names of test points go through it.

    ``fixed``: texts and blocks that are already decided (titles, pin names): nothing is placed on them, and a
    designator keeps a word space from them.
    """

    # two texts on one line must not read as one word: the space a placed text keeps to a text of its own kind
    # (two designators), to the names of its own part (it may open their row) and to the names of another part
    WORD_SPACE_SAME = 0.5
    WORD_SPACE_OWN = 0.3
    WORD_SPACE_OTHER = 1.0
    NEARER_BY = 0.25    # the middle of a text may be this much nearer to another part's pads than to its own part; the review allows 0.3

    def __init__(self, surface: Surface, fixed: Iterable = ()):
        self.surface = surface
        fixed = list(fixed)
        self.taken = [tuple(item.box) for item in fixed]
        self.words = [(tuple(item.box), item.rotation, getattr(item, "role", "name"), getattr(item, "owner", "")) for item in fixed if getattr(item, "role", "name") != "block"]
        self.result: Dict[str, Text] = {}
        self.failed: Dict[str, Box] = {}
        self.jobs: Dict[str, dict] = {}
        self.own: Dict[str, Box] = {}

    @staticmethod
    def reading_gap(box: Box, rotation: int, other: Box, other_rotation: int) -> Optional[float]:
        """Space between two texts along their line when they stand on one line and run the same way; else None."""
        if rotation % 180 != other_rotation % 180:
            return None
        across, along = (1, 0) if rotation % 180 == 0 else (0, 1)
        shared = min(box[across + 2], other[across + 2]) - max(box[across], other[across])
        if shared < 0.15:
            return None
        return max(box[along], other[along]) - min(box[along + 2], other[along + 2])

    def reads_as_one_word(self, text: Text, owner: str) -> bool:
        """A designator may open the row of pin names of its own part; beside the names of another part it would
        be read as their heading."""
        box = text.box
        for other, other_rotation, other_role, other_owner in self.words:
            gap = self.reading_gap(box, text.rotation, other, other_rotation)
            if gap is None:
                continue
            if other_role == text.role:
                space = self.WORD_SPACE_SAME
            elif owner and other_owner == owner:
                space = self.WORD_SPACE_OWN
            else:
                space = self.WORD_SPACE_OTHER
            if gap < space - 1e-6:
                return True
        return False

    def candidates(self, job: dict, own: Box, reach: Sequence[float] = (0.2, 0.45, 0.75, 1.1, 1.5), step: float = 0.25) -> list:
        """Places round a part, best first: (cost, centre x, centre y, rotation, side)."""
        left, bottom, right, top = own
        left, bottom, right, top = left - 0.1, bottom - 0.1, right + 0.1, top + 0.1      # half the outline line
        centre_x, centre_y = (left + right) / 2, (bottom + top) / 2
        wide = (right - left) >= (top - bottom)
        found = []
        for rotation in job.get("rotations", (0, 90)):
            text = Text(job["text"], job["height"], job["stroke"], rotation, job["font"], job["role"])
            width, depth = text.width, text.depth
            for gap in reach:
                slide_x = max(0.0, (right - left) / 2 + width / 2 - 0.4)
                slide_y = max(0.0, (top - bottom) / 2 + depth / 2 - 0.4)
                offsets_x = [0.0] + [sign * step * k for k in range(1, int(slide_x / step) + 1) for sign in (1, -1)]
                offsets_y = [0.0] + [sign * step * k for k in range(1, int(slide_y / step) + 1) for sign in (1, -1)]
                for side in ("above", "below", "left", "right"):
                    if side in ("above", "below"):
                        # at the end of an upright part the text stands upright too (a row of such parts then
                        # carries a row of upright names); over a lying part it lies
                        turn = (0.0 if rotation == 90 else 0.3) if not wide else (0.0 if rotation == 0 else 0.45)
                        for offset in offsets_x:
                            x = centre_x + offset
                            y = top + gap + depth / 2 if side == "above" else bottom - gap - depth / 2
                            cost = gap + 0.6 * abs(offset) + turn + (0.0 if side == "above" else 0.03)
                            found.append((cost, x, y, rotation, side))
                    else:
                        # beside a part the text lies when the part is upright; beside a lying part it costs more
                        turn = (0.0 if rotation == 0 else 0.3) if not wide else (0.35 if rotation == 0 else 0.2)
                        for offset in offsets_y:
                            y = centre_y + offset
                            x = right + gap + width / 2 if side == "right" else left - gap - width / 2
                            cost = gap + 0.6 * abs(offset) + turn + (0.05 if side == "right" else 0.08)
                            found.append((cost, x, y, rotation, side))
        found.sort(key=lambda item: item[0])
        return found

    def fits(self, job: dict, text: Text, own: Box) -> bool:
        box = text.box
        if self.surface.problems(box, allow_bodies=job.get("inside", ())):
            return False
        for other in self.taken:
            if box_gap(box, other) < self.surface.limits["silk_to_silk"] - 1e-6:
                return False
        if self.reads_as_one_word(text, job["owner"]):
            return False
        # nearer to its own part than to any other
        own_gap = box_gap(box, own)
        for other_name, other_box in self.surface.part_boxes.items():
            if other_name == job["owner"] or other_name not in self.surface.part_names or other_name in self.surface.loose:
                continue
            if abs(other_box[0] - box[0]) > 12 and abs(other_box[2] - box[2]) > 12:
                continue
            if box_gap(box, other_box) < own_gap - 0.05:
                return False
        # and as the reviewer measures it: from the middle of the text, to the pads of the others
        centre = ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)
        own_reach = _point_box_distance(centre, own)
        if own_reach > 0:
            for other_name, pad_box in self.surface.pad_boxes.items():
                if other_name == job["owner"] or other_name not in self.surface.part_names:
                    continue
                if abs(pad_box[0] - centre[0]) > 12 and abs(pad_box[2] - centre[0]) > 12:
                    continue
                if _point_box_distance(centre, pad_box) + self.NEARER_BY < own_reach:
                    return False
        return True

    def feasible(self, job: dict, own: Box, limit: int = 6) -> list:
        ready = []
        for style in job["styles"]:
            trial = dict(job)
            trial.update(style)
            for cost, x, y, rotation, side in self.candidates(trial, own):
                text = Text(trial["text"], trial["height"], trial["stroke"], rotation, trial["font"], trial["role"]).at_centre(x, y)
                # vias under the text cost a little (tented, but the hole takes ink badly)
                rows, columns = self.surface.window(text.box)
                via_cells = int(self.surface.via_pads[rows, columns].sum())
                total = cost + 0.004 * via_cells + style.get("penalty", 0.0)
                if self.fits(trial, text, own):
                    ready.append((total, text, side))
                    if len(ready) >= limit:
                        break
            if ready:
                break                     # the first style that has a place is used
        ready.sort(key=lambda item: item[0])
        return ready

    def _take(self, key: str, choice: tuple) -> Text:
        _cost, text, side = choice
        text.side = side
        text.owner = self.jobs[key]["owner"]
        self.taken.append(tuple(text.box))
        self.words.append((tuple(text.box), text.rotation, text.role, text.owner))
        return text

    def run(self, jobs: Iterable[dict]) -> Dict[str, Text]:
        """Place every job; ``result`` holds the placed texts by key, ``failed`` the box of the part of each one that found no place."""
        jobs = list(jobs)
        unknown = [job["owner"] for job in jobs if job["owner"] not in self.surface.part_boxes]
        if unknown:
            raise KeyError(f"no such part on the {self.surface.side} side: {', '.join(sorted(set(unknown))[:10])}")
        self.jobs.update({job["key"]: job for job in jobs})
        self.own.update({job["key"]: self.surface.part_boxes[job["owner"]] for job in jobs})
        waiting = {job["key"]: job for job in jobs}
        options = {key: self.feasible(job, self.own[key]) for key, job in waiting.items()}
        while waiting:
            # the text with the fewest places left goes first
            key = min(waiting, key=lambda name: (len(options[name]), options[name][0][0] if options[name] else 0.0))
            job = waiting.pop(key)
            choices = options.pop(key)
            if not choices:
                self.failed[key] = self.own[key]
                continue
            text = self._take(key, choices[0])
            self.result[key] = text
            # texts near the new one look again
            for other, other_job in waiting.items():
                if box_gap(self.own[other], text.box) < 4.0:
                    options[other] = self.feasible(other_job, self.own[other])
        self.repair()
        return self.result

    def repair(self, radius: float = 3.5, rounds: int = 3) -> None:
        """A text that found no place takes its neighbours' texts away, places itself and lets them look again."""
        for _ in range(rounds):
            if not self.failed:
                return
            for key in list(self.failed):
                own = self.own[key]
                neighbours = [other for other, text in self.result.items() if box_gap(text.box, own) < radius]
                if not neighbours:
                    continue
                saved = {other: self.result[other] for other in neighbours}
                saved_taken = list(self.taken)
                saved_words = list(self.words)
                for other in neighbours:
                    text = self.result.pop(other)
                    self.taken.remove(tuple(text.box))
                    self.words.remove((tuple(text.box), text.rotation, text.role, text.owner))
                order = [key] + sorted(neighbours, key=lambda name: len(self.feasible(self.jobs[name], self.own[name])))
                placed_now = {}
                for name in order:
                    choices = self.feasible(self.jobs[name], self.own[name])
                    if not choices:
                        placed_now = None
                        break
                    placed_now[name] = self._take(name, choices[0])
                if placed_now is not None:
                    self.result.update(placed_now)
                    del self.failed[key]
                else:
                    self.taken = saved_taken
                    self.words = saved_words
                    self.result.update(saved)


DESIGNATOR_STYLES = (dict(height=0.8, stroke=0.15), dict(height=0.7, stroke=0.13, penalty=0.5))


def designator_job(name: str, styles: Sequence[dict] = DESIGNATOR_STYLES, font: str = "default") -> dict:
    """The designator of a part, in the first of ``styles`` that finds a place."""
    return {"key": name, "owner": name, "text": name, "font": font, "role": "designator", "styles": tuple(styles)}


def label_job(owner: str, text: str, styles: Sequence[dict] = (dict(height=0.75, stroke=0.15),), font: str = "sans_serif") -> dict:
    """A name printed beside a part: what a test point measures, what a button does."""
    return {"key": owner + ":" + text, "owner": owner, "text": text, "font": font, "role": "name", "styles": tuple(styles)}


def designator_jobs(board, side: str = "top", skip: Iterable[str] = ("FID*", "TP*", "H*", "MH*", "LOGO*"), styles: Sequence[dict] = DESIGNATOR_STYLES,
                    rotations: str = "any") -> List[dict]:
    """A job for every part of one side whose designator is printed; ``skip`` are name patterns of parts that carry none.

    ``rotations``: ``any`` lets the placer turn a designator to 0 or 90 degrees; ``keep`` plans each one with the
    angle it has on the board (the bridge writes the place of a designator, not its angle).
    """
    import fnmatch

    if rotations not in ("any", "keep"):
        raise ValueError("rotations is 'any' or 'keep'")
    overlay = pcbgeom.LAYER_TOP_OVERLAY if side == "top" else pcbgeom.LAYER_BOTTOM_OVERLAY
    angle_of = {text.component: int(round(text.rotation)) % 360 for text in board.texts if text.is_designator and text.layer == overlay}
    jobs = []
    for component in board.components:
        name = component.designator
        if component.side != side or not name or not component.designator_shown or component.body_box() is None:
            continue
        if any(fnmatch.fnmatchcase(name.upper(), pattern.upper()) for pattern in skip):
            continue
        job = designator_job(name, styles)
        if rotations == "keep" and angle_of.get(component.index, 0) % 90 == 0:
            job["rotations"] = (angle_of.get(component.index, 0),)
        jobs.append(job)
    return jobs


def placements(result: Dict[str, Text]) -> List[dict]:
    """The placed texts as rows: what is written to the board (``x``, ``y`` is Altium's anchor of the text)."""
    rows = []
    for key in sorted(result):
        text = result[key]
        left, bottom, right, top = text.box
        rows.append({
            "key": key, "owner": text.owner, "text": text.text, "role": text.role, "x": round(text.x, 4), "y": round(text.y, 4),
            "rotation": text.rotation, "height": text.height, "stroke": text.stroke, "font": text.font, "side": text.side,
            "box": [round(left, 3), round(bottom, 3), round(right, 3), round(top, 3)],
        })
    return rows


def with_texts(board, rows: Iterable[dict], side: str = "top"):
    """A copy of the board with planned designators moved and planned names added, for ``boardreview`` to measure."""
    import copy

    planned = copy.copy(board)
    planned.texts = list(board.texts)
    overlay = pcbgeom.LAYER_TOP_OVERLAY if side == "top" else pcbgeom.LAYER_BOTTOM_OVERLAY
    index_of = {component.designator: component.index for component in board.components}
    for row in rows:
        left, bottom, right, top = row["box"]
        width, depth = (right - left, top - bottom) if row["rotation"] % 180 == 0 else (top - bottom, right - left)
        # a board file stores a stroke text with one stroke width of margin round its ink: the reader takes it off again
        text = pcbgeom.Text(content=row["text"], layer=overlay, component=index_of.get(row["owner"], -1), x=row["x"], y=row["y"], height=row["height"],
                            rotation=float(row["rotation"]), stroke=row["stroke"], is_designator=row["role"] == "designator", is_comment=False,
                            truetype=False, inverted=False, mirrored=False, box_width=width + row["stroke"], box_height=depth + row["stroke"])
        if text.is_designator:
            planned.texts = [old for old in planned.texts if not (old.is_designator and old.component == text.component and old.layer == overlay)]
        planned.texts.append(text)
    return planned
