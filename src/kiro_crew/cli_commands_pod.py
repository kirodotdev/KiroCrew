"""``kirocrew pod``: each verb is handed to :mod:`kiro_crew.pod.cli`.

An owner of the mirror facade ``kiro_crew.cli_commands``: callers and tests reach every
name here as ``kiro_crew.cli_commands.<name>``, and a patch through the facade reaches
this module. This module never imports the facade.
"""

from __future__ import annotations

import argparse


def _pod(args: argparse.Namespace) -> None:
    """Dispatch ``kirocrew pod <verb>`` to the pod verb layer (isolated worktree
    test instances)."""
    from kiro_crew.pod.cli import dispatch

    dispatch(args)
