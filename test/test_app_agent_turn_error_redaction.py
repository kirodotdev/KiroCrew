"""``ctx.turns`` and ``ctx.members.run``: a turn that fails hands the app a clean error.

What the model wrote and what an engine answered can be in the error's message, in its
attributes, in the errors behind it and in the locals of its traceback's frames. The app's
own code gets none of that unmasked: ``apps.app_redaction.masks_errors`` wraps each door
whole and raises a new exception of the same type.

The turns here run through the real ``stream_and_collect`` on a scripted harness.
"""

from __future__ import annotations

import ast
import asyncio
import builtins
import copy
import logging
import sys
import traceback
from enum import Enum
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import file_facts
import pytest
import source_corpus
import test_app_agent_turn_sdk as app_turns
import test_app_members_sdk as bots
from test_app_agent_turn_sdk import (  # noqa: F401 -- fixtures register by import
    _every_agent_is_the_apps_own,
    _every_key_is_a_new_conversation,
    _host_default,
)
from test_app_members_sdk import (  # noqa: F401 -- fixtures register by import
    granted_fixture,
    isolated_home_fixture,
    rows_fixture,
    turning,
)

import kiro_crew.platform as crew_platform
from kiro_crew import llm_helpers, redaction_seams, security
from kiro_crew.acp.client import AcpError, AcpModelUnavailable, AcpProcessDied, AcpTimeoutError
from kiro_crew.acp.runtime_reader_loop import _runtime_rpc_exception
from kiro_crew.acp.session_handle_runtime_contract import AcpRuntimeError
from kiro_crew.acp.types import STOP_REASON_TIMEOUT
from kiro_crew.apps import app_redaction
from kiro_crew.apps.agent_turn_sdk import AgentTurnRefused
from kiro_crew.apps.app_members_sdk import AppMemberRefused
from kiro_crew.apps.app_redaction import redacted_for_app
from kiro_crew.llm_helpers import stream_and_collect
from kiro_crew.platform.context import PlatformCompositionError
from kiro_crew.providers.base import EVENT_COMPLETE, EVENT_TEXT_CHUNK, LLMEvent
from kiro_crew.testing.synthetic_credentials import github_classic

TOKEN = github_classic()
SAID = f"The config sets GITHUB_TOKEN={TOKEN} for the deploy job."

pytestmark = pytest.mark.usefixtures("granted", "turning")


def _member(**options: Any) -> Any:
    return bots._sdk().run(bots._create().member_id, "go", **options)


def _turn(**options: Any) -> Any:
    sdk = app_turns._sdk(app_turns._Manager())
    return sdk.run(f"{app_turns.APP}-r-1", "go", agent="a1", **options)


def _oneshot(**options: Any) -> Any:
    return app_turns._sdk(app_turns._Manager()).run_oneshot("go", label="sum", **options)


def _pooled(**options: Any) -> Any:
    return app_turns._sdk(app_turns._Manager()).pool().run("go", agent="a1", **options)


DOORS = [_turn, _pooled, _member, _oneshot]
_EVERY_DOOR = pytest.mark.parametrize("door", DOORS, ids=lambda door: door.__name__.strip("_"))


def _streams(monkeypatch: pytest.MonkeyPatch, stream: Any) -> None:
    for provider in (bots._Provider, app_turns._Provider):
        monkeypatch.setattr(provider, "stream", stream, raising=False)
    monkeypatch.setattr(llm_helpers, "stream_and_collect", stream_and_collect)


def _prompt_ends(monkeypatch: pytest.MonkeyPatch, ends: Any) -> None:
    """Each prompt streams ``SAID``, its token cut across two chunks, then *ends*."""
    cut = SAID.index(TOKEN) + len(TOKEN) // 2

    async def _stream(self: Any, _message: str, **_kwargs: Any) -> Any:
        self.last_prompt_stats = SimpleNamespace(credits=1.0)
        for text in (SAID[:cut], SAID[cut:]):
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=text)
        if isinstance(ends, Exception):
            raise ends
        yield ends

    _streams(monkeypatch, _stream)


def _open_fails(monkeypatch: pytest.MonkeyPatch, error: Exception) -> None:
    async def _refuses(_self: Any, _key: str, **_kwargs: Any) -> Any:
        said = str(error)  # a local of the engine's text, as the real one holds
        assert said
        raise error

    for manager in (bots._Manager, app_turns._Manager):
        monkeypatch.setattr(manager, "get_or_create", _refuses)


def _timed_out(monkeypatch: pytest.MonkeyPatch) -> type[Exception]:
    _prompt_ends(monkeypatch, LLMEvent(kind=EVENT_COMPLETE, stop_reason=STOP_REASON_TIMEOUT))
    return AcpTimeoutError


def _chain() -> AcpError:
    """An engine's error with its text in the message, attributes, notes, cause and context."""
    first, cause = ValueError(f"first {SAID}"), RuntimeError(f"cause {SAID}")
    setattr(cause, "rpc_error", {"code": -32000, "data": {"lines": [SAID]}})
    error = AcpError(f"engine {SAID}", transient=False, code=-32000)
    cause.__context__ = first
    error.__cause__ = cause
    error.raw_detail = SAID
    # What ``add_note`` keeps, set directly so Python 3.10 has it too.
    error.__notes__ = [f"note {SAID}"]
    return error


def _engine_error(monkeypatch: pytest.MonkeyPatch) -> type[Exception]:
    _prompt_ends(monkeypatch, _chain())
    return AcpError


def _engine_exits(monkeypatch: pytest.MonkeyPatch) -> type[Exception]:
    _prompt_ends(monkeypatch, AcpProcessDied(f"exited: {SAID}", ambiguous_delivery=True))
    return AcpProcessDied


def _session_refused(monkeypatch: pytest.MonkeyPatch) -> type[Exception]:
    frame = {"code": -32603, "message": "Internal error", "data": SAID}
    _open_fails(monkeypatch, _runtime_rpc_exception(frame))
    return AcpRuntimeError


def _exits_at_start(monkeypatch: pytest.MonkeyPatch) -> type[Exception]:
    _open_fails(monkeypatch, AcpProcessDied(f"exited: {SAID}"))
    return AcpProcessDied


def _model_refused(monkeypatch: pytest.MonkeyPatch) -> type[Exception]:
    _open_fails(monkeypatch, AcpModelUnavailable(SAID, [SAID], backend="kiro"))
    return AcpModelUnavailable


SOURCES = [
    _timed_out,
    _engine_error,
    _engine_exits,
    _session_refused,
    _exits_at_start,
    _model_refused,
]
_EVERY_SOURCE = pytest.mark.parametrize(
    "source", SOURCES, ids=lambda source: source.__name__.strip("_")
)


def _behind(exc: BaseException) -> list[BaseException]:
    """*exc* and every error behind it."""
    found: list[BaseException] = []
    todo: list[BaseException | None] = [exc]
    while todo:
        one = todo.pop()
        if one is not None and not any(one is other for other in found):
            found.append(one)
            todo += [one.__cause__, one.__context__]
    return found


def _by_message(exc: BaseException) -> str:
    lines = traceback.format_exception_only(type(exc), exc)
    return "\n".join([str(exc), repr(exc), repr(exc.args), *lines])


def _by_attributes(exc: BaseException) -> str:
    return repr({name: getattr(exc, name, None) for name in {*vars(exc), "strerror", "filename"}})


def _by_chain(exc: BaseException) -> str:
    printed = "".join(traceback.format_exception(exc))
    return "\n".join([printed, *(_by_message(one) + _by_attributes(one) for one in _behind(exc))])


def _by_frames(exc: BaseException) -> str:
    """The locals of every frame of every traceback, this file's own functions left out."""
    said = []
    for one in _behind(exc):
        for frame, _line in traceback.walk_tb(one.__traceback__):
            if frame.f_code.co_name not in ("_raised", "_caught"):
                said.append(repr(dict(frame.f_locals)))
                said += [
                    _by_message(value) + _by_attributes(value)
                    for value in frame.f_locals.values()
                    if isinstance(value, BaseException)
                ]
    return "\n".join(said)


WAYS = [_by_message, _by_attributes, _by_chain, _by_frames]
_EVERY_WAY = pytest.mark.parametrize("way", WAYS, ids=lambda way: way.__name__.strip("_"))


async def _caught(work: Any) -> BaseException:
    try:
        await work
    except BaseException as exc:  # noqa: B036 - the error is what the test reads
        return exc
    raise AssertionError("the turn did not fail")


def _raised(door: Any) -> BaseException:
    return bots._run(_caught(door()))


@_EVERY_WAY
@_EVERY_SOURCE
@_EVERY_DOOR
def test_the_app_reads_no_credential_off_a_failed_turn(monkeypatch, door, source, way) -> None:
    kind = source(monkeypatch)
    exc = _raised(door)
    assert type(exc) is kind
    assert TOKEN not in way(exc)


@_EVERY_WAY
def test_each_way_of_reading_finds_the_credential_on_the_engines_own_error(way) -> None:
    """The control: every way reads a token that is there."""

    def _fails() -> None:
        said = SAID
        raise _chain() from RuntimeError(said)

    try:
        _fails()
    except AcpError as exc:
        assert TOKEN in way(exc)


@_EVERY_DOOR
def test_the_clean_error_stands_alone(monkeypatch, door) -> None:
    """No error behind it, and its traceback starts at the door."""
    _engine_error(monkeypatch)
    exc = _raised(door)
    assert (exc.__cause__, exc.__context__, exc.__suppress_context__) == (None, None, False)
    assert getattr(exc, "__notes__", None) is None
    names = [frame.f_code.co_name for frame, _line in traceback.walk_tb(exc.__traceback__)]
    assert names == ["_caught", "_run"]


@_EVERY_DOOR
def test_the_text_so_far_comes_masked_and_the_plain_facts_stay(monkeypatch, door) -> None:
    _timed_out(monkeypatch)
    exc = _raised(door)
    assert isinstance(exc, AcpTimeoutError)
    assert exc.partial_output == redacted_for_app(SAID)
    assert exc.transient is False


@_EVERY_DOOR
def test_an_engines_frame_is_not_handed_over(monkeypatch, door) -> None:
    _session_refused(monkeypatch)
    exc = _raised(door)
    assert isinstance(exc, AcpRuntimeError) and exc.rpc_error is None
    assert str(exc) == redacted_for_app(str(exc))


def test_a_plain_error_reads_as_the_engine_worded_it(monkeypatch) -> None:
    error = AcpError("The model is not available.", transient=False, code=-32000)
    _prompt_ends(monkeypatch, error)
    exc = _raised(_turn)
    assert isinstance(exc, AcpError) and exc is not error
    assert (str(exc), exc.code, exc.transient) == ("The model is not available.", -32000, False)


def test_a_refusal_keeps_its_type_code_and_words() -> None:
    refused = _raised(lambda: bots._sdk().run("not-a-bot", "go"))
    assert type(refused) is AppMemberRefused and refused.code
    unlabelled = _raised(
        lambda: app_turns._sdk(app_turns._Manager()).run_oneshot("go", label="No Such Label")
    )
    assert type(unlabelled) is ValueError and "No Such Label" in str(unlabelled)


@_EVERY_WAY
@pytest.mark.parametrize(
    "door, ends",
    # A one-shot takes no time budget.
    [(door, ends) for door in DOORS for ends in ("budget", "cancel")][:-2] + [(_oneshot, "cancel")],
    ids=lambda value: value if isinstance(value, str) else value.__name__.strip("_"),
)
def test_a_turn_stopped_while_it_runs_carries_none_of_its_text(
    monkeypatch, door, ends, way
) -> None:
    """Past the app's own time budget, or cancelled by the app."""
    budget = {"timeout_secs": 1.0}  # flake-ok: its expiry is the case, before or after the text
    work = door(**(budget if ends == "budget" else {}))

    async def _go() -> BaseException:
        writing = asyncio.Event()

        async def _stream(self: Any, _message: str, **_kwargs: Any) -> Any:
            self.last_prompt_stats = SimpleNamespace(credits=1.0)
            yield LLMEvent(kind=EVENT_TEXT_CHUNK, text=SAID)
            writing.set()
            await asyncio.Event().wait()

        _streams(monkeypatch, _stream)
        turn = asyncio.ensure_future(work)
        if ends == "cancel":
            await writing.wait()
            turn.cancel()
        exc = await _caught(turn)
        assert turn.cancelled() is (ends == "cancel")
        return exc

    exc = bots._run(_go())
    assert type(exc) is (TimeoutError if ends == "budget" else asyncio.CancelledError)
    assert TOKEN not in way(exc)


@_EVERY_WAY
def test_a_cancel_while_the_error_is_masked_carries_no_text(monkeypatch, way) -> None:
    async def _go() -> BaseException:
        loop, masking = asyncio.get_running_loop(), asyncio.Event()
        never: asyncio.Future[Any] = loop.create_future()

        def _start(_executor: Any, _func: Any, *_args: Any) -> Any:
            masking.set()
            return never

        async def _fails() -> None:
            said = SAID
            monkeypatch.setattr(loop, "run_in_executor", _start)
            raise AcpError(said)

        turn = asyncio.ensure_future(app_redaction.masks_errors(_fails)())
        await masking.wait()
        turn.cancel()
        return await _caught(turn)

    exc = bots._run(_go())
    assert type(exc) is asyncio.CancelledError
    assert TOKEN not in way(exc)


@_EVERY_WAY
@_EVERY_DOOR
def test_a_redactor_that_cannot_run_leaves_no_text_on_the_error(monkeypatch, door, way) -> None:
    def _uncomposed(_text: str) -> str:
        raise PlatformCompositionError("the host's credential policy did not compose")

    _timed_out(monkeypatch)
    monkeypatch.setattr(crew_platform, "redact_via_context", _uncomposed)
    exc = _raised(door)
    assert isinstance(exc, AcpTimeoutError)
    assert str(exc) == app_redaction._TEXT_WITHHELD and exc.partial_output == ""
    assert TOKEN not in way(exc)


def _step_fails(monkeypatch: pytest.MonkeyPatch, step: str) -> list[str]:
    """Make *step* of the cleaning fail; the lines the log took are returned.

    The log refuses every error it is given, as it does one whose traceback it cannot format,
    so the failure of another step cannot be logged with its error either.
    """
    lines: list[str] = []

    def _log(_level: int, message: str, _args: Any, exc_info: Any = None, **_kwargs: Any) -> None:
        said = SAID
        if exc_info or step == "log at all":
            raise TypeError(said)
        lines.append(message)

    monkeypatch.setattr(app_redaction.logger, "_log", _log)
    name = {"mask": "_carried", "copy": "_rebuilt"}.get(step)
    if name:
        real, failed = getattr(app_redaction, name), []

        def _fails_once(*args: Any) -> Any:
            if not failed:
                failed.append(step)
                raise RuntimeError(SAID)
            return real(*args)

        monkeypatch.setattr(app_redaction, name, _fails_once)
    return lines


_EVERY_STEP = pytest.mark.parametrize("step", ["log", "log at all", "mask", "copy"])


@_EVERY_STEP
@_EVERY_DOOR
def test_a_step_of_the_cleaning_that_fails_shows_the_app_nothing(monkeypatch, door, step) -> None:
    _timed_out(monkeypatch)
    lines = _step_fails(monkeypatch, step)
    exc = _raised(door)
    assert type(exc) is AcpTimeoutError
    assert (exc.__cause__, exc.__context__) == (None, None)
    for way in WAYS:
        assert TOKEN not in way(exc)
    withheld = step in ("mask", "copy")
    assert (str(exc) == app_redaction._TEXT_WITHHELD) is withheld
    assert exc.partial_output == ("" if withheld else redacted_for_app(SAID))
    wrote = 0 if step == "log at all" else 1 + withheld
    assert lines == [app_redaction._UNLOGGED] * wrote


@_EVERY_STEP
def test_a_cancel_goes_on_when_a_step_of_the_cleaning_fails(monkeypatch, step) -> None:
    monkeypatch.setattr(app_redaction.logger, "isEnabledFor", lambda _level: True)
    _step_fails(monkeypatch, step)

    async def _go() -> BaseException:
        running = asyncio.Event()

        async def _waits() -> None:
            running.set()
            await asyncio.Event().wait()

        turn = asyncio.ensure_future(app_redaction.masks_errors(_waits)())
        await running.wait()
        turn.cancel(SAID)
        exc = await _caught(turn)
        assert turn.cancelled()
        return exc

    exc = bots._run(_go())
    assert type(exc) is asyncio.CancelledError and TOKEN not in _by_frames(exc)


def test_the_error_is_masked_inside_a_seam_the_owner_turned_off(monkeypatch) -> None:
    """The reply's own switch: the owner's off setting never stands the pass down."""
    _timed_out(monkeypatch)
    monkeypatch.setattr(redaction_seams, "_redaction_off", True)
    with redaction_seams.output_seam(redaction_seams.CHAT):
        assert security.redact_credentials(SAID)[0] == SAID
        exc = _raised(_turn)
    assert TOKEN not in _by_chain(exc) + _by_frames(exc)


@_EVERY_DOOR
def test_the_gateway_log_keeps_the_original_with_its_traceback(monkeypatch, caplog, door) -> None:
    _engine_error(monkeypatch)
    with caplog.at_level(logging.WARNING, logger=app_redaction.logger.name):
        _raised(door)
    records = [r for r in caplog.records if r.name == app_redaction.logger.name]
    assert len(records) == 1 and records[0].exc_info
    original = records[0].exc_info[1]
    assert isinstance(original, AcpError) and original.raw_detail == SAID
    assert isinstance(original.__cause__, RuntimeError)


class _Reason(str, Enum):
    FULL = "full"


class _NeedsMore(AcpError):
    """Cannot be made without its argument, and prints another object."""

    def __new__(cls, holder: Any) -> "_NeedsMore":
        return super().__new__(cls, holder)

    def __init__(self, holder: Any) -> None:
        super().__init__("needs more")
        self.holder = holder


def test_the_copy_keeps_plain_values_and_drops_containers_and_other_objects() -> None:
    error = AcpError(ValueError(SAID), 7)
    vars(error).update(
        reason=_Reason.FULL, backend=SimpleNamespace(text=SAID), rpc_error={SAID: (1,)}
    )
    clean = app_redaction._clean_error(error)
    masked = redacted_for_app(SAID)
    assert clean.args == (masked, 7)
    assert vars(clean)["reason"] is _Reason.FULL
    assert vars(clean)["backend"] is None
    assert vars(clean)["rpc_error"] is None


def test_an_os_error_keeps_its_number_and_prints_masked() -> None:
    clean = app_redaction._clean_error(PermissionError(13, "Permission denied", f"/x/{TOKEN}"))
    assert isinstance(clean, PermissionError) and clean.errno == 13
    assert "Permission denied" in str(clean) and TOKEN not in str(clean) + repr(clean)
    refused = app_redaction._clean_error(AgentTurnRefused("not this app's agent"))
    assert type(refused) is AgentTurnRefused and str(refused) == "not this app's agent"
    path = Path("/x") / "y"  # the platform's own separator: a path comes back as its text
    where = app_redaction._clean_error(OSError(2, "No such file", path))
    assert str(where) == f"[Errno 2] No such file: {str(path)!r}"


def test_the_fields_of_other_built_in_errors_are_kept_and_masked() -> None:
    encode = app_redaction._clean_error(UnicodeEncodeError("ascii", SAID, 0, 1, "not in range"))
    assert isinstance(encode, UnicodeEncodeError) and encode.object == redacted_for_app(SAID)
    assert "'ascii' codec can't encode" in str(encode) and "not in range" in str(encode)
    raw = UnicodeDecodeError("utf-8", SAID.encode() + b"\xff", 3, 4, "invalid start byte")
    decode = app_redaction._clean_error(raw)
    assert isinstance(decode, UnicodeDecodeError) and decode.object == b""
    assert "invalid start byte" in str(decode)
    lost = app_redaction._clean_error(ModuleNotFoundError("No module named 'x'", name="x"))
    assert isinstance(lost, ModuleNotFoundError)
    assert (lost.name, str(lost)) == ("x", "No module named 'x'")
    for clean in (encode, decode):
        assert TOKEN not in _by_message(clean) + _by_attributes(clean)


def test_an_object_the_gateways_code_held_is_not_handed_over() -> None:
    clean = app_redaction._clean_error(AttributeError("no such name", name="x", obj={"a": [1]}))
    assert isinstance(clean, AttributeError)
    assert (str(clean), clean.name, clean.obj) == ("no such name", "x", None)


def test_built_in_errors_are_safe_to_print_when_the_redactor_cannot_run(monkeypatch) -> None:
    def _uncomposed(_text: str) -> str:
        raise PlatformCompositionError("the host's credential policy did not compose")

    monkeypatch.setattr(crew_platform, "redact_via_context", _uncomposed)
    raw = UnicodeDecodeError("utf-8", SAID.encode() + b"\xff", 3, 4, "invalid start byte")
    decode = app_redaction._clean_error(raw)
    # Its text is unset, not ``None``, which ``str()`` would read as bytes.
    assert type(decode) is UnicodeDecodeError and str(decode) == ""
    assert decode.args == (app_redaction._TEXT_WITHHELD,)
    denied = app_redaction._clean_error(PermissionError(13, "Permission denied", f"/x/{TOKEN}"))
    assert isinstance(denied, PermissionError) and denied.errno == 13
    lost = app_redaction._clean_error(ModuleNotFoundError(SAID, name=TOKEN))
    assert [str(denied), str(lost)] == [app_redaction._TEXT_WITHHELD] * 2


class _Unreadable(Exception):
    __slots__ = ("never_set",)

    def __getattr__(self, name: str) -> Any:
        raise RuntimeError(f"no {name}: {TOKEN}")


def test_a_field_that_cannot_be_read_is_left_out() -> None:
    clean = app_redaction._clean_error(_Unreadable(SAID))
    assert type(clean) is _Unreadable and str(clean) == redacted_for_app(SAID)


def test_a_type_that_cannot_be_copied_gives_its_nearest_base() -> None:
    clean = app_redaction._clean_error(_NeedsMore(SimpleNamespace(text=SAID)))
    assert type(clean) is AcpError and str(clean) == "needs more"


#: Errors whose text sits in the message, attributes, notes and chain, or in C slots.
_UNSCHEDULED = {
    "engine": _chain,
    "os": lambda: PermissionError(13, SAID, SAID),
    "decode": lambda: UnicodeDecodeError("utf-8", SAID.encode(), 0, 1, SAID),
}
_EVERY_UNSCHEDULED = pytest.mark.parametrize(
    "made", list(_UNSCHEDULED.values()), ids=list(_UNSCHEDULED)
)


def _with_no_worker_thread(
    monkeypatch: pytest.MonkeyPatch, made: Any = _chain
) -> tuple[BaseException, list[Any]]:
    """The error an app gets when no worker thread is left, and what was logged."""
    logged: list[Any] = []

    def _log(_level: int, message: str, args: Any, **kwargs: Any) -> None:
        logged.append((message % args, kwargs.get("exc_info")))

    async def _go() -> BaseException:
        def _stopped(*_args: Any) -> Any:
            raise RuntimeError("cannot schedule new futures after shutdown")

        monkeypatch.setattr(asyncio.get_running_loop(), "run_in_executor", _stopped)

        async def _fails() -> None:
            raise made()

        return await _caught(app_redaction.masks_errors(_fails)())

    monkeypatch.setattr(app_redaction.logger, "_log", _log)
    monkeypatch.setattr(app_redaction.logger, "isEnabledFor", lambda _level: True)
    return bots._run(_go()), logged


@_EVERY_WAY
@_EVERY_UNSCHEDULED
def test_with_no_worker_thread_left_the_app_gets_no_text(monkeypatch, made, way) -> None:
    exc, _logged = _with_no_worker_thread(monkeypatch, made)
    assert isinstance(made(), type(exc))
    assert TOKEN not in way(exc)


@_EVERY_UNSCHEDULED
def test_with_no_worker_thread_left_the_error_stands_alone(monkeypatch, made) -> None:
    exc, _logged = _with_no_worker_thread(monkeypatch, made)
    assert (exc.__cause__, exc.__context__, exc.__suppress_context__) == (None, None, False)
    assert getattr(exc, "__notes__", None) is None


def test_with_no_copy_left_the_app_gets_the_fixed_message(monkeypatch) -> None:
    def _fails(_error: BaseException) -> BaseException:
        raise RuntimeError(SAID)

    monkeypatch.setattr(app_redaction, "_textless_copy", _fails)
    exc, _logged = _with_no_worker_thread(monkeypatch)
    assert type(exc) is AcpError and str(exc) == app_redaction._TEXT_WITHHELD


def test_with_no_worker_thread_left_the_log_names_the_type_alone(monkeypatch) -> None:
    _exc, logged = _with_no_worker_thread(monkeypatch)
    assert logged == [(f"{app_redaction._UNLOGGED}: AcpError", None)]


def test_with_no_worker_thread_left_nothing_is_scanned_on_the_loop(monkeypatch) -> None:
    """No text is logged or handed over, so no masking pass is needed there."""

    scanned: list[str] = []
    monkeypatch.setattr(app_redaction, "redacted_for_app", scanned.append)
    _with_no_worker_thread(monkeypatch)
    assert scanned == []


def test_an_error_raised_where_the_app_handles_one_stands_alone(monkeypatch) -> None:
    """The app's own error is not attached behind the clean one."""

    async def _fails() -> None:
        raise AcpError(SAID)

    async def _app() -> BaseException:
        try:
            raise ValueError("the app's own")
        except ValueError:
            return await _caught(app_redaction.masks_errors(_fails)())

    exc = bots._run(_app())
    assert type(exc) is AcpError
    assert (exc.__cause__, exc.__context__) == (None, None)


#: A password the credential pass knows only by the key that names it.
_KEYED = "Qx7mN2pLk9vT4wZ8"


def _keyed() -> dict[str, Any]:
    return {"password": _KEYED}


#: Every place on an error that reaches the app, each holding a keyed password.
FIELDS = {
    "message dict": lambda: AcpError(_keyed()),
    "message list": lambda: AcpError([_keyed()]),
    "message tuple": lambda: AcpError(("x", _keyed())),
    "attribute dict": lambda: _with(rpc_error=_keyed()),
    "attribute list": lambda: _with(rpc_error=[_keyed()]),
    "attribute tuple": lambda: _with(rpc_error=(_keyed(),)),
    "attribute set": lambda: _with(rpc_error=frozenset(_keyed().items())),
    "nested": lambda: _with(rpc_error={"lines": [{"env": _keyed()}]}),
    "engine frame": lambda: _runtime_rpc_exception(
        {"code": -32603, "message": "x", "data": _keyed()}
    ),
}


def _with(**fields: Any) -> AcpError:
    error = AcpError("the engine failed")
    vars(error).update(fields)
    return error


def test_the_pass_finds_the_keyed_password_only_beside_its_key() -> None:
    """The control: masked apart from its key, the password is not found."""
    assert redacted_for_app(_KEYED) == _KEYED
    assert _KEYED not in redacted_for_app(str(_keyed()))


@pytest.mark.parametrize("field", FIELDS)
def test_no_field_of_the_error_hands_over_a_password_known_by_its_key(field) -> None:
    error = FIELDS[field]()
    assert _KEYED in _by_message(error) + _by_attributes(error) + repr(vars(error))
    clean = app_redaction._clean_error(error)
    assert type(clean) is type(error)
    assert _KEYED not in _by_message(clean) + _by_attributes(clean) + repr(vars(clean))


@_EVERY_DOOR
def test_a_keyed_password_on_an_engines_error_does_not_reach_the_app(monkeypatch, door) -> None:
    _open_fails(monkeypatch, FIELDS["engine frame"]())
    exc = _raised(door)
    assert type(exc) is AcpRuntimeError
    for way in WAYS:
        assert _KEYED not in way(exc)


@_EVERY_DOOR
def test_the_error_is_logged_off_the_event_loop(monkeypatch, door) -> None:
    _engine_error(monkeypatch)
    loops: list[bool] = []

    def _log(_level: int, _message: str, _args: Any, **_kwargs: Any) -> None:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            loops.append(False)
        else:
            loops.append(True)

    monkeypatch.setattr(app_redaction.logger, "_log", _log)
    monkeypatch.setattr(app_redaction.logger, "isEnabledFor", lambda _level: True)
    _raised(door)
    assert loops == [False]


# What an app does with the error it is handed, on both ways the copy is made. The
# original carries a note, a cause and text in its message, attributes and C slots.
_PATHS = pytest.mark.parametrize("path", ["normal", "no worker"])


def _handed(monkeypatch: pytest.MonkeyPatch, path: str, made: Any = _chain) -> BaseException:
    if path == "no worker":
        return _with_no_worker_thread(monkeypatch, made)[0]

    async def _fails() -> None:
        raise made()

    return bots._run(_caught(app_redaction.masks_errors(_fails)()))


def _printed(exc: BaseException) -> str:
    return "".join(traceback.format_exception(exc))


@_PATHS
@_EVERY_UNSCHEDULED
def test_the_app_can_add_a_note_and_holds_only_its_own(monkeypatch, path, made) -> None:
    exc = _handed(monkeypatch, path, made)
    exc.add_note("the app's own note")
    assert exc.__notes__ == ["the app's own note"]
    assert "the app's own note" in _printed(exc) and TOKEN not in _printed(exc)


@_PATHS
@_EVERY_UNSCHEDULED
def test_the_app_can_raise_it_again(monkeypatch, path, made) -> None:
    exc = _handed(monkeypatch, path, made)
    with pytest.raises(type(exc)) as raised:
        raise exc
    assert raised.value is exc and TOKEN not in _printed(raised.value)


@_PATHS
@_EVERY_UNSCHEDULED
def test_the_app_can_raise_its_own_error_from_it(monkeypatch, path, made) -> None:
    exc = _handed(monkeypatch, path, made)
    with pytest.raises(RuntimeError) as raised:
        raise RuntimeError("the app's own") from exc
    assert raised.value.__cause__ is exc
    assert "the app's own" in _printed(raised.value) and TOKEN not in _printed(raised.value)


@_PATHS
@_EVERY_UNSCHEDULED
def test_the_app_can_print_it(monkeypatch, path, made) -> None:
    exc = _handed(monkeypatch, path, made)
    assert TOKEN not in str(exc) + repr(exc)


@_PATHS
@_EVERY_UNSCHEDULED
def test_what_saving_it_would_write_holds_no_secret(monkeypatch, path, made) -> None:
    exc = _handed(monkeypatch, path, made)
    # What pickling or ``copy`` would write: the type, its ``args`` and its fields.
    reduced = exc.__reduce_ex__(2)
    assert reduced[0] is type(exc)
    assert TOKEN not in repr(reduced)


@_PATHS
@_EVERY_UNSCHEDULED
def test_the_app_can_copy_it(monkeypatch, path, made) -> None:
    exc = _handed(monkeypatch, path, made)
    try:
        copied = copy.copy(exc)
    except TypeError as refused:
        # ``copy`` calls the type with the copy's ``args``. A ``UnicodeDecodeError`` whose
        # text was withheld holds one ``args`` and its ``__init__`` takes five, so it raises
        # the type's own ``TypeError``, naming no text and no other error.
        assert (path, type(exc)) == ("no worker", UnicodeDecodeError)
        assert TOKEN not in str(refused) and refused.__context__ is None
        return
    assert type(copied) is type(exc) and copied.args == exc.args
    copied.add_note("on the copy")
    assert copied.__notes__ == ["on the copy"]
    assert TOKEN not in _printed(copied) + repr(vars(copied))


@_PATHS
@_EVERY_UNSCHEDULED
def test_the_app_can_format_its_traceback(monkeypatch, path, made) -> None:
    exc = _handed(monkeypatch, path, made)
    printed = _printed(exc) + "".join(traceback.format_exception_only(type(exc), exc))
    assert type(exc).__name__ in printed and TOKEN not in printed


@_PATHS
@_EVERY_UNSCHEDULED
def test_the_copy_carries_only_listed_public_attributes_and_each_reads(
    monkeypatch, path, made
) -> None:
    exc = _handed(monkeypatch, path, made)
    assert set(vars(exc)) <= app_redaction._CARRIED
    assert not [name for name in vars(exc) if name.startswith("_")]
    read = {name: getattr(exc, name, None) for name in sorted(app_redaction._CARRIED)}
    assert TOKEN not in repr(read)


@_PATHS
@_EVERY_UNSCHEDULED
def test_the_app_can_put_it_in_an_exception_group(monkeypatch, path, made) -> None:
    if sys.version_info < (3, 11):
        pytest.skip("ExceptionGroup is Python 3.11 and later")
    exc = _handed(monkeypatch, path, made)
    group = ExceptionGroup("the app's group", [exc])  # noqa: F821 - 3.11 and later
    matched, rest = group.split(type(exc))
    assert rest is None and matched is not None and matched.exceptions[0] is exc
    walked = [one for one in group.exceptions]
    assert walked == [exc]
    assert TOKEN not in _printed(group) + _printed(matched)


class _Computed(AcpError):
    """``backend`` is computed from a private field the copy does not carry."""

    _fields: dict[str, str] = {}

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self._fields = {"backend": SAID}

    @property
    def backend(self) -> str:  # type: ignore[override]
        return self._fields["backend"]


@_PATHS
def test_a_listed_attribute_computed_from_a_private_field_reads_on_the_copy(
    monkeypatch, path
) -> None:
    exc = _handed(monkeypatch, path, lambda: _Computed(SAID))
    # The type's property raises ``KeyError`` with no private field behind it, so the copy
    # is its nearest base, which carries no ``backend``.
    assert type(exc) is AcpError and getattr(exc, "backend", None) is None
    assert TOKEN not in _printed(exc)


_PACKAGE = Path(app_redaction.__file__).resolve().parents[1]
_BUILTIN_ERRORS = {
    name
    for name, value in vars(builtins).items()
    if isinstance(value, type) and issubclass(value, BaseException)
}


_ERROR_NAMES = {"e", "err", "error", "exc", "exception", "death", "failure"}


def _last_name(node: ast.expr) -> str:
    if isinstance(node, ast.Attribute):
        return node.attr
    return node.id if isinstance(node, ast.Name) else ""


@file_facts.per_text
def _classes_and_constants(text: str) -> tuple[list[tuple[str, set[str]]], dict[str, str]]:
    """A module's classes, each with its bases, and its module-level string constants."""
    tree = ast.parse(text)
    classes: list[tuple[str, set[str]]] = []
    constants: dict[str, str] = {}
    for node in source_corpus.iter_statements(tree):
        if isinstance(node, ast.ClassDef):
            classes.append((node.name, {_last_name(base) for base in node.bases}))
    for node in tree.body:
        if isinstance(node, ast.Assign) and isinstance(node.value, ast.Constant):
            if isinstance(node.value.value, str):
                for target in node.targets:
                    if isinstance(target, ast.Name):
                        constants[target.id] = node.value.value
    return classes, constants


@file_facts.per_text
def _names_set_on_an_error(text: str, errors: frozenset[str]) -> list[tuple[str, bool, int]]:
    """``(name, whether it is a constant's name, line)`` for each attribute set on an error."""
    found: list[tuple[str, bool, int]] = []
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.ClassDef) and node.name in errors:
            for inner in ast.walk(node):
                targets = inner.targets if isinstance(inner, ast.Assign) else []
                if isinstance(inner, (ast.AnnAssign, ast.AugAssign)):
                    targets = [inner.target]
                for target in targets:
                    if isinstance(target, ast.Attribute) and _last_name(target.value) == "self":
                        found.append((target.attr, False, inner.lineno))
            for inner in node.body:
                if isinstance(inner, ast.AnnAssign) and isinstance(inner.target, ast.Name):
                    found.append((inner.target.id, False, inner.lineno))
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        held = set()
        arguments = node.args.posonlyargs + node.args.args + node.args.kwonlyargs
        for arg in arguments:
            named = arg.annotation is not None and bool(
                {_last_name(n) for n in ast.walk(arg.annotation) if isinstance(n, ast.expr)}
                & errors
            )
            if named or arg.arg in _ERROR_NAMES:
                held.add(arg.arg)
        for inner in ast.walk(node):
            if isinstance(inner, ast.ExceptHandler) and inner.name:
                held.add(inner.name)
            if isinstance(inner, ast.Assign) and isinstance(inner.value, ast.Call):
                call = inner.value
                made = _last_name(call.func) in errors
                # ``copy(exc)``, ``copy.copy(exc)`` and ``exc.with_traceback(...)``.
                copied = _last_name(call.func) in {"copy", "deepcopy"} and any(
                    _last_name(a) in held for a in call.args
                )
                rethrown = (
                    isinstance(call.func, ast.Attribute)
                    and call.func.attr == "with_traceback"
                    and _last_name(call.func.value) in held
                )
                if made or copied or rethrown:
                    held |= {t.id for t in inner.targets if isinstance(t, ast.Name)}
        for inner in ast.walk(node):
            targets = inner.targets if isinstance(inner, ast.Assign) else []
            for target in targets:
                if isinstance(target, ast.Attribute) and _last_name(target.value) in held:
                    found.append((target.attr, False, inner.lineno))
            if (
                isinstance(inner, ast.Call)
                and _last_name(inner.func) == "setattr"
                and len(inner.args) >= 2
                and _last_name(inner.args[0]) in held
            ):
                name = inner.args[1]
                if isinstance(name, ast.Constant) and isinstance(name.value, str):
                    found.append((name.value, False, inner.lineno))
                elif _last_name(name):
                    found.append((_last_name(name), True, inner.lineno))
    return found


@source_corpus.untraced()
def _error_attributes() -> dict[str, str]:
    """Each public name an error of ``acp`` or ``apps`` sets, with one place that sets it.

    An error a turn raises through an app's door comes from the agent runtime (``acp``) or
    the App Kit itself (``apps``); a built-in app's own errors never pass a door. Found:
    ``self.<name> =`` in an error class, a class-level annotation, and ``<x>.<name> =`` or
    ``setattr(<x>, "<name>" or a module constant, ...)`` where ``<x>`` was caught or built
    as an error, or is a parameter typed as one or named as one (:data:`_ERROR_NAMES`).
    """
    classes: list[tuple[str, set[str]]] = []
    constants: dict[str, str] = {}
    writers: list[Path] = []
    for path in sorted(_PACKAGE.rglob("*.py")):
        own_classes, own_constants = _classes_and_constants(path.read_text(encoding="utf-8"))
        classes += own_classes
        constants.update(own_constants)
        parts = path.relative_to(_PACKAGE).parts
        if parts[0] == "acp" or (parts[0] == "apps" and parts[1] != "builtins"):
            writers.append(path)
    errors = set(_BUILTIN_ERRORS)
    grew = True
    while grew:
        grew = False
        for name, bases in classes:
            if name not in errors and (
                bases & errors or any(b.endswith(("Error", "Exception")) for b in bases)
            ):
                errors.add(name)
                grew = True
    found: dict[str, str] = {}
    known = frozenset(errors)
    for path in writers:
        for name, is_constant, line in _names_set_on_an_error(
            path.read_text(encoding="utf-8"), known
        ):
            if is_constant:
                name = constants.get(name, "_")  # an unknown one is skipped as a private name is
            if not name.startswith("_") and not hasattr(BaseException, name):
                found.setdefault(name, f"{path.relative_to(_PACKAGE)}:{line}")
    return found


@pytest.mark.xdist_group(name="tree_scan_test_app_agent_turn_error_redaction")
def test_every_public_error_attribute_is_carried_or_left_with_a_reason() -> None:
    found = _error_attributes()
    assert {"mcp_readiness_timeout", "scope_start_refused"} <= set(found)
    unlisted = {
        name: where
        for name, where in found.items()
        if name not in app_redaction._CARRIED and name not in app_redaction._NOT_CARRIED
    }
    assert not unlisted, f"add each to _CARRIED or to _NOT_CARRIED with a reason: {unlisted}"
    assert not app_redaction._CARRIED & set(app_redaction._NOT_CARRIED)
    assert all(reason.strip() for reason in app_redaction._NOT_CARRIED.values())


class _Flagged(AcpProcessDied):
    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.scope_start_refused = True
        self.mcp_readiness_timeout = True
        self.detail = SAID


@_PATHS
def test_a_listed_flag_reaches_the_app_and_listed_text_is_masked(monkeypatch, path) -> None:
    exc = _handed(monkeypatch, path, lambda: _Flagged(SAID))
    assert type(exc) is _Flagged
    assert exc.scope_start_refused is True and exc.mcp_readiness_timeout is True
    assert TOKEN not in str(exc.detail) and TOKEN not in _printed(exc)
