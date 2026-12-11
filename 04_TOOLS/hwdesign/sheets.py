"""A catalogue of the schematic sheets of past designs, for reuse.

The engineer's designs are hierarchical: a block diagram on top and one sheet
per function below it. A function sheet that already works (a power stage, a
USB-to-serial bridge, an RS-485 port) is the most faithful thing to start a
new design from: it is the engineer's own circuit, drawn the engineer's own
way. Reusing it is a file copy, not a redraw.

The catalogue describes every sheet in the corpus by what it does, what it
connects to and which parts it holds, so an agent can find a candidate before
drawing anything new. A reused sheet is still a record of a past design: its
values have to be re-checked for the new requirements.
"""

from __future__ import annotations

import os
import re
from collections import Counter
from pathlib import Path, PureWindowsPath
from typing import Dict, List, Optional

from .corpus import designator_prefix, is_ground_net
from .patterns import CONNECTOR_PREFIXES, IC_PREFIXES, MIN_CONNECTOR_PINS, MIN_IC_PINS, TWO_PIN_PASSIVES

SHEETS_SCHEMA = "hwdesign.sheets/1"
MAX_PARTS_LISTED = 12


def _shared_prefix(names: List[str]) -> str:
    """The project code that the sheet names of one project start with, if any."""
    if len(names) < 3:
        return ""
    common = os.path.commonprefix(names)
    cut = max(common.rfind("_"), common.rfind("-"), common.rfind(" "))
    return common[: cut + 1] if cut >= 2 else ""


def function_words(name: str, prefix: str = "") -> List[str]:
    """Split a sheet name into lower-case words, without the project code."""
    core = name[len(prefix):] if prefix and name.startswith(prefix) else name
    spaced = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", core)
    return [word.lower() for word in re.split(r"[^A-Za-z0-9]+", spaced) if word]


def _key_parts(sheet: dict) -> List[dict]:
    """The parts that give a sheet its function: ICs, modules and connectors."""
    merged: Dict[str, dict] = {}
    for component in sheet["components"]:
        designator = component["designator"]
        if not designator:
            continue
        entry = merged.setdefault(
            designator,
            {
                "designator": designator,
                "part": component["comment_text"] or component["lib_ref"],
                "lib_ref": component["lib_ref"],
                "description": component["description"],
                "pins": set(),
            },
        )
        entry["pins"].update(pin["number"] for pin in component["pins"])

    parts = []
    for designator, entry in merged.items():
        prefix = designator_prefix(designator)
        pin_count = len(entry["pins"])
        if prefix in TWO_PIN_PASSIVES:
            continue
        if prefix in CONNECTOR_PREFIXES:
            if pin_count < MIN_CONNECTOR_PINS:
                continue
            kind = "connector"
        elif prefix in IC_PREFIXES or pin_count >= MIN_IC_PINS:
            if pin_count < 3:
                continue
            kind = "ic"
        else:
            continue
        parts.append(
            {
                "designator": designator,
                "kind": kind,
                "part": entry["part"],
                "lib_ref": entry["lib_ref"],
                "description": entry["description"],
                "pins": pin_count,
            }
        )
    return sorted(parts, key=lambda part: (-part["pins"], part["designator"]))


def build_sheet_catalog(projects: List[dict]) -> dict:
    """Describe every sheet of the given corpus records."""
    sheets = []
    for project in projects:
        folder = Path(project["project_file"]).parent
        names = [sheet["name"] for sheet in project["sheets"]]
        prefix = _shared_prefix(names)
        top_sheets = set(project["hierarchy"]["top_sheets"])

        symbols: Dict[str, List[dict]] = {}
        for sheet in project["sheets"]:
            for symbol in sheet["sheet_symbols"]:
                target = PureWindowsPath(symbol["file"]).stem.lower()
                symbols.setdefault(target, []).append(symbol)

        for sheet in project["sheets"]:
            relative = PureWindowsPath(sheet.get("path", sheet["file"]))
            placed = symbols.get(sheet["name"].lower(), [])
            libraries = Counter(component["library"] for component in sheet["components"] if component["library"])
            power = sorted({port["net"] for port in sheet["power_ports"] if port["net"]})
            designators = {component["designator"] for component in sheet["components"] if component["designator"]}
            sheets.append(
                {
                    "id": f"{project['id']}:{sheet['name']}",
                    "project": project["id"],
                    "project_name": project["name"],
                    "name": sheet["name"],
                    "function": function_words(sheet["name"], prefix),
                    "source_path": str(folder.joinpath(*relative.parts)),
                    "top_sheet": sheet["name"] in top_sheets,
                    "size": sheet["sheet"]["size"],
                    "template": sheet["sheet"]["template"],
                    "components": len(designators),
                    "ports": [{"name": port["name"], "io": port["io"], "harness": port["harness"]} for port in sheet["ports"]],
                    "rails": [net for net in power if not is_ground_net(net)],
                    "grounds": [net for net in power if is_ground_net(net)],
                    "net_labels": len({label["text"] for label in sheet["net_labels"]}),
                    "parts": _key_parts(sheet),
                    "libraries": dict(libraries.most_common()),
                    "symbols": [symbol["designator"] for symbol in placed],
                    "instances": max(len(placed), 1),
                }
            )
    return {"schema": SHEETS_SCHEMA, "sheets": sheets}


def _search_text(sheet: dict) -> str:
    fields = [sheet["name"], " ".join(sheet["function"]), sheet["project"], " ".join(sheet["rails"])]
    for part in sheet["parts"]:
        fields += [part["part"], part["lib_ref"], part["description"]]
    for port in sheet["ports"]:
        fields += [port["name"], port["harness"]]
    return " ".join(fields).lower()


def find_sheets(catalog: dict, query: str, include_top: bool = False) -> List[dict]:
    """Return the sheets whose name, parts or ports match every word of the query."""
    words = [word for word in query.lower().split() if word]
    matches = []
    for sheet in catalog["sheets"]:
        if sheet["top_sheet"] and not include_top:
            continue
        text = _search_text(sheet)
        if all(word in text for word in words):
            matches.append(sheet)
    return sorted(matches, key=lambda sheet: (-len(sheet["parts"]), sheet["id"]))


def get_sheet(catalog: dict, identifier: str) -> Optional[dict]:
    for sheet in catalog["sheets"]:
        if sheet["id"] == identifier:
            return sheet
    return None


def render_sheet_line(sheet: dict) -> str:
    parts = ", ".join(part["part"] for part in sheet["parts"][:4]) or "no ICs or connectors"
    return f"{sheet['id']:<52} {sheet['size']:<4} {sheet['components']:>3} parts  {parts}"


def render_sheet(sheet: dict) -> str:
    """Describe one sheet and how to reuse it."""
    lines = [
        f"### {sheet['name']}  (project {sheet['project']})",
        f"id: {sheet['id']}",
        f"file: {sheet['source_path']}",
        f"sheet: {sheet['size']}, template {sheet['template'] or '(none)'}, {sheet['components']} components"
        + (f", used {sheet['instances']} times in its project" if sheet["instances"] > 1 else ""),
    ]
    if sheet["top_sheet"]:
        lines.append("this is the top sheet of its project (the block diagram)")
    if sheet["rails"] or sheet["grounds"]:
        lines.append(f"power: {', '.join(sheet['rails']) or '-'}   ground: {', '.join(sheet['grounds']) or '-'}")
    if sheet["ports"]:
        lines.append("ports:")
        for port in sheet["ports"]:
            harness = f", harness {port['harness']}" if port["harness"] else ""
            lines.append(f"  {port['name']} ({port['io']}{harness})")
    else:
        lines.append("ports: none (connects through power ports and net labels only)")
    if sheet["parts"]:
        lines.append("key parts:")
        for part in sheet["parts"][:MAX_PARTS_LISTED]:
            description = f"  {part['description']}" if part["description"] else ""
            lines.append(f"  {part['designator']:<6} {part['part']}  ({part['pins']} pins){description}")
        if len(sheet["parts"]) > MAX_PARTS_LISTED:
            lines.append(f"  … {len(sheet['parts']) - MAX_PARTS_LISTED} more")
    lines.append("libraries: " + ", ".join(f"{name} ×{count}" for name, count in sheet["libraries"].items()))
    lines += [
        "",
        "to reuse: copy the file into the new project and add it there. With eda-agent, focus the new",
        "project and call proj_import_document(source_path=<file>); then place a sheet symbol for it on the",
        "top sheet, annotate, compile, and re-check every value for the new requirements.",
    ]
    return "\n".join(lines) + "\n"
