"""Block frames, block titles and notes: planning, writing, reading back and checking."""

import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

from hwdesign import frames
from hwdesign.altium import read_schdoc
from hwdesign.cfb import CompoundFile

from .builders import SheetBuilder, build_compound_file
from .test_cli_mcp import run

HAS_PYWIN32 = importlib.util.find_spec("pythoncom") is not None


def rebuild(path, replacements):
    """Stand-in for Windows' structured storage: write the container again with streams replaced."""
    compound = CompoundFile(path)
    streams = {name: compound.read(name) for name in compound.names()}
    streams.update(replacements)
    Path(path).write_bytes(build_compound_file(streams))


def demo_sheet(folder: Path) -> Path:
    """Two parts 5000 mil apart on a sheet with no frames; its font table has no Arial 12."""
    sheet = SheetBuilder(size_style=1, template="A3_Temp.SchDot")
    regulator = sheet.component("U1", "Regulator", "Regulator.SchLib", "REG")
    sheet.records[regulator].update({"LOCATION.X": 600, "LOCATION.Y": 900})
    connector = sheet.component("P1", "Header", "Connector.SchLib", "2 pin")
    sheet.records[connector].update({"LOCATION.X": 100, "LOCATION.Y": 900})
    sheet.add({"RECORD": 4, "TEXT": "free text", "INDEXINSHEET": 7, "OWNERPARTID": -1, "UNIQUEID": "AAAAAAAA"})
    sheet.wire(3)
    return sheet.write(folder / "Demo.SchDoc")


def demo_plan() -> dict:
    return {
        "blocks": {
            "power": {"title": "Power Input", "blanket": [500, 7100, 4800, 10400]},
            "regulator": {"title": "Regulator", "blanket": [4900, 7100, 15000, 10400]},
        },
        "notes": {
            "supply": {"block": "power", "kind": "warning", "left": 600, "top": 8300,
                       "lines": ["Supply: 5 V to 12 V DC,", "15 V max. at the terminals."]},
            "design": {"block": "regulator", "kind": "blue", "left": 5000, "top": 8300,
                       "lines": ["Vout = Vref x (1 + R1 / R2)"]},
        },
    }


class GeometryTests(unittest.TestCase):
    def test_title_box_and_text_stand_where_the_reference_sheet_has_them(self):
        # Measured on a reference sheet: for this title the grey box is 1300 x 350 mil, 100 mil in
        # from the left edge of the blanket and 150 mil below its top edge; the text frame in it
        # is 1100 x 200 mil, 100 mil from the left, the right and the top of the box.
        box, text_frame = frames.title_geometry("Decoupling Capacitors", (1000, 2000, 2800, 4600))
        self.assertEqual(box, (1100, 4100, 2400, 4450))
        self.assertEqual(text_frame, (1200, 4150, 2300, 4350))

    def test_text_width_follows_the_font_metrics(self):
        # 21 characters of Arial 12: 1056 mil on Altium's own print of a sheet.
        self.assertAlmostEqual(frames.text_width("Decoupling Capacitors", 12), 1056.2, delta=0.5)
        self.assertEqual(frames.text_width("", 10), 0)

    def test_a_note_of_two_lines_is_as_high_as_a_title_box(self):
        width, height = frames.note_size(["Keep clear.", "A second line, the wider one of the two."])
        self.assertEqual((width, height), (1750, frames.TITLE_BOX_HEIGHT))

    def test_note_grows_by_one_line_pitch_per_line_and_stays_on_the_grid(self):
        one = frames.note_size(["A"])
        four = frames.note_size(["A", "B", "C", "D"])
        self.assertEqual(four[1] - one[1], 300)
        self.assertEqual(one[0] % frames.GRID, 0)
        self.assertEqual(one[1] % frames.GRID, 0)

    def test_text_outside_printable_ascii_is_refused(self):
        with self.assertRaises(frames.FramesError):
            frames.text_width("120 Ω", 10)


class PlanTests(unittest.TestCase):
    def test_a_plan_resolves_to_frame_title_box_title_and_notes(self):
        items = frames.resolve_plan(demo_plan())
        self.assertEqual([item["what"] for item in items].count("blanket"), 2)
        self.assertEqual([item["what"] for item in items].count("title_box"), 2)
        self.assertEqual([item["what"] for item in items].count("title_text"), 2)
        notes = {item["name"]: item for item in items if item["what"] == "note"}
        self.assertEqual(notes["supply"]["kind"], "warning")
        self.assertEqual(notes["design"]["kind"], "description")  # "blue" is accepted
        self.assertEqual(notes["supply"]["rectangle"][3], 8300)
        self.assertEqual(frames.plan_problems(demo_plan(), items), [])

    def test_geometry_mistakes_are_named(self):
        plan = demo_plan()
        plan["notes"]["supply"]["left"] = 4000          # runs over the right edge of its blanket
        plan["notes"]["extra"] = {"block": "regulator", "kind": "warning", "left": 5100, "top": 8250, "lines": ["On top of the other"]}
        plan["notes"]["grid"] = {"block": "regulator", "kind": "warning", "left": 9005, "top": 9000, "lines": ["Off grid"]}
        plan["notes"]["pipe"] = {"block": "regulator", "kind": "warning", "left": 12000, "top": 9000, "lines": ["A | B"]}
        problems = "\n".join(frames.plan_problems(plan))
        self.assertIn("note supply does not fit inside the blanket of power", problems)
        self.assertIn("note design and note extra are closer than 50 mil", problems)
        self.assertIn("not on the 10 mil grid", problems)
        self.assertIn("'A | B' holds a character", problems)

    def test_blankets_may_nest_but_not_cross(self):
        plan = {"blocks": {
            "core": {"title": "Core", "blanket": [1000, 1000, 9000, 9000]},
            "inner": {"title": "Decoupling", "blanket": [1200, 1200, 4000, 5000]},
            "crossing": {"title": "Crossing", "blanket": [8000, 4000, 12000, 8000]},
        }}
        self.assertEqual(frames.plan_problems(plan), ["blankets core and crossing overlap"])

    def test_unknown_kind_or_block_is_refused(self):
        plan = demo_plan()
        plan["notes"]["supply"]["kind"] = "red"
        with self.assertRaises(frames.FramesError):
            frames.resolve_plan(plan)
        plan = demo_plan()
        plan["notes"]["supply"]["block"] = "nowhere"
        with self.assertRaises(frames.FramesError):
            frames.resolve_plan(plan)


class StreamTests(unittest.TestCase):
    def setUp(self):
        self.path = demo_sheet(Path(tempfile.mkdtemp()))
        self.before = CompoundFile(self.path).read("FileHeader")
        self.items = frames.resolve_plan(demo_plan())
        self.main, self.additional, self.added = frames.build_streams(self.before, b"", self.items, seed=1)

    def test_records_are_appended_and_every_old_record_keeps_its_place(self):
        old = frames.split_records(self.before)
        new = frames.split_records(self.main)
        self.assertEqual(len(new), len(old) + 6)             # 2 title boxes, 2 titles, 2 notes
        self.assertEqual(new[2:len(old)], old[2:])           # all but the file header and the sheet record
        self.assertIn(b"Weight=%d" % (len(new) - 1), new[0])

    def test_blankets_go_to_the_additional_stream(self):
        records = frames.split_records(self.additional)
        self.assertTrue(records[0].endswith(b"|Weight=2"))
        self.assertEqual([frames._fields(record)["RECORD"] for record in records[1:]], ["225", "225"])
        first = frames._fields(records[1])
        self.assertEqual((first["LOCATION.X"], first["LOCATION.Y"], first["CORNER.X"], first["CORNER.Y"]), ("50", "710", "480", "1040"))
        self.assertEqual((first["COLOR"], first["LINESTYLE"], first["LOCATIONCOUNT"]), ("255", "1", "4"))

    def test_missing_title_font_is_added_once_and_existing_fonts_are_reused(self):
        sheet = frames.split_records(self.main)[1]
        table = frames._font_table(sheet)
        self.assertEqual(table[2][:2], ("Arial", 10))        # was there: the notes use it
        self.assertEqual(table[3][:2], ("Arial", 12))        # added for the titles
        self.assertEqual(len(table), 3)
        texts = [frames._fields(record) for record in frames.split_records(self.main) if b"|RECORD=28|" in record]
        self.assertEqual(sorted(fields["FONTID"] for fields in texts), ["2", "2", "3", "3"])

    def test_new_objects_take_the_next_indexes_and_fresh_ids(self):
        self.assertEqual([entry["index_in_sheet"] for entry in self.added], list(range(8, 16)))
        self.assertEqual([entry["what"] for entry in self.added][:2], ["blanket", "blanket"])
        identifiers = [entry["unique_id"] for entry in self.added]
        self.assertEqual(len(set(identifiers)), 8)
        self.assertNotIn("AAAAAAAA", identifiers)

    def test_a_title_has_no_border_and_a_note_has_the_colour_of_its_kind(self):
        records = [frames._fields(record) for record in frames.split_records(self.main)]
        title = next(fields for fields in records if fields.get("TEXT") == "Power Input")
        self.assertNotIn("SHOWBORDER", title)
        warning = next(fields for fields in records if fields.get("TEXT", "").startswith("Supply:"))
        self.assertEqual((warning["SHOWBORDER"], warning["COLOR"], warning["LINEWIDTH"]), ("T", "39423", "2"))
        self.assertEqual(warning["TEXT"], "Supply: 5 V to 12 V DC,~115 V max. at the terminals.")
        description = next(fields for fields in records if fields.get("TEXT", "").startswith("Vout"))
        self.assertEqual(description["COLOR"], "15238730")
        box = next(fields for fields in records if fields.get("RECORD") == "14")
        self.assertEqual((box["COLOR"], box["LINEWIDTH"]), ("13026246", "2"))
        self.assertNotIn("ISSOLID", box)

    def test_a_sheet_that_already_has_blankets_is_refused(self):
        with self.assertRaises(frames.FramesError):
            frames.build_streams(self.main, self.additional, self.items)


class FileTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.path = demo_sheet(self.folder)
        self.original = self.path.read_bytes()

    def test_written_frames_read_back_as_blocks_with_their_parts(self):
        result = frames.write_frames(self.path, demo_plan(), replace=rebuild, seed=3)
        self.assertEqual(len(result["added"]), 8)
        self.assertEqual(Path(result["backup"]).read_bytes(), self.original)

        sheet = read_schdoc(self.path)
        self.assertEqual(sheet["counts"]["blankets"], 2)
        self.assertEqual(sheet["counts"]["boxes"], 2)
        self.assertEqual(sheet["counts"]["components"], 2)   # the circuit is untouched
        self.assertEqual(sheet["counts"]["wires"], 3)

        grouped = frames.sheet_blocks(sheet)
        blocks = {block["title"]: block for block in grouped["blocks"]}
        self.assertEqual(sorted(blocks), ["Power Input", "Regulator"])
        self.assertEqual(blocks["Power Input"]["components"], ["P1"])
        self.assertEqual(blocks["Regulator"]["components"], ["U1"])
        self.assertEqual(blocks["Power Input"]["title_font"], "Arial 12")
        self.assertEqual([note["kind"] for note in blocks["Power Input"]["notes"]], ["warning"])
        self.assertEqual([note["kind"] for note in blocks["Regulator"]["notes"]], ["description"])
        self.assertEqual(blocks["Power Input"]["notes"][0]["text"], "Supply: 5 V to 12 V DC,\n15 V max. at the terminals.")
        self.assertEqual(grouped["outside"]["components"], [])
        self.assertEqual(frames.check_sheet(sheet), [])

    def test_a_write_that_reads_back_wrong_puts_the_file_back(self):
        def damaged(path, replacements):
            rebuild(path, {"FileHeader": replacements["FileHeader"], "Additional": replacements["Additional"][:-10]})

        with self.assertRaises(frames.FramesError):
            frames.write_frames(self.path, demo_plan(), replace=damaged)
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_a_plan_with_mistakes_writes_nothing(self):
        plan = demo_plan()
        plan["notes"]["supply"]["left"] = 4000
        with self.assertRaises(frames.FramesError):
            frames.write_frames(self.path, plan, replace=rebuild)
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertFalse((self.folder / "Demo.before_frames.SchDoc").exists())

    @unittest.skipUnless(HAS_PYWIN32, "needs pywin32 (Windows structured storage)")
    def test_windows_structured_storage_writes_the_same_result(self):
        frames.write_frames(self.path, demo_plan(), seed=3)
        sheet = read_schdoc(self.path)
        self.assertEqual(sheet["counts"]["blankets"], 2)
        self.assertEqual(frames.check_sheet(sheet), [])
        self.assertEqual(CompoundFile(self.path).read("Storage"), b"|HEADER=Icon storage\x00")


class CheckTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())

    def test_a_sheet_without_frames_is_reported(self):
        findings = frames.check_sheet(read_schdoc(demo_sheet(self.folder)))
        self.assertEqual([(finding["rule"], finding["level"]) for finding in findings], [("SCHEMATIC.BLOCK_FRAMES", "violation")])

    def test_part_outside_frames_missing_title_and_foreign_colour_are_reported(self):
        path = demo_sheet(self.folder)
        plan = {"blocks": {"power": {"title": "Power Input", "blanket": [500, 7100, 4800, 10400]}}}
        frames.write_frames(path, plan, replace=rebuild)
        # A second blanket without a title, and a red-bordered note inside it.
        compound = CompoundFile(path)
        additional = frames.split_records(compound.read("Additional"))
        additional.append(frames.blanket_record((9000, 1000, 12000, 3000), 90, "BBBBBBBB").encode())
        main = frames.split_records(compound.read("FileHeader"))
        main.append(b"|RECORD=28|Location.X=910|Location.Y=110|Corner.X=1100|Corner.Y=140|Color=255|FontID=2|ShowBorder=T|Text=Mind this")
        rebuild(path, {"FileHeader": frames.join_records(main), "Additional": frames.join_records(additional)})

        findings = {(finding["rule"], finding["level"]): finding["message"] for finding in frames.check_sheet(read_schdoc(path))}
        self.assertIn("U1", findings[("SCHEMATIC.BLOCK_FRAMES", "violation")])
        self.assertNotIn("P1", findings[("SCHEMATIC.BLOCK_FRAMES", "violation")])
        self.assertIn("has no title in a grey box", findings[("SCHEMATIC.BLOCK_TITLE", "violation")])
        self.assertIn("#FF0000", findings[("SCHEMATIC.FRAME_COLOURS", "note")])

    def test_command_line_shows_checks_and_writes(self):
        path = demo_sheet(self.folder)
        plan_file = self.folder / "plan.json"
        plan_file.write_text(json.dumps(demo_plan()), encoding="utf-8")

        code, output, _ = run("frames", "check", str(path))
        self.assertEqual(code, 1)
        self.assertIn("SCHEMATIC.BLOCK_FRAMES", output)

        code, output, _ = run("frames", "write", str(path), "--plan", str(plan_file), "--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("problems: none", output)
        self.assertEqual(read_schdoc(path)["counts"]["blankets"], 0)

        if HAS_PYWIN32:
            code, output, _ = run("frames", "write", str(path), "--plan", str(plan_file))
            self.assertEqual(code, 0)
            self.assertIn("8 objects written", output)
            code, output, _ = run("frames", "show", str(path))
            self.assertEqual(code, 0)
            self.assertIn("[Power Input]", output)
            self.assertIn("warning: Supply: 5 V to 12 V DC,", output)
            code, output, _ = run("frames", "check", str(path), "--json")
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(output)[0]["findings"], [])


if __name__ == "__main__":
    unittest.main()
