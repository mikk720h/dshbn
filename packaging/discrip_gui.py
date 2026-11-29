"""PyInstaller entry point for the windowed GUI (no console window on Windows)."""
import sys

from discrip.cli import gui_argv, main

if __name__ == "__main__":
    sys.exit(main(gui_argv(sys.argv[1:])))  # e.g. discrip-gui -c my.toml, discrip-gui --classic
