"""Reading the engineer's database library without getting in Altium's way.

Altium opens an Excel database through the ACE driver, which cannot open a
workbook another program has open. These tests keep three promises: the
reader never holds the workbook, a search says when the workbook has changed
since it was indexed, and a call that would make Altium open a workbook
someone is holding is refused before it is sent.
"""

import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from hwdesign import filelock, library, live
from hwdesign.altium.dblib import read_dblib
from hwdesign.xlsx import Workbook

from .builders import write_xlsx
from .test_cli_mcp import run

FAKE_SERVER = Path(__file__).resolve().parent / "fake_eda_agent.py"
ON_WINDOWS = sys.platform == "win32"

HEADER = ["PartNumber", "Value", "Package", "Library Ref", "Footprint Ref"]
RESISTORS = [HEADER] + [[f"R-{index}", f"{index}k", "0603", "Resistor", "0603_R"] for index in range(1, 41)]


def write_library(folder: Path, name: str = "Parts", data_source: str = "") -> Path:
    """A workbook and the DbLib that points at it; returns the DbLib."""
    database = write_xlsx(folder / f"{name}.xlsx", {"Resistors": RESISTORS})
    link = folder / f"{name}.DbLib"
    link.write_text(
        "[DatabaseLinks]\n"
        f'ConnectionString=Provider=Microsoft.ACE.OLEDB.12.0;Data Source={data_source or database};Extended Properties="Excel 8.0;HDR=Yes;IMEX=1"\n'
        f"LibraryDatabasePath={database}\nLibraryDatabaseType=Microsoft Excel\n"
        "[Table1]\nTableName=Resistors$\nEnabled=True\n",
        encoding="utf-8",
    )
    return link


class SnapshotTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.database = write_xlsx(self.folder / "Parts.xlsx", {"Resistors": RESISTORS})

    def test_a_half_read_workbook_does_not_hold_the_file(self):
        # The case that went wrong in practice: a row iterator left unfinished.
        workbook = Workbook(self.database)
        rows = workbook.rows("Resistors")
        self.assertEqual(next(rows), HEADER)
        self.assertEqual(filelock.holders(self.database), [])
        # Windows refuses to rename a file that a reader holds open.
        moved = self.database.with_name("Moved.xlsx")
        os.replace(self.database, moved)
        os.replace(moved, self.database)
        self.assertEqual(next(rows)[0], "R-1")
        workbook.close()

    def test_the_snapshot_does_not_follow_later_changes(self):
        workbook = Workbook(self.database)
        write_xlsx(self.database, {"Resistors": [HEADER]})
        self.assertEqual(len(list(workbook.rows("Resistors"))), len(RESISTORS))

    @unittest.skipUnless(ON_WINDOWS, "the Restart Manager is a Windows service")
    def test_holders_names_the_process_that_has_the_file_open(self):
        with open(self.database, "rb"):
            found = filelock.holders(self.database)
            self.assertEqual([holder["pid"] for holder in found], [os.getpid()])
            self.assertEqual(found[0]["image"].lower(), os.path.basename(sys.executable).lower())
            self.assertIn("(this process)", filelock.describe(found))
            self.assertEqual(filelock.foreign_holders(self.database), found)
        self.assertEqual(filelock.holders(self.database), [])

    def test_altium_itself_is_not_a_foreign_holder(self):
        found = [{"pid": 7, "name": "Altium Designer", "image": "X2.EXE"}, {"pid": 8, "name": "Microsoft Excel", "image": "EXCEL.EXE"}]
        with mock.patch.object(filelock, "holders", return_value=found):
            self.assertEqual(filelock.foreign_holders(self.database), [found[1]])
        self.assertEqual(filelock.describe(found), "Altium Designer, pid 7; Microsoft Excel, pid 8")

    def test_a_file_being_replaced_is_tried_again(self):
        real_open = open
        attempts = []

        def flaky_open(path, mode="r", *arguments, **options):
            attempts.append(path)
            if len(attempts) < 3:
                raise PermissionError(13, "Permission denied")
            return real_open(path, mode, *arguments, **options)

        with mock.patch("builtins.open", flaky_open), mock.patch.object(filelock.time, "sleep") as pause:
            data = filelock.read_snapshot(self.database)
        self.assertEqual(data, self.database.read_bytes())
        self.assertEqual((len(attempts), pause.call_count), (3, 2))

    def test_a_file_that_stays_locked_is_explained(self):
        with mock.patch("builtins.open", side_effect=PermissionError(13, "Permission denied")), mock.patch.object(filelock.time, "sleep"):
            with self.assertRaises(PermissionError) as raised:
                filelock.read_snapshot(self.database)
        self.assertIn("locked by another program", str(raised.exception))


class IndexFreshnessTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.workspace = self.folder / "workspace"
        self.link = write_library(self.folder)
        self.database = self.folder / "Parts.xlsx"
        library.build_index(self.link, self.workspace)
        self.common = ["--workspace", str(self.workspace), "--profile", str(self.folder / "profile.json")]

    def test_building_the_index_leaves_the_workbook_free(self):
        self.assertEqual(filelock.holders(self.database), [])
        os.replace(self.database, self.database.with_name("Moved.xlsx"))

    def test_a_fresh_index_says_nothing(self):
        state = library.index_state(self.workspace)
        self.assertEqual((state["stale"], state["note"]), (False, ""))
        self.assertNotIn("warning", library.find_parts(self.workspace, value="10k"))
        code, output, _ = run("lib", "find", "--value", "10k", *self.common)
        self.assertEqual(code, 0)
        self.assertNotIn("WARNING", output)

    def test_a_changed_workbook_is_reported_everywhere(self):
        write_xlsx(self.database, {"Resistors": RESISTORS + [["R-NEW", "47k", "0603", "Resistor", "0603_R"]]})
        state = library.index_state(self.workspace)
        self.assertTrue(state["stale"])
        self.assertIn("Parts.xlsx changed after this index was built", state["note"])
        self.assertEqual(library.find_parts(self.workspace, value="47k")["matches"], 0)
        self.assertIn("run 'lib index' again", library.find_parts(self.workspace, value="47k")["warning"])
        for command in (["lib", "find", "--value", "10k"], ["lib", "tables"], ["doctor"]):
            _code, output, _ = run(*command, *self.common)
            self.assertIn("WARNING: Parts.xlsx changed", output, command)

        library.build_index(self.link, self.workspace)
        self.assertFalse(library.index_state(self.workspace)["stale"])
        self.assertEqual(library.find_parts(self.workspace, value="47k")["matches"], 1)

    def test_a_workbook_that_moved_cannot_be_compared(self):
        os.replace(self.database, self.database.with_name("Elsewhere.xlsx"))
        state = library.index_state(self.workspace)
        self.assertIsNone(state["stale"])
        self.assertIn("cannot be compared", state["note"])

    def test_an_index_from_before_fingerprints_asks_to_be_rebuilt(self):
        connection = sqlite3.connect(str(library.index_path(self.workspace)))
        connection.execute("DELETE FROM _meta WHERE key LIKE 'database_%'")
        connection.commit()
        connection.close()
        state = library.index_state(self.workspace)
        self.assertIsNone(state["stale"])
        self.assertIn("run 'lib index' again", state["note"])


class DbLibSourceTests(unittest.TestCase):
    def test_the_file_the_connection_string_names_is_reported(self):
        folder = Path(tempfile.mkdtemp())
        link = write_library(folder)
        self.assertEqual(read_dblib(link)["connection_source"], str(folder / "Parts.xlsx"))
        self.assertEqual(live.database_files(str(link)), [str(folder / "Parts.xlsx")])

    def test_a_relative_data_source_is_taken_from_the_dblib_folder(self):
        folder = Path(tempfile.mkdtemp())
        link = write_library(folder, data_source="Parts.xlsx")
        self.assertEqual(read_dblib(link)["connection_source"], str(folder / "Parts.xlsx"))

    def test_only_whole_file_databases_that_exist_are_guarded(self):
        folder = Path(tempfile.mkdtemp())
        access = folder / "Access.DbLib"
        access.write_text(
            "[DatabaseLinks]\nConnectionString=Provider=Microsoft.ACE.OLEDB.12.0;Data Source=" + str(folder / "Parts.accdb") + "\n",
            encoding="utf-8",
        )
        (folder / "Parts.accdb").write_bytes(b"")
        self.assertEqual(live.database_files(str(access)), [])
        gone = write_library(folder, name="Gone")
        (folder / "Gone.xlsx").unlink()
        self.assertEqual(live.database_files(str(gone)), [])
        self.assertEqual(live.database_files(str(folder / "missing.DbLib")), [])
        # A file that is not a DbLib at all is left for the tool in Altium to report.
        broken = folder / "Broken.DbLib"
        broken.write_bytes(b"\x00\x01 not an ini file \xff\xfe")
        self.assertEqual(live.database_files(str(broken)), [])


class DatabaseGuardTests(unittest.TestCase):
    """Calls that make Altium open a database, against a stand-in for eda-agent."""

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.link_file = write_library(self.folder)
        self.database = self.folder / "Parts.xlsx"
        self.fixture_file = self.folder / "fixture.json"
        self.log_file = self.folder / "calls.jsonl"
        fixture = {
            "components": [],
            "pins": [],
            "libraries": [
                {"library_path": str(self.folder / "Symbols.SchLib"), "library_type": "source"},
                {"library_path": str(self.link_file), "library_type": "database"},
            ]
        }
        self.fixture_file.write_text(json.dumps(fixture), encoding="utf-8")
        environment = {
            live.EDA_AGENT_VARIABLE: f'"{sys.executable}" "{FAKE_SERVER}"',
            "FAKE_EDA_AGENT_DATA": str(self.fixture_file),
            "FAKE_EDA_AGENT_LOG": str(self.log_file),
        }
        patcher = mock.patch.dict(os.environ, environment)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.excel = [{"pid": 4242, "name": "Microsoft Excel", "image": "EXCEL.EXE"}]

    def _sent(self):
        if not self.log_file.exists():
            return []
        return [json.loads(line)["tool"] for line in self.log_file.read_text(encoding="utf-8").splitlines()]

    def _held_by(self, found):
        return mock.patch.object(filelock, "holders", side_effect=lambda path: found if Path(path) == self.database else [])

    def test_a_free_workbook_lets_the_call_through(self):
        with live.AltiumLink() as link:
            self.assertTrue(link.call("lib_dblib_info", {"library_path": str(self.link_file)})["connected"])
        self.assertEqual(self._sent(), ["lib_dblib_info"])

    def test_a_held_workbook_stops_the_call_before_it_is_sent(self):
        with self._held_by(self.excel), live.AltiumLink() as link:
            with self.assertRaises(live.LiveError) as raised:
                link.call("lib_dblib_info", {"library_path": str(self.link_file)})
        message = str(raised.exception)
        self.assertIn("lib_dblib_info was not sent", message)
        self.assertIn("Microsoft Excel, pid 4242", message)
        self.assertIn(str(self.database), message)
        self.assertEqual(self._sent(), [])

    def test_altiums_own_connection_does_not_stop_the_call(self):
        with self._held_by([{"pid": 7, "name": "Altium Designer", "image": "X2.EXE"}]), live.AltiumLink() as link:
            link.call("lib_dblib_info", {"library_path": str(self.link_file)})
        self.assertEqual(self._sent(), ["lib_dblib_info"])

    def test_a_search_of_every_installed_library_is_guarded_too(self):
        with self._held_by(self.excel), live.AltiumLink() as link:
            for tool, arguments in (("lib_dblib_search", {"query": "10k"}), ("lib_search", {"query": "10k"})):
                with self.assertRaises(live.LiveError, msg=tool) as raised:
                    link.call(tool, arguments)
                self.assertIn("Parts.DbLib", str(raised.exception))
        # Asked which libraries are installed, without counting their parts, and sent nothing else.
        self.assertEqual(self._sent(), ["lib_get_installed_libraries", "lib_get_installed_libraries"])
        calls = [json.loads(line) for line in self.log_file.read_text(encoding="utf-8").splitlines()]
        self.assertTrue(all(call["arguments"] == {"with_counts": False} for call in calls))

    def test_calls_that_open_no_database_are_not_delayed(self):
        with self._held_by(self.excel), live.AltiumLink() as link:
            link.call("lib_search", {"query": "10k", "include_dblibs": False})
            link.call("lib_search", {"query": "10k", "library_path": str(self.folder / "Symbols.SchLib")})
            link.call("proj_get_stats")
        self.assertEqual(self._sent(), ["lib_search", "lib_search", "proj_get_stats"])

    def test_a_batch_is_refused_when_any_item_names_a_held_database(self):
        other = write_library(self.folder, name="Other")
        batch = {"items": [{"library_path": str(other)}, {"library_path": str(self.link_file)}]}
        with self._held_by(self.excel), live.AltiumLink() as link:
            with self.assertRaises(live.LiveError):
                link.call("lib_dblib_info", batch)
            link.call("lib_dblib_info", {"items": [{"library_path": str(other)}]})
        self.assertEqual(self._sent(), ["lib_dblib_info"])

    @unittest.skipUnless(ON_WINDOWS, "the Restart Manager is a Windows service")
    def test_the_real_thing_a_reader_left_open_in_this_process(self):
        common = ["--workspace", str(self.folder / "workspace"), "--profile", str(self.folder / "profile.json")]
        with open(self.database, "rb"):
            code, _, errors = run("altium", "call", "lib_dblib_info", "--arg", f"library_path={self.link_file}", *common)
            self.assertEqual(code, 2)
            self.assertIn("was not sent", errors)
            self.assertIn("(this process)", errors)
            self.assertNotIn("lib_dblib_info", self._sent())
        code, output, _ = run("altium", "call", "lib_dblib_info", "--arg", f"library_path={self.link_file}", *common)
        self.assertEqual((code, json.loads(output)["connected"]), (0, True))


if __name__ == "__main__":
    unittest.main()
