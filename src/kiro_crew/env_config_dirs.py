"""Credential folders an environment variable places instead of the home.

A home-relative list (``~/.config/gh``) misses a CLI whose config lives where a
variable points, as gh's does on Windows (``%APPDATA%\\GitHub CLI``). The ``file://``
prompt fence (``acp.kas_prompt_paths``) and the no-card browser upload screen
(``browser_harness.upload``) both read these folders. Neither feeds the sandbox, so
this module hides nothing from the agent.
"""

from __future__ import annotations

import os
from collections.abc import Iterable
from pathlib import Path

#: The folders gh keeps ``hosts.yml`` in, named by its environment
#: (``gh help environment``) as ``(variable, leaf)``: ``GH_CONFIG_DIR``,
#: ``$XDG_CONFIG_HOME/gh`` and, on Windows, ``%APPDATA%\\GitHub CLI``.
GH_CONFIG_ENV = (("GH_CONFIG_DIR", ""), ("XDG_CONFIG_HOME", "gh"), ("APPDATA", "GitHub CLI"))


def env_named_dirs(rows: Iterable[tuple[str, str]]) -> list[Path]:
    """The ``<variable>/<leaf>`` folders of *rows* whose variable holds an absolute path."""
    named = ((os.environ.get(var, ""), leaf) for var, leaf in rows)
    return [Path(value, leaf) for value, leaf in named if os.path.isabs(value)]
