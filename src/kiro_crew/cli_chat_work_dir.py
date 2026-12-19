"""The directory a ``kirocrew chat`` run works in.

A terminal chat's backend runs in the directory the command was started in, as
``kiro-cli chat`` does, so a file the person asks for "in this project" lands there
and the command a permission prompt shows runs where they typed ``kirocrew chat``.
``cli_chat_runs`` records the same resolved spelling, so ``--continue`` reopens a chat
where it worked; ``--resume`` from another directory works in that one, because a
recorded entry is agent-writable data and never chooses where a chat runs.

The run's backend is the one the provider factory selects for its session key
(:func:`chat_backend`). Wherever a spawn would refuse the start directory, the chat
falls back to the shared ``<workspace>/cli_chat`` and says so on stderr:

* a start directory that cannot be read any more (removed under the shell);
* on a backend that writes Kiro Crew's keys into the work dir's
  ``.kiro/settings/cli.json`` (``ACP_BACKENDS_TOOL_SEARCH_OVERLAY``,
  ``ACP_BACKENDS_EFFORT_OVERLAY``), one whose ``.kiro`` is a kiro home: that file is
  the person's own kiro-cli defaults, which Kiro Crew never changes;
* on a backend whose every spawn is delegated to kiro-cli's internal sandbox
  (``ACP_BACKENDS_INTERNAL_SANDBOX``), one that sandbox refuses
  (``sandbox_delegation``: it is, holds or sits inside a sealed target);
* on KAS, whose relay route that sandbox confines on macOS
  (``ACP_BACKENDS_RELAY_INTERNAL_SANDBOX``), the same check, even when this spawn
  would take another route;
* on native Windows, on a backend the harness mask covers
  (``WINDOWS_MASK_STATE_FOLDERS``), one the mask's launcher refuses: one that is, or
  holds, the user folder or the data home, a drive root, or one that holds or sits in
  the Kiro Crew program the gateway runs.

The home folder, where a terminal opens, is refused by the last three.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from kiro_crew import platform_compat
from kiro_crew.acp_backends import (
    ACP_BACKENDS_EFFORT_OVERLAY,
    ACP_BACKENDS_INTERNAL_SANDBOX,
    ACP_BACKENDS_TOOL_SEARCH_OVERLAY,
)
from kiro_crew.agent_sdk.backends import ACP_BACKENDS_RELAY_INTERNAL_SANDBOX
from kiro_crew.agent_sdk.tool_gate import WINDOWS_MASK_STATE_FOLDERS
from kiro_crew.cli_chat_run_session import CLI_SESSION_KEY
from kiro_crew.config.loader import _session_work_dir
from kiro_crew.config.paths import config_dir, kiro_home
from kiro_crew.sandbox_delegation import delegated_workspace_exposes_sealed_target
from kiro_crew.terminal_safe import safe_terminal_line

if TYPE_CHECKING:
    from kiro_crew.config import KiroCrewConfig


def chat_backend(cfg: KiroCrewConfig, session_key: str) -> str:
    """The backend the provider factory selects for *session_key*, before it is built.

    The factory's own selection call, with the arguments ``kirocrew chat`` gives it:
    no explicit backend and no required pick. Blocking (it reads config state).
    """
    # Imported here: members and the crewmate pins sit above config in the layering.
    from kiro_crew.crewmate_harness import crewmate_backend_pin
    from kiro_crew.members import select_provider_backend

    return select_provider_backend(
        session_key,
        cfg.agent.member_acp_backend,
        cfg.agent.acp_backend,
        crew_backend=crewmate_backend_pin(cfg, session_key),
        required_pick=None,
    )


def chat_work_dir(backend: str) -> Path:
    """The directory a run on *backend* works in. Blocking (it stats): run it off the loop."""
    try:
        start = Path.cwd().resolve()
    except OSError as exc:
        return _fall_back(f"The directory this chat was started in cannot be read ({exc}).")
    writes_overlay = (
        backend in ACP_BACKENDS_TOOL_SEARCH_OVERLAY or backend in ACP_BACKENDS_EFFORT_OVERLAY
    )
    if writes_overlay and _holds_kiro_home(start):
        return _fall_back(
            f"This chat does not work in {start}: its .kiro folder holds your own "
            "kiro-cli settings, which a chat working there would change."
        )
    if backend in ACP_BACKENDS_INTERNAL_SANDBOX or (
        backend in ACP_BACKENDS_RELAY_INTERNAL_SANDBOX and _relay_route_may_delegate()
    ):
        refusal = delegated_workspace_exposes_sealed_target(start)
        if refusal:
            return _fall_back(f"This chat cannot work in {start}: {refusal}")
    refusal = _windows_mask_refusal(backend, start)
    if refusal:
        return _fall_back(f"This chat cannot work in {start}: {refusal}.")
    return start


def _relay_route_may_delegate() -> bool:
    """Whether a relay spawn here can be one kiro-cli's sandbox confines: macOS only.

    There the relay runs under kiro-cli's seatbelt while its switch is on, which the
    delegation check reads itself (``acp.harness.kas``).
    """
    return sys.platform == "darwin"


def _windows_mask_refusal(backend: str, start: Path) -> str:
    """Why the Windows harness mask's launcher would refuse *start* as the project, or ``""``.

    Asked as the launcher asks it (``sandbox_windows_launcher.project_refusal``), with
    the program folders the spawn's plan names, so a project whose own ``.venv`` runs
    Kiro Crew is refused here as it is at spawn.
    """
    if not platform_compat.IS_WINDOWS or backend not in WINDOWS_MASK_STATE_FOLDERS:
        return ""
    from kiro_crew.sandbox_windows_launcher import project_refusal

    return project_refusal(
        os.path.realpath(start),
        os.path.realpath(os.path.expanduser("~")),
        os.path.realpath(str(config_dir())),
        program=_program_folders(),
    )


def _program_folders() -> list[str]:
    """The program folders ``sandbox_windows.mask_argv`` puts in the spawn's plan, as the
    launcher reads them (``program_folders``)."""
    from kiro_crew.sandbox_tiers import _gateway_package_dir
    from kiro_crew.sandbox_windows_launcher import program_folders

    named = (_gateway_package_dir(), sys.prefix, sys.base_prefix, os.path.dirname(sys.executable))
    plan = {"program": list(dict.fromkeys(os.path.realpath(p) for p in named if os.path.isabs(p)))}
    return program_folders(plan)


def _holds_kiro_home(start: Path) -> bool:
    """Whether *start*'s ``.kiro`` is Kiro Crew's kiro home or the user's own ``~/.kiro``.

    Compared by resolved path, which holds before ``~/.kiro`` exists, and by identity
    for an alias that resolves elsewhere (a bind mount).
    """
    found = start / ".kiro"
    for home in (kiro_home(), Path(os.path.expanduser("~")) / ".kiro"):
        if _same_path(found, home):
            return True
        try:
            if os.path.samefile(found, home):
                return True
        except OSError:
            continue
    return False


def _same_path(a: Path, b: Path) -> bool:
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def working_in_line(work_dir: str, stream: object) -> str:
    """The ``Working in <dir>`` line the REPL prints under its banner, encodable on *stream*.

    A character the codec cannot encode (a CJK name on a strict cp1252 stdout) would
    raise before the first prompt, so it is shown as an ASCII escape instead.
    """
    return _encodable(f"Working in {work_dir}", stream)


def _encodable(text: str, stream: object) -> str:
    """*text* on one line with no live controls, each character *stream* cannot encode escaped."""
    line = safe_terminal_line(text)
    encoding = getattr(stream, "encoding", None)
    if not isinstance(encoding, str) or not encoding:
        encoding = "utf-8"
    try:
        return line.encode(encoding, errors="backslashreplace").decode(encoding)
    except (LookupError, UnicodeError):
        return line.encode("ascii", errors="backslashreplace").decode("ascii")


def _fall_back(why: str) -> Path:
    shared = _session_work_dir(CLI_SESSION_KEY)
    print(_encodable(f"⚠  {why} It works in {shared} instead.", sys.stderr), file=sys.stderr)
    return shared
