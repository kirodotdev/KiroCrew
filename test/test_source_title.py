"""The chip hover title: ``POST /api/source/title`` and the title cache behind it.

A hover never reads the panel cache. GitHub and GitLab answer through one
title-sized read, and any other provider, a registered one included, through
its full read; every title read runs one at a time. Past the owner gate, a URL no
provider reads answers ``{"title": ""}``, and a failed read, or a hover that would
start a read past the in-flight cap, answers a coded 503.
"""

from __future__ import annotations

import asyncio
import gc
import logging
import time
from typing import Any

import pytest
from aiohttp.test_utils import TestClient, TestServer
from source_providers_helpers import _clear_shared_fetch_state  # noqa: F401
from source_providers_helpers import _mock_source_sel_fixture  # noqa: F401
from source_providers_helpers import _no_visibility_refresh_side_task  # noqa: F401
from source_providers_helpers import _app

from kiro_crew.dashboard.handlers import source_providers as source
from kiro_crew.dashboard.source_providers import cache, runner, titles
from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.testing.wait import await_until

_PR_URL = "https://github.com/acme/repo/pull/7"
_MR_URL = "https://gitlab.com/acme/repo/-/merge_requests/5"
_GH_ISSUE_URL = "https://github.com/acme/repo/issues/8"
_JIRA_URL = "https://acme.atlassian.net/browse/PROJ-9"
_CR_URL = "https://review.acme.example/cr/123"
_TICKET_URL = "https://review.acme.example/ticket/45"

_TOKEN = github_classic(seed=153)


class _AcmePlugin:
    """A registered provider with change refs and no title hook."""

    id = "acme"

    def __init__(self) -> None:
        self.full_calls = 0

    def parse(self, raw_url: str) -> source.SourceRef | None:
        for prefix, kind in (
            ("https://review.acme.example/cr/", "change"),
            ("https://review.acme.example/ticket/", "issue"),
        ):
            if raw_url.startswith(prefix) and raw_url[len(prefix) :].isdigit():
                number = int(raw_url[len(prefix) :])
                return source.SourceRef(
                    "acme", raw_url, "review.acme.example", "", "acme", number, kind=kind
                )
        return None

    async def fetch_full(self, ref: source.SourceRef, *, refresh: bool = False) -> dict[str, Any]:
        self.full_calls += 1
        return {"provider": "acme", "url": ref.url, "number": ref.number, "title": "From full"}

    async def fetch_checks(self, ref: source.SourceRef) -> list[dict[str, Any]]:
        return []

    def setup_message(self) -> str:
        return "Set ACME_TOKEN to load Acme reviews."


@pytest.fixture
def no_host_refresh(monkeypatch):
    """Skip the GitLab allowlist refresh, so a title read has no await before it joins."""

    async def loaded() -> None:
        return None

    monkeypatch.setattr(titles.hosts, "ensure_gitlab_hosts_loaded", loaded)


@pytest.fixture
def plugin(monkeypatch):
    # A plugin's full read stores its panel payload, which would answer later hovers.
    monkeypatch.setattr(cache, "_CACHE", {})
    source.reset_source_providers_for_tests()
    instance = _AcmePlugin()
    source.register_source_provider(instance)
    yield instance
    source.reset_source_providers_for_tests()


async def _post(path: str, body: Any, **app_kwargs: Any) -> tuple[int, Any]:
    async with TestClient(TestServer(_app(**app_kwargs))) as client:
        response = await client.post(path, json=body)
        return response.status, await response.json()


async def _title(url: Any) -> Any:
    status, payload = await _post("/api/source/title", {"url": url})
    assert status == 200
    return payload


class _Counter:
    """An async provider read that counts calls and answers *payload* or raises."""

    def __init__(self, payload: dict[str, Any] | None = None, error: Exception | None = None):
        self.calls = 0
        self.payload = payload or {}
        self.error = error

    async def __call__(self, ref: source.SourceRef) -> dict[str, Any]:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return {"url": ref.url, "number": ref.number, **self.payload}


class _RunJson:
    """A stand-in for ``runner._run_json`` that records argv and answers *reply*."""

    def __init__(self, reply: Any = None, error: Exception | None = None):
        self.calls: list[tuple[str, ...]] = []
        self.reply = reply
        self.error = error

    async def __call__(self, *argv: str, **kwargs: Any) -> Any:
        self.calls.append(argv)
        if self.error is not None:
            raise self.error
        return self.reply


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("url", "argv"),
    [
        (_PR_URL, ("gh", "pr", "view", _PR_URL, "--json", "title")),
        (_GH_ISSUE_URL, ("gh", "issue", "view", _GH_ISSUE_URL, "--json", "title")),
        (_MR_URL, ("glab", "api", "projects/acme%2Frepo/merge_requests/5")),
    ],
)
async def test_a_cold_github_or_gitlab_title_is_one_cli_read_outside_the_pool(
    monkeypatch, _mock_source_sel, url, argv
) -> None:
    run = _RunJson({"title": "Fix the flaky test"})
    monkeypatch.setattr(runner, "_run_json", run)

    assert await _title(url) == {"title": "Fix the flaky test"}

    assert run.calls == [argv]
    audits = [c.kwargs for c in _mock_source_sel.log_api_access.call_args_list]
    assert {"operation": "source.title.read", "outcome": "completed"}.items() <= audits[0].items()


@pytest.mark.asyncio
async def test_a_cold_github_hover_reads_the_cli_once_even_with_a_cached_panel_payload(
    monkeypatch,
) -> None:
    run = _RunJson({"title": "Renamed"})
    monkeypatch.setattr(runner, "_run_json", run)
    monkeypatch.setitem(cache._CACHE, _PR_URL, (time.monotonic(), 1, {"title": "Old title"}))

    assert await _title(_PR_URL) == {"title": "Renamed"}
    assert run.calls == [("gh", "pr", "view", _PR_URL, "--json", "title")]


@pytest.mark.asyncio
async def test_a_jira_issue_answers_from_its_full_issue_read(monkeypatch) -> None:
    read = _Counter({"title": "Crash on start"})
    monkeypatch.setattr(source, "_fetch_jira_issue", read)
    assert await _title(_JIRA_URL) == {"title": "Crash on start"}
    assert read.calls == 1


@pytest.mark.asyncio
async def test_a_plugin_change_answers_from_its_full_read(plugin) -> None:
    assert await _title(_CR_URL) == {"title": "From full"}
    assert plugin.full_calls == 1


@pytest.mark.asyncio
async def test_a_plugin_issue_ref_is_refused(plugin) -> None:
    assert await _title(_TICKET_URL) == {"title": ""}
    assert plugin.full_calls == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "url",
    ["", "not a url", "https://example.com/acme/repo/pull/7", None, 7],
)
async def test_an_unsupported_url_answers_an_empty_title(_mock_source_sel, url) -> None:
    assert await _title(url) == {"title": ""}
    audits = [c.kwargs for c in _mock_source_sel.log_api_access.call_args_list]
    assert {"outcome": "failed", "error": "invalid_request"}.items() <= audits[0].items()


@pytest.mark.asyncio
async def test_a_jira_hover_with_no_credentials_audits_that_reason(
    monkeypatch, _mock_source_sel
) -> None:
    read = _Counter(error=ValueError("jira_no_credentials: No Jira credentials configured."))
    monkeypatch.setattr(source, "_fetch_jira_issue", read)

    assert await _title(_JIRA_URL) == {"title": ""}

    assert read.calls == 1
    audits = [c.kwargs for c in _mock_source_sel.log_api_access.call_args_list]
    expected = {
        "operation": "source.title.read",
        "outcome": "failed",
        "error": "jira_no_credentials",
    }
    assert expected.items() <= audits[0].items()


@pytest.mark.asyncio
async def test_a_jira_setup_refusal_is_kept_like_an_empty_title_and_audited_each_hover(
    monkeypatch, manual_clock, _mock_source_sel
) -> None:
    manual_clock.install(monkeypatch, titles)
    read = _Counter(error=ValueError("jira_no_credentials: No Jira credentials configured."))
    monkeypatch.setattr(source, "_fetch_jira_issue", read)

    assert await _title(_JIRA_URL) == {"title": ""}
    manual_clock.advance(titles._EMPTY_TITLE_TTL_SECS - 1)
    assert await _title(_JIRA_URL) == {"title": ""}
    assert read.calls == 1

    manual_clock.advance(1)
    assert await _title(_JIRA_URL) == {"title": ""}
    assert read.calls == 2
    audits = [c.kwargs for c in _mock_source_sel.log_api_access.call_args_list]
    assert [(a["operation"], a["outcome"], a["error"]) for a in audits] == [
        ("source.title.read", "failed", "jira_no_credentials")
    ] * 3


@pytest.mark.asyncio
async def test_a_kept_jira_setup_refusal_holds_its_code_not_its_diagnostic(
    monkeypatch, manual_clock, _mock_source_sel
) -> None:
    manual_clock.install(monkeypatch, titles)
    detail = "jira_config_error: jira.json line 3: Expecting ',' delimiter"
    read = _Counter(error=ValueError(detail))
    monkeypatch.setattr(source, "_fetch_jira_issue", read)

    assert await _title(_JIRA_URL) == {"title": ""}
    [(_, title, refusal)] = titles._TITLE_CACHE.values()
    assert (title, refusal) == ("", "jira_config_error:")

    assert await _title(_JIRA_URL) == {"title": ""}
    assert read.calls == 1
    audits = [c.kwargs for c in _mock_source_sel.log_api_access.call_args_list]
    assert [a["error"] for a in audits] == ["jira_config_error"] * 2


@pytest.mark.asyncio
async def test_a_failed_read_answers_a_coded_503_and_is_not_cached(
    monkeypatch, _mock_source_sel
) -> None:
    run = _RunJson(error=source.SourceProviderError("gh timed out"))
    monkeypatch.setattr(runner, "_run_json", run)

    status, payload = await _post("/api/source/title", {"url": _PR_URL})
    assert (status, payload) == (503, {"error": "gh timed out", "code": "provider_error"})
    run.error = None
    run.reply = {"title": "Recovered"}
    assert await _title(_PR_URL) == {"title": "Recovered"}

    assert len(run.calls) == 2
    audits = [c.kwargs for c in _mock_source_sel.log_api_access.call_args_list]
    expected = {"operation": "source.title.read", "outcome": "failed", "error": "provider_error"}
    assert expected.items() <= audits[0].items()


@pytest.mark.asyncio
async def test_a_plugin_exception_answers_a_coded_503_without_its_text(
    monkeypatch, _mock_source_sel, plugin
) -> None:
    async def failing_full(ref: source.SourceRef, *, refresh: bool = False) -> dict[str, Any]:
        raise RuntimeError(f"acme said token={_TOKEN}")

    monkeypatch.setattr(plugin, "fetch_full", failing_full)

    status, payload = await _post("/api/source/title", {"url": _CR_URL})

    assert (status, payload) == (503, {"error": "provider_error", "code": "provider_error"})
    audits = [c.kwargs for c in _mock_source_sel.log_api_access.call_args_list]
    expected = {"operation": "source.title.read", "outcome": "failed", "error": "provider_error"}
    assert expected.items() <= audits[0].items()


@pytest.mark.asyncio
async def test_a_plugin_exception_text_is_kept_out_of_the_log(monkeypatch, caplog, plugin) -> None:
    async def failing_full(ref: source.SourceRef, *, refresh: bool = False) -> dict[str, Any]:
        raise RuntimeError(f"acme said token={_TOKEN}")

    monkeypatch.setattr(plugin, "fetch_full", failing_full)
    caplog.set_level(logging.DEBUG, logger=source.logger.name)

    assert (await _post("/api/source/title", {"url": _CR_URL}))[0] == 503
    assert "acme said" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("user", ["U_OTHER", ""])
async def test_a_non_owner_is_refused_before_any_read(monkeypatch, _mock_source_sel, user) -> None:
    run = _RunJson({"title": "Fix the flaky test"})
    monkeypatch.setattr(runner, "_run_json", run)
    status, payload = await _post("/api/source/title", {"url": _PR_URL}, user=user)
    assert (status, payload) == (403, {"error": "forbidden", "code": "owner_only"})
    assert run.calls == []
    audits = [c.kwargs for c in _mock_source_sel.log_api_access.call_args_list]
    assert {"operation": "source.title.read", "outcome": "denied"}.items() <= audits[0].items()


@pytest.mark.asyncio
async def test_a_non_owner_is_refused_as_owner_only_when_no_owner_is_configured(
    monkeypatch, _mock_source_sel
) -> None:
    run = _RunJson({"title": "Fix the flaky test"})
    monkeypatch.setattr(runner, "_run_json", run)
    status, payload = await _post(
        "/api/source/title", {"url": _PR_URL}, user="U_OTHER", owner_id=""
    )
    assert (status, payload) == (403, {"error": "forbidden", "code": "owner_only"})
    assert run.calls == []


@pytest.mark.asyncio
async def test_a_title_is_redacted_and_cut_to_one_bounded_line(monkeypatch) -> None:
    run = _RunJson({"title": f"Rotate\n  token={_TOKEN}\t" + "x" * 1000})
    monkeypatch.setattr(runner, "_run_json", run)
    title = (await _title(_PR_URL))["title"]
    assert _TOKEN not in title
    assert "\n" not in title and "\t" not in title
    assert title.startswith("Rotate token=")
    assert len(title) == titles._MAX_TITLE_LENGTH


@pytest.mark.asyncio
async def test_a_cached_title_is_served_until_its_ttl_runs_out(monkeypatch, manual_clock) -> None:
    manual_clock.install(monkeypatch, titles)
    run = _RunJson({"title": "Fix the flaky test"})
    monkeypatch.setattr(runner, "_run_json", run)
    assert await _title(_PR_URL) == {"title": "Fix the flaky test"}
    run.reply = {"title": "Renamed"}

    manual_clock.advance(titles._TITLE_TTL_SECS - 1)
    assert await _title(_PR_URL) == {"title": "Fix the flaky test"}
    assert len(run.calls) == 1

    manual_clock.advance(1)
    assert await _title(_PR_URL) == {"title": "Renamed"}
    assert len(run.calls) == 2


@pytest.mark.asyncio
async def test_an_expired_entry_is_swept_when_another_title_is_stored(
    monkeypatch, manual_clock
) -> None:
    manual_clock.install(monkeypatch, titles)
    monkeypatch.setattr(runner, "_run_json", _RunJson({"title": "Fix"}))
    await _title(_PR_URL)
    manual_clock.advance(titles._TITLE_TTL_SECS)
    await _title("https://github.com/acme/repo/pull/2")
    assert _PR_URL not in titles._TITLE_CACHE


@pytest.mark.asyncio
async def test_the_title_cache_keeps_at_most_its_cap_dropping_the_oldest(
    monkeypatch, manual_clock
) -> None:
    manual_clock.install(monkeypatch, titles)
    monkeypatch.setattr(titles, "_TITLE_CACHE_MAX", 2)
    monkeypatch.setattr(runner, "_run_json", _RunJson({"title": "Fix"}))
    urls = [f"https://github.com/acme/repo/pull/{n}" for n in (1, 2, 3)]
    for url in urls:
        await _title(url)
        manual_clock.advance(1)
    assert set(titles._TITLE_CACHE) == {urls[1], urls[2]}


@pytest.mark.asyncio
async def test_an_empty_title_is_remembered_for_a_minute(monkeypatch, manual_clock) -> None:
    manual_clock.install(monkeypatch, titles)
    run = _RunJson({"title": ""})
    monkeypatch.setattr(runner, "_run_json", run)
    assert await _title(_PR_URL) == {"title": ""}
    run.reply = {"title": "Signed in now"}

    manual_clock.advance(titles._EMPTY_TITLE_TTL_SECS - 1)
    assert await _title(_PR_URL) == {"title": ""}
    assert len(run.calls) == 1

    manual_clock.advance(1)
    assert await _title(_PR_URL) == {"title": "Signed in now"}
    assert len(run.calls) == 2


class _GatedRunJson(_RunJson):
    """A ``runner._run_json`` stand-in that holds every read until released."""

    def __init__(self, reply: Any = None, error: Exception | None = None):
        super().__init__(reply, error)
        self.started, self.release = asyncio.Event(), asyncio.Event()

    async def __call__(self, *argv: str, **kwargs: Any) -> Any:
        self.calls.append(argv)
        self.started.set()
        await self.release.wait()
        if self.error is not None:
            raise self.error
        return self.reply


@pytest.mark.asyncio
async def test_concurrent_hovers_of_one_url_share_one_read(monkeypatch, no_host_refresh) -> None:
    run = _GatedRunJson({"title": "Shared"})
    monkeypatch.setattr(runner, "_run_json", run)
    first = asyncio.create_task(titles.fetch_title(_PR_URL))
    second = asyncio.create_task(titles.fetch_title(_PR_URL))
    await await_until(run.started)
    run.release.set()
    assert await await_until(asyncio.gather(first, second)) == ["Shared"] * 2
    assert len(run.calls) == 1


@pytest.mark.asyncio
async def test_a_cancelled_hover_does_not_cancel_the_read_another_hover_awaits(
    monkeypatch, no_host_refresh
) -> None:
    run = _GatedRunJson({"title": "Shared"})
    monkeypatch.setattr(runner, "_run_json", run)
    first = asyncio.create_task(titles.fetch_title(_PR_URL))
    second = asyncio.create_task(titles.fetch_title(_PR_URL))
    await await_until(run.started)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await await_until(first)
    run.release.set()
    assert await await_until(second) == "Shared"
    assert len(run.calls) == 1


@pytest.mark.asyncio
async def test_a_read_no_hover_awaits_any_more_leaves_no_unretrieved_exception(
    monkeypatch, no_host_refresh
) -> None:
    run = _GatedRunJson(error=RuntimeError(f"backend said token={_TOKEN}"))
    monkeypatch.setattr(runner, "_run_json", run)
    loop = asyncio.get_running_loop()
    reported: list[dict[str, Any]] = []
    loop.set_exception_handler(lambda _loop, context: reported.append(context))
    try:
        hover = asyncio.create_task(titles.fetch_title(_PR_URL))
        await await_until(run.started)
        read = titles._INFLIGHT[_PR_URL]
        hover.cancel()
        run.release.set()
        await asyncio.wait({read}, timeout=10)
        await asyncio.wait({hover}, timeout=10)
        assert read.done()
        assert hover.done()
        del read, hover
        gc.collect()
        await asyncio.sleep(0)
    finally:
        loop.set_exception_handler(None)
    assert reported == []


class _SpyLock:
    """Stands in for ``titles._READ_LOCK`` and signals the second arrival."""

    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self.arrivals = 0
        self.second_waiting = asyncio.Event()

    async def __aenter__(self) -> None:
        self.arrivals += 1
        if self.arrivals == 2:
            self.second_waiting.set()
        await self.lock.acquire()

    async def __aexit__(self, *exc: object) -> None:
        self.lock.release()


@pytest.mark.asyncio
async def test_two_cold_full_read_hovers_leave_a_pool_slot_for_a_panel(
    monkeypatch, no_host_refresh, plugin
) -> None:
    started, release = asyncio.Event(), asyncio.Event()

    async def gated_full(ref: source.SourceRef, *, refresh: bool = False) -> dict[str, Any]:
        plugin.full_calls += 1
        started.set()
        await release.wait()
        return {"provider": "acme", "url": ref.url, "number": ref.number, "title": "From full"}

    spy = _SpyLock()
    monkeypatch.setattr(titles, "_READ_LOCK", spy)
    monkeypatch.setattr(plugin, "fetch_full", gated_full)
    hovers = [
        asyncio.create_task(titles.fetch_title(f"https://review.acme.example/cr/{n}"))
        for n in (1, 2)
    ]
    await await_until(started)
    await await_until(spy.second_waiting)

    assert plugin.full_calls == 1
    assert cache._direct_fetch_capacity_free(cache._FULL_FETCH_RESERVATION_BYTES)
    release.set()
    assert await await_until(asyncio.gather(*hovers)) == ["From full"] * 2


@pytest.mark.asyncio
async def test_hover_reads_run_one_at_a_time_and_a_url_past_the_cap_answers_busy(
    monkeypatch, no_host_refresh
) -> None:
    run = _GatedRunJson({"title": "Fix"})
    monkeypatch.setattr(runner, "_run_json", run)
    entered: list[str] = []
    both_entered = asyncio.Event()
    read_title = titles._read_title

    async def entering(ref: source.SourceRef) -> Any:
        entered.append(ref.url)
        if len(entered) == 2:
            both_entered.set()
        return await read_title(ref)

    monkeypatch.setattr(titles, "_read_title", entering)
    first, second, third = (f"https://github.com/acme/repo/pull/{n}" for n in (1, 2, 3))
    hovers = [asyncio.create_task(titles.fetch_title(url)) for url in (first, second)]
    await await_until(run.started)
    # A read not held at the lock reaches the CLI in the step that enters it.
    await await_until(both_entered)
    assert run.calls == [("gh", "pr", "view", first, "--json", "title")]

    monkeypatch.setattr(titles, "_INFLIGHT_MAX", 2)
    joined = asyncio.create_task(titles.fetch_title(first))
    busy = {"error": str(cache._capacity_exhausted_error()), "code": "source_busy"}
    assert await _post("/api/source/title", {"url": third}) == (503, busy)
    assert not joined.done()
    assert set(titles._INFLIGHT) == {first, second}
    assert third not in titles._TITLE_CACHE

    run.release.set()
    assert await await_until(asyncio.gather(*hovers, joined)) == ["Fix"] * 3
    assert [argv[3] for argv in run.calls] == [first, second]


@pytest.mark.asyncio
async def test_a_read_left_on_a_closed_loop_does_not_hold_a_place_under_the_cap(
    monkeypatch, no_host_refresh
) -> None:
    closed = asyncio.new_event_loop()
    stale = closed.create_future()
    closed.close()
    monkeypatch.setattr(titles, "_INFLIGHT_MAX", 1, raising=False)
    monkeypatch.setitem(titles._INFLIGHT, _GH_ISSUE_URL, stale)
    monkeypatch.setattr(runner, "_run_json", _RunJson({"title": "Fix"}))
    assert await titles.fetch_title(_PR_URL) == "Fix"
    assert _GH_ISSUE_URL not in titles._INFLIGHT


@pytest.mark.asyncio
async def test_a_title_is_never_logged_at_info_or_above(monkeypatch, caplog) -> None:
    run = _RunJson({"title": "Secret project codename"})
    monkeypatch.setattr(runner, "_run_json", run)
    caplog.set_level(logging.DEBUG)
    await _title(_PR_URL)
    run.error = source.SourceProviderError("Secret project codename failed")
    titles._TITLE_CACHE.clear()
    assert (await _post("/api/source/title", {"url": _PR_URL}))[0] == 503
    loud = [r for r in caplog.records if r.levelno >= logging.INFO]
    assert all("codename" not in r.getMessage() for r in loud)
