"""Readers for native Altium Designer documents.

Every reader is read-only and works on the file as saved on disk; none of
them needs Altium to be installed or running.
"""

from .dblib import read_dblib
from .pcbdoc import read_pcbdoc
from .prjpcb import read_prjpcb
from .schdoc import read_schdoc

__all__ = ["read_dblib", "read_pcbdoc", "read_prjpcb", "read_schdoc"]
