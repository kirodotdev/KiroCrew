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
import urllib.parse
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
    """Print *text* through the same printing path as Crew's own ``learn list``."""
    print(_TERMINAL_CTRL_RE.sub("", text), file=sys.stderr if err else sys.stdout)


def _call(method: str, path: str, body: dict[str, Any] | None, port: int | None) -> dict:
    from kiro_crew.cli_commands_gateway_api import _client_port, _internal_secret
    from kiro_crew.loopback_http import (
        deadline_expired,
        gateway_socket_kwargs,
        loopback_url_host,
        loopback_urlopen,
    )

    resolved = _client_port(port)
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(
        f"http://{loopback_url_host(resolved)}:{resolved}{path}",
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
        with loopback_urlopen(
            request, timeout=_LESSON_CALL_TIMEOUT_SECS, **gateway_socket_kwargs(resolved)
        ) as response:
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


def _lesson_windows(port: int | None) -> tuple[list[dict], bool]:
    """The windows of one walk of ``GET /api/lessons``, newest first, and whether it held still.

    The route answers one window of at most ``LESSON_LIST_LIMIT_MAX`` lessons, counted
    back from the newest by ``offset`` and read oldest first, and the ``total`` it
    counted; the next window starts where the rows read so far end. A lesson written,
    changed or removed between two calls shifts the older windows by a row, so after
    the last window the newest one is read again: when any answer's ``total`` differs
    or the newest window has changed, the whole walk runs again, three walks at most.
    An answer with no lesson list is not "no lessons": its reason is printed and the
    command exits 1.
    """
    from kiro_crew.validation import LESSON_LIST_LIMIT_MAX

    def window(offset: int) -> dict:
        query = urllib.parse.urlencode({"limit": LESSON_LIST_LIMIT_MAX, "offset": offset})
        answer = _call("GET", f"/api/lessons?{query}", None, port)
        if not isinstance(answer.get("lessons"), list):
            why = answer.get("error") or answer.get("reason") or "the answer held no lesson list"
            _say(f"Lessons not listed: {why}", err=True)
            sys.exit(1)
        return answer

    for _walk in range(3):
        answers = [window(0)]
        total = answers[0].get("total")
        read = len(answers[0]["lessons"])
        while isinstance(total, int) and answers[-1]["lessons"] and read < total:
            answers.append(window(read))
            read += len(answers[-1]["lessons"])
        if len(answers) == 1:
            return answers, True
        again = window(0)
        if all(a.get("total") == total for a in [*answers, again]) and (
            again["lessons"] == answers[0]["lessons"]
        ):
            return answers, True
        if again.get("lessons_withheld"):  # a withheld check moved no row: print its note
            answers.append({**again, "lessons": []})
    return answers, False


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
    answers, held_still = _lesson_windows(port)
    # A window the provider withheld names why; on a later window it is no change.
    answer = next((a for a in answers if a.get("lessons_withheld")), answers[0])
    for row in [row for window in reversed(answers) for row in window["lessons"]]:
        print(f"- {row.get('rule', '')}")
    if not held_still and not answer.get("lessons_withheld"):
        _say(
            "(the lessons changed while they were listed: run `kirocrew learn list` again)",
            err=True,
        )
    if answer.get("lessons_withheld"):
        print(f"(lessons unavailable: {answer['lessons_withheld']})", file=sys.stderr)
