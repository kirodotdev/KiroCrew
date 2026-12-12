"""``ctx.slack.link_thread`` (seam level 58): an app links its own thread to its own chat slot.

What is pinned, per ruling D7 A ("an app may link only a thread it posted to a slot it
owns") and the design of kirodotdev/KiroCrew#47506:

* the link reaches only a live slot the app owns, a thread the gateway recorded as the
  app's own post, in a configured channel, and asks the same governance a post asks, as
  the app, so a profile or a ceiling denial refuses it;
* it never hands over a thread another conversation holds;
* it is one transaction: recorded as the app's in the sandbox-hidden post store, staged
  where neither the inbound router nor the outbound mirror sees it, written, and only then
  published; a failed write leaves nothing behind;
* which app linked a thread lives only in that hidden store, so a field stripped from
  ``session_map.json`` or forged into it, with a restart between, changes nobody's rules;
* every turn mirrored into a thread an app linked asks the app's grant and governance
  again, so a revocation after the link holds, and a person's link is not held to them.
"""

from __future__ import annotations

import asyncio
import json
import threading
from types import SimpleNamespace
from typing import Any

import pytest

from kiro_crew.apps import app_slack_posts
from kiro_crew.apps import slack_sdk as slack
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

APP = "board-app"
OTHER_APP = "notes"
CHANNEL = "C0123456789"
OTHER_CHANNEL = "C0999999999"
TS = "1700000000.000100"
FOREIGN_TS = "1700000000.000999"
PERSON_TS = "1700000005.000500"
INSTALLED_AT = "2026-12-04T00:00:00Z"
KEY = f"{APP}-INV-7"


class _Rows:
    def __init__(self) -> None:
        self.rows: list[dict[str, Any]] = []

    def log_api_access(self, **kwargs: Any) -> None:
        self.rows.append(kwargs)


class _State:
    """The dashboard state as the seam reaches it: its slots and the awaitable link."""

    def __init__(self, slots: dict[str, Any] | None = None) -> None:
        self.slack_client = object()
        self._slot_map = slots or {}
        self.links: list[tuple[str, str, str, str]] = []

    def get_slot(self, key: str) -> Any:
        return self._slot_map.get(key)

    async def alink_slack(
        self, slot_name: str, thread_ts: str, channel_id: str, *, app: str
    ) -> None:
        self.links.append((slot_name, thread_ts, channel_id, app))


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path, _floor_monkeypatch, sel_private_root):
    """Every test writes its post, link and session records into its own data home."""
    _floor_monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    (tmp_path / "home" / "config.json").write_text("{}", encoding="utf-8")


@pytest.fixture(autouse=True)
def installed(_floor_monkeypatch) -> dict[str, str]:
    """Each app's install record, as ``_installed_at`` reads it."""
    record = {APP: INSTALLED_AT, OTHER_APP: INSTALLED_AT}
    _floor_monkeypatch.setattr(app_slack_posts, "_installed_at", lambda app: record.get(app, ""))
    return record


@pytest.fixture()
def rows(monkeypatch) -> list[dict[str, Any]]:
    sink = _Rows()
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: sink)
    return sink.rows


@pytest.fixture()
def granted(monkeypatch) -> dict[str, Any]:
    """The grant holds and ``CHANNEL`` is configured; governance answers what is planted."""
    state: dict[str, Any] = {
        "refusal": "",
        "denied_scopes": set(),
        "app_denied_scopes": set(),
        "vets": [],
    }
    monkeypatch.setattr(slack, "grant_refusal", lambda _app: state["refusal"])

    def _vet_and_audit(scope: str, value: str, **kwargs: Any) -> Any:
        state["vets"].append((scope, value, kwargs))
        denied = (scope, value) in state["denied_scopes"] or (
            kwargs.get("app") == APP and (scope, value) in state["app_denied_scopes"]
        )
        return SimpleNamespace(permitted=not denied)

    monkeypatch.setattr("kiro_crew.platform.governance_profiles.vet_and_audit", _vet_and_audit)
    monkeypatch.setattr(slack, "configured_channels", lambda: frozenset({CHANNEL}))
    return state


def _sdk(state: Any = None) -> slack.AppSlackSDK:
    return slack.AppSlackSDK(APP, http_app={"state": state} if state is not None else {})


def _run(coro: Any) -> Any:
    return asyncio.run(asyncio.wait_for(coro, FALLBACK_TIMEOUT_SECS))


def _refused(coro: Any) -> str:
    with pytest.raises(slack.AppSlackRefused) as caught:
        _run(coro)
    return caught.value.code


def _own_slot() -> Any:
    return SimpleNamespace(_app=APP)


# ── the seam's checks ───────────────────────────────────────────────────────


def test_a_thread_links_only_to_a_live_slot_the_app_owns(granted, rows) -> None:
    app_slack_posts.record(APP, CHANNEL, TS)
    state = _State({KEY: _own_slot(), "notes-1": SimpleNamespace(_app=OTHER_APP)})
    _run(_sdk(state).link_thread(KEY, CHANNEL, TS))
    assert state.links == [(KEY, TS, CHANNEL, APP)]
    assert rows[-1]["operation"] == "slack_link_thread" and rows[-1]["outcome"] == "allowed"
    assert rows[-1]["caller"] == f"app:{APP}"
    for slot_key in ("notes-1", f"{APP}-INV-8"):
        assert _refused(_sdk(state).link_thread(slot_key, CHANNEL, TS)) == slack.NOT_OWN_SLOT
        assert rows[-1]["outcome"] == "denied" and rows[-1]["error"] == slack.NOT_OWN_SLOT
    assert state.links == [(KEY, TS, CHANNEL, APP)]


def test_a_thread_the_app_did_not_post_is_never_linked(granted, rows) -> None:
    state = _State({KEY: _own_slot()})
    assert _refused(_sdk(state).link_thread(KEY, CHANNEL, FOREIGN_TS)) == slack.NOT_OWN_MESSAGE
    app_slack_posts.record(OTHER_APP, CHANNEL, FOREIGN_TS)
    assert _refused(_sdk(state).link_thread(KEY, CHANNEL, FOREIGN_TS)) == slack.NOT_OWN_MESSAGE
    app_slack_posts.record(APP, CHANNEL, TS)
    assert _refused(_sdk(state).link_thread(KEY, OTHER_CHANNEL, TS)) == (
        slack.CHANNEL_NOT_CONFIGURED
    )
    assert state.links == []
    assert app_slack_posts.link_owner(TS) is None


@pytest.mark.parametrize(
    "where", ["denied_scopes", "app_denied_scopes"], ids=["ceiling", "profile"]
)
@pytest.mark.parametrize(
    "denied",
    [("capabilities.messaging", ""), ("channels", "slack")],
    ids=["messaging", "slack-channel"],
)
def test_a_link_is_refused_under_a_profile_or_ceiling_denial(granted, rows, where, denied) -> None:
    """A link sends the slot's turns into the thread, so a denial refuses it before it links."""
    app_slack_posts.record(APP, CHANNEL, TS)
    state = _State({KEY: _own_slot()})
    granted[where] = {denied}
    assert _refused(_sdk(state).link_thread(KEY, CHANNEL, TS)) == slack.CHANNEL_NOT_PERMITTED
    assert state.links == [] and app_slack_posts.link_owner(TS) is None
    assert rows[-1]["operation"] == "slack_link_thread" and rows[-1]["outcome"] == "denied"
    assert granted["vets"] and all(kwargs.get("app") == APP for _, _, kwargs in granted["vets"])
    assert granted["vets"][0][2]["tool_name"] == "slack_link_thread"


def test_an_allowed_link_asks_what_a_post_asks_as_the_app(granted, rows) -> None:
    app_slack_posts.record(APP, CHANNEL, TS)
    state = _State({KEY: _own_slot()})
    _run(_sdk(state).link_thread(KEY, CHANNEL, TS))
    scopes = [(scope, value) for scope, value, _ in granted["vets"]]
    assert scopes == [("capabilities.messaging", ""), ("channels", "slack")]
    assert all(kwargs.get("app") == APP for _, _, kwargs in granted["vets"])


@pytest.mark.parametrize("refusal", [slack.NOT_DECLARED, slack.NOT_APPROVED, slack.NOT_ENABLED])
def test_every_grant_refusal_refuses_the_link(granted, rows, refusal) -> None:
    app_slack_posts.record(APP, CHANNEL, TS)
    state = _State({KEY: _own_slot()})
    granted["refusal"] = refusal
    assert _refused(_sdk(state).link_thread(KEY, CHANNEL, TS)) == refusal
    assert state.links == [] and rows[-1]["outcome"] == "denied"


@pytest.mark.parametrize(
    "args",
    [("", CHANNEL, TS), ("x" * 257, CHANNEL, TS), (KEY, "nope", TS), (KEY, CHANNEL, "nope")],
    ids=["empty-key", "long-key", "channel", "ts"],
)
def test_a_malformed_link_is_refused(granted, rows, args) -> None:
    state = _State({KEY: _own_slot()})
    assert _refused(_sdk(state).link_thread(*args)) == slack.INVALID_ARGUMENT
    assert state.links == []


def test_no_dashboard_state_is_unavailable_with_a_failed_row(granted, rows) -> None:
    app_slack_posts.record(APP, CHANNEL, TS)
    with pytest.raises(slack.AppSlackUnavailable):
        _run(_sdk().link_thread(KEY, CHANNEL, TS))
    assert rows[-1]["outcome"] == "failed" and rows[-1]["error"] == slack.SLACK_UNAVAILABLE


@pytest.mark.parametrize(
    "raised, code",
    [
        ("SlackThreadTaken", slack.THREAD_LINKED),
        ("SlackChannelAgentMismatch", slack.CHANNEL_AGENT_MISMATCH),
        ("LinkLimitReached", slack.LINK_LIMIT),
    ],
)
def test_the_dashboard_refusals_reach_the_app_as_codes(granted, rows, raised, code) -> None:
    from kiro_crew.dashboard import state as dashboard_state

    cls = getattr(dashboard_state, raised, None) or getattr(app_slack_posts, raised)

    class _Refusing(_State):
        async def alink_slack(
            self, slot_name: str, thread_ts: str, channel_id: str, *, app: str
        ) -> None:
            raise cls("refused")

    app_slack_posts.record(APP, CHANNEL, TS)
    assert _refused(_sdk(_Refusing({KEY: _own_slot()})).link_thread(KEY, CHANNEL, TS)) == code
    assert rows[-1]["outcome"] == "denied" and rows[-1]["error"] == code


# ── the hidden record of which app linked a thread ──────────────────────────


def test_the_link_record_names_the_thread_by_its_timestamp_alone() -> None:
    assert app_slack_posts.link_owner(TS) is None
    assert app_slack_posts.record_link(APP, CHANNEL, TS) is True
    assert app_slack_posts.record_link(APP, CHANNEL, TS) is False
    # Whatever channel a binding names, the thread is the app's.
    assert app_slack_posts.link_owner(TS) == (APP, True)
    assert app_slack_posts.link_owner(PERSON_TS) is None
    path = app_slack_posts._links_path(APP)
    assert path.name == f"{APP}.links.json" and path.parent.parent.name == "member-records"
    app_slack_posts.forget_link(APP, CHANNEL, TS)
    assert app_slack_posts.link_owner(TS) is None


def test_an_uninstall_keeps_the_link_and_an_earlier_install_withholds(
    granted, rows, installed
) -> None:
    app_slack_posts.record(APP, CHANNEL, TS)
    app_slack_posts.record_link(APP, CHANNEL, TS)
    app_slack_posts.forget_app(APP)
    assert not app_slack_posts._path(APP).exists()
    assert app_slack_posts.link_owner(TS) == (APP, True)
    installed[APP] = "2026-12-05T00:00:00Z"
    assert app_slack_posts.link_owner(TS) == (APP, False)
    assert slack.linked_thread_refusal(CHANNEL, TS)
    assert rows[-1]["caller"] == f"app:{APP}" and rows[-1]["operation"] == "slack_mirror"
    assert granted["vets"] == []


def test_an_unreadable_links_file_is_never_replaced_and_withholds(granted, rows) -> None:
    app_slack_posts.record_link(APP, CHANNEL, TS)
    path = app_slack_posts._links_path(APP)
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError):
        app_slack_posts.record_link(APP, CHANNEL, FOREIGN_TS)
    assert path.read_text(encoding="utf-8") == "{not json"
    # Neither the thread on record nor any other is known to be a person's now.
    for ts in (TS, PERSON_TS):
        assert slack.linked_thread_refusal(CHANNEL, ts).startswith("link record unreadable")
        assert rows[-1]["caller"] == "app_slack" and rows[-1]["outcome"] == "denied"


def test_two_apps_naming_one_thread_withhold(granted, rows) -> None:
    app_slack_posts.record_link(APP, CHANNEL, TS)
    app_slack_posts.record_link(OTHER_APP, OTHER_CHANNEL, TS)
    with pytest.raises(ValueError):
        app_slack_posts.link_owner(TS)
    assert slack.linked_thread_refusal(CHANNEL, TS)


def test_the_links_file_holds_a_bounded_set(monkeypatch) -> None:
    monkeypatch.setattr(app_slack_posts, "MAX_LINKS", 2)
    app_slack_posts.record_link(APP, CHANNEL, "1700000001.000100")
    app_slack_posts.record_link(APP, CHANNEL, "1700000002.000100")
    with pytest.raises(app_slack_posts.LinkLimitReached):
        app_slack_posts.record_link(APP, CHANNEL, "1700000003.000100")
    # A thread already on record is no new one.
    assert app_slack_posts.record_link(APP, CHANNEL, "1700000002.000100") is False
    assert app_slack_posts.link_owner("1700000003.000100") is None


# ── the dashboard's transaction ─────────────────────────────────────────────


def _dashboard(monkeypatch, *, inline_write_fails: bool = True) -> tuple[Any, Any, Any]:
    """A dashboard state over a real session map, with slot ``a-1`` not linked yet."""
    from kiro_crew.session_map import SessionMap

    sessions = SessionMap()
    sessions.set_slack_link("slack:other", FOREIGN_TS, CHANNEL)
    if inline_write_fails:
        monkeypatch.setattr(sessions, "_write", lambda: pytest.fail("the map was written inline"))
    monkeypatch.setattr(
        "kiro_crew.slack.code_channels.binding.check_anchor_handoff", lambda ts, slot: None
    )
    monkeypatch.setattr(
        "kiro_crew.dashboard.chat_utils.effective_session_key", lambda slot: f"dashboard:{slot.n}"
    )

    async def _no_record(_key: str) -> None:
        return None

    monkeypatch.setattr("kiro_crew.slack.handler.read_link_record", _no_record)
    monkeypatch.setattr(
        "kiro_crew.slack.handler.link_agent_mismatch", lambda channel, slot, record: None
    )
    slot = SimpleNamespace(
        n=1, _app=APP, _slack_linked=False, _slack_thread_ts="", _slack_channel=""
    )
    state = SimpleNamespace(
        _slots={"a-1": slot},
        _slack_to_slot={},
        _slack_link_locks={},
        sessions=sessions,
        pushed=[],
    )
    state.get_slot = lambda name: state._slots.get(name)
    state.push_slots_update = lambda: state.pushed.append(1)
    return state, sessions, slot


def _alink(state: Any, slot_name: str = "a-1", ts: str = TS) -> Any:
    from kiro_crew.dashboard.state_parts import slot_directory

    return slot_directory.alink_slack(state, slot_name, ts, CHANNEL, app=APP)


def test_a_pending_link_is_invisible_both_ways_until_its_write_lands(monkeypatch) -> None:
    """``alink_slack`` records the app, writes in a worker thread, and routes only after."""
    state, sessions, slot = _dashboard(monkeypatch)
    real_write = sessions._write_payload
    seen: list[dict[str, Any]] = []

    def _recorded(payload: str, seq: int) -> None:
        seen.append(
            {
                "thread": threading.current_thread().name,
                "dashboard": state._slack_to_slot.get(TS),
                # What an inbound reply in the thread would resolve to while the write
                # runs, and what a turn's outbound mirror would post to.
                "inbound": sessions.get_session_for_thread(TS),
                "outbound": sessions.get_slack_link("dashboard:1"),
                "provenance": app_slack_posts.link_owner(TS),
                "payload": payload,
            }
        )
        real_write(payload, seq)

    monkeypatch.setattr(sessions, "_write_payload", _recorded)

    async def _scenario() -> str:
        await _alink(state)
        return threading.current_thread().name

    loop_thread = _run(_scenario())
    assert seen and all(row["thread"] != loop_thread for row in seen)
    assert all(row["dashboard"] is None and row["inbound"] is None for row in seen)
    assert all(row["outbound"] == (None, None) for row in seen)
    # The app's record was on disk before the binding was written.
    assert all(row["provenance"] == (APP, True) for row in seen)
    written = json.loads(seen[-1]["payload"])["dashboard:1"]
    assert written["slack_thread_ts"] == TS and written["slack_channel_id"] == CHANNEL
    # The session map says nothing about who made the link.
    assert APP not in seen[-1]["payload"]
    assert state._slack_to_slot[TS] == "a-1" and slot._slack_linked is True
    assert sessions.get_slack_link("dashboard:1") == (TS, CHANNEL)
    assert sessions.get_session_for_thread(TS) == "dashboard:1"
    assert state.pushed == [1] and sessions._staged_slack_links == {}


def test_a_failed_flush_leaves_nothing_behind(monkeypatch) -> None:
    """Nothing routes, mirrors or is written; the app's record of its own thread stays."""
    state, sessions, slot = _dashboard(monkeypatch)

    def _disk_full(payload: str, seq: int) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(sessions, "_write_payload", _disk_full)
    with pytest.raises(OSError):
        _run(_alink(state))
    assert state._slack_to_slot == {} and state.pushed == [] and slot._slack_linked is False
    assert sessions._staged_slack_links == {}
    assert sessions.get_slack_link("dashboard:1") == (None, None)
    assert sessions.get_session_for_thread(TS) is None
    assert sessions.get_slack_link("slack:other") == (FOREIGN_TS, CHANNEL)
    # A write may have carried the claim, so the record stays: no binding ever stands
    # without it, and it governs only the app's own post, which nothing now holds.
    assert app_slack_posts.link_owner(TS) == (APP, True)
    # The next write carries no trace of it.
    payloads: list[str] = []
    monkeypatch.setattr(sessions, "_write_payload", lambda payload, seq: payloads.append(payload))
    sessions.flush()
    assert payloads and "dashboard:1" not in json.loads(payloads[-1])


def test_the_dashboard_link_never_hands_a_thread_over(monkeypatch) -> None:
    from kiro_crew.dashboard.state_parts import slot_directory

    state, sessions, slot = _dashboard(monkeypatch)
    with pytest.raises(slot_directory.SlackThreadTaken):
        _run(_alink(state, ts=FOREIGN_TS))
    state._slack_to_slot[TS] = "a-2"
    with pytest.raises(slot_directory.SlackThreadTaken):
        _run(_alink(state))
    assert sessions.get_slack_link("slack:other") == (FOREIGN_TS, CHANNEL)
    assert slot._slack_linked is False and state.pushed == []
    assert app_slack_posts.link_owner(FOREIGN_TS) is None


def test_a_channel_pinned_to_another_agent_links_nothing(monkeypatch) -> None:
    from kiro_crew.dashboard.state_parts import slot_directory

    state, sessions, slot = _dashboard(monkeypatch)
    monkeypatch.setattr(
        "kiro_crew.slack.handler.link_agent_mismatch", lambda channel, slot, record: "ops-bot"
    )
    with pytest.raises(slot_directory.SlackChannelAgentMismatch):
        _run(_alink(state))
    assert sessions.get_slack_link("dashboard:1") == (None, None)
    assert state._slack_to_slot == {} and state.pushed == []
    assert app_slack_posts.link_owner(TS) is None


@pytest.mark.parametrize("rival", ["dashboard:1", "slack:1700000000.000100"])
def test_a_link_written_meanwhile_is_kept_and_this_claim_dropped(monkeypatch, rival) -> None:
    """Another writer links the session, or the thread, while this claim is being written."""
    from kiro_crew.dashboard.state_parts import slot_directory

    state, sessions, slot = _dashboard(monkeypatch)
    real_aflush = sessions.aflush
    newer = "1700000002.000300" if rival == "dashboard:1" else TS

    async def _connect_lands_meanwhile() -> None:
        await real_aflush()
        sessions.set_slack_link(rival, newer, CHANNEL)

    monkeypatch.setattr(sessions, "aflush", _connect_lands_meanwhile)
    with pytest.raises(slot_directory.SlackThreadTaken):
        _run(_alink(state))
    assert sessions.get_slack_link(rival) == (newer, CHANNEL)
    assert sessions._staged_slack_links == {}
    assert state._slack_to_slot == {} and state.pushed == []
    # The claim was on disk, so the record stays.
    assert app_slack_posts.link_owner(TS) == (APP, True)


def test_a_link_superseded_after_its_write_keeps_its_record(monkeypatch) -> None:
    """The slot closes while the claim is written: a restart from that write finds the record."""
    state, sessions, slot = _dashboard(monkeypatch)
    real_aflush = sessions.aflush
    real_write = sessions._write_payload
    payloads: list[str] = []

    def _recorded(payload: str, seq: int) -> None:
        payloads.append(payload)
        real_write(payload, seq)

    async def _slot_closes_meanwhile() -> None:
        await real_aflush()
        state._slots.pop("a-1")

    monkeypatch.setattr(sessions, "_write_payload", _recorded)
    monkeypatch.setattr(sessions, "aflush", _slot_closes_meanwhile)
    with pytest.raises(RuntimeError):
        _run(_alink(state))
    assert json.loads(payloads[0])["dashboard:1"]["slack_thread_ts"] == TS
    assert sessions.get_slack_link("dashboard:1") == (None, None)
    assert state._slack_to_slot == {} and state.pushed == []
    assert app_slack_posts.link_owner(TS) == (APP, True)


def test_the_record_is_on_disk_before_the_binding_is_staged(monkeypatch) -> None:
    state, sessions, slot = _dashboard(monkeypatch)
    synced: list[dict[str, Any]] = []
    real_sync = app_slack_posts.fsync_dir

    def _sync(path: Any, **kwargs: Any) -> None:
        synced.append(dict(sessions._staged_slack_links))
        real_sync(path, **kwargs)

    monkeypatch.setattr(app_slack_posts, "fsync_dir", _sync)
    _run(_alink(state))
    assert synced == [{}]
    assert sessions.get_slack_link("dashboard:1") == (TS, CHANNEL)


def test_two_links_of_one_thread_leave_one_owner(monkeypatch) -> None:
    from kiro_crew.dashboard.state_parts import slot_directory

    state, sessions, slot = _dashboard(monkeypatch)
    other = SimpleNamespace(
        n=2, _app=APP, _slack_linked=False, _slack_thread_ts="", _slack_channel=""
    )
    state._slots["a-2"] = other

    async def _race() -> list[Any]:
        return await asyncio.gather(_alink(state), _alink(state, "a-2"), return_exceptions=True)

    first, second = _run(_race())
    assert first is None and isinstance(second, slot_directory.SlackThreadTaken)
    assert state._slack_to_slot[TS] == "a-1" and slot._slack_linked is True
    assert other._slack_linked is False
    assert sessions.get_slack_link("dashboard:1") == (TS, CHANNEL)
    assert sessions.get_slack_link("dashboard:2") == (None, None)
    # The refused link did not take the winner's record with it.
    assert app_slack_posts.link_owner(TS) == (APP, True)


def test_an_identical_link_writes_nothing_and_only_routes_the_slot(monkeypatch) -> None:
    state, sessions, slot = _dashboard(monkeypatch)
    _run(_alink(state))
    assert state.pushed == [1]

    async def _failing_flush() -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(sessions, "aflush", _failing_flush)
    # The same link again: nothing to write, nothing routed anew.
    _run(_alink(state))
    assert state.pushed == [1]
    # The binding stands in the map but not on the dashboard (as after a restart): the
    # call writes no binding, so it needs no flush, and routes the slot.
    state._slack_to_slot.clear()
    slot._slack_linked, slot._slack_thread_ts, slot._slack_channel = False, "", ""
    _run(_alink(state))
    assert sessions.get_slack_link("dashboard:1") == (TS, CHANNEL)
    assert state._slack_to_slot[TS] == "a-1" and state.pushed == [1, 1]
    assert app_slack_posts.link_owner(TS) == (APP, True)


def test_a_staged_link_never_takes_a_thread_or_a_linked_session(monkeypatch) -> None:
    from kiro_crew.session_map import SessionMap

    sessions = SessionMap()
    monkeypatch.setattr(sessions, "_write", lambda: None)
    sessions.set_slack_link("dashboard:2", FOREIGN_TS, CHANNEL)
    assert sessions.stage_slack_link("dashboard:1", FOREIGN_TS, CHANNEL) == ""
    assert sessions.stage_slack_link("dashboard:2", TS, CHANNEL) == ""
    nonce = sessions.stage_slack_link("dashboard:1", TS, CHANNEL)
    # A second claim on the staged thread, or on the staged session, is refused too.
    assert nonce and sessions.stage_slack_link("dashboard:3", TS, CHANNEL) == ""
    assert sessions.stage_slack_link("dashboard:1", "1700000003.000400", CHANNEL) == ""
    assert sessions.get_session_for_thread(TS) is None
    assert sessions.get_slack_link("dashboard:1") == (None, None)
    assert sessions.commit_slack_link("dashboard:1", "not-the-nonce") is False
    sessions.drop_slack_link_claim("dashboard:1", nonce)
    assert sessions.commit_slack_link("dashboard:1", nonce) is False
    assert sessions.get_slack_link("dashboard:1") == (None, None)


# ── whose rules a linked thread answers to ──────────────────────────────────


def _withheld(channel: str, ts: str) -> bool:
    from kiro_crew.dashboard import chat_runner

    return bool(_run(chat_runner.app_link_withheld(channel, ts)))


def _app_link() -> None:
    app_slack_posts.record(APP, CHANNEL, TS)
    app_slack_posts.record_link(APP, CHANNEL, TS)


def test_a_binding_is_withheld_once_governance_revokes_the_apps_link(granted, rows) -> None:
    """The link was allowed when made; a denial after it stops every turn mirrored there."""
    _app_link()
    assert _withheld(CHANNEL, TS) is False
    assert [(s, v) for s, v, _ in granted["vets"]] == [
        ("capabilities.messaging", ""),
        ("channels", "slack"),
    ]
    assert all(kwargs.get("app") == APP for _, _, kwargs in granted["vets"])
    for where, denied in (
        ("app_denied_scopes", ("capabilities.messaging", "")),
        ("denied_scopes", ("channels", "slack")),
    ):
        granted["denied_scopes"], granted["app_denied_scopes"] = set(), set()
        granted[where] = {denied}
        assert _withheld(CHANNEL, TS) is True
        assert rows[-1]["operation"] == "slack_mirror" and rows[-1]["outcome"] == "denied"
        assert rows[-1]["caller"] == f"app:{APP}"
    granted["denied_scopes"], granted["app_denied_scopes"] = set(), set()
    granted["refusal"] = slack.NOT_ENABLED
    assert _withheld(CHANNEL, TS) is True
    granted["refusal"] = ""
    assert _withheld(OTHER_CHANNEL, TS) is True


def test_a_persons_link_is_not_held_to_the_apps_rules(granted, rows) -> None:
    _app_link()
    granted["refusal"] = slack.NOT_ENABLED
    granted["app_denied_scopes"] = {("capabilities.messaging", "")}
    assert _withheld(CHANNEL, PERSON_TS) is False
    assert _withheld(CHANNEL, "") is False
    assert granted["vets"] == [] and rows == []


def test_the_dispatch_verdicts_cover_the_mirror_and_the_approval_prompt(granted, rows) -> None:
    from kiro_crew.dashboard import chat_runner
    from kiro_crew.session_map import SessionMap

    _app_link()
    granted["refusal"] = slack.NOT_ENABLED
    sessions = SessionMap()
    sessions.set_slack_link("dashboard:1", TS, CHANNEL)
    state = SimpleNamespace(sessions=sessions)
    # The slot's own thread differs from the session's (it is read by the approval leg).
    slot = SimpleNamespace(_slack_thread_ts=PERSON_TS, _slack_channel=CHANNEL)
    verdicts = _run(chat_runner.app_link_verdicts(state, slot, "dashboard:1"))
    assert verdicts == {(TS, CHANNEL): True, (PERSON_TS, CHANNEL): False}
    turn = SimpleNamespace(_slack_link_verdicts=verdicts)

    def _approval(thread_ts: str) -> bool:
        target = SimpleNamespace(_slack_thread_ts=thread_ts, _slack_channel=CHANNEL)
        return bool(_run(chat_runner.slack_approval_withheld(turn, target)))

    assert _approval(PERSON_TS) is False and _approval(TS) is True
    assert _approval("") is False
    # No link at all asks nothing.
    unlinked = SimpleNamespace(sessions=SessionMap())
    assert _run(chat_runner.app_link_verdicts(unlinked, SimpleNamespace(), "dashboard:9")) == {}


def test_a_thread_linked_after_dispatch_is_asked_at_prompt_time(granted, rows) -> None:
    """No verdict covers it: a person's thread prompts as before, an app's is held to its rules."""
    from kiro_crew.dashboard import chat_runner

    turn = SimpleNamespace(_slack_link_verdicts={})

    def _approval(thread_ts: str) -> bool:
        target = SimpleNamespace(_slack_thread_ts=thread_ts, _slack_channel=CHANNEL)
        return bool(_run(chat_runner.slack_approval_withheld(turn, target)))

    assert _approval(PERSON_TS) is False and granted["vets"] == []
    _app_link()
    assert _approval(PERSON_TS) is False
    assert _approval(TS) is False and granted["vets"]
    granted["refusal"] = slack.NOT_ENABLED
    assert _approval(TS) is True
    assert rows[-1]["operation"] == "slack_mirror" and rows[-1]["caller"] == f"app:{APP}"
    # A links file that cannot be read says nothing about any thread: both withhold.
    app_slack_posts._links_path(APP).write_text("{not json", encoding="utf-8")
    assert _approval(PERSON_TS) is True and _approval(TS) is True


def _rebind_during_the_first_ask(monkeypatch, slot: Any, to: tuple[str, str]) -> list[str]:
    """The slot is rebound to *to* while the first app-link ask is still out."""
    from kiro_crew.dashboard import chat_runner

    real = chat_runner.app_link_withheld
    asked: list[str] = []

    async def _ask(channel_id: Any, thread_ts: Any) -> bool:
        answer = await real(channel_id, thread_ts)
        if not asked:
            slot._slack_thread_ts, slot._slack_channel = to
        asked.append(str(thread_ts))
        return answer

    monkeypatch.setattr(chat_runner, "app_link_withheld", _ask)
    return asked


def test_a_prompt_destination_that_moves_during_its_ask_is_asked_again(
    granted, rows, monkeypatch
) -> None:
    """A person's thread is asked; meanwhile the slot moves to a revoked app's thread."""
    from kiro_crew.dashboard import chat_runner

    _app_link()
    granted["refusal"] = slack.NOT_ENABLED
    slot = SimpleNamespace(_slack_thread_ts=PERSON_TS, _slack_channel=CHANNEL)
    asked = _rebind_during_the_first_ask(monkeypatch, slot, (TS, CHANNEL))
    turn = SimpleNamespace(_slack_link_verdicts={})
    assert _run(chat_runner.slack_approval_withheld(turn, slot)) is True
    assert asked == [PERSON_TS, TS]


def test_a_mirror_destination_that_moves_during_dispatch_is_asked_again(
    granted, rows, monkeypatch
) -> None:
    from kiro_crew.dashboard import chat_runner

    _app_link()
    granted["refusal"] = slack.NOT_ENABLED
    slot = SimpleNamespace(_slack_thread_ts=PERSON_TS, _slack_channel=CHANNEL)
    asked = _rebind_during_the_first_ask(monkeypatch, slot, (TS, CHANNEL))
    state = SimpleNamespace(sessions=None)
    verdicts = _run(chat_runner.app_link_verdicts(state, slot, "dashboard:1"))
    # The destination the slot holds when the vet returns is answered, and withheld.
    assert verdicts[(slot._slack_thread_ts, slot._slack_channel)] is True
    assert asked == [PERSON_TS, TS]


def _linked_mid_turn(monkeypatch, thread_ts: str) -> None:
    """The dispatch runs with the slot unlinked; the slot is linked to *thread_ts* right after."""
    from kiro_crew.dashboard import chat_runner

    async def _dispatch_then_link(state: Any, slot: Any, session_key: str) -> dict[str, bool]:
        verdicts = await real(state, slot, session_key)
        slot._slack_linked, slot._slack_channel, slot._slack_thread_ts = True, CHANNEL, thread_ts
        return verdicts

    real = chat_runner.app_link_verdicts
    monkeypatch.setattr(chat_runner, "app_link_verdicts", _dispatch_then_link)


def _approval_turn(tmp_path, mirror: Any, *, answer: bool) -> Any:
    from unittest.mock import AsyncMock, MagicMock, patch

    from dashboard_approval_helpers import (
        _answer_approval,
        _complete_event,
        _context_builder,
        _make_slot,
        _make_state,
        _patch_stats,
        _permission_event,
        _set_stream,
    )

    from kiro_crew.dashboard import chat_runner
    from kiro_crew.dashboard.chat import _run_chat

    async def _scenario() -> Any:
        state, client = _make_state(tmp_path, context_builder=_context_builder())
        state.slack_client = AsyncMock()
        state.sessions.get_slack_link = MagicMock(return_value=("", ""))
        slot = _make_slot()
        _set_stream(client, [_permission_event(), _complete_event()])
        with _patch_stats(), patch.object(chat_runner, "post_linked_approval", mirror):
            if answer:
                await asyncio.gather(
                    _run_chat(state, slot, "hello"), _answer_approval(slot, "req-1", "rejected")
                )
            else:
                await _run_chat(state, slot, "hello")
        return slot

    return _run(_scenario())


def test_a_thread_a_person_links_mid_turn_still_takes_that_turns_prompt(
    tmp_path, granted, rows, monkeypatch
) -> None:
    from unittest.mock import AsyncMock

    _app_link()
    granted["refusal"] = slack.NOT_ENABLED
    _linked_mid_turn(monkeypatch, PERSON_TS)
    # A failed post auto-rejects the card, which ends the turn without an answer.
    mirror = AsyncMock(return_value=None)
    slot = _approval_turn(tmp_path, mirror, answer=False)
    mirror.assert_awaited_once()
    assert mirror.await_args.args[1:3] == (CHANNEL, PERSON_TS)
    assert slot._slack_thread_ts == PERSON_TS
    assert not any(r.get("operation") == "slack_mirror" for r in rows)


def test_a_thread_an_app_links_mid_turn_is_held_to_the_apps_rules(
    tmp_path, granted, rows, monkeypatch
) -> None:
    from unittest.mock import AsyncMock

    _app_link()
    granted["refusal"] = slack.NOT_ENABLED
    _linked_mid_turn(monkeypatch, TS)
    mirror = AsyncMock(return_value=None)
    _approval_turn(tmp_path, mirror, answer=True)
    mirror.assert_not_awaited()
    assert any(r["operation"] == "slack_mirror" and r["outcome"] == "denied" for r in rows)


def _restart() -> Any:
    from kiro_crew.session_map import SessionMap

    return SessionMap()


def _rewrite_map(edit: Any) -> None:
    from kiro_crew.config.paths import config_dir
    from kiro_crew.session_map import SESSION_MAP_FILENAME

    path = config_dir() / SESSION_MAP_FILENAME
    data = json.loads(path.read_text(encoding="utf-8"))
    edit(data)
    path.write_text(json.dumps(data), encoding="utf-8")


def _linked_and_written(monkeypatch) -> Any:
    """The app's link made through the dashboard, and the session map written to disk."""
    state, sessions, _slot = _dashboard(monkeypatch, inline_write_fails=False)
    _run(_alink(state))
    sessions.flush()
    return sessions


def test_stripped_provenance_and_a_restart_still_govern_the_link_as_the_apps(
    granted, rows, monkeypatch
) -> None:
    app_slack_posts.record(APP, CHANNEL, TS)
    _linked_and_written(monkeypatch)

    def _strip(data: dict[str, Any]) -> None:
        entry = data["dashboard:1"]
        for field in list(entry):
            if field not in ("sid", "slack_thread_ts", "slack_channel_id"):
                del entry[field]

    _rewrite_map(_strip)
    restarted = _restart()
    assert restarted.get_slack_link("dashboard:1") == (TS, CHANNEL)
    assert _withheld(CHANNEL, TS) is False
    assert granted["vets"] and all(kwargs.get("app") == APP for _, _, kwargs in granted["vets"])
    granted["refusal"] = slack.NOT_ENABLED
    assert _withheld(CHANNEL, TS) is True
    assert rows[-1]["operation"] == "slack_mirror" and rows[-1]["caller"] == f"app:{APP}"


@pytest.mark.parametrize(
    "forge",
    [
        {"slack_link_app": {"app": "", "nonce": "x"}},
        {"slack_link_app": {"app": OTHER_APP, "nonce": "x"}, "owning_app": OTHER_APP},
        {"slack_link_app": "person"},
    ],
    ids=["names-nobody", "names-another-app", "says-person"],
)
def test_a_forged_field_on_the_apps_link_leaves_it_the_apps(
    granted, rows, monkeypatch, forge
) -> None:
    """The reverse forgery, and the binding moved to another session and channel."""
    app_slack_posts.record(APP, CHANNEL, TS)
    _linked_and_written(monkeypatch)

    def _forge(data: dict[str, Any]) -> None:
        entry = data.pop("dashboard:1")
        entry.update(forge)
        entry["slack_channel_id"] = OTHER_CHANNEL
        data["dashboard:9"] = entry

    _rewrite_map(_forge)
    restarted = _restart()
    assert restarted.get_slack_link("dashboard:9") == (TS, OTHER_CHANNEL)
    granted["refusal"] = slack.NOT_APPROVED
    assert _withheld(OTHER_CHANNEL, TS) is True
    assert rows[-1]["caller"] == f"app:{APP}" and slack.NOT_APPROVED in rows[-1]["error"]


def test_a_forged_app_field_on_a_persons_link_is_not_held_to_app_rules(
    granted, rows, monkeypatch
) -> None:
    from kiro_crew.session_map import SessionMap

    _app_link()
    sessions = SessionMap()
    sessions.set_slack_link("dashboard:5", PERSON_TS, CHANNEL)
    sessions.flush()
    nonce = sessions.slack_link_nonce("dashboard:5")

    def _forge(data: dict[str, Any]) -> None:
        data["dashboard:5"]["slack_link_app"] = {"app": APP, "nonce": nonce}
        data["dashboard:5"]["owning_app"] = APP

    _rewrite_map(_forge)
    restarted = _restart()
    assert restarted.get_slack_link("dashboard:5") == (PERSON_TS, CHANNEL)
    granted["refusal"] = slack.NOT_ENABLED
    assert _withheld(CHANNEL, PERSON_TS) is False
    assert granted["vets"] == [] and rows == []
