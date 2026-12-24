"""The credential pass over text the gateway hands to an app's own code.

An app is never the owner alone, so what an app seam returns to it as text it did not
write itself (a ``gh`` command's output, an agent turn's reply, a pull request it reads
through ``ctx.source``) runs through the active credential policy in full, whatever the
owner's redaction setting. One pass, so every such seam masks the same way;
:func:`redacted_value_for_app` walks a structure with it, and :func:`masks_errors` puts the
error a failed agent turn raises through it.
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import re
from collections.abc import Awaitable, Callable, Coroutine
from contextlib import suppress
from dataclasses import dataclass
from enum import Enum
from functools import wraps
from pathlib import PurePath
from types import GetSetDescriptorType, MemberDescriptorType
from typing import Any, ParamSpec, TypeVar
from urllib.parse import urlsplit, urlunsplit

logger = logging.getLogger(__name__)

_P = ParamSpec("_P")
_T = TypeVar("_T")

#: The message of an error whose own text could not be masked.
_TEXT_WITHHELD = "The agent turn failed. The gateway log has the details."
#: The log line of an error whose own text and traceback could not be formatted.
_UNLOGGED = "An app's agent turn failed, and its error could not be logged"


def redacted_for_app(text: str) -> str:
    """*text*, on its way to an app's own code, with credentials masked. Blocking.

    The whole text runs through the active credential policy
    (``platform.redact_via_context``: exfiltration URLs and credentials, a loaded
    companion's patterns too) under ``always_scan``, so no owner view or output seam
    stands the pass down. A host that cannot compose its policy raises, so the caller
    fails rather than hand the text over unredacted.
    """
    if not text:
        return text
    from kiro_crew.platform import redact_via_context
    from kiro_crew.security.redaction_switch import always_scan

    # An app is never the owner alone, so no owner view may stand the pass down.
    with always_scan():
        return redact_via_context(text)


async def redacted_for_app_off_loop(text: str) -> str:
    """:func:`redacted_for_app` in a worker thread, for text of unbounded length.

    A reply can be long and the pass reads all of it, so a caller on the event loop
    awaits this rather than scanning there.
    """
    return await asyncio.to_thread(redacted_for_app, text)


def redacted_value_for_app(value: Any) -> Any:
    """*value*, a JSON-shaped structure, with every string through :func:`redacted_for_app`.

    Dicts, lists and tuples are rebuilt with each member walked, so the caller gets a new
    structure and changing it changes nothing the gateway holds (a shared cache entry, for
    one). Keys are kept as written: the gateway's own code writes them, the same rule
    ``source_providers.sanitize._redact_provider_data`` follows. Other scalars pass
    through. Blocking, and raises as :func:`redacted_for_app` does, so a caller hands over
    nothing when the pass cannot run.
    """
    if isinstance(value, str):
        return redacted_for_app(value)
    if isinstance(value, dict):
        return {key: redacted_value_for_app(item) for key, item in value.items()}
    if isinstance(value, list):
        return [redacted_value_for_app(item) for item in value]
    if isinstance(value, tuple):
        return tuple(redacted_value_for_app(item) for item in value)
    return value


async def redacted_value_for_app_off_loop(value: Any) -> Any:
    """:func:`redacted_value_for_app` in a worker thread, for a structure of any size.

    A pull request with its comments can be megabytes of text, so a caller on the event
    loop awaits this rather than walking it there.
    """
    return await asyncio.to_thread(redacted_value_for_app, value)


#: Most upstream error text :func:`error_text_for_app` reads. An app sees a few hundred
#: characters of it, and the pass runs on the event loop, so a longer text is cut first.
ERROR_SCAN_LIMIT = 4096


def error_text_for_app(text: str) -> str:
    """An upstream's error *text* through :func:`redacted_for_app`, ``""`` when it cannot run.

    Blocking, on at most :data:`ERROR_SCAN_LIMIT` characters. Text the pass cannot mask
    is withheld, never handed over as written.
    """
    try:
        return redacted_for_app(text[:ERROR_SCAN_LIMIT])
    except Exception:  # noqa: BLE001 - unmasked text never reaches the app
        return ""


class CredentialInAnswer(Exception):
    """The credential pass would change a vendor's answer, so none of it is handed over."""


#: A URL-encoded base64 value, and a lowercase hex one.
_B64 = r"[A-Za-z0-9%]+"
_HEX = r"[0-9a-f]+"
_AWS_SCOPE = r"(?:AKIA|ASIA)[A-Z0-9]{16}%2F\d{8}%2F[a-z0-9-]+%2F[a-z0-9-]+%2Faws4_request"
_GOOG_SCOPE = r"[A-Za-z0-9._%-]+%2F\d{8}%2F[a-z0-9-]+%2F[a-z0-9-]+%2Fgoog4_request"
_EMAIL = r"[A-Za-z0-9._-]+%40[A-Za-z0-9.-]+"


@dataclass(frozen=True)
class _SignedLink:
    """One way a storage service signs a download link: its hosts and its parameters."""

    host: re.Pattern[str]
    #: Parameters every such link carries; a link without all of them is not one.
    required: frozenset[str]
    #: The parameters left out of the check, each with the shape its value must have.
    own: dict[str, re.Pattern[str]]


def _shapes(**own: str) -> dict[str, re.Pattern[str]]:
    return {name.replace("_", "-"): re.compile(shape) for name, shape in own.items()}


_S3_HOST = re.compile(r"(?:[a-z0-9.-]+\.)?s3(?:[.-][a-z0-9-]+)*\.amazonaws\.com(?:\.cn)?")
_GCS_HOST = re.compile(r"(?:[a-z0-9.-]+\.)?storage\.googleapis\.com")
#: The signed download links whose signature is left out of the check. Only a link on
#: the service's own host, with all its required parameters, and only values of the
#: shape the service writes: anything else in the link is checked as written.
_SIGNED_LINKS = (
    _SignedLink(
        _S3_HOST,
        frozenset({"x-amz-algorithm", "x-amz-date", "x-amz-signature"}),
        _shapes(
            x_amz_signature=_HEX,
            x_amz_credential=_AWS_SCOPE,
            x_amz_security_token=r"[A-Za-z0-9%]{100,}",
        ),
    ),
    _SignedLink(
        _S3_HOST,
        frozenset({"awsaccesskeyid", "expires", "signature"}),
        _shapes(
            signature=_B64,
            awsaccesskeyid=r"(?:AKIA|ASIA)[A-Z0-9]{16}",
            x_amz_security_token=r"[A-Za-z0-9%]{100,}",
        ),
    ),
    _SignedLink(
        _GCS_HOST,
        frozenset({"x-goog-algorithm", "x-goog-date", "x-goog-signature"}),
        _shapes(x_goog_signature=_HEX, x_goog_credential=_GOOG_SCOPE),
    ),
    _SignedLink(
        _GCS_HOST,
        frozenset({"googleaccessid", "expires", "signature"}),
        _shapes(signature=_B64, googleaccessid=_EMAIL),
    ),
    _SignedLink(
        re.compile(r"[a-z0-9]+\.(?:blob|file|dfs)\.core\.windows\.net"),
        frozenset({"sv", "se", "sig"}),
        _shapes(sig=_B64),
    ),
)
_URL = re.compile(r"https://[^\s\"'<>\\]+")


def _without_link_signature(url: str) -> str:
    """*url* with its signature parameters emptied when it is a signed download link.

    Each parameter is emptied once, and only as far as its value has the shape the
    service writes, so text glued to the link and a second copy of a parameter are kept
    for the check.
    """
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
    except ValueError:
        return url
    pairs = [pair.partition("=") for pair in parts.query.split("&")]
    names = {name.lower() for name, _eq, _value in pairs}
    for link in _SIGNED_LINKS:
        if not (link.host.fullmatch(host) and link.required <= names):
            continue
        done: set[str] = set()
        kept = []
        for name, eq, value in pairs:
            shape = link.own.get(name.lower())
            found = shape.match(value) if shape and name.lower() not in done else None
            if found:
                done.add(name.lower())
                # What follows the value is not part of it: the check reads it alone.
                rest = value[found.end() :]
                value = " " + rest if rest else ""
            kept.append(name + eq + value)
        return urlunsplit(parts._replace(query="&".join(kept)))
    return url


def _check_copy(value: Any) -> Any:
    """*value* with each signed download link's signature emptied, for the check only."""
    if isinstance(value, str):
        return _URL.sub(lambda m: _without_link_signature(m.group(0)), value)
    if isinstance(value, dict):
        return {key: _check_copy(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(_check_copy(item) for item in value)
    return value


def checked_answer_for_app(value: Any) -> Any:
    """A vendor's JSON *value*, unchanged, once the credential pass finds nothing. Blocking.

    The pass runs over each string and over the answer as JSON text, where a rule that
    needs a field's name beside its value (``"SessionToken": "..."``) sees both. It only
    looks: masking in place would break the answer (a base64 file, a link), so an answer
    the pass would change raises :class:`CredentialInAnswer` and the caller hands over
    nothing. A signed download link's signature (S3, GCS, Azure) is left out of the
    look; anything else in or beside the link still counts. Raises as
    :func:`redacted_for_app` does when the pass cannot run.
    """
    copy = _check_copy(value)
    if redacted_value_for_app(copy) != copy:
        raise CredentialInAnswer
    text = json.dumps(copy, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    if redacted_for_app(text) != text:
        raise CredentialInAnswer
    return value


async def checked_answer_for_app_off_loop(value: Any) -> Any:
    """:func:`checked_answer_for_app` in a worker thread."""
    return await asyncio.to_thread(checked_answer_for_app, value)


def masks_errors(turn: Callable[_P, Awaitable[_T]]) -> Callable[_P, Coroutine[Any, Any, _T]]:
    """*turn*, an app's door to an agent turn, raising the app a clean error when it fails.

    The app gets a new exception of the same type (:func:`_clean_error`), with no cause,
    context or traceback of the original: each frame of a traceback holds its locals, the
    text the model had written among them. The original goes to the gateway log alone.
    """

    @wraps(turn)
    async def _run(*args: _P.args, **kwargs: _P.kwargs) -> _T:
        try:
            return await turn(*args, **kwargs)
        except (Exception, asyncio.CancelledError) as error:
            cleaning = _start_cleaning(error)
        # Outside the ``except``: an error raised in it, a cancel of this await included,
        # would carry the original as its context.
        clean = await cleaning
        try:
            raise clean
        finally:
            # Raised in an app's own ``except``, it would carry the error the app handles.
            clean.__context__ = None
            # The frame this traceback holds would hold the error in turn.
            del clean, cleaning

    return _run


def _start_cleaning(error: BaseException) -> asyncio.Future[BaseException]:
    """Start :func:`_logged_and_cleaned` on *error* in a worker thread. Never raises.

    The log formats the whole traceback, so it runs off the event loop as well.
    """
    loop = asyncio.get_running_loop()
    context = contextvars.copy_context()
    try:
        return loop.run_in_executor(None, context.run, _logged_and_cleaned, error)
    except Exception:  # noqa: BLE001 - no worker thread is left: the gateway is stopping
        done: asyncio.Future[BaseException] = loop.create_future()
        done.set_result(_withheld(error))
        return done


def _withheld(error: BaseException) -> BaseException:
    """*error* with no text, for the event loop: nothing formatted or scanned. Never raises.

    A traceback and the masking pass both read text of any length, so with no worker thread
    to run them the log names the type alone and the app gets :func:`_textless_copy`.
    """
    with suppress(Exception):
        logger.warning("%s: %s", _UNLOGGED, type(error).__name__)
    try:
        return _textless_copy(error)
    except Exception:  # noqa: BLE001 - the copy with nothing of the error is left
        return _rebuilt(error, (_TEXT_WITHHELD,), {})


def _logged_and_cleaned(error: BaseException) -> BaseException:
    """Log *error*, then :func:`_clean_error` it. Blocking, never raises."""
    level = logging.DEBUG if isinstance(error, asyncio.CancelledError) else logging.WARNING
    _log_error(level, "An app's agent turn failed", error)
    return _clean_error(error)


def _log_error(level: int, message: str, error: BaseException) -> None:
    """Log *message* with *error* and its traceback, or alone when they cannot be formatted.

    Never raises: an error of the logging would reach the app with *error* behind it.
    """
    try:
        logger.log(level, message, exc_info=error)
    except Exception:  # noqa: BLE001 - the turn's own error goes on
        with suppress(Exception):
            logger.log(level, _UNLOGGED)


def _clean_error(error: BaseException) -> BaseException:
    """A new exception of *error*'s type with its text masked. Blocking, never raises.

    Its message (``args``) and attributes keep their plain values, every string through
    :func:`redacted_for_app`; a path becomes its text, bytes come back empty, a dict, list,
    tuple or set is ``None``, and another object is ``None`` as an attribute and its masked
    text in ``args``: masking keys and values apart would miss a secret that only its key
    names. When a step of that fails, ``args`` is a fixed message and the copy has no other text; a type that prints its own fields prints them empty or as
    ``None``.
    """
    for copy in (_masked_copy, _textless_copy):
        try:
            return copy(error)
        except Exception as failed:  # noqa: BLE001 - the next copy holds less of the error
            _log_error(logging.WARNING, "Could not mask the error of an app's agent turn", failed)
    return _rebuilt(error, (_TEXT_WITHHELD,), {})


#: The attributes a copy carries, and the only ones: what the gateway's own errors set
#: (``acp.transport_errors``, ``acp.install_removed``, ``AcpRuntimeError.rpc_error``,
#: ``AppMemberRefused.code``) and the fields of the built-in errors an app can meet. A name
#: not here is never set, so neither is a private one or a dunder (``__notes__``: the
#: original's notes stay behind, and the app's ``add_note`` starts a list of its own).
#: Every public name an error of ``acp`` or ``apps`` sets is here or in :data:`_NOT_CARRIED`;
#: ``test_every_public_error_attribute_is_carried_or_left_with_a_reason`` scans for them.
_CARRIED = frozenset(
    {
        # AcpError and its subclasses.
        "transient",
        "code",
        "user_worded",
        "rejected_model",
        "advertised",
        "unentitled",
        "sign_in_needed",
        "auth_required",
        "kiro_cli_sign_in",
        "usage_limit",
        "usage_limit_reset_at",
        "kiro_usage_limit",
        "structural_terminal",
        "context_overflow",
        "malformed_request",
        "session_start_failed",
        "startup_process_exit",
        "kiro_cli_missing",
        "image_format_unsupported",
        "image_dimension_wedge",
        "connection_failure",
        "throttle",
        "server_error",
        "user_rate_limit",
        "model_unavailable",
        "credential_reload",
        "session_unknown",
        "harness_failure_text",
        "auth_error_code",
        "raw_detail",
        "kas_gateway_error",
        "partial_output",
        "prompt",
        "response_so_far",
        "ambiguous_delivery",
        "model_id",
        "backend",
        "rpc_error",
        "executable",
        "restart_available",
        "mcp_readiness_timeout",
        "scope_start_refused",
        "session_start_died",
        "agent",
        "agent_id",
        "mode_id",
        "unreadable",
        "binary",
        "label",
        "view",
        # The App Kit's own errors.
        "declined",
        "detail",
        "key",
        "limit",
        "message",
        "retry_after",
        "status",
        "step",
        "ts",
        # OSError, UnicodeError, ImportError, AttributeError and NameError.
        "errno",
        "strerror",
        "filename",
        "filename2",
        "winerror",
        "encoding",
        "object",
        "start",
        "end",
        "reason",
        "name",
        "path",
        "obj",
    }
)

#: Public names an error of ``acp`` or ``apps`` sets that a copy leaves behind, each with
#: why. A copy holds no object, list or dict, so most would read ``None`` there anyway.
_NOT_CARRIED = {
    "req_id": "the transport's own request number, of use only to the session code",
    "queued_behind": "the transport's pending requests, caught inside the session code",
    "adopted_future": "the transport's pending request, caught inside the session code",
    "late_answer": "the transport's late reply, caught inside the session code",
    "collector": "session-start state, caught inside the session code",
    "start_sample": "session-start state, caught inside the session code",
    "launch_snapshots": "the MCP launch state, caught inside the session code",
    "prereg_clients": "the MCP launch state, caught inside the session code",
    "refusal": "an error object: its text is already in args",
    "error": "a Connection call refusal's own error, caught inside call_connection_tool",
    "upstream": "a dict of the upstream body: its message is already in args",
    "cmd": "a child's command line, a list: args names the failure",
    "stdout": "a child's output, bytes: args names the failure",
    "stderr": "a child's output, bytes: args names the failure",
    "completed": "the AWS CLI hardening steps already done, a tuple: a copy would hold None",
    "aside": "a checkout path the app registry keeps: args names the failure",
    "kirocrew_spawn_blocked_binary": "a mark the session code turns into AcpSpawnBlocked.binary",
}


def _masked_copy(error: BaseException) -> BaseException:
    args = tuple(_masked(arg, other=str) for arg in error.args)
    fields = {}
    for name, value, slot in _carried(error):
        if not slot or isinstance(value, (str, bytes, int, float, PurePath)):
            fields[name] = _masked(value)
    return _rebuilt(error, args, fields)


def _textless_copy(error: BaseException) -> BaseException:
    bare = {}
    for name, value, slot in _carried(error):
        if _is_constant(value) and not (slot and value is None):
            bare[name] = value
        elif not slot:
            bare[name] = "" if isinstance(value, str) else None
        # A slot with text stays unset, never ``None``: ``str()`` of a
        # ``UnicodeDecodeError`` reads its ``object`` as bytes without looking at the type.
    return _rebuilt(error, (_TEXT_WITHHELD,), bare)


def _carried(error: BaseException) -> list[tuple[str, Any, bool]]:
    """The :data:`_CARRIED` values *error* holds: ``(name, value, is_slot)``.

    A slot is a C field (``OSError.errno``), read even when unset; another name is read
    from ``__dict__`` alone, so a property, computed from fields the copy does not carry,
    is never copied. A slot holding another object or ``None`` is left out as
    :func:`_masked_copy` words it: ``AttributeError.obj`` is whatever the gateway held.
    """
    found: list[tuple[str, Any, bool]] = []
    own = vars(error) if hasattr(error, "__dict__") else {}
    for name in sorted(_CARRIED):
        slot = isinstance(_defined(error, name), _SLOTS)
        # A type's own ``__getattr__`` can raise anything for a slot that was never set.
        with suppress(Exception):
            if slot:
                found.append((name, getattr(error, name), True))
            elif name in own:
                found.append((name, own[name], False))
    return found


_SLOTS = (GetSetDescriptorType, MemberDescriptorType)


def _defined(error: BaseException, name: str) -> Any:
    """What *error*'s type defines as *name* (a slot, a property, a constant), or ``None``."""
    return next((vars(k)[name] for k in type(error).__mro__ if name in vars(k)), None)


def _is_constant(value: Any) -> bool:
    return value is None or isinstance(value, (bool, int, float, Enum))


def _masked(value: Any, other: Callable[[Any], str] | None = None) -> Any:
    """*value* masked: text through the pass, a container ``None``, another object as *other* words it."""
    if _is_constant(value):
        return value
    if isinstance(value, (str, PurePath)):
        return redacted_for_app(str(value))
    if isinstance(value, bytes):
        return b""
    if isinstance(value, (dict, list, tuple, set, frozenset)):
        return None
    return redacted_for_app(other(value)) if other is not None else None


def _rebuilt(error: BaseException, args: tuple[Any, ...], fields: dict[str, Any]) -> BaseException:
    """An exception of *error*'s type holding *args* and *fields*, its ``__init__`` not run.

    A type that cannot be made or printed this way gives its nearest base that can.
    """
    for kind in type(error).__mro__:
        if not issubclass(kind, BaseException):
            continue
        try:
            clean = kind.__new__(kind)
            clean.args = args
            for name, value in fields.items():
                setattr(clean, name, value)
            str(clean), repr(clean)
            _readable(clean)
        except Exception:  # noqa: BLE001 - the next base is tried
            continue
        return clean
    return Exception(*args)


def _readable(clean: BaseException) -> None:
    """Raise when a :data:`_CARRIED` name *clean*'s type computes (a property) raises.

    A property computed from a field the copy does not carry can raise anything there.
    Missing (``AttributeError``) is not raising: the copy just does not carry it.
    """
    for name in _CARRIED:
        kind = _defined(clean, name)
        if kind is not None and not isinstance(kind, _SLOTS):
            with suppress(AttributeError):
                getattr(clean, name)
