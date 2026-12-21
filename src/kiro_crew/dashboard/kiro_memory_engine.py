"""Borrow a live Kiro agent engine process for a session-less ``_kiro/memory/*`` read.

The Kiro Memory read routes (RFC: ``docs/request-for-change/rfc-kiro-memory-source.md``)
read the person's Kiro memories through the engine that holds them. A page load never
starts an engine: a cold start costs seconds and memory. So :func:`borrow` only takes a
KAS runtime that is already up, from two places, in this order:

1. the runtime of the owner's own personal chat: a live session whose provider stated
   ``read_only`` Kiro memory, which ``kas_memory.memory_plan`` grants to that chat alone;
2. the gateway's background runtime.

Either one is taken only when it is KAS, alive, and provably spawned under the account
signed in now (:func:`~kiro_crew.kiro_prerequisite_spawn_identity.spawned_under`). An
unstamped process, or one stamped by another account, is never borrowed: its store is
not this person's. That test is also the routes' proof of a sign-in: it needs a
nonempty live fingerprint equal to the process's stamp.

KAS is judged on the runtime itself (``acp_backend``), not on the configured backend:
a KAS chat still running after the owner picked another harness is still the owner's
own engine, and is still borrowed until it ends.

:func:`send` holds a tenancy claim on the runtime for the call, so a recycle cannot end
the process under it, and sends only the read methods in :data:`READ_METHODS`.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any

from kiro_crew.agent_sdk.backends import ACP_BACKEND_KAS

logger = logging.getLogger("kiro_crew.dashboard.kiro_memory_engine")

#: The only engine methods the read routes send.
READ_METHODS: frozenset[str] = frozenset(
    {"_kiro/memory/list", "_kiro/memory/get", "_kiro/memory/getSyncStatus"}
)
#: Bounds one call. The first list on a process for a synced account waits for the
#: engine's cloud pull, so the bound stays well above a local read; it guards a
#: hung engine holding the page and the tenancy claim.
CALL_TIMEOUT_SECS = 30.0
#: The fixed log tag of one engine send, so a pod run can count sends in the log.
SEND_LOG_TAG = "kiro_memory.engine_send"

SOURCE_CHAT = "chat"
SOURCE_BACKGROUND = "background"


@dataclass(frozen=True)
class Borrowed:
    """A runtime this call may use, and where it came from."""

    runtime: Any
    source: str


class EngineUnavailable(Exception):
    """The engine did not answer: dead, timed out, or refused the call."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _is_kas_and_alive(runtime: Any) -> bool:
    try:
        return (
            runtime is not None
            and runtime.acp_backend == ACP_BACKEND_KAS
            and runtime.is_alive() is True
        )
    except Exception:  # noqa: BLE001 - a runtime that cannot answer is not borrowed
        return False


def _spawned_under_live(holder: Any, live: str) -> bool:
    from kiro_crew.kiro_prerequisite import spawned_under

    try:
        return spawned_under(holder, live) is True
    except Exception:  # noqa: BLE001 - an unreadable stamp proves nothing
        return False


def _chat_runtime(provider: Any) -> Any:
    # A started chat provider's ``client`` is its ``AcpSessionProvider``, and that
    # holds the shared ``AcpRuntime`` as ``_runtime``: the same read
    # ``kiro_prerequisite_spawn_identity.spawn_identity_of`` makes for the stamp.
    return getattr(getattr(provider, "client", None), "_runtime", None)


def _busy(provider: Any) -> bool:
    from kiro_crew.session_parts.provider_probes import _provider_has_active_turn

    try:
        return _provider_has_active_turn(provider) is True
    except Exception:  # noqa: BLE001 - unknown counts as busy, so an idle one wins
        return True


def _activity(provider: Any) -> float:
    value = getattr(provider, "session_activity_at", None)
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


def _personal_chat_candidates(sessions: Any, live: str) -> list[Borrowed]:
    """Live runtimes of the owner's own personal chats, best first."""
    from kiro_crew.constants import is_owner_minted_session_key
    from kiro_crew.members import is_member_session_key

    try:
        keys = sorted(sessions.session_keys())
    except Exception:  # noqa: BLE001 - no listing, no chat candidate
        return []
    ranked: list[tuple[bool, float, str, Borrowed]] = []
    for key in keys:
        if not is_owner_minted_session_key(key) or is_member_session_key(key):
            continue
        # Marked to restart on the current sign-in: its process may hold the previous one.
        if sessions.is_retiring(key):
            continue
        provider = sessions.get_provider(key)
        if provider is None or getattr(provider, "kas_memory_mode", None) != "read_only":
            continue
        runtime = _chat_runtime(provider)
        if not _is_kas_and_alive(runtime) or not _spawned_under_live(provider, live):
            continue
        # Idle before busy, then the most recent activity, then the key: a defined pick.
        ranked.append((_busy(provider), -_activity(provider), key, Borrowed(runtime, SOURCE_CHAT)))
    ranked.sort(key=lambda row: (row[0], row[1], row[2]))
    return [row[3] for row in ranked]


def _background_candidate(sessions: Any, live: str) -> Borrowed | None:
    peek = getattr(sessions, "peek_background_runtime", None)
    if not callable(peek):
        return None
    try:
        runtime = peek()
    except Exception:  # noqa: BLE001 - no peek, no candidate
        return None
    if not _is_kas_and_alive(runtime) or not _spawned_under_live(runtime, live):
        return None
    return Borrowed(runtime, SOURCE_BACKGROUND)


async def borrow(sessions: Any) -> Borrowed | None:
    """A live, owner-stamped KAS runtime, or ``None``. Never starts one."""
    reader = getattr(sessions, "spawn_identity_reader", None)
    if reader is None:
        return None
    try:
        live = await reader()
    except Exception:  # noqa: BLE001 - no live identity, nothing is provably the owner's
        return None
    if not isinstance(live, str) or not live:
        return None
    chats = _personal_chat_candidates(sessions, live)
    if chats:
        return chats[0]
    return _background_candidate(sessions, live)


async def send(borrowed: Borrowed, method: str, params: dict[str, Any]) -> dict[str, Any]:
    """Send one read *method* on *borrowed*'s runtime and return the engine's result.

    Raises :class:`EngineUnavailable` with a short reason when the runtime is gone, the
    engine does not answer in :data:`CALL_TIMEOUT_SECS`, or it answers an error.
    """
    if method not in READ_METHODS:
        raise ValueError(f"not a Kiro memory read method: {method!r}")
    from kiro_crew.agent_sdk.drivers.acp_vocab import AcpRequestTimeout, AcpRuntimeDead
    from kiro_crew.runtime_ownership import RuntimeTeardownCommitted, claim_runtime_tenancy

    runtime = borrowed.runtime
    try:
        # None means there is no pid to defend; the call goes on and fails on its own.
        handle = claim_runtime_tenancy(runtime, holder="memory.kiro")
    except RuntimeTeardownCommitted:
        raise EngineUnavailable("no_engine") from None
    except Exception:  # noqa: BLE001 - an unclaimable runtime is not used
        logger.debug("kiro memory: tenancy claim failed", exc_info=True)
        raise EngineUnavailable("no_engine") from None
    try:
        logger.debug("%s method=%s source=%s", SEND_LOG_TAG, method, borrowed.source)
        try:
            # The public off-queue request (``AcpRuntime.send_request_for_answer``):
            # its answer resolves by id before any session routing, so a chat turn
            # streaming on the same runtime keeps every one of its frames.
            future = await runtime.send_request_for_answer(method, params)
            try:
                answer = await asyncio.wait_for(future, timeout=CALL_TIMEOUT_SECS)
            finally:
                # A timeout or a cancel leaves the request registered on the
                # runtime; forgetting it on every exit means nothing is held.
                runtime.forget_request(future)
        except (AcpRequestTimeout, TimeoutError):
            raise EngineUnavailable("engine_timeout") from None
        except AcpRuntimeDead:
            raise EngineUnavailable("no_engine") from None
        except Exception as exc:  # noqa: BLE001 - an error answer
            raise EngineUnavailable(_reason_of(exc)) from None
    finally:
        await _release(handle)
    if not isinstance(answer, dict):
        raise EngineUnavailable("engine_bad_answer")
    return answer


async def _release(handle: str | None) -> None:
    """Drop the claim; a runtime it hands back has no owner left and is ended here."""
    from kiro_crew.runtime_ownership import release_runtime_tenancy

    try:
        orphan: Any = release_runtime_tenancy(handle)
    except Exception:  # noqa: BLE001 - a release failure must not fail the read
        logger.debug("kiro memory: tenancy release failed", exc_info=True)
        return
    if orphan is None:
        return
    try:
        await asyncio.shield(
            orphan.kill(expected=True, reason="last tenant finished; runtime left with no owner")
        )
    except Exception:  # noqa: BLE001 - teardown is best effort, as session_provider's
        logger.debug("kiro memory: orphaned runtime teardown failed", exc_info=True)


def _reason_of(exc: BaseException) -> str:
    """A fixed reason for an engine failure. The engine's own text is not passed on."""
    text = str(exc)
    if "Memory is not enabled" in text:
        return "engine_memory_off"
    if "No memories are available" in text:
        return "engine_signed_out"
    return "engine_error"
