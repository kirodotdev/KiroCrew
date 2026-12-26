"""The check that a spawn's data windows open nothing the sandbox hides or seals.

``sandbox_argv._spawn_plan`` imports this module when it plans a spawn, so a helper that only
imports the sandbox never loads it.
"""

from __future__ import annotations

import os

from kiro_crew import sandbox_plan
from kiro_crew.sandbox_moved_stores import _inside
from kiro_crew.sandbox_seals import SandboxCeilingUnsealable
from kiro_crew.terminal_safe import safe_terminal_line


def _there(path: str) -> str:
    """*path*, or the nearest folder above it when nothing is there."""
    while not os.path.lexists(path):
        path = os.path.dirname(path)
    return path


def refuse_a_window_that_drops_a_rule(plan: sandbox_plan.ConfinementPlan) -> None:
    """Refuse a window that would open what a rule closes, on a home that is a link.

    Only the spawn of an app's ``hide_data_home`` on such a home pins its mask roots
    (``data_home_mask.whole_data_home``), and only that spawn is checked, in every window.
    Binding a window covers every mount at and below it, and the launcher puts the masks and
    seals below it back by name. One the host records under the resolved name, below a window
    named as ``$HOME`` is written, would be missed, and the child would reach its path. One
    the window lies in is not put back either; only a caller's mask is there to be opened. An
    absent path counts: the child could create what the host then loads. A read-only window
    is a seal itself. Folders are compared by identity too, for a file system that ignores
    case, an absent path by the nearest folder above it. Two are not counted: a parent pin, as
    the kernel refuses to rename a folder mounted on under any name, and
    ``plan.operator_readonly``, which every window wins over.
    """
    if not plan.identities.hidden_dir_ids:
        return
    real_path = os.path.realpath
    masks = [mask for mask in plan.masks if not mask.cancelled]
    for window in plan.windows:
        real = real_path(window)
        seals = () if window in plan.readonly_windows else plan.readonly
        around = [*(mask.path for mask in masks if mask.origin == "tier"), *seals]
        dropped = any(_inside(real, real_path(path)) for path in around)
        for rules in ([mask.path for mask in masks], seals):
            kept = {real_path(path) for path in rules if sandbox_plan.path_within(path, window)}
            missed = {*map(real_path, rules)} - kept
            dropped |= any(_inside(_there(path), real) for path in missed)
        if dropped:
            raise SandboxCeilingUnsealable(
                f"the data window {safe_terminal_line(window)} would open a path the sandbox "
                "hides or seals, which the launcher would not close again. Refusing the spawn."
            )
