"""Standalone launcher entry point for Nuitka ``--onefile`` packaging."""

import sys

from smartpdf.cli import main

if __name__ == "__main__":
    sys.exit(main())
