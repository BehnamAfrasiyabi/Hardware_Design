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

    def test_the_list_of_open_connections_may_become_empty(self):
        write_board(self.board, dict(WHOLE, **{"Connections6/Data": b"c" * 40}))     # one pad was not reached by its pour
        before = live_safe.stream_sizes(self.board)
        write_board(self.board, dict(WHOLE, **{"Connections6/Data": b""}))           # poured again: everything is connected
        self.assertEqual(live_safe.board_file_problems(self.board, before), [])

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


class PlayedTracks:
    """A board in front that holds routed tracks: answers what ``pours_held`` and ``match_tracks`` ask of the bridge."""

    ORIGIN = (1000.0, 2000.0)      # mil: Altium gives absolute places, the plan is counted from the board origin

    def __init__(self, tracks, repour="always"):
        self.rows = [self.row(*track) for track in tracks]
        self.repour = repour
        self.pours = ["Bottom Layer-GND", "Top Layer-GND"]
        self.requests = []
        self.miscount = 0

    def row(self, net, layer, start, end, width=0.3):
        return {"Net": net, "Layer": layer, "X1": start[0] / 0.0254 + self.ORIGIN[0], "Y1": start[1] / 0.0254 + self.ORIGIN[1],
                "X2": end[0] / 0.0254 + self.ORIGIN[0], "Y2": end[1] / 0.0254 + self.ORIGIN[1], "Width": width / 0.0254}

    def call(self, tool, arguments=None, timeout=120.0):
        arguments = arguments or {}
        self.requests.append((tool, arguments))
        if tool == "pcb_polygon_repour_mode":
            if arguments["mode"]:
                self.repour = arguments["mode"]
            return {"mode": self.repour}
        if tool == "pcb_get_polygons":
            return {"polygons": [{"index": index, "name": name} for index, name in enumerate(self.pours)], "count": len(self.pours)}
        if tool == "pcb_repour_polygons":
            known = [name for name in arguments["names"] if name in self.pours]
            missing = [name for name in arguments["names"] if name not in self.pours]
            return {"repoured": bool(known) and not missing, "polygons": len(known), "rebuilt": len(known), "failed": 0, "not_found": missing}
        if tool == "obj_query":
            return {"objects": [dict(row) for row in self.rows]}
        if tool == "obj_delete":
            wanted = dict(part.split("=") for part in arguments["items"][0]["filter"].split("|"))
            kept = [row for row in self.rows if not (row["Net"] == wanted["Net"] and row["Layer"] == wanted["Layer"])]
            deleted = len(self.rows) - len(kept)
            self.rows = kept
            return {"results": [{"deleted": deleted - self.miscount}]}
        if tool == "pcb_place_tracks":
            for row in arguments["tracks"]:
                self.rows.append({"Net": row["net_name"], "Layer": row["layer"], "X1": row["x1"], "Y1": row["y1"], "X2": row["x2"], "Y2": row["y2"], "Width": row["width"]})
            return {"placed": len(arguments["tracks"])}
        raise AssertionError(f"not expected: {tool}")

    def tools(self):
        return [tool for tool, _arguments in self.requests]

    def copper(self):
        return sorted(live_safe.track_key(row["net"], row["layer"], row["start"], row["end"], row["width"]) for row in live_safe.free_tracks(self.call, self.ORIGIN))


def planned(net, layer, start, end, width=0.3):
    return {"net": net, "layer": layer, "start": start, "end": end, "width": width}


class PlanOnTheBoardTests(unittest.TestCase):
    def test_pours_are_held_while_a_plan_is_drawn_and_set_back(self):
        altium = PlayedTracks([])
        with live_safe.pours_held(altium.call) as found:
            self.assertEqual((found, altium.repour), ("always", "never"))
        self.assertEqual(altium.repour, "always")
        self.assertEqual([arguments["mode"] for _tool, arguments in altium.requests], ["", "never", "always"])
        with self.assertRaises(ValueError):                                         # also when the work inside fails
            with live_safe.pours_held(altium.call):
                raise ValueError("a step of the plan failed")
        self.assertEqual(altium.repour, "always")
        quiet = PlayedTracks([], repour="never")                                    # already held: nothing is changed, nothing set back
        with live_safe.pours_held(quiet.call) as found:
            self.assertEqual(found, "never")
        self.assertEqual([arguments["mode"] for _tool, arguments in quiet.requests], [""])

    def test_pours_are_poured_again_one_at_a_time(self):
        altium = PlayedTracks([])
        rows = live_safe.repour(altium.call)
        self.assertEqual([(row["name"], row["rebuilt"]) for row in rows], [("Bottom Layer-GND", 1), ("Top Layer-GND", 1)])
        asked = [arguments["names"] for tool, arguments in altium.requests if tool == "pcb_repour_polygons"]
        self.assertEqual(asked, [["Bottom Layer-GND"], ["Top Layer-GND"]])           # never two pours in one request
        self.assertEqual(len(live_safe.repour(altium.call, ["Top Layer-GND"])), 1)
        with self.assertRaises(RuntimeError) as raised:
            live_safe.repour(altium.call, ["Top Layer-GND", "Top Layer-VCC"])
        self.assertIn("Top Layer-VCC was not poured again", str(raised.exception))

    def test_the_same_track_either_way_round(self):
        self.assertEqual(live_safe.track_key("A", "TopLayer", (1.0, 2.0), (3.0, 2.0), 0.3), live_safe.track_key("A", "TopLayer", (3.0, 2.0004), (1.0, 2.0), 0.3))
        self.assertNotEqual(live_safe.track_key("A", "TopLayer", (1.0, 2.0), (3.0, 2.0), 0.3), live_safe.track_key("A", "BottomLayer", (1.0, 2.0), (3.0, 2.0), 0.3))

    def test_the_tracks_in_front_are_read_from_the_board_origin(self):
        altium = PlayedTracks([("A", "TopLayer", (10.0, 5.0), (20.0, 5.0)), ("", "TopOverlay", (1.0, 1.0), (2.0, 1.0), 0.15)])
        self.assertEqual(live_safe.free_tracks(altium.call, altium.ORIGIN), [planned("A", "TopLayer", (10.0, 5.0), (20.0, 5.0))])     # copper layers only
        query = altium.requests[0][1]
        self.assertEqual((query["object_type"], query["filter"], query["limit"]), ("eTrackObject", "InComponent=false|InPolygon=false", 0))

    def test_the_tracks_of_a_planned_board_in_the_form_the_bridge_is_compared_with(self):
        from hwdesign.altium import pcbgeom

        from .test_review_brief_flow import make_board

        def piece(net, layer, start, end, component=-1, in_polygon=False):
            return pcbgeom.Track(net=net, layer=layer, start=start, end=end, width=0.3, component=component, in_polygon=in_polygon, keepout=False)

        board = make_board()
        board.tracks += [
            piece("A", 1, (10.0, 5.0), (20.0, 5.0)), piece("A", 32, (1.0, 1.0), (5.0, 1.0)),
            piece("", 33, (1.0, 2.0), (5.0, 2.0)),                                   # silkscreen
            piece("GND", 1, (2.0, 2.0), (3.0, 2.0), in_polygon=True),                # a piece of a pour
            piece("A", 1, (7.0, 7.0), (8.0, 7.0), component=0),                      # copper of a footprint
        ]
        self.assertEqual(live_safe.wanted_tracks(board), [planned("A", "TopLayer", (10.0, 5.0), (20.0, 5.0)), planned("A", "BottomLayer", (1.0, 1.0), (5.0, 1.0))])

    def test_a_net_that_holds_a_track_too_many_is_taken_up_whole_and_drawn_again(self):
        altium = PlayedTracks([
            ("A", "TopLayer", (10.0, 5.0), (20.0, 5.0)),                             # stays
            ("A", "TopLayer", (20.0, 5.0), (20.5, 5.5)),                             # a small step the plan no longer holds
            ("A", "BottomLayer", (1.0, 1.0), (5.0, 1.0)),                            # the same net on the other layer: as planned
            ("B", "TopLayer", (10.0, 8.0), (15.0, 8.0)),                             # only a piece is missing
            ("", "TopLayer", (30.0, 1.0), (31.0, 1.0)),                              # without a net: not touched
        ])
        wanted = [
            planned("A", "TopLayer", (20.0, 5.0), (10.0, 5.0)),                      # the other way round: the same track
            planned("A", "TopLayer", (20.0, 5.0), (25.0, 5.0)),
            planned("A", "BottomLayer", (1.0, 1.0), (5.0, 1.0)),
            planned("B", "TopLayer", (10.0, 8.0), (15.0, 8.0)),
            planned("B", "TopLayer", (15.0, 8.0), (17.0, 10.0)),
        ]
        outcome = live_safe.match_tracks(altium.call, altium.ORIGIN, wanted)
        self.assertEqual(outcome, {"done": True, "groups_taken_up": 1, "tracks_taken_up": 2, "tracks_placed": 3, "only_on_board": 0, "only_in_plan": 0})
        deletes = [arguments["items"][0]["filter"] for tool, arguments in altium.requests if tool == "obj_delete"]
        self.assertEqual(deletes, ["Net=A|Layer=TopLayer|InComponent=false|InPolygon=false"])      # one request for the net on that layer
        expected = sorted(live_safe.track_key(row["net"], row["layer"], row["start"], row["end"], row["width"]) for row in wanted)
        self.assertEqual([key for key in altium.copper() if key[0]], expected)
        self.assertEqual(len([row for row in altium.rows if not row["Net"]]), 1)
        again = live_safe.match_tracks(altium.call, altium.ORIGIN, wanted)           # the board holds the plan: nothing is done
        self.assertEqual((again["done"], again["groups_taken_up"], again["tracks_placed"]), (True, 0, 0))

    def test_the_work_stops_at_its_time_and_goes_on_from_the_board_as_it_is(self):
        altium = PlayedTracks([("A", "TopLayer", (10.0, 5.0), (20.0, 5.0)), ("B", "TopLayer", (10.0, 8.0), (15.0, 8.0))])
        wanted = [planned("A", "TopLayer", (10.0, 6.0), (20.0, 6.0)), planned("B", "TopLayer", (10.0, 9.0), (15.0, 9.0)), planned("C", "TopLayer", (1.0, 1.0), (2.0, 1.0))]
        ticks = iter(range(0, 10000, 100))                                           # every look at the clock is 100 s later
        first = live_safe.match_tracks(altium.call, altium.ORIGIN, wanted, budget=150.0, clock=lambda: next(ticks))
        self.assertEqual((first["done"], first["groups_taken_up"], first["only_on_board"], first["only_in_plan"]), (False, 1, 1, 2))
        second = live_safe.match_tracks(altium.call, altium.ORIGIN, wanted)
        self.assertEqual((second["done"], second["groups_taken_up"], second["tracks_placed"], second["only_on_board"], second["only_in_plan"]), (True, 1, 2, 0, 0))

    def test_a_count_that_does_not_fit_stops_the_work(self):
        altium = PlayedTracks([("A", "TopLayer", (10.0, 5.0), (20.0, 5.0)), ("A", "TopLayer", (20.0, 5.0), (20.5, 5.5))])
        altium.miscount = 1                                                          # the bridge says it took up one track fewer than were counted
        with self.assertRaises(RuntimeError) as raised:
            live_safe.match_tracks(altium.call, altium.ORIGIN, [planned("A", "TopLayer", (10.0, 5.0), (20.0, 5.0))])
        self.assertIn("1 tracks were taken up where 2 had been counted", str(raised.exception))
        self.assertNotIn("pcb_place_tracks", altium.tools())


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
