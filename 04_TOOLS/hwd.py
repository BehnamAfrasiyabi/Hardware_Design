"""Run the design-memory tools straight from a clone of the repository.

    python 04_TOOLS/hwd.py --help

Nothing needs to be installed: the tools use only the Python standard library.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from hwdesign.cli import main  # noqa: E402 - the path is set just above

if __name__ == "__main__":
    sys.exit(main())
