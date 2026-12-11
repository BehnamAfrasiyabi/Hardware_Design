"""Circuit patterns: how each part was wired in past designs.

For every integrated circuit, module and connector in the corpus this module
records what each pin connects to: the net, the passives hanging on it and
where they go, and the decoupling capacitors placed next to the part. An
agent asked to use a part again can start from the circuit that already
worked instead of from a blank sheet.

The netlist comes from the board file, because the pad-to-net assignment
there is the one Altium compiled. A project without a board gets no patterns.
A pattern is a record of what was built, not a verified reference design: the
values still have to be checked against the datasheet for the new use.
"""

from __future__ import annotations

import math
from collections import defaultdict
from typing import Dict, List, Optional

from .corpus import designator_prefix, is_ground_net

PATTERNS_SCHEMA = "hwdesign.patterns/1"

IC_PREFIXES = {"U", "IC", "A", "M", "MOD", "MK", "PS", "VR", "REG"}
CONNECTOR_PREFIXES = {"J", "P", "CN", "CON", "X", "XS", "XP", "USB", "JP", "H", "HDR", "MPX"}
TWO_PIN_PASSIVES = {"R", "C", "L", "FB", "D", "LED", "F", "ZD", "TVS", "VAR", "Y", "RV", "NTC", "PTC", "LF"}
DECOUPLING_RADIUS_MM = 10.0
MAX_DECOUPLING = 6
MAX_NODES_PER_NET = 12
MIN_IC_PINS = 5
MIN_CONNECTOR_PINS = 3


def _schematic_components(project: dict) -> Dict[str, dict]:
    """Merge the parts of each component and index them by designator."""
    merged: Dict[str, dict] = {}
    for sheet in project["sheets"]:
        for component in sheet["components"]:
            designator = component["designator"]
            if not designator:
                continue
            entry = merged.get(designator)
            if entry is None:
                entry = dict(component)
                entry["sheet"] = sheet["name"]
                entry["pin_names"] = {}
                merged[designator] = entry
            for pin in component["pins"]:
                if pin["number"] and pin["name"]:
                    entry["pin_names"].setdefault(pin["number"], pin["name"])
    return merged


def _part_text(component: Optional[dict], board_component: Optional[dict]) -> str:
    if component:
        return component["comment_text"] or component["parameters"].get("Value", "") or component["lib_ref"]
    if board_component:
        return board_component["lib_ref"] or board_component["footprint"]
    return ""


def _anchor_kind(prefix: str, pin_count: int) -> Optional[str]:
    if prefix in CONNECTOR_PREFIXES:
        return "connector" if pin_count >= MIN_CONNECTOR_PINS else None
    if prefix in TWO_PIN_PASSIVES:
        return None
    if prefix in IC_PREFIXES or pin_count >= MIN_IC_PINS:
        return "ic" if pin_count >= 3 else None
    return None


def _net_kind(net: str, power_nets: set) -> str:
    if is_ground_net(net):
        return "ground"
    if net in power_nets:
        return "power"
    return "signal"


def _split_pin(reference: str):
    designator, _, pin = reference.rpartition(".")
    return designator, pin


def build_project_patterns(project: dict) -> List[dict]:
    """Return one pattern per anchor part of one corpus record."""
    if not project["boards"]:
        return []
    board = project["boards"][0]
    netlist = board["netlist"]
    power_nets = set(project["power_nets"])
    schematic = _schematic_components(project)
    board_components = {component["designator"]: component for component in board["components"] if component["designator"]}

    pins_of: Dict[str, Dict[str, str]] = defaultdict(dict)  # designator -> pin -> net
    for net, references in netlist.items():
        for reference in references:
            designator, pin = _split_pin(reference)
            pins_of[designator][pin] = net

    def describe(designator: str) -> dict:
        component = schematic.get(board_components.get(designator, {}).get("source_designator", designator)) or schematic.get(designator)
        board_component = board_components.get(designator)
        return {
            "ref": designator,
            "part": _part_text(component, board_component),
            "lib_ref": component["lib_ref"] if component else (board_component or {}).get("lib_ref", ""),
            "footprint": (board_component or {}).get("footprint", "") or (component or {}).get("footprint", ""),
        }

    def distance(first: str, second: str) -> Optional[float]:
        a = board_components.get(first)
        b = board_components.get(second)
        if not a or not b:
            return None
        return round(math.hypot(a["x_mm"] - b["x_mm"], a["y_mm"] - b["y_mm"]), 1)

    def relation(designator: str, pin: str) -> str:
        """Where the other end of a two-pin part goes."""
        others = [net for other_pin, net in pins_of[designator].items() if other_pin != pin]
        if len(pins_of[designator]) != 2 or not others:
            return ""
        other_net = others[0]
        kind = _net_kind(other_net, power_nets)
        if kind == "ground":
            return f"to {other_net}"
        if kind == "power":
            return f"to rail {other_net}"
        return f"in series to {other_net}"

    patterns = []
    for designator in sorted(pins_of, key=lambda name: (designator_prefix(name), len(name), name)):
        prefix = designator_prefix(designator)
        board_component = board_components.get(designator)
        pin_count = (board_component or {}).get("pad_count") or len(pins_of[designator])
        kind = _anchor_kind(prefix, pin_count)
        if kind is None:
            continue
        component = schematic.get((board_component or {}).get("source_designator", designator)) or schematic.get(designator)
        pin_names = component["pin_names"] if component else {}

        pins = []
        support: Dict[str, dict] = {}
        for pin, net in sorted(pins_of[designator].items(), key=lambda item: (len(item[0]), item[0])):
            net_kind = _net_kind(net, power_nets)
            connects = []
            more = 0
            if net_kind == "signal":
                nodes = [reference for reference in netlist[net] if _split_pin(reference)[0] != designator]
                more = max(len(nodes) - MAX_NODES_PER_NET, 0)
                for reference in nodes[:MAX_NODES_PER_NET]:
                    other, other_pin = _split_pin(reference)
                    item = describe(other)
                    item["pin"] = other_pin
                    item["relation"] = relation(other, other_pin)
                    connects.append(item)
                    if designator_prefix(other) in TWO_PIN_PASSIVES:
                        support[other] = item
            elif net_kind == "power":
                nearby = []
                for reference in netlist[net]:
                    other, other_pin = _split_pin(reference)
                    if designator_prefix(other) != "C" or other == designator:
                        continue
                    other_nets = [value for key, value in pins_of[other].items() if key != other_pin]
                    if not other_nets or not is_ground_net(other_nets[0]):
                        continue
                    gap = distance(designator, other)
                    if gap is None or gap > DECOUPLING_RADIUS_MM:
                        continue
                    nearby.append((gap, other, other_pin))
                for gap, other, other_pin in sorted(set(nearby))[:MAX_DECOUPLING]:
                    item = describe(other)
                    item["pin"] = other_pin
                    item["relation"] = "decoupling to ground"
                    item["distance_mm"] = gap
                    connects.append(item)
                    support[other] = item
            pins.append(
                {
                    "pin": pin,
                    "name": pin_names.get(pin, ""),
                    "net": net,
                    "net_kind": net_kind,
                    "connects": connects,
                    "more": more,
                }
            )

        parameters = dict(component["parameters"]) if component else {}
        description = component["description"] if component else (board_component or {}).get("description", "")
        patterns.append(
            {
                "id": f"{project['id']}:{designator}",
                "project": project["id"],
                "project_name": project["name"],
                "sheet": (component or {}).get("sheet") or (board_component or {}).get("sheet", ""),
                "designator": designator,
                "kind": kind,
                "part": _part_text(component, board_component),
                "lib_ref": component["lib_ref"] if component else (board_component or {}).get("lib_ref", ""),
                "library": component["library"] if component else (board_component or {}).get("library", ""),
                "description": description,
                "footprint": (board_component or {}).get("footprint", ""),
                "parameters": parameters,
                "pin_count": pin_count,
                "pins": pins,
                "support_parts": [
                    {"ref": item["ref"], "part": item["part"], "footprint": item["footprint"], "relation": item.get("relation", "")}
                    for _, item in sorted(support.items(), key=lambda pair: (designator_prefix(pair[0]), len(pair[0]), pair[0]))
                ],
            }
        )
    return patterns


def build_patterns(projects: List[dict]) -> dict:
    patterns = []
    skipped = []
    for project in projects:
        found = build_project_patterns(project)
        if not found and not project["boards"]:
            skipped.append(project["id"])
        patterns.extend(found)
    return {"schema": PATTERNS_SCHEMA, "patterns": patterns, "projects_without_board": skipped}


# ----------------------------------------------------------------------- lookup


def _search_text(pattern: dict) -> str:
    fields = [pattern["part"], pattern["lib_ref"], pattern["description"], pattern["sheet"], pattern["footprint"], pattern["kind"]]
    fields += [str(value) for value in pattern["parameters"].values()]
    return " ".join(fields).lower()


def find_patterns(store: dict, query: str, kind: Optional[str] = None) -> List[dict]:
    """Return the patterns whose part, description or sheet match every word."""
    words = [word for word in query.lower().split() if word]
    matches = []
    for pattern in store["patterns"]:
        if kind and pattern["kind"] != kind:
            continue
        text = _search_text(pattern)
        if all(word in text for word in words):
            matches.append(pattern)
    return matches


def summarize(patterns: List[dict]) -> List[dict]:
    """Group patterns by part so a search result reads as a parts list.

    The same part can come from differently named symbols in different
    libraries, so the part text identifies the group, not the symbol.
    """
    groups: Dict[str, dict] = {}
    for pattern in patterns:
        key = (pattern["part"] or pattern["lib_ref"]).strip().lower()
        group = groups.setdefault(
            key,
            {
                "part": pattern["part"],
                "lib_ref": pattern["lib_ref"],
                "description": pattern["description"],
                "kind": pattern["kind"],
                "uses": 0,
                "projects": set(),
                "ids": [],
            },
        )
        group["uses"] += 1
        group["projects"].add(pattern["project"])
        group["ids"].append(pattern["id"])
    result = []
    for group in groups.values():
        group["projects"] = sorted(group["projects"])
        result.append(group)
    return sorted(result, key=lambda group: (-len(group["projects"]), -group["uses"], group["part"].lower()))


def render_pattern(pattern: dict) -> str:
    """Render one pattern as text an agent can read and reuse."""
    lines = [
        f"### {pattern['part'] or pattern['lib_ref']}  ({pattern['designator']}, sheet {pattern['sheet'] or '?'}, "
        f"project {pattern['project']})",
        f"id: {pattern['id']}",
        f"symbol: {pattern['lib_ref']}  library: {pattern['library']}  footprint: {pattern['footprint']}",
    ]
    if pattern["description"]:
        lines.append(f"description: {pattern['description']}")
    shown = {
        key: value
        for key, value in pattern["parameters"].items()
        if key.lower() in ("manufacturer", "partnumber", "part number", "mpn", "value", "package", "type", "rating", "tolerance")
    }
    if shown:
        lines.append("parameters: " + ", ".join(f"{key}={value}" for key, value in shown.items()))
    lines.append("")
    lines.append("pins:")
    for pin in pattern["pins"]:
        label = f"{pin['pin']} {pin['name']}".strip()
        lines.append(f"  {label:<18} {pin['net']} ({pin['net_kind']})")
        for item in pin["connects"]:
            detail = f"{item['ref']}.{item['pin']} {item['part']}".strip()
            if item["footprint"]:
                detail += f" [{item['footprint']}]"
            if item.get("relation"):
                detail += f", {item['relation']}"
            if "distance_mm" in item:
                detail += f", {item['distance_mm']} mm away"
            lines.append(f"      - {detail}")
        if pin["more"]:
            lines.append(f"      - … and {pin['more']} more connection(s)")
    if pattern["support_parts"]:
        lines.append("")
        lines.append("support parts: " + "; ".join(f"{item['ref']} {item['part']}".strip() for item in pattern["support_parts"]))
    return "\n".join(lines) + "\n"
