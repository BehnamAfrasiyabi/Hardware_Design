"""The command line end to end, and the MCP server."""

import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hwdesign import mcp_server
from hwdesign.cli import main

from .builders import make_project

TOOLS_FOLDER = Path(__file__).resolve().parents[1]


def run(*arguments):
    """Run the CLI in-process and return (exit code, stdout, stderr)."""
    output = io.StringIO()
    errors = io.StringIO()
    with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
        try:
            code = main(list(arguments))
        except SystemExit as exit_request:
            code = exit_request.code
    return code, output.getvalue(), errors.getvalue()


class CommandLineTests(unittest.TestCase):
    """One learning loop from projects on disk to a checked design."""

    @classmethod
    def setUpClass(cls):
        cls.root = Path(tempfile.mkdtemp())
        for name in ("Alpha", "Beta", "Gamma", "Delta", "Epsilon"):
            make_project(cls.root / "examples", name)
        cls.workspace = str(cls.root / "workspace")
        cls.profile = str(cls.root / "profile" / "style_profile.json")
        cls.common = ["--workspace", cls.workspace, "--profile", cls.profile]

    def test_1_build_mine_and_review(self):
        code, output, _ = run("corpus", "build", str(self.root / "examples"), *self.common)
        self.assertEqual(code, 0)
        self.assertIn("5 project(s) written", output)

        code, output, _ = run("corpus", "list", *self.common)
        self.assertIn("alpha", output)
        self.assertIn("example", output)

        code, output, _ = run("style", "mine", *self.common)
        self.assertEqual(code, 0)
        self.assertIn("Mined 5 example project(s).", output)
        self.assertTrue((Path(self.workspace) / "style" / "style_report.md").exists())

        code, output, _ = run("style", "pending", *self.common)
        self.assertIn("SCH.POWER.GROUND_STYLE", output)

        code, output, _ = run("style", "show", *self.common)
        self.assertIn("has not been calibrated", output)

    def test_2_decisions_are_recorded_in_the_profile(self):
        code, _, errors = run("style", "approve", "SCH.POWER.GROUND_STYLE", *self.common)
        self.assertEqual(code, 2)  # argparse: --by is required
        self.assertIn("--by", errors)

        code, output, _ = run("style", "approve", "--all-repeated", "--exclude", "SCH.COMP.LIBRARY_KIND", "--by", "Behnam", *self.common)
        self.assertEqual(code, 0, output)
        code, output, _ = run("style", "reject", "SCH.COMP.LIBRARY_KIND", "--by", "Behnam", "--reason", "moving to the DbLib", *self.common)
        self.assertEqual(code, 0)
        code, output, _ = run("style", "set", "SCH.SHEET.SIZE", "--expected", "A4,A3,A2", "--by", "Behnam", *self.common)
        self.assertEqual(code, 0)
        code, output, _ = run("style", "add", "LAYOUT.CRYSTAL", "--statement", "Keep the crystal within 5 mm of the MCU.", "--by", "Behnam", *self.common)
        self.assertEqual(code, 0)

        saved = json.loads(Path(self.profile).read_text(encoding="utf-8"))
        statuses = {rule["id"]: rule["status"] for rule in saved["rules"]}
        self.assertEqual(statuses["SCH.POWER.GROUND_STYLE"], "APPROVED")
        self.assertEqual(statuses["SCH.COMP.LIBRARY_KIND"], "REJECTED")
        self.assertEqual(statuses["LAYOUT.CRYSTAL"], "APPROVED")
        self.assertEqual(saved["revision"], 4)
        markdown = Path(self.profile).with_suffix(".md").read_text(encoding="utf-8")
        self.assertIn("Keep the crystal within 5 mm of the MCU.", markdown)
        self.assertIn("Schematic sheets use these sizes: A4, A3, A2.", markdown)

        code, _, errors = run("style", "approve", "NO.SUCH.RULE", "--by", "Behnam", *self.common)
        self.assertEqual(code, 2)
        self.assertIn("not a mined candidate", errors)

        code, output, _ = run("style", "pending", *self.common)
        self.assertNotIn("SCH.POWER.GROUND_STYLE", output)  # decided, so no longer pending

    def test_3_check_passes_a_conforming_design_and_fails_a_departing_one(self):
        good = make_project(self.root / "new", "Good")
        code, output, _ = run("check", str(good), *self.common)
        self.assertEqual(code, 0, output)
        self.assertIn("violation 0", output)

        bad = make_project(self.root / "new", "Bad", ground_style=5, snap_grid=5)
        code, output, _ = run("check", str(bad), *self.common)
        self.assertEqual(code, 3)
        self.assertIn("SCH.POWER.GROUND_STYLE", output)
        self.assertIn("signal_ground", output)

        code, output, _ = run("check", str(bad), "--json", *self.common)
        report = json.loads(output)
        self.assertGreaterEqual(report["summary"]["violation"], 2)

    def test_4_patterns_and_inspect(self):
        code, output, _ = run("patterns", "build", *self.common)
        self.assertEqual(code, 0)
        self.assertIn("5 pattern(s) from 5 project(s)", output)
        code, output, _ = run("patterns", "find", "buck", *self.common)
        self.assertIn("5 use(s) in 5 project(s)", output)
        code, output, _ = run("patterns", "show", "alpha:U1", *self.common)
        self.assertIn("VSENSE", output)
        self.assertIn("not verified reference circuits", output)

        sheet = self.root / "examples" / "Alpha" / "Schematics" / "Alpha_Power.SchDoc"
        code, output, _ = run("inspect", str(sheet), *self.common)
        self.assertIn("snap grid 100 mil", output)
        code, output, _ = run("inspect", str(sheet.with_suffix(".txt")), *self.common)
        self.assertEqual(code, 2)

    def test_5_the_launcher_runs_as_a_program(self):
        completed = subprocess.run(
            [sys.executable, str(TOOLS_FOLDER / "hwd.py"), "corpus", "list", "--json", *self.common],
            capture_output=True, timeout=120,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr.decode("utf-8", "replace"))
        self.assertEqual(len(json.loads(completed.stdout.decode("utf-8"))), 5)

    def test_6_names_from_projects_are_flagged_before_they_are_published(self):
        decision = ("style", "approve", "SCH.COMP.LIBRARY", "SCH.POWER.GROUND_STYLE", "--by", "Behnam", *self.common)
        # The test profile lives outside the repository, so nothing would be published.
        code, output, _ = run(*decision)
        self.assertEqual(code, 0)
        self.assertNotIn("NOTE:", output)
        # A profile inside the repository is committed: the engineer is told which rules hold names.
        with mock.patch("hwdesign.cli._profile_is_published", return_value=True):
            code, output, _ = run(*decision)
        self.assertIn("NOTE: these rules store names taken from your projects", output)
        self.assertIn("SCH.COMP.LIBRARY", output.split("NOTE:")[1])
        self.assertNotIn("SCH.POWER.GROUND_STYLE", output.split("NOTE:")[1])


class McpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = Path(tempfile.mkdtemp())
        make_project(cls.root / "examples", "Alpha")
        cls.workspace = cls.root / "workspace"
        cls.profile = str(cls.root / "profile.json")
        run("corpus", "build", str(cls.root / "examples"), "--workspace", str(cls.workspace), "--profile", cls.profile)
        run("patterns", "build", "--workspace", str(cls.workspace), "--profile", cls.profile)

    def _ask(self, method, params=None, identifier=1):
        message = {"jsonrpc": "2.0", "method": method}
        if identifier is not None:
            message["id"] = identifier
        if params is not None:
            message["params"] = params
        return mcp_server.handle(message, self.workspace, self.profile)

    def test_handshake(self):
        reply = self._ask("initialize", {"protocolVersion": "2024-11-05", "capabilities": {}})
        self.assertEqual(reply["result"]["protocolVersion"], "2024-11-05")
        self.assertEqual(reply["result"]["serverInfo"]["name"], "hwdesign")
        self.assertIn("tools", reply["result"]["capabilities"])
        newer = self._ask("initialize", {"protocolVersion": "2099-01-01"})
        self.assertEqual(newer["result"]["protocolVersion"], mcp_server.SUPPORTED_PROTOCOLS[0])
        self.assertIsNone(self._ask("notifications/initialized", identifier=None))
        self.assertEqual(self._ask("ping")["result"], {})

    def test_tools_are_described_and_read_only(self):
        tools = self._ask("tools/list")["result"]["tools"]
        names = [tool["name"] for tool in tools]
        self.assertIn("style_check", names)
        for tool in tools:
            self.assertEqual(tool["inputSchema"]["type"], "object")
            self.assertTrue(tool["description"])
        # Decisions belong to the engineer: no tool may change the profile.
        for forbidden in ("approve", "reject", "set", "add"):
            self.assertFalse(any(forbidden in name for name in names), forbidden)

    def test_tool_calls(self):
        listing = self._ask("tools/call", {"name": "corpus_list", "arguments": {}})["result"]
        self.assertFalse(listing["isError"])
        self.assertIn("alpha", listing["content"][0]["text"])

        shown = self._ask("tools/call", {"name": "patterns_show", "arguments": {"targets": ["alpha:U1"]}})["result"]
        self.assertIn("VSENSE", shown["content"][0]["text"])

        project = str(self.root / "examples" / "Alpha" / "Alpha.PrjPcb")
        checked = self._ask("tools/call", {"name": "style_check", "arguments": {"project": project}})["result"]
        self.assertFalse(checked["isError"])
        self.assertIn("Style check: Alpha", checked["content"][0]["text"])

    def test_failures_are_reported_as_tool_errors_not_crashes(self):
        missing = self._ask("tools/call", {"name": "style_check", "arguments": {}})["result"]
        self.assertTrue(missing["isError"])
        self.assertIn("missing argument: project", missing["content"][0]["text"])
        unknown = self._ask("tools/call", {"name": "format_disk", "arguments": {}})["result"]
        self.assertTrue(unknown["isError"])
        no_index = self._ask("tools/call", {"name": "library_tables", "arguments": {}})["result"]
        self.assertTrue(no_index["isError"])
        self.assertIn("lib index", no_index["content"][0]["text"])
        self.assertEqual(self._ask("resources/list")["error"]["code"], -32601)
        self.assertIsNone(self._ask("some/notification", identifier=None))

    def test_server_over_stdio(self):
        requests = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "corpus_list", "arguments": {}}},
        ]
        payload = "".join(json.dumps(request) + "\n" for request in requests) + "not json\n"
        environment = dict(os.environ, PYTHONIOENCODING="utf-8")
        completed = subprocess.run(
            [sys.executable, str(TOOLS_FOLDER / "hwd.py"), "mcp", "--workspace", str(self.workspace), "--profile", self.profile],
            input=payload.encode("utf-8"), capture_output=True, timeout=120, env=environment,
        )
        replies = [json.loads(line) for line in completed.stdout.decode("utf-8").splitlines()]
        self.assertEqual([reply.get("id") for reply in replies], [1, 2, None])
        self.assertIn("alpha", replies[1]["result"]["content"][0]["text"])
        self.assertEqual(replies[2]["error"]["code"], -32700)


if __name__ == "__main__":
    unittest.main()
