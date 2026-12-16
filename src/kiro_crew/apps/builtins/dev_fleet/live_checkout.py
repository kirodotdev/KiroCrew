"""Which checkout the running process runs from: its own package's checkout root.

The removal guard reads it so a worktree serving this very process is never removed.
Reached through ``live``, its facade.
"""

from __future__ import annotations

from kiro_crew.apps.builtins.dev_fleet._host import running_package_dir


def _own_checkout_path() -> str | None:
    """Checkout root the RUNNING process's kiro_crew package resolves into.

    A gateway launched directly from a feature worktree (and this backend, its
    subprocess) runs that worktree's code whatever a service unit names. Our own
    module path is ground truth for which checkout is live code right now --
    editable installs resolve ``<checkout>/src/kiro_crew/__init__.py``.
    """
    try:
        package = running_package_dir()
        for parent in (package, *package.parents):
            if (parent / ".git").exists() or (parent / "pyproject.toml").is_file():
                return str(parent)
    except Exception:  # noqa: BLE001 -- identity probe must never crash callers
        return None
    return None
