"""A recorder of the listings and stats that reach through a link, for link-screen tests."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest


def probes_below(monkeypatch: pytest.MonkeyPatch, link: Path) -> list[tuple[str, str]]:
    """A list that collects each listing, stat or lstat that runs through *link*.

    A listing or a stat of the link itself follows it, and so does any call on a
    path below it. An lstat of the link itself reads only the link. Windows spells
    a share root with a final separator. The list drops that separator before it
    compares paths.
    """
    probes: list[tuple[str, str]] = []
    spelled = str(link).rstrip(os.sep)

    def recorded(name: str, real: Callable[..., Any], itself: bool) -> Callable[..., Any]:
        def call(path: Any = ".", *args: Any, **kwargs: Any) -> Any:
            if isinstance(path, (str, os.PathLike)):
                text = os.fspath(path)
                if (itself and text == spelled) or text.startswith(spelled + os.sep):
                    probes.append((name, text))
            return real(path, *args, **kwargs)

        return call

    monkeypatch.setattr(os, "scandir", recorded("scandir", os.scandir, True))
    monkeypatch.setattr(os, "stat", recorded("stat", os.stat, True))
    monkeypatch.setattr(os, "lstat", recorded("lstat", os.lstat, False))
    return probes
