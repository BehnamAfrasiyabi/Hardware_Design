"""A small Model Context Protocol server for the design-memory tools.

It speaks JSON-RPC 2.0 over standard input and output, one message per line,
and needs nothing beyond the standard library. Any MCP client (Claude, Codex,
Gemini CLI, Cursor, VS Code) can start it with::

    python 04_TOOLS/hwd.py mcp

Every tool it offers only reads. Decisions about the profile (approve, reject,
set) are not offered here on purpose: they are the engineer's to make and are
recorded with the ``style`` commands. Changes to the component database are
not offered either: a part is added with the ``lib`` commands, which keep a
copy of the workbook and prove what they wrote.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import __version__

SUPPORTED_PROTOCOLS = ("2025-06-18", "2025-03-26", "2024-11-05")
SERVER_INSTRUCTIONS = (
    "Design memory for one hardware engineer's Altium work. Read the approved style profile before "
    "drawing or reviewing; look up circuit patterns before wiring a part that was used before; pick "
    "parts from the engineer's own library with library_find, which lists them in his order of choice "
    "(his preferred part, a part he used before, high stock at LCSC, lower price); when the library "
    "lacks a part, look for it with library_search and library_models and have it added with the "
    "'lib add' command before placing it; run style_check and library_audit on a project after editing "
    "it. Patterns and library rows are records, not verified data: confirm values against datasheets."
)

_TEXT = {"type": "string"}
_PAIRS = {"type": "object", "additionalProperties": {"type": "string"}}


def _schema(properties: Dict[str, dict], required: Optional[List[str]] = None) -> dict:
    return {"type": "object", "properties": properties, "required": required or [], "additionalProperties": False}


TOOLS = [
    {
        "name": "style_profile",
        "description": "The engineer's approved design conventions. Call this before drawing or reviewing a schematic or board.",
        "inputSchema": _schema(
            {
                "category": {**_TEXT, "description": "Only categories containing this text, for example 'Power' or 'PCB'."},
                "status": {**_TEXT, "description": "Comma-separated statuses. Default APPROVED; REJECTED lists what not to do."},
            }
        ),
    },
    {
        "name": "style_pending",
        "description": "Conventions mined from past projects that the engineer has not decided on yet, with their evidence, and the points where past projects disagree.",
        "inputSchema": _schema({}),
    },
    {
        "name": "style_check",
        "description": "Compare an Altium project (.PrjPcb) with the approved profile and list where it departs. Reads the files on disk: save in Altium first.",
        "inputSchema": _schema(
            {
                "project": {**_TEXT, "description": "Full path of the .PrjPcb file."},
                "include_candidates": {"type": "boolean", "description": "Also compare with mined conventions not yet decided."},
            },
            ["project"],
        ),
    },
    {
        "name": "patterns_find",
        "description": "Search how parts were wired in past designs. Search by part number, symbol name or words from the description (for example 'buck', 'RS485', 'TPS5430').",
        "inputSchema": _schema(
            {
                "query": {**_TEXT, "description": "Words that must all match."},
                "kind": {"type": "string", "enum": ["ic", "connector"]},
            },
            ["query"],
        ),
    },
    {
        "name": "patterns_show",
        "description": "Pin-by-pin wiring of a part in past designs: nets, attached passives with values, nearby decoupling. Give pattern ids from patterns_find, or search words.",
        "inputSchema": _schema(
            {
                "targets": {"type": "array", "items": _TEXT, "description": "Pattern ids or search words."},
                "limit": {"type": "integer", "description": "Most patterns to print. Default 4."},
            },
            ["targets"],
        ),
    },
    {
        "name": "sheets_find",
        "description": "Search the function sheets of past designs (power stage, USB bridge, RS-485 port…) by function, part or port. Reusing a proven sheet comes before drawing a new one.",
        "inputSchema": _schema({"query": {**_TEXT, "description": "Words that must all match."}}, ["query"]),
    },
    {
        "name": "sheets_show",
        "description": "Describe sheets found with sheets_find: file, ports, rails, key parts, libraries, and how to reuse the sheet in a new project.",
        "inputSchema": _schema({"ids": {"type": "array", "items": _TEXT, "description": "Sheet ids from sheets_find."}}, ["ids"]),
    },
    {
        "name": "library_find",
        "description": "Search the engineer's component database library (the Altium DbLib). Returns part number, value, package, symbol and footprint references.",
        "inputSchema": _schema(
            {
                "text": {**_TEXT, "description": "Words that must all appear in the row."},
                "table": {**_TEXT, "description": "Table name, for example Resistors or Capacitors."},
                "value": {**_TEXT, "description": "Component value in any spelling: 10k, 4K7, 100nF."},
                "where": {**_PAIRS, "description": "Column equals value, for example {\"Package\": \"0603\"}."},
                "contains": {**_PAIRS, "description": "Column contains text, for example {\"Dielectric\": \"X7R\"}."},
                "limit": {"type": "integer", "description": "Most rows to return. Default 20."},
            }
        ),
    },
    {
        "name": "library_tables",
        "description": "Tables and columns of the indexed component library.",
        "inputSchema": _schema({}),
    },
    {
        "name": "library_models",
        "description": "Find schematic symbols and footprints of the engineer's library by words of their name, with the library file each is in.",
        "inputSchema": _schema(
            {
                "query": {**_TEXT, "description": "Words that must all be in the name, for example 'sot 23'."},
                "kind": {**_TEXT, "description": "'symbol' or 'footprint' to look for one of the two only."},
            },
            ["query"],
        ),
    },
    {
        "name": "library_search",
        "description": (
            "Look for a part on LCSC by part number or keywords. Lists LCSC number, part number, maker, package, stock, "
            "price and JLCPCB assembly class, in the engineer's order of choice, and marks what his database already has. "
            "Asks the suppliers' web services, so it can be slow or fail."
        ),
        "inputSchema": _schema(
            {
                "query": {**_TEXT, "description": "Part number or keywords, for example '100nF 0603 X7R 50V'."},
                "details": {"type": "integer", "description": "How many hits to read stock and price for. Default 8."},
            },
            ["query"],
        ),
    },
    {
        "name": "library_check",
        "description": "Check the component database: part numbers that repeat, symbols and footprints that do not exist, malformed cells.",
        "inputSchema": _schema({}),
    },
    {
        "name": "library_audit",
        "description": (
            "Compare the parts of a design with the component database: which were placed from it, LCSC stock and price "
            "of each, parts LCSC has none of, and the parts cost of one board."
        ),
        "inputSchema": _schema(
            {
                "target": {**_TEXT, "description": "Full path of a .PrjPcb or of one .SchDoc."},
                "min_stock": {"type": "integer", "description": "LCSC stock below this is reported. Default 1000."},
            },
            ["target"],
        ),
    },
    {
        "name": "corpus_list",
        "description": "The past projects the tools have read, with their role (example, reference, excluded).",
        "inputSchema": _schema({}),
    },
    {
        "name": "corpus_project",
        "description": "Sheets, board and power nets of one past project.",
        "inputSchema": _schema({"project": {**_TEXT, "description": "Project id from corpus_list."}}, ["project"]),
    },
    {
        "name": "inspect_file",
        "description": "Summarise one Altium file on disk: .SchDoc, .PcbDoc, .PrjPcb or .DbLib.",
        "inputSchema": _schema({"path": {**_TEXT, "description": "Full path of the file."}}, ["path"]),
    },
    {
        "name": "fabrication_review",
        "description": (
            "Check the fabrication files of a board (the Gerber layers and NC drill files in a folder) for what a "
            "design-rule check does not show: filled shapes or open contours in the outline file, plated holes without "
            "a pad or with a thin annular ring, solder paste over or against a hole, via holes inside or against the "
            "mask opening of a pad. Run it on the files that will be sent, after every export."
        ),
        "inputSchema": _schema(
            {"folder": {**_TEXT, "description": "Folder with the Gerber and NC drill files; its subfolders are searched too."}},
            ["folder"],
        ),
    },
    {
        "name": "board_review",
        "description": (
            "Look at a saved board (.PcbDoc) as a senior reviewer would after the design-rule check: vias in or against "
            "pads, tracks between the pads of a small part, corners and stray segments, parts too close to each other or "
            "to the edge, text on pads, a designator that reads as another part's, a pin name printed at the wrong pin, "
            "missing 3D bodies, heights, copper under screw heads, supply tracks against their current. The limits are "
            "those of the project's design brief. Run it after placement, after routing and after the silkscreen."
        ),
        "inputSchema": _schema(
            {
                "board": {**_TEXT, "description": "Full path of the saved .PcbDoc."},
                "brief": {**_TEXT, "description": "Full path of the project's design brief; its limits are used."},
            },
            ["board"],
        ),
    },
    {
        "name": "netlist_compare",
        "description": (
            "Compare two net lists without Altium, pin by pin: the sheets of a project (.PrjPcb) or one sheet (.SchDoc), "
            "a board (.PcbDoc), or a planned list (.json). With a project alone, its sheets are compared with its board: "
            "parts on one side only, other footprints, nets with other pins, nets split or merged. Run it after a sheet is "
            "drawn (against the planned list) and before and after every transfer to the board. Parameters, classes and "
            "rooms are not compared: Altium's own comparison stays the last word before a release."
        ),
        "inputSchema": _schema(
            {
                "first": {**_TEXT, "description": "Full path of a .PrjPcb, .SchDoc, .PcbDoc or .json."},
                "second": {**_TEXT, "description": "The other source; leave out with a project to use its board."},
            },
            ["first"],
        ),
    },
    {
        "name": "saves_compare",
        "description": (
            "What differs between two saves of a board (.PcbDoc) or of a footprint library (.PcbLib), judged by what the "
            "files hold and not by their bytes: parts with every field of their record, pads, vias, texts, routed copper "
            "(collinear pieces joined), parameters and whether they are the part's own or a variant's, class members, "
            "rules, pours, embedded 3D models; for a library, the height, description and contents of every footprint. "
            "Run it after every edit of a finished board against the dated copy made before the edit: it is the proof "
            "that the edit changed what it was meant to change and nothing else."
        ),
        "inputSchema": _schema(
            {
                "before": {**_TEXT, "description": "Full path of the save before the edit."},
                "after": {**_TEXT, "description": "Full path of the save after it; the same kind of file."},
            },
            ["before", "after"],
        ),
    },
    {
        "name": "footprints_review",
        "description": (
            "Every part of a saved board against the footprint of its library (.PcbLib files of a folder): pads, lines, "
            "arcs, fills, regions, the height and whether there is a 3D body. Names the parts an update from the library "
            "would change, and the parts whose board-side edits such an update would undo."
        ),
        "inputSchema": _schema(
            {
                "board": {**_TEXT, "description": "Full path of the saved .PcbDoc."},
                "libraries": {**_TEXT, "description": "Full path of the folder that holds the .PcbLib files."},
                "part": {**_TEXT, "description": "Designator: review this part only."},
            },
            ["board", "libraries"],
        ),
    },
    {
        "name": "netlist_show",
        "description": "The nets of a project's sheets, of one sheet, of a board or of a planned list; or the net of every pin of one part.",
        "inputSchema": _schema(
            {
                "source": {**_TEXT, "description": "Full path of a .PrjPcb, .SchDoc, .PcbDoc or .json."},
                "part": {**_TEXT, "description": "Designator: list the net of each of its pins instead of all nets."},
            },
            ["source"],
        ),
    },
    {
        "name": "brief_check",
        "description": (
            "List the decisions of a project's design brief that are still open or only proposed. A design starts "
            "when this list is empty: every decision is agreed, left to the designer, or not applicable."
        ),
        "inputSchema": _schema(
            {
                "brief": {**_TEXT, "description": "Full path of the design brief (JSON)."},
                "stage": {**_TEXT, "description": "'schematic' or 'pcb' (default: pcb, which is everything)."},
            },
            ["brief"],
        ),
    },
    {
        "name": "design_run_status",
        "description": "Where a design run stands: the gates passed with their evidence, the next gate and how it is shown, the time each stage took.",
        "inputSchema": _schema({"state": {**_TEXT, "description": "Full path of the run's state file (JSON)."}}, ["state"]),
    },
]


_FINDINGS_ARE_RESULTS = ("library_models", "library_check", "library_audit")


def _command_line(name: str, arguments: Dict[str, Any]) -> List[str]:
    """Translate a tool call into the equivalent command line."""
    if name == "style_profile":
        line = ["style", "show"]
        if arguments.get("status"):
            line += ["--status", str(arguments["status"])]
        if arguments.get("category"):
            line += ["--category", str(arguments["category"])]
        return line
    if name == "style_pending":
        return ["style", "pending"]
    if name == "style_check":
        line = ["check", str(arguments["project"])]
        if arguments.get("include_candidates"):
            line.append("--include-candidates")
        return line
    if name == "patterns_find":
        line = ["patterns", "find"] + str(arguments["query"]).split()
        if arguments.get("kind"):
            line += ["--kind", str(arguments["kind"])]
        return line
    if name == "patterns_show":
        targets = arguments["targets"]
        if isinstance(targets, str):
            targets = [targets]
        line = ["patterns", "show"] + [str(target) for target in targets]
        if arguments.get("limit"):
            line += ["--limit", str(int(arguments["limit"]))]
        return line
    if name == "sheets_find":
        return ["sheets", "find"] + str(arguments["query"]).split()
    if name == "sheets_show":
        identifiers = arguments["ids"]
        if isinstance(identifiers, str):
            identifiers = [identifiers]
        return ["sheets", "show"] + [str(identifier) for identifier in identifiers]
    if name == "library_find":
        line = ["lib", "find"] + str(arguments.get("text") or "").split()
        if arguments.get("table"):
            line += ["--table", str(arguments["table"])]
        if arguments.get("value"):
            line += ["--value", str(arguments["value"])]
        for column, value in (arguments.get("where") or {}).items():
            line += ["--where", f"{column}={value}"]
        for column, value in (arguments.get("contains") or {}).items():
            line += ["--contains", f"{column}={value}"]
        if arguments.get("limit"):
            line += ["--limit", str(int(arguments["limit"]))]
        return line
    if name == "library_tables":
        return ["lib", "tables"]
    if name == "library_models":
        line = ["lib", "models"] + str(arguments["query"]).split()
        if arguments.get("kind"):
            line += ["--kind", str(arguments["kind"])]
        return line
    if name == "library_search":
        line = ["lib", "search"] + str(arguments["query"]).split()
        if arguments.get("details"):
            line += ["--details", str(int(arguments["details"]))]
        return line
    if name == "library_check":
        return ["lib", "check"]
    if name == "library_audit":
        line = ["lib", "audit", str(arguments["target"])]
        if arguments.get("min_stock") is not None:
            line += ["--min-stock", str(int(arguments["min_stock"]))]
        return line
    if name == "corpus_list":
        return ["corpus", "list"]
    if name == "corpus_project":
        return ["corpus", "show", str(arguments["project"])]
    if name == "inspect_file":
        return ["inspect", str(arguments["path"])]
    if name == "fabrication_review":
        return ["fab", "review", str(arguments["folder"])]
    if name == "board_review":
        line = ["review", "board", str(arguments["board"])]
        if arguments.get("brief"):
            line += ["--brief", str(arguments["brief"])]
        return line
    if name == "netlist_compare":
        line = ["netlist", "compare", str(arguments["first"])]
        if arguments.get("second"):
            line.append(str(arguments["second"]))
        return line
    if name == "saves_compare":
        return ["review", "saves", str(arguments["before"]), str(arguments["after"])]
    if name == "footprints_review":
        line = ["review", "footprints", str(arguments["board"]), "--libraries", str(arguments["libraries"])]
        if arguments.get("part"):
            line += ["--part", str(arguments["part"])]
        return line
    if name == "netlist_show":
        line = ["netlist", "show", str(arguments["source"])]
        if arguments.get("part"):
            line += ["--part", str(arguments["part"])]
        return line
    if name == "brief_check":
        line = ["brief", "check", str(arguments["brief"])]
        if arguments.get("stage"):
            line += ["--for", str(arguments["stage"])]
        return line
    if name == "design_run_status":
        return ["flow", "status", str(arguments["state"])]
    raise KeyError(name)


def call_tool(name: str, arguments: Dict[str, Any], workspace: Path, profile: Optional[str] = None) -> Dict[str, Any]:
    """Run one tool and return an MCP tool result."""
    from .cli import main

    try:
        line = _command_line(name, arguments or {})
    except KeyError as error:
        missing = error.args[0]
        message = f"unknown tool: {name}" if missing == name else f"missing argument: {missing}"
        return {"content": [{"type": "text", "text": message}], "isError": True}

    output = io.StringIO()
    errors = io.StringIO()
    code = 2
    try:
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            options = ["--workspace", str(workspace)] + (["--profile", profile] if profile else [])
            code = main(line + options)
    except SystemExit as exit_request:
        code = exit_request.code if isinstance(exit_request.code, int) else 2
    except Exception as error:  # noqa: BLE001 - report the failure to the client
        errors.write(f"{type(error).__name__}: {error}")

    text = output.getvalue()
    if errors.getvalue():
        text = (text + "\n" + errors.getvalue()).strip() + "\n"
    # Exit code 3 means "the check ran and found violations": a result, not a failure. The
    # library checks say the same with exit code 1.
    results = (0, 1, 3) if name in _FINDINGS_ARE_RESULTS else (0, 3)
    return {"content": [{"type": "text", "text": text or "(no output)"}], "isError": code not in results}


def handle(message: Dict[str, Any], workspace: Path, profile: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Answer one JSON-RPC message; return ``None`` for notifications."""
    identifier = message.get("id")
    method = message.get("method", "")
    is_notification = "id" not in message

    def result(payload: Dict[str, Any]) -> Dict[str, Any]:
        return {"jsonrpc": "2.0", "id": identifier, "result": payload}

    def error(code: int, text: str) -> Optional[Dict[str, Any]]:
        if is_notification:
            return None
        return {"jsonrpc": "2.0", "id": identifier, "error": {"code": code, "message": text}}

    if method == "initialize":
        requested = (message.get("params") or {}).get("protocolVersion")
        version = requested if requested in SUPPORTED_PROTOCOLS else SUPPORTED_PROTOCOLS[0]
        return result(
            {
                "protocolVersion": version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "hwdesign", "version": __version__},
                "instructions": SERVER_INSTRUCTIONS,
            }
        )
    if is_notification:
        return None
    if method == "ping":
        return result({})
    if method == "tools/list":
        return result({"tools": TOOLS})
    if method == "tools/call":
        params = message.get("params") or {}
        name = params.get("name")
        if not isinstance(name, str):
            return error(-32602, "tools/call needs a tool name")
        return result(call_tool(name, params.get("arguments") or {}, workspace, profile))
    return error(-32601, f"method not found: {method}")


def serve(workspace: Path, profile: Optional[str] = None) -> int:
    """Serve until standard input closes."""
    reader = sys.stdin.buffer
    writer = sys.stdout.buffer
    for raw in iter(reader.readline, b""):
        line = raw.strip()
        if not line:
            continue
        try:
            message = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            reply: Optional[Dict[str, Any]] = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}
        else:
            if not isinstance(message, dict):
                reply = {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}}
            else:
                reply = handle(message, workspace, profile)
        if reply is not None:
            writer.write(json.dumps(reply, ensure_ascii=False).encode("utf-8") + b"\n")
            writer.flush()
    return 0
