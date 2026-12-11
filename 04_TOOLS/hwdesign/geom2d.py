"""Plane geometry for board checks: distances between the shapes copper and parts are made of.

Everything is millimetres and plain tuples. A shape is one of three things:

* a *polygon*: a list of (x, y) corners of a convex outline (a rectangular pad, a text box);
* a *capsule*: a segment with a radius (a track, a round or oval pad, a via as a segment of length 0);
* a *path*: a closed list of corners that need not be convex (a board outline), used for edge distances only.

The functions are exact for these shapes; arcs are turned into corners by ``arc_points``. Only the standard library.
"""

from __future__ import annotations

import math
from typing import Iterable, List, Optional, Sequence, Tuple

Point = Tuple[float, float]


def rotate(point: Point, degrees: float) -> Point:
    angle = math.radians(degrees)
    cosine, sine = math.cos(angle), math.sin(angle)
    return (point[0] * cosine - point[1] * sine, point[0] * sine + point[1] * cosine)


def rectangle(centre: Point, width: float, height: float, degrees: float = 0.0) -> List[Point]:
    """Corners of a rectangle of ``width`` x ``height`` turned by ``degrees`` about its centre."""
    half_width, half_height = width / 2.0, height / 2.0
    corners = [(-half_width, -half_height), (half_width, -half_height), (half_width, half_height), (-half_width, half_height)]
    return [(centre[0] + x, centre[1] + y) for x, y in (rotate(corner, degrees) for corner in corners)]


def box_from_origin(origin: Point, width: float, height: float, degrees: float = 0.0) -> List[Point]:
    """Corners of a box whose lower left corner is ``origin`` before it is turned about that corner (a text)."""
    corners = [(0.0, 0.0), (width, 0.0), (width, height), (0.0, height)]
    return [(origin[0] + x, origin[1] + y) for x, y in (rotate(corner, degrees) for corner in corners)]


def arc_points(centre: Point, radius: float, start_degrees: float, end_degrees: float, step_degrees: float = 6.0) -> List[Point]:
    """Points along an arc drawn counter-clockwise from the start angle to the end angle, both ends included."""
    sweep = (end_degrees - start_degrees) % 360.0
    if sweep == 0.0:
        sweep = 360.0
    steps = max(2, int(math.ceil(sweep / step_degrees)))
    return [
        (
            centre[0] + radius * math.cos(math.radians(start_degrees + sweep * index / steps)),
            centre[1] + radius * math.sin(math.radians(start_degrees + sweep * index / steps)),
        )
        for index in range(steps + 1)
    ]


def bounds(points: Iterable[Point]) -> Tuple[float, float, float, float]:
    xs, ys = zip(*points)
    return (min(xs), min(ys), max(xs), max(ys))


def point_segment_distance(point: Point, start: Point, end: Point) -> float:
    dx, dy = end[0] - start[0], end[1] - start[1]
    length_squared = dx * dx + dy * dy
    if length_squared <= 1e-18:
        return math.hypot(point[0] - start[0], point[1] - start[1])
    position = ((point[0] - start[0]) * dx + (point[1] - start[1]) * dy) / length_squared
    position = max(0.0, min(1.0, position))
    return math.hypot(point[0] - (start[0] + position * dx), point[1] - (start[1] + position * dy))


def _orientation(a: Point, b: Point, c: Point) -> float:
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def segments_cross(a: Point, b: Point, c: Point, d: Point) -> bool:
    """True when the segments a-b and c-d have a point in common."""
    first, second = _orientation(a, b, c), _orientation(a, b, d)
    third, fourth = _orientation(c, d, a), _orientation(c, d, b)
    if ((first > 0 > second) or (first < 0 < second)) and ((third > 0 > fourth) or (third < 0 < fourth)):
        return True
    tolerance = 1e-12
    return (
        (abs(first) <= tolerance and point_segment_distance(c, a, b) <= 1e-9)
        or (abs(second) <= tolerance and point_segment_distance(d, a, b) <= 1e-9)
        or (abs(third) <= tolerance and point_segment_distance(a, c, d) <= 1e-9)
        or (abs(fourth) <= tolerance and point_segment_distance(b, c, d) <= 1e-9)
    )


def segment_distance(a: Point, b: Point, c: Point, d: Point) -> float:
    """Smallest distance between the segments a-b and c-d (0 when they cross)."""
    if segments_cross(a, b, c, d):
        return 0.0
    return min(
        point_segment_distance(a, c, d),
        point_segment_distance(b, c, d),
        point_segment_distance(c, a, b),
        point_segment_distance(d, a, b),
    )


def contains(path: Sequence[Point], point: Point) -> bool:
    """True when the point lies inside the closed path (even-odd rule; a point on the edge may fall either way)."""
    inside = False
    count = len(path)
    for index in range(count):
        x1, y1 = path[index]
        x2, y2 = path[(index + 1) % count]
        if (y1 > point[1]) != (y2 > point[1]):
            if point[0] < x1 + (point[1] - y1) * (x2 - x1) / (y2 - y1):
                inside = not inside
    return inside


def edges(path: Sequence[Point]) -> List[Tuple[Point, Point]]:
    return [(path[index], path[(index + 1) % len(path)]) for index in range(len(path))]


def point_path_distance(point: Point, path: Sequence[Point]) -> float:
    """Distance from a point to the outline of a closed path (not to its inside)."""
    return min(point_segment_distance(point, start, end) for start, end in edges(path))


def segment_path_distance(start: Point, end: Point, path: Sequence[Point]) -> float:
    return min(segment_distance(start, end, first, second) for first, second in edges(path))


def polygon_distance(first: Sequence[Point], second: Sequence[Point]) -> float:
    """Smallest distance between two filled polygons (0 when they touch, cross or one lies in the other)."""
    if contains(first, second[0]) or contains(second, first[0]):
        return 0.0
    best = math.inf
    for a, b in edges(first):
        for c, d in edges(second):
            best = min(best, segment_distance(a, b, c, d))
            if best == 0.0:
                return 0.0
    return best


def polygon_segment_distance(polygon: Sequence[Point], start: Point, end: Point) -> float:
    """Smallest distance between a filled polygon and a segment (0 when the segment enters the polygon)."""
    if contains(polygon, start) or contains(polygon, end):
        return 0.0
    return segment_path_distance(start, end, polygon)


class Shape:
    """A piece of copper or a keep-clear area: a filled polygon or a capsule, with its bounding box."""

    __slots__ = ("polygon", "start", "end", "radius", "box")

    def __init__(self, polygon: Optional[Sequence[Point]] = None, start: Optional[Point] = None, end: Optional[Point] = None, radius: float = 0.0) -> None:
        self.polygon = list(polygon) if polygon is not None else None
        self.start = start
        self.end = end if end is not None else start
        self.radius = radius
        if self.polygon is not None:
            self.box = bounds(self.polygon)
        else:
            self.box = (
                min(self.start[0], self.end[0]) - radius,
                min(self.start[1], self.end[1]) - radius,
                max(self.start[0], self.end[0]) + radius,
                max(self.start[1], self.end[1]) + radius,
            )

    @classmethod
    def circle(cls, centre: Point, diameter: float) -> "Shape":
        return cls(start=centre, end=centre, radius=diameter / 2.0)

    @classmethod
    def track(cls, start: Point, end: Point, width: float) -> "Shape":
        return cls(start=start, end=end, radius=width / 2.0)

    @classmethod
    def pad(cls, centre: Point, width: float, height: float, degrees: float, round_ends: bool) -> "Shape":
        """A pad: a rectangle, or with ``round_ends`` a circle or an oval of the same extent."""
        if not round_ends:
            return cls(polygon=rectangle(centre, width, height, degrees))
        radius = min(width, height) / 2.0
        reach = max(width, height) / 2.0 - radius
        axis = (reach, 0.0) if width >= height else (0.0, reach)
        dx, dy = rotate(axis, degrees)
        return cls(start=(centre[0] - dx, centre[1] - dy), end=(centre[0] + dx, centre[1] + dy), radius=radius)

    def centre(self) -> Point:
        return ((self.box[0] + self.box[2]) / 2.0, (self.box[1] + self.box[3]) / 2.0)

    def distance(self, other: "Shape") -> float:
        """Gap between the two shapes; 0 when they touch or overlap."""
        if self.polygon is not None and other.polygon is not None:
            return polygon_distance(self.polygon, other.polygon)
        if self.polygon is not None:
            return max(0.0, polygon_segment_distance(self.polygon, other.start, other.end) - other.radius)
        if other.polygon is not None:
            return max(0.0, polygon_segment_distance(other.polygon, self.start, self.end) - self.radius)
        return max(0.0, segment_distance(self.start, self.end, other.start, other.end) - self.radius - other.radius)

    def distance_to_path(self, path: Sequence[Point]) -> float:
        """Gap between the shape and the outline of a closed path (a board edge)."""
        if self.polygon is not None:
            return min(segment_path_distance(start, end, path) for start, end in edges(self.polygon))
        return max(0.0, segment_path_distance(self.start, self.end, path) - self.radius)

    def box_gap(self, other: "Shape") -> float:
        """A lower bound of ``distance`` from the bounding boxes alone, to skip far pairs cheaply."""
        dx = max(self.box[0] - other.box[2], other.box[0] - self.box[2], 0.0)
        dy = max(self.box[1] - other.box[3], other.box[1] - self.box[3], 0.0)
        return math.hypot(dx, dy)


class Grid:
    """Buckets shapes by place so that only neighbours are compared."""

    def __init__(self, cell: float = 2.0) -> None:
        self.cell = cell
        self.cells: dict = {}
        self.items: list = []

    def _keys(self, box: Tuple[float, float, float, float], margin: float):
        first_x = int(math.floor((box[0] - margin) / self.cell))
        last_x = int(math.floor((box[2] + margin) / self.cell))
        first_y = int(math.floor((box[1] - margin) / self.cell))
        last_y = int(math.floor((box[3] + margin) / self.cell))
        for x in range(first_x, last_x + 1):
            for y in range(first_y, last_y + 1):
                yield (x, y)

    def add(self, shape: Shape, item) -> int:
        index = len(self.items)
        self.items.append((shape, item))
        for key in self._keys(shape.box, 0.0):
            self.cells.setdefault(key, []).append(index)
        return index

    def near(self, shape: Shape, margin: float) -> List[int]:
        """Indexes of the stored shapes whose box is within ``margin`` of the box of ``shape``."""
        found = set()
        for key in self._keys(shape.box, margin):
            found.update(self.cells.get(key, ()))
        return sorted(index for index in found if self.items[index][0].box_gap(shape) <= margin)
