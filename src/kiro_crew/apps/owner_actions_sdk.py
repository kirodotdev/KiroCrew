"""``ctx.owner_actions``: how an app's agent tool asks core for something only the owner may do.

A tool does not perform an owner action and does not wait for the owner itself. It answers
with an envelope :meth:`AppOwnerActionsSDK.ask` builds::

    return ctx.owner_actions.ask("host.attach", {"destination": "builder@box"})
    # -> {"owner_action": {"kind": "host.attach", "args": {...}, "wait": True}}

The ``kirocrew-core`` server that forwarded the tool call sees the envelope, asks core with
the calling chat's verified identity, and hands the model core's outcome instead of the
envelope (``{"owner_action": {"state", "kind", "request_id"?, "via"?, "result"?, "code"?,
...}}``). Core writes the line the owner reads and decides whether to ask at all; the app
supplies the arguments only. An app backend in any language can write the same JSON.

An envelope's arguments never carry a secret: a key named like one is refused here
(``ValueError``), and a secret is typed by the owner into core's own field.
"""

from __future__ import annotations

import json
import re
from typing import Any, Optional

#: Argument names that would carry a secret; never sent in an envelope.
SECRET_NAMES = frozenset(
    {"key", "api_key", "apikey", "token", "access_token", "password", "secret", "credential"}
)
#: The most bytes an envelope's arguments and facts may take, as JSON.
MAX_ENVELOPE_BYTES = 4096
_KIND_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+\Z")
_KIND_MAX = 64
ENVELOPE_KEY = "owner_action"


def check_secret_names(value: Any, where: str) -> None:
    """Raise ``ValueError`` when *value* holds a key named like a secret (:data:`SECRET_NAMES`)
    at any depth, or a key that is not a string. The message names the key, never a value.

    The envelope builder runs it, and so does core on every request it receives, whatever
    wrote the JSON.
    """
    if isinstance(value, dict):
        for name, inner in value.items():
            if not isinstance(name, str):
                raise ValueError(f"{where}: every key must be a string")
            if name.lower() in SECRET_NAMES:
                raise ValueError(f"{where}: {name!r} names a secret; the owner types secrets")
            check_secret_names(inner, where)
    elif isinstance(value, (list, tuple)):
        for inner in value:
            check_secret_names(inner, where)


def envelope(
    kind: str,
    args: Optional[dict[str, Any]] = None,
    *,
    facts: Optional[dict[str, Any]] = None,
    wait: bool = True,
) -> dict[str, Any]:
    """The tool answer that asks core for owner action *kind*. Raises ``ValueError``.

    *wait* ``False`` asks and answers at once (state ``asked``); otherwise core waits for
    the owner as long as the tool's own timeout allows. *facts* are for an app's own kinds,
    which name the facts their line shows.
    """
    if not isinstance(kind, str) or len(kind) > _KIND_MAX or not _KIND_RE.match(kind):
        raise ValueError("kind must be a dotted owner action id, such as 'host.attach'")
    body: dict[str, Any] = {"kind": kind, "args": dict(args or {}), "wait": bool(wait)}
    if not isinstance(args, (dict, type(None))):
        raise ValueError("args must be an object")
    if facts is not None:
        if not isinstance(facts, dict):
            raise ValueError("facts must be an object")
        body["facts"] = dict(facts)
    check_secret_names(body["args"], "args")
    check_secret_names(body.get("facts"), "facts")
    try:
        size = len(json.dumps(body, ensure_ascii=False).encode("utf-8"))
    except (TypeError, ValueError):
        raise ValueError("args and facts must be JSON values") from None
    if size > MAX_ENVELOPE_BYTES:
        raise ValueError(f"an owner action takes at most {MAX_ENVELOPE_BYTES} bytes")
    return {ENVELOPE_KEY: body}


class AppOwnerActionsSDK:
    """``ctx.owner_actions`` for app *app_name*: the envelope builder and its grants."""

    def __init__(self, app_name: str, http_app: Any = None) -> None:
        self._app = app_name
        self._http_app = http_app

    async def grants(self) -> list[dict[str, Any]]:
        """This app's standing grants (``{"id", "kind", "scope", "uses_left",
        "created_at", "expires_at"}``), read only: the owner makes and ends them."""
        import asyncio

        from kiro_crew.owner_actions import grants

        state = self._http_app.get("state") if self._http_app is not None else None
        # An app without a routes hook gets no HTTP application, but its grants are still
        # the gateway's: read the store the gateway reads (``grants.shared_store``).
        store = grants.store_for(state) if state is not None else grants.shared_store()
        live = await asyncio.to_thread(store.live)
        return [
            {k: v for k, v in grants.public(g).items() if k != "app"}
            for g in live
            if g.get("app") == self._app
        ]

    def ask(
        self,
        kind: str,
        args: Optional[dict[str, Any]] = None,
        *,
        facts: Optional[dict[str, Any]] = None,
        wait: bool = True,
    ) -> dict[str, Any]:
        """The tool answer that asks for owner action *kind* (see :func:`envelope`)."""
        return envelope(kind, args, facts=facts, wait=wait)

    async def call_of(self, request: Any) -> Optional[dict[str, Any]]:
        """The ``owner_action`` body of core's call to one of this app's own kinds' routes
        (``{"phase", "kind", "args", ...}``), or ``None`` for any other request: a page,
        a tool, another app. Only core builds the request this answers for
        (``apps.owner_action_calls``)."""
        from kiro_crew.apps.owner_action_calls import is_owner_action_call

        if not is_owner_action_call(request):
            return None
        body = await request.json()
        inner = body.get(ENVELOPE_KEY) if isinstance(body, dict) else None
        return dict(inner) if isinstance(inner, dict) else None


__all__ = [
    "AppOwnerActionsSDK",
    "ENVELOPE_KEY",
    "MAX_ENVELOPE_BYTES",
    "SECRET_NAMES",
    "check_secret_names",
    "envelope",
]
