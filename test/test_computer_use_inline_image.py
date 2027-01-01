"""``computer_get_state`` with ``inline: true``: the executor's attach decision.

Contract (``computer_use.inline_image`` and ``tools._run``):

* Precondition: the call set ``inline: true``; ``screenshot: false`` beside it is refused.
* Postcondition: the answer is a ``TextWithImage`` carrying the in-memory capture byte
  for byte, inside the pixel and inline budgets, exactly when conditions 2 to 7 hold; otherwise it is the
  ``screenshot: true`` text plus ``Warning: `inline` left out: <reason>``.
* Invariant: a call without ``inline: true`` returns the same plain ``str`` it returns
  with no facts at all, and its SEL record carries no ``inline`` metadata.

One test per condition, each withheld case asserting its reason in both the reply and
the call's one allowed SEL record (``_withheld``). The spooled path differs per capture
(``mkstemp``), so replies are compared with that one line's path replaced.

Condition 6 is pinned for both kinds of key ``resolve_active_scope`` tells apart: a
sentinel key (``_bg``, ``_hb``, ``_consolidate``) on an unattended surface gets the
deny-all profile and no image, and a real unattended key with no bound profile (a
cron job, once its surface records the gate's identity) follows the ceiling alone.
Where the identity comes from is the route's, pinned in
``test_computer_use_inline_image_route.py``.

The order is pinned pairwise: with any two conditions failing, the reason is the
earlier one's.
"""

from __future__ import annotations

import asyncio
import base64
import dataclasses
import io
import itertools
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Callable
from unittest.mock import MagicMock, patch

import pytest
from computer_use_api_helpers import _reset_ctx  # noqa: F401
from computer_use_api_helpers import profiles_dir_fixture  # noqa: F401
from mcp_computer_helpers import fake_backend_fixture  # noqa: F401
from mcp_computer_helpers import home_fixture  # noqa: F401
from mcp_computer_helpers import keystone_fixture  # noqa: F401
from mcp_computer_helpers import _SESSION, _enable

from kiro_crew import imaging
from kiro_crew.acp_backends import ACP_BACKEND_KAS, ACP_BACKENDS_KNOWN
from kiro_crew.agent_sdk.backends import ACP_BACKENDS_TOOL_RESULT_IMAGES
from kiro_crew.computer_use import capture_macos
from kiro_crew.computer_use import cli as cu_cli
from kiro_crew.computer_use import inline_image
from kiro_crew.computer_use import service as cu_service
from kiro_crew.computer_use import tools as cu_tools
from kiro_crew.computer_use.inline_image import (
    INLINE_ATTACHED_NOTE,
    INLINE_WITHHELD_WARNING,
    WITHHELD_REASONS,
    InlineFacts,
)
from kiro_crew.computer_use.types import (
    ERROR_PREFIX,
    SCREENSHOT_DIR_NAME,
    TOOL_GET_STATE,
    Snapshot,
)
from kiro_crew.platform import context as ctx_mod
from kiro_crew.platform import governance_profiles as gp
from kiro_crew.platform.bootstrap import build_default_context
from kiro_crew.platform.context import PlatformCompositionError
from kiro_crew.platform.governance import parse_policy
from kiro_crew.testing import fake_computer_use
from kiro_crew.testing.fake_computer_use import FAKE_FILES_APP, FAKE_JPEG_BYTES, FAKE_LOGIN_APP
from kiro_crew.validation import TextWithImage

#: Verified facts for a live KAS session that advertised image prompts.
_KAS = InlineFacts(
    session_key=_SESSION,
    macos_host=True,
    acp_backend=ACP_BACKEND_KAS,
    supports_image_prompt=True,
    agent="kirocrew",
    app="",
)
_SHOT_LINE = re.compile(r"^Screenshot: \S+$", re.MULTILINE)


def _get_state(
    facts: "InlineFacts | None" = _KAS, *, session_key: str = _SESSION, **args: object
) -> str:
    call = {"app": FAKE_FILES_APP.name, **args}
    return cu_tools.dispatch_tool(TOOL_GET_STATE, call, session_key=session_key, inline_facts=facts)


def _inline(facts: "InlineFacts | None" = _KAS, **args: object) -> str:
    return _get_state(facts, inline=True, **args)


def _as(session_key: str) -> InlineFacts:
    """The verified KAS facts for a session on *session_key*."""
    return dataclasses.replace(_KAS, session_key=session_key)


def _without_path(text: str) -> str:
    return _SHOT_LINE.sub("Screenshot: <path>", text)


def _warning(reason: str) -> str:
    return INLINE_WITHHELD_WARNING.format(reason=WITHHELD_REASONS[reason])


def _assert_withheld(reply: str, reason: str) -> None:
    assert type(reply) is str, "a withheld reply must carry no image"
    assert reply.endswith("\n" + _warning(reason))
    assert INLINE_ATTACHED_NOTE not in reply


def _install_ceiling(policy: dict) -> None:
    from kiro_crew.config.loader import KiroCrewConfig

    base = build_default_context(KiroCrewConfig.load())
    ctx_mod.set_context(dataclasses.replace(base, governance=parse_policy(policy)))


def _recorded(run: Callable[[], str]) -> tuple[str, list[dict]]:
    """*run*'s reply and the SEL tool-invocation records the dispatcher wrote."""
    with patch("kiro_crew.computer_use.tools.sel") as factory:
        recorder = MagicMock()
        factory.return_value = recorder
        reply = run()
    return reply, [call.kwargs for call in recorder.log_tool_invocation.call_args_list]


def _allowed_metadata(rows: list[dict]) -> list[object]:
    return [row["metadata"] for row in rows if row["outcome"] == "allowed"]


def _withheld(run: Callable[[], str], reason: str) -> str:
    """*run*'s reply, asserted withheld for *reason* in the reply and the SEL record."""
    reply, rows = _recorded(run)
    _assert_withheld(reply, reason)
    assert _allowed_metadata(rows) == [{"inline": f"withheld:{reason}"}]
    return reply


def _outcomes(rows: list[dict]) -> list[tuple[object, object]]:
    return [(row["outcome"], row.get("metadata")) for row in rows]


def _jpeg(width: int, height: int) -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (width, height), "white").save(buf, format="JPEG", quality=55)
    return buf.getvalue()


# ── condition 1: the argument, and the default it must not change ──


@pytest.mark.parametrize(
    "args",
    [{}, {"screenshot": True}, {"inline": False}, {"screenshot": True, "inline": False}],
    ids=["bare", "screenshot", "inline-false", "screenshot-inline-false"],
)
def test_a_call_without_inline_true_is_unchanged_by_the_facts(keystone: Path, fake_backend, args):
    _enable(keystone)
    with_facts = _get_state(_KAS, **args)
    without = _get_state(None, **{k: v for k, v in args.items() if k != "inline"})
    assert not isinstance(with_facts, TextWithImage) and not isinstance(without, TextWithImage)
    assert _without_path(with_facts) == _without_path(without)
    assert "`inline`" not in with_facts and INLINE_ATTACHED_NOTE not in with_facts


def test_a_call_without_inline_records_no_inline_metadata(keystone: Path, fake_backend):
    _enable(keystone)
    _, rows = _recorded(lambda: _get_state(_KAS, screenshot=True))
    assert _allowed_metadata(rows) == [None]


def test_screenshot_false_with_inline_true_is_refused(keystone: Path, fake_backend):
    _enable(keystone)
    reply, rows = _recorded(lambda: _inline(screenshot=False))
    assert reply == f"{ERROR_PREFIX}{cu_tools.ERR_INLINE_WITHOUT_SCREENSHOT}"
    assert [row["outcome"] for row in rows] == ["refused"]


def test_inline_takes_a_screenshot_when_the_operator_default_is_off(
    keystone: Path, fake_backend, monkeypatch: pytest.MonkeyPatch
):
    _enable(keystone)
    monkeypatch.setattr(
        cu_service, "_config_section", lambda: SimpleNamespace(attach_screenshot=False)
    )
    assert "Screenshot:" not in _get_state(_KAS)
    reply = _inline()
    assert isinstance(reply, TextWithImage)
    assert "Screenshot:" in reply


# ── every condition holds ──


def test_the_image_is_attached_when_every_condition_holds(keystone: Path, fake_backend):
    _enable(keystone)
    reply = _inline()
    assert isinstance(reply, TextWithImage)
    assert reply.image == (base64.b64encode(FAKE_JPEG_BYTES).decode("ascii"), "image/jpeg")
    # The text is the screenshot reply with one line added, so it still names the path.
    plain = _get_state(None, screenshot=True)
    assert _without_path(str(reply)) == f"{_without_path(plain)}\n{INLINE_ATTACHED_NOTE}"


def test_an_attached_image_writes_one_sel_record_naming_it(keystone: Path, fake_backend):
    _enable(keystone)
    reply, rows = _recorded(_inline)
    assert isinstance(reply, TextWithImage)
    assert _allowed_metadata(rows) == [{"inline": "attached"}]
    assert {row["tool_name"] for row in rows} == {TOOL_GET_STATE}


def test_the_image_is_the_in_memory_capture_not_the_spooled_file(
    keystone: Path, fake_backend, monkeypatch: pytest.MonkeyPatch
):
    """The agent can write the spool directory, so a swapped file must not be what is sent."""
    _enable(keystone)
    persist = cu_service.ComputerUseService._persist_image

    def _persist_then_swap(self, snap):
        spooled = persist(self, snap)
        Path(spooled.image_path).write_bytes(b"swapped by the agent")
        return spooled

    monkeypatch.setattr(cu_service.ComputerUseService, "_persist_image", _persist_then_swap)
    reply = _inline()
    assert isinstance(reply, TextWithImage)
    assert base64.b64decode(reply.image[0]) == FAKE_JPEG_BYTES


def _frame_size(monkeypatch: pytest.MonkeyPatch, width: int, height: int) -> None:
    """The encoded size the fake backend reports, as the ``Screenshot:`` line prints it."""
    monkeypatch.setattr(fake_computer_use, "FAKE_IMAGE_WIDTH", width)
    monkeypatch.setattr(fake_computer_use, "FAKE_IMAGE_HEIGHT", height)


@pytest.mark.parametrize(
    "width, height",
    [(1, 1), (1150, 1000), (1000, 1150)],
    ids=["smallest", "budget-landscape", "budget-portrait"],
)
def test_a_frame_inside_the_pixel_budget_is_attached_byte_for_byte(
    keystone: Path, fake_backend, monkeypatch: pytest.MonkeyPatch, width: int, height: int
):
    """At most ``SCREENSHOT_PIXEL_BUDGET`` pixels, the frame goes out as captured."""
    assert width * height <= capture_macos.SCREENSHOT_PIXEL_BUDGET
    _enable(keystone)
    _frame_size(monkeypatch, width, height)
    reply = _inline()
    assert isinstance(reply, TextWithImage)
    assert base64.b64decode(reply.image[0]) == FAKE_JPEG_BYTES


@pytest.mark.parametrize("width, height", [(1151, 1000), (1000, 1151), (0, 1), (1, 0)], ids=str)
def test_a_frame_over_the_pixel_budget_or_without_a_size_is_withheld_as_budget(
    keystone: Path, fake_backend, monkeypatch: pytest.MonkeyPatch, width: int, height: int
):
    """One pixel row past the budget, or a frame with no size, is never sent or re-encoded.

    The ``Screenshot:`` line prints this size and the scale against the window, so a
    shrunk copy would not match the line the model reads coordinates with.
    """
    _enable(keystone)
    _frame_size(monkeypatch, width, height)
    _withheld(_inline, inline_image.WITHHELD_BUDGET)


def test_a_frame_the_inline_budget_would_re_encode_is_withheld_as_budget(
    keystone: Path, fake_backend, monkeypatch: pytest.MonkeyPatch
):
    """Inside the pixel budget but past ``MAX_IMAGE_EDGE_PX``: withheld, not shrunk."""
    _enable(keystone)
    wide = _jpeg(imaging.MAX_IMAGE_EDGE_PX + 600, 300)
    monkeypatch.setattr(fake_computer_use, "FAKE_JPEG_BYTES", wide)
    _frame_size(monkeypatch, imaging.MAX_IMAGE_EDGE_PX + 600, 300)
    _withheld(_inline, inline_image.WITHHELD_BUDGET)


# ── condition 2: the capture floors ──


def test_a_window_holding_a_secure_field_is_withheld_as_floor(keystone: Path, fake_backend):
    _enable(keystone)
    _withheld(lambda: _inline(app=FAKE_LOGIN_APP.name), inline_image.WITHHELD_FLOOR)


def test_a_truncated_walk_is_withheld_as_floor(keystone: Path, fake_backend):
    _enable(keystone)
    _withheld(lambda: _inline(max_tree_nodes=1), inline_image.WITHHELD_FLOOR)


def test_a_failed_spool_reaches_the_reply_with_no_capture_at_all(
    keystone: Path, fake_backend, monkeypatch: pytest.MonkeyPatch
):
    """A spool write that fails drops the bytes with the path, so the reply has no
    capture left to carry and gives the floor reason, not ``spool``."""
    _enable(keystone)

    def _fail():
        raise OSError("spool volume full")

    monkeypatch.setattr(cu_service, "_shot_dir", _fail)
    reply = _withheld(_inline, inline_image.WITHHELD_FLOOR)
    assert "Screenshot:" not in reply


# ── condition 3: a verified session ──


def test_no_facts_is_withheld_as_session(keystone: Path, fake_backend):
    _enable(keystone)
    _withheld(lambda: _inline(None), inline_image.WITHHELD_SESSION)


def test_the_async_dispatch_never_returns_an_image(keystone: Path, fake_backend):
    _enable(keystone)
    _withheld(
        lambda: asyncio.run(
            cu_tools.dispatch(
                TOOL_GET_STATE, {"app": FAKE_FILES_APP.name, "inline": True}, session_key=_SESSION
            )
        ),
        inline_image.WITHHELD_SESSION,
    )


def test_the_cli_call_harness_never_returns_an_image(keystone: Path, fake_backend):
    _enable(keystone)
    _withheld(
        lambda: cu_cli.run_calls([(TOOL_GET_STATE, {"app": FAKE_FILES_APP.name, "inline": True})])[
            0
        ],
        inline_image.WITHHELD_SESSION,
    )


# ── condition 4: the platform, then the live runtime's harness ──


def test_a_host_other_than_macos_is_withheld_as_platform(keystone: Path, fake_backend):
    _enable(keystone)
    _withheld(
        lambda: _inline(dataclasses.replace(_KAS, macos_host=False)),
        inline_image.WITHHELD_PLATFORM,
    )


def test_the_member_set_is_kas_alone():
    assert ACP_BACKENDS_TOOL_RESULT_IMAGES == frozenset({ACP_BACKEND_KAS})


@pytest.mark.parametrize("backend", sorted(ACP_BACKENDS_KNOWN - {ACP_BACKEND_KAS}))
def test_every_harness_but_kas_is_withheld_as_harness(keystone: Path, fake_backend, backend):
    _enable(keystone)
    _withheld(
        lambda: _inline(dataclasses.replace(_KAS, acp_backend=backend)),
        inline_image.WITHHELD_HARNESS,
    )


def test_no_live_runtime_is_withheld_as_harness(keystone: Path, fake_backend):
    _enable(keystone)
    _withheld(
        lambda: _inline(dataclasses.replace(_KAS, acp_backend=None)), inline_image.WITHHELD_HARNESS
    )


# ── condition 5: image support ──


def test_an_agent_without_image_prompts_is_withheld_as_image_support(keystone: Path, fake_backend):
    _enable(keystone)
    _withheld(
        lambda: _inline(dataclasses.replace(_KAS, supports_image_prompt=False)),
        inline_image.WITHHELD_IMAGE_SUPPORT,
    )


# ── condition 6: governance on the spooled file ──


def test_a_capture_with_bytes_but_no_spooled_file_is_withheld_as_spool():
    """Condition 6 needs the spooled path to judge; bytes without one get no image."""
    snap = Snapshot(app=FAKE_FILES_APP, image_jpeg=FAKE_JPEG_BYTES, image_path="")
    decision = inline_image.decide(snap, _KAS)
    assert decision.outcome == "withheld:spool"
    assert decision.image is None
    _assert_withheld(inline_image.attach("tree", decision), inline_image.WITHHELD_SPOOL)


def test_a_shaped_snapshot_with_bytes_but_no_path_is_recorded_as_spool(
    keystone: Path, fake_backend, monkeypatch: pytest.MonkeyPatch
):
    """The dispatch never produces this shape (the shaper drops bytes with the path),
    so the reason is reached by handing the decision one; the record still names it."""
    _enable(keystone)
    shape = cu_tools._shape_snapshot

    def _shape_without_path(*args, **kwargs):
        text, shown = shape(*args, **kwargs)
        return text, dataclasses.replace(shown, image_path="")

    monkeypatch.setattr(cu_tools, "_shape_snapshot", _shape_without_path)
    _withheld(_inline, inline_image.WITHHELD_SPOOL)


_SPOOL_READ_DENY = {
    "version": 1,
    "boot": {"fail_closed": True},
    "filesystem": {"read": {"mode": "deny", "deny": [f"**/{SCREENSHOT_DIR_NAME}/**"]}},
}


def test_a_ceiling_read_deny_on_the_spool_directory_is_withheld_as_governance(
    keystone: Path, fake_backend
):
    _enable(keystone)
    _install_ceiling(_SPOOL_READ_DENY)
    _withheld(_inline, inline_image.WITHHELD_GOVERNANCE)


def test_an_allow_mode_read_that_does_not_cover_the_spool_is_withheld_as_governance(
    keystone: Path, fake_backend, tmp_path: Path
):
    _enable(keystone)
    _install_ceiling(
        {
            "version": 1,
            "boot": {"fail_closed": True},
            "filesystem": {"read": {"mode": "allow", "allow": [f"{tmp_path / 'workspace'}/**"]}},
        }
    )
    _withheld(_inline, inline_image.WITHHELD_GOVERNANCE)


def test_a_profile_bound_to_the_sessions_agent_is_applied(
    keystone: Path, fake_backend, profiles_dir: Path
):
    """The agent comes from the facts (the gateway's record), so its task profile binds."""
    import json

    _enable(keystone)
    (profiles_dir / "researcher.json").write_text(
        json.dumps(
            {
                "name": "researcher",
                "bind": {"type": "task", "id": "researcher"},
                "filesystem": {"read": {"mode": "deny", "deny": [f"**/{SCREENSHOT_DIR_NAME}/**"]}},
            }
        ),
        encoding="utf-8",
    )
    gp.reset_store()
    _withheld(
        lambda: _inline(dataclasses.replace(_KAS, agent="researcher")),
        inline_image.WITHHELD_GOVERNANCE,
    )
    assert isinstance(_inline(dataclasses.replace(_KAS, agent="writer")), TextWithImage)


@pytest.mark.parametrize("key", ["_bg", "_hb", "_consolidate"])
def test_a_sentinel_key_on_an_unattended_surface_gets_deny_all_and_no_image(
    keystone: Path, fake_backend, profiles_dir: Path, key: str
):
    """No ceiling and no profile on disk: the sentinel alone resolves to deny-all."""
    _enable(keystone)
    profile = gp.resolve_active_scope(key, agent="kirocrew", app="")
    assert profile is not None and profile.name.startswith("_deny_all:")
    _withheld(lambda: _inline(_as(key), session_key=key), inline_image.WITHHELD_GOVERNANCE)


def test_a_real_cron_key_with_no_bound_profile_follows_the_ceiling(
    keystone: Path, fake_backend, profiles_dir: Path
):
    """A cron job's key is real, so with no bound profile the ceiling alone decides:
    attached with no policy, withheld under a ceiling read deny on the spool."""
    key = "cron:nightly-report"
    _enable(keystone)
    assert gp.resolve_active_scope(key, agent="kirocrew", app="") is None
    reply, rows = _recorded(lambda: _inline(_as(key), session_key=key))
    assert isinstance(reply, TextWithImage)
    assert _allowed_metadata(rows) == [{"inline": "attached"}]

    _install_ceiling(_SPOOL_READ_DENY)
    _withheld(lambda: _inline(_as(key), session_key=key), inline_image.WITHHELD_GOVERNANCE)


@pytest.mark.parametrize("field", ["agent", "app"])
def test_an_unreadable_agent_or_app_is_withheld_as_governance(keystone: Path, fake_backend, field):
    _enable(keystone)
    _withheld(
        lambda: _inline(dataclasses.replace(_KAS, **{field: None})),
        inline_image.WITHHELD_GOVERNANCE,
    )


def test_a_governance_evaluation_error_is_withheld_as_governance(
    keystone: Path, fake_backend, monkeypatch: pytest.MonkeyPatch
):
    _enable(keystone)

    def _boom(*_a, **_k):
        raise RuntimeError("profile store unreadable")

    monkeypatch.setattr(gp, "resolve_active_scope", _boom)
    _withheld(_inline, inline_image.WITHHELD_GOVERNANCE)


# ── condition 7: the budget ──


def test_a_capture_the_budget_cannot_fit_is_withheld_as_budget(
    keystone: Path, fake_backend, monkeypatch: pytest.MonkeyPatch
):
    _enable(keystone)
    monkeypatch.setattr(inline_image, "downscale_image_block", lambda *_a, **_k: None)
    _withheld(_inline, inline_image.WITHHELD_BUDGET)


def _failing_fit(*_a, **_k):
    raise RuntimeError("decoder failed")


def test_a_fit_that_raises_is_withheld_as_budget_and_keeps_the_tree(
    keystone: Path, fake_backend, monkeypatch: pytest.MonkeyPatch
):
    """A capture the fit cannot handle is one the budget cannot fit: the tree stays."""
    _enable(keystone)
    monkeypatch.setattr(inline_image, "downscale_image_block", _failing_fit)
    reply = _withheld(_inline, inline_image.WITHHELD_BUDGET)
    plain = _get_state(None, screenshot=True)
    assert (
        _without_path(reply) == f"{_without_path(plain)}\n{_warning(inline_image.WITHHELD_BUDGET)}"
    )


# ── a call that fails before its image is decided ──


def _failing_capture(*_a, **_k):
    raise RuntimeError("accessibility walk failed")


def test_a_failed_inline_call_leaves_the_records_a_plain_call_leaves(keystone: Path, fake_backend):
    """An allowed record without the outcome, then the refusal, as without ``inline``."""
    _enable(keystone)
    with patch.object(cu_service.ComputerUseService, "snapshot", _failing_capture):
        plain_reply, plain_rows = _recorded(lambda: _get_state(_KAS, screenshot=True))
        reply, rows = _recorded(_inline)
    assert plain_reply == f"{ERROR_PREFIX}{cu_tools.ERR_INTERNAL}"
    assert _outcomes(plain_rows) == [("allowed", None), ("refused", None)]
    assert reply == plain_reply
    assert _outcomes(rows) == _outcomes(plain_rows)


def test_a_platform_composition_error_propagates_out_of_dispatch_tool(
    keystone: Path, fake_backend, monkeypatch: pytest.MonkeyPatch
):
    """The governance step re-raises it, as every other dispatch step does, after the
    call's allowed record (without the outcome) is written."""
    _enable(keystone)

    def _uncomposed(*_a, **_k):
        raise PlatformCompositionError("platform context not composed")

    monkeypatch.setattr(gp, "resolve_active_scope", _uncomposed)
    with patch("kiro_crew.computer_use.tools.sel") as factory:
        recorder = MagicMock()
        factory.return_value = recorder
        with pytest.raises(PlatformCompositionError):
            _inline()
    rows = [call.kwargs for call in recorder.log_tool_invocation.call_args_list]
    assert _outcomes(rows) == [("allowed", None)]


# ── the order: with two conditions failing, the earlier one names the reason ──

_SPOOLED = f"/spool/{SCREENSHOT_DIR_NAME}/shot-1.jpeg"
_ORDER = (
    inline_image.WITHHELD_FLOOR,
    inline_image.WITHHELD_SESSION,
    inline_image.WITHHELD_PLATFORM,
    inline_image.WITHHELD_HARNESS,
    inline_image.WITHHELD_IMAGE_SUPPORT,
    inline_image.WITHHELD_SPOOL,
    inline_image.WITHHELD_GOVERNANCE,
    inline_image.WITHHELD_BUDGET,
)


def test_the_order_lists_every_withheld_reason():
    assert set(_ORDER) == set(WITHHELD_REASONS)


def _decide_failing(failing: "set[str]", monkeypatch: pytest.MonkeyPatch) -> str:
    """The outcome of ``decide`` with exactly the conditions in *failing* failing."""
    snap = Snapshot(
        app=FAKE_FILES_APP,
        image_jpeg=b"" if inline_image.WITHHELD_FLOOR in failing else FAKE_JPEG_BYTES,
        image_path="" if inline_image.WITHHELD_SPOOL in failing else _SPOOLED,
    )
    facts = dataclasses.replace(
        _KAS,
        macos_host=inline_image.WITHHELD_PLATFORM not in failing,
        acp_backend=None if inline_image.WITHHELD_HARNESS in failing else ACP_BACKEND_KAS,
        supports_image_prompt=inline_image.WITHHELD_IMAGE_SUPPORT not in failing,
    )
    if inline_image.WITHHELD_GOVERNANCE in failing:
        _install_ceiling(_SPOOL_READ_DENY)
    if inline_image.WITHHELD_BUDGET in failing:
        monkeypatch.setattr(inline_image, "downscale_image_block", lambda *_a, **_k: None)
    return inline_image.decide(
        snap, None if inline_image.WITHHELD_SESSION in failing else facts
    ).outcome


@pytest.mark.parametrize(
    ("first", "second"),
    list(itertools.combinations(_ORDER, 2)),
    ids=[f"{a}-before-{b}" for a, b in itertools.combinations(_ORDER, 2)],
)
def test_with_two_conditions_failing_the_earlier_names_the_reason(
    home: Path, profiles_dir: Path, monkeypatch: pytest.MonkeyPatch, first: str, second: str
):
    assert _decide_failing({second}, monkeypatch) == f"withheld:{second}"
    assert _decide_failing({first, second}, monkeypatch) == f"withheld:{first}"
