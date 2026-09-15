"""PyInstaller entry point for the portable ftms-bridge build.

PyInstaller needs a real script to analyse, but the app is a package normally run
as `python -m ftmsbridge`. This thin launcher just calls the package's `main()`
with the same KeyboardInterrupt -> 130 handling that `ftmsbridge/__main__.py`
uses. From source keep running `python -m ftmsbridge <subcommand>`; this file
exists only so the frozen single-file binary has an entry script.
"""
import sys

from ftmsbridge.__main__ import main

if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
