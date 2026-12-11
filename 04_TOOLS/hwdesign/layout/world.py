"""The routing world of a board: a ``Router`` loaded with what a saved board already holds.

``build(board, ...)`` takes a board read with ``altium.pcbgeom.read_board`` (parts placed, nothing or little
routed) and tells the router about it: the outline and its cut-outs with the edge clearance, every pad, keep-out
regions, the bodies of small parts no track may cross, and soft costs that keep tracks off foreign pads and out of
the way of the pins of the parts that need a clear way out. Copper that is already on the board can be taken over
with ``copper=True``, so that new routes are searched around it.

What a board file cannot say is given by the caller: widths per net, parts whose own pitch needs a smaller
clearance, areas under shells and cans that take no copper, circles a boss or a screw head needs free.
"""

from __future__ import annotations

import fnmatch
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np

from ..altium import pcbgeom
from ..altium.pcbdoc import LAYER_BOTTOM, LAYER_MULTI, LAYER_TOP
from ..geom2d import bounds
from .route import BOTTOM, GRID, TOP, Router, distance_to, spread

# Parts without a body between their pads: connectors, modules given by name, single pads.
NO_BODY = ("P*", "J*", "USB*", "CN*", "X*", "BT*", "TP*", "FID*", "SW*", "H*", "MH*")
MAX_ROW_DISTANCE = 4.0     # two pad rows further apart than this are an IC with a routable channel: cost, not a mask
IC_CHANNEL_COST = 2.5


def _matches(name: str, patterns: Iterable[str]) -> bool:
    return any(fnmatch.fnmatchcase(name.upper(), pattern.upper()) for pattern in patterns)


def polygon_mask(router: Router, points: Sequence[Tuple[float, float]]) -> np.ndarray:
    """True for the cells of the router's raster whose centre lies inside the closed polygon (even-odd rule)."""
    mask = np.zeros((router.rows, router.columns), dtype=bool)
    if len(points) < 3:
        return mask
    ys = router.y0 + np.arange(router.rows) * GRID
    crossings: List[List[float]] = [[] for _ in range(router.rows)]
    count = len(points)
    for index in range(count):
        x1, y1 = points[index]
        x2, y2 = points[(index + 1) % count]
        if y1 == y2:
            continue
        low, high = (y1, y2) if y1 < y2 else (y2, y1)
        first = int(np.searchsorted(ys, low, side="left"))
        last = int(np.searchsorted(ys, high, side="left"))
        for row in range(max(first, 0), min(last, router.rows)):
            crossings[row].append(x1 + (ys[row] - y1) * (x2 - x1) / (y2 - y1))
    for row, xs in enumerate(crossings):
        xs.sort()
        for start, end in zip(xs[0::2], xs[1::2]):
            first = int(np.ceil((start - router.x0) / GRID - 1e-9))
            last = int(np.floor((end - router.x0) / GRID + 1e-9))
            if last >= first:
                mask[row, max(first, 0):min(last, router.columns - 1) + 1] = True
    return mask


def board_mask(router: Router, board: pcbgeom.Board, edge_clearance: float) -> np.ndarray:
    """True for cells that are on the board and at least ``edge_clearance`` from its edge and its cut-outs."""
    inside = polygon_mask(router, board.outline)
    for cutout in board.cutouts:
        inside &= ~polygon_mask(router, cutout)
    if edge_clearance > 0:
        inside &= ~spread(~inside, edge_clearance / GRID)
    return inside


def pad_extent(pad: pcbgeom.Pad, side: str) -> Tuple[float, float]:
    """Width and height of the pad's copper on one side as the board sees it (its box when it is turned)."""
    box = pad.shape(side).box
    return (max(box[2] - box[0], pad.hole), max(box[3] - box[1], pad.hole))


def build(
    board: pcbgeom.Board,
    clearance: float = 0.2,
    default_width: float = 0.25,
    via_size: float = 1.0,
    via_hole: float = 0.5,
    widths: Optional[Dict[str, float]] = None,
    tight_parts: Optional[Dict[str, float]] = None,
    edge_clearance: float = 0.5,
    no_body: Sequence[str] = NO_BODY,
    escape: Optional[Dict[str, float]] = None,
    no_copper_boxes: Sequence[Tuple[float, float, float, float]] = (),
    free_circles: Sequence[Tuple[float, float, float, Tuple[int, ...]]] = (),
    copper: bool = False,
    margin: float = 0.5,
) -> Router:
    """A router that knows the board.

    widths            track width per net, mm; other nets get ``default_width``
    tight_parts       {designator: clearance}: parts whose own pads stand closer than ``clearance``
    escape            {designator: reach in mm}: parts whose pins need a clear way out of the pin row
    no_copper_boxes   boxes (x1, y1, x2, y2) that take no top copper and no via (under a can, a shell, a socket)
    free_circles      (x, y, radius, layers): no copper and no via there (a boss of the enclosure, a screw head)
    copper            take over the tracks and vias already on the board
    """
    box = bounds(board.outline) if board.outline else bounds([(pad.x, pad.y) for pad in board.pads])
    router = Router((box[0] - margin, box[1] - margin, box[2] + margin, box[3] + margin), clearance=clearance,
                    default_width=default_width, via_size=via_size, via_hole=via_hole)
    router.widths.update(widths or {})
    router.pad_clearance.update(tight_parts or {})
    if board.outline:
        outside = ~board_mask(router, board, edge_clearance)
        router.owner[TOP][outside] = -1
        router.owner[BOTTOM][outside] = -1
        router.no_via |= outside
    for pad in board.pads:
        if pad.layer == LAYER_MULTI:
            layers: Tuple[int, ...] = (TOP, BOTTOM)
        elif pad.layer == LAYER_BOTTOM:
            layers = (BOTTOM,)
        elif pad.layer == LAYER_TOP:
            layers = (TOP,)
        else:
            continue
        width, height = pad_extent(pad, "top" if TOP in layers else "bottom")
        router.add_pad(pad.net, pad.x, pad.y, width, height, layers, pad.hole, f"{pad.owner or 'free'}.{pad.name}")
    for region in board.regions:
        if not region.keepout or len(region.outline) < 3:
            continue
        layers = {LAYER_TOP: (TOP,), LAYER_BOTTOM: (BOTTOM,)}.get(region.layer, (TOP, BOTTOM))
        mask = polygon_mask(router, region.outline)
        for layer in layers:
            router.owner[layer][mask] = -1
        router.no_via |= mask
    for x1, y1, x2, y2 in no_copper_boxes:
        column1, row1 = router.cell(x1, y1)
        column2, row2 = router.cell(x2, y2)
        block = router.owner[TOP, max(row1, 0):row2 + 1, max(column1, 0):column2 + 1]
        block[block == 0] = -1
        router.no_via[max(row1, 0):row2 + 1, max(column1, 0):column2 + 1] = True
    for x, y, radius, layers in free_circles:
        router.add_keepout_circle(x, y, radius, layers=tuple(layers))
    router._blocked_cache.clear()
    add_bodies(router, board, no_body)
    add_pad_costs(router, board, escape or {})
    if copper:
        for track in board.tracks:
            if track.layer in (LAYER_TOP, LAYER_BOTTOM) and track.component < 0 and not track.in_polygon and not track.keepout:
                router.add_track(track.net, TOP if track.layer == LAYER_TOP else BOTTOM, [track.start, track.end], track.width)
        for via in board.vias:
            router.add_via(via.net, via.x, via.y, via.diameter, via.hole)
    return router


def add_bodies(router: Router, board: pcbgeom.Board, no_body: Sequence[str] = NO_BODY) -> None:
    """No track through the middle of a small part.

    Between the two pads of a two-pad part, and between the two pad rows of a small-outline transistor or IC, the
    top layer is closed for tracks and vias. Under a wide IC (two rows more than 4 mm apart) a track is possible
    but dear, so it is used for the pins of that IC only where nothing else works.
    """
    for component in board.components:
        if component.side != "top" or not component.designator or _matches(component.designator, no_body):
            continue
        pads = []
        for pad in component.pads:
            if pad.layer != LAYER_TOP:
                continue
            width, height = pad_extent(pad, "top")
            pads.append((pad.x, pad.y, width, height))
        if len(pads) < 2:
            continue
        left = min(x - width / 2 for x, _y, width, _height in pads)
        right = max(x + width / 2 for x, _y, width, _height in pads)
        bottom = min(y - height / 2 for _x, y, _width, height in pads)
        top = max(y + height / 2 for _x, y, _width, height in pads)
        columns = sorted({round(x, 2) for x, _y, _width, _height in pads})
        rows = sorted({round(y, 2) for _x, y, _width, _height in pads})
        boxes = []
        if len(columns) == 2:
            inner_left = max(x + width / 2 for x, _y, width, _height in pads if round(x, 2) == columns[0])
            inner_right = min(x - width / 2 for x, _y, width, _height in pads if round(x, 2) == columns[1])
            boxes.append((columns[1] - columns[0], (inner_left, bottom, inner_right, top)))
        if len(rows) == 2:
            inner_bottom = max(y + height / 2 for _x, y, _width, height in pads if round(y, 2) == rows[0])
            inner_top = min(y - height / 2 for _x, y, _width, height in pads if round(y, 2) == rows[1])
            boxes.append((rows[1] - rows[0], (left, inner_bottom, right, inner_top)))
        for index, (distance, box) in enumerate(boxes):
            if box[2] - box[0] < 0.05 or box[3] - box[1] < 0.05:
                continue
            if len(pads) > 2 and distance > MAX_ROW_DISTANCE:
                router.add_cost(box[0], box[1], box[2], box[3], IC_CHANNEL_COST, layers=(TOP,))
                continue
            router.add_body(component.designator if index == 0 else f"{component.designator}#{index}", *box)


def add_pad_costs(router: Router, board: pcbgeom.Board, escape: Dict[str, float]) -> None:
    """Soft costs that keep tracks off foreign pads and out of the way of the pins of the parts named in ``escape``."""
    for layer in (TOP, BOTTOM):
        copper = router.owner[layer] > 0
        if not copper.any():
            continue
        distance = distance_to(copper, 0.8 / GRID) * GRID      # dear beside copper, free from 0.8 mm on
        halo = np.clip(1.0 - distance / 0.8, 0.0, 1.0) * 0.8
        halo[copper] = 0.0
        router.cost_map[layer] += halo.astype(np.float32)
    for component in board.components:
        reach = escape.get(component.designator)
        if not reach:
            continue
        for pad in component.pads:
            if not pad.net or pad.layer != LAYER_TOP:
                continue
            width, height = pad_extent(pad, "top")
            # the pad points away from the part along its long side
            if width >= height:
                direction = 1.0 if pad.x >= component.x else -1.0
                box = (pad.x + direction * width / 2, pad.y - height / 2 - 0.15, pad.x + direction * (width / 2 + reach), pad.y + height / 2 + 0.15)
            else:
                direction = 1.0 if pad.y >= component.y else -1.0
                box = (pad.x - width / 2 - 0.15, pad.y + direction * height / 2, pad.x + width / 2 + 0.15, pad.y + direction * (height / 2 + reach))
            router.add_cost(min(box[0], box[2]), min(box[1], box[3]), max(box[0], box[2]), max(box[1], box[3]), 1.5, layers=(TOP,))
