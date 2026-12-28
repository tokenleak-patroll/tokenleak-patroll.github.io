"""Allow `python3 -m tokenleak_guard scan ...` execution."""

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
