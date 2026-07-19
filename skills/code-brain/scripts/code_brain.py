#!/usr/bin/env python3
"""Thin skill entry point for the installed Code-Brain CLI."""

try:
    from code_brain.cli import main
except ImportError as error:
    raise SystemExit(
        "Code-Brain is not installed in this harness environment. "
        "Install the repository package, then retry."
    ) from error

raise SystemExit(main())
