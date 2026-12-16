"""PyInstaller entry point for the a-train executable.

A package's own ``__main__`` module cannot be frozen directly — its relative
imports resolve against ``__main__`` instead of the package — so the build
runs the installed package's entry through this script instead.
"""

from a_train.__main__ import main

if __name__ == "__main__":
    raise SystemExit(main())
