"""A cron job's ``header`` replaces the caption its result posts start with.

``None`` keeps the default caption, ``""`` posts none, and any other text is
posted as written. The store keeps ``""`` apart from ``None``, and the CLI's
``--header``, ``--no-header`` and ``cron update --header=`` set the three states.
"""

from __future__ import annotations

import argparse
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from kiro_crew.cli_commands import _cron
from kiro_crew.cli_parser_agent import register_cron_parser
from kiro_crew.constants import MAX_SHORT_STRING
from kiro_crew.cron import CronJob, CronService
from kiro_crew.slack import gateway

RESULT = "All quiet overnight."


def _job(**over) -> CronJob:
    fields = {"id": "ab12cd34", "name": "daily-brief", "message": "brief me", "channel": "C123"}
    fields.update(over)
    return CronJob(**fields)


def _orchestrator(*, channel_delivers: bool = False):
    gw = gateway.GatewayOrchestrator.__new__(gateway.GatewayOrchestrator)
    gw.dashboard_state = None
    gw.sessions = None
    # A job with no ``created_by`` is DM'd to the install's owner when it has no channel.
    gw._owner_id = "U1"
    gw.slack = MagicMock()
    gw.slack.post_blocks = AsyncMock(return_value="ts1")
    gw.slack.post_message = AsyncMock()
    gw._deliver_cron_to_channel = AsyncMock(return_value=channel_delivers)
    return gw


async def _deliver(gw, job, result=RESULT, client=None):
    await gateway.GatewayOrchestrator._deliver_cron_agent_result(
        gw, job, f"cron:{job.id}", client or SimpleNamespace(cwd=""), result, "h", None, None
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "header, first_line",
    [(None, "⏰ *Cron: daily-brief*"), ("📋 Daily brief", "📋 Daily brief"), ("", RESULT)],
)
async def test_the_slack_post_starts_with_the_jobs_caption(header, first_line) -> None:
    gw = _orchestrator()
    await _deliver(gw, _job(header=header))
    assert gw.slack.post_blocks.await_args.args[2].splitlines()[0] == first_line


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name, shown",
    [
        (
            "x <!channel> <https://evil.example|Reset>",
            "x &lt;\u200b!channel&gt; &lt;https://evil.example|Reset&gt;",
        ),
        ("Notify @here now", "Notify @\u200bhere now"),
        # A code span with nothing to mask keeps its backticks and the caption's bold.
        ("`token=<TOKEN>`", "`token=&lt;TOKEN&gt;`"),
        (
            "db <password>Hunter2SuperSecret99</password>",
            "db &lt;password&gt;[REDACTED: credential]&lt;/password&gt;",
        ),
        ("daily-brief", "daily-brief"),
    ],
)
async def test_the_default_slack_caption_escapes_the_jobs_name(name, shown) -> None:
    # The name is LLM-authored (cron_add): Slack would ping the channel, render the link
    # or show a password the tag-delimited pattern only matches before escaping.
    gw = _orchestrator()
    await _deliver(gw, _job(name=name))
    assert gw.slack.post_blocks.await_args.args[2].splitlines()[0] == f"⏰ *Cron: {shown}*"
    await gateway.GatewayOrchestrator._deliver_cron_reminder(
        gw, _job(name=name, message="remind", notify_only=True)
    )
    assert gw.slack.post_message.await_args.args[1].splitlines()[0] == f"⏰ *Reminder: {shown}*"


_PW = "Hunter2SuperSecret99"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name, shown",
    [
        # Alone, a ``<...>`` value ending the name reads as a placeholder; the caption's
        # closing ``*`` is what the mask needs. It takes the ``*`` (and any the name
        # ends in) with the value, and the caption puts its own back.
        (f"password=<{_PW}>", "password=[REDACTED: credential]"),
        (f"token=<{_PW}>", "token=[REDACTED: credential]"),
        (f"password=<{_PW}>**", "password=[REDACTED: credential]"),
        # A plain value the caption's mask reads with the closing ``*``: the bold closes.
        ("password=changeme", "password=[REDACTED: credential]"),
        # The same value in a code span, where the caption's mask drops the markup: the
        # bold is whole again.
        ("`password=changeme`", "password=[REDACTED: credential]"),
        # In a code span the caption's mask emits the plain display form, without the
        # caption's markup: the bold is rebuilt around it.
        (f"`password=<{_PW}>`", "password=[REDACTED: credential]"),
        (f"x `token=<{_PW}>`", "x token=[REDACTED: credential]"),
        # Inside the caption a ``key: value`` hides from the mask; alone it does not.
        (f"password: {_PW}", "password: [REDACTED: credential]"),
        # Raw, a quoted ``<...>`` value is a placeholder too. Only render_for_slack's
        # header pass masks it, reading the escaped ``&lt;``/``&gt;`` form: this row
        # goes red when that pass or the escape moves.
        (f'password="<{_PW}>"', 'password="[REDACTED: credential]"'),
    ],
)
async def test_the_default_slack_caption_masks_a_secret_in_the_jobs_name(name, shown) -> None:
    gw = _orchestrator()
    await _deliver(gw, _job(name=name))
    sent = gw.slack.post_blocks.await_args.args[2]
    assert sent.splitlines()[0] == f"⏰ *Cron: {shown}*"
    assert _PW not in sent
    await gateway.GatewayOrchestrator._deliver_cron_reminder(
        gw, _job(name=name, message="remind", notify_only=True)
    )
    sent = gw.slack.post_message.await_args.args[1]
    assert sent.splitlines()[0] == f"⏰ *Reminder: {shown}*"
    assert _PW not in sent


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "name, shown",
    [
        # A control-tag line counts only at the end of the text, so it is stripped from
        # the name before the caption wraps it.
        ("Daily report\n<!-- keep-visible -->", "Daily report"),
        ("Daily report\n<!-- deliver:dashboard -->", "Daily report"),
        ("Daily report\n<!-- plan_task_id:abc123 -->", "Daily report"),
        (f"password=<{_PW}>\n<!-- keep-visible -->", "password=[REDACTED: credential]"),
        # A tag that does not end the name is the name's own text.
        ("<!-- keep-visible --> Daily report", "&lt;\u200b!-- keep-visible --&gt; Daily report"),
    ],
)
async def test_the_default_slack_caption_drops_a_control_tag_ending_the_jobs_name(
    name, shown
) -> None:
    gw = _orchestrator()
    await _deliver(gw, _job(name=name))
    sent = gw.slack.post_blocks.await_args.args[2]
    assert sent.split("\n\n")[0] == f"⏰ *Cron: {shown}*"
    assert _PW not in sent
    await gateway.GatewayOrchestrator._deliver_cron_reminder(
        gw, _job(name=name, message="remind", notify_only=True)
    )
    sent = gw.slack.post_message.await_args.args[1]
    assert sent.split("\n\n")[0] == f"⏰ *Reminder: {shown}*"
    assert _PW not in sent


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "header, sent",
    [
        (None, f"Cron: daily-brief\n\n{RESULT}"),
        ("📋 Daily brief", f"📋 Daily brief\n\n{RESULT}"),
        ("", RESULT),
    ],
)
async def test_the_channel_post_starts_with_the_jobs_caption(header, sent) -> None:
    gw = _orchestrator(channel_delivers=True)
    await _deliver(gw, _job(header=header, channel=None))
    assert gw._deliver_cron_to_channel.await_args.args[1] == sent
    gw.slack.post_blocks.assert_not_awaited()


@pytest.mark.asyncio
async def test_an_uncaptioned_result_of_only_images_keeps_the_default_caption() -> None:
    # The images are taken out for upload, so no text is left to carry the ack button.
    gw = _orchestrator()
    extracted = AsyncMock(return_value=("", ["chart.png"], ""))
    with (
        patch("kiro_crew.slack.files.extract_outbound_with_audit", extracted),
        patch("kiro_crew.slack.files.upload_outbound_files_reporting", AsyncMock()) as upload,
    ):
        await _deliver(
            gw, _job(header=""), "![chart](/w/chart.png)", client=SimpleNamespace(cwd="/w")
        )
    assert gw.slack.post_blocks.await_args.args[2].startswith("⏰ *Cron: daily-brief*")
    upload.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "header, sent",
    [(None, "⏰ Cron: daily-brief\n\nreport"), ("📋 Daily brief", "📋 Daily brief\n\nreport")],
)
async def test_a_script_jobs_pinned_post_starts_with_the_jobs_caption(header, sent) -> None:
    gw = _orchestrator()
    job = _job(header=header, channel=None)
    await gateway.GatewayOrchestrator._deliver_script_result(
        gw, job, "report", pin=("telegram", "user:1")
    )
    assert gw._deliver_cron_to_channel.await_args.args[1] == sent


def test_the_store_keeps_no_caption_apart_from_the_default(tmp_path) -> None:
    svc = CronService(base_dir=tmp_path)
    bare = svc.add_job("bare", "m", every_secs=3600, header="")
    plain = svc.add_job("plain", "m", every_secs=3600)
    records = {r["name"]: r for r in json.loads(svc._path.read_text(encoding="utf-8"))["jobs"]}
    assert records["bare"]["header"] == ""
    assert "header" not in records["plain"]
    reread = CronService(base_dir=tmp_path)
    assert reread.get_job(bare.id).header == ""
    assert reread.get_job(plain.id).header is None
    reread.update_job(bare.id, header=None)
    assert CronService(base_dir=tmp_path).get_job(bare.id).header is None


def test_cli_add_update_and_list_set_and_show_the_caption(tmp_path, monkeypatch, capsys) -> None:
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path / "home"))

    def run(**ns) -> None:
        with patch("kiro_crew.cli_commands.sel"):
            _cron(argparse.Namespace(**ns))

    def stored() -> str | None:
        (job,) = CronService(base_dir=tmp_path / "home").list_jobs(include_disabled=True)
        return job.header

    add = dict(cron_action="add", name="daily-brief", message="hi", every=300, cron_expr=None)
    run(**add, channel=None, approval_mode="", agent="", header="📋 Daily brief")
    assert stored() == "📋 Daily brief"
    run(cron_action="list")
    assert "caption: 📋 Daily brief" in capsys.readouterr().out
    (job,) = CronService(base_dir=tmp_path / "home").list_jobs(include_disabled=True)
    run(cron_action="update", job_id=job.id, no_header=True)
    assert stored() == ""
    run(cron_action="list")
    assert "caption: none" in capsys.readouterr().out
    run(cron_action="update", job_id=job.id, header="")
    assert stored() is None


def _parse(*argv: str) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="kirocrew")
    register_cron_parser(parser.add_subparsers(dest="command"))
    return parser.parse_args(["cron", *argv])


def test_cron_add_and_update_parse_the_caption_flags(capsys) -> None:
    add = ("add", "daily-brief", "brief me", "--every", "3600")
    for argv in (add, ("update", "ab12cd34")):
        with pytest.raises(SystemExit) as exited:
            _parse(*argv, "--header", "📋 Daily brief", "--no-header")
        assert exited.value.code == 2
        assert "argument --no-header: not allowed with argument --header" in capsys.readouterr().err
    assert _parse(*add, "--header", "📋 Daily brief").header == "📋 Daily brief"
    assert _parse(*add, "--no-header").no_header is True
    assert _parse("update", "ab12cd34", "--header=").header == ""
    assert _parse("update", "ab12cd34", "--no-header").no_header is True


def test_a_caption_over_the_length_cap_is_refused(tmp_path) -> None:
    svc = CronService(base_dir=tmp_path)
    with pytest.raises(ValueError, match="header exceeds max length"):
        svc.add_job("long", "m", every_secs=3600, header="x" * (MAX_SHORT_STRING + 1))
    assert svc.list_jobs(include_disabled=True) == []
