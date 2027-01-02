"""Edition-registered policies for the harness ``kirocrew-lite`` background turns run on.

Background turns (history and skills consolidation, auto title, the ``_bg``
one-liners) run on the harness chats resolve to, ``agent.acp_backend`` as loaded. A
downstream edition that keeps its chats on one harness may want these turns on
another: it registers a policy here, at boot. The public core registers none, so with
nothing registered every background turn follows chats exactly as before.

A policy is asked, never trusted. Its answer counts only when it is a backend the
selection gate would start here (``selectable_backends``) and it serves background
work the same way as the chats' backend (both on a shared runtime, or neither); any
other answer, and a policy that raises, leaves the turn with chats and is logged
once. A policy is asked on every background acquire, some of them under the
background runtime's lock, so it must be cheap and pure: no I/O, no await. A factory-built
background session still carries the answer through the one selection gate
(``select_provider_backend``, harness parity H3) as its ``backend_override``.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from typing import Any, TypeVar

from kiro_crew.agent_sdk.backends import (
    ACP_BACKENDS_ACP_RUNTIME,
    ACP_BACKENDS_SESSION_EVICTION,
    selectable_backends,
)
from kiro_crew.edition_locks import runtime_fabric_on

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

#: The backends whose background work runs on a shared multiplexed runtime, before
#: selectability (``session_parts.policy._bg_runtime_backends``). An answer must sit on
#: the same side of this set as the chats' backend: task-run steps, the boot start and
#: the cold model probe choose their path by it, so a policy never moves them.
_SHARED_RUNTIME = ACP_BACKENDS_ACP_RUNTIME & ACP_BACKENDS_SESSION_EVICTION

#: Given the backend chats resolve to and the loaded ``agent`` config section, the
#: backend background turns should run on, or ``None`` to leave them with chats.
BackgroundBackendPolicy = Callable[[str, Any], "str | None"]

_POLICIES: dict[str, BackgroundBackendPolicy] = {}
_LOCK = threading.Lock()

#: The last ignored answer logged, so each one is logged once per change rather than
#: at every spawn.
_last_logged = ""


def register_background_backend_policy(name: str, policy: BackgroundBackendPolicy) -> None:
    """Register *policy* under *name*; a second call with the same name replaces it."""
    if not isinstance(name, str) or not name:
        raise ValueError("a background backend policy needs a non-empty name")
    if not callable(policy):
        raise TypeError(f"background backend policy {name!r} is not callable")
    with _LOCK:
        _POLICIES[name] = policy


def unregister_background_backend_policy(name: str) -> None:
    """Remove the policy registered under *name*, if any."""
    with _LOCK:
        _POLICIES.pop(name, None)


def registered_background_backend_policies() -> tuple[tuple[str, BackgroundBackendPolicy], ...]:
    """The registered policies, in registration order."""
    with _LOCK:
        return tuple(_POLICIES.items())


def _log_once(line: str) -> None:
    global _last_logged
    if line != _last_logged:
        _last_logged = line
        logger.warning(line)


def background_backend_for(agent: Any, configured: str) -> str:
    """The backend background turns run on, given the ``agent`` section chats resolve to *configured*.

    *configured* unless a registered policy answers a usable backend (see the module
    docstring). The first policy that answers, or raises, decides; an unusable answer
    or a raise keeps *configured*. Never raises.
    """
    for name, policy in registered_background_backend_policies():
        try:
            answer = policy(configured, agent)
        except Exception:
            _log_once(f"Background backend policy {name!r} raised; background turns follow chats")
            return configured
        if answer is None:
            continue
        if (
            isinstance(answer, str)
            and answer in selectable_backends()
            and (answer in _SHARED_RUNTIME) == (configured in _SHARED_RUNTIME)
        ):
            return answer
        _log_once(
            f"Background backend policy {name!r} answered {answer!r}, which cannot run here; "
            "background turns follow chats"
        )
        return configured
    return configured


def note_in_use(background: Any, held: _T) -> _T:
    """*held* itself. When it says that *background*'s runtime holds a session, or is about
    to hold one, the runtime's empty time starts over."""
    if held and runtime_fabric_on():
        background._bg_empty_since = None
    return held


def empty_reason(background: Any, runtime: Any) -> str | None:
    """The reason to retire *runtime* for being empty (``session_background_fabric``), or ``None``."""
    if not runtime_fabric_on():
        return None
    from kiro_crew.session_background_fabric import empty_long_enough  # noqa: PLC0415 -- on only

    return empty_long_enough(background, runtime)
