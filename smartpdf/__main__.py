"""Module entry point for ``python -m smartpdf``."""

import sys

from smartpdf.cli import main

if __name__ == "__main__":
    sys.exit(main())
