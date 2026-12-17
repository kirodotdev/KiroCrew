"""The kiro-cli release floors a KAS relay spawn warns below, and their notices.

The agent-prompt floor moved here whole from :mod:`kiro_crew.acp.harness.kas`,
which imports the names it uses back, so that module stays the import path its
callers use.
"""

from __future__ import annotations

import os
import shlex
import shutil
import sys
from collections.abc import Mapping

from kiro_crew.kiro_cli_bundle import is_bundled_kiro_cli, powershell_single_quoted

#: Oldest kiro-cli whose KAS applies a ``customAgents`` prompt: 2.33.1 ships KAS
#: 0.66.58 (``kas/worker-kit-live.jsonl``, ``kas/markdown-agent-live.jsonl``).
#: KAS 0.66.43 (kiro-cli 2.32.0) dropped the prompt of every custom agent.
KAS_AGENT_PROMPT_MIN_KIRO_CLI: tuple[int, int, int] = (2, 33, 1)

#: Whether the notices spell their step for Windows.
_ON_WINDOWS = sys.platform == "win32"


def kiro_cli_update_step(
    binary: str,
    environ: Mapping[str, str],
    *,
    windows: bool | None = None,
    then: str = "restart Kiro Crew",
) -> str:
    """The step that updates the kiro-cli at *binary* itself, not the one on ``PATH``.

    Crew pins an install directory ahead of ``PATH`` (``kiro_cli.known_kiro_cli_dirs``),
    so a bare ``kiro-cli update`` typed in a shell can update another copy. The
    desktop app's bundled copy changes only with the app. A Homebrew cask or a
    Toolbox install is updated by its own manager: its self-update would write into
    the manager's folder. Any other copy updates itself, run by its full path, the
    command on a line of its own. *windows* defaults to this host; *then* is what the
    person does after it. Blocking: reads the real path.
    """
    if windows is None:
        windows = _ON_WINDOWS
    if is_bundled_kiro_cli(binary, environ):
        return "To update that copy, update the Kiro Crew app, then restart it."
    real = os.path.realpath(binary).replace("\\", "/").lower()
    if "/caskroom/" in real or (".app/" in real and _kiro_cli_cask_installed()):
        command = "brew upgrade --cask kiro-cli"
    elif "/.toolbox/" in real:
        command = "toolbox update kiro-cli"
    elif windows:
        # The call operator runs a quoted path in PowerShell; the powershell.exe
        # wrapper lets the same line run from cmd.exe (``kiro_cli_bundle.login_commands``).
        command = (
            f'powershell.exe -NoProfile -Command "& {powershell_single_quoted(binary)} update"'
        )
    else:
        command = f"{shlex.quote(binary)} update"
        # A copy in a folder the person cannot write (``/usr/local/bin``) updates
        # only as root.
        folder = os.path.dirname(os.path.realpath(binary))
        if os.path.isdir(folder) and not os.access(folder, os.W_OK):
            command = f"sudo {command}"
    return f"To update that copy, run this, then {then}:\n{command}"


def _kiro_cli_cask_installed() -> bool:
    """Whether Homebrew holds a kiro-cli cask, read beside the ``brew`` on ``PATH``.

    A cask installs ``Kiro CLI.app`` into the Applications folder, so that copy's
    real path names no Caskroom; the cask's own folder says Homebrew owns it.
    Blocking: one ``PATH`` lookup and one stat.
    """
    brew = shutil.which("brew")
    if not brew:
        return False
    # The prefix ``brew`` is linked from (``<prefix>/bin/brew``): its real path is
    # inside the Homebrew repository, which holds no Caskroom.
    prefix = os.path.dirname(os.path.dirname(brew))
    return os.path.isdir(os.path.join(prefix, "Caskroom", "kiro-cli"))


def _below(version: tuple[int, int, int] | None, minimum: tuple[int, int, int], binary: str) -> str:
    """``kiro-cli <version> at <binary> is older than <minimum>``, or ``""`` when it is not."""
    if version is None or version >= minimum or not binary:
        return ""
    installed, floor = (".".join(map(str, v)) for v in (version, minimum))
    return f"kiro-cli {installed} at {binary} is older than {floor}"


def kas_agent_prompt_issue(
    version: tuple[int, int, int] | None, binary: str, environ: Mapping[str, str]
) -> str:
    """The upgrade notice for a relay-route KAS on the kiro-cli at *binary*, or ``""``.

    *version* is read from that same *binary*, the file the relay spawns. Warn,
    never refuse: the chat still runs, without the agent's own prompt. An unknown
    version says nothing, as for the steer floor (``steer_version_issue``).
    Blocking: :func:`kiro_cli_update_step` reads the real path.
    """
    below = _below(version, KAS_AGENT_PROMPT_MIN_KIRO_CLI, binary)
    if not below:
        return ""
    step = kiro_cli_update_step(binary, environ)
    return f"This chat runs without its agent's own prompt: {below}. {step}"


#: Oldest kiro-cli whose bundled KAS names Kiro Crew as the client: 3.4.0 ships KAS
#: 0.66.111 (kiro-cli ``package.json`` catalog at tag ``v3.4.0``). KAS before 0.66.94
#: does not know the ``kirocrew`` client name and treats the chat as an IDE client;
#: 3.2.0 (KAS 0.66.95) through 3.3.0 (KAS 0.66.102) name it as kiro-cli instead.
KAS_CLIENT_ORIGIN_MIN_KIRO_CLI: tuple[int, int, int] = (3, 4, 0)


def kas_client_origin_issue(
    version: tuple[int, int, int] | None, binary: str, environ: Mapping[str, str]
) -> str:
    """The upgrade notice for a relay-route KAS that misnames its client, or ``""``.

    Warn, never refuse, like :func:`kas_agent_prompt_issue`, which reads the same
    *binary*: the chat still runs. An unknown version says nothing.
    """
    below = _below(version, KAS_CLIENT_ORIGIN_MIN_KIRO_CLI, binary)
    if not below:
        return ""
    step = kiro_cli_update_step(binary, environ)
    return f"The Kiro service may not know this chat is Kiro Crew: {below}. {step}"


#: Oldest kiro-cli whose KAS sends background jobs the way Kiro Crew reads them:
#: 3.11.0 relayed KAS 0.66.168, the first engine seen sending the job frames and the
#: ``turn_start`` / ``turn_end`` of a job's wake (``acp/kas_background_jobs.py``).
#: The bundled engine is pinned past it (``acp/kas_pin.py``).
KAS_JOBS_MIN_KIRO_CLI: tuple[int, int, int] = (3, 11, 0)


def kas_jobs_floor_met(version: tuple[int, int, int] | None) -> bool:
    """Whether a relay-route KAS on kiro-cli *version* may get background jobs.

    An unknown version says nothing here: the engine's own ``initialize`` answer then
    decides (``kas_background_jobs.engine_has_jobs``).
    """
    return version is None or version >= KAS_JOBS_MIN_KIRO_CLI
