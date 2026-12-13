"""PyInstaller entry point for the optional Windows self-contained CLI.

This is NOT loaded into KiroCrew's Python runtime; the executable remains an
explicit out-of-process ACP child. Ship only if built and tested on Windows.
"""
from kiro_byo.acp.acp_adapter import main

if __name__ == "__main__":
    raise SystemExit(main())
