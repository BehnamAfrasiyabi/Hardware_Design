"""Allow ``python -m hwdesign`` when the package is installed or on the path."""

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
