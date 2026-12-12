"""The MCP client, the live link to Altium, the rules export and the sheet catalogue."""

import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hwdesign import corpus, export, live, profile, sheets
from hwdesign.mcp_client import McpError, McpStdioClient, parse_tool_result
from hwdesign.mine import mine

from .builders import make_project
from .test_cli_mcp import run

TOOLS_FOLDER = Path(__file__).resolve().parents[1]
FAKE_SERVER = Path(__file__).resolve().parent / "fake_eda_agent.py"


def live_view_of(project: dict) -> dict:
    """What a correct bridge would report for an extracted project."""
    pin_names = {}
    components = []
    for sheet in project["sheets"]:
        for component in sheet["components"]:
            components.append(
                {"designator": component["designator"], "comment": component["comment_text"], "footprint": component["footprint"], "lib_ref": component["lib_ref"]}
            )
            for pin in component["pins"]:
                pin_names[f"{component['designator']}.{pin['number']}"] = pin["name"]
    pins = []
    for net, references in project["boards"][0]["netlist"].items():
        for reference in references:
            designator, _, number = reference.rpartition(".")
            pins.append({"component": designator, "pin": number, "pin_name": pin_names[reference], "net": net})
    return {"components": components, "pins": pins}


class ToolResultTests(unittest.TestCase):
    def test_one_json_document(self):
        parsed = parse_tool_result({"content": [{"type": "text", "text": '{"pins": [1, 2]}'}]})
        self.assertEqual(parsed, {"is_error": False, "text": '{"pins": [1, 2]}', "data": {"pins": [1, 2]}})

    def test_a_list_sent_as_one_document_per_item(self):
        parsed = parse_tool_result({"content": [{"type": "text", "text": '{"a": 1}'}, {"type": "text", "text": '{"a": 2}'}]})
        self.assertEqual(parsed["data"], [{"a": 1}, {"a": 2}])

    def test_plain_text_and_errors(self):
        parsed = parse_tool_result({"content": [{"type": "text", "text": "Unknown tool: x"}], "isError": True})
        self.assertEqual((parsed["is_error"], parsed["data"], parsed["text"]), (True, None, "Unknown tool: x"))

    def test_structured_content_is_used_when_the_text_is_not_json(self):
        parsed = parse_tool_result({"content": [{"type": "text", "text": "ok"}], "structuredContent": {"result": [1, 2]}})
        self.assertEqual(parsed["data"], [1, 2])


class McpClientTests(unittest.TestCase):
    """The client against a real MCP server: this package's own."""

    def setUp(self):
        folder = Path(tempfile.mkdtemp())
        command = [sys.executable, str(TOOLS_FOLDER / "hwd.py"), "mcp", "--workspace", str(folder / "w"), "--profile", str(folder / "p.json")]
        self.client = McpStdioClient(command, env=dict(os.environ, PYTHONIOENCODING="utf-8"))
        self.addCleanup(self.client.close)

    def test_handshake_listing_and_calls(self):
        info = self.client.start()
        self.assertEqual(info["serverInfo"]["name"], "hwdesign")
        names = [tool["name"] for tool in self.client.list_tools()]
        self.assertIn("style_check", names)
        self.assertIn("sheets_find", names)
        reply = self.client.call_tool("corpus_list")
        self.assertFalse(reply["is_error"])
        self.assertIn("corpus is empty", reply["text"])
        missing = self.client.call_tool("no_such_tool")
        self.assertTrue(missing["is_error"])

    def test_a_protocol_error_is_raised(self):
        self.client.start()
        with self.assertRaises(McpError) as raised:
            self.client.request("resources/list")
        self.assertIn("method not found", str(raised.exception))

    def test_closing_ends_the_process(self):
        self.client.start()
        process = self.client.process
        self.client.close()
        self.assertIsNotNone(process.poll())
        with self.assertRaises(McpError):
            self.client.call_tool("corpus_list")

    def test_a_server_that_exits_at_once_is_reported(self):
        client = McpStdioClient([sys.executable, "-c", "import sys; sys.stderr.write('boom'); sys.exit(3)"])
        self.addCleanup(client.close)
        with self.assertRaises(McpError) as raised:
            client.start(timeout=30)
        self.assertIn("exited", str(raised.exception))

    def test_a_server_that_never_answers_times_out(self):
        client = McpStdioClient([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(lambda: (client.process.kill() if client.process else None, client.close(timeout=2)))
        with self.assertRaises(McpError) as raised:
            client.start(timeout=1.0)
        self.assertIn("no reply", str(raised.exception))

    def test_a_command_that_does_not_exist_is_reported(self):
        with self.assertRaises(McpError):
            McpStdioClient(["this-command-does-not-exist-hwd"]).start()


class LiveLinkTests(unittest.TestCase):
    """The live link against a stand-in for eda-agent."""

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.project_file = make_project(self.folder, "Demo")
        self.offline = corpus.extract_project(self.project_file, "demo")
        self.fixture = dict(
            live_view_of(self.offline),
            project_path=str(self.project_file),
            documents=[
                {"file_name": "Demo_Power.SchDoc", "file_path": str(self.project_file.parent / "Schematics" / "Demo_Power.SchDoc"), "document_kind": "SCH", "loaded": True, "modified": False},
                {"file_name": "Other.SchDoc", "file_path": "Z:\\elsewhere\\Other.SchDoc", "document_kind": "SCH", "loaded": True, "modified": True},
            ],
        )
        self.fixture_file = self.folder / "fixture.json"
        self.log_file = self.folder / "calls.jsonl"
        self._write_fixture()
        environment = {
            live.EDA_AGENT_VARIABLE: f'"{sys.executable}" "{FAKE_SERVER}"',
            "FAKE_EDA_AGENT_DATA": str(self.fixture_file),
            "FAKE_EDA_AGENT_LOG": str(self.log_file),
        }
        patcher = mock.patch.dict(os.environ, environment)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.common = ["--workspace", str(self.folder / "workspace"), "--profile", str(self.folder / "profile.json")]

    def _write_fixture(self):
        self.fixture_file.write_text(json.dumps(self.fixture), encoding="utf-8")

    def _calls(self):
        if not self.log_file.exists():
            return []
        return [json.loads(line) for line in self.log_file.read_text(encoding="utf-8").splitlines()]

    def test_command_comes_from_the_environment_and_keeps_quoted_paths(self):
        self.assertEqual(live.eda_agent_command(), [sys.executable, str(FAKE_SERVER)])
        with mock.patch.dict(os.environ, {live.EDA_AGENT_VARIABLE: ""}), mock.patch("shutil.which", return_value=None):
            with self.assertRaises(live.LiveError) as raised:
                live.eda_agent_command()
        self.assertIn(live.EDA_AGENT_VARIABLE, str(raised.exception))

    def test_synthesised_input_is_off_unless_asked(self):
        with live.AltiumLink() as link:
            self.assertEqual(link.ping()["ui_automation"], "0")
        with mock.patch.dict(os.environ, {"EDA_AGENT_UI_AUTOMATION": "1"}):
            with live.AltiumLink() as link:
                self.assertEqual(link.ping()["ui_automation"], "0")
            with live.AltiumLink(allow_ui=True) as link:
                self.assertEqual(link.ping()["ui_automation"], "1")

    def test_the_server_does_not_look_for_updates_unless_the_person_asks(self):
        with mock.patch.dict(os.environ):
            os.environ.pop("EDA_AGENT_UPDATE_CHECK", None)
            self.assertEqual(live.safe_environment()["EDA_AGENT_UPDATE_CHECK"], "0")
            with live.AltiumLink() as link:
                self.assertEqual(link.ping()["update_check"], "0")
        with mock.patch.dict(os.environ, {"EDA_AGENT_UPDATE_CHECK": "1"}):         # what the person has set is kept
            self.assertEqual(live.safe_environment()["EDA_AGENT_UPDATE_CHECK"], "1")

    def test_a_ping_without_a_reply_is_followed_by_a_plain_question(self):
        self.fixture["ping_silent"] = True
        self._write_fixture()
        with live.AltiumLink() as link:
            reply = link.ping(timeout=1.0)
        self.assertEqual((reply["success"], reply["pong"]), (True, True))
        self.assertIn("no reply", reply["ping_unanswered"])
        self.assertEqual([call["tool"] for call in self._calls()], ["app_ping", "app_get_active_document"])
        self.fixture["all_silent"] = True                                           # nothing answers: the loop is not there
        self._write_fixture()
        with live.AltiumLink() as link:
            with self.assertRaises(live.LiveError) as raised:
                link.ping(timeout=0.5)
        self.assertIn("app_ping", str(raised.exception))

    def test_a_loop_that_does_not_answer_says_how_to_start_it(self):
        self.fixture["loop_dead"] = True
        self._write_fixture()
        code, _, errors = run("altium", "status", *self.common)
        self.assertEqual(code, 2)
        self.assertIn("does not answer", errors)
        self.assertIn("StartMCPServer", errors)

    def test_status(self):
        code, output, _ = run("altium", "status", *self.common)
        self.assertEqual(code, 0)
        self.assertIn("attached to Altium Designer 26.0.0.1", output)
        self.assertIn(str(self.project_file), output)
        self.assertIn("unsaved edits in Altium: Other.SchDoc", output)

    def test_reading_follows_the_limit_until_everything_is_read(self):
        with mock.patch.object(live, "PIN_LIMIT_START", 4):
            with live.AltiumLink() as link:
                data = live.read_live_project(link)
        self.assertEqual(len(data["pins"]), len(self.fixture["pins"]))
        self.assertEqual(len(data["components"]), 6)
        limits = [call["arguments"]["limit"] for call in self._calls() if call["tool"] == "proj_get_nets"]
        self.assertEqual(limits, [4, 16])
        # Only unsaved documents of this project count; the other one belongs elsewhere.
        self.assertEqual(data["unsaved_documents"], [])

    def test_crosscheck_agrees_when_altium_matches_the_files(self):
        code, output, _ = run("altium", "crosscheck", *self.common)
        self.assertEqual(code, 0, output)
        self.assertIn("comment equal: 6 of 6", output)
        self.assertIn("pins on the same net: 15", output)
        self.assertIn("result: Altium and the files agree", output)

    def test_crosscheck_locates_every_kind_of_difference(self):
        components = self.fixture["components"]
        next(item for item in components if item["designator"] == "R1")["comment"] = "22K[1%]"
        components.append({"designator": "R9", "comment": "1K", "footprint": "0805_R", "lib_ref": "Resistor SMD"})
        pins = self.fixture["pins"]
        next(pin for pin in pins if (pin["component"], pin["pin"]) == ("R2", "2"))["net"] = "+3.3V"
        pins.append({"component": "U1", "pin": "2", "pin_name": "NC", "net": "NetU1_2"})  # alone on its net
        pins += [
            {"component": "R9", "pin": "1", "pin_name": "1", "net": "NEW_NET"},
            {"component": "U1", "pin": "3", "pin_name": "NC2", "net": "NEW_NET"},
        ]
        pins.remove(next(pin for pin in pins if (pin["component"], pin["pin"]) == ("C2", "1")))
        self._write_fixture()

        with live.AltiumLink() as link:
            report = live.crosscheck(live.read_live_project(link), self.offline)
        self.assertFalse(report["agrees"])
        self.assertEqual(report["components"]["only_in_altium"], ["R9"])
        self.assertEqual(report["components"]["differences"], [{"designator": "R1", "field": "comment", "altium": "22K[1%]", "files": "10K[1%]"}])
        netlist = report["netlist"]
        self.assertEqual(netlist["different_net"], [{"pin": "R2.2", "altium": "+3.3V", "board": "GND"}])
        self.assertEqual(netlist["single_pin_nets_not_on_board"], 1)
        self.assertEqual(netlist["missing_on_board"], ["R9.1", "U1.3"])
        self.assertEqual(netlist["board_only"], ["C2.1"])
        self.assertEqual([item["pin"] for item in report["pin_names"]["differences"]], ["R9.1", "U1.2", "U1.3"])

        code, output, _ = run("altium", "crosscheck", *self.common)
        self.assertEqual(code, 3)
        self.assertIn("R2.2: schematic +3.3V, board GND", output)
        self.assertIn("DIFFERENCES FOUND", output)

    def test_unsaved_edits_are_mentioned(self):
        self.fixture["documents"][0]["modified"] = True
        self._write_fixture()
        code, output, _ = run("altium", "crosscheck", *self.common)
        self.assertIn("Altium holds unsaved edits in Demo_Power.SchDoc", output)

    def test_call_runs_read_only_tools_and_refuses_the_rest_unless_allowed(self):
        code, output, _ = run("altium", "call", "proj_get_stats", *self.common)
        self.assertEqual((code, json.loads(output)["components"]), (0, 6))

        code, _, errors = run("altium", "call", "proj_annotate", *self.common)
        self.assertEqual(code, 2)
        self.assertIn("marked 'silent'", errors)
        self.assertNotIn("proj_annotate", [call["tool"] for call in self._calls()])

        code, output, _ = run("altium", "call", "proj_annotate", "--allow-write", "--arg", "order=2", "--arg", "scope=all", *self.common)
        self.assertEqual(code, 0)
        self.assertEqual(self._calls()[-1], {"tool": "proj_annotate", "arguments": {"order": 2, "scope": "all"}})

        code, _, errors = run("altium", "call", "made_up_tool", *self.common)
        self.assertEqual(code, 2)
        self.assertIn("not in eda-agent's catalogue", errors)

    def test_saving_everything_needs_its_own_permission(self):
        code, _, errors = run("altium", "call", "app_save_all", "--allow-write", *self.common)
        self.assertEqual(code, 2)
        self.assertIn("including the person's own unsaved work", errors)
        self.assertNotIn("app_save_all", [call["tool"] for call in self._calls()])

    def test_arguments_must_be_a_json_object(self):
        code, _, errors = run("altium", "call", "proj_get_stats", "--args", "[1, 2]", *self.common)
        self.assertEqual(code, 2)
        self.assertIn("JSON object", errors)

    def test_start_runs_eda_agents_own_relaunch(self):
        code, output, _ = run("altium", "start", *self.common)
        self.assertEqual(code, 0)
        self.assertIn("Asked Altium", output)
        self.assertIn("The loop answers", output)

    def test_style_check_sends_the_exported_rules_and_reports_findings(self):
        examples = [corpus.extract_project(make_project(self.folder / "examples", name), name.lower()) for name in ("A", "B", "C", "D", "E")]
        proposals = mine(examples)
        approved = profile.empty_profile()
        profile.approve(approved, proposals, ["SCH.COMP.PARAMETERS@R", "SCH.POWER.GROUND_STYLE"], by="Behnam")
        profile.save_profile(approved, self.folder / "profile.json", self.folder / "profile.md")
        self.fixture["findings"] = [{"check": "SCH.COMP.PARAMETERS-R", "level": "error", "object": "R7", "message": "Tolerance is empty or missing"}]
        self._write_fixture()

        code, output, _ = run("altium", "style-check", *self.common)
        self.assertEqual(code, 3)
        self.assertIn("[error] SCH.COMP.PARAMETERS@R: 1 object(s)", output)
        self.assertIn("R7: Tolerance is empty or missing", output)
        self.assertIn("1 of 2 rule(s) can be measured live", output)

        sent = next(call for call in self._calls() if call["tool"] == "design_check_company_rules")["arguments"]["rules"]
        kinds = {check["profile_rule"]: check["check"] for check in sent["checks"]}
        self.assertEqual(kinds, {"SCH.COMP.PARAMETERS@R": "params_present", "SCH.POWER.GROUND_STYLE": "note"})

    def test_style_check_without_rules_says_so(self):
        code, _, errors = run("altium", "style-check", *self.common)
        self.assertEqual(code, 1)
        self.assertIn("nothing is approved yet", errors)


class ExportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(tempfile.mkdtemp())
        examples = [corpus.extract_project(make_project(root, name), name.lower()) for name in ("A", "B", "C", "D", "E")]
        cls.proposals = mine(examples)
        cls.candidates = {candidate["id"]: candidate for candidate in cls.proposals["candidates"]}

    def _approved(self, *identifiers):
        approved = profile.empty_profile()
        profile.approve(approved, self.proposals, identifiers, by="Behnam")
        return approved["rules"]

    def test_rules_with_a_live_equivalent_become_checks(self):
        rules_file, sources = export.to_eda_agent_rules(
            self._approved("SCH.COMP.PARAMETERS@R", "SCH.COMP.PREFIX_BY_SYMBOL", "SCH.COMP.VALUE_FORMAT@R", "SCH.NET_LABEL.CASE", "PCB.RULE.CLEARANCE.GAP")
        )
        checks = {check["profile_rule"]: check for check in rules_file["checks"]}

        parameters = checks["SCH.COMP.PARAMETERS@R"]
        self.assertEqual((parameters["check"], parameters["level"], parameters["only"]), ("params_present", "error", {"prefixes": ["R"]}))
        self.assertEqual(parameters["parameters"], ["Package", "Tolerance", "Type", "Value"])

        prefixes = checks["SCH.COMP.PREFIX_BY_SYMBOL"]
        self.assertEqual(prefixes["check"], "prefix_for_symbol")
        self.assertIn({"symbol": "^Resistor\\ SMD$", "prefixes": ["R"]}, prefixes["map"])
        self.assertTrue(all(re.search(entry["symbol"], entry["symbol"][1:-1].replace("\\", "")) for entry in prefixes["map"]))

        values = checks["SCH.COMP.VALUE_FORMAT@R"]
        self.assertEqual((values["check"], values["parameter"]), ("param_matches", "Value"))
        self.assertTrue(re.fullmatch(values["pattern"], "10K"))
        self.assertFalse(re.fullmatch(values["pattern"], "10kΩ"))

        self.assertEqual(checks["SCH.NET_LABEL.CASE"]["pattern"], "[^a-z]+")
        clearance = checks["PCB.RULE.CLEARANCE.GAP"]
        self.assertEqual((clearance["check"], clearance["kind"], clearance["at_least"]), ("board_rule_present", "clearance", {"Gap": "0.254mm"}))
        self.assertEqual(sources["PCB.RULE.CLEARANCE.GAP"], "PCB.RULE.CLEARANCE.GAP")

    def test_other_rules_become_notes_with_their_statement(self):
        rules_file, _ = export.to_eda_agent_rules(self._approved("SCH.POWER.GROUND_STYLE", "SCH.COMP.COMMENT@R"))
        self.assertEqual(
            [(check["check"], check["level"], check["text"]) for check in rules_file["checks"]],
            [
                ("note", "note", "[R components] The Comment field is: =Value+Tolerance."),
                ("note", "note", "Ground nets use the power port style: power_ground."),
            ],
        )
        self.assertEqual(export.summarize(rules_file), {"checks": 2, "measured": 0, "notes": 2})

    def test_only_decided_rules_unless_candidates_are_asked_for(self):
        undecided = list(self.proposals["candidates"])
        nothing, _ = export.to_eda_agent_rules(undecided)
        self.assertEqual(nothing["checks"], [])
        trial, _ = export.to_eda_agent_rules(undecided, include_candidates=True)
        self.assertEqual(len(trial["checks"]), len(undecided))
        self.assertEqual({check["level"] for check in trial["checks"]}, {"warning", "note"})
        rejected = profile.empty_profile()
        profile.reject(rejected, self.proposals, ["SCH.POWER.GROUND_STYLE"], by="Behnam")
        self.assertEqual(export.to_eda_agent_rules(rejected["rules"], include_candidates=True)[0]["checks"], [])

    def test_the_file_is_one_eda_agent_accepts(self):
        rules_file, sources = export.to_eda_agent_rules(list(self.proposals["candidates"]), include_candidates=True)
        self.assertTrue(re.fullmatch(r"[A-Za-z0-9_-]{1,64}", rules_file["name"]))
        identifiers = [check["id"] for check in rules_file["checks"]]
        self.assertEqual(len(identifiers), len(set(identifiers)))
        for identifier in identifiers:
            self.assertTrue(re.fullmatch(r"[A-Za-z0-9_.-]{1,40}", identifier), identifier)
        self.assertEqual(set(sources), set(identifiers))
        try:
            from eda_agent.design.company_rules import problems_in
        except ImportError:
            return  # eda-agent is not installed for this interpreter; the shape checks above still ran
        self.assertEqual(problems_in(rules_file), [])

    def test_long_ids_are_shortened_and_stay_distinct(self):
        first = export.check_id("PCB.RULE.POLYGONCONNECT.SMDPAD_RELIEFCONDUCTORWIDTH@L4")
        second = export.check_id("PCB.RULE.POLYGONCONNECT.SMDPAD_RELIEFCONDUCTORWIDTH@L2")
        self.assertEqual((len(first), len(second)), (40, 40))
        self.assertNotEqual(first, second)
        self.assertEqual(export.check_id("SCH.COMP.PARAMETERS@R"), "SCH.COMP.PARAMETERS-R")

    def test_export_command_writes_a_policy_folder(self):
        folder = Path(tempfile.mkdtemp())
        common = ["--workspace", str(folder / "workspace"), "--profile", str(folder / "profile.json")]
        code, _, errors = run("style", "export", *common)
        self.assertEqual(code, 1)
        self.assertIn("no approved rule yet", errors)

        approved = profile.empty_profile()
        profile.approve(approved, self.proposals, ["SCH.COMP.PARAMETERS@R", "SCH.POWER.GROUND_STYLE"], by="Behnam")
        profile.save_profile(approved, folder / "profile.json", folder / "profile.md")
        code, output, _ = run("style", "export", "--name", "my_style", *common)
        self.assertEqual(code, 0)
        self.assertIn("2 rule(s) exported: 1 measured by eda-agent, 1 given to the agent as guidance.", output)
        written = json.loads((folder / "workspace" / "eda-agent-policy" / "rules" / "my_style.json").read_text(encoding="utf-8"))
        self.assertEqual(written["name"], "my_style")
        self.assertIn("EDA_AGENT_POLICY_DIR", output)


class SheetCatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(tempfile.mkdtemp())
        cls.projects = [
            corpus.extract_project(make_project(root, "Alpha"), "alpha"),
            corpus.extract_project(make_project(root, "Beta"), "beta"),
        ]
        cls.catalog = sheets.build_sheet_catalog(cls.projects)
        cls.power = sheets.get_sheet(cls.catalog, "alpha:Alpha_Power")

    def test_function_words_drop_the_project_code(self):
        self.assertEqual(sheets.function_words("ACME_CB_Power", "ACME_CB_"), ["power"])
        self.assertEqual(sheets.function_words("USB_to_UART"), ["usb", "to", "uart"])
        self.assertEqual(sheets.function_words("XB100C_RS-485", "XB100C_"), ["rs", "485"])
        self.assertEqual(sheets.function_words("OctoSPIFlash"), ["octo", "spiflash"])

    def test_every_sheet_is_described(self):
        self.assertEqual(len(self.catalog["sheets"]), 4)
        power = self.power
        self.assertEqual((power["size"], power["template"], power["components"], power["top_sheet"]), ("A4", "A4_Temp.SchDot", 6, False))
        self.assertEqual((power["rails"], power["grounds"]), (["+3.3V", "+5V"], ["GND"]))
        self.assertEqual(power["ports"], [{"name": "PWR_EN", "io": "output", "harness": ""}])
        self.assertEqual([(part["designator"], part["part"], part["kind"], part["pins"]) for part in power["parts"]], [("U1", "TPS5430DDA", "ic", 5)])
        self.assertEqual(power["symbols"], ["U_Alpha_Power"])
        self.assertTrue(power["source_path"].endswith(os.path.join("Alpha", "Schematics", "Alpha_Power.SchDoc")))
        self.assertTrue(Path(power["source_path"]).exists())
        self.assertEqual(power["libraries"]["Resistor.SchLib"], 2)

    def test_top_sheets_are_marked_and_left_out_of_searches(self):
        top = sheets.get_sheet(self.catalog, "alpha:Alpha_BlockDiagram")
        self.assertTrue(top["top_sheet"])
        self.assertEqual([sheet["id"] for sheet in sheets.find_sheets(self.catalog, "alpha")], ["alpha:Alpha_Power"])
        self.assertEqual(len(sheets.find_sheets(self.catalog, "alpha", include_top=True)), 2)

    def test_search_by_function_part_and_port(self):
        self.assertEqual([sheet["id"] for sheet in sheets.find_sheets(self.catalog, "power")], ["alpha:Alpha_Power", "beta:Beta_Power"])
        self.assertEqual(len(sheets.find_sheets(self.catalog, "tps5430 buck")), 2)
        self.assertEqual(len(sheets.find_sheets(self.catalog, "pwr_en")), 2)
        self.assertEqual(sheets.find_sheets(self.catalog, "rs485"), [])

    def test_description_says_how_to_reuse(self):
        text = sheets.render_sheet(self.power)
        self.assertIn("### Alpha_Power  (project alpha)", text)
        self.assertIn("PWR_EN (output)", text)
        self.assertIn("U1     TPS5430DDA  (5 pins)", text)
        self.assertIn("proj_import_document", text)

    def test_commands(self):
        root = Path(tempfile.mkdtemp())
        make_project(root / "examples", "Alpha")
        common = ["--workspace", str(root / "workspace"), "--profile", str(root / "profile.json")]
        code, _, errors = run("sheets", "find", "power", *common)
        self.assertEqual(code, 1)
        self.assertIn("sheets build", errors)
        run("corpus", "build", str(root / "examples"), *common)
        code, output, _ = run("sheets", "build", *common)
        self.assertIn("2 sheet(s) from 1 project(s), 1 of them function sheets.", output)
        code, output, _ = run("sheets", "find", "buck", *common)
        self.assertIn("alpha:Alpha_Power", output)
        code, output, _ = run("sheets", "show", "alpha:Alpha_Power", *common)
        self.assertIn("re-check every value", output)
        code, _, errors = run("sheets", "show", "alpha:Nope", *common)
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
