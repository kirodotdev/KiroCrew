"""Which files a KAS agent's ``file://`` prompt may be read from.

On KAS, Crew reads a ``file://`` prompt itself and ships the text over the wire
(:func:`kiro_crew.acp.kas_agents.resolve_prompt`), so the path a spec names
decides which file's contents reach the engine and the model. This module is the
one answer to "may this resolved path be inlined", and it is the same answer for
a relative path and an absolute one: a relative ``file://`` is anchored to the
agents directory and resolved, symlinks included, before it is asked.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

from kiro_crew.security import as_written_refusal, is_sensitive_canonical_path, is_sensitive_path

#: Pseudo-filesystems whose contents are process/kernel state, not documents.
#: ``/proc/<pid>/environ`` is the sharp edge: the gateway's own environment.
_PSEUDO_FS_ROOTS = ("/proc", "/sys", "/dev")

#: ``$HOME``-relative credential stores a prompt read must not reach that
#: ``is_sensitive_path`` leaves readable to the agent's own file tools. ``gh``
#: keeps its OAuth token in ``hosts.yml`` here. Fenced for this reader only: a
#: prompt is shipped off the host, a file the agent's tools read is not, so this
#: list widens nothing the sandbox or the tool gate decides.
_PROMPT_ONLY_HOME_SECRETS = (".config/gh",)

#: The other folders gh keeps ``hosts.yml`` in, named by its environment
#: (``gh help environment``): ``GH_CONFIG_DIR``, ``$XDG_CONFIG_HOME/gh`` and, on
#: Windows, ``%APPDATA%\\GitHub CLI``. Each one whose variable holds an absolute
#: path is fenced like ``~/.config/gh``.
_GH_CONFIG_ENV = (("GH_CONFIG_DIR", ""), ("XDG_CONFIG_HOME", "gh"), ("APPDATA", "GitHub CLI"))

#: Data-home leaves the prompt read refuses, also outside ``is_sensitive_path``.
#: The receipt-only HMAC key is ``apps.install_receipt._SECRET_FILE``; the
#: per-token identity mappings are ``session_token_<sha256>.sig``
#: (``session_token_sig._sig_path``). The receipt key sits directly in the data home;
#: every file in the ``session-tokens`` directory under it is refused too.
_PROMPT_ONLY_DATA_HOME_FILES = ("app_receipt_secret",)
_SESSION_TOKEN_SIG_PREFIX = "session_token_"
_SESSION_TOKEN_SIG_SUFFIX = ".sig"


def _under(posix: str, root: str) -> bool:
    return posix == root or posix.startswith(root + "/")


def _anchors(paths: list[Path]) -> set[str]:
    """Each of *paths* both as written and resolved, casefolded.

    The candidate is resolved, so an anchor must be too: a symlinked
    ``~/.config/gh`` (a dotfile manager's) or data home would otherwise compare a
    canonical target against a link's own name. The
    lexical form is kept for an anchor whose resolution fails.
    """
    out: set[str] = set()
    for p in paths:
        out.add(p.as_posix().casefold())
        try:
            out.add(p.resolve().as_posix().casefold())
        except (OSError, RuntimeError):
            pass
    return out


def _gh_config_dirs() -> list[Path]:
    """The gh config folders :data:`_GH_CONFIG_ENV` names in this environment."""
    named = ((os.environ.get(var, ""), leaf) for var, leaf in _GH_CONFIG_ENV)
    return [Path(value, leaf) for value, leaf in named if os.path.isabs(value)]


def _data_homes() -> set[str]:
    """The data home as configured and at its default."""
    from kiro_crew.config.paths import CONFIG_DIR_LEAF, KIRO_BASE_DIR_NAME, config_dir

    return _anchors([Path.home() / KIRO_BASE_DIR_NAME / CONFIG_DIR_LEAF, config_dir()])


def _is_data_home_secret(folded: str) -> bool:
    from kiro_crew.session_token_sig import SESSION_TOKEN_DIR

    parent, _, name = folded.rpartition("/")
    homes = _data_homes()
    records_home, _, records_leaf = parent.rpartition("/")
    if records_leaf == SESSION_TOKEN_DIR and records_home in homes:
        return True
    if parent not in homes:
        return False
    if name in _PROMPT_ONLY_DATA_HOME_FILES:
        return True
    return name.startswith(_SESSION_TOKEN_SIG_PREFIX) and name.endswith(_SESSION_TOKEN_SIG_SUFFIX)


def _is_sensitive(resolved: str) -> bool:
    """The ``is_sensitive_path`` verdict for *resolved*, inline when that is sound.

    Off the event loop, where KAS builds a session's agents, a spelling that a
    strict ``realpath`` resolves to itself is canonical, so
    :func:`security.is_sensitive_canonical_path` answers it inline and a resolver
    pool that misses its budget under load cannot refuse a healthy prompt file.
    A ``Path.resolve()`` that met a link loop or a part it cannot read can return
    a spelling that still holds a link (``a/loop/../d/f`` comes back as ``a/d/f``
    with ``d`` never followed), and a lexical match would miss where ``d``
    points; such a spelling goes to the re-resolving ``is_sensitive_path``. On
    the loop the strict ``realpath`` is itself a blocking call, so the bounded
    gate answers.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        return is_sensitive_path(resolved)
    try:
        canonical = os.path.realpath(resolved, strict=True) == resolved
    except (OSError, ValueError):
        canonical = False
    return (is_sensitive_canonical_path if canonical else is_sensitive_path)(resolved)


def is_unsafe_prompt_path(path: Path, handed: Path | None = None) -> bool:
    """True if the RESOLVED *path* must not be read and inlined into a KAS prompt.

    *path* must already be resolved (``Path.resolve``), so a symlink is judged by
    its target. Blocks the credential and governance locations
    ``is_sensitive_path`` knows, the pseudo-filesystems, the prompt-only
    credential stores in :data:`_PROMPT_ONLY_HOME_SECRETS` and
    :data:`_GH_CONFIG_ENV`, and the data-home receipt key and session-token
    mappings.

    The first check is :func:`_is_sensitive`. *handed* is the spelling the spec named
    before *path* was resolved, judged as written too (``security.as_written_refusal``):
    a store under a profile folder held in its written spelling is named only there.
    """
    if _is_sensitive(str(path)):
        return True
    if handed is not None:
        spelled = os.path.abspath(handed)
        if as_written_refusal(str(path), pre_resolved=True, handed=spelled) is not None:
            return True
    folded = path.as_posix().casefold()
    roots = [Path(r) for r in _PSEUDO_FS_ROOTS]
    roots += [Path.home() / rel for rel in _PROMPT_ONLY_HOME_SECRETS]
    roots += _gh_config_dirs()
    if any(_under(folded, anchor) for anchor in _anchors(roots)):
        return True
    return _is_data_home_secret(folded)
