"""PyInstaller entry point (see README, section "Сборка (PyInstaller)")."""

import sys

from slideviewer.app import main

if __name__ == "__main__":
    sys.exit(main())
