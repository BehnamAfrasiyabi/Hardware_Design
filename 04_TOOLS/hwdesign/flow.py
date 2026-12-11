"""The design run: from the engineer's "start" to a reviewed board, as stages with gates.

The run is the same in every project: the brief is closed together, the engineer says start, the schematic is
drawn, then the board, then the designer reviews his own work as a senior reviewer would and hands it over. The
outputs (fabrication files, lists, documents) are the engineer's own work. A stage is finished when its gates are passed, and a gate is passed by evidence
(a command's result, a file, a picture that was looked at), never by saying so.

The state of a run is a small JSON file kept with the project. It survives a lost session: any agent can read
where the run stands and what comes next. It also keeps the time of every gate, so the next run can be compared
with this one.
"""

from __future__ import annotations

import datetime
import json
from pathlib import Path
from typing import Dict, List, Optional, Tuple

SCHEMA = 1

# (stage, gate, what is shown, how to show it)
GATES: List[Tuple[str, str, str, str]] = [
    ("brief", "brief_closed", "No decision of the brief is open or only proposed.", "hwd brief check <brief> --for pcb"),
    ("brief", "start_given", "The engineer has said: start the design.", "his message, quoted"),
    ("library", "parts_in_library", "Every part of the design is a row of the reference library with symbol, footprint and 3D body.", "hwd lib audit <project>; hwd lib check"),
    ("library", "models_verified", "New symbols and footprints are compared with their data sheets: pins, pads, pin 1, body, height.", "data sheet page per part, written into the library row"),
    ("schematic", "sheets_drawn", "Every sheet is drawn on the engineer's template with frames, titles and notes.", "hwd frames check <sheet>; hwd check <project>"),
    ("schematic", "netlist_as_planned", "The net list of the drawn sheets equals the planned one, pin by pin.", "hwd netlist compare <plan.json> <project.PrjPcb>: no difference"),
    ("schematic", "erc_clean", "The electrical rule check reports nothing, or each remaining message is marked and explained.", "ERC report"),
    ("schematic", "schematic_reviewed", "The designer has read every sheet as a reviewer: ratings, pull-ups, decoupling, protection, pin functions.", "03_SKILLS/11_senior_review, schematic part: findings closed"),
    ("placement", "board_prepared", "Outline, cut-outs, mounting holes, keep-free areas and height zones are on the board; rules are set from the brief.", "hwd review board: outline, holes and limits read back"),
    ("placement", "parts_placed", "Every part is placed; no gap, edge or height finding; connectors where the brief wants them.", "hwd review board <PcbDoc> --brief <brief>: no part_gap, part_at_edge, height, assembly_side finding"),
    ("routing", "routed", "Every net is routed with the widths of the brief; ground is poured and stitched.", "hwd review board: no unrouted finding; DRC: 0 violations"),
    ("routing", "routing_reviewed", "No via at a pad, no track between pads, no stray segment, no corner sharper than wanted; supply tracks carry their current.", "hwd review board <PcbDoc> --brief <brief>: 0 to correct"),
    ("silkscreen", "silk_done", "Designators, pin names, titles, marks and graphics are placed.", "picture of each area, looked at"),
    ("silkscreen", "silk_reviewed", "No text on a pad or on another text; every designator reads as its own part; every pin name stands at its net.", "hwd review board: no silk_*, designator_*, legend finding; DRC silk rules on"),
    ("review", "fabrication_files_reviewed", "The files a factory would get are read back and checked.", "hwd fab review <folder>: 0 problems"),
    ("review", "senior_review", "The whole design is reviewed as by a critic: electrical, layout, mechanical, assembly. Every finding is corrected or accepted with its reason.", "03_SKILLS/11_senior_review: the review record"),
    ("review", "in_sync", "Update PCB shows no difference, from the sheet and from the board; everything is saved and read back.", "hwd netlist compare <project.PrjPcb>: no difference; Comparator Results (No Differences) in Altium, twice; saved file read back"),
    ("handover", "handed_over", "The reviewed, saved design is handed to the engineer with the review record and the points left for him. He makes the outputs himself; the designer makes one only when told to.", "the hand-over message; his answer"),
]

STAGES = []
for _stage, _gate, _shown, _how in GATES:
    if _stage not in STAGES:
        STAGES.append(_stage)
GATE_IDS = [gate for _stage, gate, _shown, _how in GATES]


class FlowError(ValueError):
    pass


def _now() -> str:
    return datetime.datetime.now().isoformat(timespec="seconds")


def new_state(project: str, brief: str = "") -> dict:
    return {"flow": SCHEMA, "project": project, "brief": brief, "created": _now(), "events": []}


def load(path) -> dict:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if data.get("flow") != SCHEMA or "events" not in data:
        raise FlowError(f"{path} is not the state of a design run")
    return data


def save(state: dict, path) -> None:
    Path(path).write_text(json.dumps(state, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


def record(state: dict, gate: str, result: str, evidence: str, when: Optional[str] = None) -> dict:
    """Write down that a gate was passed, or reopened ("open") when a later change made its evidence stale."""
    if gate not in GATE_IDS:
        raise FlowError(f"no gate '{gate}'; gates: {', '.join(GATE_IDS)}")
    if result not in ("passed", "open"):
        raise FlowError("result must be 'passed' or 'open'")
    if result == "passed" and not evidence.strip():
        raise FlowError("a gate is passed by evidence: say what shows it")
    if result == "passed":
        missing = [earlier for earlier in GATE_IDS[: GATE_IDS.index(gate)] if not passed(state, earlier)]
        blocking = [earlier for earlier in missing if earlier in ("brief_closed", "start_given")]
        if blocking and gate not in ("brief_closed", "start_given"):
            raise FlowError(f"the design has not been started: {', '.join(blocking)} not passed")
    event = {"time": when or _now(), "gate": gate, "result": result, "evidence": evidence.strip()}
    state["events"].append(event)
    return event


def passed(state: dict, gate: str) -> bool:
    last = None
    for event in state["events"]:
        if event["gate"] == gate:
            last = event
    return bool(last) and last["result"] == "passed"


def reopen_after(state: dict, gate: str, reason: str) -> List[str]:
    """A change was made that touches ``gate``: reopen it and every later gate that was passed."""
    if gate not in GATE_IDS:
        raise FlowError(f"no gate '{gate}'")
    reopened = []
    for later in GATE_IDS[GATE_IDS.index(gate):]:
        if passed(state, later):
            record(state, later, "open", reason)
            reopened.append(later)
    return reopened


def _seconds(first: str, second: str) -> float:
    return (datetime.datetime.fromisoformat(second) - datetime.datetime.fromisoformat(first)).total_seconds()


def status(state: dict) -> dict:
    """Where the run stands: gates by stage, the next gate, and the time each stage took so far."""
    last: Dict[str, dict] = {}
    for event in state["events"]:
        last[event["gate"]] = event
    stages = []
    next_gate = None
    for stage in STAGES:
        rows = []
        for gate_stage, gate, shown, how in GATES:
            if gate_stage != stage:
                continue
            event = last.get(gate)
            done = bool(event) and event["result"] == "passed"
            rows.append({"gate": gate, "passed": done, "shown": shown, "how": how, "time": event["time"] if event else None, "evidence": event["evidence"] if event else ""})
            if not done and next_gate is None:
                next_gate = {"stage": stage, "gate": gate, "shown": shown, "how": how}
        stages.append({"stage": stage, "done": all(row["passed"] for row in rows), "gates": rows})
    start = last.get("start_given", {}).get("time") if passed(state, "start_given") else None
    durations = []
    previous = start
    if start:
        for stage in STAGES[1:]:
            times = [row["time"] for item in stages if item["stage"] == stage for row in item["gates"] if row["passed"]]
            done = next(item["done"] for item in stages if item["stage"] == stage)
            if times and done:
                finish = max(times)
                durations.append({"stage": stage, "hours": round(_seconds(previous, finish) / 3600.0, 2)})
                previous = finish
    board_done = passed(state, "in_sync")
    return {
        "project": state.get("project", ""),
        "started": start,
        "stages": stages,
        "next": next_gate,
        "durations": durations,
        "hours_from_start_to_reviewed_board": round(_seconds(start, last["in_sync"]["time"]) / 3600.0, 2) if start and board_done else None,
    }


def render_status(report: dict) -> str:
    lines = [f"Design run of {report['project'] or '(no name)'}"]
    lines.append(f"  started: {report['started'] or 'not yet'}")
    for stage in report["stages"]:
        lines.append("")
        lines.append(f"{'[done]' if stage['done'] else '[    ]'} {stage['stage']}")
        for row in stage["gates"]:
            mark = "x" if row["passed"] else " "
            lines.append(f"   [{mark}] {row['gate']}: {row['shown']}")
            if row["passed"] and row["evidence"]:
                lines.append(f"        {row['time']}  {row['evidence']}")
    if report["durations"]:
        lines.append("")
        lines.append("Time per finished stage: " + ", ".join(f"{item['stage']} {item['hours']:g} h" for item in report["durations"]))
    if report["hours_from_start_to_reviewed_board"] is not None:
        lines.append(f"From start to the reviewed board: {report['hours_from_start_to_reviewed_board']:g} h")
    lines.append("")
    if report["next"]:
        lines.append(f"NEXT: {report['next']['gate']} ({report['next']['stage']}) - {report['next']['shown']}")
        lines.append(f"      shown by: {report['next']['how']}")
    else:
        lines.append("Every gate is passed.")
    return "\n".join(lines) + "\n"
