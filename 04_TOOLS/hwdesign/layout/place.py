"""A placement as data: parts moved and turned on a copy of the board, to be judged before anything moves in the CAD program.

    planned = place.moved(board, {"D10": {"x": 141.0, "y": 32.0, "rotation": 180}, "FID2": {"y": 32.2}})
    report = boardreview.review_board(planned, limits)          # gaps, edges, conveyor sides, heights
    rows = place.payload(board, {...})                          # the same moves for the bridge (pcb_move_components)

A part takes with it everything its footprint owns: pads, silkscreen lines and arcs, its texts. Free copper stays
where it is: tracks that ended on the pads of a moved part are found by ``boardreview`` as nets left apart
(``unrouted``), and are routed anew on the planned board.
"""

from __future__ import annotations

import copy
import math
from typing import Dict, List

from ..altium import pcbgeom


def _turn(point, centre, degrees: float):
    radians = math.radians(degrees)
    dx, dy = point[0] - centre[0], point[1] - centre[1]
    return (centre[0] + dx * math.cos(radians) - dy * math.sin(radians), centre[1] + dx * math.sin(radians) + dy * math.cos(radians))


def moved(board: pcbgeom.Board, moves: Dict[str, dict]) -> pcbgeom.Board:
    """A copy of the board with parts moved: ``{designator: {"x", "y", "rotation"}}``, each value optional.

    ``x``, ``y`` is the new place of the origin of the footprint in millimetres, ``rotation`` its new angle in
    degrees. The board given is not changed.
    """
    index_of = {component.designator: component.index for component in board.components}
    unknown = sorted(set(moves) - set(index_of))
    if unknown:
        raise KeyError(f"no such part on the board: {', '.join(unknown)}")
    planned = copy.copy(board)
    planned.components = [copy.copy(component) for component in board.components]
    planned.pads = [copy.copy(pad) for pad in board.pads]
    planned.tracks = list(board.tracks)
    planned.arcs = list(board.arcs)
    planned.texts = list(board.texts)
    for component in planned.components:
        component.pads = [pad for pad in planned.pads if pad.component == component.index]
    for designator, move in moves.items():
        component = planned.components[index_of[designator]]
        old = (component.x, component.y)
        new = (float(move.get("x", component.x)), float(move.get("y", component.y)))
        turn = (float(move.get("rotation", component.rotation)) - component.rotation) % 360.0
        shift = (new[0] - old[0], new[1] - old[1])

        def place(point):
            turned = _turn(point, old, turn)
            return (round(turned[0] + shift[0], 4), round(turned[1] + shift[1], 4))

        for pad in component.pads:
            pad.x, pad.y = place((pad.x, pad.y))
            pad.rotation = (pad.rotation + turn) % 360.0
        if component.drawn_box:
            left, bottom, right, top = component.drawn_box
            corners = [place(corner) for corner in ((left, bottom), (right, bottom), (right, top), (left, top))]
            component.drawn_box = (min(c[0] for c in corners), min(c[1] for c in corners), max(c[0] for c in corners), max(c[1] for c in corners))
        for position, track in enumerate(planned.tracks):
            if track.component == component.index:
                planned.tracks[position] = copy.copy(track)
                planned.tracks[position].start, planned.tracks[position].end = place(track.start), place(track.end)
        for position, arc in enumerate(planned.arcs):
            if arc.component == component.index:
                planned.arcs[position] = copy.copy(arc)
                planned.arcs[position].centre = place(arc.centre)
                planned.arcs[position].start_angle = (arc.start_angle + turn) % 360.0
                planned.arcs[position].end_angle = (arc.end_angle + turn) % 360.0
        for position, text in enumerate(planned.texts):
            if text.component == component.index:
                planned.texts[position] = copy.copy(text)
                planned.texts[position].x, planned.texts[position].y = place((text.x, text.y))
        component.x, component.y = new
        component.rotation = (component.rotation + turn) % 360.0
    return planned


def payload(board: pcbgeom.Board, moves: Dict[str, dict]) -> List[dict]:
    """The moves as the items of the eda-agent tool pcb_move_components (places in mils of the program's own frame)."""
    rows = []
    for designator, move in moves.items():
        component = board.component(designator)
        row = {"designator": designator}
        x, y = float(move.get("x", component.x)), float(move.get("y", component.y))
        row["x"] = round(x / 0.0254 + board.origin_mil[0], 4)
        row["y"] = round(y / 0.0254 + board.origin_mil[1], 4)
        if "rotation" in move:
            row["rotation"] = float(move["rotation"]) % 360.0
        rows.append(row)
    return rows
