"""The owner action executor: one function per kind, whoever asked and however the owner said yes.

:func:`perform` runs a core-owned kind once its caller has decided the owner's yes is
given: a page route after its own owner gate (``via=page``), or core's request flow for a
chat (a card the owner pressed, a channel answer, a standing grant, the chat's approval
mode, or a no-question read on the calling app's own host). The kind's function does the
action and writes its audit row; :func:`perform` itself decides nothing.

Every kind answers ``(HTTP status, body)``: what a route sends back, and what a chat's
tool reads as the action's result. An unknown kind is ``400 unknown_kind``.
"""

from __future__ import annotations

import importlib
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from kiro_crew.owner_actions.model import Actor

Answer = tuple[int, dict[str, Any]]
Run = Callable[[Any, dict[str, Any], Actor], Awaitable[Answer]]

UNKNOWN_KIND = "unknown_kind"


@dataclass(frozen=True)
class CoreKind:
    """One core-owned owner action: its id and the function that does it (``module:function``)."""

    name: str
    target: str

    def run(self) -> Run:
        module, _, function = self.target.partition(":")
        return getattr(importlib.import_module(module), function)


_HOSTS = "kiro_crew.owner_actions.kinds_hosts"
_PODS = "kiro_crew.owner_actions.kinds_pods"
_GATEWAY = "kiro_crew.owner_actions.kinds_gateway"

#: The kinds core performs, by id.
CORE_KINDS: dict[str, CoreKind] = {
    k.name: k
    for k in (
        CoreKind("host.attach", f"{_HOSTS}:attach"),
        CoreKind("host.check", f"{_HOSTS}:check"),
        CoreKind("host.detach", f"{_HOSTS}:detach"),
        CoreKind("host.forget", f"{_HOSTS}:forget"),
        CoreKind("host.sign_in_code", f"{_HOSTS}:sign_in_code"),
        CoreKind("host.attached_for_others", f"{_HOSTS}:attached_for_others"),
        CoreKind("pod_sign_in.set_mode", f"{_PODS}:set_mode"),
        CoreKind("pod_sign_in.set_key", f"{_PODS}:set_mode"),
        CoreKind("pod_sign_in.remove_key", f"{_PODS}:remove_key"),
        CoreKind("gateway.restart", f"{_GATEWAY}:restart"),
        CoreKind("gateway.cutover", f"{_GATEWAY}:cutover"),
    )
}


async def perform(state: Any, kind: str, args: dict[str, Any], actor: Actor) -> Answer:
    """Do core-owned owner action *kind* with *args* for *actor*; ``(status, body)``."""
    spec = CORE_KINDS.get(kind)
    if spec is None:
        return 400, {"ok": False, "code": UNKNOWN_KIND, "error": f"no owner action {kind!r}"}
    return await spec.run()(state, dict(args), actor)


__all__ = ["CORE_KINDS", "CoreKind", "UNKNOWN_KIND", "perform"]
