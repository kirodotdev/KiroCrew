"""``kirocrew learn`` and ``kirocrew memory`` while a provider replaces Crew's memory.

The CLI normally opens Crew's stores directly. A provider is reached only by the
gateway, so while one replaces Crew's memory the lesson verbs go through the gateway's
own ``/api/lessons`` routes (the ones ``learn_add`` uses), and the verbs that only make
sense for Crew's own stores (migrate, carve, dream, import) refuse. A gateway that is
not running, or one that does not answer in time, is exit 2 with a message, never a
silent write to Crew's own stores.
"""

from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request
from typing import Any

from kiro_crew.terminal_safe import _TERMINAL_CTRL_RE

# How long a lesson verb waits for the gateway's answer; the busy line names it.
_LESSON_CALL_TIMEOUT_SECS = 30


def provider_replaces(store: str | None = None) -> bool:
    """Whether a provider replaces Crew's memory for *store* (the global store) right now."""
    from kiro_crew.memory_provider.resolver import provider_configured, route_for

    return provider_configured() and route_for(store or "default").replaces


def refuse(verb: str) -> None:
    print(
        f"`{verb}` works on Crew's own memory, which a memory provider replaces right now. "
        "Switch back to Crew memory (the owner's PUT /api/memory/provider) to use it.",
        file=sys.stderr,
    )
    sys.exit(2)


def _say(text: str, *, err: bool = False) -> None:
    """Print *text* through the same printing path as Crew's own ``learn`` branch."""
    print(_TERMINAL_CTRL_RE.sub("", text), file=sys.stderr if err else sys.stdout)


def _call(method: str, path: str, body: dict[str, Any] | None, port: int | None) -> dict:
    from kiro_crew.cli_commands_gateway_api import _client_port, _internal_secret
    from kiro_crew.loopback_http import deadline_expired, loopback_urlopen

    resolved = _client_port(port)
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(
        f"http://127.0.0.1:{resolved}{path}",
        data=data,
        headers={
            "Content-Type": "application/json",
            "X-Internal-Secret": _internal_secret(resolved),
            # The dashboard's static key, as ``memory_forget_client`` sends: the
            # operator's terminal writes the global store, as the dashboard does.
            "X-Session-Key": "dashboard:ui",
        },
        method=method,
    )
    try:
        with loopback_urlopen(request, timeout=_LESSON_CALL_TIMEOUT_SECS) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            return json.loads(exc.read().decode("utf-8"))
        except ValueError:
            return {"ok": False, "error": f"HTTP {exc.code}"}
    except OSError as exc:
        if deadline_expired(exc):
            # A gateway is listening and may still act on the request, so only
            # the read is safe to repeat without looking first.
            then = (
                "Try again in a moment."
                if method == "GET"
                else "The change may already be applied: check `kirocrew learn list` "
                "before you retry."
            )
            print(
                f"The memory provider is reached through the gateway on port {resolved}, "
                f"which is up but did not answer within {_LESSON_CALL_TIMEOUT_SECS} s (busy). "
                f"{then}",
                file=sys.stderr,
            )
            sys.exit(2)
        print(
            f"The memory provider is reached through the gateway, which is not running ({exc}). "
            "Start it with `kirocrew gateway`.",
            file=sys.stderr,
        )
        sys.exit(2)


def learn(
    action: str,
    cleaned_add: dict[str, str],
    remove_query: str,
    port: int | None,
    repo_scope: str | None = None,
) -> None:
    if action == "add":
        answer = _call("POST", "/api/lessons", cleaned_add, port)
        if answer.get("ok") and answer.get("outcome") == "deduped":
            # The provider kept a stored lesson that covers this one and wrote nothing:
            # Crew's own branch says so for its ``deduped`` outcome, and the route names
            # the stored lesson as ``winner``.
            because = f" ({answer['reason']})" if answer.get("reason") else ""
            _say(f"Not saved: an existing lesson already covers this{because}")
            if answer.get("winner"):
                _say(f"  The stored lesson that covers it: {answer['winner']}")
            return
        if answer.get("ok"):
            print(f"Saved ({answer.get('outcome', 'inserted')}): {cleaned_add.get('rule', '')}")
            return
        reason = answer.get("reason") or answer.get("error") or answer.get("outcome")
        print(f"Lesson NOT saved: {reason}", file=sys.stderr)
        sys.exit(1)
    if action == "remove":
        # ``--repo-scope`` narrows the delete to one scope, as it does on Crew's own store.
        body = {"rule": remove_query}
        if repo_scope is not None:
            body["repo_scope"] = repo_scope
        answer = _call("DELETE", "/api/lessons", body, port)
        if answer.get("ok"):
            print(f"Removed lessons matching: {remove_query}")
            return
        # A provider that could not be reached is not "no match": say why.
        why = answer.get("reason") or answer.get("error")
        print(
            f"Not removed: {why}" if why else f"No lessons match: {remove_query}", file=sys.stderr
        )
        sys.exit(1)
    answer = _call("GET", "/api/lessons?limit=200", None, port)
    for row in answer.get("lessons") or []:
        print(f"- {row.get('rule', '')}")
    if answer.get("lessons_withheld"):
        print(f"(lessons unavailable: {answer['lessons_withheld']})", file=sys.stderr)
