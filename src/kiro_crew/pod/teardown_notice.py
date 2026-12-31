"""The sentence `pod up` appends after a clean teardown of a pod it created.

A `stop_pod` that returns 0 is not proof the isolated home is gone: on macOS a
dangling home link survives a teardown that refuses to delete through it, and
the teardown's own leftover check follows the link. So the home's directory
entry is read without following links, and the notice says no home remains
only when that read says the entry does not exist; any other error means its
absence could not be confirmed. A boot that refuses before it creates the home
leaves none to delete, so the notice never claims a home was deleted. The
per-pod env file (checkout, port, overrides) is not part of the teardown, so
the notice promises nothing about how the next `pod up` starts.
"""

from __future__ import annotations

import os
from pathlib import Path


def removed_pod_notice(home: Path) -> str:
    """Say what the clean teardown of a pod this command created left at *home*."""
    try:
        os.lstat(home)
    except (FileNotFoundError, NotADirectoryError):
        return " This command then removed the pod it created, and no isolated home remains."
    except OSError as exc:
        return (
            " This command then stopped the pod it created, but could not confirm "
            f"that its isolated home at {home} is gone: {exc.strerror or exc}."
        )
    return (
        " This command then stopped the pod it created, but the teardown left "
        f"its isolated home in place at {home}."
    )
