"""``computer_get_state`` with ``inline: true``: accepted, and withheld on every path.

Contract (``computer_use.inline_image`` and ``tools._run``):

* Precondition: the call set ``inline: true``; ``screenshot: false`` beside it is refused
  before anything is read from the window.
* Postcondition: the answer is the plain ``str`` the call returns with ``screenshot: true``
  plus ``Warning: `inline` left out: <reason>``. The reason is ``floor`` when the shaped
  snapshot holds no image bytes, otherwise ``session``.
* Invariant: no caller gets a ``TextWithImage``, and a call without ``inline: true`` returns
  the reply it returns without the argument.

The spooled path differs per capture (``mkstemp``), so replies are compared with that one
line's path replaced. A desktop agent caller with its screenshot switch off is pinned as
``floor`` in ``test_computer_use_desktop_agent_dispatch.py``.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from types import SimpleNamespace

import pytest
from mcp_computer_helpers import fake_backend_fixture  # noqa: F401
from mcp_computer_helpers import home_fixture  # noqa: F401
from mcp_computer_helpers import keystone_fixture  # noqa: F401
from mcp_computer_helpers import _SESSION, _enable, _switch_screenshot_channel

from kiro_crew.computer_use import cli as cu_cli
from kiro_crew.computer_use import inline_image
from kiro_crew.computer_use import service as cu_service
from kiro_crew.computer_use import tools as cu_tools
from kiro_crew.computer_use.inline_image import INLINE_WITHHELD_WARNING, WITHHELD_REASONS
from kiro_crew.computer_use.types import ERROR_PREFIX, TOOL_GET_STATE, SnapshotRequest
from kiro_crew.testing.fake_computer_use import FAKE_FILES_APP, FAKE_LOGIN_APP
from kiro_crew.validation import TextWithImage, build_tool_response

_SHOT_LINE = re.compile(r"^Screenshot: \S+$", re.MULTILINE)


def _get_state(**args: object) -> str:
    call = {"app": FAKE_FILES_APP.name, **args}
    return cu_tools.dispatch_tool(TOOL_GET_STATE, call, session_key=_SESSION)


def _without_path(text: str) -> str:
    return _SHOT_LINE.sub("Screenshot: <path>", text)


def _assert_withheld(reply: str, reason: str, plain: str) -> None:
    """*reply* is *plain* plus the warning for *reason*, and carries no image."""
    warning = INLINE_WITHHELD_WARNING.format(reason=WITHHELD_REASONS[reason])
    assert reply.splitlines()[-1] == warning, "the reply must end with the warning for its reason"
    assert _without_path(reply) == f"{_without_path(plain)}\n{warning}"
    assert type(reply) is str, "a withheld reply must carry no image"
    assert [block["type"] for block in build_tool_response(reply)["content"]] == ["text"]


# ── the argument, and the default it must not change ──


@pytest.mark.parametrize("args", [{}, {"screenshot": True}, {"screenshot": False}], ids=str)
def test_inline_false_is_the_reply_without_the_argument(keystone: Path, fake_backend, args):
    _enable(keystone)
    plain = _get_state(**args)
    reply = _get_state(**args, inline=False)
    assert type(reply) is type(plain) and not isinstance(reply, TextWithImage)
    assert _without_path(reply) == _without_path(plain)
    assert "`inline`" not in reply


def test_screenshot_false_with_inline_true_is_refused(keystone: Path, fake_backend):
    _enable(keystone)
    reply = _get_state(inline=True, screenshot=False)
    assert reply == f"{ERROR_PREFIX}{cu_tools.ERR_INLINE_WITHOUT_SCREENSHOT}"
    assert [method for method, _kwargs in fake_backend.calls if method == "snapshot"] == []


def test_inline_takes_a_screenshot_when_the_operator_default_is_off(
    keystone: Path, fake_backend, monkeypatch: pytest.MonkeyPatch
):
    _enable(keystone)
    monkeypatch.setattr(
        cu_service, "_config_section", lambda: SimpleNamespace(attach_screenshot=False)
    )
    assert "Screenshot:" not in _get_state()
    reply = _get_state(inline=True)
    assert "Screenshot:" in reply
    _assert_withheld(reply, inline_image.WITHHELD_SESSION, _get_state(screenshot=True))


# ── floor: the shaped snapshot holds no image bytes ──


def test_a_window_holding_a_secure_field_is_withheld_as_floor(keystone: Path, fake_backend):
    _enable(keystone)
    login = {"app": FAKE_LOGIN_APP.name, "screenshot": True}
    _assert_withheld(
        _get_state(**login, inline=True), inline_image.WITHHELD_FLOOR, _get_state(**login)
    )


def test_a_truncated_walk_is_withheld_as_floor(keystone: Path, fake_backend):
    _enable(keystone)
    cut = {"max_tree_nodes": 1, "screenshot": True}
    _assert_withheld(_get_state(**cut, inline=True), inline_image.WITHHELD_FLOOR, _get_state(**cut))


def test_a_failed_spool_reaches_the_reply_with_no_capture_at_all(
    keystone: Path, fake_backend, monkeypatch: pytest.MonkeyPatch
):
    """A spool write that fails drops the bytes with the path, so the reply has no capture."""
    _enable(keystone)

    def _fail() -> str:
        raise OSError("spool volume full")

    monkeypatch.setattr(cu_service, "_shot_dir", _fail)
    reply = _get_state(inline=True)
    assert "Screenshot:" not in reply
    _assert_withheld(reply, inline_image.WITHHELD_FLOOR, _get_state(screenshot=True))


def test_a_capture_the_ceiling_withheld_is_withheld_as_floor(
    keystone: Path, fake_backend, monkeypatch: pytest.MonkeyPatch
):
    """The screenshot channel is open at ``_observe``'s pre-check and shut when the ceiling
    reads it. The decision reads the ceiling's snapshot, so the reason is ``floor``."""
    _enable(keystone)

    def captured_then_withheld(**args: object) -> str:
        _switch_screenshot_channel(monkeypatch, fake_backend, before=True, after=False)
        return _get_state(**args)

    reply = captured_then_withheld(inline=True)
    plain = captured_then_withheld(screenshot=True)
    walks = [kwargs for method, kwargs in fake_backend.calls if method == "snapshot"]
    assert [walk["want_image"] for walk in walks] == [True, True]
    _assert_withheld(reply, inline_image.WITHHELD_FLOOR, plain)


# ── session: a capture, and nothing verified about the caller ──


@pytest.mark.parametrize("attested", [False, True])
def test_a_captured_window_is_withheld_as_session(keystone: Path, fake_backend, attested):
    """Also for a session the transport attested: nothing reads that proof."""
    _enable(keystone)
    plain = _get_state(screenshot=True)
    assert "Screenshot:" in plain
    call = {"app": FAKE_FILES_APP.name, "inline": True}
    reply = cu_tools.dispatch_tool(TOOL_GET_STATE, call, session_key=_SESSION, attested=attested)
    _assert_withheld(reply, inline_image.WITHHELD_SESSION, plain)


def test_the_async_dispatch_never_returns_an_image(keystone: Path, fake_backend):
    _enable(keystone)
    call = {"app": FAKE_FILES_APP.name, "inline": True}
    reply = asyncio.run(cu_tools.dispatch(TOOL_GET_STATE, call, session_key=_SESSION))
    _assert_withheld(reply, inline_image.WITHHELD_SESSION, _get_state(screenshot=True))


def test_the_cli_call_harness_never_returns_an_image(keystone: Path, fake_backend):
    _enable(keystone)
    call = {"app": FAKE_FILES_APP.name, "inline": True}
    (reply,) = cu_cli.run_calls([(TOOL_GET_STATE, call)])
    _assert_withheld(reply, inline_image.WITHHELD_SESSION, _get_state(screenshot=True))


@pytest.mark.parametrize("want_image, reason", [(True, "session"), (False, "floor")])
def test_a_decision_is_withheld_for_a_reason_that_has_wording(fake_backend, want_image, reason):
    """``decide`` has no outcome but ``withheld:<reason>``, and each reason has its text."""
    result = fake_backend.snapshot(FAKE_FILES_APP, SnapshotRequest(want_image=want_image))
    assert result.snapshot is not None and bool(result.snapshot.image_jpeg) is want_image
    decision = inline_image.decide(result.snapshot)
    assert decision.outcome == f"withheld:{reason}"
    assert WITHHELD_REASONS[decision.reason]
