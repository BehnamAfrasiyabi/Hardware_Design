"""Read a file without holding it, and find out who has a file open.

The database behind an Excel DbLib is opened by Altium through Microsoft's ACE
driver. Measured on Windows 10 with ``Microsoft.ACE.OLEDB.12.0`` and an .xlsx
workbook of 27 000 rows:

* while another process has the workbook open, even only for reading, the
  driver cannot open it and reports ``External table is not in the expected
  format``, which says nothing about the real cause;
* two connections from one process both work. Altium's own connection is
  therefore not treated as an obstacle for a script running inside Altium;
  that pairing itself was not measured;
* while the driver has the workbook open, other programs can still read it.

So a tool that reads the workbook must take its bytes in one go and let go,
and a tool that asks Altium to open the database should first check that
nobody else is holding the workbook. Both are here.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from typing import Dict, List

# Altium Designer's executable is X2.EXE (DXP.EXE before version 18).
ALTIUM_IMAGES = ("x2.exe", "dxp.exe")

_RETRIES = 4
_PAUSE_SECONDS = 0.25


def read_snapshot(path) -> bytes:
    """Return the whole file, with the handle closed again before returning.

    A file that is being replaced at that moment (Excel saves by swapping the
    file) is tried again a few times before the error is passed on.
    """
    path = Path(path)
    last_error: OSError = OSError(f"could not read {path}")
    for attempt in range(_RETRIES):
        try:
            with open(path, "rb") as handle:
                return handle.read()
        except PermissionError as error:
            last_error = error
            if attempt + 1 < _RETRIES:
                time.sleep(_PAUSE_SECONDS)
    raise PermissionError(
        f"{path} is locked by another program and could not be read ({last_error}); close it there and try again"
    ) from last_error


def holders(path) -> List[Dict[str, object]]:
    """List the processes that have this file open: ``pid``, ``name`` and ``image``.

    Uses the Windows Restart Manager, which opens no handle on the file. On
    other systems, or when the question cannot be answered, the list is empty.
    """
    if sys.platform != "win32":
        return []
    try:
        return _windows_holders(str(Path(path).resolve()))
    except (OSError, ValueError, AttributeError):
        return []


def foreign_holders(path) -> List[Dict[str, object]]:
    """Holders other than Altium itself, whose own connection does no harm."""
    return [holder for holder in holders(path) if str(holder.get("image", "")).lower() not in ALTIUM_IMAGES]


def describe(found: List[Dict[str, object]]) -> str:
    """Name the holders for a message, marking this process when it is one of them."""
    parts = []
    for holder in found:
        label = str(holder.get("name") or holder.get("image") or "unknown program")
        if holder.get("pid") == os.getpid():
            label += " (this process)"
        parts.append(f"{label}, pid {holder.get('pid')}")
    return "; ".join(parts)


def _windows_holders(path: str) -> List[Dict[str, object]]:
    import ctypes
    from ctypes import wintypes

    session_key_length = 32
    more_data = 234

    class FileTime(ctypes.Structure):
        _fields_ = [("low", wintypes.DWORD), ("high", wintypes.DWORD)]

    class UniqueProcess(ctypes.Structure):
        _fields_ = [("process_id", wintypes.DWORD), ("start_time", FileTime)]

    class ProcessInfo(ctypes.Structure):
        _fields_ = [
            ("process", UniqueProcess),
            ("app_name", wintypes.WCHAR * 256),
            ("service_name", wintypes.WCHAR * 64),
            ("application_type", ctypes.c_int),
            ("app_status", wintypes.ULONG),
            ("session_id", wintypes.DWORD),
            ("restartable", wintypes.BOOL),
        ]

    manager = ctypes.WinDLL("rstrtmgr", use_last_error=True)
    session = wintypes.DWORD()
    key = ctypes.create_unicode_buffer(session_key_length + 1)
    status = manager.RmStartSession(ctypes.byref(session), 0, key)
    if status != 0:
        raise OSError(f"RmStartSession failed with {status}")
    try:
        files = (wintypes.LPCWSTR * 1)(path)
        status = manager.RmRegisterResources(session, 1, files, 0, None, 0, None)
        if status != 0:
            raise OSError(f"RmRegisterResources failed with {status}")
        needed = wintypes.UINT(0)
        count = wintypes.UINT(0)
        reasons = wintypes.DWORD(0)
        status = manager.RmGetList(session, ctypes.byref(needed), ctypes.byref(count), None, ctypes.byref(reasons))
        if status not in (0, more_data):
            raise OSError(f"RmGetList failed with {status}")
        if needed.value == 0:
            return []
        entries = (ProcessInfo * needed.value)()
        count = wintypes.UINT(needed.value)
        status = manager.RmGetList(session, ctypes.byref(needed), ctypes.byref(count), entries, ctypes.byref(reasons))
        if status != 0:
            raise OSError(f"RmGetList failed with {status}")
        found = []
        for index in range(count.value):
            process_id = int(entries[index].process.process_id)
            found.append({"pid": process_id, "name": entries[index].app_name, "image": _image_name(process_id)})
        return found
    finally:
        manager.RmEndSession(session)


def _image_name(process_id: int) -> str:
    """The executable's file name of a process, or '' when it cannot be read."""
    import ctypes
    from ctypes import wintypes

    query_limited_information = 0x1000
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenProcess(query_limited_information, False, process_id)
    if not handle:
        return ""
    try:
        buffer = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(len(buffer))
        if not kernel.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return ""
        return os.path.basename(buffer.value)
    finally:
        kernel.CloseHandle(handle)
