"""Net lists without Altium: of one saved sheet, of a project's sheets together, of a board, and their comparison.

``sheet_netlist`` reads a saved .SchDoc; nothing is written. Connectivity follows the rules Altium uses on a single
sheet:

* the segments of one wire are connected;
* a wire vertex that lies on another wire connects the two (T junction); wires that merely cross connect only
  where a junction is placed;
* the electrical end of a pin connects to every wire, pin end, power port and net label at that point;
* a net label names the wire (or pin end) it sits on, a power port names the wire or pin end it touches;
* equal net label texts and equal power port names are one net on the sheet.

``project_netlist`` joins the sheets of a project as Altium does for one instance of every sheet: power ports of one
name are one net everywhere; in a hierarchy a sheet entry is the port of that name on the sheet below, and the
wiring between entries on the upper sheet joins the sheets; in a flat project ports of one name are one net. Net
labels stay local to their sheet. Repeated sheets, buses, harnesses, off-sheet connectors and hidden power pins are
not resolved: compare the result with the board (``compare``) before relying on it for such a project.

``board_netlist`` gives the nets of a board read with ``pcbgeom.read_board``, and ``compare`` says where two net
lists differ, pin by pin. Sheets against board is the check of a transfer; a planned net list against either is the
check of a drawing.
"""

from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set

from . import schdoc as schdoc_module
from .records import sch_coordinate_mil

PIN_DIRECTIONS = {0: (1, 0), 1: (0, 1), 2: (-1, 0), 3: (0, -1)}
TOLERANCE_MIL = 0.5


class UnionFind:
    def __init__(self):
        self.parent = {}

    def find(self, item):
        self.parent.setdefault(item, item)
        root = item
        while self.parent[root] != root:
            root = self.parent[root]
        while self.parent[item] != root:
            self.parent[item], item = root, self.parent[item]
        return root

    def union(self, first, second):
        first_root = self.find(first)
        second_root = self.find(second)
        if first_root != second_root:
            self.parent[second_root] = first_root


def _point_on_segment(point, start, end):
    px, py = point
    x1, y1 = start
    x2, y2 = end
    cross = (px - x1) * (y2 - y1) - (py - y1) * (x2 - x1)
    length = ((x2 - x1) ** 2 + (y2 - y1) ** 2) ** 0.5
    if length < TOLERANCE_MIL:
        return abs(px - x1) <= TOLERANCE_MIL and abs(py - y1) <= TOLERANCE_MIL
    if abs(cross) / length > TOLERANCE_MIL:
        return False
    low_x, high_x = sorted((x1, x2))
    low_y, high_y = sorted((y1, y2))
    return (
        low_x - TOLERANCE_MIL <= px <= high_x + TOLERANCE_MIL
        and low_y - TOLERANCE_MIL <= py <= high_y + TOLERANCE_MIL
    )


def _same_point(first, second):
    return (
        abs(first[0] - second[0]) <= TOLERANCE_MIL
        and abs(first[1] - second[1]) <= TOLERANCE_MIL
    )


def read_sheet(path):
    """Return the raw connectivity objects of one sheet."""
    _, records = schdoc_module.read_sch_records(path)
    components = {}
    designators = {}
    pins = []
    wires = []
    junctions = []
    labels = []
    power_ports = []
    sheet_ports = []
    no_erc = []
    symbols = {}
    sheet_entries = []

    unresolved = defaultdict(int)
    for record in records:
        kind = record.get("RECORD")
        if kind in (schdoc_module.RECORD_HARNESS_CONNECTOR, schdoc_module.RECORD_SIGNAL_HARNESS):
            unresolved["signal harnesses"] += 1
        elif kind in (schdoc_module.RECORD_BUS, schdoc_module.RECORD_BUS_ENTRY):
            unresolved["buses"] += 1
        elif kind == schdoc_module.RECORD_POWER_PORT and str(record.get("ISCROSSSHEETCONNECTOR", "")).upper() in ("T", "TRUE"):
            unresolved["off-sheet connectors"] += 1
        elif kind == schdoc_module.RECORD_SHEET_NAME and "repeat(" in record.get("TEXT", "").lower():
            unresolved["repeated sheets"] += 1
        elif kind == schdoc_module.RECORD_PIN and int(record.get("PINCONGLOMERATE", "0") or 0) & 4 and int(record.get("ELECTRICAL", "0") or 0) == 7:
            unresolved["hidden power pins"] += 1

    for index, record in enumerate(records):
        kind = record.get("RECORD")
        if kind == str(schdoc_module.RECORD_SHEET_SYMBOL):
            symbols[index] = {
                "x": sch_coordinate_mil(record, "LOCATION.X"),
                "y": sch_coordinate_mil(record, "LOCATION.Y"),
                "width": sch_coordinate_mil(record, "XSIZE"),
                "height": sch_coordinate_mil(record, "YSIZE"),
                "file": "",
            }
    for record in records:
        if record.get("RECORD") == str(schdoc_module.RECORD_SHEET_FILE_NAME):
            owner = int(record.get("OWNERINDEX", "-1"))
            if owner in symbols:
                symbols[owner]["file"] = record.get("TEXT", "")
    for record in records:
        if record.get("RECORD") != str(schdoc_module.RECORD_SHEET_ENTRY):
            continue
        symbol = symbols.get(int(record.get("OWNERINDEX", "-1")))
        if symbol is None:
            continue
        # a sheet symbol is placed by its top left corner; an entry sits on one side, so far from the top (or the left)
        side = int(record.get("SIDE", "0") or 0)
        distance = int(record.get("DISTANCEFROMTOP", "0") or 0) * 100.0
        if side == 0:
            point = (symbol["x"], symbol["y"] - distance)
        elif side == 1:
            point = (symbol["x"] + symbol["width"], symbol["y"] - distance)
        elif side == 2:
            point = (symbol["x"] + distance, symbol["y"])
        else:
            point = (symbol["x"] + distance, symbol["y"] - symbol["height"])
        sheet_entries.append({"file": symbol["file"], "name": record.get("NAME", ""), "point": point})

    for index, record in enumerate(records):
        kind = record.get("RECORD")
        if kind == str(schdoc_module.RECORD_COMPONENT):
            components[index] = {
                "index": index,
                "lib_ref": record.get("LIBREFERENCE", ""),
                "current_part": int(record.get("CURRENTPARTID", "1") or 1),
                "display_mode": int(record.get("DISPLAYMODE", "0") or 0),
                "x": sch_coordinate_mil(record, "LOCATION.X"),
                "y": sch_coordinate_mil(record, "LOCATION.Y"),
            }
        elif kind == str(schdoc_module.RECORD_DESIGNATOR):
            owner = int(record.get("OWNERINDEX", "-1"))
            designators[owner] = record.get("TEXT", "")

    for index, record in enumerate(records):
        kind = record.get("RECORD")
        if kind == str(schdoc_module.RECORD_PIN):
            owner = int(record.get("OWNERINDEX", "-1"))
            component = components.get(owner)
            if component is None:
                continue
            part = int(record.get("OWNERPARTID", "1") or 1)
            mode = int(record.get("OWNERPARTDISPLAYMODE", "0") or 0)
            if part not in (component["current_part"], 0, -1):
                continue
            if mode != component["display_mode"]:
                continue
            conglomerate = int(record.get("PINCONGLOMERATE", "0") or 0)
            direction = PIN_DIRECTIONS[conglomerate & 3]
            length = sch_coordinate_mil(record, "PINLENGTH")
            x = sch_coordinate_mil(record, "LOCATION.X")
            y = sch_coordinate_mil(record, "LOCATION.Y")
            pins.append(
                {
                    "owner": owner,
                    "designator": designators.get(owner, "?"),
                    "number": record.get("DESIGNATOR", ""),
                    "name": record.get("NAME", ""),
                    "electrical": int(record.get("ELECTRICAL", "0") or 0),
                    "hidden": bool(conglomerate & 4),
                    "point": (x + direction[0] * length, y + direction[1] * length),
                }
            )
        elif kind == str(schdoc_module.RECORD_WIRE):
            count = int(record.get("LOCATIONCOUNT", "0") or 0)
            vertices = [
                (
                    sch_coordinate_mil(record, f"X{number}"),
                    sch_coordinate_mil(record, f"Y{number}"),
                )
                for number in range(1, count + 1)
            ]
            if len(vertices) >= 2:
                wires.append(vertices)
        elif kind == str(schdoc_module.RECORD_JUNCTION):
            junctions.append(
                (
                    sch_coordinate_mil(record, "LOCATION.X"),
                    sch_coordinate_mil(record, "LOCATION.Y"),
                )
            )
        elif kind == str(schdoc_module.RECORD_NET_LABEL):
            labels.append(
                {
                    "text": record.get("TEXT", ""),
                    "point": (
                        sch_coordinate_mil(record, "LOCATION.X"),
                        sch_coordinate_mil(record, "LOCATION.Y"),
                    ),
                }
            )
        elif kind == str(schdoc_module.RECORD_POWER_PORT):
            power_ports.append(
                {
                    "text": record.get("TEXT", ""),
                    "point": (
                        sch_coordinate_mil(record, "LOCATION.X"),
                        sch_coordinate_mil(record, "LOCATION.Y"),
                    ),
                }
            )
        elif kind == "18":
            # a sheet port: its two ends take wires; a vertical port (style 4 to 7) runs upwards
            x = sch_coordinate_mil(record, "LOCATION.X")
            y = sch_coordinate_mil(record, "LOCATION.Y")
            width = sch_coordinate_mil(record, "WIDTH")
            vertical = int(record.get("STYLE", "0") or 0) >= 4
            sheet_ports.append(
                {
                    "text": record.get("NAME", ""),
                    "io": int(record.get("IOTYPE", "0") or 0),
                    "ends": [(x, y), (x, y + width) if vertical else (x + width, y)],
                }
            )
        elif kind == str(schdoc_module.RECORD_NO_ERC):
            no_erc.append(
                (
                    sch_coordinate_mil(record, "LOCATION.X"),
                    sch_coordinate_mil(record, "LOCATION.Y"),
                )
            )

    return {
        "components": components,
        "designators": designators,
        "pins": pins,
        "wires": wires,
        "junctions": junctions,
        "labels": labels,
        "power_ports": power_ports,
        "sheet_ports": sheet_ports,
        "sheet_entries": sheet_entries,
        "no_erc": no_erc,
        "unresolved": dict(unresolved),
    }


def sheet_netlist(path):
    """The nets of one saved sheet: ``{"nets": {name: [(designator, pin, pin_name)]}, "groups": [...], ...}``."""
    sheet = read_sheet(path)
    wires = sheet["wires"]
    pins = sheet["pins"]
    union = UnionFind()

    def wires_at(point):
        hits = []
        for wire_index, vertices in enumerate(wires):
            for start, end in zip(vertices, vertices[1:]):
                if _point_on_segment(point, start, end):
                    hits.append(wire_index)
                    break
        return hits

    for wire_index, vertices in enumerate(wires):
        union.find(("wire", wire_index))
        for vertex in vertices:
            for other_index in wires_at(vertex):
                if other_index != wire_index:
                    union.union(("wire", wire_index), ("wire", other_index))

    for junction in sheet["junctions"]:
        hits = wires_at(junction)
        for other_index in hits[1:]:
            union.union(("wire", hits[0]), ("wire", other_index))

    floating_labels = []
    floating_ports = []

    for pin_index, pin in enumerate(pins):
        union.find(("pin", pin_index))
        for wire_index in wires_at(pin["point"]):
            union.union(("pin", pin_index), ("wire", wire_index))
        for other_index in range(pin_index):
            if _same_point(pin["point"], pins[other_index]["point"]):
                union.union(("pin", pin_index), ("pin", other_index))

    def attach(point):
        targets = [("wire", wire_index) for wire_index in wires_at(point)]
        targets += [
            ("pin", pin_index)
            for pin_index, pin in enumerate(pins)
            if _same_point(point, pin["point"])
        ]
        return targets

    name_nodes = defaultdict(list)
    power_names = set()
    for port_index, port in enumerate(sheet["power_ports"]):
        node = ("port", port_index)
        union.find(node)
        targets = attach(port["point"])
        if not targets:
            floating_ports.append(port)
        for target in targets:
            union.union(node, target)
        name_nodes[port["text"]].append(node)
        power_names.add(port["text"])

    for label_index, label in enumerate(sheet["labels"]):
        node = ("label", label_index)
        union.find(node)
        targets = attach(label["point"])
        if not targets:
            floating_labels.append(label)
        for target in targets:
            union.union(node, target)
        name_nodes[label["text"]].append(node)

    for nodes in name_nodes.values():
        for node in nodes[1:]:
            union.union(nodes[0], node)

    port_nodes = []
    floating_sheet_ports = []
    for port_index, port in enumerate(sheet.get("sheet_ports", [])):
        node = ("sheet_port", port_index)
        union.find(node)
        targets = attach(port["ends"][0]) + attach(port["ends"][1])
        if not targets:
            floating_sheet_ports.append(port)
        for target in targets:
            union.union(node, target)
        port_nodes.append((port["text"], node))

    entry_nodes = []
    for entry_index, entry in enumerate(sheet.get("sheet_entries", [])):
        node = ("entry", entry_index)
        union.find(node)
        for target in attach(entry["point"]):
            union.union(node, target)
        entry_nodes.append(((entry["file"], entry["name"]), node))

    group_names = defaultdict(set)
    for name, nodes in name_nodes.items():
        group_names[union.find(nodes[0])].add(name)

    group_ports = defaultdict(set)
    for name, node in port_nodes:
        group_ports[union.find(node)].add(name)

    group_entries = defaultdict(set)
    for key, node in entry_nodes:
        group_entries[union.find(node)].add(key)

    group_pins = defaultdict(list)
    for pin_index, pin in enumerate(pins):
        group_pins[union.find(("pin", pin_index))].append(pin)
    for group in list(group_entries) + list(group_ports):    # wiring between entries and ports alone still joins sheets
        group_pins.setdefault(group, [])

    nets = {}
    aliases = {}
    single_pin = []
    groups = []
    port_nets_seen = []
    name_collisions = []
    for group, members in group_pins.items():
        names = group_names.get(group, set())
        ports_here = group_ports.get(group, set())
        groups.append({
            "pins": sorted(f"{pin['designator']}.{pin['number']}" for pin in members),
            "power": sorted(name for name in names if name in power_names),
            "labels": sorted(name for name in names if name not in power_names),
            "ports": sorted(ports_here),
            "entries": sorted(group_entries.get(group, set())),
        })
        if not members:
            continue
        if ports_here:
            port_nets_seen.append((sorted(ports_here), sorted(names)))
        if not names and ports_here:
            net_name = sorted(ports_here)[0]
            if net_name in nets:
                name_collisions.append(net_name)
            nets.setdefault(net_name, []).extend((pin["designator"], pin["number"], pin["name"]) for pin in members)
            continue
        if names:
            power = sorted(name for name in names if name in power_names)
            ordered = power + sorted(name for name in names if name not in power_names)
            net_name = ordered[0]
            if len(ordered) > 1:
                aliases[net_name] = ordered[1:]
        else:
            ordered_members = sorted(
                members, key=lambda pin: (pin["designator"], pin["number"])
            )
            if len(members) == 1:
                single_pin.append(members[0])
                continue
            net_name = f"Net{ordered_members[0]['designator']}_{ordered_members[0]['number']}"
        if net_name in nets and names:
            name_collisions.append(net_name)
        nets.setdefault(net_name, []).extend(
            (pin["designator"], pin["number"], pin["name"]) for pin in members
        )

    named_without_pins = sorted(
        name
        for name, nodes in name_nodes.items()
        if union.find(nodes[0]) not in group_pins
    )

    pin_net = {}
    for net_name, members in nets.items():
        for designator, number, _ in members:
            pin_net[(designator, number)] = net_name

    return {
        "nets": nets,
        "groups": groups,
        "aliases": aliases,
        "pin_net": pin_net,
        "unconnected_pins": single_pin,
        "floating_labels": floating_labels,
        "floating_ports": floating_ports,
        "floating_sheet_ports": floating_sheet_ports,
        "sheet_port_nets": port_nets_seen,
        "name_collisions": name_collisions,
        "names_without_pins": named_without_pins,
        "no_erc": sheet["no_erc"],
        "unresolved": sheet["unresolved"],
        "sheet": sheet,
    }


build_netlist = sheet_netlist    # the name the first design runs used


def _natural(text: str) -> list:
    return [int(part) if part.isdigit() else part for part in re.split(r"(\d+)", text)]


SCOPES = {0: "automatic", 1: "flat", 2: "hierarchical", 3: "strict", 4: "global"}


def project_sheets(project_path) -> List[Path]:
    """The schematic sheets a project file names."""
    from .prjpcb import read_prjpcb

    return [Path(document["absolute_path"]) for document in read_prjpcb(project_path).get("documents", []) if document["kind"] == "schematic"]


def project_scope(project_path) -> str:
    """The net identifier scope of a project (Project Options > Options): automatic unless the project says otherwise."""
    from .prjpcb import read_prjpcb

    value = read_prjpcb(project_path).get("netlist_options", {}).get("HierarchyMode", "0")
    return SCOPES.get(int(value) if str(value).strip().isdigit() else 0, "automatic")


def project_netlist(project_path) -> Dict[str, object]:
    """The nets of all sheets of a project (.PrjPcb) joined: ``{"nets": {name: [pins]}, "sheets": [...], "notes": [...]}``."""
    return join_sheets(project_sheets(project_path), scope=project_scope(project_path))


def _sheet_key(name: str) -> str:
    """A sheet as a sheet symbol names it and as its file is called: without folder and without .SchDoc."""
    name = str(name).replace("\\", "/").rsplit("/", 1)[-1].lower()
    return name[: -len(".schdoc")] if name.endswith(".schdoc") else name


def join_sheets(sheets: Iterable, scope: str = "automatic") -> Dict[str, object]:
    """Join the nets of several saved sheets.

    ``scope`` is the net identifier scope of the project. ``hierarchical``: a sheet entry is the port of that name
    on the sheet its symbol names, power ports of one name are one net everywhere, net labels stay on their sheet.
    ``strict``: the same with power ports local to their sheet. ``flat``: ports of one name are one net, net labels
    stay local. ``global``: ports and net labels of one name are one net. ``automatic`` is Altium's choice from the
    contents: hierarchical when a sheet symbol has entries, else flat when there are ports, else global.
    """
    if scope not in SCOPES.values():
        raise ValueError(f"unknown scope {scope!r}: one of {', '.join(SCOPES.values())}")
    groups: List[dict] = []
    notes: List[str] = []
    not_resolved: Dict[str, List[str]] = defaultdict(list)
    read = []
    for sheet in sheets:
        sheet = Path(sheet)
        if not sheet.exists():
            notes.append(f"sheet not found: {sheet.name}")
            continue
        result = sheet_netlist(sheet)
        read.append(sheet.name)
        for label in result["floating_labels"]:
            notes.append(f"{sheet.name}: net label {label['text']} touches nothing")
        for port in result["floating_ports"]:
            notes.append(f"{sheet.name}: power port {port['text']} touches nothing")
        for what, count in sorted(result["unresolved"].items()):
            not_resolved[what].append(sheet.name)
        for group in result["groups"]:
            groups.append({**group, "sheet": sheet.name})
    for what, names in sorted(not_resolved.items()):
        notes.append(f"NOT RESOLVED: {what} on {', '.join(names[:6])}{' ...' if len(names) > 6 else ''}; nets that pass through them are incomplete here")
    joined = join_groups(groups, scope, notes)
    joined["sheets"] = read
    return joined


def join_groups(groups: List[dict], scope: str = "automatic", notes: Optional[List[str]] = None) -> Dict[str, object]:
    """Join the nets of several sheets given as groups: ``{"sheet", "pins", "power", "labels", "ports", "entries"}``,
    one for every piece of wiring, with the names that touch it by kind. ``entries`` are ``(sheet file, name)``
    pairs of the sheet entries on it. Saved sheets (``join_sheets``) and planned sheets are joined by this one rule.
    """
    if scope not in SCOPES.values():
        raise ValueError(f"unknown scope {scope!r}: one of {', '.join(SCOPES.values())}")
    notes = notes if notes is not None else []
    parent: Dict[int, int] = {}

    def find(item: int) -> int:
        parent.setdefault(item, item)
        while parent[item] != item:
            parent[item] = parent[parent[item]]
            item = parent[item]
        return item

    def join(first: int, second: int) -> None:
        parent[find(first)] = find(second)

    for index in range(len(groups)):
        find(index)
    if scope == "automatic":
        if any(group["entries"] for group in groups):
            scope = "hierarchical"
        elif any(group["ports"] for group in groups):
            scope = "flat"
        else:
            scope = "global"
    hierarchy = scope in ("hierarchical", "strict")
    power: Dict[tuple, int] = {}
    ports: Dict[tuple, int] = {}
    labels: Dict[str, int] = {}
    for index, group in enumerate(groups):
        for name in group["power"]:
            key = (_sheet_key(group["sheet"]), name) if scope == "strict" else ("", name)
            if key in power:
                join(index, power[key])
            else:
                power[key] = index
        for name in group["ports"]:
            key = (_sheet_key(group["sheet"]), name) if hierarchy else ("", name)
            if key in ports:
                join(index, ports[key])
            else:
                ports[key] = index
        if scope == "global":
            for name in group["labels"]:
                if name in labels:
                    join(index, labels[name])
                else:
                    labels[name] = index
    if hierarchy:
        used = set()
        for index, group in enumerate(groups):
            for file_name, name in group["entries"]:
                key = (_sheet_key(file_name), name)
                if key in ports:
                    join(index, ports[key])
                    used.add(key)
                else:
                    notes.append(f"{group['sheet']}: sheet entry {name} of {file_name} has no port of that name on that sheet")
        for (sheet_name, name), _index in sorted(ports.items()):
            if (sheet_name, name) not in used:
                notes.append(f"{sheet_name}: port {name} has no sheet entry above it")
    merged: Dict[int, dict] = {}
    for index, group in enumerate(groups):
        entry = merged.setdefault(find(index), {"pins": set(), "power": set(), "ports": set(), "labels": set(), "entries": set()})
        entry["pins"].update(group["pins"])
        for kind in ("power", "ports", "labels"):
            entry[kind].update(group[kind])
        entry["entries"].update(name for _file_name, name in group["entries"])
    nets: Dict[str, List[str]] = {}
    aliases: Dict[str, List[str]] = {}
    for entry in merged.values():
        pins = sorted(entry["pins"], key=_natural)
        if len(pins) < 2:
            continue
        if entry["power"]:
            name = sorted(entry["power"])[0]
        elif entry["ports"]:
            name = sorted(entry["ports"])[0]
        elif entry["labels"]:
            name = sorted(entry["labels"])[0]
        else:
            designator, _separator, pin = pins[0].partition(".")
            name = f"Net{designator}_{pin}"
        if name in nets:
            notes.append(f"two separate nets are both called {name}: {pins[:3]} and {nets[name][:3]}")
            name = f"{name} ({pins[0]})"
        nets[name] = pins
        others = sorted((entry["power"] | entry["ports"] | entry["labels"] | entry["entries"]) - {name})
        if others:
            aliases[name] = others
    return {"nets": nets, "aliases": aliases, "scope": scope, "hierarchy": hierarchy, "notes": notes}


def board_netlist(board) -> Dict[str, List[str]]:
    """The nets of a board read with ``pcbgeom.read_board``: {net: ["R1.1", ...]}; pads of parts only."""
    nets: Dict[str, Set[str]] = defaultdict(set)
    for pad in board.pads:
        if pad.net and pad.owner:
            nets[pad.net].add(f"{pad.owner}.{pad.name}")
    return {net: sorted(pins, key=_natural) for net, pins in nets.items()}


def _pin_sets(nets: Dict[str, Iterable]) -> Dict[str, Set[str]]:
    result = {}
    for name, pins in nets.items():
        result[name] = {pin if isinstance(pin, str) else f"{pin[0]}.{pin[1]}" for pin in pins}
    return result


def differences(first: Dict[str, Iterable], second: Dict[str, Iterable], names: bool = True,
                aliases: Optional[Dict[str, Iterable]] = None) -> List[dict]:
    """Where two net lists differ, as records: ``{"kind", "first": [net names], "second": [net names], ...}``.

    Nets are related by the pins they share. Kinds: ``pins`` (one net on each side, other members), ``split`` (one
    net of the first is several of the second), ``merged`` (several of the first are one of the second),
    ``mixed``, ``missing`` (a net of the first whose pins have no net in the second), ``extra`` (the reverse) and
    ``name`` (the same pins under another name; not reported when one name is a generated Net<part>_<pin>, nor
    when the other name is one of ``aliases[name]``: a net drawn with two names has one of them on the board).
    A net of one pin is no net: a pin that is alone on both sides is not a difference.
    """
    one, two = _pin_sets(first), _pin_sets(second)
    also = {name: set(others) for name, others in (aliases or {}).items()}
    one_of_pin = {pin: name for name, pins in one.items() for pin in pins}
    two_of_pin = {pin: name for name, pins in two.items() for pin in pins}
    parent: Dict[tuple, tuple] = {}

    def find(node: tuple) -> tuple:
        parent.setdefault(node, node)
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    for name in one:
        find((1, name))
    for name in two:
        find((2, name))
    for pin, name in one_of_pin.items():
        if pin in two_of_pin:
            parent[find((1, name))] = find((2, two_of_pin[pin]))
    related: Dict[tuple, Dict[int, List[str]]] = {}
    for node in list(parent):
        related.setdefault(find(node), {1: [], 2: []})[node[0]].append(node[1])

    found: List[dict] = []
    for sides in related.values():
        left = sorted(sides[1], key=_natural)
        right = sorted(sides[2], key=_natural)
        left_pins = set().union(*(one[name] for name in left)) if left else set()
        right_pins = set().union(*(two[name] for name in right)) if right else set()
        real_left = [name for name in left if len(one[name]) > 1]
        real_right = [name for name in right if len(two[name]) > 1]
        if not real_left and not real_right:
            continue
        record = {"first": left, "second": right, "only_first": sorted(left_pins - right_pins, key=_natural), "only_second": sorted(right_pins - left_pins, key=_natural)}
        if len(left) == 1 and len(right) == 1:
            if left_pins == right_pins:
                generated = left[0].startswith("Net") or right[0].startswith("Net")
                known = right[0] in also.get(left[0], ()) or left[0] in also.get(right[0], ())
                if names and left[0] != right[0] and not generated and not known:
                    found.append({**record, "kind": "name"})
                continue
            found.append({**record, "kind": "pins"})
        elif not right:
            found.append({**record, "kind": "missing", "pins": sorted(left_pins, key=_natural)})
        elif not left:
            found.append({**record, "kind": "extra", "pins": sorted(right_pins, key=_natural)})
        elif len(left) == 1:
            found.append({**record, "kind": "split", "parts": {name: sorted(two[name], key=_natural) for name in right}})
        elif len(right) == 1:
            found.append({**record, "kind": "merged", "parts": {name: sorted(one[name], key=_natural) for name in left}})
        else:
            # every net of the first has a counterpart: the net of the second it shares most pins with; a pin
            # that is on another one has moved
            moved = []
            for name in left:
                shared = defaultdict(int)
                for pin in one[name]:
                    if pin in two_of_pin:
                        shared[two_of_pin[pin]] += 1
                if not shared:
                    continue
                counterpart = max(sorted(shared), key=lambda other: shared[other])
                moved += [(pin, name, two_of_pin[pin]) for pin in sorted(one[name], key=_natural) if pin in two_of_pin and two_of_pin[pin] != counterpart]
            found.append({**record, "kind": "mixed", "moved": moved})
    order = {"missing": 0, "extra": 1, "merged": 2, "split": 3, "mixed": 4, "pins": 5, "name": 6}
    found.sort(key=lambda record: (order[record["kind"]], _natural((record["first"] or record["second"])[0])))
    return found


def _some(items: List[str], limit: int = 8) -> str:
    return ", ".join(items[:limit]) + (f" and {len(items) - limit} more" if len(items) > limit else "")


def describe(record: dict, first_name: str = "first", second_name: str = "second") -> str:
    """One difference of ``differences`` as a sentence."""
    kind = record["kind"]
    left, right = record["first"], record["second"]
    if kind == "name":
        return f"net {left[0]} of {first_name} is called {right[0]} in {second_name}"
    if kind == "missing":
        return f"net {left[0]} of {first_name} ({_some(record['pins'])}) has no net in {second_name}"
    if kind == "extra":
        return f"net {right[0]} of {second_name} ({_some(record['pins'])}) has no net in {first_name}"
    tail = ""
    if record["only_first"]:
        tail += f"; only in {first_name}: {_some(record['only_first'])}"
    if record["only_second"]:
        tail += f"; only in {second_name}: {_some(record['only_second'])}"
    if kind == "pins":
        names = left[0] if left[0] == right[0] else f"{left[0]} ({first_name}) / {right[0]} ({second_name})"
        return f"net {names} has other pins" + tail
    if kind == "split":
        parts = "; ".join(f"{name}: {_some(pins, 5)}" for name, pins in record["parts"].items())
        return f"net {left[0]} of {first_name} is {len(right)} nets in {second_name} ({parts})" + tail
    if kind == "merged":
        parts = "; ".join(f"{name}: {_some(pins, 5)}" for name, pins in record["parts"].items())
        return f"nets {_some(left)} of {first_name} are one net {right[0]} in {second_name} ({parts})" + tail
    moved = "; ".join(f"{pin} is on {first_net} in {first_name} and on {second_net} in {second_name}" for pin, first_net, second_net in record.get("moved", [])[:8])
    return f"nets {_some(left)} share their pins differently in {first_name} and in {second_name}" + (f": {moved}" if moved else "") + tail


def compare(first: Dict[str, Iterable], second: Dict[str, Iterable], first_name: str = "first", second_name: str = "second",
            names: bool = True, aliases: Optional[Dict[str, Iterable]] = None) -> List[str]:
    """Where two net lists differ, as sentences (see ``differences``); an empty list when they are the same."""
    return [describe(record, first_name, second_name) for record in differences(first, second, names=names, aliases=aliases)]


# ------------------------------------------------------------------ parts and sources

GRAPHICAL_KIND = 2    # a component of this kind is a drawing on the sheet: never on the board


def sheet_parts(sheets: Iterable) -> Dict[str, dict]:
    """The components of saved sheets: {designator: {"footprint", "comment", "sheet", "kind"}}; graphical ones left out."""
    parts: Dict[str, dict] = {}
    for sheet in sheets:
        sheet = Path(sheet)
        if not sheet.exists():
            continue
        for component in schdoc_module.read_schdoc(sheet)["components"]:
            designator = component["designator"]
            if not designator or component["kind"] == GRAPHICAL_KIND:
                continue
            entry = parts.setdefault(designator, {"footprint": component["footprint"], "comment": component["comment_text"], "sheet": sheet.name, "kind": component["kind"], "count": 0})
            entry["count"] += 1 if component["part"] <= 1 else 0
    return parts


def board_parts(board) -> Dict[str, dict]:
    """The components of a board read with ``pcbgeom.read_board``: {designator: {"footprint", "pads"}}."""
    return {component.designator: {"footprint": component.footprint, "pads": len(component.pads)} for component in board.components if component.designator}


def compare_parts(sheets: Dict[str, dict], board: Dict[str, dict], first_name: str = "the sheets", second_name: str = "the board") -> Dict[str, List[str]]:
    """Parts that are on one side only, footprints that differ, designators used twice.

    A part that is only on the board and has no pad with a net is a note (fiducial, logo, mounting hole).
    """
    problems: List[str] = []
    notes: List[str] = []
    for designator in sorted(sheets, key=_natural):
        part = sheets[designator]
        if part.get("count", 1) > 1:
            problems.append(f"{designator} is used {part['count']} times in {first_name}")
        if not part["footprint"]:
            where = "" if designator in board else f" and is not on {second_name}"
            problems.append(f"{designator} has no footprint in {first_name}{where}")
        elif designator not in board:
            problems.append(f"{designator} ({part['footprint']}) of {first_name} is not on {second_name}")
        elif board[designator]["footprint"] and part["footprint"].lower() != board[designator]["footprint"].lower():
            problems.append(f"{designator}: footprint {part['footprint']} in {first_name}, {board[designator]['footprint']} on {second_name}")
    only_board = sorted((designator for designator in board if designator not in sheets), key=_natural)
    if only_board:
        notes.append(f"only on {second_name} ({len(only_board)}): {', '.join(only_board[:20])}" + (" ..." if len(only_board) > 20 else ""))
    return {"problems": problems, "notes": notes}


def load(source) -> Dict[str, object]:
    """A net list from any source: a project (.PrjPcb: its sheets joined), one sheet (.SchDoc), a board (.PcbDoc) or
    a JSON file holding ``{net: [pins]}`` or ``{"nets": {...}}``. Returns ``{"kind", "name", "nets", "parts", "notes"}``;
    ``parts`` is None where the source names none."""
    source = Path(source)
    suffix = source.suffix.lower()
    if not source.is_file():
        raise FileNotFoundError(f"not found: {source}")
    if suffix == ".prjpcb":
        sheets = project_sheets(source)
        joined = join_sheets(sheets, scope=project_scope(source))
        return {"kind": "sheets", "name": f"the sheets of {source.stem}", "nets": joined["nets"], "parts": sheet_parts(sheets), "notes": joined["notes"], "scope": joined["scope"], "aliases": joined["aliases"]}
    if suffix == ".schdoc":
        joined = join_sheets([source])
        return {"kind": "sheets", "name": f"sheet {source.stem}", "nets": joined["nets"], "parts": sheet_parts([source]), "notes": joined["notes"], "scope": joined["scope"], "aliases": joined["aliases"]}
    if suffix == ".pcbdoc":
        from .pcbgeom import read_board

        board = read_board(source)
        return {"kind": "board", "name": f"board {source.stem}", "nets": board_netlist(board), "parts": board_parts(board), "notes": list(board.warnings)}
    if suffix == ".json":
        import json

        data = json.loads(source.read_text(encoding="utf-8"))
        nets = data.get("nets", data) if isinstance(data, dict) else None
        if not isinstance(nets, dict) or not all(isinstance(pins, list) for pins in nets.values()):
            raise ValueError(f"{source.name}: expected {{net: [pins]}} or {{\"nets\": {{net: [pins]}}}}")
        nets = {name: sorted(_pin_sets({name: pins})[name], key=_natural) for name, pins in nets.items()}
        parts = data.get("parts") if isinstance(data.get("parts"), dict) else None
        aliases = data.get("aliases") if isinstance(data.get("aliases"), dict) else {}
        return {"kind": "list", "name": f"list {source.stem}", "nets": nets, "parts": parts, "notes": [], "aliases": aliases}
    raise ValueError(f"cannot read a net list from {source.name}: expected .PrjPcb, .SchDoc, .PcbDoc or .json")


def project_board(project_path) -> Optional[Path]:
    """The board of a project file, when it names exactly one that exists."""
    from .prjpcb import read_prjpcb

    boards = [Path(document["absolute_path"]) for document in read_prjpcb(project_path).get("documents", []) if document["kind"] == "pcb" and document["exists"]]
    return boards[0] if len(boards) == 1 else None


def compare_sources(first, second=None, names: bool = True) -> Dict[str, object]:
    """Compare two sources of ``load``; with a project alone, its sheets against its board.

    Nets, pins, parts and footprints are compared. Parameters, classes and rooms are not: those are Altium's
    comparison (Design > Import Changes), which stays the last word before a release.
    """
    first_path = Path(first)
    if second is None:
        if first_path.suffix.lower() != ".prjpcb":
            raise ValueError("give two sources, or a project file alone to compare its sheets with its board")
        second = project_board(first_path)
        if second is None:
            raise ValueError(f"{first_path.name} does not name exactly one existing board: give the board as the second source")
    one, two = load(first_path), load(second)
    aliases = {**two.get("aliases", {}), **one.get("aliases", {})}
    problems = compare(one["nets"], two["nets"], one["name"], two["name"], names=names, aliases=aliases)
    notes = [f"{one['name']}: {note}" for note in one["notes"]] + [f"{two['name']}: {note}" for note in two["notes"]]
    if one["parts"] is not None and two["parts"] is not None:
        sheets_first = one["kind"] != "board" or two["kind"] == "board"
        upper, lower = (one, two) if sheets_first else (two, one)
        parts = compare_parts(upper["parts"], lower["parts"], upper["name"], lower["name"])
        problems = parts["problems"] + problems
        notes += parts["notes"]
    return {
        "first": {"name": one["name"], "source": str(first_path), "nets": len([1 for pins in one["nets"].values() if len(pins) > 1]), "parts": None if one["parts"] is None else len(one["parts"])},
        "second": {"name": two["name"], "source": str(second), "nets": len([1 for pins in two["nets"].values() if len(pins) > 1]), "parts": None if two["parts"] is None else len(two["parts"])},
        "problems": problems,
        "notes": notes,
    }


def render_comparison(report: Dict[str, object]) -> str:
    lines = []
    for side in ("first", "second"):
        entry = report[side]
        parts = "" if entry["parts"] is None else f", {entry['parts']} parts"
        lines.append(f"{entry['name']}: {entry['nets']} nets{parts}")
    if report["problems"]:
        lines.append(f"{len(report['problems'])} difference(s):")
        lines += [f"  - {problem}" for problem in report["problems"]]
    else:
        lines.append("no difference in nets, pins, parts and footprints")
    for note in report["notes"]:
        lines.append(f"  note: {note}")
    lines.append("(parameters, classes and rooms are compared by Altium only: Design > Import Changes)")
    return "\n".join(lines) + "\n"
