"""Checked writing into a saved compound file: copy, write, read back, restore on any surprise."""

from __future__ import annotations

import datetime
import shutil
from pathlib import Path
from typing import Callable, Dict, Optional

from ..cfb import CompoundFile, overwrite_stream


class PatchError(ValueError):
    pass


def backup_path(path: Path, folder: Optional[Path] = None, label: str = "before_patch") -> Path:
    """Where the copy of a file goes: beside it (or in ``folder``), with the time in its name."""
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    folder = Path(folder) if folder else path.parent
    return folder / f"{path.stem}.{label}_{stamp}{path.suffix}"


def overwrite_checked(path, replacements: Dict[str, bytes], backup: Optional[Path] = None, backup_folder: Optional[Path] = None,
                      write: Optional[Callable[[Path, str, bytes], None]] = None) -> dict:
    """Write new bytes of unchanged length into streams of a compound file, and prove that nothing else changed.

    The file is copied first. After the write every stream is read back: the named streams must hold the new
    bytes and every other stream its old ones, and no stream may have appeared or gone; otherwise the copy is put
    back and ``PatchError`` is raised. Returns ``{"backup", "streams": {name: bytes changed}}``.
    """
    path = Path(path)
    before = CompoundFile(path)
    old = {name: before.read(name) for name in before.names()}
    for name, data in replacements.items():
        if name not in old:
            raise PatchError(f"{path.name} has no stream {name}")
        if len(data) != len(old[name]):
            raise PatchError(f"stream {name} of {path.name} would change its length ({len(old[name])} to {len(data)} bytes): this tool only rewrites fields in place")
    changed = {name: sum(1 for first, second in zip(old[name], data) if first != second) for name, data in replacements.items()}
    if not any(changed.values()):
        return {"backup": None, "streams": changed}
    backup = Path(backup) if backup else backup_path(path, backup_folder)
    backup.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, backup)
    try:
        for name, data in replacements.items():
            if changed[name]:
                (write or overwrite_stream)(path, name, data)
        after = CompoundFile(path)
        names = after.names()
        if names != sorted(old):
            raise PatchError("the list of streams changed")
        for name in names:
            expected = replacements.get(name, old[name])
            if after.read(name) != expected:
                raise PatchError(f"stream {name} read back differently from what was intended")
    except Exception:
        shutil.copy2(backup, path)
        raise
    return {"backup": str(backup), "streams": changed}
