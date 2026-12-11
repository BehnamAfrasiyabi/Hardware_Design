"""Read-only reader for Microsoft Compound File Binary (OLE2) containers.

Altium stores .SchDoc, .PcbDoc, .SchLib and .PcbLib documents in this
container format. Only what those documents need is implemented: version 3
and 4 files, the FAT, DIFAT and mini-FAT chains, and the directory tree.

Stream names are exposed as forward-slash paths, for example
``Components6/Data``.
"""

from __future__ import annotations

import struct
from pathlib import Path
from typing import Dict, List

SIGNATURE = bytes.fromhex("D0CF11E0A1B11AE1")
END_OF_CHAIN = 0xFFFFFFFE
FREE_SECTOR = 0xFFFFFFFF
NO_STREAM = 0xFFFFFFFF

OBJECT_STORAGE = 1
OBJECT_STREAM = 2
OBJECT_ROOT = 5

DIRECTORY_ENTRY_SIZE = 128
HEADER_SIZE = 512
HEADER_DIFAT_ENTRIES = 109


class CompoundFileError(ValueError):
    """The file is not a readable compound file."""


class CompoundFile:
    """An opened compound file with every stream addressable by path."""

    def __init__(self, path) -> None:
        self.path = Path(path)
        self._data = self.path.read_bytes()
        if len(self._data) < HEADER_SIZE or self._data[:8] != SIGNATURE:
            raise CompoundFileError(f"not a compound file: {self.path}")

        header = self._data[:HEADER_SIZE]
        self.major_version = struct.unpack_from("<H", header, 0x1A)[0]
        sector_shift = struct.unpack_from("<H", header, 0x1E)[0]
        mini_sector_shift = struct.unpack_from("<H", header, 0x20)[0]
        if sector_shift not in (9, 12) or mini_sector_shift != 6:
            raise CompoundFileError(f"unsupported sector sizes in {self.path}")
        self._sector_size = 1 << sector_shift
        self._mini_sector_size = 1 << mini_sector_shift

        (
            _fat_sector_count,
            first_directory_sector,
            _transaction_signature,
            self._mini_stream_cutoff,
            first_minifat_sector,
            minifat_sector_count,
            first_difat_sector,
            _difat_sector_count,
        ) = struct.unpack_from("<8I", header, 0x2C)

        self._fat = self._load_fat(header, first_difat_sector)
        self._entries = self._load_directory(first_directory_sector)
        if not self._entries:
            raise CompoundFileError(f"empty directory in {self.path}")

        root = self._entries[0]
        self._mini_stream = b""
        if root["size"]:
            self._mini_stream = self._read_chain(root["start"])[: root["size"]]
        self._minifat: List[int] = []
        if minifat_sector_count:
            raw = self._read_chain(first_minifat_sector)
            self._minifat = list(struct.unpack_from(f"<{len(raw) // 4}I", raw))

        self._streams: Dict[str, dict] = {}
        self.storages: List[str] = []
        self._walk(root["child"], "", set())

    # ------------------------------------------------------------------ public

    def names(self) -> List[str]:
        """Every stream path, sorted."""
        return sorted(self._streams)

    def exists(self, name: str) -> bool:
        return name in self._streams

    def size(self, name: str) -> int:
        return self._streams[name]["size"]

    def read(self, name: str) -> bytes:
        """Return the full content of one stream."""
        try:
            entry = self._streams[name]
        except KeyError:
            raise KeyError(f"no stream {name!r} in {self.path.name}") from None
        if entry["size"] < self._mini_stream_cutoff:
            return self._read_mini_chain(entry["start"], entry["size"])
        return self._read_chain(entry["start"])[: entry["size"]]

    def read_or_empty(self, name: str) -> bytes:
        """Return a stream, or empty bytes when the document does not have it."""
        if name not in self._streams:
            return b""
        return self.read(name)

    # ---------------------------------------------------------------- internals

    def _sector(self, index: int) -> bytes:
        start = (index + 1) * self._sector_size
        return self._data[start : start + self._sector_size]

    def _load_fat(self, header: bytes, first_difat_sector: int) -> List[int]:
        entries_per_sector = self._sector_size // 4
        fat_sectors = list(struct.unpack_from(f"<{HEADER_DIFAT_ENTRIES}I", header, 0x4C))

        next_difat = first_difat_sector
        visited = set()
        while next_difat not in (END_OF_CHAIN, FREE_SECTOR):
            if next_difat in visited:
                raise CompoundFileError(f"DIFAT loop in {self.path}")
            visited.add(next_difat)
            block = self._sector(next_difat)
            if len(block) < self._sector_size:
                raise CompoundFileError(f"truncated DIFAT sector in {self.path}")
            values = struct.unpack_from(f"<{entries_per_sector}I", block)
            fat_sectors.extend(values[:-1])
            next_difat = values[-1]

        fat: List[int] = []
        for sector_index in fat_sectors:
            if sector_index in (END_OF_CHAIN, FREE_SECTOR):
                continue
            block = self._sector(sector_index)
            if len(block) < self._sector_size:
                raise CompoundFileError(f"truncated FAT sector in {self.path}")
            fat.extend(struct.unpack_from(f"<{entries_per_sector}I", block))
        return fat

    def _read_chain(self, first_sector: int) -> bytes:
        chunks = []
        sector = first_sector
        remaining = len(self._fat) + 1
        while sector not in (END_OF_CHAIN, FREE_SECTOR):
            if sector >= len(self._fat) or remaining == 0:
                raise CompoundFileError(f"broken sector chain in {self.path}")
            chunks.append(self._sector(sector))
            sector = self._fat[sector]
            remaining -= 1
        return b"".join(chunks)

    def _read_mini_chain(self, first_sector: int, size: int) -> bytes:
        chunks = []
        sector = first_sector
        remaining = len(self._minifat) + 1
        while sector not in (END_OF_CHAIN, FREE_SECTOR) and size > 0:
            if sector >= len(self._minifat) or remaining == 0:
                raise CompoundFileError(f"broken mini-sector chain in {self.path}")
            start = sector * self._mini_sector_size
            chunks.append(self._mini_stream[start : start + self._mini_sector_size])
            sector = self._minifat[sector]
            remaining -= 1
        return b"".join(chunks)[:size]

    def _load_directory(self, first_sector: int) -> List[dict]:
        raw = self._read_chain(first_sector)
        entries = []
        for offset in range(0, len(raw) - DIRECTORY_ENTRY_SIZE + 1, DIRECTORY_ENTRY_SIZE):
            block = raw[offset : offset + DIRECTORY_ENTRY_SIZE]
            name_size = struct.unpack_from("<H", block, 64)[0]
            name = block[: max(name_size - 2, 0)].decode("utf-16-le", errors="replace")
            left, right, child = struct.unpack_from("<3I", block, 68)
            size = struct.unpack_from("<Q", block, 120)[0]
            if self.major_version == 3:
                size &= 0xFFFFFFFF
            entries.append(
                {
                    "name": name,
                    "type": block[66],
                    "left": left,
                    "right": right,
                    "child": child,
                    "start": struct.unpack_from("<I", block, 116)[0],
                    "size": size,
                }
            )
        return entries

    def _walk(self, first_entry: int, prefix: str, seen: set) -> None:
        pending = [first_entry]
        while pending:
            index = pending.pop()
            if index == NO_STREAM or index >= len(self._entries) or index in seen:
                continue
            seen.add(index)
            entry = self._entries[index]
            pending.append(entry["left"])
            pending.append(entry["right"])
            full_name = prefix + entry["name"]
            if entry["type"] == OBJECT_STORAGE:
                self.storages.append(full_name)
                self._walk(entry["child"], full_name + "/", seen)
            elif entry["type"] == OBJECT_STREAM:
                self._streams[full_name] = entry
