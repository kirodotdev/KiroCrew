"""What a resume does with a recorded cwd its new process cannot read.

A conversation that worked in its ``$KIROCREW_SCRATCH`` records that tree as its cwd,
and the sandbox hides it from the next process. ``_stored_cwd_is_hidden_scratch``
decides whether a resume drops such a cwd, and ``_note_skipped_hidden_cwd`` tells the
chat once that it did (``HIDDEN_SCRATCH_CWD_NOTICE``). ``get_or_create`` imports each of
these and stays the path callers and tests import them from. None is a
``SessionAllocationService`` member: each takes its inputs as arguments and imports
what it reads at call time. ``_stored_cwd_is_hidden_scratch`` is blocking and runs off
the event loop at its call sites.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from kiro_crew.edition_locks import runtime_fabric_on


def _stored_cwd_is_hidden_scratch(
    stored_cwd: str, shared_scratch: object, session_key: str, backend_override: str | None
) -> bool:
    """Whether a resumed session's recorded cwd is a scratch tree its new process cannot read.

    Each process gets its own directory under the scratch root, and the sandbox hides
    every other one. A conversation that worked in its ``$KIROCREW_SCRATCH`` records
    that directory as its cwd, but its next process gets a fresh tree, so the old one
    is hidden from it and the child cannot read its own working directory (kiro-cli
    exits at start-up with ``EPERM ... uv_cwd`` on macOS). The tree the spawn shares
    (``shared_scratch``) is re-exposed to it, so a cwd inside that one is kept. A session
    that starts unsandboxed hides nothing, so its cwd is kept too: its tier is
    ``agent.sandbox`` after the governance floor, raised to the ``agent.harness_sandbox``
    floor of the backend the provider factory selects for *session_key* and
    *backend_override*, then to the chat's floor.
    Native Windows applies no scratch-root mask at all: a Kiro spawn is delegated to
    Kiro's own sandbox and Crew has no Windows sandbox backend, so the cwd is kept there.
    On every platform a cwd that is not a directory (the scratch sweep removed or
    quarantined its tree) is unreadable too, so it is never kept.
    """
    from kiro_crew import platform_compat
    from kiro_crew.agent_scratch import scratch_root
    from kiro_crew.agent_sdk.tool_gate import harness_sandbox_mode
    from kiro_crew.chat_sandbox_floor import session_tier
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.crewmate_harness import crewmate_backend_pin
    from kiro_crew.members import select_provider_backend
    from kiro_crew.sandbox_tiers import _clamp_sandbox_mode, configured_sandbox_mode

    path = Path(os.path.realpath(stored_cwd))
    if not path.is_relative_to(os.path.realpath(scratch_root())):
        return False
    if not os.path.isdir(path):
        return True
    if platform_compat.IS_WINDOWS:
        return False
    try:
        mode = _clamp_sandbox_mode(configured_sandbox_mode())
        # A floor only raises a tier, so only an "off" tier needs the session's backend.
        if mode == "off":
            cfg = KiroCrewConfig.load()
            backend = select_provider_backend(
                session_key,
                cfg.agent.member_acp_backend,
                cfg.agent.acp_backend,
                backend_override=backend_override,
                crew_backend=(
                    crewmate_backend_pin(cfg, session_key) if backend_override is None else None
                ),
                required_pick=None,
            )
            mode = session_tier(
                harness_sandbox_mode(backend, mode, cfg.agent.harness_sandbox), session_key
            )
            if mode == "off":
                return False
    except Exception:
        # An unreadable config or backend counts as masked: the session then starts
        # in its default directory, which it can always read.
        pass
    if shared_scratch is not None and path.is_relative_to(os.path.realpath(str(shared_scratch))):
        return False
    return True


#: ``startup_notice`` token for a start that left a hidden scratch cwd behind.
HIDDEN_SCRATCH_CWD_NOTICE = "hidden_scratch_cwd_skipped"


def _note_moved_scratch(session_key: str, previous: Path | None, provider: Any) -> None:
    """Queue the ``[SCRATCH MOVED]`` note when a resume started outside *previous*.

    *previous* is the directory the chat was bound to before this start; the
    provider's ``work_scratch_dir`` is the one it has now. Never raises: the note
    is advice, and the start it follows has succeeded.
    """
    if previous is None:
        return
    try:
        current = getattr(provider, "work_scratch_dir", None)
        if not isinstance(current, Path) or current == previous:
            return
        from kiro_crew import agent_scratch
        from kiro_crew.context_assembly import scratch_moved

        if runtime_fabric_on():
            from kiro_crew import session_scratch_fabric  # noqa: PLC0415 -- on only

            session_scratch_fabric.note_moved(
                session_key, previous, current, agent_scratch.rescue_dir()
            )
            return
        scratch_moved.note_moved(session_key, previous, current, agent_scratch.rescue_dir())
    except Exception:  # noqa: BLE001 - advice must never fail a start
        import logging

        logging.getLogger(__name__).debug("could not note a moved scratch tree", exc_info=True)


def _note_skipped_hidden_cwd(provider: Any, skipped_cwd: str) -> None:
    """Tell the chat its folder could not be reopened, once, on the provider's start."""
    if not skipped_cwd or getattr(provider, "startup_notice", None) is not None:
        # A notice the start itself left (a cloud reopen) is not overwritten.
        return
    provider.startup_notice = (
        HIDDEN_SCRATCH_CWD_NOTICE,
        f"This chat's folder {skipped_cwd} was a temporary folder from an earlier "
        "run and can't be opened anymore. The chat now works in the default folder.",
    )
