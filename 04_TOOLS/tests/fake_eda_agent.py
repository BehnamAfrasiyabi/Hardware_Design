"""A stand-in for the eda-agent MCP server, for tests.

It speaks MCP over stdio and answers the few tools the live link uses from a
JSON fixture, so the link can be tested without Altium. The fixture file is
named by ``FAKE_EDA_AGENT_DATA``; every tool call is appended to the file
named by ``FAKE_EDA_AGENT_LOG``.
"""

import json
import os
import sys

INTERACTIONS = {
    "app_ping": "readonly",
    "app_get_active_document": "readonly",
    "proj_get_focused": "readonly",
    "app_list_documents": "readonly",
    "proj_get_nets": "readonly",
    "proj_get_bom": "readonly",
    "proj_get_stats": "readonly",
    "design_check_company_rules": "readonly",
    "tool_catalog": "readonly",
    "lib_get_installed_libraries": "readonly",
    "lib_dblib_info": "readonly",
    "lib_dblib_search": "readonly",
    "lib_search": "readonly",
    "proj_annotate": "silent",
    "app_save_all": "silent",
    "proj_close": "modal",
}


def load_fixture():
    with open(os.environ["FAKE_EDA_AGENT_DATA"], encoding="utf-8") as handle:
        return json.load(handle)


def record(name, arguments):
    path = os.environ.get("FAKE_EDA_AGENT_LOG")
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"tool": name, "arguments": arguments}) + "\n")


def text_result(*documents, is_error=False):
    return {"content": [{"type": "text", "text": json.dumps(document) if not isinstance(document, str) else document} for document in documents], "isError": is_error}


def call_tool(name, arguments):
    fixture = load_fixture()
    record(name, arguments)
    if name == "app_ping":
        if fixture.get("ping_silent"):
            return None                      # no reply at all: how a ping that hangs looks from outside
        if fixture.get("loop_dead"):
            return text_result({"success": False, "message": "the polling loop does not answer"})
        return text_result(
            {
                "success": True,
                "mcp_server_version": "0.0-test",
                "altium_version": "26.0.0.1",
                "altium_script_version": "test-script",
                "version_match": True,
                "saving_allowed": True,
                "warnings": [],
                "ui_automation": os.environ.get("EDA_AGENT_UI_AUTOMATION"),
                "update_check": os.environ.get("EDA_AGENT_UPDATE_CHECK"),
            }
        )
    if name == "app_get_active_document":
        if fixture.get("all_silent"):
            return None
        return text_result({"file_path": fixture.get("active_document", ""), "modified": False})
    if name == "proj_get_focused":
        return text_result({"project_name": os.path.basename(fixture["project_path"]), "project_path": fixture["project_path"], "document_count": 3})
    if name == "app_list_documents":
        # eda-agent returns a list as one JSON document per content item.
        return text_result(*fixture["documents"])
    if name in ("proj_get_nets", "proj_get_bom"):
        key = "pins" if name == "proj_get_nets" else "components"
        items = fixture[key]
        limit = int(arguments.get("limit", 500))
        return text_result({key: items[:limit], "count": min(len(items), limit), "limit": limit, "limit_hit": len(items) > limit})
    if name == "proj_get_stats":
        return text_result({"sheets": 2, "components": len(fixture["components"]), "pins": len(fixture["pins"])})
    if name == "tool_catalog":
        query = arguments.get("query", "")
        return text_result({"tools": [{"name": tool, "category": "test", "maturity": "offline", "interaction": interaction} for tool, interaction in INTERACTIONS.items() if query in tool]})
    if name == "design_check_company_rules":
        rules = arguments.get("rules") or {}
        findings = fixture.get("findings", [])
        tally = {level: sum(1 for finding in findings if finding["level"] == level) for level in ("error", "warning", "note")}
        notes = [{"check": check["id"], "level": "note", "text": check["text"]} for check in rules.get("checks", []) if check.get("check") == "note"]
        return text_result({"rules": rules.get("name"), "passed": not tally["error"], "tally": tally, "findings": findings, "notes": notes, "not_run": [], "remarks": []})
    if name == "proj_annotate":
        return text_result({"success": True, "annotated": 3})
    if name == "lib_get_installed_libraries":
        return text_result({"libraries": fixture.get("libraries", []), "counts_included": bool(arguments.get("with_counts", True))})
    if name in ("lib_dblib_info", "lib_dblib_search", "lib_search"):
        return text_result({"connected": True, "library_path": arguments.get("library_path"), "count": 0, "results": []})
    return text_result(f"Unknown tool: {name}", is_error=True)


def main():
    if "relaunch" in sys.argv[1:]:
        print("Asked Altium (pid 1) to run StartMCPServer.")
        return 0
    for raw in sys.stdin.buffer:
        line = raw.strip()
        if not line:
            continue
        message = json.loads(line.decode("utf-8"))
        if "id" not in message:
            continue
        method = message.get("method")
        if method == "initialize":
            result = {"protocolVersion": message["params"]["protocolVersion"], "capabilities": {"tools": {}}, "serverInfo": {"name": "fake-eda-agent", "version": "0"}}
        elif method == "tools/list":
            result = {"tools": [{"name": name, "description": "", "inputSchema": {"type": "object"}} for name in INTERACTIONS]}
        elif method == "tools/call":
            result = call_tool(message["params"]["name"], message["params"].get("arguments") or {})
            if result is None:
                continue
        else:
            sys.stdout.buffer.write(json.dumps({"jsonrpc": "2.0", "id": message["id"], "error": {"code": -32601, "message": "method not found"}}).encode("utf-8") + b"\n")
            sys.stdout.buffer.flush()
            continue
        sys.stdout.buffer.write(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}).encode("utf-8") + b"\n")
        sys.stdout.buffer.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
