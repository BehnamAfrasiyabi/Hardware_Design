"""Guarded steps on the live Altium board: every one checks its own result instead of trusting a reply.

The eda-agent bridge reports success for things that did not happen (a save that left a truncated file), has tools
that stop or hang Altium, and writes some fields wrongly. Each trap that has cost time is written down in
``04_TOOLS/eda-agent/README.md``; this module is those notes as code, so that a session cannot forget them.

Every function takes ``call(tool, arguments, timeout)``, which sends one request and returns its reply or raises
(``hwdesign.live.AltiumLink.call``). Nothing here starts Altium or opens a document.

    call = guarded(link.call)                         # refuses the tools that must not be used
    save_board(call, board, backup_folder)            # File > Save, the file read back, a dated copy kept
    run_drc(call)                                     # the rule check as counts by rule
    place_copper(call, plan.payload(...))             # planned tracks and vias, in batches
    with pours_held(call):                            # no repour after every edit while a plan is drawn
        match_tracks(call, board.origin_mil, wanted_tracks(plan))   # the free tracks made those of a plan, net by net
    repour(call)                                      # after the save: the pours poured again, one a request
    transfer_state(call, project, picture=png)        # whether Update PCB would change anything, and what
    execute_transfer(call, project, picture=png)      # the change order carried out and the comparison run again
"""

from __future__ import annotations

import contextlib
import datetime
import re
import shutil
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from .altium.pcbdoc import LAYER_BOTTOM, LAYER_TOP, read_property_records
from .cfb import CompoundFile, CompoundFileError

REFUSED = {
    "pcb_set_text_visibility": "it has hung Altium twice (one core busy until the process was killed); to keep a designator from printing move it to a mechanical layer with obj_modify",
    "app_save_all": "it saves every modified document, also the person's unsaved work in other projects",
    "app_detach": "it saves every modified document, also the person's unsaved work in other projects",
    "lib_add_footprint_pads": "it stopped Altium's script engine; edit the footprint in a library file of its own, offline, and copy it back",
    "lib_create_standard_footprint": "it stopped Altium's script engine; edit the footprint in a library file of its own, offline, and copy it back",
}
CORE_STREAMS = ("Board6/Data", "Rules6/Data")
CHANGE_ORDER = "Engineering Change Order"
_NUMBERED_MODEL = re.compile(r"^Models/\d+$")
# Storages named after a class of violation (TSilkToSilkClearanceViolation, cut at 31 characters): Altium writes
# them when the last rule check left violations and leaves them out when it was clean.
_RULE_CHECK_MARKER = re.compile(r"^T[A-Z][A-Za-z]*/")
# The lines of the connections that are not routed yet: a board on which everything is connected has none, so this
# stream goes back to empty when the last gap is closed (a pour poured again over a pad it had left).
_EMPTY_WHEN_DONE = ("Connections6/Data",)


class Refused(RuntimeError):
    pass


def guarded(call: Callable) -> Callable:
    """The same ``call`` that refuses the tools known to stop, hang or overreach (``REFUSED``)."""

    def checked(tool: str, arguments: Optional[dict] = None, timeout: float = 120.0):
        if tool in REFUSED:
            raise Refused(f"{tool} is not used: {REFUSED[tool]}")
        return call(tool, arguments or {}, timeout)

    return checked


def _same_file(first, second) -> bool:
    return str(first).replace("/", "\\").lower() == str(second).replace("/", "\\").lower()


def active_document(call: Callable) -> dict:
    return call("app_get_active_document", {}, 60) or {}


def open_dialogs(call: Callable) -> List[dict]:
    """The dialogs Altium shows now: ``[{"title", "message"}]``. An open dialog means the last command is not finished."""
    state = call("app_list_open_dialogs", {}, 60) or {}
    return [{"title": dialog.get("title", ""), "message": dialog.get("message") or dialog.get("ocr_text") or ""} for dialog in state.get("dialogs", [])]


def send_in_batches(call: Callable, tool: str, key: str, items: List[dict], size: int = 40, timeout: float = 600) -> dict:
    """A long list sent to a bulk tool in parts: ``{"sent", "problems": [(index, what)]}``; stops at the first part that fails."""
    problems = []
    sent = 0
    for start in range(0, len(items), size):
        part = items[start : start + size]
        try:
            reply = call(tool, {key: part}, timeout) or {}
        except Exception as failure:  # noqa: BLE001 - the caller decides what a failed part means
            problems.append((start, str(failure)[:300]))
            break
        for offset, result in enumerate(reply.get("items") or reply.get("results") or []):
            ok = result.get("success", result.get("placed", result.get("ok", True)))
            if not ok or result.get("matched", 1) != 1:
                problems.append((start + offset, str(result)[:200]))
        sent += len(part)
    return {"sent": sent, "problems": problems}


# ------------------------------------------------------------------ the saved file


def stream_sizes(path) -> Dict[str, int]:
    document = CompoundFile(path)
    return {name: document.size(name) for name in document.names()}


def board_file_problems(path, before: Optional[Dict[str, int]] = None, emptied: Iterable[str] = ()) -> List[str]:
    """What is wrong with a saved board file, read from the disk: empty when it is whole.

    A save that stops half way leaves a file that opens as a container and lacks the streams written last.
    ``before``: the stream sizes of the file before the save (``stream_sizes``): every stream it had must still be
    there, and one that held data must still hold some, unless it is named in ``emptied`` (the last via deleted).

    Two kinds of stream come and go in whole saves and are judged otherwise. The numbered streams of the embedded
    3D models: Altium stores two parts' equal models once, so their number falls when a model becomes a duplicate;
    what must hold is that every model the table lists is there. And the streams that mark the violations of the
    last rule check, which a clean check leaves out. The stream of the unrouted connections may become empty: it
    is empty on every board that is routed.
    """
    try:
        document = CompoundFile(path)
        sizes = {name: document.size(name) for name in document.names()}
    except (CompoundFileError, OSError, ValueError) as failure:
        return [f"the file cannot be read as a compound file: {failure}"]
    problems = [f"stream {name} is missing or empty" for name in CORE_STREAMS if not sizes.get(name)]
    allowed = set(emptied) | set(_EMPTY_WHEN_DONE)
    for name, size in (before or {}).items():
        if _NUMBERED_MODEL.match(name) or _RULE_CHECK_MARKER.match(name):
            continue
        if name not in sizes:
            problems.append(f"stream {name} was there before the save and is gone")
        elif size and not sizes[name] and name not in allowed:
            problems.append(f"stream {name} held {size} bytes before the save and is empty")
    if sizes.get("Models/Data"):
        try:
            listed = len(read_property_records(document.read("Models/Data")))
        except (CompoundFileError, OSError, ValueError, IndexError) as failure:
            listed = 0
            problems.append(f"the table of embedded models cannot be read: {failure}")
        missing = [f"Models/{index}" for index in range(listed) if not sizes.get(f"Models/{index}")]
        if missing:
            problems.append(f"the table of embedded models lists {listed} and {len(missing)} of them are missing or empty: {', '.join(missing[:4])}")
    return problems


def rules_without_descriptor(call: Callable) -> List[str]:
    """Rules that give no readable descriptor. A board that holds one cannot be saved: Altium stops while writing
    the rules and leaves a truncated file without a message (a number written into an enumerated field does this)."""
    rules = call("pcb_get_design_rules", {}, 300) or {}
    return [rule.get("name", "?") for rule in rules.get("rules", []) if not rule.get("descriptor")]


def save_board(call: Callable, board_path, backup_folder=None, label: str = "", keep: int = 12, wait: float = 20.0, emptied: Iterable[str] = (),
               sleep: Callable = time.sleep) -> dict:
    """Save the board that is in front with Altium's own File > Save, and prove it.

    Order: the board is the active document; every rule has a descriptor; File > Save through the menu (the
    bridge's own save tool answers "saved" also when nothing was written); the file gets newer; no dialog is
    left open; the file is read back whole; a dated copy is kept and old copies are thinned to ``keep``.
    Returns ``{"saved": bool, "reason", "copy"}``; with ``saved`` False nothing can be assumed of the file.
    """
    board_path = Path(board_path)
    result = {"saved": False, "reason": "", "copy": None}
    active = active_document(call)
    if not _same_file(active.get("file_path", ""), board_path):
        result["reason"] = f"the active document is {active.get('file_path') or 'unknown'}, not the board"
        return result
    broken = rules_without_descriptor(call)
    if broken:
        result["reason"] = f"rules without a readable descriptor (the save would be truncated): {', '.join(broken[:8])}"
        return result
    before_sizes = stream_sizes(board_path) if board_path.exists() else {}
    before_time = board_path.stat().st_mtime if board_path.exists() else 0.0
    call("app_menu", {"how": "run", "args": {"menu_path": "File|Save"}}, 300)
    waited = 0.0
    while waited < wait and not (board_path.exists() and board_path.stat().st_mtime > before_time):
        sleep(1.0)
        waited += 1.0
    sleep(2.0)
    dialogs = open_dialogs(call)
    if dialogs:
        result["reason"] = "a dialog is open after the save: " + "; ".join(f"{dialog['title']}: {dialog['message']}"[:120] for dialog in dialogs[:3])
        return result
    if not board_path.exists() or board_path.stat().st_mtime <= before_time:
        result["reason"] = "the file did not get newer"
        return result
    problems = board_file_problems(board_path, before_sizes, emptied)
    if problems:
        result["reason"] = "the saved file is incomplete: " + "; ".join(problems[:6])
        return result
    result["saved"] = True
    if backup_folder:
        backup_folder = Path(backup_folder)
        backup_folder.mkdir(parents=True, exist_ok=True)
        stamp = datetime.datetime.now().strftime("%Y-%m-%d_%H%M%S")
        copy = backup_folder / f"{board_path.stem}_{stamp}{('_' + label) if label else ''}{board_path.suffix}"
        shutil.copy2(board_path, copy)
        result["copy"] = str(copy)
        copies = sorted(backup_folder.glob(f"{board_path.stem}_*{board_path.suffix}"), key=lambda item: item.stat().st_mtime)
        for old in copies[:-keep] if keep > 0 else []:
            old.unlink()
    return result


# ------------------------------------------------------------------ checks and transfers


def run_drc(call: Callable) -> dict:
    """Altium's design rule check as counts: ``{"violations", "by_rule": [(rule, count)], "stopped_at_limit", "confirmed"}``."""
    data = call("pcb_run_drc", {}, 600) or {}
    if isinstance(data, (list, tuple)):
        data = data[0] if data else {}
    by_rule = [(rule.get("rule", ""), rule.get("violations", 0)) for rule in data.get("report_rules", []) if rule.get("violations")]
    return {"violations": data.get("violation_count"), "by_rule": by_rule, "stopped_at_limit": bool(data.get("report_stopped_at_limit")),
            "confirmed": data.get("drc_confirmed")}


def place_copper(call: Callable, payload: Dict[str, list], batch: int = 250) -> dict:
    """Planned tracks and vias (``layout.plan.payload``) placed on the board in front, and counted.

    Returns ``{"tracks", "vias"}`` as the bridge says it placed them; raises when it placed fewer than were sent or
    reports a failure. A via must name its net under ``net`` and a track under ``net_name``: a row with the wrong
    key is placed without a net and without a word, so a via row that carries ``net_name`` is refused here.
    """
    tracks = payload.get("tracks", [])
    vias = payload.get("vias", [])
    wrong = [row for row in vias if "net_name" in row] + [row for row in tracks if "net" in row]
    if wrong:
        raise ValueError(f"{len(wrong)} row(s) name their net under the wrong key (tracks: net_name, vias: net)")
    placed_tracks = 0
    for start in range(0, len(tracks), batch):
        part = tracks[start : start + batch]
        reply = call("pcb_place_tracks", {"tracks": part}, 300) or {}
        if reply.get("failed"):
            raise RuntimeError(f"tracks not placed: {reply.get('failed')} of {len(part)}")
        placed_tracks += int(reply.get("placed", len(part)))
    placed_vias = 0
    if vias:
        reply = call("pcb_place_vias", {"vias": vias}, 300) or {}
        if reply.get("failed") or reply.get("unknown_layers"):
            raise RuntimeError(f"vias not placed: failed {reply.get('failed')}, unknown layers {reply.get('unknown_layers')}")
        placed_vias = int(reply.get("placed", len(vias)))
    if placed_tracks != len(tracks) or placed_vias != len(vias):
        raise RuntimeError(f"placed {placed_tracks} of {len(tracks)} tracks and {placed_vias} of {len(vias)} vias")
    return {"tracks": placed_tracks, "vias": placed_vias}


# ------------------------------------------------------------------ a plan drawn on the board in front

COPPER_LAYERS = ("TopLayer", "BottomLayer")


@contextlib.contextmanager
def pours_held(call: Callable):
    """Altium's "Repour Polygons After Modification" set to "never" for a run of edits, and put back afterwards.

    With "always" every scripted edit that touches a pour rebuilds that pour: on a board with two ground pours each
    deleted track took three seconds, and a thousand edits with a repour each left an Altium that stopped answering.
    Draw the plan inside this, save the board, and only then repour (``pcb_repour_polygons``, one polygon a call).
    Yields the setting that was found ("always", "threshold" or "never"; "" when it could not be read, and then
    nothing is changed).
    """
    state = call("pcb_polygon_repour_mode", {"mode": ""}, 60) or {}
    found = str(state.get("mode") or "")
    if found and found != "never":
        call("pcb_polygon_repour_mode", {"mode": "never"}, 60)
    try:
        yield found
    finally:
        if found and found != "never":
            call("pcb_polygon_repour_mode", {"mode": found}, 60)


def repour(call: Callable, names: Optional[Sequence[str]] = None, wait: float = 540.0) -> List[dict]:
    """The pours of the board in front poured again, one polygon a request; ``names``: only these, in this order.

    For after a plan was drawn with the pours held and the board was SAVED: pouring is the one step that can take
    minutes, and one request for two large pours has not come back. A polygon a request has; and with the board
    saved before, no work depends on it. Returns a row per pour, ``{"name", "rebuilt", "seconds"}``; raises when a
    pour is not found or was not rebuilt. Run the rule check and save again afterwards.
    """
    if names is None:
        listed = call("pcb_get_polygons", {}, 120) or {}
        names = [row["name"] for row in listed.get("polygons", []) if row.get("name")]
    rows = []
    for name in names:
        started = time.monotonic()
        reply = call("pcb_repour_polygons", {"names": [name]}, wait) or {}
        if reply.get("not_found") or reply.get("failed") or not reply.get("repoured"):
            raise RuntimeError(f"pour {name} was not poured again: not found {reply.get('not_found')}, failed {reply.get('failed')}")
        rows.append({"name": name, "rebuilt": int(reply.get("rebuilt", 1)), "seconds": round(time.monotonic() - started, 1)})
    return rows


def track_key(net: str, layer: str, start, end, width: float) -> tuple:
    """What makes two tracks the same: net, layer, the two ends (either way round, to a micrometre) and the width."""
    ends = tuple(sorted([(round(start[0], 3), round(start[1], 3)), (round(end[0], 3), round(end[1], 3))]))
    return (net, layer, ends, round(width, 3))


def free_tracks(call: Callable, origin_mil) -> List[dict]:
    """The routed tracks of the board in front, without those of footprints and pours: ``{"net", "layer", "start",
    "end", "width"}`` in millimetres from the board origin (``origin_mil``: ``pcbgeom.Board.origin_mil``)."""
    reply = call("obj_query", {"object_type": "eTrackObject", "properties": "Net,Layer,X1,Y1,X2,Y2,Width",
                               "filter": "InComponent=false|InPolygon=false", "limit": 0}, 300) or {}
    rows = []
    for row in reply.get("objects", []):
        if row.get("Layer") not in COPPER_LAYERS:
            continue
        rows.append({
            "net": row.get("Net", ""), "layer": row["Layer"],
            "start": (round((float(row["X1"]) - origin_mil[0]) * 0.0254, 4), round((float(row["Y1"]) - origin_mil[1]) * 0.0254, 4)),
            "end": (round((float(row["X2"]) - origin_mil[0]) * 0.0254, 4), round((float(row["Y2"]) - origin_mil[1]) * 0.0254, 4)),
            "width": round(float(row["Width"]) * 0.0254, 4),
        })
    return rows


def wanted_tracks(board) -> List[dict]:
    """The routed tracks of a planned board (a ``pcbgeom.Board`` such as ``layout.entries.Fixer.board``) in the form
    ``match_tracks`` takes: tracks of footprints, of pours and keep-outs and of other layers are left out."""
    rows = []
    for track in board.tracks:
        if track.component >= 0 or track.in_polygon or track.keepout or track.layer not in (LAYER_TOP, LAYER_BOTTOM):
            continue
        rows.append({"net": track.net, "layer": "TopLayer" if track.layer == LAYER_TOP else "BottomLayer",
                     "start": (round(track.start[0], 4), round(track.start[1], 4)), "end": (round(track.end[0], 4), round(track.end[1], 4)),
                     "width": round(track.width, 4)})
    return rows


def _track_row(track: dict, origin_mil) -> dict:
    return {
        "x1": round(track["start"][0] / 0.0254 + origin_mil[0], 4), "y1": round(track["start"][1] / 0.0254 + origin_mil[1], 4),
        "x2": round(track["end"][0] / 0.0254 + origin_mil[0], 4), "y2": round(track["end"][1] / 0.0254 + origin_mil[1], 4),
        "width": round(track["width"] / 0.0254, 4), "layer": track["layer"], "net_name": track["net"],
    }


def match_tracks(call: Callable, origin_mil, wanted: Sequence[dict], budget: float = 240.0, clock: Callable = time.monotonic) -> dict:
    """Make the routed tracks of the board in front those of ``wanted``; returns what was done and what is left.

    ``wanted``: every routed track the board is to hold, in the form ``free_tracks`` gives (``wanted_tracks(plan)``
    for a planned board). The board is compared net by net and layer by layer. Where a net has a track the plan
    does not hold, all its free tracks on that layer are taken up with one request and the planned ones are placed
    (a request for each single track searches the whole board every time: seconds a track); where tracks are only
    missing they are placed.

    The comparison is made on the board as it is now, never on a file read earlier: after ``pcb_move_components``
    Altium cuts the tracks of the nets of the moved parts anew (at junctions, at the middle of the pads, where two
    lay on each other), so their segments are no longer those of the saved file though the copper is the same.

    The work stops when ``budget`` seconds are used; a caller with a time limit of its own calls again, and every
    call starts from the board as it is. Tracks without a net are not touched. Returns ``{"done", "groups_taken_up",
    "tracks_taken_up", "tracks_placed", "only_on_board", "only_in_plan"}``; the last two are counted on the board
    read once more at the end (both 0 when the board holds the plan).
    """
    started = clock()
    wanted = [track for track in wanted if track["net"]]
    wanted_by_group: Dict[Tuple[str, str], List[dict]] = defaultdict(list)
    wanted_by_key: Dict[tuple, List[dict]] = defaultdict(list)
    for track in wanted:
        wanted_by_group[(track["net"], track["layer"])].append(track)
        wanted_by_key[track_key(track["net"], track["layer"], track["start"], track["end"], track["width"])].append(track)
    want = Counter({key: len(tracks) for key, tracks in wanted_by_key.items()})

    def on_board() -> Counter:
        return Counter(track_key(track["net"], track["layer"], track["start"], track["end"], track["width"])
                       for track in free_tracks(call, origin_mil) if track["net"])

    have = on_board()
    counted = Counter((key[0], key[1]) for key in have.elements())
    surplus = sorted({(key[0], key[1]) for key in (have - want)})
    groups_taken = taken = placed = 0
    done = True
    for net, layer in surplus:
        if clock() - started > budget:
            done = False
            break
        reply = call("obj_delete", {"items": [{"object_type": "eTrackObject", "scope": "active_doc",
                                               "filter": f"Net={net}|Layer={layer}|InComponent=false|InPolygon=false"}]}, 300) or {}
        deleted = int(((reply.get("results") or [{}])[0]).get("deleted", 0))
        if deleted != counted[(net, layer)]:
            raise RuntimeError(f"net {net} on {layer}: {deleted} tracks were taken up where {counted[(net, layer)]} had been counted")
        groups_taken += 1
        taken += deleted
        rows = [_track_row(track, origin_mil) for track in wanted_by_group.get((net, layer), [])]
        if rows:
            placed += place_copper(call, {"tracks": rows, "vias": []})["tracks"]
    if done:
        have = on_board()
        rows = [_track_row(track, origin_mil) for key, count in (want - have).items() for track in wanted_by_key[key][:count]]
        if rows:
            placed += place_copper(call, {"tracks": rows, "vias": []})["tracks"]
    have = on_board()
    return {"done": done and not (have - want) and not (want - have), "groups_taken_up": groups_taken, "tracks_taken_up": taken, "tracks_placed": placed,
            "only_on_board": sum((have - want).values()), "only_in_plan": sum((want - have).values())}


def _open_transfer(call: Callable, project_file, sleep: Callable):
    """Design > Import Changes pressed: ``(titles of the dialogs it opened, "")``, or ``(None, why)`` when the menu
    was not pressed: a link opened without synthesised input (the default) cannot press a menu."""
    name = Path(project_file).name
    reply = call("app_menu", {"how": "click", "args": {"menu_path": f"Design|Import Changes From {name}", "may_steal_focus": True, "expect_dialog": ""}}, 180) or {}
    if reply.get("ok") is False:
        return None, str(reply.get("reason", ""))[:300]
    sleep(3.0)
    return [dialog["title"] for dialog in open_dialogs(call)], ""


def _picture(call: Callable, picture, title: str) -> Optional[str]:
    if not picture:
        return None
    reply = call("app_screenshot", {"path": str(picture), "dialog_title": title}, 120) or {}
    return str(reply.get("path") or picture) if reply.get("ok", True) else None


def transfer_state(call: Callable, project_file, close: bool = True, sleep: Callable = time.sleep, picture=None) -> dict:
    """Whether Design > Import Changes would change the board that is in front.

    Altium opens no change order when nothing differs but a message whose title holds "No Differences"; otherwise
    the dialog "Engineering Change Order". Returns ``{"state": "in_sync" | "changes" | "unknown" | "not_run", "dialogs": [titles]}``.
    The menu is pressed by synthesised input: the link must be opened with ``allow_ui=True`` (it takes the focus for
    a moment), otherwise the state is ``not_run`` with the reason.
    The change order is closed again without being executed. Its grid has no window text: with ``picture`` (a path
    for a PNG) the dialog is photographed before it is closed, and the picture is what tells which changes it lists.
    This is Altium's own comparison: ``hwd netlist compare`` is the quick one.
    """
    titles, reason = _open_transfer(call, project_file, sleep)
    if titles is None:
        return {"state": "not_run", "reason": reason, "dialogs": [], "left_open": [], "picture": None}
    state = "unknown"
    for title in titles:
        if "No Differences" in title:
            state = "in_sync"
        elif title == CHANGE_ORDER:
            state = "changes"
    shot = _picture(call, picture, CHANGE_ORDER) if state == "changes" else None
    if close:
        for title in titles:
            if title == CHANGE_ORDER:
                call("app_press_dialog_button", {"button_caption": "Close", "dialog_title": title}, 120)
            elif "No Differences" in title:
                call("app_press_dialog_button", {"button_caption": "OK", "dialog_title": title}, 120)
        sleep(1.0)
    return {"state": state, "dialogs": titles, "left_open": [dialog["title"] for dialog in open_dialogs(call)] if close else titles, "picture": shot}


def execute_transfer(call: Callable, project_file, picture=None, sleep: Callable = time.sleep) -> dict:
    """Design > Import Changes carried out: the change order executed and closed, and the comparison run again.

    For what only a transfer settles on a board: the parameters of a part and its place in the component classes
    after the part was replaced (``pcb_update_footprints_from_library`` keeps neither, and parameters written
    through the bridge go into the set of the current variant, which the comparison does not read).
    Read the list first (``transfer_state`` with ``picture``): this executes whatever the list holds, and it cannot
    be undone from here. Save the board before it.

    Returns ``{"executed": bool, "state": the state of the comparison afterwards, "dialogs", "left_open",
    "picture": the list after execution with the ticks of its Check and Done columns}``. With a dialog left open
    the state is "unknown": something asked a question this function does not answer.
    """
    titles, reason = _open_transfer(call, project_file, sleep)
    if titles is None:
        return {"executed": False, "state": "not_run", "reason": reason, "dialogs": [], "left_open": [], "picture": None}
    if CHANGE_ORDER not in titles:
        state = "unknown"
        for title in titles:
            if "No Differences" in title:
                state = "in_sync"
                call("app_press_dialog_button", {"button_caption": "OK", "dialog_title": title}, 120)
        sleep(1.0)
        return {"executed": False, "state": state, "dialogs": titles, "left_open": [dialog["title"] for dialog in open_dialogs(call)], "picture": None}
    call("app_press_dialog_button", {"button_caption": "Execute Changes", "dialog_title": CHANGE_ORDER, "allow_irreversible": True}, 300)
    sleep(4.0)
    shot = _picture(call, picture, CHANGE_ORDER)
    call("app_press_dialog_button", {"button_caption": "Close", "dialog_title": CHANGE_ORDER}, 120)
    sleep(1.0)
    left = [dialog["title"] for dialog in open_dialogs(call)]
    if left:
        return {"executed": True, "state": "unknown", "dialogs": titles, "left_open": left, "picture": shot}
    after = transfer_state(call, project_file, sleep=sleep)
    return {"executed": True, "state": after["state"], "dialogs": after["dialogs"], "left_open": after["left_open"], "picture": shot}
