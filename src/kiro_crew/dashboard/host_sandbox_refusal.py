"""A chat the Crew's host could not start because it cannot build an OS sandbox.

``sandbox.wrap_argv`` refuses the agent spawn with ``SandboxUnavailableError`` when
the host has no sandbox backend and unsandboxed execution is not allowed, and the
ACP transport raises ``AcpSandboxInitFailed`` when a backend exists but the
sandbox launcher fails as the agent starts (its stderr tail and the remedy
switch are in the message). Their
message is the host operator's runbook: the probe's errno, the kernel sysctl, the
host's OS family, ``kirocrew service install`` and the owner's config key. The
machine owner keeps that text. Anyone else reading the chat (a Shared Crew
teammate, an app token) cannot act on it and should not learn the host's setup,
so their copy of the row says only that the host cannot start chats.

The row is typed by :data:`HOST_SANDBOX_UNAVAILABLE`, in ``meta.code`` and as the
content's ``<code>: `` prefix (the error-row convention of ``memory_unavailable``):
the chat SSE stream carries no row meta, so the prefix is what types it there. The
dashboard hides the prefix (``chatErrorRecovery.chatErrorDisplayText``).

:func:`for_non_owner` is applied on the edges ``redaction_audience`` already owns
for a reader who is not the machine owner: the websocket send, the chat SSE writer,
the status stream and every HTTP response body (:func:`body_for_non_owner`).
A task run's planning refusal is stored nowhere: the run keeps its ordinary error, and
the one dashboard answer that shows the refusal's own text is
``POST /api/taskrunner/plan``'s to the machine owner (:func:`plan_error_text`).
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from kiro_crew.dashboard.gateway_notice import GATEWAY_NOTICE_ARGS_KEY, GATEWAY_NOTICE_META_KEY

#: ``meta.code`` and the content prefix of the row.
HOST_SANDBOX_UNAVAILABLE = "host_sandbox_unavailable"

_PREFIX = f"{HOST_SANDBOX_UNAVAILABLE}:"
_CODE_BYTES = HOST_SANDBOX_UNAVAILABLE.encode()

#: The wording of a refusal row a build without the typed prefix stored. Those rows
#: stay in transcripts, so they are read by their wording too. Each text is fixed by
#: its raiser: every ``SandboxUnavailableError`` message opens with the first (the
#: probe's errno and the owner's config key follow), and ``AcpSandboxInitFailed``'s
#: carries the second (the host's path and switch follow). A stored row holds it
#: behind a lead (the card's glyph, ``Error:``) or as the last error of the
#: background-start stop notice (``eager_spawn_stopped``), so it is looked for
#: anywhere in the row's content.
_UNTYPED_MARKS = (
    "Sandbox backend unavailable",
    "sandbox failed to initialize, so the agent process could not start",
)
_UNTYPED_BYTES = tuple(mark.encode() for mark in _UNTYPED_MARKS)

#: What a reader who is not the machine owner receives in place of the diagnostic.
#: Fixed text with no host detail; the dashboard shows its own translated line.
NON_OWNER_TEXT = (
    f"{_PREFIX} This Crew's host can't start chats right now. Ask the Crew's owner to check it."
)

#: A chat channel's reply (Telegram, Slack) to a turn the host's sandbox refused.
#: Fixed text: it names the cause and the command that fixes the host, never the
#: probe's errno or a path, since a channel's allowed users need not own the host.
CHANNEL_TEXT = (
    "This Crew's host can't start the agent: it can't build the OS sandbox agents "
    "run in, and trying again won't change that. On the host, run `kirocrew doctor` "
    "to see the cause and its fix."
)
#: The same reply when the host restricts unprivileged user namespaces (Ubuntu
#: 23.10 or newer), whose fix is the AppArmor profile the service install adds.
CHANNEL_APPARMOR_TEXT = (
    "This Crew's host can't start the agent: the host restricts unprivileged user "
    "namespaces, so Kiro Crew's AppArmor profile must be installed first, and trying "
    "again won't change that. On the host, run `kirocrew service install` (it asks "
    "for sudo and also runs Kiro Crew as a service)."
)
#: The same reply when neither command helps: the desktop app or a container, whose CLI
#: the host's shell may not have, or an outer sandbox around the gateway. The
#: refusal's own text names the fix. Each channel's failure path logs it, and
#: ``gateway.log`` is there on a headless gateway too, which serves no dashboard.
CHANNEL_LAUNCH_TEXT = (
    "This Crew's host can't start the agent, and trying again won't change that. The "
    "Crew's owner can find the cause and its fix in `gateway.log`, in Kiro Crew's "
    "data folder."
)
#: The reply when a sandbox failed as the agent started (``AcpSandboxInitFailed``).
#: It may be the agent's own sandbox, which ``kirocrew doctor`` does not probe, so
#: it blames no host setting and sends the owner to the error's own text.
CHANNEL_INIT_FAILED_TEXT = (
    "The agent's sandbox failed to start, so the agent couldn't run. The Crew's owner "
    "can find the cause in `gateway.log`, in Kiro Crew's data folder."
)

#: Row meta keys that may carry the diagnostic: a gateway notice's token and its
#: interpolation values (the background-start stop row names the last error there).
_DETAIL_META_KEYS = (GATEWAY_NOTICE_META_KEY, GATEWAY_NOTICE_ARGS_KEY)

#: How deep the cause chain is walked for a wrapped refusal.
_MAX_CHAIN = 8


def host_sandbox_refusal(exc: BaseException | None) -> Any:
    """The ``SandboxUnavailableError`` or ``AcpSandboxInitFailed`` in *exc*'s
    cause chain, or None."""
    from kiro_crew.agent_sdk.drivers.acp_vocab import is_sandbox_init_failure
    from kiro_crew.sandbox import SandboxUnavailableError

    seen: set[int] = set()
    for _ in range(_MAX_CHAIN):
        if exc is None or id(exc) in seen:
            return None
        if isinstance(exc, SandboxUnavailableError) or is_sandbox_init_failure(exc):
            return exc
        seen.add(id(exc))
        # An explicit cause, else the implicit context unless `raise ... from None` hid it.
        exc = exc.__cause__ or (None if exc.__suppress_context__ else exc.__context__)
    return None


def row_meta(refusal: Any) -> dict[str, object]:
    """The typed meta for the error row of *refusal*: the code and when it happened.

    ``retryable`` marks a momentary refusal (``kind == "transient"``), which a
    retry can clear, so the card keeps Resume for it. A cap read as 0 is transient
    (never cached) but not momentary: only the host's owner can clear it.
    """
    from kiro_crew.sandbox import REMEDY_USERNS_CAP_ZERO

    meta: dict[str, object] = {
        "code": HOST_SANDBOX_UNAVAILABLE,
        "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    if (
        getattr(refusal, "kind", "") == "transient"
        and getattr(refusal, "remedy", "") != REMEDY_USERNS_CAP_ZERO
    ):
        meta["retryable"] = True
    return meta


def channel_text(exc: BaseException | None) -> str | None:
    """A chat channel's reply for a turn *exc* failed, when a sandbox refused or failed
    it; None for any other failure and for a momentary refusal a retry can clear."""
    from kiro_crew.agent_sdk.drivers.acp_vocab import is_sandbox_init_failure
    from kiro_crew.sandbox import REMEDY_APPARMOR_USERNS

    refusal = host_sandbox_refusal(exc)
    if refusal is None or row_meta(refusal).get("retryable"):
        return None
    if is_sandbox_init_failure(refusal):
        return CHANNEL_INIT_FAILED_TEXT
    if getattr(refusal, "kind", "") == "foreign_sandbox" or not _host_shell_has_cli():
        return CHANNEL_LAUNCH_TEXT
    if getattr(refusal, "remedy", "") == REMEDY_APPARMOR_USERNS:
        return CHANNEL_APPARMOR_TEXT
    return CHANNEL_TEXT


def _host_shell_has_cli() -> bool:
    """Whether a ``kirocrew`` command run on the host reaches this launch: not in a
    container nor in the desktop app, each of which carries the CLI inside itself."""
    from kiro_crew.platform.update_capability import bundled_by_desktop_app
    from kiro_crew.sandbox import is_docker_container

    return not is_docker_container() and not bundled_by_desktop_app()


def row_text(text: str) -> str:
    """*text*, the owner's diagnostic, with the row's typed prefix."""
    return f"{_PREFIX} {text}"


def is_refusal_row(value: dict[str, Any]) -> bool:
    """Whether *value*, one transcript row, is a host-sandbox refusal (typed or untyped)."""
    if value.get("role") != "error" and value.get("type") != "error":
        return False
    meta = value.get("meta")
    if isinstance(meta, dict) and meta.get("code") == HOST_SANDBOX_UNAVAILABLE:
        return True
    content = value.get("content")
    return isinstance(content, str) and (
        content.startswith(_PREFIX) or _names_untyped_refusal(content)
    )


def _names_untyped_refusal(text: str) -> bool:
    return any(mark in text for mark in _UNTYPED_MARKS)


def _may_hold_row(data: bytes) -> bool:
    return _CODE_BYTES in data or any(mark in data for mark in _UNTYPED_BYTES)


def for_non_owner(value: Any) -> Any:
    """*value*, a decoded JSON document, with every such row as a non-owner reads it.

    The content becomes :data:`NON_OWNER_TEXT` and the meta loses the keys that
    can carry the diagnostic and carries the row's code. *value* itself is returned when nothing matched.
    """
    if isinstance(value, list):
        items = [for_non_owner(item) for item in value]
        return value if all(a is b for a, b in zip(items, value)) else items
    if not isinstance(value, dict):
        return value
    if is_refusal_row(value):
        shown = dict(value)
        shown["content"] = NON_OWNER_TEXT
        meta = value.get("meta")
        kept = (
            {k: v for k, v in meta.items() if k not in _DETAIL_META_KEYS}
            if isinstance(meta, dict)
            else {}
        )
        # Typed, so the dashboard draws the host card (one line, Copy details)
        # even for a row an older build stored without the code.
        shown["meta"] = {**kept, "code": HOST_SANDBOX_UNAVAILABLE}
        return shown
    changed = {key: for_non_owner(item) for key, item in value.items()}
    return value if all(changed[k] is value[k] for k in value) else changed


def body_for_non_owner(body: bytes) -> bytes | None:
    """A response *body* for a non-owner reader, or None when it holds no such row.

    Read as one JSON document, else as JSON lines (an archived transcript), so the
    rule follows the code's bytes, not the body's content type. The code's bytes
    are looked for first, so a body without them is never decoded. A line that is
    not JSON is no row and is left as it is (a source file that names the code).
    """
    if not _may_hold_row(body):
        return None
    try:
        decoded = json.loads(body)
    except (ValueError, RecursionError):
        return _lines_for_non_owner(body)
    shown = for_non_owner(decoded)
    if shown is decoded:
        return None
    return json.dumps(shown).encode()


def _lines_for_non_owner(body: bytes) -> bytes | None:
    lines = body.split(b"\n")
    changed = False
    for i, line in enumerate(lines):
        if not _may_hold_row(line):
            continue
        try:
            decoded = json.loads(line)
        except (ValueError, RecursionError):
            continue
        shown = for_non_owner(decoded)
        if shown is not decoded:
            lines[i] = json.dumps(shown).encode()
            changed = True
    return b"\n".join(lines) if changed else None


def plan_error_text(request: Any, exc: BaseException) -> str:
    """What the plan route tells *request*'s caller about the failed plan *exc*.

    Its own text for everyone, except that the machine owner reads a host sandbox
    refusal's own text (``PlanSandboxRefused.refusal``) in its place. A request the owner
    check fails on reads as not the owner.
    """
    # Call-time import: the planner imports much of the gateway.
    from kiro_crew.task_planner import PlanSandboxRefused

    if isinstance(exc, PlanSandboxRefused) and _is_machine_owner(request):
        return exc.refusal
    return str(exc)


def _is_machine_owner(request: Any) -> bool:
    # Call-time import: the handlers package imports much of the gateway.
    from kiro_crew.dashboard.handlers.source_providers import owner_view_for_request

    return owner_view_for_request(request)


def text_for_non_owner(text: str) -> str:
    """A JSON frame or event *text* for a non-owner reader; *text* itself when it
    holds no such row (or is not JSON)."""
    if HOST_SANDBOX_UNAVAILABLE not in text and not _names_untyped_refusal(text):
        return text
    shown = body_for_non_owner(text.encode())
    return text if shown is None else shown.decode()
