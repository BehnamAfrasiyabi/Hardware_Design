"""Bytes written into saved files: a stream overwritten in place, the checked write, the texts of a board."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from hwdesign import cfb
from hwdesign.altium import pcbgeom
from hwdesign.patch import pcbtexts, storage

from .builders import _text_records, build_compound_file
from .test_review_brief_flow import _pad_record, _text_record


def container(folder: Path) -> Path:
    """A compound file with a stream in the mini stream, a large one, and both kinds inside a storage."""
    streams = {
        "FileHeader": bytes(range(40)),
        "Small/Data": bytes(index % 251 for index in range(700)),
        "Large/Data": bytes(index % 253 for index in range(9000)),
        "Other": b"untouched" * 20,
    }
    path = folder / "container.bin"
    path.write_bytes(build_compound_file(streams))
    return path


def board_with_texts(folder: Path) -> Path:
    origin_mm = 25.4
    board_record = {"ORIGINX": "1000mil", "ORIGINY": "1000mil"}
    for corner, (x, y) in enumerate([(1000, 1000), (3000, 1000), (3000, 2000), (1000, 2000)]):
        board_record.update({f"VX{corner}": f"{x}mil", f"VY{corner}": f"{y}mil", f"KIND{corner}": "0"})
    streams = {
        "Board6/Data": _text_records([board_record]),
        "Nets6/Data": _text_records([{"NAME": "GND"}]),
        "Components6/Data": _text_records([{"SOURCEDESIGNATOR": "R1", "PATTERN": "0603_R", "X": "1500mil", "Y": "1500mil", "LAYER": "TOP", "ROTATION": "0",
                                            "HEIGHT": "20mil", "NAMEON": "TRUE"}]),
        "Pads6/Data": _pad_record("1", 1, 0, 0, origin_mm + 12.0, origin_mm + 12.7, (0.9, 1.0), 0.0, 0.0),
        "Texts6/Data": _text_record("R1", 33, 0, origin_mm + 15.0, origin_mm + 12.0, 0.8, 0.0, True)
        + _text_record("REV A", 33, 0xFFFF, origin_mm + 20.0, origin_mm + 5.0, 1.5, 0.0, False)
        + _text_record("1", 33, 0, origin_mm + 11.0, origin_mm + 14.0, 0.7, 0.0, False)
        + _text_record("REV A", 34, 0xFFFF, origin_mm + 20.0, origin_mm + 5.0, 1.5, 0.0, False),
    }
    path = folder / "board.PcbDoc"
    path.write_bytes(build_compound_file(streams))
    return path


class OverwriteTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())

    def test_a_stream_is_overwritten_where_it_lies(self):
        path = container(self.folder)
        document = cfb.CompoundFile(path)
        before = {name: document.read(name) for name in document.names()}
        for name in ("Small/Data", "Large/Data"):
            pieces = document.extents(name)
            self.assertEqual(sum(length for _offset, length in pieces), len(before[name]))
            raw = path.read_bytes()
            self.assertEqual(b"".join(raw[offset : offset + length] for offset, length in pieces), before[name])
            new = bytes(reversed(before[name]))
            cfb.overwrite_stream(path, name, new)
            after = cfb.CompoundFile(path)
            self.assertEqual(after.read(name), new)
            for other in before:
                if other != name:
                    self.assertEqual(after.read(other), cfb.CompoundFile(path).read(other))
            before[name] = new
        self.assertEqual(cfb.CompoundFile(path).read("Other"), b"untouched" * 20)
        self.assertEqual(len(path.read_bytes()), len(raw))                          # the file keeps its size
        with self.assertRaises(cfb.CompoundFileError):
            cfb.overwrite_stream(path, "Other", b"shorter")
        with self.assertRaises(KeyError):
            cfb.overwrite_stream(path, "Nothing", b"")

    def test_the_checked_write_keeps_a_copy_and_puts_it_back(self):
        path = container(self.folder)
        original = path.read_bytes()
        old = cfb.CompoundFile(path).read("Large/Data")
        new = bytearray(old)
        new[10:14] = b"\xff\xff\xff\xff"
        outcome = storage.overwrite_checked(path, {"Large/Data": bytes(new)})
        self.assertEqual(outcome["streams"], {"Large/Data": 4})
        self.assertEqual(Path(outcome["backup"]).read_bytes(), original)
        self.assertEqual(cfb.CompoundFile(path).read("Large/Data"), bytes(new))

        self.assertIsNone(storage.overwrite_checked(path, {"Large/Data": bytes(new)})["backup"])     # nothing to change: no copy, no write
        with self.assertRaises(storage.PatchError):
            storage.overwrite_checked(path, {"Large/Data": bytes(new) + b"x"})
        with self.assertRaises(storage.PatchError):
            storage.overwrite_checked(path, {"Missing": b""})

        def careless(target, name, data):                                           # a writer that also damages another stream
            cfb.overwrite_stream(target, name, data)
            cfb.overwrite_stream(target, "Other", b"X" * 180)

        good = path.read_bytes()
        with self.assertRaises(storage.PatchError):
            storage.overwrite_checked(path, {"Large/Data": old}, write=careless)
        self.assertEqual(path.read_bytes(), good)                                   # the copy was put back


class BoardTextTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.path = board_with_texts(self.folder)

    def test_fields_of_texts_are_changed_and_read_back(self):
        labels = [
            {"designator": "R1", "rotation": 90, "height_mm": 0.7, "stroke_mm": 0.13},
            {"text": "REV A", "font": "Times New Roman", "italic": True, "inverted": True, "rect_w_mm": 10.0, "rect_h_mm": 2.2},
            {"text": "1", "component": True, "near_mm": [11.0, 14.0], "stroke_font": "sans_serif"},
        ]
        dry = pcbtexts.patch_texts(self.path, labels, dry_run=True)
        self.assertEqual((dry["written"], dry["problems"], dry["records"]), (False, [], 4))
        self.assertEqual([entry["changed"] for entry in dry["report"]], [["rotation", "height", "stroke"], ["font", "inverted", "rectangle"], ["stroke font"]])
        self.assertEqual(pcbgeom.read_board(self.path).texts[0].rotation, 0.0)       # a dry run writes nothing

        result = pcbtexts.patch_texts(self.path, labels)
        self.assertTrue(result["written"])
        self.assertTrue(Path(result["backup"]).exists())
        self.assertGreater(result["bytes_changed"], 0)
        board = pcbgeom.read_board(self.path)
        self.assertEqual(board.warnings, [])
        name, title, pin, bottom_title = board.texts
        self.assertEqual((name.content, name.rotation, name.height, name.stroke), ("R1", 90.0, 0.7, 0.13))
        self.assertEqual((name.x, name.y), (15.0, 12.0))                            # the place is not touched
        self.assertEqual((title.truetype, title.inverted, title.box_width, title.box_height), (True, True, 10.0, 2.2))
        self.assertEqual((bottom_title.truetype, bottom_title.inverted), (False, False))    # the other side is another text
        records = pcbtexts.text_records(cfb.CompoundFile(self.path).read("Texts6/Data"))
        self.assertEqual(records[2]["stroke_font"], 2)
        self.assertEqual(len(board.pads), 1)

    def test_a_label_that_matches_wrongly_stops_the_write(self):
        before = self.path.read_bytes()
        result = pcbtexts.patch_texts(self.path, [{"designator": "R1", "rotation": 90}, {"text": "REV B", "rotation": 90}, {"designator": "R9", "rotation": 0}])
        self.assertFalse(result["written"])
        self.assertEqual(len(result["problems"]), 2)
        self.assertIn("'REV B': 0 text(s) found on the top overlay, 1 expected", result["problems"])
        self.assertEqual(self.path.read_bytes(), before)
        both = pcbtexts.patch_texts(self.path, [{"text": "REV A", "rotation": 180}], side="bottom")
        self.assertTrue(both["written"])
        self.assertEqual([text.rotation for text in pcbgeom.read_board(self.path).texts], [0.0, 0.0, 0.0, 180.0])

    def test_every_free_stroke_text_gets_one_font(self):
        result = pcbtexts.patch_texts(self.path, [], all_free_stroke_font="sans_serif")
        self.assertEqual(result["report"], [{"all_free_stroke_font": 2, "texts": 1}])
        records = pcbtexts.text_records(cfb.CompoundFile(self.path).read("Texts6/Data"))
        self.assertEqual([record["stroke_font"] for record in records], [0, 2, 0, 0])

    def test_the_command_line(self):
        import json

        from .test_cli_mcp import run

        job = self.folder / "labels.json"
        job.write_text(json.dumps({"labels": [{"designator": "R1", "rotation": 90}], "all_free_stroke_font": "sans_serif"}), encoding="utf-8")
        code, output, _errors = run("patch", "board-texts", str(self.path), "--labels", str(job), "--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("dry run: 2 change(s) would be written", output)
        code, output, _errors = run("patch", "board-texts", str(self.path), "--labels", str(job), "--backup-folder", str(self.folder / "copies"))
        self.assertEqual(code, 0)
        self.assertIn("R1: rotation", output)
        self.assertEqual(len(list((self.folder / "copies").glob("board.before_patch_*.PcbDoc"))), 1)
        self.assertEqual(pcbgeom.read_board(self.path).texts[0].rotation, 90.0)
        code, output, _errors = run("patch", "board-texts", str(self.path), "--labels", str(job))
        self.assertIn("already have these values", output)
        job.write_text(json.dumps([{"designator": "R7", "rotation": 90}]), encoding="utf-8")
        code, output, _errors = run("patch", "board-texts", str(self.path), "--labels", str(job))
        self.assertEqual(code, 3)
        self.assertIn("nothing was written", output)


    def test_labels_from_a_placement(self):
        board = pcbgeom.read_board(self.path)
        rows = [{"role": "designator", "text": "R1", "rotation": 90, "height": 0.8, "stroke": 0.15},
                {"role": "name", "text": "RESET", "rotation": 0, "height": 0.75, "stroke": 0.15}]
        self.assertEqual(pcbtexts.labels_from_rows(rows, board), [{"designator": "R1", "rotation": 90, "height_mm": 0.8, "stroke_mm": 0.15}])
        rows[0]["rotation"] = 0
        self.assertEqual(pcbtexts.labels_from_rows(rows, board), [])                # as it is on the board already
        self.assertEqual(len(pcbtexts.labels_from_rows(rows)), 1)


if __name__ == "__main__":
    unittest.main()
