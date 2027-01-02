"""What this gateway remembers about AWS hand-outs. Memory only; a restart forgets it.

Four tables, each bounded:

* **bearers**: the bearer a spawn carries, kept as a digest, with the spawn's
  driver, its config file and the sessions the access tool answered there.
  A bearer names a process, not a session: a chat and its sub-agents can share one.
* **asks**: one per call of the access tool that reached the hold, with the
  identity the gateway resolved for it. Only a call the hold saw can be approved.
* **approvals**: one per approval the gate wrote for such a call. Single use,
  bound to the call's arguments and to the identity the hold resolved for it.
* **confirms**: the identities a person confirmed, each with the session the
  yes was given in. A confirm covers every chat of this gateway. It is matched
  on the account and role a request resolves to, never on a profile name or a
  session, and nothing ends it before the gateway stops. An identity YOLO or Trust
  answered for is kept apart (**mode confirms**), with that mode's name: it covers
  only the session the mode answered in, so a chat on neither still asks a person.
  A hand-out reads it for each session the tool answered on the asking process.

Nothing here holds a credential.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import threading
import weakref
from dataclasses import dataclass, field, replace
from typing import Any

from kiro_crew import platform_compat
from kiro_crew.aws_vend import ACCESS_SERVER, ACCESS_TOOL
from kiro_crew.aws_vend.identity import TASK_MAX_CHARS, IdentityKey

#: How long an ask waits for its approval, and an approval for its call. Longer
#: than any approval window a surface offers.
ASK_TTL_SECS = 3600.0
APPROVAL_TTL_SECS = 600.0
_MAX_BEARERS = 4096
_MAX_ASKS = 512
_MAX_APPROVALS = 512
_MAX_CONFIRMS = 4096
#: Sessions kept per bearer; the one the tool answered longest ago goes first.
_MAX_BEARER_SESSIONS = 512
#: The access tool's ``profile`` maxLength. A longer call id is never recorded.
PROFILE_MAX_CHARS = 128
_MAX_CALL_ID_CHARS = 256

#: The clock every expiry here reads; a test replaces it. It keeps counting while the
#: host is suspended, so an ask or an approval ends after its length of real time.
_now = platform_compat.deadline_now


@dataclass
class _Bearer:
    digest: bytes
    host: "weakref.ReferenceType[Any]"
    config_path: str
    #: The sessions the access tool answered on this spawn, the latest one last.
    sessions: dict[str, None] = field(default_factory=dict)


@dataclass(frozen=True)
class Ask:
    """One access-tool call the hold saw, and what the gateway resolved for it."""

    args_digest: str
    profile: str
    task: str
    #: ``None`` when the request did not resolve: such an ask is never approved.
    key: IdentityKey | None
    detail: str = ""
    expires_at: float = 0.0
    #: ``False`` when the host is not served (``resolve.host_is_served``).
    served: bool = True
    #: The approval mode that answered it with no card (``yolo``, ``trust``), else ``""``.
    by: str = ""


@dataclass(frozen=True)
class Approval:
    session_key: str
    tool_call_id: str
    args_digest: str
    profile: str
    key: IdentityKey
    owner: "weakref.ReferenceType[Any] | None"
    token: str
    expires_at: float
    #: The approval mode that gave it (``Ask.by``), ``""`` for a person's.
    by: str = ""


_lock = threading.Lock()
_bearers: dict[bytes, _Bearer] = {}
_asks: dict[str, Ask] = {}
_approvals: list[Approval] = []
#: Each confirmed identity, and the session a person confirmed it in.
_confirms: dict[IdentityKey, str] = {}
#: ``(identity, session)`` a mode answered for -> the mode.
_mode_confirms: dict[tuple[IdentityKey, str], str] = {}  # process-cache-ok: reset() clears it


def reset() -> None:
    """Forget everything (the gateway stopped; a test starts clean)."""
    with _lock:
        _bearers.clear()
        _asks.clear()
        _approvals.clear()
        _confirms.clear()
        _mode_confirms.clear()


def _digest(value: str) -> bytes:
    return hashlib.sha256(value.encode("utf-8")).digest()


def _ref(obj: Any) -> "weakref.ReferenceType[Any] | None":
    try:
        return weakref.ref(obj) if obj is not None else None
    except TypeError:
        return None


# --- arguments ---------------------------------------------------------------


def normalized_args(args: Any) -> dict[str, str] | None:
    """The two arguments the access tool takes, or ``None`` when *args* is not theirs.

    The tool's handler and the gate both digest this form, so an approval binds
    exactly what the person was shown: the profile and the task text.
    """
    if not isinstance(args, dict):
        return None
    profile, task = args.get("profile", ""), args.get("task", "")
    if profile is None:
        profile = ""
    if task is None:
        task = ""
    if not isinstance(profile, str) or not isinstance(task, str):
        return None
    # The tool schema's limits. The hold reads a call before the schema is applied,
    # so a longer one is refused here, where both sides read it, and never kept.
    if len(profile) > PROFILE_MAX_CHARS or len(task) > TASK_MAX_CHARS:
        return None
    return {"profile": profile, "task": task}


def args_digest(args: Any) -> str | None:
    """A stable digest of one call's arguments, or ``None`` if they are not the tool's."""
    normal = normalized_args(args)
    if normal is None:
        return None
    blob = json.dumps(normal, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def is_access_call(event: Any) -> bool:
    """Whether *event* is a call of the access tool, by the transport's trusted identity."""
    return (
        getattr(event, "mcp_identity_trusted", False) is True
        and getattr(event, "mcp_server_name", None) == ACCESS_SERVER
        and getattr(event, "tool_name", None) == ACCESS_TOOL
    )


def call_arguments(event: Any) -> dict[str, str] | None:
    """The arguments the tool will receive for *event*, when the transport vouches for them.

    ``None`` when it does not: an approval is never bound to arguments nobody
    can vouch for. A call with no arguments at all reads as the empty request.
    """
    raw = getattr(event, "raw_tool_params", None)
    if getattr(event, "raw_params_trusted", False) is not True:
        return None
    if isinstance(raw, dict) and set(raw) == {"server", "tool", "arguments"}:
        if (raw["server"], raw["tool"]) != (ACCESS_SERVER, ACCESS_TOOL):
            return None
        raw = raw["arguments"]
    else:
        from kiro_crew.agent_sdk.agent_specs import deferred_call_arguments

        raw, readable = deferred_call_arguments(raw, ACCESS_SERVER, ACCESS_TOOL)
        if not readable:
            return None
    return normalized_args(raw if raw is not None else {})


# --- bearers -----------------------------------------------------------------


def register_bearer(token: str, host: Any, config_path: str) -> bool:
    """Record the bearer one spawn carries. ``False`` when the table is full."""
    ref = _ref(host)
    if not token or ref is None:
        return False
    with _lock:
        for digest in [d for d, b in _bearers.items() if b.host() is None or b.host() is host]:
            _bearers.pop(digest, None)
        if len(_bearers) >= _MAX_BEARERS:
            return False
        _bearers[_digest(token)] = _Bearer(_digest(token), ref, config_path)
        return True


def forget_host(host: Any) -> None:
    """Drop the bearer of *host*: its process is being replaced, or given to another chat."""
    with _lock:
        for digest in [d for d, b in _bearers.items() if b.host() is None or b.host() is host]:
            _bearers.pop(digest, None)


def bearer_host(token: str) -> tuple[Any, str] | None:
    """``(the live driver, its config path)`` for a bearer, or ``None``."""
    if not token:
        return None
    wanted = _digest(token)
    with _lock:
        for digest, bearer in _bearers.items():
            if hmac.compare_digest(digest, wanted):
                host = bearer.host()
                return (host, bearer.config_path) if host is not None else None
    return None


def config_path_for(host: Any) -> str:
    """The config file written for *host*'s spawn, or ``""`` when it has no grant."""
    with _lock:
        for bearer in _bearers.values():
            if bearer.host() is host:
                return bearer.config_path
    return ""


def note_session(host: Any, session_key: str) -> None:
    """Remember that the access tool answered *session_key* on *host*'s spawn."""
    with _lock:
        for bearer in _bearers.values():
            if bearer.host() is host:
                bearer.sessions.pop(session_key, None)
                while len(bearer.sessions) >= _MAX_BEARER_SESSIONS:
                    del bearer.sessions[next(iter(bearer.sessions))]
                bearer.sessions[session_key] = None


def sessions_on(host: Any) -> tuple[str, ...]:
    """The sessions the access tool answered on *host*'s spawn, the latest one first."""
    with _lock:
        for bearer in _bearers.values():
            if bearer.host() is host:
                return tuple(reversed(bearer.sessions))
    return ()


# --- asks --------------------------------------------------------------------


def note_ask(tool_call_id: str, ask: Ask) -> Ask:
    """Record that the hold saw this call, with what the gateway resolved for it."""
    if not tool_call_id or len(tool_call_id) > _MAX_CALL_ID_CHARS:
        return ask
    with _lock:
        now = _now()
        for call_id in [c for c, a in _asks.items() if a.expires_at <= now]:
            _asks.pop(call_id, None)
        if (known := _asks.get(tool_call_id)) and known.args_digest == ask.args_digest:
            return known
        if len(_asks) >= _MAX_ASKS and tool_call_id not in _asks:
            _asks.pop(next(iter(_asks)))
        _asks[tool_call_id] = replace(ask, expires_at=now + ASK_TTL_SECS)
        return _asks[tool_call_id]


def note_answered_by(tool_call_id: str, mode: str) -> None:
    """Record that approval *mode* answers this call's ask, so its confirm is the mode's."""
    with _lock:
        ask = _asks.get(tool_call_id or "")
        if ask is not None:
            _asks[tool_call_id] = replace(ask, by=mode)


def ask_for(tool_call_id: str) -> Ask | None:
    with _lock:
        ask = _asks.get(tool_call_id or "")
        return ask if ask is not None and ask.expires_at > _now() else None


def unresolved(args: Any) -> Ask | None:
    """The latest ask with these arguments when it did not resolve, else ``None``."""
    digest = args_digest(args)
    with _lock:
        now = _now()
        for ask in reversed(list(_asks.values())):
            if ask.expires_at > now and digest is not None and ask.args_digest == digest:
                return ask if ask.key is None else None
    return None


# --- approvals ---------------------------------------------------------------


def note_approval(session_key: str, gate_event: Any, owner: Any = None) -> str:
    """Record the approval the gate is writing for one access-tool call; its token or ``""``.

    Records nothing unless the hold saw this very call and resolved an identity
    for it, and the transport vouches for the tool's identity and its arguments.
    An approval some rung wrote without consulting the hold therefore leaves no
    record, and the tool is then refused.
    """
    if not session_key or not is_access_call(gate_event):
        return ""
    call_id = getattr(gate_event, "tool_call_id", "") or ""
    args = call_arguments(gate_event)
    digest = args_digest(args) if args is not None else None
    if not call_id or digest is None:
        return ""
    with _lock:
        now = _now()
        ask = _asks.get(call_id)
        if (
            ask is None
            or ask.expires_at <= now
            or ask.key is None
            or not hmac.compare_digest(ask.args_digest, digest)
        ):
            return ""
        # One call, one approval: the ask is spent with it.
        _asks.pop(call_id, None)
        _approvals[:] = [a for a in _approvals if a.expires_at > now]
        if len(_approvals) >= _MAX_APPROVALS:
            return ""
        approval = Approval(
            session_key,
            call_id,
            digest,
            ask.profile,
            ask.key,
            _ref(owner),
            secrets.token_urlsafe(16),
            now + APPROVAL_TTL_SECS,
            ask.by,
        )
        _approvals.append(approval)
        return approval.token


def revoke_approval(token: str) -> None:
    """Drop an approval whose answer never reached the harness."""
    with _lock:
        _approvals[:] = [a for a in _approvals if a.token != token]


def invalidate_call(session_key: str, tool_call_id: str) -> None:
    """A denied or cancelled call leaves neither its ask nor an approval behind."""
    with _lock:
        _asks.pop(tool_call_id or "", None)
        _approvals[:] = [
            a
            for a in _approvals
            if not (a.session_key == session_key and a.tool_call_id == tool_call_id)
        ]


def invalidate_session(session_key: str) -> None:
    """A turn cancel: no approval of this session waits for its call any more.

    The identities already confirmed stay: the session goes on.
    """
    with _lock:
        _approvals[:] = [a for a in _approvals if a.session_key != session_key]


def take_approval(session_key: str, args: Any) -> Approval | None:
    """Spend the approval for this session's call with these arguments, if one exists."""
    digest = args_digest(args)
    with _lock:
        now = _now()
        for i, approval in enumerate(_approvals):
            if (
                approval.expires_at > now
                and approval.session_key == session_key
                and digest is not None
                and hmac.compare_digest(approval.args_digest, digest)
            ):
                return _approvals.pop(i)
    return None


# --- confirms ----------------------------------------------------------------


def confirm(key: IdentityKey, session_key: str, by: str = "") -> str:
    """Record a yes for *key*, given in *session_key*; the session of an earlier yes, or ``""``.

    The first yes for an identity is a person's, on the card that showed it. It
    stays the one on record: a later call rides on it and adds nothing. One an
    approval mode gave (*by*) is recorded for that session alone.
    """
    with _lock:
        earlier = _confirms.get(key, "")
        if by and not earlier:
            if (key, session_key) not in _mode_confirms and len(_mode_confirms) >= _MAX_CONFIRMS:
                _mode_confirms.pop(next(iter(_mode_confirms)))
            _mode_confirms[(key, session_key)] = by
        elif not earlier:
            if len(_confirms) >= _MAX_CONFIRMS:
                _confirms.pop(next(iter(_confirms)))
            _confirms[key] = session_key
        return earlier


def mode_confirms() -> list[tuple[IdentityKey, str, str]]:
    """Every ``(identity, session, mode)`` an approval mode confirmed, oldest first.

    A person's yes is left out: its card says it lasts until Kiro Crew restarts.
    """
    with _lock:
        return [(key, session, by) for (key, session), by in _mode_confirms.items()]


def restore_mode_confirms(confirms: list[tuple[IdentityKey, str, str]]) -> None:
    """Give back the confirms :func:`mode_confirms` listed before a planned restart."""
    with _lock:
        for key, session, by in confirms[:_MAX_CONFIRMS]:
            if (key, session) not in _mode_confirms and len(_mode_confirms) >= _MAX_CONFIRMS:
                _mode_confirms.pop(next(iter(_mode_confirms)))
            _mode_confirms[(key, session)] = by


def confirmed_in(key: IdentityKey | None, *sessions: str) -> str:
    """The session *key* was confirmed in, or ``""`` when it is not confirmed.

    A person's yes counts for every caller. One an approval mode gave counts only when
    it was given in one of *sessions*, the first that has one.
    """
    with _lock:
        if key is None:
            return ""
        by_mode = next((name for name in sessions if (key, name) in _mode_confirms), "")
        return _confirms.get(key, "") or by_mode


def confirmed_by(key: IdentityKey | None, *sessions: str) -> str:
    """The mode (``yolo``, ``trust``) whose yes a hand-out of *key* to *sessions* rests on.

    ``""`` when a person confirmed *key*, in any session, or when nobody did.
    """
    with _lock:
        if key is None or key in _confirms:
            return ""
        return next((by for name in sessions if (by := _mode_confirms.get((key, name)))), "")


def chat_shared(host: Any) -> bool:
    """Whether chat runtime sharing placed *host*'s process, so several chats may be on it.

    One process has one environment and so one bearer: a request cannot say
    which of its chats asks, so its record could not name the chat. Nothing is
    confirmed or handed out on such a process.
    """
    from kiro_crew.runtime_ownership import RUNTIME_OWNERSHIP

    return RUNTIME_OWNERSHIP.placed_by_sharing(host)
