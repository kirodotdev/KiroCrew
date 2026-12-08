"""What an engine may run unasked on a local grant's session: nothing.

A session that belongs to a local grant (``crew_api_app_turn``) runs prompts an app
wrote. Its tool calls that reach Kiro Crew's gate wait for the owner
(``_ChatTurn._card_origin``). An agent spec can also pre-approve a tool on the engine's
side (``allowedTools``, a server's ``autoApprove``, ``toolsSettings`` grants, a
``permissions`` block): the engine runs it and Kiro Crew's gate never sees the call.

So such a session starts only where Kiro Crew can keep the engine from doing that:

* On KAS, Kiro Crew projects the spec for each session (``acp.harness.kas``). The
  finished projection loses every rule that allows and asks on every capability
  (``acp.kas_grant_batch.held_to_asking``), and the session is refused when an entry
  would still decide a call by itself (``allowing_entries`` there). The spec is
  not rewritten, so the agent keeps its name, tools, servers and hooks.
* KAS also reads permission rule files by itself. A rule there with ``effect: allow``
  runs its tool unasked and Kiro Crew cannot change it for one session, so the session
  is refused while one is present (:func:`rule_file_refusal`).
* Every other engine is refused (:func:`engine_refusal`).

Which sessions these apply to is a process-local set of session keys, bound by the turn
before it claims its session (``chat_turn.turn_admission``), as an app-owned agent's
binding is (``apps.agent_launch``). No route creates such a session yet.
"""

from __future__ import annotations

import json
import logging
import stat
import threading
from pathlib import Path
from typing import Any, Final

from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS

logger = logging.getLogger(__name__)

#: The turn's refusal row when its session cannot be held to "every tool call asks".
ENGINE_REFUSAL: Final = (
    "This session was started by an app, so every tool call waits for your answer. "
    "Kiro Crew cannot hold that here: {reason}"
)

_OTHER_ENGINE: Final = "this session's agent engine can run a tool without asking Kiro Crew."
_RULE_FILE: Final = (
    "the engine's own permission rule file {path} {problem}, and a rule there runs its "
    "tool without asking Kiro Crew."
)

#: A rule file past this size is not read: refused, like one that does not parse.
_RULE_FILE_MAX_BYTES: Final = 1024 * 1024

_lock = threading.Lock()
# shortcut: a key leaves only when a turn of another owner claims it; the route that
# creates a grant's session unbinds its key when it removes the session.
_grant_sessions: set[str] = set()
#: The bound keys whose batch went to the engine through ``acp.kas_grant_batch.batch_for_session``.
_held_sessions: set[str] = set()


def bind_grant_session(session_key: str) -> None:
    """Record that *session_key* runs a local grant's turn, before its session is claimed."""
    if session_key:
        with _lock:
            _grant_sessions.add(session_key)


def unbind_grant_session(session_key: str) -> None:
    """Forget *session_key*: the slot that holds it is not a grant's."""
    with _lock:
        _grant_sessions.discard(session_key)
        _held_sessions.discard(session_key)


def mark_held(session_key: str) -> None:
    """Record that bound *session_key*'s batch went to the engine with nothing left unasked.

    Called by ``acp.kas_grant_batch.batch_for_session``; a key that is not bound is not marked.
    """
    with _lock:
        if session_key in _grant_sessions:
            _held_sessions.add(session_key)


def _session_held(session_key: str) -> bool:
    """Whether the batch of bound *session_key*'s session went through ``acp.kas_grant_batch.batch_for_session``.

    A session started under a bound key is always sent such a batch, and the key's
    session is never a pooled one (``_slot_backend_allocation_kwargs``), whose batch
    was built under no key. So the mark describes the session registered under the
    key for as long as one is; :func:`refuse_turn` drops it when none is.
    """
    with _lock:
        return session_key in _held_sessions


def is_grant_session(session_key: str) -> bool:
    """Whether a turn bound *session_key* as a local grant's session."""
    with _lock:
        return session_key in _grant_sessions


def engine_refusal(backend: str | None) -> str:
    """Why a grant's session cannot run on *backend*, or ``""`` when it can (KAS).

    Positive identity: only the engine Kiro Crew projects every session's spec to is
    admitted. kiro-cli reads its grants from a file and runs reads inside the session
    folder natively, and no other harness is told its approvals by a spec at all.
    """
    return "" if backend == ACP_BACKEND_KAS else _OTHER_ENGINE


def _may_exist(path: Path) -> bool:
    """Whether *path* is a file, or cannot be ruled out as one (its stat fails otherwise)."""
    try:
        return stat.S_ISREG(path.stat().st_mode)
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return True


def _rule_files() -> list[Path]:
    """The permission rule files the engine reads by itself, those that may be present.

    Only a missing ``workspace-roots`` folder holds no rule file. One that cannot be
    listed is returned itself, and a file that cannot be stat'ed is kept, so
    :func:`_allows` refuses either as unreadable.
    """
    from kiro_crew.config.paths import kiro_home

    home = kiro_home()
    names = ("permissions.yaml", "permissions.json")
    files = [home / "settings" / name for name in names]
    roots = home / "workspace-roots"
    try:
        buckets = sorted(roots.iterdir())
    except (FileNotFoundError, NotADirectoryError):
        buckets = []
    except OSError:
        return [roots]
    files.extend(bucket / name for bucket in buckets for name in names)
    return [f for f in files if _may_exist(f)]


def _allows(path: Path) -> str:
    """What is wrong with rule file *path* for a grant's session, or ``""``.

    A file Kiro Crew cannot read as the engine would is treated as one that allows.
    """
    try:
        if path.stat().st_size > _RULE_FILE_MAX_BYTES:
            return "is too large to check"
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return "could not be read"
    if not text.strip():
        return ""
    try:
        if path.suffix == ".json":
            data = json.loads(text)
        else:
            import yaml  # type: ignore[import-untyped]

            data = yaml.safe_load(text)
    except Exception:  # noqa: BLE001 -- any parse failure is the same answer
        return "could not be parsed"
    if data is None:
        return ""
    rules = data.get("rules") if isinstance(data, dict) else None
    if rules is None and isinstance(data, dict):
        return ""
    if not isinstance(rules, list):
        return "could not be parsed"
    for rule in rules:
        if not isinstance(rule, dict) or rule.get("effect") == "allow":
            return "holds an allow rule"
    return ""


def rule_file_refusal() -> str:
    """Why the engine's own rule files rule out a grant's session, or ``""``.

    Blocking file I/O: call it off the event loop.
    """
    for path in _rule_files():
        problem = _allows(path)
        if problem:
            return _RULE_FILE.format(path=path, problem=problem)
    return ""


def _refuse(slot: Any, reason: str) -> None:
    """End *slot*'s turn on the refusal row, and record the denial."""
    from kiro_crew.dashboard.chat_utils import APP_AGENT_REFUSED_KIND
    from kiro_crew.dashboard.slot_ownership import _record_isolation_denial

    logger.warning(
        "refusing the turn on slot %s: the session belongs to %r and %s",
        slot.key,
        slot._app,
        reason,
    )
    _record_isolation_denial(
        slot._app, "chat_runner.turn_admission", f"slot={slot.key}", "engine-side pre-approval"
    )
    # shortcut: English only; give it a gateway-notice token when a route can
    # create a grant's session and a person reads this row.
    slot.append(
        "error",
        ENGINE_REFUSAL.format(reason=reason),
        "msg msg-err",
        meta={"kind": APP_AGENT_REFUSED_KIND},
    )


async def refuse_turn(state: Any, slot: Any, session_key: str, cfg: Any, retire: Any) -> bool:
    """Bind a grant's session before its claim, or refuse the turn; True when refused.

    Any other slot's key is unbound and the turn goes on untouched. For a grant's
    slot the key is bound first, so a session started for it from here on is sent
    a batch that asks for everything; one already registered under the key that was
    not (a start made before this turn) is retired with *retire*, the turn's own
    ``_retire_app_agent_session``, so the claim cold-starts.
    """
    import asyncio

    from kiro_crew.dashboard.crew_api_app_turn import grant_of

    if not grant_of(slot):
        unbind_grant_session(session_key)
        return False
    bind_grant_session(session_key)
    from kiro_crew.apps.agent_launch import app_agent_turn_backend

    backend = await app_agent_turn_backend(state.sessions, session_key, cfg)
    reason = engine_refusal(backend) or await asyncio.to_thread(rule_file_refusal)
    live = state.sessions.get_provider(session_key)
    if reason or live is None or not _session_held(session_key):
        # Whatever the key's mark described is gone with the session it described.
        with _lock:
            _held_sessions.discard(session_key)
        await retire(state, slot, session_key)
    if reason:
        _refuse(slot, reason)
        return True
    return False


def refuse_claimed(slot: Any, session_key: str, provider: Any) -> bool:
    """Whether the session a grant's turn claimed must not run it; True when refused.

    The read before the claim may have named another engine than the one claimed,
    and a session may have been registered between that read and the claim. The
    claimed one must be KAS and must have been sent its agents while its key was bound.
    """
    if not is_grant_session(session_key):
        return False
    from kiro_crew.apps.agent_launch import launch_provider_backend

    reason = engine_refusal(launch_provider_backend(provider))
    if not reason and not _session_held(session_key):
        reason = "its session was started before Kiro Crew removed the agent's pre-approvals."
    if not reason:
        return False
    _refuse(slot, reason)
    return True
