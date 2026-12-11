"""From planned copper to the board and back: review a plan before it is drawn, and draw only what differs.

* ``as_board(board, router)`` gives the board as it will be once the router's tracks and vias are on it, so that
  ``boardreview.review_board`` and ``boardreview.net_groups`` judge the plan before anything is sent to the CAD
  program.
* ``difference(board, router)`` compares the copper on a saved board with the plan as shapes and returns what to
  delete and what to place. A finished board is changed by its difference, never by drawing everything again:
  what the engineer routed by hand stays where it is.
* ``payload(...)`` turns tracks and vias into the lists the eda-agent tools ``pcb_place_tracks`` and
  ``pcb_place_vias`` take (mils in Altium's own coordinates).
"""

from __future__ import annotations

import copy
from collections import Counter
from typing import Dict, List, Tuple

from ..altium import pcbgeom
from ..altium.pcbdoc import LAYER_BOTTOM, LAYER_TOP
from .route import BOTTOM, TOP, Router

_LAYER_ID = {TOP: LAYER_TOP, BOTTOM: LAYER_BOTTOM}
_LAYER_NAME = {LAYER_TOP: "TopLayer", LAYER_BOTTOM: "BottomLayer"}


def planned_tracks(router: Router) -> List[pcbgeom.Track]:
    return [
        pcbgeom.Track(net=net, layer=_LAYER_ID[layer], start=(x1, y1), end=(x2, y2), width=width, component=-1, in_polygon=False, keepout=False)
        for net, layer, x1, y1, x2, y2, width in router.tracks
    ]


def planned_vias(router: Router) -> List[pcbgeom.Via]:
    return [pcbgeom.Via(net=net, x=x, y=y, diameter=size, hole=hole, tented_top=False, tented_bottom=False) for net, x, y, size, hole in router.vias]


def _routed(board: pcbgeom.Board) -> List[pcbgeom.Track]:
    return [t for t in board.tracks if t.layer in (LAYER_TOP, LAYER_BOTTOM) and t.component < 0 and not t.in_polygon and not t.keepout]


def as_board(board: pcbgeom.Board, router: Router, keep_existing: bool = False) -> pcbgeom.Board:
    """The board with the router's copper on it. ``keep_existing`` keeps the routed copper the board already has
    (use it when the router was built with ``copper=False`` and holds only what is new)."""
    planned = copy.copy(board)
    routed = {id(track) for track in _routed(board)}
    planned.tracks = [track for track in board.tracks if keep_existing or id(track) not in routed] + planned_tracks(router)
    planned.vias = (list(board.vias) if keep_existing else []) + planned_vias(router)
    planned.path = f"{board.path} + plan"
    return planned


def _track_key(track: pcbgeom.Track) -> tuple:
    ends = tuple(sorted([(round(track.start[0], 3), round(track.start[1], 3)), (round(track.end[0], 3), round(track.end[1], 3))]))
    return (track.layer, track.net, ends, round(track.width, 3))


def _via_key(via: pcbgeom.Via) -> tuple:
    return (via.net, round(via.x, 3), round(via.y, 3), round(via.diameter, 3), round(via.hole, 3))


def difference(board: pcbgeom.Board, router: Router) -> Dict[str, list]:
    """What turns the routed copper of the board into the plan: tracks and vias to delete and to place.

    Segments are compared one by one. After an edit the CAD program may cut or join collinear segments of a net
    without changing its copper; such a net then shows as delete-and-place of the same shape, which is harmless.
    """
    have_tracks = Counter(_track_key(track) for track in _routed(board))
    want_tracks = Counter(_track_key(track) for track in planned_tracks(router))
    have_vias = Counter(_via_key(via) for via in board.vias)
    want_vias = Counter(_via_key(via) for via in planned_vias(router))

    def tracks_of(counter: Counter) -> List[dict]:
        return [
            {"net": net, "layer": _LAYER_NAME[layer], "start": list(ends[0]), "end": list(ends[1]), "width": width}
            for (layer, net, ends, width), count in sorted(counter.items(), key=lambda item: (item[0][1], item[0][0], item[0][2]))
            for _ in range(count)
        ]

    def vias_of(counter: Counter) -> List[dict]:
        return [{"net": net, "x": x, "y": y, "diameter": diameter, "hole": hole} for (net, x, y, diameter, hole), count in sorted(counter.items()) for _ in range(count)]

    return {
        "delete_tracks": tracks_of(have_tracks - want_tracks),
        "place_tracks": tracks_of(want_tracks - have_tracks),
        "delete_vias": vias_of(have_vias - want_vias),
        "place_vias": vias_of(want_vias - have_vias),
        "unchanged_tracks": sum((have_tracks & want_tracks).values()),
        "unchanged_vias": sum((have_vias & want_vias).values()),
    }


def to_mils(board: pcbgeom.Board, x: float, y: float) -> Tuple[float, float]:
    """A point in millimetres from the board origin as mils in the CAD program's own coordinates."""
    return (round(x / 0.0254 + board.origin_mil[0], 4), round(y / 0.0254 + board.origin_mil[1], 4))


def payload(board: pcbgeom.Board, tracks: List[dict], vias: List[dict]) -> Dict[str, list]:
    """Tracks and vias of ``difference`` in the form of the eda-agent tools pcb_place_tracks and pcb_place_vias."""
    track_rows = []
    for track in tracks:
        x1, y1 = to_mils(board, *track["start"])
        x2, y2 = to_mils(board, *track["end"])
        track_rows.append({"x1": x1, "y1": y1, "x2": x2, "y2": y2, "width": round(track["width"] / 0.0254, 4), "layer": track["layer"], "net_name": track["net"]})
    via_rows = []
    for via in vias:
        x, y = to_mils(board, via["x"], via["y"])
        via_rows.append({"x": x, "y": y, "size": round(via["diameter"] / 0.0254, 4), "hole_size": round(via["hole"] / 0.0254, 4), "net": via["net"]})    # the track tool says net_name, the via tool net
    return {"tracks": track_rows, "vias": via_rows}


def silk_payload(board: pcbgeom.Board, rows: List[dict], side: str = "top") -> Dict[str, list]:
    """Placed texts of ``silk.placements`` in the form of the eda-agent tools.

    ``designators``: items of the object-modify tool that move the designator of each part (found by its text) to
    its place; ``texts``: items of pcb_place_text for the names that are new. The bridge writes the place of a
    designator and not its angle or size: those are written into the closed file first
    (``patch.pcbtexts.labels_from_rows``), because the anchor of a turned text is not that of the upright one.
    """
    layer = "TopOverlay" if side == "top" else "BottomOverlay"
    designators, texts = [], []
    for row in rows:
        x, y = to_mils(board, row["x"], row["y"])
        if row["role"] == "designator":
            designators.append({"object_type": "eTextObject", "scope": "active_doc", "filter": f"Text={row['text']}|IsDesignator=true", "set": f"X={x}|Y={y}"})
        else:
            texts.append({"text": row["text"], "x": x, "y": y, "layer": layer, "height": round(row["height"] / 0.0254, 4),
                          "rotation": row["rotation"], "stroke": round(row["stroke"] / 0.0254, 4)})
    return {"designators": designators, "texts": texts}
