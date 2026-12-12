"""The guarded steps on a live board, with the bridge played by the test."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from hwdesign import live_safe

from .builders import _text_records, build_compound_file

WHOLE = {"Board6/Data": b"board" * 10, "Rules6/Data": b"rules" * 10, "Tracks6/Data": b"t" * 500, "Vias6/Data": b"v" * 80, "Texts6/Data": b"x" * 300}


def write_board(path: Path, streams=None, older: bool = False) -> Path:
    path.write_bytes(build_compound_file(dict(WHOLE if streams is None else streams)))
    if older:
        stamp = path.stat().st_mtime - 100
        os.utime(path, (stamp, stamp))
    return path


class PlayedAltium:
    """Answers the few requests the guarded steps make. ``on_save`` is what File > Save does to the file."""

    def __init__(self, board: Path, on_save=None, rules=None, dialogs=None, active=None):
        self.board = board
        self.on_save = on_save
        self.rules = rules if rules is not None else [{"name": "Clearance", "descriptor": "Clearance (Gap=0.254mm)"}]
        self.dialogs = list(dialogs or [])
        self.active = active or str(board)
        self.requests = []
        self.vias_lost = 0
        self.after_menu = ""
        self.after_close = ""
        self.menu_refused = False
        self.executed = False
        self.pictures = []

    def call(self, tool, arguments=None, timeout=120.0):
        self.requests.append((tool, arguments or {}))
        if tool == "app_get_active_document":
            return {"file_path": self.active, "modified": False}
        if tool == "pcb_get_design_rules":
            return {"rules": self.rules}
        if tool == "app_list_open_dialogs":
            return {"dialogs": self.dialogs}
        if tool == "app_menu" and arguments["args"]["menu_path"] == "File|Save":
            if self.on_save:
                self.on_save(self.board)
            return {"ran": True}
        if tool == "app_menu":
            if self.menu_refused:
                return {"ok": False, "reason": "UI automation is disabled"}
            title = self.after_menu.pop(0) if isinstance(self.after_menu, list) else self.after_menu      # a list: one title for each press
            self.dialogs = [{"title": title}]
            return {"opened": True}
        if tool == "app_press_dialog_button":
            if arguments["button_caption"] == "Execute Changes":
                self.executed = bool(arguments.get("allow_irreversible"))                                # the change order stays open, ticked
                return {"pressed": self.executed}
            self.dialogs = [{"title": self.after_close}] if self.after_close else []
            self.after_close = ""
            return {"pressed": True}
        if tool == "app_screenshot":
            self.pictures.append((arguments["dialog_title"], arguments["path"], self.executed))
            return {"ok": True, "path": arguments["path"]}
        if tool == "pcb_run_drc":
            return [{"violation_count": 3, "report_stopped_at_limit": False, "drc_confirmed": True,
                     "report_rules": [{"rule": "Clearance Constraint", "violations": 2}, {"rule": "Un-Routed Net", "violations": 1}, {"rule": "Width", "violations": 0}]}]
        if tool == "pcb_place_vias":
            return {"placed": len(arguments["vias"]) - self.vias_lost, "failed": 0}
        return {"placed": len((arguments or {}).get("tracks", []))}

    def tools(self):
        return [tool for tool, _arguments in self.requests]


def nothing(_seconds):
    return None


class GuardTests(unittest.TestCase):
    def test_tools_that_must_not_be_used_are_refused(self):
        sent = []
        call = live_safe.guarded(lambda tool, arguments, timeout: sent.append(tool) or {"ok": True})
        self.assertEqual(call("pcb_run_drc"), {"ok": True})
        for tool in ("pcb_set_text_visibility", "app_save_all", "lib_add_footprint_pads"):
            with self.assertRaises(live_safe.Refused):
                call(tool, {})
        self.assertEqual(sent, ["pcb_run_drc"])

    def test_a_long_list_is_sent_in_parts(self):
        sizes = []

        def call(tool, arguments, timeout):
            sizes.append(len(arguments["items"]))
            return {"items": [{"success": True, "matched": 1}] * (len(arguments["items"]) - 1) + [{"success": True, "matched": 0}]}

        outcome = live_safe.send_in_batches(call, "obj_modify", "items", [{"n": index} for index in range(95)], size=40)
        self.assertEqual((sizes, outcome["sent"]), ([40, 40, 15], 95))
        self.assertEqual([index for index, _what in outcome["problems"]], [39, 79, 94])    # an item that matched nothing is a problem


class SaveTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.board = write_board(self.folder / "Board.PcbDoc", older=True)
        self.copies = self.folder / "copies"

    def test_a_whole_save_is_kept_as_a_dated_copy(self):
        altium = PlayedAltium(self.board, on_save=lambda path: write_board(path, dict(WHOLE, **{"Tracks6/Data": b"t" * 900})))
        result = live_safe.save_board(altium.call, self.board, self.copies, label="routed", sleep=nothing)
        self.assertTrue(result["saved"], result)
        self.assertTrue(Path(result["copy"]).name.endswith("_routed.PcbDoc"))
        self.assertEqual(altium.tools()[:3], ["app_get_active_document", "pcb_get_design_rules", "app_menu"])
        self.assertNotIn("app_save_document", altium.tools())

    def test_a_truncated_save_is_not_a_save(self):
        cut = {name: data for name, data in WHOLE.items() if name in ("Board6/Data", "Tracks6/Data")}      # the save stopped at the rules
        altium = PlayedAltium(self.board, on_save=lambda path: write_board(path, cut))
        result = live_safe.save_board(altium.call, self.board, self.copies, sleep=nothing)
        self.assertFalse(result["saved"])
        self.assertIn("stream Rules6/Data is missing or empty", result["reason"])
        self.assertIn("stream Vias6/Data was there before the save and is gone", result["reason"])
        self.assertFalse(self.copies.exists())

    def test_what_else_stops_a_save(self):
        result = live_safe.save_board(PlayedAltium(self.board, active="D:/other/Sheet.SchDoc").call, self.board, sleep=nothing)
        self.assertIn("not the board", result["reason"])
        broken = PlayedAltium(self.board, rules=[{"name": "PolygonConnect", "descriptor": ""}])
        result = live_safe.save_board(broken.call, self.board, sleep=nothing)
        self.assertIn("PolygonConnect", result["reason"])
        self.assertNotIn("app_menu", broken.tools())                                # the save is not even tried
        result = live_safe.save_board(PlayedAltium(self.board).call, self.board, wait=2, sleep=nothing)
        self.assertEqual(result["reason"], "the file did not get newer")
        asking = PlayedAltium(self.board, on_save=write_board, dialogs=[{"title": "Error", "message": "Cannot save"}])
        self.assertIn("a dialog is open after the save: Error: Cannot save", live_safe.save_board(asking.call, self.board, sleep=nothing)["reason"])

    def test_the_file_is_judged_against_what_it_held(self):
        before = live_safe.stream_sizes(self.board)
        self.assertEqual(live_safe.board_file_problems(self.board, before), [])
        write_board(self.board, dict(WHOLE, **{"Vias6/Data": b""}))
        self.assertEqual(live_safe.board_file_problems(self.board, before), ["stream Vias6/Data held 80 bytes before the save and is empty"])
        self.assertEqual(live_safe.board_file_problems(self.board, before, emptied=["Vias6/Data"]), [])
        self.board.write_bytes(b"not a compound file")
        self.assertTrue(live_safe.board_file_problems(self.board)[0].startswith("the file cannot be read"))

    def test_models_stored_once_and_marks_of_the_rule_check_are_no_loss(self):
        models = [{"ID": "{A}", "NAME": "header.step"}, {"ID": "{B}", "NAME": "header.step"}, {"ID": "{C}", "NAME": "chip.step"}]
        marks = {"TSilkToSilkClearanceViolation/Data": b"m" * 40, "TSilkToSolderMaskClearanceViola/Header": b"m" * 4}
        held = dict(WHOLE, **{"Models/Data": _text_records(models), "Models/0": b"a" * 90, "Models/1": b"a" * 90, "Models/2": b"c" * 50}, **marks)
        write_board(self.board, held)
        before = live_safe.stream_sizes(self.board)
        # Altium found the two equal models and stored one; the rule check was clean, so its marks were left out
        merged = dict(WHOLE, **{"Models/Data": _text_records(models[1:]), "Models/0": b"a" * 90, "Models/1": b"c" * 50})
        write_board(self.board, merged)
        self.assertEqual(live_safe.board_file_problems(self.board, before), [])
        # a save that stopped among the models: the table lists three, one stream is there
        write_board(self.board, dict(WHOLE, **{"Models/Data": _text_records(models), "Models/0": b"a" * 90, "Models/1": b""}))
        self.assertEqual(live_safe.board_file_problems(self.board, before),
                         ["the table of embedded models lists 3 and 2 of them are missing or empty: Models/1, Models/2"])
        write_board(self.board, {name: data for name, data in held.items() if name != "Texts6/Data"})   # any other stream is still missed
        self.assertEqual(live_safe.board_file_problems(self.board, before), ["stream Texts6/Data was there before the save and is gone"])

    def test_old_copies_are_thinned(self):
        for round_number in range(4):
            stamp = self.board.stat().st_mtime - 50
            os.utime(self.board, (stamp, stamp))
            altium = PlayedAltium(self.board, on_save=write_board)
            self.assertTrue(live_safe.save_board(altium.call, self.board, self.copies, label=f"n{round_number}", keep=2, sleep=nothing)["saved"])
        self.assertEqual(len(list(self.copies.glob("*.PcbDoc"))), 2)


class ChecksTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.altium = PlayedAltium(write_board(self.folder / "Board.PcbDoc"))

    def test_the_rule_check_as_counts(self):
        report = live_safe.run_drc(self.altium.call)
        self.assertEqual((report["violations"], report["by_rule"], report["confirmed"]), (3, [("Clearance Constraint", 2), ("Un-Routed Net", 1)], True))

    def test_copper_is_placed_in_batches(self):
        payload = {"tracks": [{"x1": index} for index in range(600)], "vias": [{"x": 1}]}
        self.assertEqual(live_safe.place_copper(self.altium.call, payload), {"tracks": 600, "vias": 1})
        self.assertEqual([len(arguments.get("tracks", [])) for tool, arguments in self.altium.requests if tool == "pcb_place_tracks"], [250, 250, 100])
        with self.assertRaises(ValueError):                                         # a via that names its net as a track does would be placed without one
            live_safe.place_copper(self.altium.call, {"tracks": [], "vias": [{"x": 1, "net_name": "GND"}]})
        self.altium.vias_lost = 1
        with self.assertRaises(RuntimeError):                                       # fewer placed than sent is not passed over
            live_safe.place_copper(self.altium.call, {"tracks": [], "vias": [{"x": 1, "net": "GND"}, {"x": 2, "net": "GND"}]})

    def test_the_state_of_the_transfer(self):
        self.altium.after_menu = "Comparator Results (No Differences)"
        state = live_safe.transfer_state(self.altium.call, self.folder / "Demo.PrjPcb", sleep=nothing)
        self.assertEqual((state["state"], state["left_open"]), ("in_sync", []))
        menu = next(arguments for tool, arguments in self.altium.requests if tool == "app_menu")
        self.assertEqual(menu["args"]["menu_path"], "Design|Import Changes From Demo.PrjPcb")
        self.assertEqual(menu["args"]["expect_dialog"], "")
        self.altium.after_menu = "Engineering Change Order"
        state = live_safe.transfer_state(self.altium.call, self.folder / "Demo.PrjPcb", sleep=nothing)
        self.assertEqual(state["state"], "changes")
        pressed = [arguments["button_caption"] for tool, arguments in self.altium.requests if tool == "app_press_dialog_button"]
        self.assertEqual(pressed, ["OK", "Close"])                                  # the change order is closed, never executed
        self.altium.menu_refused = True                                             # a link without synthesised input cannot press a menu
        state = live_safe.transfer_state(self.altium.call, self.folder / "Demo.PrjPcb", sleep=nothing)
        self.assertEqual((state["state"], state["reason"]), ("not_run", "UI automation is disabled"))

    def test_the_change_order_is_photographed_before_it_is_closed(self):
        picture = self.folder / "changes.png"
        self.altium.after_menu = "Engineering Change Order"
        state = live_safe.transfer_state(self.altium.call, self.folder / "Demo.PrjPcb", sleep=nothing, picture=picture)
        self.assertEqual((state["state"], state["picture"], state["left_open"]), ("changes", str(picture), []))
        self.assertEqual(self.altium.pictures, [("Engineering Change Order", str(picture), False)])
        self.altium.after_menu = "Comparator Results (No Differences)"              # nothing to photograph
        state = live_safe.transfer_state(self.altium.call, self.folder / "Demo.PrjPcb", sleep=nothing, picture=picture)
        self.assertEqual((state["state"], state["picture"], len(self.altium.pictures)), ("in_sync", None, 1))

    def test_a_transfer_is_executed_and_compared_again(self):
        picture = self.folder / "executed.png"
        self.altium.after_menu = ["Engineering Change Order", "Comparator Results (No Differences)"]
        outcome = live_safe.execute_transfer(self.altium.call, self.folder / "Demo.PrjPcb", picture=picture, sleep=nothing)
        self.assertEqual((outcome["executed"], outcome["state"], outcome["left_open"], outcome["picture"]), (True, "in_sync", [], str(picture)))
        pressed = [(arguments["button_caption"], arguments.get("allow_irreversible", False))
                   for tool, arguments in self.altium.requests if tool == "app_press_dialog_button"]
        self.assertEqual(pressed, [("Execute Changes", True), ("Close", False), ("OK", False)])
        self.assertEqual(self.altium.pictures, [("Engineering Change Order", str(picture), True)])     # taken after the execution: it shows the ticks

    def test_a_transfer_with_nothing_to_do_or_with_a_question(self):
        self.altium.after_menu = "Comparator Results (No Differences)"
        outcome = live_safe.execute_transfer(self.altium.call, self.folder / "Demo.PrjPcb", sleep=nothing)
        self.assertEqual((outcome["executed"], outcome["state"]), (False, "in_sync"))
        self.assertFalse(self.altium.executed)
        self.altium.after_menu = "Engineering Change Order"
        self.altium.after_close = "Confirm"                                         # something asked a question after the change order
        outcome = live_safe.execute_transfer(self.altium.call, self.folder / "Demo.PrjPcb", sleep=nothing)
        self.assertEqual((outcome["executed"], outcome["state"], outcome["left_open"]), (True, "unknown", ["Confirm"]))
        self.altium.menu_refused = True
        outcome = live_safe.execute_transfer(self.altium.call, self.folder / "Demo.PrjPcb", sleep=nothing)
        self.assertEqual((outcome["executed"], outcome["state"], outcome["reason"]), (False, "not_run", "UI automation is disabled"))


if __name__ == "__main__":
    unittest.main()
