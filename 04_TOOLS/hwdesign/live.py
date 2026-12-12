"""A live link to a running Altium Designer, through the eda-agent MCP server.

The other modules read files as saved on disk. This one asks Altium itself,
so it sees the compiled project, including edits that are not saved yet. It
is used for three things:

* to confirm that the bridge works before anything relies on it;
* to compare what Altium reports with what the file readers extract, which
  checks both the readers and the bridge;
* to run the approved style rules against the design that is open.

eda-agent is a separate, experimental project (see ``04_TOOLS/eda-agent``).
It is started as a child process and spoken to over MCP, so nothing here
depends on its code. By default the link never lets it synthesise keyboard or
mouse input, because that input goes to whatever window the person is using.
"""

from __future__ import annotations

import os
import shlex
import shutil
import subprocess
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import filelock
from .altium.dblib import read_dblib
from .mcp_client import McpError, McpStdioClient

EDA_AGENT_VARIABLE = "HWD_EDA_AGENT"

# These two save every modified document in Altium, including work the person
# has open and did not ask to have saved.
SAVES_EVERYTHING = ("app_save_all", "app_detach")

# Databases the ACE driver opens as a whole file. It cannot open one that any
# other program has open, and inside Altium that failure is not an error reply:
# it stops the script with an error box (seen with lib_dblib_info, Altium
# 26.7.1, eda-agent 0.8.1). So such a call is refused here before it is sent.
WHOLE_FILE_DATABASES = (".xlsx", ".xlsm", ".xlsb", ".xls")

PIN_LIMIT_START = 5000
PIN_LIMIT_MAX = 400000
MAX_LISTED = 12

HOW_TO_START = (
    "Start the loop in Altium: File > Run Script > Altium_API > Dispatcher.pas > StartMCPServer, "
    "or run 'python 04_TOOLS/hwd.py altium start'. The loop stops by itself after ten minutes without a client."
)


class LiveError(RuntimeError):
    """The live link could not do what was asked."""


def eda_agent_command() -> List[str]:
    """Return the command that starts the eda-agent MCP server."""
    configured = os.environ.get(EDA_AGENT_VARIABLE, "").strip()
    if configured:
        return [part.strip('"') for part in shlex.split(configured, posix=False)]
    found = shutil.which("eda-agent")
    if found:
        return [found]
    raise LiveError(
        "eda-agent was not found. Install it (see 04_TOOLS/eda-agent/README.md) or set "
        f"{EDA_AGENT_VARIABLE} to the command that starts it, for example: py -3.11 -m eda_agent"
    )


def safe_environment(allow_ui: bool = False) -> Dict[str, str]:
    """The environment the server runs in: no dashboard, and no synthesised input unless asked."""
    environment = dict(os.environ)
    environment["EDA_AGENT_DISABLE_DASHBOARD"] = "1"
    # the server looks for its own updates once a day (a fetch from the network, in the background). Updating is
    # the person's decision, so the look is off unless he has set the variable himself. A notice that is already
    # stored still makes app_ping run git: see ping() and 04_TOOLS/eda-agent/README.md.
    environment.setdefault("EDA_AGENT_UPDATE_CHECK", "0")
    environment["PYTHONIOENCODING"] = "utf-8"
    environment["PYTHONUTF8"] = "1"
    if not allow_ui:
        environment["EDA_AGENT_UI_AUTOMATION"] = "0"
    return environment


def start_loop(timeout: float = 120.0) -> str:
    """Ask the running Altium to start the bridge script, with eda-agent's own command."""
    command = eda_agent_command() + ["relaunch"]
    try:
        completed = subprocess.run(command, capture_output=True, text=True, timeout=timeout, env=safe_environment())
    except (OSError, subprocess.TimeoutExpired) as error:
        raise LiveError(f"could not run {' '.join(command)}: {error}") from error
    output = (completed.stdout + completed.stderr).strip()
    if completed.returncode != 0:
        raise LiveError(output or f"eda-agent relaunch failed with code {completed.returncode}")
    return output


class AltiumLink:
    """An eda-agent server process attached to the running Altium."""

    def __init__(self, command: Optional[List[str]] = None, allow_ui: bool = False) -> None:
        self.command = (command or eda_agent_command()) + ["--headless"]
        self.allow_ui = allow_ui
        self.client: Optional[McpStdioClient] = None

    def open(self) -> "AltiumLink":
        self.client = McpStdioClient(self.command, env=safe_environment(self.allow_ui))
        try:
            self.client.start()
        except McpError as error:
            self.client = None
            raise LiveError(str(error)) from error
        return self

    def close(self) -> None:
        if self.client is not None:
            self.client.close()
            self.client = None

    def __enter__(self) -> "AltiumLink":
        return self.open()

    def __exit__(self, *_exc) -> None:
        self.close()

    def call(self, tool: str, arguments: Optional[Dict[str, Any]] = None, timeout: float = 120.0) -> Any:
        """Call one eda-agent tool and return its data; raise when it reports an error."""
        if self.client is None:
            raise LiveError("the link is not open")
        self._refuse_busy_database(tool, arguments or {})
        try:
            reply = self.client.call_tool(tool, arguments or {}, timeout=timeout)
        except McpError as error:
            raise LiveError(f"{tool}: {error}") from error
        if reply["is_error"]:
            raise LiveError(f"{tool}: {reply['text'].strip()[:600]}")
        data = reply["data"]
        if isinstance(data, dict) and data.get("success") is False:
            raise LiveError(f"{tool}: {_failure_text(data)}")
        return data if data is not None else reply["text"]

    def _refuse_busy_database(self, tool: str, arguments: Dict[str, Any]) -> None:
        """Refuse a call that would make Altium open a database another program is holding."""
        for library in self._database_libraries(tool, arguments):
            for database in database_files(library):
                found = filelock.foreign_holders(database)
                if found:
                    raise LiveError(
                        f"{tool} was not sent: {database}, the database behind {os.path.basename(library)}, is open in "
                        f"{filelock.describe(found)}. Altium's database driver cannot open a workbook that another "
                        "program has open, and the failure stops the script in Altium with an error box. "
                        "Close the workbook there and call again."
                    )

    def _database_libraries(self, tool: str, arguments: Dict[str, Any]) -> List[str]:
        """The DbLib files this call makes the script in Altium connect to."""
        shared = {key: value for key, value in arguments.items() if key != "items"}
        several = [dict(shared, **item) for item in arguments.get("items") or [] if isinstance(item, dict)]
        named: List[str] = []
        every_installed = False
        for item in several or [shared]:
            path = str(item.get("library_path") or "").strip()
            if path.lower().endswith(".dblib"):
                named.append(path)
            elif not path and ("dblib" in tool or (tool == "lib_search" and item.get("include_dblibs", True))):
                every_installed = True
        if every_installed and self.client is not None:
            try:
                reply = self.client.call_tool("lib_get_installed_libraries", {"with_counts": False}, timeout=60.0)
            except McpError as error:
                raise LiveError(f"lib_get_installed_libraries: {error}") from error
            listing = reply["data"] if isinstance(reply["data"], dict) else {}
            for entry in listing.get("libraries") or []:
                path = str(entry.get("library_path") or "")
                if path.lower().endswith(".dblib"):
                    named.append(path)
        return sorted(set(named), key=str.lower)

    def ping(self, timeout: float = 30.0) -> Dict[str, Any]:
        """Return the bridge's status, or raise when the loop in Altium does not answer.

        ``app_ping`` does more than ask the loop (it compares script versions and looks for news of an update), and
        one of those extras has hung while the loop itself was well. When it gives no reply, a plain question is put
        to the loop instead: if that is answered the loop is alive, and the reply says so under ``ping_unanswered``.
        """
        if self.client is None:
            raise LiveError("the link is not open")
        try:
            reply = self.client.call_tool("app_ping", {}, timeout=timeout)
        except McpError as error:
            try:
                other = self.client.call_tool("app_get_active_document", {}, timeout=timeout)
            except McpError:
                raise LiveError(f"app_ping: {error}") from error
            if other["is_error"]:
                raise LiveError(f"app_ping: {error}") from error
            return {"success": True, "pong": True, "ping_unanswered": str(error),
                    "message": "app_ping gave no reply; the loop answers other tools (see 04_TOOLS/eda-agent/README.md)"}
        data = reply["data"] if isinstance(reply["data"], dict) else {}
        if reply["is_error"] or not data.get("success"):
            reason = _failure_text(data) if data else reply["text"].strip()[:400]
            raise LiveError(f"Altium's script loop does not answer ({reason}). {HOW_TO_START}")
        return data

    def interaction(self, tool: str) -> Optional[str]:
        """How a tool touches the design: 'readonly', 'silent' (it edits), 'modal', or None when unknown."""
        data = self.call("tool_catalog", {"query": tool}, timeout=60.0)
        entries = data.get("tools") if isinstance(data, dict) else data
        for entry in entries or []:
            if isinstance(entry, dict) and entry.get("name") == tool:
                return entry.get("interaction")
        return None


def _failure_text(data: Dict[str, Any]) -> str:
    for key in ("message", "error", "reason"):
        value = data.get(key)
        if isinstance(value, dict):
            value = value.get("message") or value.get("code")
        if value:
            return str(value)[:400]
    return "no reason given"


def database_files(library_path: str) -> List[str]:
    """The whole-file databases (Excel workbooks) a DbLib makes Altium open, when they exist."""
    try:
        link = read_dblib(library_path)
    except Exception:  # a DbLib that cannot be read is for the tool itself to report
        return []
    found = []
    for candidate in (link.get("connection_source"), link.get("database_path")):
        if not candidate:
            continue
        path = Path(candidate)
        if path.suffix.lower() in WHOLE_FILE_DATABASES and path.exists() and str(path) not in found:
            found.append(str(path))
    return found


# ------------------------------------------------------------- reading a project


def read_live_project(link: AltiumLink, project_path: Optional[str] = None) -> Dict[str, Any]:
    """Read the components and the compiled netlist of a project open in Altium."""
    focused = link.call("proj_get_focused")
    if not project_path:
        project_path = focused.get("project_path") if isinstance(focused, dict) else None
    if not project_path:
        raise LiveError("no project is focused in Altium; open one or pass its path")
    arguments: Dict[str, Any] = {"project_path": project_path}

    documents = link.call("app_list_documents")
    documents = documents if isinstance(documents, list) else []
    folder = os.path.dirname(project_path).lower()
    unsaved = [
        document.get("file_name", "")
        for document in documents
        if document.get("modified") and str(document.get("file_path", "")).lower().startswith(folder)
    ]

    def read_all(tool: str, key: str) -> List[dict]:
        limit = PIN_LIMIT_START
        while True:
            data = link.call(tool, dict(arguments, limit=limit), timeout=300.0)
            if not isinstance(data, dict):
                raise LiveError(f"{tool} returned no data")
            if not data.get("limit_hit") or limit >= PIN_LIMIT_MAX:
                return data.get(key) or []
            limit *= 4

    return {
        "project_path": project_path,
        "focused_project": focused.get("project_path") if isinstance(focused, dict) else "",
        "unsaved_documents": unsaved,
        "pins": read_all("proj_get_nets", "pins"),
        "components": read_all("proj_get_bom", "components"),
    }


def crosscheck(live: Dict[str, Any], offline: Dict[str, Any]) -> Dict[str, Any]:
    """Compare what Altium reports with what the file readers extracted.

    Components and pin names are compared with the schematic files. The
    netlist Altium compiled from the schematic is compared with the pad nets
    stored in the board file. A pin that is alone on its net has no net on
    the board unless the project transfers single-pin nets, so those pins are
    counted apart and are not a difference.
    """
    live_components = {item["designator"]: item for item in live["components"] if item.get("designator")}
    file_components: Dict[str, dict] = {}
    file_pin_names: Dict[str, str] = {}
    for sheet in offline["sheets"]:
        for component in sheet["components"]:
            designator = component["designator"]
            if not designator:
                continue
            file_components.setdefault(designator, component)
            for pin in component["pins"]:
                file_pin_names.setdefault(f"{designator}.{pin['number']}", pin["name"])

    common = sorted(set(live_components) & set(file_components))
    fields = {"comment": "comment_text", "footprint": "footprint", "lib_ref": "lib_ref"}
    equal = Counter()
    differences = []
    for designator in common:
        for live_field, file_field in fields.items():
            live_value = str(live_components[designator].get(live_field, ""))
            file_value = str(file_components[designator][file_field])
            if live_value == file_value:
                equal[live_field] += 1
            elif len(differences) < MAX_LISTED:
                differences.append({"designator": designator, "field": live_field, "altium": live_value, "files": file_value})

    live_nets = {f"{pin['component']}.{pin['pin']}": pin["net"] for pin in live["pins"]}
    net_sizes = Counter(live_nets.values())
    live_names = {f"{pin['component']}.{pin['pin']}": pin.get("pin_name", "") for pin in live["pins"]}
    name_differences = [
        {"pin": reference, "altium": name, "files": file_pin_names.get(reference)}
        for reference, name in sorted(live_names.items())
        if file_pin_names.get(reference) != name
    ]

    board = offline["boards"][0] if offline["boards"] else None
    netlist: Optional[Dict[str, Any]] = None
    if board is not None:
        board_nets = {reference: net for net, references in board["netlist"].items() for reference in references}
        same = [reference for reference, net in live_nets.items() if board_nets.get(reference) == net]
        different = [
            {"pin": reference, "altium": live_nets[reference], "board": board_nets[reference]}
            for reference in sorted(live_nets)
            if reference in board_nets and board_nets[reference] != live_nets[reference]
        ]
        absent = [reference for reference in live_nets if reference not in board_nets]
        netlist = {
            "board": board["name"],
            "altium_pins": len(live_nets),
            "board_pins": len(board_nets),
            "same_net": len(same),
            "different_net": different[:MAX_LISTED],
            "different_net_count": len(different),
            "single_pin_nets_not_on_board": sum(1 for reference in absent if net_sizes[live_nets[reference]] == 1),
            "missing_on_board": sorted(reference for reference in absent if net_sizes[live_nets[reference]] > 1)[:MAX_LISTED],
            "missing_on_board_count": sum(1 for reference in absent if net_sizes[live_nets[reference]] > 1),
            "board_only": sorted(reference for reference in board_nets if reference not in live_nets)[:MAX_LISTED],
            "board_only_count": sum(1 for reference in board_nets if reference not in live_nets),
        }

    components = {
        "altium": len(live_components),
        "files": len(file_components),
        "common": len(common),
        "only_in_altium": sorted(set(live_components) - set(file_components))[:MAX_LISTED],
        "only_in_files": sorted(set(file_components) - set(live_components))[:MAX_LISTED],
        "equal": {field: equal[field] for field in fields},
        "differences": differences,
    }
    pin_names = {"compared": len(live_names), "equal": len(live_names) - len(name_differences), "differences": name_differences[:MAX_LISTED]}

    agrees = (
        not components["only_in_altium"]
        and not components["only_in_files"]
        and all(count == len(common) for count in components["equal"].values())
        and not name_differences
        and (netlist is None or not (netlist["different_net_count"] or netlist["missing_on_board_count"] or netlist["board_only_count"]))
    )
    return {
        "project": live["project_path"],
        "unsaved_documents": live["unsaved_documents"],
        "components": components,
        "pin_names": pin_names,
        "netlist": netlist,
        "agrees": agrees,
    }


def render_crosscheck(report: Dict[str, Any]) -> str:
    components = report["components"]
    names = report["pin_names"]
    lines = [f"Cross-check of Altium against the files on disk: {report['project']}"]
    if report["unsaved_documents"]:
        lines.append(
            "  Altium holds unsaved edits in " + ", ".join(report["unsaved_documents"]) + ": differences below may simply be those edits."
        )
    lines.append(f"  components: {components['altium']} in Altium, {components['files']} in the schematic files, {components['common']} in both")
    for label, key in (("only in Altium", "only_in_altium"), ("only in the files", "only_in_files")):
        if components[key]:
            lines.append(f"    {label}: {', '.join(components[key])}")
    for field, count in components["equal"].items():
        lines.append(f"    {field} equal: {count} of {components['common']}")
    for item in components["differences"]:
        lines.append(f"    {item['designator']} {item['field']}: Altium {item['altium']!r}, files {item['files']!r}")
    lines.append(f"  pin names equal: {names['equal']} of {names['compared']}")
    for item in names["differences"]:
        lines.append(f"    {item['pin']}: Altium {item['altium']!r}, files {item['files']!r}")

    netlist = report["netlist"]
    if netlist is None:
        lines.append("  netlist: the project has no board file to compare with")
    else:
        lines.append(f"  netlist: schematic as compiled by Altium against the pad nets in {netlist['board']}")
        lines.append(f"    pins on the same net: {netlist['same_net']}")
        lines.append(f"    pins on a different net: {netlist['different_net_count']}")
        for item in netlist["different_net"]:
            lines.append(f"      {item['pin']}: schematic {item['altium']}, board {item['board']}")
        lines.append(f"    pins with a net in the schematic and none on the board: {netlist['missing_on_board_count']}")
        if netlist["missing_on_board"]:
            lines.append(f"      {', '.join(netlist['missing_on_board'])}")
        lines.append(f"    pins on the board that the schematic does not have: {netlist['board_only_count']}")
        if netlist["board_only"]:
            lines.append(f"      {', '.join(netlist['board_only'])}")
        if netlist["single_pin_nets_not_on_board"]:
            lines.append(
                f"    {netlist['single_pin_nets_not_on_board']} pin(s) are alone on their net and so have no net on the board: expected, not a difference"
            )
    lines.append("  result: " + ("Altium and the files agree" if report["agrees"] else "DIFFERENCES FOUND, see above"))
    return "\n".join(lines) + "\n"


# ------------------------------------------------------------------ rule checks


def run_rules(link: AltiumLink, rules: Dict[str, Any], project_path: Optional[str] = None) -> Dict[str, Any]:
    """Run a rules file through eda-agent against the design open in Altium."""
    arguments: Dict[str, Any] = {"rules": rules}
    if project_path:
        arguments["project_path"] = project_path
    result = link.call("design_check_company_rules", arguments, timeout=300.0)
    if not isinstance(result, dict) or "findings" not in result:
        raise LiveError(f"design_check_company_rules gave no result: {str(result)[:300]}")
    return result


def render_rules_result(result: Dict[str, Any], sources: Dict[str, str]) -> str:
    """Render the result of a live rules run; ``sources`` maps check ids to profile rule ids."""
    tally = result.get("tally", {})
    lines = [
        f"Live style check through Altium, rules '{result.get('rules')}'",
        f"  error {tally.get('error', 0)}, warning {tally.get('warning', 0)}; "
        f"{len(result.get('notes', []))} rule(s) given as guidance, {len(result.get('not_run', []))} not run",
    ]
    for remark in result.get("remarks", []):
        lines.append(f"  remark: {remark}")
    by_check: Dict[str, List[dict]] = {}
    for finding in result.get("findings", []):
        by_check.setdefault(finding["check"], []).append(finding)
    for check, findings in by_check.items():
        lines.append(f"  [{findings[0]['level']}] {sources.get(check, check)}: {len(findings)} object(s)")
        for finding in findings[:MAX_LISTED]:
            lines.append(f"      - {finding['object']}: {finding['message']}")
        if len(findings) > MAX_LISTED:
            lines.append(f"      … {len(findings) - MAX_LISTED} more")
    for item in result.get("not_run", []):
        lines.append(f"  not run: {sources.get(item['check'], item['check'])}: {item['why']}")
    if not by_check:
        lines.append("  no departure found by the rules that can be measured live")
    return "\n".join(lines) + "\n"
