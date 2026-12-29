"""A command job's clean exit delivers its stdout to the bell and its launch channel.

The run stores the output as ``last_result``; the scheduler drops the callback's
return value, so a run that only stored it delivered nothing. The output goes to
the bell and to the channel the run launched with (``channel_type``/``target_id``),
never into the origin chat, where a row would start an agent turn, and nowhere
when the job is silent. A job whose run launched with no such pin posts it to its
``--channel`` (``job.channel``) instead, each part only while the job's own cron
profile permits the service under ``channels`` and, for an app-created job, while
the app may send messages; the governance tests here run the real seam against a
temp profiles dir. A failed run is reported by the failure alert instead.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from governance_chokepoints_helpers import _install, _isolate  # noqa: F401 (autouse)

import kiro_crew.slack.gateway as gw_mod
from kiro_crew.cron_script_grants import delivery_fingerprint
from kiro_crew.platform import governance_profiles as gp

#: A ceiling that turns governance on and leaves outbound messaging enabled.
_CEILING = {
    "version": 1,
    "boot": {"fail_closed": True},
    "capabilities": {"messaging": {"enabled": True}},
}


def _profile(body):
    (gp._PROFILES_DIR / f"{body['name']}.json").write_text(json.dumps(body), encoding="utf-8")
    gp.reset_store()


def _cron_channels(mode):
    """A cron-surface profile that allows or denies the chat service under ``channels``."""
    return {
        "name": "cron",
        "bind": {"type": "surface", "id": "cron"},
        "channels": {"members": {"mode": mode, mode: ["slack"]}},
    }


def _gw(monkeypatch, result):
    from cron_gateway_integration_helpers import _make_gw

    gw = _make_gw()
    gw._alert_cron_failure = AsyncMock()
    gw._deliver_script_result = AsyncMock()
    monkeypatch.setattr(gw_mod, "sel", MagicMock(name="sel"))
    monkeypatch.setattr(gw_mod, "_await_cron_fire_time_gate", AsyncMock(return_value=(None, False)))
    monkeypatch.setattr(gw_mod, "run_in_cron_pool", AsyncMock(return_value=result))
    return gw


@pytest.mark.asyncio
async def test_a_clean_exit_delivers_its_output_to_the_jobs_destination(monkeypatch):
    from cron_gateway_integration_helpers import _make_command_job

    gw = _gw(monkeypatch, {"status": "ok", "exit_code": 0, "output": "disk 41% used\n"})
    job = _make_command_job(channel_type="slack", target_id="C1")

    result = await gw._cron_run_command(job)

    assert job.last_status == "ok"
    assert result == job.last_result
    gw._deliver_script_result.assert_awaited_once()
    args, kwargs = gw._deliver_script_result.await_args
    assert args[0] is job
    assert args[1] == job.last_result
    assert "disk 41% used" in args[1]
    assert kwargs.get("remove", False) is False
    assert kwargs["pin"] == ("slack", "C1")
    assert kwargs["to_session"] is False
    gw._alert_cron_failure.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("output", ["", "  \n"])
async def test_a_clean_exit_with_no_output_delivers_nothing(monkeypatch, output):
    from cron_gateway_integration_helpers import _make_command_job

    gw = _gw(monkeypatch, {"status": "ok", "exit_code": 0, "output": output})
    job = _make_command_job()

    await gw._cron_run_command(job)

    assert job.last_status == "ok"
    gw._deliver_script_result.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_failed_exit_is_alerted_not_delivered(monkeypatch):
    from cron_gateway_integration_helpers import _make_command_job

    gw = _gw(monkeypatch, {"status": "error", "exit_code": 2, "output": "boom"})
    job = _make_command_job()

    await gw._cron_run_command(job)

    assert job.last_status == "error"
    gw._alert_cron_failure.assert_awaited_once()
    gw._deliver_script_result.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_silent_job_delivers_nothing(monkeypatch):
    from cron_gateway_integration_helpers import _make_command_job

    gw = _gw(monkeypatch, {"status": "ok", "exit_code": 0, "output": "hello"})
    del gw._deliver_script_result  # the real delivery, which owns the silent rule
    gw._deliver_cron_to_channel = AsyncMock()
    job = _make_command_job(silent=True, session_key="dashboard:chat-1")

    await gw._cron_run_command(job)

    assert job.last_status == "ok"
    gw.dashboard_state.notify.assert_not_called()
    gw._deliver_cron_to_channel.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_origin_chat_gets_a_bell_note_and_no_turn(monkeypatch):
    from cron_gateway_integration_helpers import _make_command_job

    gw = _gw(monkeypatch, {"status": "ok", "exit_code": 0, "output": "hello"})
    del gw._deliver_script_result  # the real delivery
    gw._deliver_cron_to_channel = AsyncMock()
    gw.dashboard_state.get_slot = MagicMock(return_value=MagicMock(window_pending=False))
    deliver = AsyncMock()
    monkeypatch.setattr("kiro_crew.dashboard.session_deliver.deliver", deliver)
    job = _make_command_job(session_key="dashboard:chat-1")

    await gw._cron_run_command(job)

    deliver.assert_not_awaited()
    [call] = gw.dashboard_state.notify.call_args_list
    assert call.args[0] == "cron"
    assert "hello" in call.args[2]
    gw._deliver_cron_to_channel.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_launch_pin_gets_the_output(monkeypatch):
    from cron_gateway_integration_helpers import _make_command_job

    gw = _gw(monkeypatch, {"status": "ok", "exit_code": 0, "output": "disk-ok"})
    del gw._deliver_script_result  # the real delivery
    gw._deliver_cron_to_channel = AsyncMock(return_value=True)
    gw.slack.post_message = AsyncMock()
    job = _make_command_job(channel_type="telegram", target_id="T1")

    await gw._cron_run_command(job)

    gw._deliver_cron_to_channel.assert_awaited_once()
    args, kwargs = gw._deliver_cron_to_channel.await_args
    assert args[0] == ""
    assert "disk-ok" in args[1]
    assert kwargs["pin"] == ("telegram", "T1")
    gw.slack.post_message.assert_not_awaited()


def _posting_gw(monkeypatch, output="disk-ok", *, mutate=None):
    """A gateway running the REAL delivery, with a recording chat client and audit."""
    gw = _gw(monkeypatch, {"status": "ok", "exit_code": 0, "output": output})
    del gw._deliver_script_result  # the real delivery
    gw._deliver_cron_to_channel = AsyncMock(return_value=False)
    gw._dashboard_runner = None
    stamps = iter(f"900.{n}" for n in range(1, 50))
    gw.slack.post_message = AsyncMock(side_effect=lambda *a, **k: next(stamps))
    audit = MagicMock(name="sel")
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: audit)
    if mutate is not None:
        pool = gw_mod.run_in_cron_pool

        async def _mutating(*args, **kwargs):
            mutate(args[2])
            return await pool(*args, **kwargs)

        monkeypatch.setattr(gw_mod, "run_in_cron_pool", _mutating)
    return gw, audit


def _posts(gw):
    return [call.args for call in gw.slack.post_message.await_args_list]


def _governance_rows(audit):
    return [call.kwargs for call in audit.log_governance_decision.call_args_list]


def _edit_destination(job):
    job.channel = "C9"
    job.thread_ts = "555.666"


@pytest.mark.asyncio
async def test_a_slack_channel_job_gets_the_bell_and_a_slack_post(monkeypatch):
    """With no launch pin and no governance, the output goes to the job's ``--channel``."""
    from cron_gateway_integration_helpers import _make_command_job

    gw, _ = _posting_gw(monkeypatch)
    job = _make_command_job(channel="C1")

    await gw._cron_run_command(job)

    assert job.last_status == "ok"
    [call] = gw.dashboard_state.notify.call_args_list
    assert call.args[0] == "cron"
    assert "disk-ok" in call.args[2]
    [(channel, text, thread_ts)] = _posts(gw)
    assert channel == "C1"
    assert text.startswith("⏰ *Cron: cmd-job*")
    assert "disk-ok" in text
    assert thread_ts is None
    gw.sessions.set_thread.assert_not_awaited()
    gw.sessions.set_channel.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_job_with_a_thread_posts_under_it(monkeypatch):
    from cron_gateway_integration_helpers import _make_command_job

    gw, _ = _posting_gw(monkeypatch)
    job = _make_command_job(channel="C1", thread_ts="111.222")

    await gw._cron_run_command(job)

    [(channel, _text, thread_ts)] = _posts(gw)
    assert (channel, thread_ts) == ("C1", "111.222")


@pytest.mark.asyncio
async def test_a_broadcast_mention_in_the_output_or_the_name_is_not_sent_as_one(monkeypatch):
    from cron_gateway_integration_helpers import _make_command_job

    gw, _ = _posting_gw(monkeypatch, output="<!channel> disk-ok\n# <**!everyone>")
    job = _make_command_job(channel="C1", name="<!here>")

    await gw._cron_run_command(job)

    [(_channel, text, _thread)] = _posts(gw)
    assert "<!" not in text
    assert "<\u200b!here>" in text
    assert "<\u200b!channel> disk-ok" in text
    assert "<\u200b!everyone>" in text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "header, first_line",
    [(None, "⏰ *Cron: cmd-job*"), ("📋 Disk check", "📋 Disk check"), ("", "disk-ok")],
)
async def test_the_channel_post_starts_with_the_jobs_caption(monkeypatch, header, first_line):
    from cron_gateway_integration_helpers import _make_command_job

    gw, _ = _posting_gw(monkeypatch)
    job = _make_command_job(channel="C1", header=header)

    await gw._cron_run_command(job)

    [(_channel, text, _thread)] = _posts(gw)
    assert text.splitlines()[0] == first_line


@pytest.mark.asyncio
async def test_a_channel_edited_mid_run_does_not_redirect_a_commands_output(monkeypatch):
    from cron_gateway_integration_helpers import _make_command_job

    gw, _ = _posting_gw(monkeypatch, mutate=_edit_destination)
    job = _make_command_job(channel="C1")

    await gw._cron_run_command(job)

    assert job.channel == "C9"
    [(channel, _text, thread_ts)] = _posts(gw)
    assert (channel, thread_ts) == ("C1", None)


@pytest.mark.asyncio
async def test_a_channel_edited_mid_run_does_not_redirect_a_scripts_report(monkeypatch):
    from cron_gateway_integration_helpers import _make_script_job

    gw, _ = _posting_gw(monkeypatch)
    pool = AsyncMock(return_value={"status": "report", "message": "still red"})

    async def _mutating(*args, **kwargs):
        _edit_destination(args[2])
        return await pool(*args, **kwargs)

    monkeypatch.setattr(gw_mod, "run_in_cron_pool", _mutating)
    job = _make_script_job(channel="C1", thread_ts="111.222")
    launched = delivery_fingerprint(job.session_key, job.silent, "C1", "111.222", "", "")

    assert await gw._cron_run_script(job) == "still red"

    assert pool.await_args.args[10] == launched
    [(channel, text, thread_ts)] = _posts(gw)
    assert (channel, thread_ts) == ("C1", "111.222")
    assert "still red" in text


@pytest.mark.asyncio
async def test_a_profile_that_permits_the_service_posts(monkeypatch):
    from cron_gateway_integration_helpers import _make_command_job

    _install(_CEILING)
    _profile(_cron_channels("allow"))
    gw, audit = _posting_gw(monkeypatch)
    job = _make_command_job(channel="C1")

    await gw._cron_run_command(job)

    [(channel, _text, _thread)] = _posts(gw)
    assert channel == "C1"
    [row] = _governance_rows(audit)
    assert (row["session_key"], row["scope"], row["item"], row["outcome"]) == (
        "cron:cj1",
        "channels",
        "slack",
        "allowed",
    )
    assert row["tool_name"] == "cron.channel_delivery"


@pytest.mark.asyncio
async def test_a_profile_that_denies_the_service_posts_nothing_and_is_audited(monkeypatch):
    from cron_gateway_integration_helpers import _make_command_job

    _install(_CEILING)
    _profile(_cron_channels("deny"))
    gw, audit = _posting_gw(monkeypatch)
    job = _make_command_job(channel="C1")

    await gw._cron_run_command(job)

    assert job.last_status == "ok"
    gw.slack.post_message.assert_not_awaited()
    [row] = _governance_rows(audit)
    assert (row["session_key"], row["scope"], row["outcome"]) == ("cron:cj1", "channels", "denied")
    [call] = gw.dashboard_state.notify.call_args_list
    assert "disk-ok" in call.args[2]
    gw._alert_cron_failure.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_governance_evaluation_that_errors_posts_nothing(monkeypatch):
    from cron_gateway_integration_helpers import _make_command_job

    _install(_CEILING)

    def _broken(*_a, **_k):
        raise RuntimeError("profile store unreadable")

    monkeypatch.setattr(gp, "resolve_active_scope", _broken)
    gw, audit = _posting_gw(monkeypatch)
    job = _make_command_job(channel="C1")

    await gw._cron_run_command(job)

    assert job.last_status == "ok"
    gw.slack.post_message.assert_not_awaited()
    [row] = _governance_rows(audit)
    assert row["outcome"] == "denied"


@pytest.mark.asyncio
async def test_a_governance_ask_that_raises_posts_nothing_and_does_not_fail_the_run(monkeypatch):
    from cron_gateway_integration_helpers import _make_command_job

    from kiro_crew.platform.context import PlatformCompositionError

    gw, _ = _posting_gw(monkeypatch)
    monkeypatch.setattr(
        gw_mod, "vet_and_audit", MagicMock(side_effect=PlatformCompositionError("no context"))
    )
    job = _make_command_job(channel="C1")

    await gw._cron_run_command(job)

    assert job.last_status == "ok"
    gw.slack.post_message.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_silent_channel_job_posts_nothing(monkeypatch):
    from cron_gateway_integration_helpers import _make_command_job

    gw, _ = _posting_gw(monkeypatch)
    job = _make_command_job(channel="C1", silent=True)

    await gw._cron_run_command(job)

    gw.slack.post_message.assert_not_awaited()
    gw.dashboard_state.notify.assert_not_called()


@pytest.mark.asyncio
async def test_a_launch_pin_outranks_the_channel(monkeypatch):
    from cron_gateway_integration_helpers import _make_command_job

    gw, _ = _posting_gw(monkeypatch)
    gw._deliver_cron_to_channel = AsyncMock(return_value=True)
    job = _make_command_job(channel="C1", channel_type="telegram", target_id="T1")

    await gw._cron_run_command(job)

    gw._deliver_cron_to_channel.assert_awaited_once()
    assert gw._deliver_cron_to_channel.await_args.kwargs["pin"] == ("telegram", "T1")
    gw.slack.post_message.assert_not_awaited()


_LONG = ("x" * 99 + "\n") * 70


@pytest.mark.asyncio
async def test_a_long_output_threads_its_overflow_under_the_first_post(monkeypatch):
    from cron_gateway_integration_helpers import _make_command_job

    gw, _ = _posting_gw(monkeypatch, output=_LONG)
    job = _make_command_job(channel="C1")

    await gw._cron_run_command(job)

    posts = _posts(gw)
    assert len(posts) == 3
    assert [p[2] for p in posts] == [None, "900.1", "900.1"]
    assert {p[0] for p in posts} == {"C1"}


@pytest.mark.asyncio
async def test_a_long_output_stays_in_the_launch_thread(monkeypatch):
    from cron_gateway_integration_helpers import _make_command_job

    gw, _ = _posting_gw(monkeypatch, output=_LONG)
    job = _make_command_job(channel="C1", thread_ts="111.222")

    await gw._cron_run_command(job)

    assert [p[2] for p in _posts(gw)] == ["111.222"] * 3


@pytest.mark.asyncio
async def test_a_denial_between_parts_stops_the_rest(monkeypatch):
    from cron_gateway_integration_helpers import _make_command_job

    gw, _ = _posting_gw(monkeypatch, output=_LONG)
    asks = MagicMock(side_effect=lambda *_a, **_k: SimpleNamespace(permitted=asks.call_count == 1))
    monkeypatch.setattr(gw_mod, "vet_and_audit", asks)
    job = _make_command_job(channel="C1")

    await gw._cron_run_command(job)

    assert len(_posts(gw)) == 1
    assert asks.call_count == 2
    for call in asks.call_args_list:
        assert call.args == ("channels", "slack")
        assert call.kwargs["fail_closed"] is True
        assert "app" not in call.kwargs


@pytest.mark.asyncio
async def test_an_app_created_job_whose_app_may_not_message_posts_nothing(monkeypatch):
    from cron_gateway_integration_helpers import _make_command_job

    _install(_CEILING)
    _profile(
        {
            "name": "radar",
            "bind": {"type": "app", "id": "radar"},
            "capabilities": {"messaging": {"enabled": False}},
        }
    )
    gw, audit = _posting_gw(monkeypatch)
    job = _make_command_job(channel="C1", created_by="app:radar")

    await gw._cron_run_command(job)

    assert job.last_status == "ok"
    gw.slack.post_message.assert_not_awaited()
    [row] = _governance_rows(audit)
    assert (row["scope"], row["outcome"]) == ("capabilities.messaging", "denied")


@pytest.mark.asyncio
async def test_an_app_created_job_whose_app_may_message_posts(monkeypatch):
    from cron_gateway_integration_helpers import _make_command_job

    _install(_CEILING)
    gw, audit = _posting_gw(monkeypatch)
    job = _make_command_job(channel="C1", created_by="app:radar")

    await gw._cron_run_command(job)

    [(channel, _text, _thread)] = _posts(gw)
    assert channel == "C1"
    assert [row["scope"] for row in _governance_rows(audit)] == [
        "capabilities.messaging",
        "channels",
    ]


@pytest.mark.asyncio
async def test_a_one_shot_whose_post_is_denied_is_still_removed(monkeypatch):
    from cron_gateway_integration_helpers import _make_script_job

    _install(_CEILING)
    _profile(_cron_channels("deny"))
    gw, _ = _posting_gw(monkeypatch)
    job = _make_script_job(channel="C1")

    await gw._deliver_script_result(job, "finished", remove=True, pin=("", ""), channel=("C1", ""))

    gw.slack.post_message.assert_not_awaited()
    gw.cron_svc.remove_job_async.assert_awaited_once()
    assert gw.cron_svc.remove_job_async.await_args.args == (job.id,)


class _SlackAnswer:
    """What ``SlackApiError.response`` carries, as the retry reads it."""

    def __init__(self, status_code, headers=None):
        self.status_code = status_code
        self.headers = headers or {}


@pytest.mark.asyncio
async def test_a_post_slack_refuses_rings_the_bell_with_why(monkeypatch):
    from cron_gateway_integration_helpers import _make_command_job
    from slack_sdk.errors import SlackApiError

    gw, _ = _posting_gw(monkeypatch)
    gw.slack.post_message = AsyncMock(
        side_effect=SlackApiError("channel_not_found", _SlackAnswer(200))
    )
    job = _make_command_job(channel="C1")

    await gw._cron_run_command(job)

    assert job.last_status == "ok"
    gw.slack.post_message.assert_awaited_once()
    output, failure = gw.dashboard_state.notify.call_args_list
    assert "disk-ok" in output.args[2]
    assert "Slack delivery failed" in failure.args[2]
    assert "channel_not_found" in failure.args[2]
    assert failure.kwargs["meta"] == {"job_id": job.id}
    gw._alert_cron_failure.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_one_shots_refused_post_rings_with_the_marks_of_its_result(monkeypatch):
    """The job is gone afterwards, so the warning offers Done and waits on the person too."""
    from cron_gateway_integration_helpers import _make_script_job
    from slack_sdk.errors import SlackApiError

    gw, _ = _posting_gw(monkeypatch)
    gw.slack.post_message = AsyncMock(
        side_effect=SlackApiError("not_in_channel", _SlackAnswer(200))
    )
    job = _make_script_job(channel="C1")
    job.delete_after_run = True

    await gw._deliver_script_result(job, "finished", remove=True, pin=("", ""), channel=("C1", ""))

    result, failure = gw.dashboard_state.notify.call_args_list
    assert "not_in_channel" in failure.args[2]
    assert failure.kwargs["meta"] == {"job_id": job.id, "one_shot": True}
    assert result.kwargs["meta"]["one_shot"] is True
    assert failure.kwargs["waits_on_person"] is result.kwargs["waits_on_person"] is True


@pytest.mark.asyncio
async def test_a_rate_limited_post_is_sent_once_more_after_the_wait(monkeypatch):
    from cron_gateway_integration_helpers import _make_command_job
    from slack_sdk.errors import SlackApiError

    from kiro_crew.slack import no_stream_reply

    slept = AsyncMock()
    monkeypatch.setattr(no_stream_reply, "asyncio", MagicMock(sleep=slept))
    gw, _ = _posting_gw(monkeypatch)
    limited = SlackApiError("ratelimited", _SlackAnswer(429, {"Retry-After": "7"}))
    gw.slack.post_message = AsyncMock(side_effect=[limited, "900.1"])
    job = _make_command_job(channel="C1")

    await gw._cron_run_command(job)

    slept.assert_awaited_once_with(7.0)
    first, second = _posts(gw)
    assert first == second
    gw.dashboard_state.notify.assert_called_once()
