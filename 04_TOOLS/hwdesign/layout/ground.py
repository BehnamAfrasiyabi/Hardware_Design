"""Ground on a two-layer board: where the pours can be, which ground pads they leave alone, short ties from such a
pad to the plane, and a sparse pattern of stitching vias.

The pours themselves are made by the CAD program; this model only has to be good enough to choose where a ground
via is certain to land in solid copper on both layers. The program's own rule check stays the judge.

    ground = model(router, board)                      # pours, their connected groups, the pads outside the main one
    for pad in ground["isolated"]:
        tie_to_plane(router, board, pad)               # a short top track to a via in solid bottom pour
    points = stitch(router, board, surface)            # vias on a staggered grid, clear of parts, print and edges

Needs numpy; scipy is used when installed.
"""

from __future__ import annotations

import math
from collections import defaultdict
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np

from . import route
from .route import BOTTOM, TOP, _ndimage
from .world import board_mask

POUR_CLEARANCE = 0.3
SOLDER_GAP = 0.10        # web of solder mask between the edge of a via hole and the mask opening of a surface-mount pad
MASK_EXPANSION = 0.051


def _shifted(mask: np.ndarray, grow: bool) -> np.ndarray:
    """One step of a 3 x 3 dilation (``grow``) or erosion; cells beyond the edge count as empty."""
    padded = np.pad(mask, 1, constant_values=False)
    rows, columns = mask.shape
    result = np.zeros_like(mask) if grow else np.ones_like(mask)
    for dy in (0, 1, 2):
        for dx in (0, 1, 2):
            piece = padded[dy : dy + rows, dx : dx + columns]
            result = (result | piece) if grow else (result & piece)
    return result


def dilate(mask: np.ndarray, iterations: int = 1) -> np.ndarray:
    for _ in range(max(iterations, 0)):
        mask = _shifted(mask, True)
    return mask


def erode(mask: np.ndarray, iterations: int = 1) -> np.ndarray:
    for _ in range(max(iterations, 0)):
        mask = _shifted(mask, False)
    return mask


def label_regions(mask: np.ndarray) -> Tuple[np.ndarray, int]:
    """Connected regions of a mask (cells touching by a side or a corner): an array of region numbers from 1, and their count."""
    if _ndimage is not None:
        labelled, count = _ndimage.label(mask, structure=np.ones((3, 3)))
        return labelled.astype(np.int32), int(count)
    rows, columns = mask.shape
    parent: List[int] = [0]

    def find(item: int) -> int:
        while parent[item] != item:
            parent[item] = parent[parent[item]]
            item = parent[item]
        return item

    runs_by_row: List[List[Tuple[int, int, int]]] = []
    for row in range(rows):
        line = mask[row]
        edges = np.flatnonzero(np.diff(np.concatenate(([False], line, [False])).astype(np.int8)))
        runs = []
        previous = runs_by_row[-1] if runs_by_row else []
        cursor = 0
        for start, stop in zip(edges[0::2], edges[1::2]):            # cells start .. stop - 1
            number = len(parent)
            parent.append(number)
            while cursor < len(previous) and previous[cursor][1] < start - 0:    # runs of the row above that end before this one begins
                cursor += 1
            probe = cursor
            while probe < len(previous) and previous[probe][0] <= stop:           # those that touch it, corners included
                if previous[probe][1] >= start - 0:
                    first, second = find(previous[probe][2]), find(number)
                    if first != second:
                        parent[second] = first
                probe += 1
            runs.append((int(start), int(stop), number))
        runs_by_row.append(runs)
    labelled = np.zeros(mask.shape, dtype=np.int32)
    numbers: Dict[int, int] = {}
    for row, runs in enumerate(runs_by_row):
        for start, stop, number in runs:
            root = find(number)
            labelled[row, start:stop] = numbers.setdefault(root, len(numbers) + 1)
    return labelled, len(numbers)


def model(router, board, net: str = "GND", pour_clearance: float = POUR_CLEARANCE, neck_cells: int = 1, edge_clearance: float = 0.3) -> dict:
    """The pours of both layers as cell maps, their connected groups (vias and plated holes join the layers), the
    main group, and the pads of the net that lie outside it (``isolated``: these need a tie).

    ``neck_cells``: copper narrower than twice this many cells is not counted as pour (the program removes necks).
    """
    inside = board_mask(router, board, edge_clearance)
    pours = []
    for layer in (TOP, BOTTOM):
        blocked = router.blocked(net, layer, pour_clearance)
        pour = (~blocked) & inside & (router.owner[layer] != -1)
        if neck_cells:
            pour = dilate(erode(pour, neck_cells), neck_cells) & pour
        pours.append(pour)
    value = router.net(net)
    joined = [pours[layer] | (router.owner[layer] == value) for layer in (TOP, BOTTOM)]
    labelled = [label_regions(joined[layer])[0] for layer in (TOP, BOTTOM)]
    parent: Dict[tuple, tuple] = {}

    def find(item):
        while parent.setdefault(item, item) != item:
            parent[item] = parent[parent[item]]
            item = parent[item]
        return item

    joints = [(via[1], via[2]) for via in router.vias if via[0] == net]
    joints += [(pad["x"], pad["y"]) for pad in router.pads if pad["net"] == net and len(pad["layers"]) == 2]
    for x, y in joints:
        column, row = router.cell(x, y)
        if not (0 <= row < router.rows and 0 <= column < router.columns):
            continue
        top_label, bottom_label = int(labelled[TOP][row, column]), int(labelled[BOTTOM][row, column])
        if top_label and bottom_label:
            first, second = find((TOP, top_label)), find((BOTTOM, bottom_label))
            if first != second:
                parent[first] = second
    sizes: Dict[tuple, int] = defaultdict(int)
    for layer in (TOP, BOTTOM):
        for label, count in enumerate(np.bincount(labelled[layer].ravel())):
            if label:
                sizes[find((layer, label))] += int(count)
    main = max(sizes, key=sizes.get) if sizes else None

    def group_of(layer: int, x: float, y: float):
        column, row = router.cell(x, y)
        if not (0 <= row < router.rows and 0 <= column < router.columns):
            return None
        label = int(labelled[layer][row, column])
        return find((layer, label)) if label else None

    isolated = []
    for pad in router.pads:
        if pad["net"] == net and main not in {group_of(layer, pad["x"], pad["y"]) for layer in pad["layers"]}:
            isolated.append(pad["name"])
    main_masks = []
    for layer in (TOP, BOTTOM):
        wanted = [label for label in range(1, int(labelled[layer].max()) + 1) if find((layer, label)) == main]
        main_masks.append(np.isin(labelled[layer], wanted) & pours[layer])
    return {"pours": pours, "labelled": labelled, "main": main, "group_of": group_of, "isolated": isolated,
            "main_top": main_masks[TOP], "main_bottom": main_masks[BOTTOM]}


def clear_of_solder(router, x: float, y: float, mask_expansion: float = MASK_EXPANSION, solder_gap: float = SOLDER_GAP) -> bool:
    """A via beside a soldered pad must leave a web of solder mask between the opening of the pad and its hole:
    without it the solder of the pad runs into the hole. (A clean rule check does not show this; the review of the
    fabrication files does.)"""
    limit = router.via_hole / 2 + mask_expansion + solder_gap
    for pad in router.pads:
        if pad["hole"] > 0 or TOP not in pad["layers"]:
            continue
        if abs(x - pad["x"]) > pad["w"] / 2 + limit or abs(y - pad["y"]) > pad["h"] / 2 + limit:
            continue
        dx = max(abs(x - pad["x"]) - pad["w"] / 2, 0.0)
        dy = max(abs(y - pad["y"]) - pad["h"] / 2, 0.0)
        if math.hypot(dx, dy) < limit:
            return False
    return True


def _length(path: list) -> float:
    return sum(math.hypot(b[1] - a[1], b[2] - a[2]) for a, b in zip(path[:-1], path[1:])) * route.GRID


def tie_to_plane(router, board, pad_name: str, net: str = "GND", reach: float = 4.0, widths: Sequence[float] = (0.4, 0.3, 0.254), solid_cells: int = 3,
                 ground: Optional[dict] = None) -> dict:
    """Tie one top-layer pad of the net to the bottom plane: a short top track to a via of the net that is already
    near, or to a new via that lands in solid bottom pour, clear of every pad. The track and the via are added to
    the router. Returns ``{"pad", "via": (x, y) or None, "width", "length", "reused"}``."""
    pad = next(item for item in router.pads if item["name"] == pad_name)
    ground = ground or model(router, board, net)
    solid = erode(ground["main_bottom"], solid_cells)
    blocked = router.via_blocked(net, router.via_size)
    column0, row0 = router.cell(pad["x"], pad["y"])
    span = int(reach / route.GRID)
    candidates = []
    for row in range(max(row0 - span, 0), min(row0 + span + 1, router.rows)):
        for column in range(max(column0 - span, 0), min(column0 + span + 1, router.columns)):
            if solid[row, column] and not blocked[row, column]:
                x, y = router.point(column, row)
                distance = math.hypot(x - pad["x"], y - pad["y"])
                if distance <= reach and clear_of_solder(router, x, y) and not router.check_via(net, x, y):
                    candidates.append((distance, column, row))
    candidates.sort()
    sources = [(TOP, column, row) for column, row in router._cross_cells_of_pad(pad, TOP)]
    start_point = (pad["x"], pad["y"])
    # a via of the net that is already there, close by and in the main group, serves as well as a new one
    nearby = [(TOP,) + router.cell(via[1], via[2]) for via in router.vias
              if via[0] == net and math.hypot(via[1] - pad["x"], via[2] - pad["y"]) <= reach and ground["group_of"](BOTTOM, via[1], via[2]) == ground["main"]]
    for width in widths:
        if not nearby:
            break
        path = router.find_path(net, sources, nearby, width, allow_via=False, window_margin=reach + 1.0, layers=(TOP,))
        if not path:
            continue
        via_x, via_y = router.point(path[-1][1], path[-1][2])
        length = _length(path)
        if length > reach * 1.5 or router.path_problems(net, path, width, start_point=start_point):
            continue
        router.commit_path(net, path, width, start_point=start_point)
        return {"pad": pad_name, "via": (round(via_x, 2), round(via_y, 2)), "width": width, "length": round(length, 2), "reused": True}
    tried = 0
    for width in widths:
        usable = list(candidates[:400])
        while usable and tried < 40:
            targets = [(TOP, column, row) for _distance, column, row in usable]
            path = router.find_path(net, sources, targets, width, allow_via=False, window_margin=reach + 1.0, layers=(TOP,))
            if not path:
                break
            tried += 1
            end_column, end_row = path[-1][1], path[-1][2]
            via_x, via_y = router.point(end_column, end_row)
            if router.path_problems(net, path, width, start_point=start_point):
                usable = [item for item in usable if (item[1], item[2]) != (end_column, end_row)]
                continue
            router.commit_path(net, path, width, start_point=start_point)
            router.add_via(net, via_x, via_y)
            return {"pad": pad_name, "via": (round(via_x, 2), round(via_y, 2)), "width": width, "length": round(_length(path), 2), "reused": False}
    return {"pad": pad_name, "via": None, "width": None, "length": None, "reused": False}


# ------------------------------------------------------------------ stitching


def grid_points(left: float, bottom: float, right: float, top: float, pitch: float) -> List[Tuple[float, float]]:
    """A staggered grid: rows 0.866 of the pitch apart, every second row shifted by half a pitch."""
    points = []
    row = 0
    y = bottom
    while y <= top + 1e-6:
        x = left + (pitch / 2 if row % 2 else 0.0)
        while x <= right + 1e-6:
            points.append((round(x, 3), round(y, 3)))
            x += pitch
        y += pitch * math.sqrt(3) / 2
        row += 1
    return points


def stitch(router, board, surface=None, net: str = "GND", areas: Optional[Iterable[Sequence[float]]] = None, pitch: float = 8.0, reach: float = 2.4,
           via_spacing: float = 2.0, edge_margin: float = 1.3, silk_margin: float = 0.35, body_margin: float = 0.4, opening_margin: float = 0.35,
           extra_points: Iterable[Tuple[float, float]] = (), commit: bool = False, ground: Optional[dict] = None) -> List[Tuple[float, float]]:
    """Where stitching vias of the net go: a sparse, regular pattern that ties the pours of both layers together.

    A grid point (``areas``: boxes to cover, by default the whole board; ``pitch``) gets a via at the nearest place
    within ``reach`` that stands in solid pour on both layers, passes the router's own check of a
    via, keeps ``via_spacing`` from every other via and ``edge_margin`` from the edge. With a ``silk.Surface`` of
    the top side it also keeps clear of everything printed, of the bodies of parts and of mask openings. A grid
    point without such a place is left out: few vias in the right places, not a via for every point.
    ``commit``: add the vias to the router, so that ``plan.difference`` holds them.
    """
    ground = ground or model(router, board, net)
    radius = router.via_size / 2
    cells = int(round((radius + 0.15) / route.GRID))
    allowed = erode(ground["pours"][TOP], cells) & erode(ground["pours"][BOTTOM], cells)    # solid pour on both layers: tying them is the purpose
    allowed &= board_mask(router, board, edge_margin)
    allowed &= ~router.via_blocked(net, router.via_size)
    if surface is not None:
        raster = surface.raster
        near = (
            (raster.distance(surface.silk | surface.placed, radius + silk_margin) < radius + silk_margin - 1e-6)
            | (raster.distance(surface.bodies != 0, radius + body_margin) < radius + body_margin - 1e-6)
            | (raster.distance(surface.openings, radius + opening_margin) < radius + opening_margin - 1e-6)
        )
        rows, columns = np.nonzero(allowed)
        xs = router.x0 + columns * route.GRID
        ys = router.y0 + rows * route.GRID
        surface_rows = np.clip(np.rint((ys - raster.y0) / raster.grid).astype(int), 0, raster.rows - 1)
        surface_columns = np.clip(np.rint((xs - raster.x0) / raster.grid).astype(int), 0, raster.columns - 1)
        keep = ~near[surface_rows, surface_columns]
        allowed = np.zeros_like(allowed)
        allowed[rows[keep], columns[keep]] = True
    if areas is None:
        xs = [point[0] for point in board.outline]
        ys = [point[1] for point in board.outline]
        areas = [(min(xs) + edge_margin, min(ys) + edge_margin, max(xs) - edge_margin, max(ys) - edge_margin)]
    wanted = list(extra_points)
    for left, bottom, right, top in areas:
        wanted += grid_points(left, bottom, right, top, pitch)
    taken = [(via[1], via[2]) for via in router.vias]
    span = int(reach / route.GRID)
    chosen: List[Tuple[float, float]] = []
    for x, y in wanted:
        column0, row0 = router.cell(x, y)
        r1, r2 = max(row0 - span, 0), min(row0 + span + 1, router.rows)
        c1, c2 = max(column0 - span, 0), min(column0 + span + 1, router.columns)
        if r2 <= r1 or c2 <= c1:
            continue
        rows, columns = np.nonzero(allowed[r1:r2, c1:c2])
        if len(rows) == 0:
            continue
        distance = np.hypot(rows + r1 - row0, columns + c1 - column0) * route.GRID
        for index in np.argsort(distance, kind="stable")[:60]:            # nearest first; a few tries are enough
            if distance[index] > reach:
                break
            spot = router.point(int(columns[index] + c1), int(rows[index] + r1))
            if any(math.hypot(spot[0] - other[0], spot[1] - other[1]) < via_spacing for other in taken):
                continue
            if not clear_of_solder(router, spot[0], spot[1]) or router.check_via(net, spot[0], spot[1]):
                continue
            chosen.append(spot)
            taken.append(spot)
            if commit:
                router.add_via(net, spot[0], spot[1])
            break
    return chosen
