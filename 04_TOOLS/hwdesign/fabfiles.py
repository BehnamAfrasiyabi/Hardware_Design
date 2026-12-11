"""Review of fabrication files: what the factory will read, checked without the CAD program.

A design-rule check runs on the design.  The factory builds from the files: Gerber layers and drill files.
This module reads those files (RS-274X Gerber and Excellon drill, as Altium Designer writes them) and looks
for the faults a clean DRC does not show:

* the outline file holds something other than closed contours (a filled keep-out region plotted with the
  outline can be milled as a cut-out);
* a plated hole without a pad on a copper layer, or with too small an annular ring on one of them;
* solder paste printed over or against a hole;
* a via hole inside the solder-mask opening of a pad, or separated from one by less than a web of mask
  (the hole takes the solder of the pad);
* via holes left open in the mask, objects on the bottom paste and silk layers (reported, not judged).

Only the Python standard library is used.  Shapes are compared by distance, not rasterised: a flash is its
exact aperture, a region is its polygon (even-odd, so a region drawn round an island is read correctly).
Copper drawn as tracks and pours is not measured: the review does not replace the DRC, it covers what the
DRC does not see.  Lengths are millimetres.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

ARC_STEP_DEGREES = 6.0

LAYER_ROLES = {
    "GTL": "top_copper",
    "GBL": "bottom_copper",
    "GTS": "top_mask",
    "GBS": "bottom_mask",
    "GTP": "top_paste",
    "GBP": "bottom_paste",
    "GTO": "top_silk",
    "GBO": "bottom_silk",
    "GKO": "outline",
}
OUTLINE_FALLBACKS = ("GM1", "GML", "GM13", "GM")

DEFAULT_LIMITS = {
    "min_annular_ring": 0.15,
    "min_paste_to_hole": 0.10,
    "min_mask_web": 0.10,
    "via_max_diameter": 0.60,
}


class FabFileError(ValueError):
    """A file that cannot be read as the format its name promises."""


@dataclass
class Aperture:
    code: int
    shape: str  # circle, box (rectangle, obround, rounded or chamfered rectangle)
    width: float
    height: float
    radius: float = 0.0  # corner radius of a box
    rotation: float = 0.0
    approximate: bool = False


@dataclass
class Flash:
    aperture: Aperture
    x: float
    y: float
    dark: bool = True
    order: int = 0  # place in the file: a clear object erases what was drawn before it


@dataclass
class Stroke:
    width: float
    points: List[Tuple[float, float]]
    dark: bool = True
    order: int = 0


@dataclass
class Region:
    points: List[Tuple[float, float]]
    dark: bool = True
    box: Tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
    order: int = 0


@dataclass
class Layer:
    path: Path
    flashes: List[Flash] = field(default_factory=list)
    strokes: List[Stroke] = field(default_factory=list)
    regions: List[Region] = field(default_factory=list)
    unknown: List[str] = field(default_factory=list)


@dataclass
class Hole:
    diameter: float
    x: float
    y: float
    x2: Optional[float] = None
    y2: Optional[float] = None
    plated: bool = True

    @property
    def is_slot(self) -> bool:
        return self.x2 is not None

    def centres(self) -> List[Tuple[float, float]]:
        """Points whose surroundings stand for the hole: its centre, or both ends and the middle of a slot."""
        if not self.is_slot:
            return [(self.x, self.y)]
        return [(self.x, self.y), ((self.x + self.x2) / 2, (self.y + self.y2) / 2), (self.x2, self.y2)]


# ---------------------------------------------------------------------- reading


def _arc_points(start, end, centre, clockwise: bool) -> List[Tuple[float, float]]:
    radius = math.dist(start, centre)
    start_angle = math.atan2(start[1] - centre[1], start[0] - centre[0])
    end_angle = math.atan2(end[1] - centre[1], end[0] - centre[0])
    if clockwise:
        if end_angle >= start_angle - 1e-12:
            end_angle -= 2 * math.pi
    elif end_angle <= start_angle + 1e-12:
        end_angle += 2 * math.pi
    sweep = end_angle - start_angle
    steps = max(2, int(abs(math.degrees(sweep)) / ARC_STEP_DEGREES) + 1)
    points = [(centre[0] + radius * math.cos(start_angle + sweep * step / steps), centre[1] + radius * math.sin(start_angle + sweep * step / steps)) for step in range(1, steps + 1)]
    points[-1] = end
    return points


def _macro_apertures(text: str, unit: float) -> Dict[int, Aperture]:
    """Altium describes each macro aperture in a comment before it:
    G04:AMPARAMS|DCode=20|XSize=1.016mm|YSize=0.889mm|CornerRadius=0.222mm|...|Rotation=90.000|...|Shape=RoundedRectangle|"""
    found = {}
    for comment in re.findall(r"G04:AMPARAMS\|([^*]*)\*", text):
        fields = dict(part.split("=", 1) for part in comment.split("|") if "=" in part)

        def length(name: str) -> float:
            value = fields.get(name, "0")
            if value.endswith("mm"):
                return float(value[:-2] or 0)
            if value.endswith("mil"):
                return float(value[:-3] or 0) * 0.0254
            return float(value or 0) * unit

        try:
            code = int(fields["DCode"])
        except (KeyError, ValueError):
            continue
        found[code] = Aperture(
            code=code,
            shape="box",
            width=length("XSize"),
            height=length("YSize"),
            radius=length("CornerRadius"),
            rotation=float(fields.get("Rotation", "0") or 0),
            approximate=fields.get("Shape", "") not in ("RoundedRectangle", "Rectangle", "Obround"),
        )
    return found


def read_gerber(path) -> Layer:
    """One Gerber file as flashes, strokes and regions in millimetres."""
    path = Path(path)
    text = path.read_text(errors="replace")
    if "%FS" not in text:
        raise FabFileError(f"{path.name}: no format statement (%FS): not an RS-274X Gerber file")
    layer = Layer(path=path)
    unit = 25.4 if "%MOIN*%" in text else 1.0
    format_match = re.search(r"%FS[LT]?[AI]?X(\d)(\d)Y(\d)(\d)\*%", text)
    if not format_match:
        raise FabFileError(f"{path.name}: format statement not understood")
    scale = 10.0 ** -int(format_match.group(2)) * unit
    trailing_zeros_kept = "%FST" in text
    digits = int(format_match.group(1)) + int(format_match.group(2))
    macros = _macro_apertures(text, unit)
    apertures: Dict[int, Aperture] = {}

    def number(value: str) -> float:
        if trailing_zeros_kept:
            negative = value.startswith("-")
            value = value.lstrip("+-").ljust(digits, "0")
            return (-int(value) if negative else int(value)) * scale
        return int(value) * scale

    tokens: List[Tuple[bool, str]] = []
    for index, chunk in enumerate(text.split("%")):
        cleaned = chunk.replace("\n", "").replace("\r", "")
        for part in cleaned.split("*"):
            part = part.strip()
            if part:
                tokens.append((bool(index % 2), part))

    x = y = 0.0
    interpolation = 1
    dark = True
    current: Optional[Aperture] = None
    in_region = False
    contour: List[Tuple[float, float]] = []
    track: List[Tuple[float, float]] = []

    drawn = 0

    def place() -> int:
        nonlocal drawn
        drawn += 1
        return drawn

    def end_track() -> None:
        nonlocal track
        if len(track) > 1 and current is not None:
            layer.strokes.append(Stroke(max(current.width, current.height), track, dark, place()))
        track = []

    def end_contour() -> None:
        nonlocal contour
        if len(contour) > 2:
            xs = [point[0] for point in contour]
            ys = [point[1] for point in contour]
            layer.regions.append(Region(contour, dark, (min(xs), min(ys), max(xs), max(ys)), place()))
        contour = []

    for extended, token in tokens:
        if extended:
            standard = re.match(r"ADD(\d+)([CROP]),([-0-9.X]+)$", token)
            if standard:
                code = int(standard.group(1))
                values = [float(value) * unit for value in standard.group(3).split("X")]
                letter = standard.group(2)
                if letter == "C":
                    apertures[code] = Aperture(code, "circle", values[0], values[0])
                elif letter == "R":
                    apertures[code] = Aperture(code, "box", values[0], values[1])
                elif letter == "O":
                    apertures[code] = Aperture(code, "box", values[0], values[1], radius=min(values[0], values[1]) / 2)
                else:  # regular polygon: its outer circle
                    apertures[code] = Aperture(code, "circle", values[0], values[0], approximate=True)
            elif token.startswith("ADD"):
                code = int(re.match(r"ADD(\d+)", token).group(1))
                if code in macros:
                    apertures[code] = macros[code]
                else:
                    layer.unknown.append(f"aperture D{code}: macro without a description")
            elif token.startswith("LP"):
                end_track()
                dark = token[2:3] != "C"
            continue
        if token.startswith("G04"):
            continue
        match = re.match(r"^(G\d+)?(?:X([-+]?\d+))?(?:Y([-+]?\d+))?(?:I([-+]?\d+))?(?:J([-+]?\d+))?(?:(D)(\d+))?$", token)
        if not match:
            if token in ("M02", "M00", "M30"):
                break
            layer.unknown.append(token)
            continue
        g_code, x_text, y_text, i_text, j_text, has_d, d_text = match.groups()
        if g_code:
            g_number = int(g_code[1:])
            if g_number in (1, 2, 3):
                interpolation = g_number
            elif g_number == 36:
                end_track()
                in_region = True
                contour = []
            elif g_number == 37:
                end_contour()
                in_region = False
        new_x = number(x_text) if x_text is not None else x
        new_y = number(y_text) if y_text is not None else y
        if has_d is None:
            if x_text is None and y_text is None:
                continue
            operation = 1  # the operation code is modal
        else:
            operation = int(d_text)
        if operation >= 10:
            end_track()
            current = apertures.get(operation)
            if current is None:
                layer.unknown.append(f"aperture D{operation} is used and not defined")
            continue
        if operation == 2:
            if in_region:
                end_contour()
                contour = [(new_x, new_y)]
            else:
                end_track()
                track = [(new_x, new_y)]
        elif operation == 1:
            if interpolation == 1:
                segment = [(new_x, new_y)]
            else:
                centre = (x + (number(i_text) if i_text else 0.0), y + (number(j_text) if j_text else 0.0))
                segment = _arc_points((x, y), (new_x, new_y), centre, clockwise=interpolation == 2)
            if in_region:
                if not contour:
                    contour = [(x, y)]
                contour.extend(segment)
            else:
                if not track:
                    track = [(x, y)]
                track.extend(segment)
        elif operation == 3:
            end_track()
            if current is not None:
                layer.flashes.append(Flash(current, new_x, new_y, dark, place()))
        x, y = new_x, new_y
    end_track()
    end_contour()
    return layer


def read_drill(path, plated: Optional[bool] = None) -> List[Hole]:
    """Round hits and routed slots of an Excellon drill file.  ``plated`` overrides what the file says."""
    path = Path(path)
    lines = path.read_text(errors="replace").splitlines()
    if not any(line.strip() == "M48" for line in lines[:5]):
        raise FabFileError(f"{path.name}: no M48 header: not an Excellon drill file")
    integer_digits, decimal_digits = 4, 3
    unit = 1.0
    leading_zeros_kept = True
    declared: Optional[bool] = None
    tools: Dict[int, float] = {}
    holes: List[Hole] = []
    in_header = True
    tool: Optional[int] = None
    x = y = 0.0
    route_start: Optional[Tuple[float, float]] = None

    def number(value: str) -> float:
        negative = value.startswith("-")
        digits = value.lstrip("+-")
        if "." in digits:
            result = float(digits)
        elif leading_zeros_kept:
            result = int(digits.ljust(integer_digits + decimal_digits, "0")) / 10 ** decimal_digits
        else:
            result = int(digits) / 10 ** decimal_digits
        return (-result if negative else result) * unit

    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        if in_header:
            upper = line.upper()
            if upper.startswith(";FILE_FORMAT="):
                integer_digits, decimal_digits = (int(value) for value in upper.split("=")[1].split(":"))
            elif upper.startswith(";TYPE="):
                declared = "NON" not in upper
            elif upper.startswith("METRIC") or upper.startswith("INCH"):
                if upper.startswith("INCH"):
                    unit = 25.4
                    if ";FILE_FORMAT" not in "\n".join(lines[:10]).upper():
                        integer_digits, decimal_digits = 2, 4
                leading_zeros_kept = "TZ" not in upper.split(",")
            match = re.match(r"T(\d+).*?C([0-9.]+)", line)
            if match:
                tools[int(match.group(1))] = float(match.group(2)) * unit
            if line in ("%", "M95"):
                in_header = False
            continue
        if re.fullmatch(r"T\d+", line):
            tool = int(line[1:])
            continue
        drilled_slot = re.fullmatch(r"X([-+0-9.]+)Y([-+0-9.]+)G85X([-+0-9.]+)Y([-+0-9.]+)", line)
        if drilled_slot:
            if tool is None or tool not in tools:
                raise FabFileError(f"{path.name}: a slot before its tool is defined")
            x, y = number(drilled_slot.group(3)), number(drilled_slot.group(4))
            holes.append(Hole(tools[tool], number(drilled_slot.group(1)), number(drilled_slot.group(2)), x, y))
            continue
        match = re.fullmatch(r"(G00|G01)?(?:X([-+0-9.]+))?(?:Y([-+0-9.]+))?", line)
        if not match or not (match.group(2) or match.group(3)):
            continue
        if tool is None or tool not in tools:
            raise FabFileError(f"{path.name}: a hit before its tool is defined")
        new_x = number(match.group(2)) if match.group(2) else x
        new_y = number(match.group(3)) if match.group(3) else y
        if match.group(1) == "G00":
            route_start = (new_x, new_y)
        elif match.group(1) == "G01" and route_start is not None:
            holes.append(Hole(tools[tool], route_start[0], route_start[1], new_x, new_y))
            route_start = (new_x, new_y)
        else:
            holes.append(Hole(tools[tool], new_x, new_y))
        x, y = new_x, new_y
    is_plated = plated if plated is not None else (declared if declared is not None else not re.search(r"(?i)non.?plated|npth", path.name))
    for hole in holes:
        hole.plated = is_plated
    return holes


def find_files(folder) -> dict:
    """The layer and drill files under a folder, by the extensions Altium gives them."""
    folder = Path(folder)
    if not folder.is_dir():
        raise FileNotFoundError(f"not a folder: {folder}")
    layers: Dict[str, Path] = {}
    fallbacks: Dict[str, Path] = {}
    drills: List[Path] = []
    for path in sorted(folder.rglob("*")):
        if not path.is_file():
            continue
        extension = path.suffix[1:].upper()
        if extension in LAYER_ROLES:
            layers.setdefault(LAYER_ROLES[extension], path)
        elif extension in OUTLINE_FALLBACKS:
            fallbacks.setdefault(extension, path)
        elif extension in ("TXT", "DRL", "XLN"):
            try:
                head = path.read_text(errors="replace")[:200]
            except OSError:
                continue
            if head.lstrip().startswith("M48"):
                drills.append(path)
    if "outline" not in layers:
        for extension in OUTLINE_FALLBACKS:
            if extension in fallbacks:
                layers["outline"] = fallbacks[extension]
                break
    return {"layers": layers, "drills": drills, "other_outline_files": sorted(str(path) for role, path in fallbacks.items() if layers.get("outline") != path)}


# --------------------------------------------------------------------- geometry


def _flash_distance(flash: Flash, x: float, y: float) -> float:
    """Signed distance from a point to the edge of a flashed aperture: negative inside."""
    aperture = flash.aperture
    dx, dy = x - flash.x, y - flash.y
    if aperture.shape == "circle":
        return math.hypot(dx, dy) - aperture.width / 2
    if aperture.rotation:
        angle = math.radians(-aperture.rotation)
        dx, dy = dx * math.cos(angle) - dy * math.sin(angle), dx * math.sin(angle) + dy * math.cos(angle)
    radius = min(aperture.radius, aperture.width / 2, aperture.height / 2)
    qx = abs(dx) - (aperture.width / 2 - radius)
    qy = abs(dy) - (aperture.height / 2 - radius)
    return math.hypot(max(qx, 0.0), max(qy, 0.0)) + min(max(qx, qy), 0.0) - radius


def _region_distance(region: Region, x: float, y: float) -> float:
    """Signed distance from a point to the edge of a region (even-odd rule): negative inside."""
    points = region.points
    inside = False
    nearest = float("inf")
    count = len(points)
    for index in range(count):
        ax, ay = points[index]
        bx, by = points[(index + 1) % count]
        if (ay > y) != (by > y) and x < (bx - ax) * (y - ay) / (by - ay) + ax:
            inside = not inside
        ex, ey = bx - ax, by - ay
        length = ex * ex + ey * ey
        position = 0.0 if length == 0 else max(0.0, min(1.0, ((x - ax) * ex + (y - ay) * ey) / length))
        nearest = min(nearest, math.hypot(x - (ax + position * ex), y - (ay + position * ey)))
    return -nearest if inside else nearest


def _shape_distance(shape, x: float, y: float) -> float:
    return _flash_distance(shape, x, y) if isinstance(shape, Flash) else _region_distance(shape, x, y)


def _shape_box(shape) -> Tuple[float, float, float, float]:
    if isinstance(shape, Flash):
        reach = math.hypot(shape.aperture.width, shape.aperture.height) / 2
        return (shape.x - reach, shape.y - reach, shape.x + reach, shape.y + reach)
    return shape.box


class _Shapes:
    """The flashes and regions of a layer, found by neighbourhood.

    A clear (LPC) object erases what was drawn before it: Altium writes an island of solder mask inside an
    opening that way.  The distance to a dark shape is therefore taken to what is left of it: for a point in
    an erased part, the distance to the edge of the eraser."""

    def __init__(self, layer: Optional[Layer]):
        self.dark: List[Tuple[Tuple[float, float, float, float], object]] = []
        self.clear: List[Tuple[Tuple[float, float, float, float], object]] = []
        if layer is None:
            return
        for shape in list(layer.flashes) + list(layer.regions):
            (self.dark if shape.dark else self.clear).append((_shape_box(shape), shape))

    def near(self, x: float, y: float, margin: float) -> Iterable[Tuple[float, object]]:
        """(signed distance, shape) of every dark shape whose box comes within the margin of the point."""
        erasers = [shape for box, shape in self.clear if box[0] - margin <= x <= box[2] + margin and box[1] - margin <= y <= box[3] + margin]
        for box, shape in self.dark:
            if x < box[0] - margin or x > box[2] + margin or y < box[1] - margin or y > box[3] + margin:
                continue
            distance = _shape_distance(shape, x, y)
            for eraser in erasers:
                if eraser.order > shape.order:
                    distance = max(distance, -_shape_distance(eraser, x, y))
            yield distance, shape


def _where(x: float, y: float) -> List[float]:
    return [round(x, 3), round(y, 3)]


# ----------------------------------------------------------------------- checks


def _check_outline(layer: Optional[Layer], problems: list, notes: dict) -> None:
    if layer is None:
        problems.append({"check": "outline", "message": "no outline file (GKO or GM1) in the folder"})
        return
    for region in layer.regions:
        problems.append({
            "check": "outline",
            "message": "filled region in the outline file: a factory may mill it as a cut-out",
            "at": _where((region.box[0] + region.box[2]) / 2, (region.box[1] + region.box[3]) / 2),
            "size": [round(region.box[2] - region.box[0], 3), round(region.box[3] - region.box[1], 3)],
        })
    for flash in layer.flashes:
        problems.append({"check": "outline", "message": "flashed shape in the outline file", "at": _where(flash.x, flash.y)})
    ends = Counter()
    links: Dict[Tuple[float, float], List[int]] = {}
    for index, stroke in enumerate(layer.strokes):
        for point in (stroke.points[0], stroke.points[-1]):
            key = (round(point[0], 3), round(point[1], 3))
            ends[key] += 1
            links.setdefault(key, []).append(index)
    for point, count in ends.items():
        if count != 2:
            problems.append({"check": "outline", "message": f"contour not closed: {count} line end(s) meet here", "at": _where(*point)})
    # contours: strokes joined through shared end points
    group = list(range(len(layer.strokes)))

    def root(index: int) -> int:
        while group[index] != index:
            group[index] = group[group[index]]
            index = group[index]
        return index

    for members in links.values():
        for other in members[1:]:
            group[root(other)] = root(members[0])
    boxes: Dict[int, List[float]] = {}
    for index, stroke in enumerate(layer.strokes):
        xs = [point[0] for point in stroke.points]
        ys = [point[1] for point in stroke.points]
        box = boxes.setdefault(root(index), [min(xs), min(ys), max(xs), max(ys)])
        box[0], box[1], box[2], box[3] = min(box[0], min(xs)), min(box[1], min(ys)), max(box[2], max(xs)), max(box[3], max(ys))
    contours = sorted(boxes.values(), key=lambda box: -(box[2] - box[0]) * (box[3] - box[1]))
    notes["outline_contours"] = [[round(value, 3) for value in box] for box in contours]
    if contours:
        notes["board_size"] = [round(contours[0][2] - contours[0][0], 3), round(contours[0][3] - contours[0][1], 3)]


def _check_plated_holes(holes: Sequence[Hole], copper: Dict[str, _Shapes], limits: dict, problems: list, notes: dict) -> None:
    smallest: Dict[str, float] = {}
    for hole in holes:
        if not hole.plated:
            continue
        radius = hole.diameter / 2
        for side, shapes in copper.items():
            ring = float("inf")
            for x, y in hole.centres():
                depth = max((-distance for distance, _shape in shapes.near(x, y, radius)), default=float("-inf"))
                ring = min(ring, depth - radius)
            kind = "slot" if hole.is_slot else "hole"
            if ring == float("-inf") or ring < -radius:
                problems.append({"check": "drill", "message": f"plated {kind} {hole.diameter:g} mm without a pad on the {side} copper", "at": _where(*hole.centres()[len(hole.centres()) // 2])})
                continue
            key = f"{hole.diameter:g} mm {kind}, {side}"
            smallest[key] = round(min(smallest.get(key, 9.0), ring), 3)
            if ring < limits["min_annular_ring"] - 1e-6:
                problems.append({"check": "drill", "message": f"annular ring {ring:.3f} mm round a {hole.diameter:g} mm {kind} on the {side} copper", "at": _where(*hole.centres()[len(hole.centres()) // 2])})
    notes["smallest_annular_ring"] = dict(sorted(smallest.items()))


def _check_paste(holes: Sequence[Hole], paste: Dict[str, _Shapes], limits: dict, problems: list, notes: dict) -> None:
    pasted_slots = []
    for side, shapes in paste.items():
        for hole in holes:
            radius = hole.diameter / 2
            gap = min((distance - radius for x, y in hole.centres() for distance, _shape in shapes.near(x, y, radius + limits["min_paste_to_hole"] + 0.5)), default=float("inf"))
            if gap >= limits["min_paste_to_hole"] - 1e-6:
                continue
            if hole.is_slot and hole.plated:
                pasted_slots.append(_where(*hole.centres()[1]))
                continue
            what = "over" if gap < -radius * 0.5 else ("touching" if gap <= 0 else f"{gap:.3f} mm from")
            problems.append({"check": "paste", "message": f"{side} paste {what} a {hole.diameter:g} mm hole: the paste goes into the hole", "at": _where(hole.x, hole.y)})
    if pasted_slots:
        notes["plated_slots_with_paste"] = pasted_slots


def _check_mask(holes: Sequence[Hole], masks: Dict[str, _Shapes], limits: dict, problems: list, notes: dict) -> None:
    open_vias = Counter()
    in_pad: Dict[str, list] = {}
    for hole in holes:
        if hole.is_slot or not hole.plated or hole.diameter > limits["via_max_diameter"] + 1e-9:
            continue
        radius = hole.diameter / 2
        for side, shapes in masks.items():
            for distance, shape in shapes.near(hole.x, hole.y, radius + limits["min_mask_web"] + 0.5):
                # an opening flashed on the hole itself belongs to it: an untented via, or the pad of a thin pin
                own_opening = isinstance(shape, Flash) and math.hypot(shape.x - hole.x, shape.y - hole.y) < 0.02
                if own_opening:
                    open_vias[side] += 1
                elif distance < 0:
                    in_pad.setdefault(side, []).append(_where(hole.x, hole.y))
                    problems.append({"check": "mask", "message": f"{hole.diameter:g} mm via hole inside a {side} mask opening: it takes the solder of that pad", "at": _where(hole.x, hole.y)})
                elif distance - radius < limits["min_mask_web"] - 1e-6:
                    problems.append({"check": "mask", "message": f"{side} mask opening {max(distance - radius, 0.0):.3f} mm from a {hole.diameter:g} mm via hole: no web of mask between pad and hole", "at": _where(hole.x, hole.y)})
    if open_vias:
        notes["via_holes_with_their_own_mask_opening"] = dict(open_vias)


def review(folder, limits: Optional[dict] = None) -> dict:
    """Read the fabrication files under a folder and check them.  Returns {"files", "problems", "notes"}."""
    limits = {**DEFAULT_LIMITS, **(limits or {})}
    files = find_files(folder)
    layers = {role: read_gerber(path) for role, path in files["layers"].items()}
    holes: List[Hole] = []
    for path in files["drills"]:
        holes.extend(read_drill(path))
    problems: list = []
    notes: dict = {}
    if not files["drills"]:
        problems.append({"check": "drill", "message": "no drill file in the folder"})
    for role in ("top_copper", "bottom_copper"):
        if role not in layers:
            problems.append({"check": "files", "message": f"no {role.replace('_', ' ')} file in the folder"})
    _check_outline(layers.get("outline"), problems, notes)
    if files["other_outline_files"]:
        notes["second_outline_file"] = files["other_outline_files"]
    copper = {side: _Shapes(layers.get(f"{side}_copper")) for side in ("top", "bottom") if f"{side}_copper" in layers}
    _check_plated_holes(holes, copper, limits, problems, notes)
    _check_paste(holes, {side: _Shapes(layers.get(f"{side}_paste")) for side in ("top", "bottom")}, limits, problems, notes)
    _check_mask(holes, {side: _Shapes(layers.get(f"{side}_mask")) for side in ("top", "bottom")}, limits, problems, notes)
    table = Counter((hole.diameter, "slot" if hole.is_slot else "round", "plated" if hole.plated else "not plated") for hole in holes)
    notes["holes"] = [{"diameter": diameter, "kind": kind, "plating": plating, "count": count} for (diameter, kind, plating), count in sorted(table.items())]
    for role in ("bottom_paste", "bottom_silk", "top_paste", "top_silk"):
        layer = layers.get(role)
        if layer is not None:
            notes[f"{role}_objects"] = len(layer.flashes) + len(layer.strokes) + len(layer.regions)
    unread = {role: layer.unknown[:5] for role, layer in layers.items() if layer.unknown}
    if unread:
        notes["not_understood"] = unread
    approximate = sorted({role for role, layer in layers.items() if any(flash.aperture.approximate for flash in layer.flashes)})
    if approximate:
        notes["shapes_taken_approximately"] = approximate
    return {
        "files": {"layers": {role: str(path) for role, path in files["layers"].items()}, "drills": [str(path) for path in files["drills"]]},
        "limits": limits,
        "problems": problems,
        "notes": notes,
    }


def render_review(report: dict) -> str:
    lines = ["Fabrication files"]
    for role, path in sorted(report["files"]["layers"].items()):
        lines.append(f"  {role.replace('_', ' '):14s} {Path(path).name}")
    for path in report["files"]["drills"]:
        lines.append(f"  {'drill':14s} {Path(path).name}")
    notes = report["notes"]
    if notes.get("board_size"):
        cutouts = max(len(notes.get("outline_contours", [])) - 1, 0)
        lines.append(f"Board {notes['board_size'][0]:g} x {notes['board_size'][1]:g} mm, {cutouts} cut-out contour(s) in the outline file")
    for entry in notes.get("holes", []):
        lines.append(f"  {entry['count']:4d} x {entry['diameter']:g} mm {entry['kind']}, {entry['plating']}")
    for key, ring in (notes.get("smallest_annular_ring") or {}).items():
        lines.append(f"  smallest annular ring, {key}: {ring:g} mm")
    for key in ("via_holes_with_their_own_mask_opening", "plated_slots_with_paste", "second_outline_file", "bottom_paste_objects", "bottom_silk_objects", "shapes_taken_approximately", "not_understood"):
        if notes.get(key):
            lines.append(f"  {key.replace('_', ' ')}: {notes[key]}")
    if report["problems"]:
        lines.append(f"{len(report['problems'])} finding(s):")
        for problem in report["problems"]:
            place = f" at ({problem['at'][0]:g}, {problem['at'][1]:g})" if problem.get("at") else ""
            lines.append(f"  [{problem['check']}] {problem['message']}{place}")
    else:
        lines.append("No finding.")
    return "\n".join(lines) + "\n"
