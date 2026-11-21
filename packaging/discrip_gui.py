"""PyInstaller entry point for the windowed GUI (no console window on Windows)."""
import sys

from discrip.cli import main

if __name__ == "__main__":
    sys.exit(main([*sys.argv[1:], "gui"]))  # e.g. discrip-gui -c my.toml
