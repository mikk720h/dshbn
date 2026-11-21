"""PyInstaller entry point for the command-line program."""
import sys

from discrip.cli import main

if __name__ == "__main__":
    sys.exit(main())
