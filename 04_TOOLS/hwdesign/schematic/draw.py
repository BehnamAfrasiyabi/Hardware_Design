"""Draw a planned sheet (``plan.Plan``) in Altium through the eda-agent bridge, and check what was drawn.

The plan is turned into the requests of the bridge (``sheet_requests``), sent in the order that has proved safe,
and the saved sheet is read back from the file and compared with the plan twice: after the parts (every part, its
database row, its footprint, where each pin ends) and after the wiring (the net list of the sheet against the
plan's). Nothing is taken on trust from a reply of the bridge.

Order of one sheet: parts from the database library and library symbols; mirrored parts; save; ``check_parts``;
wires, cut wherever a pin end or another wire end lies inside them; power ports; net labels; sheet ports; No-ERC
marks; save; ``check_netlist``. The top sheet gets its sheet symbols and their entries before its wires.

``call(tool, arguments, timeout)`` sends one request and returns its reply or raises; ``save(path)`` saves the
sheet and returns when the file is written; ``activate(path)`` brings the sheet to the front. With
``hwdesign.live.AltiumLink`` these are a few lines; a test passes its own. The empty sheet on the engineer's
template, and the frames, titles and notes of the blocks (``hwd frames write``), are steps before and after this one.
"""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Dict, List, Optional

from ..altium import netlist as netlist_module
from ..altium import schdoc as schdoc_module
from .plan import Plan, on_segment, port_width

ROWS_PER_REQUEST = 40
WIRES_PER_REQUEST = 150


class DrawError(RuntimeError):
    pass


def split_segments(plan: Plan) -> List[tuple]:
    """The wire segments of a plan, cut wherever a pin end, a wire end or a named point lies inside them:
    Altium joins a wire to what touches its ends, so every such point must be an end."""
    segments = plan.segments()
    points = set(plan.pin_points().values())
    for first, second in segments:
        points.add(first)
        points.add(second)
    for _net, point, _style, _orientation in plan.power:
        points.add(point)
    for _name, point, _io, _side in plan.ios:
        points.add(point)
    pieces = []
    for first, second in segments:
        inside = [point for point in points if on_segment(point, (first, second)) and point not in (first, second)]
        ordered = sorted([first, second] + inside, key=lambda point: (point[0], point[1]))
        for start, end in zip(ordered, ordered[1:]):
            if start != end:
                pieces.append((start, end))
    return sorted(set(pieces))


def _sheet_file(name: str) -> str:
    return name if name.lower().endswith(".schdoc") else name + ".SchDoc"


def sheet_requests(plan: Plan, sheet_path, dblib_path: str = "") -> Dict[str, list]:
    """Everything of a planned sheet as the items of the bridge's tools, by tool.

    ``rows`` (sch_place_dblib_rows), ``symbols`` (sch_place_components), ``mirrored`` (sch_mirror_component),
    ``sheet_symbols`` and ``sheet_entries`` (sch_place_sheet_symbol, sch_place_sheet_entry), ``wires``
    (sch_place_wires), ``power_ports``, ``labels``, ``ports``, ``no_erc``.
    """
    rows, symbols = [], []
    for designator, part in plan.parts.items():
        if part.table:
            rows.append({"key": part.key, "table": part.table, "x": part.x, "y": part.y, "rotation": part.rotation, "designator": designator})
        else:
            symbols.append({"lib_reference": part.lib_ref, "library_path": part.library_path, "x": part.x, "y": part.y, "rotation": part.rotation,
                            "designator": designator, "footprint": part.footprint})
    ports = []
    for name, point, io_type, side in plan.ios:
        width = port_width(name)
        # the arrow shows the direction of the signal as it leaves or enters the sheet
        if io_type == "bidirectional":
            style = "left_right"
        elif (io_type == "output") == (side == "right"):
            style = "right"
        else:
            style = "left"
        ports.append({"name": name, "x": point[0] if side == "right" else point[0] - width, "y": point[1], "style": style, "io_type": io_type, "width": width})
    sheet_symbols, sheet_entries = [], []
    for name, data in getattr(plan, "sheet_symbols", {}).items():
        x1, y1, x2, y2 = data["box"]
        sheet_symbols.append({"x1": x1, "y1": y1, "x2": x2, "y2": y2, "sheet_file_name": _sheet_file(data["file"]), "sheet_name": name})
        for entry in data["entries"]:
            sheet_entries.append({"sheet_name": name, "entry_name": entry["name"], "io_type": entry["io"], "side": entry["side"],
                                  "distance_from_top": entry["distance"]})
    return {
        "sheet_path": str(sheet_path),
        "dblib_path": dblib_path,
        "rows": rows,
        "symbols": symbols,
        "mirrored": [designator for designator, part in plan.parts.items() if part.mirrored],
        "sheet_symbols": sheet_symbols,
        "sheet_entries": sheet_entries,
        "wires": [{"x1": first[0], "y1": first[1], "x2": second[0], "y2": second[1]} for first, second in split_segments(plan)],
        "power_ports": [{"text": net, "x": point[0], "y": point[1], "style": style, "orientation": orientation} for net, point, style, orientation in plan.power],
        "labels": [{"text": net, "x": point[0], "y": point[1], "orientation": orientation} for net, point, orientation in plan.labels],
        "ports": ports,
        "no_erc": [{"x": point[0], "y": point[1]} for point in plan.no_erc],
    }


def place_parts(requests: Dict[str, list], call: Callable) -> dict:
    """Place the parts of a sheet; raises when the bridge refuses one or does not link it to its database row."""
    report = {"rows": len(requests["rows"]), "symbols": len(requests["symbols"]), "mirrored": list(requests["mirrored"])}
    refused = []
    for start in range(0, len(requests["rows"]), ROWS_PER_REQUEST):
        batch = requests["rows"][start : start + ROWS_PER_REQUEST]
        reply = call("sch_place_dblib_rows", {"rows": batch, "library_path": requests["dblib_path"], "sheet_path": requests["sheet_path"]}, 400) or {}
        for row in reply.get("rows", []):
            if not row.get("placed") or not row.get("database_linked"):
                refused.append({key: row.get(key) for key in ("key", "designator", "placed", "database_linked", "reason")})
    if refused:
        raise DrawError(f"{len(refused)} database row(s) not placed or not linked: {refused[:5]}")
    if requests["symbols"]:
        reply = call("sch_place_components", {"placements": requests["symbols"], "document_path": requests["sheet_path"], "allow_manual_layout": True, "tidy": True}, 300) or {}
        if reply.get("failed"):
            raise DrawError(f"library symbols not placed: {reply.get('failed')}")
    for designator in requests["mirrored"]:
        reply = call("sch_mirror_component", {"designator": designator, "mirrored": True, "doc_path": requests["sheet_path"]}, 120) or {}
        if not reply.get("mirrored"):
            raise DrawError(f"{designator} was not mirrored: {reply}")
    return report


def place_connections(requests: Dict[str, list], call: Callable) -> dict:
    """Sheet symbols and entries, wires, power ports, net labels, sheet ports and No-ERC marks, on the sheet in front."""
    report: Dict[str, int] = {}
    if requests["sheet_symbols"]:
        call("sch_place_sheet_symbol", {"items": requests["sheet_symbols"]}, 300)
        report["sheet_symbols"] = len(requests["sheet_symbols"])
        for start in range(0, len(requests["sheet_entries"]), ROWS_PER_REQUEST):
            call("sch_place_sheet_entry", {"items": requests["sheet_entries"][start : start + ROWS_PER_REQUEST]}, 300)
        report["sheet_entries"] = len(requests["sheet_entries"])
    placed = 0
    for start in range(0, len(requests["wires"]), WIRES_PER_REQUEST):
        reply = call("sch_place_wires", {"wires": requests["wires"][start : start + WIRES_PER_REQUEST]}, 300) or {}
        if reply.get("failed"):
            raise DrawError(f"wires not placed: {reply.get('failed')}")
        placed += reply.get("placed", 0)
    report["wires"] = placed
    for key, tool in (("power_ports", "sch_place_power_port"), ("labels", "sch_place_net_label"), ("ports", "sch_place_port"), ("no_erc", "sch_place_no_erc")):
        if requests[key]:
            call(tool, {"items": requests[key]}, 300)
            report[key] = len(requests[key])
    return report


def check_parts(plan: Plan, sheet_path) -> List[str]:
    """The saved sheet against the plan: every part, its database row, its footprint, and where each pin ends."""
    problems = []
    saved = {component["designator"]: component for component in schdoc_module.read_schdoc(sheet_path)["components"]}
    for designator, part in plan.parts.items():
        component = saved.get(designator)
        if component is None:
            problems.append(f"{designator} is not on the sheet")
            continue
        if part.table:
            if component.get("design_item_id") != part.key:
                problems.append(f"{designator}: row {component.get('design_item_id')!r}, planned {part.key!r}")
            if (component.get("db_table") or "") != part.table:
                problems.append(f"{designator}: table {component.get('db_table')!r}, planned {part.table!r}")
        if part.footprint and component.get("footprint") != part.footprint:
            problems.append(f"{designator}: footprint {component.get('footprint')!r}, planned {part.footprint!r}")
    for designator in saved:
        if designator not in plan.parts:
            problems.append(f"{designator} is on the sheet and not in the plan")
    drawn: Dict[str, list] = {}
    for pin in netlist_module.read_sheet(sheet_path)["pins"]:
        drawn.setdefault(f"{pin['designator']}.{pin['number']}", []).append(tuple(int(round(value)) for value in pin["point"]))
    symbols = getattr(plan, "sheet_symbols", {})
    for reference, point in plan.pin_points().items():
        name = reference.split("#")[0]
        if name.partition(".")[0] in symbols:
            continue
        if point not in drawn.get(name, []):
            problems.append(f"pin {reference}: planned {point}, drawn {drawn.get(name)}")
    return problems


def check_netlist(plan: Plan, sheet_path) -> List[str]:
    """The net list of the saved sheet against the plan's: nets by their pins and names, open pins, No-ERC marks,
    names that touch nothing, the ends of the sheet ports."""
    drawn = netlist_module.sheet_netlist(sheet_path)
    planned, _problems = plan.netlist()
    symbols = getattr(plan, "sheet_symbols", {})
    planned = {name: [pin for pin in pins if pin.partition(".")[0] not in symbols] for name, pins in planned.items()}
    planned_nets = {("Net" + name[4:] if name.startswith("Net_") else name): pins for name, pins in planned.items() if pins}
    drawn_nets = {name: [f"{designator}.{pin}" for designator, pin, *_rest in pins] for name, pins in drawn["nets"].items()}
    problems = netlist_module.compare(planned_nets, drawn_nets, "the plan", "the sheet", aliases=drawn.get("aliases", {}))
    planned_single = {pins[0] for name, pins in planned.items() if len(pins) == 1 and name.startswith("Net_")}
    drawn_single = {f"{pin['designator']}.{pin['number']}" for pin in drawn["unconnected_pins"]}
    if planned_single != drawn_single:
        problems.append(f"open pins differ: only planned {sorted(planned_single - drawn_single)}, only drawn {sorted(drawn_single - planned_single)}")
    marks = {tuple(int(round(value)) for value in point) for point in drawn["no_erc"]}
    if marks != set(plan.no_erc):
        problems.append(f"No-ERC marks differ: planned {len(plan.no_erc)}, drawn {len(marks)}")
    for label in drawn.get("floating_labels", []):
        problems.append(f"net label {label['text']} touches nothing")
    for port in drawn.get("floating_ports", []):
        problems.append(f"power port {port['text']} touches nothing")
    for port in drawn.get("floating_sheet_ports", []):
        problems.append(f"sheet port {port['text']} touches nothing")
    for name in drawn.get("name_collisions", []):
        problems.append(f"the name {name} is on two separate nets of the sheet")
    drawn_ports = [(port["text"], tuple(int(round(value)) for value in end)) for port in drawn["sheet"].get("sheet_ports", []) for end in port["ends"]]
    for name, point, _io, _side in plan.ios:
        if (name, point) not in drawn_ports:
            problems.append(f"sheet port {name} has no end on {point}")
    if len(drawn["sheet"].get("sheet_ports", [])) != len(plan.ios):
        problems.append(f"{len(drawn['sheet'].get('sheet_ports', []))} sheet ports drawn, {len(plan.ios)} planned")
    return problems


def draw_sheet(plan: Plan, call: Callable, save: Callable, sheet_path, dblib_path: str = "", activate: Optional[Callable] = None) -> dict:
    """Draw one planned sheet on an empty sheet that is open in Altium; raises ``DrawError`` at the first check that fails.

    The plan itself is checked first: a plan with a problem is not drawn.
    """
    problems = plan.check()
    if problems:
        raise DrawError(f"the plan of {plan.name} has {len(problems)} problem(s): {problems[:5]}")
    sheet_path = Path(sheet_path)
    requests = sheet_requests(plan, sheet_path, dblib_path)
    report = {"sheet": sheet_path.name, "parts": place_parts(requests, call)}
    save(sheet_path)
    problems = check_parts(plan, sheet_path)
    if problems:
        raise DrawError(f"{sheet_path.name}: {len(problems)} part(s) are not as planned: {problems[:8]}")
    if activate is not None:
        activate(sheet_path)
    report["connections"] = place_connections(requests, call)
    save(sheet_path)
    problems = check_netlist(plan, sheet_path)
    if problems:
        raise DrawError(f"{sheet_path.name}: the sheet differs from the plan: {problems[:8]}")
    report["nets"] = len(plan.netlist()[0])
    return report
