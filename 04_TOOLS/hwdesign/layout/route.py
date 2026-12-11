"""Routing kit for a two-layer board: planned copper that is checked before it is drawn.

Tracks run on a 0.1 mm raster in eight directions, bends are 45 degrees, widths are per net, and the bottom layer
is priced higher so that it stays a ground plane. Two ways of making a track go through the same clearance check:

* ``Router.route_net`` searches a path between the pads of a net (A*, with vias priced in millimetres of track);
* ``Router.draw`` takes a path the designer gives, usually built with ``Pen`` so that every bend is 45 degrees.
  Critical copper (a power stage, RF, a differential pair) is drawn this way.

What the kit knows of the board is what it was told: pads, keep-outs, bodies of small parts no track may cross.
``layout.world`` builds that from a saved board. The CAD program's own rule check stays the judge of the result.

Coordinates are millimetres from the board origin. Layers: 0 = top, 1 = bottom. Needs numpy; scipy, when it is
installed, makes it several times quicker.
"""

from __future__ import annotations

import heapq
import math

import numpy as np

try:    # scipy makes the distance maps several times quicker; without it numpy alone does the same work
    from scipy import ndimage as _ndimage
except ImportError:    # pragma: no cover - depends on the installation
    _ndimage = None

GRID = 0.1
RASTER_MARGIN = 0.075   # what the 0.1 mm raster can be off by

# eight directions, counter-clockwise from +x
DIRECTIONS = ((1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1), (0, -1), (1, -1))
STEP_COST = (1.0, 1.41421356, 1.0, 1.41421356, 1.0, 1.41421356, 1.0, 1.41421356)
TOP, BOTTOM = 0, 1
LAYER_NAME = ("TopLayer", "BottomLayer")


def spread(mask: np.ndarray, radius_cells: float) -> np.ndarray:
    """True where a True cell of ``mask`` lies nearer than ``radius_cells`` (straight-line distance, in cells).

    With scipy a distance transform answers; without it the mask is folded with a disc by a Fourier transform,
    which gives the same cells and needs numpy only.
    """
    reach = int(math.ceil(radius_cells))
    if reach <= 0 or not mask.any():
        return mask.copy()
    if _ndimage is not None:
        return _ndimage.distance_transform_edt(~mask) < radius_cells
    rows, columns = mask.shape
    shape = (rows + 2 * reach, columns + 2 * reach)    # room so that nothing comes round the far side
    offsets = np.arange(-reach, reach + 1)
    kernel = np.zeros(shape)
    kernel[: 2 * reach + 1, : 2 * reach + 1] = (offsets[:, None] ** 2 + offsets[None, :] ** 2) < radius_cells**2
    padded = np.zeros(shape)
    padded[:rows, :columns] = mask
    folded = np.fft.irfft2(np.fft.rfft2(padded) * np.fft.rfft2(kernel), s=shape)
    return folded[reach : reach + rows, reach : reach + columns] > 0.5


def distance_to(mask: np.ndarray, limit_cells: float) -> np.ndarray:
    """Distance in cells from every cell to the nearest True cell of ``mask``, not counted beyond ``limit_cells``.
    Without scipy the distance is given in whole cells, rounded up."""
    if _ndimage is not None and mask.any():
        return np.minimum(_ndimage.distance_transform_edt(~mask), limit_cells).astype(np.float32)
    result = np.full(mask.shape, limit_cells, dtype=np.float32)
    for step in range(int(math.ceil(limit_cells)), 0, -1):
        result[spread(mask, step + 1e-6)] = step
    result[mask] = 0.0
    return result


def _point_segment_distance(px: float, py: float, x1: float, y1: float, x2: float, y2: float) -> float:
    delta_x, delta_y = x2 - x1, y2 - y1
    length_squared = delta_x * delta_x + delta_y * delta_y
    if length_squared < 1e-12:
        return math.hypot(px - x1, py - y1)
    parameter = max(0.0, min(1.0, ((px - x1) * delta_x + (py - y1) * delta_y) / length_squared))
    return math.hypot(px - (x1 + parameter * delta_x), py - (y1 + parameter * delta_y))


def _closest_point(x1: float, y1: float, x2: float, y2: float, px: float, py: float) -> tuple:
    delta_x, delta_y = x2 - x1, y2 - y1
    length_squared = delta_x * delta_x + delta_y * delta_y
    if length_squared < 1e-12:
        return (x1, y1)
    parameter = max(0.0, min(1.0, ((px - x1) * delta_x + (py - y1) * delta_y) / length_squared))
    return (x1 + parameter * delta_x, y1 + parameter * delta_y)


def _segments_cross(x1, y1, x2, y2, x3, y3, x4, y4) -> bool:
    def side(ax, ay, bx, by, cx, cy):
        return (bx - ax) * (cy - ay) - (by - ay) * (cx - ax)
    first, second = side(x3, y3, x4, y4, x1, y1), side(x3, y3, x4, y4, x2, y2)
    third, fourth = side(x1, y1, x2, y2, x3, y3), side(x1, y1, x2, y2, x4, y4)
    return (first * second < 0) and (third * fourth < 0)


def _segments_distance(x1, y1, x2, y2, x3, y3, x4, y4) -> float:
    if _segments_cross(x1, y1, x2, y2, x3, y3, x4, y4):
        return 0.0
    return min(
        _point_segment_distance(x1, y1, x3, y3, x4, y4), _point_segment_distance(x2, y2, x3, y3, x4, y4),
        _point_segment_distance(x3, y3, x1, y1, x2, y2), _point_segment_distance(x4, y4, x1, y1, x2, y2),
    )


def _segment_box_distance(x1, y1, x2, y2, left, bottom, right, top) -> float:
    """Distance from a segment (or a point when both ends coincide) to an axis-aligned box."""
    def inside(x, y):
        return left <= x <= right and bottom <= y <= top
    if inside(x1, y1) or inside(x2, y2):
        return 0.0
    edges = ((left, bottom, right, bottom), (right, bottom, right, top), (right, top, left, top), (left, top, left, bottom))
    if abs(x1 - x2) < 1e-12 and abs(y1 - y2) < 1e-12:
        return min(_point_segment_distance(x1, y1, *edge) for edge in edges)
    return min(_segments_distance(x1, y1, x2, y2, *edge) for edge in edges)


class Router:
    """The copper of a two-layer board as it is planned: pads, keep-outs, tracks and vias on a 0.1 mm raster.

    ``bounds`` is the rectangle (x0, y0, x1, y1) in millimetres that the raster covers: the board with a little
    margin. Everything outside it does not exist for the router.
    """

    def __init__(self, bounds: tuple, clearance: float = 0.2, default_width: float = 0.25, via_size: float = 1.0, via_hole: float = 0.5):
        self.x0, self.y0 = float(bounds[0]), float(bounds[1])
        self.columns = int(round((bounds[2] - bounds[0]) / GRID)) + 1
        self.rows = int(round((bounds[3] - bounds[1]) / GRID)) + 1
        self.clearance = clearance
        self.via_pad_gap = clearance      # from the land of a via to the copper of ANY pad, its own net included: no via on or against a pad
        self.pad_clearance = {}           # part -> clearance of tracks to its pads, for footprints whose own pads stand closer than the rule
        self.default_width = default_width
        self.via_size = via_size
        self.via_hole = via_hole
        self.net_index = {"": 0}
        self.net_names = [""]
        self.owner = np.zeros((2, self.rows, self.columns), dtype=np.int16)      # 0 free, -1 keep-out, n = net n
        self.no_via = np.zeros((self.rows, self.columns), dtype=bool)             # where a via may not sit
        self.no_track = np.zeros((2, self.rows, self.columns), dtype=bool)        # where no track centre may run: between the pads of small parts
        self.bodies = {}                                                 # part -> (x1, y1, x2, y2) of its masked body, top layer
        self.pads = []                                                   # dicts as given to add_pad
        self.tracks = []                                                 # (net, layer, x1, y1, x2, y2, width)
        self.vias = []                                                   # (net, x, y, size, hole)
        self.widths = {}
        self.layer_cost = (1.0, 1.7)
        self.via_cost = 9.0          # in millimetres of track
        self.bend_cost = 0.35
        self.cost_map = np.zeros((2, self.rows, self.columns), dtype=np.float32)  # extra cost per cell (soft keep-out)
        self._blocked_cache = {}

    # ---- raster ---------------------------------------------------------------------------------
    def cell(self, x: float, y: float) -> tuple:
        return (int(round((x - self.x0) / GRID)), int(round((y - self.y0) / GRID)))

    def point(self, column: int, row: int) -> tuple:
        return (round(self.x0 + column * GRID, 4), round(self.y0 + row * GRID, 4))

    # ---- nets -----------------------------------------------------------------------------------
    def net(self, name: str) -> int:
        if name not in self.net_index:
            self.net_index[name] = len(self.net_names)
            self.net_names.append(name)
        return self.net_index[name]

    def width_of(self, net: str) -> float:
        return self.widths.get(net, self.default_width)

    def clearance_to(self, pad: dict) -> float:
        """Clearance of a track to this pad: the rule, or less inside a fine-pitch footprint that is listed."""
        return self.pad_clearance.get(pad["name"].split(".")[0], self.clearance)

    # ---- obstacles --------------------------------------------------------------------------------
    def _mark_box(self, layer: int, x1: float, y1: float, x2: float, y2: float, value: int) -> None:
        column1 = max(int(math.floor((x1 - self.x0) / GRID + 0.5)), 0)
        column2 = min(int(math.ceil((x2 - self.x0) / GRID - 0.5)), self.columns - 1)
        row1 = max(int(math.floor((y1 - self.y0) / GRID + 0.5)), 0)
        row2 = min(int(math.ceil((y2 - self.y0) / GRID - 0.5)), self.rows - 1)
        if column2 < column1 or row2 < row1:
            # thinner than a cell: mark the nearest cell
            column1 = column2 = min(max(int(round(((x1 + x2) / 2 - self.x0) / GRID)), 0), self.columns - 1) if column2 < column1 else column1
            row1 = row2 = min(max(int(round(((y1 + y2) / 2 - self.y0) / GRID)), 0), self.rows - 1) if row2 < row1 else row1
        self.owner[layer, row1:row2 + 1, column1:column2 + 1] = value
        self._blocked_cache.clear()

    def add_pad(self, net: str, x: float, y: float, width: float, height: float, layers: tuple, hole: float = 0.0, name: str = "") -> None:
        value = self.net(net) if net else -1
        for layer in layers:
            self._mark_box(layer, x - width / 2, y - height / 2, x + width / 2, y + height / 2, value)
        self.pads.append({"net": net, "x": x, "y": y, "w": width, "h": height, "layers": tuple(layers), "hole": hole, "name": name})
        # the centre of a via stays a land radius and the via-to-pad gap away from the pad, whatever its net
        reach = self.via_size / 2 + self.via_pad_gap - GRID / 2
        column1, row1 = self.cell(x - width / 2 - reach, y - height / 2 - reach)
        column2, row2 = self.cell(x + width / 2 + reach, y + height / 2 + reach)
        self.no_via[max(row1, 0):row2 + 1, max(column1, 0):column2 + 1] = True

    def add_keepout(self, x1: float, y1: float, x2: float, y2: float, layers: tuple = (TOP, BOTTOM), vias_only: bool = False) -> None:
        if not vias_only:
            for layer in layers:
                self._mark_box(layer, x1, y1, x2, y2, -1)
        column1, row1 = self.cell(x1, y1)
        column2, row2 = self.cell(x2, y2)
        self.no_via[max(row1, 0):row2 + 1, max(column1, 0):column2 + 1] = True

    def add_body(self, name: str, x1: float, y1: float, x2: float, y2: float, layer: int = TOP) -> None:
        """No track may pass through this box (the body of a small part between its pads) and no via may touch it."""
        self.bodies[name] = (x1, y1, x2, y2)
        columns = self.x0 + np.arange(self.columns) * GRID
        rows = self.y0 + np.arange(self.rows) * GRID
        inside_columns = (columns > x1 + 0.02) & (columns < x2 - 0.02)
        inside_rows = (rows > y1 + 0.02) & (rows < y2 - 0.02)
        self.no_track[layer] |= np.outer(inside_rows, inside_columns)
        reach = self.via_size / 2
        near_columns = (columns > x1 - reach) & (columns < x2 + reach)
        near_rows = (rows > y1 - reach) & (rows < y2 + reach)
        self.no_via |= np.outer(near_rows, near_columns)
        self._blocked_cache.clear()

    def add_keepout_circle(self, x: float, y: float, radius: float, layers: tuple = (TOP, BOTTOM)) -> None:
        column, row = self.cell(x, y)
        reach = int(math.ceil(radius / GRID)) + 1
        rows = np.arange(max(row - reach, 0), min(row + reach + 1, self.rows))
        columns = np.arange(max(column - reach, 0), min(column + reach + 1, self.columns))
        grid_columns, grid_rows = np.meshgrid(columns, rows)
        inside = (grid_columns - column) ** 2 + (grid_rows - row) ** 2 <= (radius / GRID) ** 2
        for layer in layers:
            block = self.owner[layer, rows[0]:rows[-1] + 1, columns[0]:columns[-1] + 1]
            block[inside] = -1
        self.no_via[rows[0]:rows[-1] + 1, columns[0]:columns[-1] + 1] |= inside
        self._blocked_cache.clear()

    def add_cost(self, x1: float, y1: float, x2: float, y2: float, cost: float, layers: tuple = (TOP, BOTTOM)) -> None:
        column1, row1 = self.cell(x1, y1)
        column2, row2 = self.cell(x2, y2)
        for layer in layers:
            self.cost_map[layer, max(row1, 0):row2 + 1, max(column1, 0):column2 + 1] += cost

    def _mark_segment(self, layer: int, x1: float, y1: float, x2: float, y2: float, width: float, value: int) -> None:
        reach = width / 2
        column1, row1 = self.cell(min(x1, x2) - reach - GRID, min(y1, y2) - reach - GRID)
        column2, row2 = self.cell(max(x1, x2) + reach + GRID, max(y1, y2) + reach + GRID)
        column1, row1 = max(column1, 0), max(row1, 0)
        column2, row2 = min(column2, self.columns - 1), min(row2, self.rows - 1)
        columns = self.x0 + np.arange(column1, column2 + 1) * GRID
        rows = self.y0 + np.arange(row1, row2 + 1) * GRID
        grid_x, grid_y = np.meshgrid(columns, rows)
        delta_x, delta_y = x2 - x1, y2 - y1
        length_squared = delta_x * delta_x + delta_y * delta_y
        if length_squared < 1e-12:
            distance = np.hypot(grid_x - x1, grid_y - y1)
        else:
            parameter = np.clip(((grid_x - x1) * delta_x + (grid_y - y1) * delta_y) / length_squared, 0.0, 1.0)
            distance = np.hypot(grid_x - (x1 + parameter * delta_x), grid_y - (y1 + parameter * delta_y))
        inside = distance <= reach + 1e-9
        block = self.owner[layer, row1:row2 + 1, column1:column2 + 1]
        block[inside] = value
        self._blocked_cache.clear()

    # ---- copper added by routing -----------------------------------------------------------------------
    def add_track(self, net: str, layer: int, points: list, width: float) -> None:
        value = self.net(net)
        for (x1, y1), (x2, y2) in zip(points[:-1], points[1:]):
            if abs(x1 - x2) < 1e-6 and abs(y1 - y2) < 1e-6:
                continue
            self.tracks.append((net, layer, round(x1, 4), round(y1, 4), round(x2, 4), round(y2, 4), width))
            self._mark_segment(layer, x1, y1, x2, y2, width, value)

    def add_via(self, net: str, x: float, y: float, size: float | None = None, hole: float | None = None) -> None:
        size = size or self.via_size
        hole = hole or self.via_hole
        value = self.net(net)
        self.vias.append((net, round(x, 4), round(y, 4), size, hole))
        for layer in (TOP, BOTTOM):
            self._mark_segment(layer, x, y, x, y, size, value)
        column1, row1 = self.cell(x - size / 2 - 0.3, y - size / 2 - 0.3)
        column2, row2 = self.cell(x + size / 2 + 0.3, y + size / 2 + 0.3)
        self.no_via[max(row1, 0):row2 + 1, max(column1, 0):column2 + 1] = True

    # ---- clearance maps --------------------------------------------------------------------------------
    def blocked(self, net: str, layer: int, radius: float) -> np.ndarray:
        """Cells where the centre line of a track of ``net`` may not run (radius = half width + clearance)."""
        key = (net, layer, round(radius, 3))
        if key not in self._blocked_cache:
            value = self.net(net)
            foreign = (self.owner[layer] != 0) & (self.owner[layer] != value)
            self._blocked_cache[key] = spread(foreign, (radius + RASTER_MARGIN) / GRID) | self.no_track[layer]
        return self._blocked_cache[key]

    def via_blocked(self, net: str, size: float) -> np.ndarray:
        radius = size / 2 + self.clearance
        return self.blocked(net, TOP, radius) | self.blocked(net, BOTTOM, radius) | self.no_via

    def check_polyline(self, net: str, layer: int, points: list, width: float, allow_under: tuple = (), ignore_keepout: bool = False) -> list:
        """Places where a hand-drawn track comes too close to foreign copper: [(x, y)].

        Tracks, vias and pads are measured exactly (a hand-drawn lane sits at the rule, where the
        raster of the maze router cannot tell 0.20 mm from 0.19); keep-outs and the board edge
        are read from the raster."""
        value = self.net(net)
        keep_out = self.owner[layer] == -1
        reach = max(int(math.ceil((width / 2) / GRID)), 0)
        problems = []

        def note(x, y):
            if not problems or math.hypot(problems[-1][0] - x, problems[-1][1] - y) > 0.5:
                problems.append((round(x, 2), round(y, 2)))

        segments = [(first, second) for first, second in zip(points[:-1], points[1:]) if math.hypot(second[0] - first[0], second[1] - first[1]) > 1e-9]
        for (x1, y1), (x2, y2) in segments:
            low_x, high_x = min(x1, x2), max(x1, x2)
            low_y, high_y = min(y1, y2), max(y1, y2)
            # other nets' tracks on this layer
            for other_net, other_layer, ax, ay, bx, by, other_width in self.tracks:
                if other_layer != layer or other_net == net:
                    continue
                limit = (width + other_width) / 2 + self.clearance - 1e-4
                if min(ax, bx) > high_x + limit or max(ax, bx) < low_x - limit or min(ay, by) > high_y + limit or max(ay, by) < low_y - limit:
                    continue
                if _segments_distance(x1, y1, x2, y2, ax, ay, bx, by) < limit:
                    note(*_closest_point(x1, y1, x2, y2, (ax + bx) / 2, (ay + by) / 2))
            # vias of other nets (through both layers)
            for other_net, via_x, via_y, size, _hole in self.vias:
                if other_net == net:
                    continue
                limit = (width + size) / 2 + self.clearance - 1e-4
                if _point_segment_distance(via_x, via_y, x1, y1, x2, y2) < limit:
                    note(*_closest_point(x1, y1, x2, y2, via_x, via_y))
            # pads of other nets on this layer, as rectangles
            for pad in self.pads:
                if layer not in pad["layers"] or (pad["net"] == net and net):
                    continue
                limit = width / 2 + self.clearance_to(pad) - 1e-4
                half_w, half_h = pad["w"] / 2, pad["h"] / 2
                if pad["x"] - half_w > high_x + limit or pad["x"] + half_w < low_x - limit or pad["y"] - half_h > high_y + limit or pad["y"] + half_h < low_y - limit:
                    continue
                if _segment_box_distance(x1, y1, x2, y2, pad["x"] - half_w, pad["y"] - half_h, pad["x"] + half_w, pad["y"] + half_h) < limit:
                    note(*_closest_point(x1, y1, x2, y2, pad["x"], pad["y"]))
            # keep-outs and the board edge
            steps = max(int(math.hypot(x2 - x1, y2 - y1) / (GRID / 2)), 1)
            for step in range(steps + 1):
                x = x1 + (x2 - x1) * step / steps
                y = y1 + (y2 - y1) * step / steps
                column, row = self.cell(x, y)
                if not (0 <= row < self.rows and 0 <= column < self.columns):
                    note(x, y)
                    continue
                window = keep_out[max(row - reach, 0):row + reach + 1, max(column - reach, 0):column + reach + 1]
                if window.any() and not ignore_keepout:
                    note(x, y)
                # the bodies of small parts: no track between their pads
                if layer == TOP:
                    for name, (left, bottom, right, top) in self.bodies.items():
                        if left + 0.02 < x < right - 0.02 and bottom + 0.02 < y < top - 0.02 and name not in allow_under:
                            note(x, y)
        return problems

    def explain_polyline(self, net: str, layer: int, points: list, width: float, allow_under: tuple = ()) -> list:
        """What a hand-drawn track comes too close to and how much room is left: [(gap, what, (x, y))].

        The same measurements as ``check_polyline``, kept apart so that a failed lane can be moved by
        the right amount instead of by trial."""
        found = {}

        def note(gap, what, x, y):
            if what not in found or gap < found[what][0]:
                found[what] = (round(gap, 3), what, (round(x, 2), round(y, 2)))

        segments = [(first, second) for first, second in zip(points[:-1], points[1:]) if math.hypot(second[0] - first[0], second[1] - first[1]) > 1e-9]
        for (x1, y1), (x2, y2) in segments:
            for other_net, other_layer, ax, ay, bx, by, other_width in self.tracks:
                if other_layer != layer or other_net == net:
                    continue
                gap = _segments_distance(x1, y1, x2, y2, ax, ay, bx, by) - (width + other_width) / 2
                if gap < self.clearance - 1e-4:
                    note(gap, f"track of {other_net}", *_closest_point(x1, y1, x2, y2, (ax + bx) / 2, (ay + by) / 2))
            for other_net, via_x, via_y, size, _hole in self.vias:
                if other_net == net:
                    continue
                gap = _point_segment_distance(via_x, via_y, x1, y1, x2, y2) - (width + size) / 2
                if gap < self.clearance - 1e-4:
                    note(gap, f"via of {other_net} at ({via_x:.2f}, {via_y:.2f})", *_closest_point(x1, y1, x2, y2, via_x, via_y))
            for pad in self.pads:
                if layer not in pad["layers"] or (pad["net"] == net and net):
                    continue
                half_w, half_h = pad["w"] / 2, pad["h"] / 2
                gap = _segment_box_distance(x1, y1, x2, y2, pad["x"] - half_w, pad["y"] - half_h, pad["x"] + half_w, pad["y"] + half_h) - width / 2
                if gap < self.clearance_to(pad) - 1e-4:
                    note(gap, f"pad {pad['name']} ({pad['net'] or 'no net'})", *_closest_point(x1, y1, x2, y2, pad["x"], pad["y"]))
            if layer == TOP:
                steps = max(int(math.hypot(x2 - x1, y2 - y1) / (GRID / 2)), 1)
                for step in range(steps + 1):
                    x = x1 + (x2 - x1) * step / steps
                    y = y1 + (y2 - y1) * step / steps
                    for name, (left, bottom, right, top) in self.bodies.items():
                        if left + 0.02 < x < right - 0.02 and bottom + 0.02 < y < top - 0.02 and name not in allow_under:
                            note(0.0, f"body of {name}", x, y)
        return sorted(found.values())

    def check_via(self, net: str, x: float, y: float, size: float | None = None) -> list:
        """What a via at (x, y) would come too close to: a list of short descriptions."""
        size = size or self.via_size
        found = []
        for other_net, other_layer, ax, ay, bx, by, other_width in self.tracks:
            if other_net == net:
                continue
            if _point_segment_distance(x, y, ax, ay, bx, by) < (size + other_width) / 2 + self.clearance - 1e-4:
                found.append(f"track of {other_net}")
        for other_net, via_x, via_y, other_size, _hole in self.vias:
            if other_net == net:
                continue
            if math.hypot(via_x - x, via_y - y) < (size + other_size) / 2 + self.clearance - 1e-4:
                found.append(f"via of {other_net}")
        for pad in self.pads:
            own = pad["net"] == net and bool(net)
            gap = self.via_pad_gap if own else max(self.clearance, self.via_pad_gap)
            half_w, half_h = pad["w"] / 2, pad["h"] / 2
            if _segment_box_distance(x, y, x, y, pad["x"] - half_w, pad["y"] - half_h, pad["x"] + half_w, pad["y"] + half_h) < size / 2 + gap - 1e-4:
                found.append(f"{'own ' if own else ''}pad {pad['name']}")
        column, row = self.cell(x, y)
        reach = int(math.ceil((size / 2) / GRID))
        for layer in (TOP, BOTTOM):
            window = self.owner[layer][max(row - reach, 0):row + reach + 1, max(column - reach, 0):column + reach + 1]
            if (window == -1).any():
                found.append(f"keep-out on layer {layer}")
        for name, (left, bottom, right, top) in self.bodies.items():
            if _segment_box_distance(x, y, x, y, left, bottom, right, top) < size / 2 - 1e-4:
                found.append(f"body of {name}")
        return sorted(set(found))

    def draw(self, net: str, layer: int, points: list, width: float | None = None, check: bool = True, allow_under: tuple = (), ignore_keepout: bool = False) -> list:
        """A hand-drawn track through the given points (every bend must be a multiple of 45 degrees)."""
        width = width or self.width_of(net)
        for (x1, y1), (x2, y2) in zip(points[:-1], points[1:]):
            delta_x, delta_y = abs(x2 - x1), abs(y2 - y1)
            if not (delta_x < 1e-4 or delta_y < 1e-4 or abs(delta_x - delta_y) < 1e-3):
                raise ValueError(f"{net}: segment {(x1, y1)} -> {(x2, y2)} is not at a multiple of 45 degrees")
        problems = self.check_polyline(net, layer, points, width, allow_under, ignore_keepout) if check else []
        if problems:
            return problems
        self.add_track(net, layer, points, width)
        return []

    # ---- search --------------------------------------------------------------------------------------------
    def _cells_of_pad(self, pad: dict, layer: int) -> list:
        if layer not in pad["layers"]:
            return []
        column1, row1 = self.cell(pad["x"] - pad["w"] / 2 + 0.05, pad["y"] - pad["h"] / 2 + 0.05)
        column2, row2 = self.cell(pad["x"] + pad["w"] / 2 - 0.05, pad["y"] + pad["h"] / 2 - 0.05)
        centre_column, centre_row = self.cell(pad["x"], pad["y"])
        if column2 < column1:
            column1 = column2 = centre_column
        if row2 < row1:
            row1 = row2 = centre_row
        return [(column, row) for row in range(row1, row2 + 1) for column in range(column1, column2 + 1)]

    def _cross_cells_of_pad(self, pad: dict, layer: int) -> list:
        """The cells on the two centre lines of a pad: a track that starts or ends on one of them runs
        to the pad centre in line with the pad, and its end lies well inside the copper."""
        cells = self._cells_of_pad(pad, layer)
        if not cells:
            return []
        centre_column, centre_row = self.cell(pad["x"], pad["y"])
        columns = [column for column, _row in cells]
        rows = [row for _column, row in cells]
        centre_column = min(max(centre_column, min(columns)), max(columns))
        centre_row = min(max(centre_row, min(rows)), max(rows))
        return [(column, row) for column, row in cells if column == centre_column or row == centre_row]

    def anchor_of(self, net: str, layer: int, x: float, y: float, reach: float = 0.2) -> tuple | None:
        """The exact point of the net's own copper that a track of the search starting at (x, y) hangs on:
        a pad centre, a via centre, or the foot of the perpendicular on a track."""
        for pad in self.pads:
            if pad["net"] != net or layer not in pad["layers"]:
                continue
            if abs(x - pad["x"]) <= pad["w"] / 2 + GRID / 2 and abs(y - pad["y"]) <= pad["h"] / 2 + GRID / 2:
                return (pad["x"], pad["y"])
        for via_net, via_x, via_y, size, _hole in self.vias:
            if via_net == net and math.hypot(via_x - x, via_y - y) <= size / 2 + GRID / 2:
                return (via_x, via_y)
        best = None
        for track_net, track_layer, x1, y1, x2, y2, width in self.tracks:
            if track_net != net or track_layer != layer:
                continue
            foot_x, foot_y = _closest_point(x1, y1, x2, y2, x, y)
            distance = math.hypot(foot_x - x, foot_y - y)
            if distance <= width / 2 + reach and (best is None or distance < best[0]):
                best = (distance, (foot_x, foot_y))
        return best[1] if best else None

    def find_path(self, net: str, sources: list, targets: list, width: float, allow_via: bool = True,
                  window_margin: float = 10.0, max_nodes: int = 1500000, layers: tuple = (TOP, BOTTOM),
                  greed: float = 1.15) -> list | None:
        """Cheapest path from any source to any target. sources/targets: (layer, column, row).

        Returns [(layer, column, row), ...] from a source to a target, or None.
        The search runs on flat byte maps of a window round the two ends, which is what makes it fast.
        """
        if not sources or not targets:
            return None
        radius = width / 2 + self.clearance
        columns = [item[1] for item in targets]
        rows = [item[2] for item in targets]
        source_array = np.array([(item[1], item[2]) for item in sources], dtype=np.int32)
        target_low_column, target_high_column = min(columns), max(columns)
        target_low_row, target_high_row = min(rows), max(rows)
        # the source nearest to the target decides the window, not the whole tree of a long net
        centre_column = (target_low_column + target_high_column) // 2
        centre_row = (target_low_row + target_high_row) // 2
        distances = np.maximum(np.abs(source_array[:, 0] - centre_column), np.abs(source_array[:, 1] - centre_row))
        nearest = source_array[int(np.argmin(distances))]
        margin = int(window_margin / GRID)
        column_low = max(min(target_low_column, int(nearest[0])) - margin, 0)
        column_high = min(max(target_high_column, int(nearest[0])) + margin, self.columns - 1)
        row_low = max(min(target_low_row, int(nearest[1])) - margin, 0)
        row_high = min(max(target_high_row, int(nearest[1])) + margin, self.rows - 1)
        width_cells = column_high - column_low + 1
        height_cells = row_high - row_low + 1
        plane = width_cells * height_cells
        blocked_maps = []
        for layer in (TOP, BOTTOM):
            window = self.blocked(net, layer, radius)[row_low:row_high + 1, column_low:column_high + 1]
            blocked_maps.append(bytearray(np.ascontiguousarray(window).astype(np.uint8).tobytes()))
        if allow_via:
            via_window = self.via_blocked(net, self.via_size)[row_low:row_high + 1, column_low:column_high + 1]
            via_map = np.ascontiguousarray(via_window).astype(np.uint8).tobytes()
        else:
            via_map = None
        extra_cost = None
        cost_window = self.cost_map[:, row_low:row_high + 1, column_low:column_high + 1]
        if float(cost_window.max()) > 0.0:
            extra_cost = [cost_window[TOP].ravel().tolist(), cost_window[BOTTOM].ravel().tolist()]
        # targets are always open, also where neighbours' clearance covers them
        target_cells = set()
        for layer, column, row in targets:
            if column_low <= column <= column_high and row_low <= row <= row_high and layer in layers:
                index = (row - row_low) * width_cells + (column - column_low)
                target_cells.add(layer * plane + index)
                blocked_maps[layer][index] = 0
        if not target_cells:
            return None
        blocked_top, blocked_bottom = bytes(blocked_maps[TOP]), bytes(blocked_maps[BOTTOM])
        blocked_of = (blocked_top, blocked_bottom)
        box_low_column = target_low_column - column_low
        box_high_column = target_high_column - column_low
        box_low_row = target_low_row - row_low
        box_high_row = target_high_row - row_low
        deltas = [delta_row * width_cells + delta_column for delta_column, delta_row in DIRECTIONS]
        layer_cost = self.layer_cost
        bend_cost = self.bend_cost / GRID
        via_cost = self.via_cost / GRID
        best = {}
        parents = {}
        heap = []
        push = heapq.heappush
        pop = heapq.heappop
        for layer, column, row in sources:
            if layer not in layers or not (column_low <= column <= column_high and row_low <= row <= row_high):
                continue
            position = layer * plane + (row - row_low) * width_cells + (column - column_low)
            state = position * 9 + 8
            if state not in best:
                best[state] = 0.0
                push(heap, (0.0, 0.0, state, -1))
        expanded = 0
        found = -1
        while heap:
            _estimate, cost, state, parent = pop(heap)
            if cost > best.get(state, 1e18) + 1e-9:
                continue
            if state in parents:
                continue
            parents[state] = parent
            position, direction = divmod(state, 9)
            if position in target_cells:
                found = state
                break
            expanded += 1
            if expanded > max_nodes:
                return None
            layer, index = divmod(position, plane)
            row, column = divmod(index, width_cells)
            layer_blocked = blocked_of[layer]
            step_factor = layer_cost[layer]
            if direction == 8:
                candidates = (0, 1, 2, 3, 4, 5, 6, 7)
            else:
                candidates = (direction, (direction + 1) & 7, (direction + 7) & 7)
            for new_direction in candidates:
                delta_column, delta_row = DIRECTIONS[new_direction]
                new_column = column + delta_column
                new_row = row + delta_row
                if new_column < 0 or new_column >= width_cells or new_row < 0 or new_row >= height_cells:
                    continue
                new_index = index + deltas[new_direction]
                if layer_blocked[new_index]:
                    continue
                if delta_column and delta_row:
                    # a diagonal step may not cut a blocked corner
                    if layer_blocked[index + delta_column] or layer_blocked[index + delta_row * width_cells]:
                        continue
                new_cost = cost + STEP_COST[new_direction] * step_factor
                if extra_cost is not None:
                    new_cost += extra_cost[layer][new_index]
                if new_direction != direction and direction != 8:
                    new_cost += bend_cost
                new_state = (layer * plane + new_index) * 9 + new_direction
                if new_cost < best.get(new_state, 1e18) - 1e-9:
                    best[new_state] = new_cost
                    if new_column < box_low_column:
                        delta_x = box_low_column - new_column
                    elif new_column > box_high_column:
                        delta_x = new_column - box_high_column
                    else:
                        delta_x = 0
                    if new_row < box_low_row:
                        delta_y = box_low_row - new_row
                    elif new_row > box_high_row:
                        delta_y = new_row - box_high_row
                    else:
                        delta_y = 0
                    estimate = (delta_x + delta_y - 0.5857864 * (delta_x if delta_x < delta_y else delta_y)) * greed
                    push(heap, (new_cost + estimate, new_cost, new_state, state))
            if via_map is not None and not via_map[index]:
                other = 1 - layer
                if other in layers and not blocked_of[other][index]:
                    new_cost = cost + via_cost
                    new_state = (other * plane + index) * 9 + 8
                    if new_cost < best.get(new_state, 1e18) - 1e-9:
                        best[new_state] = new_cost
                        if column < box_low_column:
                            delta_x = box_low_column - column
                        elif column > box_high_column:
                            delta_x = column - box_high_column
                        else:
                            delta_x = 0
                        if row < box_low_row:
                            delta_y = box_low_row - row
                        elif row > box_high_row:
                            delta_y = row - box_high_row
                        else:
                            delta_y = 0
                        estimate = (delta_x + delta_y - 0.5857864 * (delta_x if delta_x < delta_y else delta_y)) * greed
                        push(heap, (new_cost + estimate, new_cost, new_state, state))
        if found < 0:
            return None
        path = []
        current = found
        while current != -1:
            position = current // 9
            layer, index = divmod(position, plane)
            row, column = divmod(index, width_cells)
            item = (layer, column + column_low, row + row_low)
            if not path or path[-1] != item:
                path.append(item)
            current = parents[current]
        path.reverse()
        self.last_expanded = expanded
        return path

    # ---- from a cell path to tracks ---------------------------------------------------------------------------
    @staticmethod
    def _corner_points(path: list) -> list:
        """Split a cell path into runs per layer; each run reduced to its corner points."""
        runs = []
        current = [path[0]]
        for item in path[1:]:
            if item[0] != current[-1][0]:
                runs.append(current)
                current = [item]
            else:
                current.append(item)
        runs.append(current)
        result = []
        for run in runs:
            layer = run[0][0]
            cells = [(item[1], item[2]) for item in run]
            corners = [cells[0]]
            for index in range(1, len(cells) - 1):
                before = (cells[index][0] - cells[index - 1][0], cells[index][1] - cells[index - 1][1])
                after = (cells[index + 1][0] - cells[index][0], cells[index + 1][1] - cells[index][1])
                if before != after:
                    corners.append(cells[index])
            if len(cells) > 1:
                corners.append(cells[-1])
            result.append((layer, corners))
        return result

    def path_geometry(self, path: list, start_point: tuple | None = None, end_point: tuple | None = None) -> tuple:
        """What a cell path becomes on the board: ([(layer, points)], [(x, y) of each via])."""
        runs = self._corner_points(path)
        polylines = []
        vias = []
        for index, (layer, corners) in enumerate(runs):
            points = [self.point(column, row) for column, row in corners]
            if index == 0 and start_point is not None and len(points) >= 1:
                points = self._join_end(start_point, points)
            if index == len(runs) - 1 and end_point is not None and len(points) >= 1:
                points = list(reversed(self._join_end(end_point, list(reversed(points)))))
            if len(points) >= 2:
                polylines.append((layer, points))
            if index < len(runs) - 1:
                via_column, via_row = corners[-1]
                vias.append(self.point(via_column, via_row))
        return polylines, vias

    def path_problems(self, net: str, path: list, width: float, start_point: tuple | None = None, end_point: tuple | None = None) -> list:
        """Exact clearance check of a path the search found (the raster lets a wide track slip in beside the
        neighbour of the pad it ends on)."""
        polylines, vias = self.path_geometry(path, start_point, end_point)
        found = []
        for layer, points in polylines:
            found.extend(self.check_polyline(net, layer, points, width))
        for x, y in vias:
            found.extend(self.check_via(net, x, y))
        return found

    def commit_path(self, net: str, path: list, width: float, start_point: tuple | None = None, end_point: tuple | None = None) -> None:
        polylines, vias = self.path_geometry(path, start_point, end_point)
        for layer, points in polylines:
            self.add_track(net, layer, points, width)
        for x, y in vias:
            self.add_via(net, x, y)

    @staticmethod
    def _join_end(anchor: tuple, points: list) -> list:
        """Lead a track from the pad centre ``anchor`` onto its path without an odd angle.

        A pad centre is rarely on the raster. The path keeps every corner it has; from the pad centre a short leg at
        45 degrees to the first leg of the path (it lies inside the pad) brings the track onto the line of that leg.
        """
        first = points[0]
        if abs(anchor[0] - first[0]) < 1e-6 and abs(anchor[1] - first[1]) < 1e-6:
            return points
        if len(points) < 2:
            return [anchor] + points
        following = points[1]
        heading = math.atan2(following[1] - first[1], following[0] - first[0])
        heading = round(heading / (math.pi / 4)) * (math.pi / 4)
        direction = (math.cos(heading), math.sin(heading))
        offset = (anchor[0] - first[0]) * direction[1] - (anchor[1] - first[1]) * direction[0]    # the anchor's distance from the line of the first leg
        if abs(offset) < 1e-6:
            return [anchor] + points[1:]
        turn = heading + (math.pi / 4 if offset > 0 else -math.pi / 4)
        reach = abs(offset) * math.sqrt(2.0)
        onto = (round(anchor[0] + reach * math.cos(turn), 4), round(anchor[1] + reach * math.sin(turn), 4))
        if (following[0] - onto[0]) * direction[0] + (following[1] - onto[1]) * direction[1] <= 1e-6:
            return [anchor] + points    # no room before the first corner: the plain join
        return [anchor, onto] + points[1:]

    # ---- nets -------------------------------------------------------------------------------------------------
    def route_net(self, net: str, width: float | None = None, allow_via: bool = True, order: list | None = None,
                  window_margin: float = 10.0, max_nodes: int = 1500000, layers: tuple = (TOP, BOTTOM), pads: list | None = None) -> dict:
        """Connect all pads of a net into one tree. Returns {"connected": n, "failed": [pad names]}."""
        width = width or self.width_of(net)
        net_pads = pads if pads is not None else [pad for pad in self.pads if pad["net"] == net]
        if len(net_pads) < 2:
            return {"connected": 0, "failed": []}
        value = self.net(net)
        if order:
            net_pads = sorted(net_pads, key=lambda pad: order.index(pad["name"]) if pad["name"] in order else len(order))
        # the tree starts as every cell that is already copper of this net and touches the first pad
        tree_pads = [net_pads[0]]
        remaining = net_pads[1:]
        failed = []
        connected = 0
        while remaining:
            sources = self._net_cells(value, tree_pads)
            # nearest remaining pad first
            def gap(pad):
                return min(math.hypot(pad["x"] - other["x"], pad["y"] - other["y"]) for other in tree_pads)
            remaining.sort(key=gap)
            target_pad = remaining.pop(0)
            all_target_cells = set()
            targets = []
            for layer in layers:
                all_target_cells.update((layer, column, row) for column, row in self._cells_of_pad(target_pad, layer))
                targets.extend((layer, column, row) for column, row in self._cross_cells_of_pad(target_pad, layer))
            source_set = set(sources)
            if any(item in source_set for item in all_target_cells):
                tree_pads.append(target_pad)
                continue
            # a pad of the tree offers the cells of its centre lines only; tracks and vias offer all their cells
            pad_cells = set()
            cross_cells = set()
            for pad in net_pads:
                for layer in pad["layers"]:
                    pad_cells.update((layer, column, row) for column, row in self._cells_of_pad(pad, layer))
                    column1, row1 = self.cell(pad["x"] - pad["w"] / 2 - GRID, pad["y"] - pad["h"] / 2 - GRID)
                    column2, row2 = self.cell(pad["x"] + pad["w"] / 2 + GRID, pad["y"] + pad["h"] / 2 + GRID)
                    pad_cells.update((layer, column, row) for row in range(row1, row2 + 1) for column in range(column1, column2 + 1))
                    cross_cells.update((layer, column, row) for column, row in self._cross_cells_of_pad(pad, layer))
            usable = [item for item in sources if item not in pad_cells or item in cross_cells]
            path = None
            start_point = None
            for try_width in self._width_ladder(width):
                candidate = self.find_path(net, usable, targets, try_width, allow_via, window_margin, max_nodes, layers)
                if not candidate:
                    continue
                first_layer, first_column, first_row = candidate[0]
                first_x, first_y = self.point(first_column, first_row)
                start_point = self.anchor_of(net, first_layer, first_x, first_y)
                end_point = (target_pad["x"], target_pad["y"]) if candidate[-1][0] in target_pad["layers"] else None
                if self.path_problems(net, candidate, try_width, start_point=start_point, end_point=end_point):
                    continue
                path = candidate
                used_width = try_width
                break
            if path is None:
                failed.append(target_pad["name"])
                tree_pads.append(target_pad)   # keep going with the rest of the net
                continue
            self.commit_path(net, path, used_width, start_point=start_point,
                             end_point=(target_pad["x"], target_pad["y"]) if path[-1][0] in target_pad["layers"] else None)
            tree_pads.append(target_pad)
            connected += 1
        return {"connected": connected, "failed": failed}

    @staticmethod
    def _width_ladder(width: float) -> list:
        ladder = [width]
        for narrower in (0.8, 0.6, 0.5, 0.4, 0.3, 0.25, 0.2):
            if narrower < ladder[-1] - 1e-6:
                ladder.append(narrower)
        return ladder[:5]

    def _net_cells(self, value: int, tree_pads: list) -> list:
        """Every cell of the net's copper connected to the pads already in the tree (both layers)."""
        own = self.owner == value
        net = self.net_names[value]
        joints = {self.cell(via[1], via[2]) for via in self.vias if via[0] == net}       # vias and through-hole pads join the two layers
        joints |= {self.cell(pad["x"], pad["y"]) for pad in self.pads if pad["net"] == net and len(pad["layers"]) == 2}
        reached = (set(), set())
        frontier = []
        for pad in tree_pads:
            for layer in pad["layers"]:
                frontier.extend((layer, column, row) for column, row in self._cells_of_pad(pad, layer))
        while frontier:
            layer, column, row = frontier.pop()
            if not (0 <= row < self.rows and 0 <= column < self.columns) or (column, row) in reached[layer] or not own[layer, row, column]:
                continue
            reached[layer].add((column, row))
            for step_column in (-1, 0, 1):
                for step_row in (-1, 0, 1):
                    if step_column or step_row:
                        frontier.append((layer, column + step_column, row + step_row))
            if (column, row) in joints:
                frontier.append((1 - layer, column, row))
        return [(layer, column, row) for layer in (TOP, BOTTOM) for column, row in reached[layer]]

    # ---- output -------------------------------------------------------------------------------------------------
    def length_of(self, net: str) -> float:
        return sum(math.hypot(track[4] - track[2], track[5] - track[3]) for track in self.tracks if track[0] == net)


class Pen:
    """A polyline drawn by compass moves, so that every bend is a multiple of 45 degrees.

    pen = Pen(x, y); pen.go("S", y=73.0).go("SW", x=110.0).go("W", x=105.0); pen.points
    """

    VECTORS = {"E": (1, 0), "NE": (1, 1), "N": (0, 1), "NW": (-1, 1), "W": (-1, 0), "SW": (-1, -1), "S": (0, -1), "SE": (1, -1)}

    def __init__(self, x: float, y: float):
        self.points = [(round(x, 4), round(y, 4))]

    @property
    def x(self) -> float:
        return self.points[-1][0]

    @property
    def y(self) -> float:
        return self.points[-1][1]

    def go(self, direction: str, x: float | None = None, y: float | None = None, d: float | None = None) -> "Pen":
        unit_x, unit_y = self.VECTORS[direction]
        if d is None:
            if x is not None and unit_x:
                d = (x - self.x) / unit_x
            elif y is not None and unit_y:
                d = (y - self.y) / unit_y
            else:
                raise ValueError(f"{direction}: give x, y or d that this direction can reach")
        if d < -1e-6:
            raise ValueError(f"{direction} from {self.points[-1]} cannot reach x={x} y={y} (it lies behind)")
        if d > 1e-6:
            self.points.append((round(self.x + unit_x * d, 4), round(self.y + unit_y * d, 4)))
        return self

    def to(self, x: float, y: float, first: str = "straight") -> "Pen":
        """Reach (x, y) with one straight and one diagonal leg; ``first`` says which comes first."""
        delta_x, delta_y = x - self.x, y - self.y
        diagonal = min(abs(delta_x), abs(delta_y))
        sign_x = 1 if delta_x > 0 else -1
        sign_y = 1 if delta_y > 0 else -1
        straight_x = delta_x - sign_x * diagonal
        straight_y = delta_y - sign_y * diagonal
        if first == "straight":
            if abs(straight_x) > 1e-6 or abs(straight_y) > 1e-6:
                self.points.append((round(self.x + straight_x, 4), round(self.y + straight_y, 4)))
            if diagonal > 1e-6:
                self.points.append((round(x, 4), round(y, 4)))
        else:
            if diagonal > 1e-6:
                self.points.append((round(self.x + sign_x * diagonal, 4), round(self.y + sign_y * diagonal, 4)))
            if abs(straight_x) > 1e-6 or abs(straight_y) > 1e-6:
                self.points.append((round(x, 4), round(y, 4)))
        return self
