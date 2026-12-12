"""The design brief: everything that is agreed before the engineer says "start".

A design is fast when nothing has to be decided, or decided again, while it is drawn. The brief is the list of
those decisions, one file per project (JSON, kept with the project, not in this repository). Every decision has a
status:

* ``open``            nobody has decided it yet: the design must not start on the stage that needs it;
* ``proposed``        filled in from the engineer's defaults for this class of board, waiting for his word;
* ``decided``         agreed;
* ``designer``        the engineer leaves it to the designer, who writes the choice down when it is made;
* ``not_applicable``  the board has no such thing.

The list of decisions is in ``DECISIONS``. Each one is there because leaving it open has cost a correction on a
real board. Decisions that carry a number also set a limit of the board review (``boardreview.DEFAULT_LIMITS``).
"""

from __future__ import annotations

import datetime
import json
from pathlib import Path
from typing import Dict, List, Optional, Tuple

SCHEMA = 1
STATUSES = ("open", "proposed", "decided", "designer", "not_applicable")
CLOSED = ("decided", "designer", "not_applicable")
STAGES = ("schematic", "pcb")

# (id, stage that needs it, what has to be agreed, limits of the board review it sets)
DECISIONS: List[Tuple[str, str, str, Tuple[str, ...]]] = [
    ("product.function", "schematic", "What the board does, in a few sentences, and what it replaces or continues.", ()),
    ("product.quantity", "schematic", "How many are built, and who assembles them (by hand, by machine, at which factory).", ()),
    ("product.priorities", "schematic", "What comes first when they pull apart: cost, size, margin, availability, time.", ()),
    ("product.environment", "schematic", "Temperature range, enclosure, moisture, and the standards the product must meet.", ()),
    ("power.sources", "schematic", "Every supply source: guaranteed voltage range, current, connector, what happens when it is absent.", ()),
    ("power.battery", "schematic", "Battery: chemistry, capacity, protection in the pack or on the board, what charges it.", ()),
    ("power.rails", "schematic", "Every rail: voltage, largest load current, what hangs on it.", ("net_currents",)),
    ("power.switching", "schematic", "Switching on and off: switch, parts that stay on, behaviour when a source is lost.", ()),
    ("parts.fixed", "schematic", "Parts that are already chosen and must stay, with their part numbers.", ()),
    ("parts.unwanted", "schematic", "Parts or kinds of solution that are not wanted.", ()),
    ("parts.programming", "schematic", "How the processor is programmed and debugged, and with which adapter.", ()),
    ("parts.smallest_passive", "schematic", "Smallest package of resistors and capacitors.", ("smallest_passive",)),
    ("parts.ratings", "schematic", "Rule for ratings (capacitor voltage, resistor power): how much margin against how much cost.", ()),
    ("interfaces.connectors", "schematic", "Every connector: function, type, number of pins, PIN ORDER, the name printed beside it, the cable that plugs in.", ()),
    ("interfaces.indicators", "schematic", "LEDs, buttons and switches: what each shows or does, on the board or on a panel, how it is driven.", ()),
    ("interfaces.pin_allocation", "schematic", "Processor pins: which are fixed by the engineer, which the designer may assign for the best layout.", ()),
    ("interfaces.protection", "schematic", "Protection at what leaves the board: ESD, series resistors, fuses, reverse polarity.", ()),
    ("interfaces.variants", "schematic", "Assembly variants: what is fitted in which.", ()),
    ("schematic.structure", "schematic", "Sheets: one per function under a block diagram, or another structure.", ()),
    ("schematic.reuse", "schematic", "Earlier designs or sheets to start from.", ()),
    ("schematic.proof", "schematic", "Calculations or simulations the engineer wants with the schematic, if any.", ()),
    ("mechanics.outline", "pcb", "Board outline: file or dimensions, origin, cut-outs.", ()),
    ("mechanics.enclosure", "pcb", "Enclosure model or drawing, and how the board is fixed in it.", ()),
    ("mechanics.mounting", "pcb", "Mounting holes: places, diameter, screw head.", ("screw_head_factor",)),
    ("mechanics.height", "pcb", "Height limits, zone by zone where they differ.", ("height_zones",)),
    ("mechanics.connector_places", "pcb", "Which connector sits at which edge, and what must be reachable with the lid on.", ("edge_parts",)),
    ("mechanics.keep_free", "pcb", "Areas kept free of parts or copper: battery, straps, antenna, display, cables.", ()),
    ("fabrication.stack", "pcb", "Number of layers, board thickness, copper weight.", ("copper_oz",)),
    ("fabrication.clearance", "pcb", "Smallest gap between copper of different nets.", ("clearance_min",)),
    ("fabrication.track_width", "pcb", "Smallest track width.", ("track_width_min",)),
    ("fabrication.via", "pcb", "Vias: smallest hole and pad, one size or several, covered by mask or open.", ("via_hole_min",)),
    ("fabrication.vias_at_pads", "pcb", "Vias in or against soldered pads: allowed, or kept away by how much.", ("via_to_pad_min",)),
    ("fabrication.factory", "pcb", "The factory whose capabilities apply, surface finish, colours.", ()),
    ("assembly.sides", "pcb", "Parts on one side or on both.", ("assembly_sides",)),
    ("assembly.part_gap", "pcb", "Smallest gap between the pads of neighbouring parts.", ("part_gap_min",)),
    ("assembly.conveyor_sides", "pcb", "Machine assembly: the two opposite sides the conveyor holds, and the strip along them that stays free of parts (5 mm is usual).", ("rail_margin", "rail_sides")),
    ("assembly.edge_distance", "pcb", "Smallest distance of parts from the other edges, as the standard allows (connectors and plugs sit at the edge).", ("edge_part_min",)),
    ("assembly.fiducials", "pcb", "Fiducials for machine assembly: how many.", ("fiducials_min",)),
    ("routing.style", "pcb", "Corners, width by current, tracks under small parts, number of vias, how a track meets a pad, small sideways steps.",
     ("pad_entry_tolerance", "jog_offset_max")),
    ("routing.ground", "pcb", "Ground: pours on which layers, stitching, what the pours must keep clear of.", ()),
    ("routing.critical", "pcb", "Nets with rules of their own: RF, differential pairs, sensitive analog, high current.", ()),
    ("interfaces.test_points", "pcb", "Nets that get a test point.", ("testpoint_nets",)),
    ("silk.designators", "pcb", "Designators: for which parts, text height and stroke.", ("silk_height_min", "silk_stroke_min")),
    ("silk.legends", "pcb", "Pin names at connectors, direction and polarity marks, titles of blocks.", ()),
    ("silk.graphics", "pcb", "Logos and texts (address, version) and where they stand.", ()),
]

BY_ID = {identifier: (stage, question, limits) for identifier, stage, question, limits in DECISIONS}


class BriefError(ValueError):
    pass


def defaults_file() -> Path:
    return Path(__file__).resolve().parents[2] / "01_CORE" / "design_defaults.json"


def load_presets(path: Optional[Path] = None) -> dict:
    path = Path(path) if path else defaults_file()
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8")).get("presets", {})


def new_brief(name: str, preset: str = "", presets: Optional[dict] = None) -> dict:
    """A brief with every decision open; with a preset, the decisions it covers are proposed with its values."""
    presets = load_presets() if presets is None else presets
    chosen = presets.get(preset, {}) if preset else {}
    if preset and not chosen:
        raise BriefError(f"no preset '{preset}'; known: {', '.join(sorted(presets)) or 'none'}")
    decisions = {}
    for identifier, _stage, _question, _limits in DECISIONS:
        proposal = chosen.get("decisions", {}).get(identifier)
        decisions[identifier] = {
            "status": "proposed" if proposal else "open",
            "value": proposal.get("value", "") if proposal else "",
            "note": proposal.get("note", "") if proposal else "",
        }
    return {
        "brief": SCHEMA,
        "project": name,
        "preset": preset,
        "created": datetime.date.today().isoformat(),
        "decisions": decisions,
        "limits": dict(chosen.get("limits", {})),
    }


def load(path) -> dict:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if data.get("brief") != SCHEMA or "decisions" not in data:
        raise BriefError(f"{path} is not a design brief of schema {SCHEMA}")
    for identifier, _stage, _question, _limits in DECISIONS:
        data["decisions"].setdefault(identifier, {"status": "open", "value": "", "note": ""})
    data.setdefault("limits", {})
    return data


def save(brief: dict, path) -> None:
    Path(path).write_text(json.dumps(brief, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


def set_decision(brief: dict, identifier: str, value: Optional[str] = None, status: Optional[str] = None, note: Optional[str] = None) -> dict:
    if identifier not in BY_ID:
        raise BriefError(f"no decision '{identifier}'")
    entry = brief["decisions"][identifier]
    if value is not None:
        entry["value"] = value
    if note is not None:
        entry["note"] = note
    if status is None and value is not None:
        status = "decided"
    if status is not None:
        if status not in STATUSES:
            raise BriefError(f"status must be one of {', '.join(STATUSES)}")
        if status == "decided" and not str(entry.get("value", "")).strip():
            raise BriefError(f"{identifier}: a decided entry needs a value")
        entry["status"] = status
    return entry


def confirm(brief: dict, identifiers: Optional[List[str]] = None) -> List[str]:
    """Turn proposed decisions into decided ones: the named ones, or all of them."""
    changed = []
    for identifier, entry in brief["decisions"].items():
        if entry["status"] == "proposed" and (identifiers is None or identifier in identifiers):
            entry["status"] = "decided"
            changed.append(identifier)
    return changed


def set_limit(brief: dict, name: str, value) -> None:
    from .boardreview import DEFAULT_LIMITS

    if name not in DEFAULT_LIMITS:
        raise BriefError(f"no review limit '{name}'; known: {', '.join(sorted(DEFAULT_LIMITS))}")
    brief["limits"][name] = value


def check(brief: dict, stage: str = "pcb") -> dict:
    """What still stands in the way of starting a stage. ``stage`` is "schematic" or "pcb" (pcb includes schematic)."""
    if stage not in STAGES:
        raise BriefError(f"stage must be one of {', '.join(STAGES)}")
    wanted = STAGES[: STAGES.index(stage) + 1]
    report = {"stage": stage, "open": [], "proposed": [], "designer": [], "limits_missing": [], "counts": {}}
    counts = {status: 0 for status in STATUSES}
    for identifier, needed_for, question, limits in DECISIONS:
        entry = brief["decisions"][identifier]
        status = entry.get("status", "open")
        counts[status] = counts.get(status, 0) + 1
        if needed_for not in wanted:
            continue
        row = {"id": identifier, "stage": needed_for, "question": question, "value": entry.get("value", "")}
        if status == "open":
            report["open"].append(row)
        elif status == "proposed":
            report["proposed"].append(row)
        elif status == "designer":
            report["designer"].append(row)
        if status in ("decided", "proposed"):
            for limit in limits:
                if limit not in brief["limits"]:
                    report["limits_missing"].append({"id": identifier, "limit": limit})
    report["counts"] = counts
    report["ready"] = not report["open"] and not report["proposed"]
    return report


def review_limits(brief: dict) -> dict:
    """The limits of the board review that this brief sets."""
    return dict(brief.get("limits", {}))


def render_check(brief: dict, report: dict) -> str:
    lines = [f"Design brief of {brief.get('project') or '(no name)'}: before the {report['stage']} stage"]
    counts = report["counts"]
    lines.append("  " + ", ".join(f"{counts.get(status, 0)} {status.replace('_', ' ')}" for status in STATUSES))
    for title, key in (("Open: to be decided with the engineer", "open"), ("Proposed from his defaults: to be confirmed by him", "proposed")):
        if report[key]:
            lines.append("")
            lines.append(title)
            for row in report[key]:
                value = f"  [{row['value']}]" if row["value"] else ""
                lines.append(f"  {row['id']:28s} {row['question']}{value}")
    if report["designer"]:
        lines.append("")
        lines.append("Left to the designer (write the choice into the brief when it is made)")
        for row in report["designer"]:
            lines.append(f"  {row['id']:28s} {row['value'] or row['question']}")
    if report["limits_missing"]:
        lines.append("")
        lines.append("Decided in words but without the number the board review needs (hwd brief limit <file> name=value)")
        for row in report["limits_missing"]:
            lines.append(f"  {row['id']:28s} {row['limit']}")
    lines.append("")
    lines.append("READY: the design can start." if report["ready"] else "NOT READY: close the open and proposed decisions first.")
    return "\n".join(lines) + "\n"


def render_brief(brief: dict) -> str:
    """The brief as Markdown, for the engineer to read and correct."""
    lines = [f"# Design brief: {brief.get('project') or ''}", ""]
    if brief.get("preset"):
        lines.append(f"Class of board the proposals come from: `{brief['preset']}`")
        lines.append("")
    section = None
    for identifier, stage, question, _limits in DECISIONS:
        head = identifier.split(".")[0]
        if head != section:
            section = head
            lines.extend(["", f"## {head.capitalize()}", "", "| Decision | Needed for | Status | Value |", "|---|---|---|---|"])
        entry = brief["decisions"][identifier]
        value = str(entry.get("value", "")).replace("|", "/").replace("\n", " ")
        note = f" ({entry['note']})" if entry.get("note") else ""
        lines.append(f"| `{identifier}`: {question} | {stage} | {entry.get('status', 'open').replace('_', ' ')} | {value}{note} |")
    if brief.get("limits"):
        lines.extend(["", "## Limits of the board review", "", "| Limit | Value |", "|---|---|"])
        for name, value in sorted(brief["limits"].items()):
            lines.append(f"| `{name}` | {json.dumps(value, ensure_ascii=False)} |")
    return "\n".join(lines) + "\n"
