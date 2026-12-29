"""The GitHub and GitLab sources of event watches, with the CLIs' answers canned."""

from __future__ import annotations

import subprocess
from types import SimpleNamespace

import pytest

from kiro_crew import github_runner
from kiro_crew.event_watch import forges, service
from kiro_crew.event_watch.forges import GitHubSource, GitLabSource
from kiro_crew.event_watch.sources import WatchError
from kiro_crew.monitoring import gitlab_merge_request, provider_cli
from kiro_crew.monitoring.models import ProviderErrorKind
from kiro_crew.monitoring.pull_request import PullRequestProviderError
from kiro_crew.testing.clock import ManualClock


def _pull(number: int, sha: str = "aaa", **fields) -> dict:
    return {
        "number": number,
        "title": f"PR {number}",
        "html_url": f"https://github.com/o/r/pull/{number}",
        "state": "open",
        "draft": False,
        "merged_at": None,
        "closed_at": None,
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-02T00:00:00Z",
        "sha": sha,
        **fields,
    }


@pytest.fixture
def github(monkeypatch):
    """Answers by the part of the path that names the list; records every path read."""
    # fmt: off
    answers = SimpleNamespace(
        pulls=[], open=[], comments=[], talk=[], reviews=[],
        runs=[], checks=[], statuses=[], read=[],
    )
    # fmt: on

    def api(path: str, jq: str) -> list[dict]:
        assert "body" not in jq.replace('((.body // "") != "")', "")
        answers.read.append(path)
        for mark, rows in (
            ("/reviews", answers.reviews),
            ("/issues/", answers.talk),
            ("/comments", answers.comments),
            ("/check-runs", answers.checks),
            ("/status?", answers.statuses),
            ("/actions/runs", answers.runs),
            ("state=open", answers.open),
        ):
            if mark in path:
                return rows
        return answers.pulls

    monkeypatch.setattr(forges, "_gh_api", api)
    return answers


def _new(result, before) -> list[str]:
    old = {(i.id, i.version) for i in before.items}
    return [i.id for i in result.items if (i.id, i.version) not in old]


@pytest.mark.asyncio
async def test_new_changed_and_merged_pull_requests_are_news(github) -> None:
    params = GitHubSource().validate({"repo": "o/r"})
    github.pulls = [_pull(1), _pull(2)]
    first = await GitHubSource().poll(params, "")
    github.pulls = [
        _pull(3, created_at="2026-01-03T00:00:00Z"),
        _pull(2, sha="bbb"),
        _pull(
            1, state="closed", merged_at="2026-01-03T00:00:00Z", closed_at="2026-01-03T00:00:00Z"
        ),
    ]
    second = await GitHubSource().poll(params, first.cursor)
    assert _new(second, first) == ["pr:3", "pr:2", "pr:1"]
    assert {i.id: i.status for i in second.items}["pr:1"] == "merged"
    third = await GitHubSource().poll(params, second.cursor)
    assert _new(third, second) == []


@pytest.mark.asyncio
async def test_a_pull_request_opened_again_at_one_commit_is_news(github) -> None:
    params = GitHubSource().validate({"repo": "o/r", "events": "pull_requests"})
    seen: set = set()
    cursor, told = "", []
    for day, state in enumerate(("open", "open", "closed", "closed", "open", "open"), 2):
        stamp = f"2026-01-{day:02}T00:00:00Z"
        ended = stamp if state == "closed" else None
        github.pulls = [_pull(1, state=state, updated_at=stamp, closed_at=ended)]
        result = await GitHubSource().poll(params, cursor)
        cursor = result.cursor
        told.append([i.status for i in result.items if (i.id, i.version) not in seen])
        seen |= {(i.id, i.version) for i in result.items}
    assert told == [["open"], [], ["closed"], [], ["open"], []]


@pytest.mark.asyncio
async def test_a_comment_that_moves_an_old_pull_request_up_the_list_is_no_news(github) -> None:
    params = GitHubSource().validate({"repo": "o/r", "events": "pull_requests"})
    github.pulls = [_pull(9)]
    first = await GitHubSource().poll(params, "")
    # Not in the first page and not open then, so the watch never saw a version of it.
    old = _pull(4, state="closed", closed_at="2026-01-01T12:00:00Z")
    github.pulls = [old, _pull(9)]
    second = await GitHubSource().poll(params, first.cursor)
    assert _new(second, first) == []
    github.pulls = [{**old, "state": "open", "closed_at": None}]
    third = await GitHubSource().poll(params, second.cursor)
    assert _new(third, second) == ["pr:4"]


@pytest.mark.asyncio
async def test_an_old_pull_request_stays_quiet_until_it_changes(github) -> None:
    params = GitHubSource().validate({"repo": "o/r", "events": "pull_requests"})
    github.pulls = [_pull(9)]
    before = await GitHubSource().poll(params, "")
    old = _pull(4, state="closed", closed_at="2026-01-01T12:00:00Z")
    github.pulls = [old, _pull(9)]
    for _ in range(3):
        result = await GitHubSource().poll(params, before.cursor)
        assert _new(result, before) == []
        before = result
    github.pulls = [{**old, "sha": "bbb"}, _pull(9)]
    assert _new(await GitHubSource().poll(params, before.cursor), before) == ["pr:4"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("opened", "found", "more"), [(120, 120, False), (300, 200, True)])
async def test_a_busy_project_is_read_back_to_the_last_poll(
    github, monkeypatch, opened: int, found: int, more: bool
) -> None:
    params = GitHubSource().validate({"repo": "o/r", "events": "pull_requests"})
    github.pulls = [_pull(1)]
    first = await GitHubSource().poll(params, "")
    later = "2026-01-03T00:00:00Z"
    rows = [_pull(n, created_at=later, updated_at=later) for n in range(opened + 1, 1, -1)]
    rows.append(_pull(1))

    def api(path: str, jq: str) -> list[dict]:
        page = int(path.partition("&page=")[2] or 1)
        return rows[(page - 1) * 50 : page * 50]

    monkeypatch.setattr(forges, "_gh_api", api)
    second = await GitHubSource().poll(params, first.cursor)
    news = _new(second, first)
    assert len([name for name in news if name.startswith("pr:")]) == found
    assert ("more:pull requests" in news) is more
    third = await GitHubSource().poll(params, second.cursor)
    assert _new(third, second) == []


@pytest.mark.asyncio
async def test_the_first_push_to_an_old_open_pull_request_is_news(github) -> None:
    params = GitHubSource().validate({"repo": "o/r", "events": "pull_requests"})
    github.pulls, github.open = [_pull(9)], [_pull(2)]
    first = await GitHubSource().poll(params, "")
    github.pulls = [_pull(2, sha="bbb")]
    assert _new(await GitHubSource().poll(params, first.cursor), first) == ["pr:2"]


@pytest.mark.asyncio
@pytest.mark.parametrize(("all_seen", "news"), [(True, ["pr:4"]), (False, [])])
async def test_an_old_pull_request_that_is_open_again_is_news(
    github, monkeypatch, all_seen: bool, news: list[str]
) -> None:
    """Unless the first poll could not read every open one: then it may have been open."""
    params = GitHubSource().validate({"repo": "o/r", "events": "pull_requests"})
    github.pulls = [_pull(9)]
    if not all_seen:
        monkeypatch.setattr(forges, "_PAGES_MAX", 1)
        github.open = [_pull(n) for n in range(100, 200)]
    first = await GitHubSource().poll(params, "")
    github.pulls = [_pull(4)]
    second = await GitHubSource().poll(params, first.cursor)
    assert _new(second, first) == news
    assert (first.partial, second.partial) == (not all_seen, False)


@pytest.mark.asyncio
@pytest.mark.parametrize("pages", [1, 2])
async def test_a_first_poll_says_when_it_read_only_some_merge_requests(
    gitlab, monkeypatch, pages: int
) -> None:
    monkeypatch.setattr(forges, "_PAGES_MAX", pages)
    rows = [
        {
            "iid": n,
            "title": "T",
            "state": "opened",
            "sha": "a",
            "created_at": "2020-01-01T00:00:00Z",
        }
        for n in range(1, 101)
    ]
    api = gitlab_merge_request.read_gitlab_api
    monkeypatch.setattr(
        gitlab_merge_request,
        "read_gitlab_api",
        lambda host, path: (
            rows[:1] if "&page=2" in path else [] if "&page=" in path else api(host, path)
        ),
    )
    gitlab.opened = rows
    params = GitLabSource().validate(
        {"project": "https://gl.test/git/g/p", "events": "pull_requests"}
    )
    first = await GitLabSource().poll(params, "")
    assert first.partial is (pages == 1)


def test_a_full_memory_drops_closed_requests_first(monkeypatch) -> None:
    monkeypatch.setattr(forges, "_VERSIONS_MAX", 2)
    versions = {"1": "a:open@t", "2": "a:closed@t", "3": "~a:draft@t"}
    kept = forges._Cursor.load(forges._Cursor("s", versions, {}, True).dump())
    assert (list(kept.versions), kept.complete) == (["1", "3"], True)
    kept = forges._Cursor.load(forges._Cursor("s", {**versions, "4": "a:open@t"}, {}, True).dump())
    assert (list(kept.versions), kept.complete) == (["3", "4"], False)


@pytest.mark.parametrize(("rows", "more"), [(4, False), (5, True)])
def test_a_list_that_just_fills_the_pages_has_no_more(rows: int, more: bool) -> None:
    def read(page: str) -> list[dict]:
        at = int(page.partition("&page=")[2] or 1)
        return [{"id": at}] if at <= rows else []

    assert forges._pages(read, 1, by="", since=forges._BEGINNING) == (
        [{"id": n} for n in range(1, 5)],
        more,
    )


@pytest.mark.parametrize(("next_at", "more"), [("2026-01-01", False), ("2026-01-03", True)])
def test_older_rows_after_the_last_page_are_not_more_news(next_at: str, more: bool) -> None:
    def read(page: str) -> list[dict]:
        return [{"at": f"{next_at if page.endswith('=5') else '2026-01-03'}T00:00:00Z"}]

    rows, left = forges._pages(read, 1, by="at", since="2026-01-02T00:00:00Z")
    assert (len(rows), left) == (4, more)


@pytest.mark.asyncio
async def test_a_review_comment_is_an_id_and_a_link(github) -> None:
    params = GitHubSource().validate({"repo": "o/r", "events": "comments", "self": "@Me"})
    github.comments = []
    first = await GitHubSource().poll(params, "")
    later = "2099-01-01T00:00:00Z"
    github.comments = [
        {"id": 7, "html_url": "https://c/7", "created_at": later, "login": "ann", "body": "SECRET",
         "pull_request_url": "https://api/pulls/12"},
        {"id": 8, "html_url": "https://c/8", "created_at": later, "login": "me",
         "pull_request_url": "https://api/pulls/12"},
        {"id": 5, "html_url": "https://c/5", "created_at": "2020-01-01T00:00:00Z", "login": "ann",
         "pull_request_url": "https://api/pulls/12"},
    ]  # fmt: skip
    second = await GitHubSource().poll(params, first.cursor)
    assert _new(second, first) == ["comment:7"]
    item = second.items[0]
    assert item.title == "New review comment by ann on pull request 12"
    assert item.url == "https://c/7"
    assert "SECRET" not in repr(second)


def _said(number: int, kind: str, at: str, **fields) -> dict:
    url = f"https://github.com/o/r/pull/12#{kind}-{number}"
    return {"id": number, "html_url": url, "created_at": at, "updated_at": at, "login": "ann",
            **fields}  # fmt: skip


@pytest.mark.asyncio
async def test_conversation_comments_and_review_texts_of_one_pull_request_are_news(github) -> None:
    params = GitHubSource().validate({"repo": "o/r", "pull_request": "12", "events": "comments"})
    github.pulls = [_pull(12, updated_at="2026-01-02T00:00:00Z")]
    github.talk = [_said(1, "issuecomment", "2026-01-01T00:00:00Z")]
    draft = _said(6, "review", "", state="PENDING", said=True)
    github.reviews = [draft]
    first = await GitHubSource().poll(params, "")
    later = "2026-01-03T00:00:00Z"
    github.talk += [
        # Past the first poll's pages, yet older than the watch.
        _said(2, "issuecomment", "2026-01-01T12:00:00Z"),
        _said(3, "issuecomment", later),
    ]
    github.reviews = [
        _said(4, "review", later, state="CHANGES_REQUESTED", said=True),
        _said(5, "review", later, state="COMMENTED", said=False),
        # Sent now, and it keeps the id it had as a draft.
        {**draft, "created_at": later, "state": "APPROVED"},
    ]
    second = await GitHubSource().poll(params, first.cursor)
    assert _new(second, first) == ["conversation:3", "review:4", "review:6"]
    comment, review = second.items[-3:-1]
    assert comment.title == "New comment by ann on pull request 12"
    assert (review.title, review.status) == (
        "New review by ann on pull request 12",
        "changes_requested",
    )
    assert "repos/o/r/issues/12/comments?per_page=100&since=2025-12-31T23:59:59Z" in github.read
    third = await GitHubSource().poll(params, second.cursor)
    assert _new(third, second) == []


@pytest.mark.asyncio
async def test_a_repository_watch_reads_the_conversation_but_not_issues(github) -> None:
    params = GitHubSource().validate({"repo": "o/r", "events": "comments"})
    first = await GitHubSource().poll(params, "")
    later = "2099-01-01T00:00:00Z"
    issue = "https://github.com/o/pull/issues/3#issuecomment-8"
    github.talk = [
        _said(8, "issuecomment", later, html_url=issue),
        _said(7, "issuecomment", later),
    ]
    second = await GitHubSource().poll(params, first.cursor)
    assert _new(second, first) == ["conversation:7"]
    assert second.items[-1].title == "New comment by ann on pull request 12"
    assert not any("/reviews" in path for path in github.read)


@pytest.mark.asyncio
async def test_a_run_that_fails_again_is_news_again(github) -> None:
    params = GitHubSource().validate({"repo": "o/r", "events": "failed_checks"})
    run = {"id": 5, "name": "CI", "html_url": "https://r/5", "run_attempt": 1,
           "updated_at": "2026-01-02T00:00:00Z", "conclusion": "failure", "head_branch": "main"}  # fmt: skip
    github.runs = [run]
    first = await GitHubSource().poll(params, "")
    assert _new(await GitHubSource().poll(params, first.cursor), first) == []
    github.runs = [{**run, "run_attempt": 2, "updated_at": "2026-01-03T00:00:00Z"}]
    second = await GitHubSource().poll(params, first.cursor)
    assert _new(second, first) == ["run:5"]
    assert second.items[0].title == "Check failed: CI on main"


@pytest.mark.asyncio
async def test_an_old_run_that_fails_again_is_found_on_the_second_page(github, monkeypatch) -> None:
    params = GitHubSource().validate({"repo": "o/r", "events": "failed_checks"})
    runs = [
        {"id": n, "name": "CI", "html_url": f"https://r/{n}", "run_attempt": 1,
         "created_at": f"2026-01-02T00:{n // 60:02}:{n % 60:02}Z", "head_branch": "main",
         "updated_at": f"2026-01-02T00:{n // 60:02}:{n % 60:02}Z", "conclusion": "failure"}
        for n in range(150, 0, -1)
    ]  # fmt: skip

    def api(path: str, jq: str) -> list[dict]:
        page = int(path.partition("&page=")[2] or 1)
        return runs[(page - 1) * 100 : page * 100]

    monkeypatch.setattr(forges, "_gh_api", api)
    # Failed again before the watch began, after every run on the first page.
    runs[120] = {**runs[120], "run_attempt": 2, "updated_at": "2026-01-02T12:00:00Z"}
    first = await GitHubSource().poll(params, "")
    second = await GitHubSource().poll(params, first.cursor)
    assert _new(second, first) == []
    runs[-1] = {**runs[-1], "run_attempt": 2, "updated_at": "2026-01-03T00:00:00Z"}
    third = await GitHubSource().poll(params, second.cursor)
    assert _new(third, second) == ["run:1"]


@pytest.mark.asyncio
async def test_one_pull_request_reads_only_its_own_lists(github) -> None:
    params = GitHubSource().validate({"repo": "https://github.com/o/r", "pull_request": "#12"})
    github.pulls = [_pull(12, sha="abc")]
    github.checks = [
        {"id": 1, "name": "lint", "html_url": "u", "completed_at": "", "conclusion": "failure"}
    ]
    github.statuses = [
        {"id": 7, "context": "ci/build", "target_url": "u", "updated_at": "", "state": "error"},
        {"id": 8, "context": "ci/docs", "target_url": "u", "updated_at": "", "state": "success"},
    ]
    result = await GitHubSource().poll(params, "")
    assert [i.id for i in result.items] == ["pr:12", "check:1", "status:7"]
    assert github.read[0] == "repos/o/r/pulls/12"
    assert all("/12" in p or "commits/abc" in p for p in github.read)


@pytest.mark.parametrize(
    "params",
    [
        {"repo": "just-a-name"},
        {"repo": "https://evil.test/o/r"},
        {"repo": "o/r/extra"},
        {"repo": "o/.."},
        {"repo": "o/r", "pull_request": "12; rm"},
        {"repo": "o/r", "pull_request": "#"},
        {"repo": "o/r", "events": "everything"},
        {"repo": "o/r", "self": "a b"},
        {},
    ],
)
def test_a_setting_that_names_no_repository_is_refused(params: dict) -> None:
    with pytest.raises(WatchError) as failed:
        GitHubSource().validate(params)
    assert failed.value.code == "invalid"


@pytest.mark.parametrize(
    ("stderr", "code"),
    [
        ("HTTP 401: Bad credentials", "auth"),
        ("HTTP 404: Not Found", "not_found"),
        ("HTTP 403: API rate limit exceeded", "rate_limited"),
        ("HTTP 502: Bad Gateway", "unavailable"),
    ],
)
@pytest.mark.asyncio
async def test_a_github_failure_has_the_watchs_code(monkeypatch, stderr: str, code: str) -> None:
    monkeypatch.setattr(provider_cli, "resolve_monitor_gh", lambda: "/usr/bin/gh")
    monkeypatch.setattr(
        github_runner,
        "run_gh",
        lambda argv, **_: subprocess.CompletedProcess(argv, 1, "", stderr),
    )
    with pytest.raises(WatchError) as failed:
        await GitHubSource().poll({"repo": "o/r", "events": "comments"}, "")
    assert failed.value.code == code
    assert "GitHub" in str(failed.value)


@pytest.mark.asyncio
async def test_a_missing_gh_asks_to_install_it_not_to_sign_in(monkeypatch) -> None:
    def missing() -> str:
        raise github_runner.SetupError("gh is not installed")

    monkeypatch.setattr(provider_cli, "resolve_monitor_gh", missing)
    with pytest.raises(WatchError) as failed:
        await GitHubSource().poll({"repo": "o/r", "events": "comments"}, "")
    assert failed.value.code == "setup"
    assert "Install `gh`" in str(failed.value) and "sign-in" not in str(failed.value)


@pytest.mark.asyncio
async def test_a_missing_glab_asks_to_install_it_not_to_sign_in(gitlab, monkeypatch) -> None:
    def missing(host: str, endpoint: str) -> object:
        raise github_runner.SetupError("no usable `glab` CLI found")

    monkeypatch.setattr(gitlab_merge_request, "read_gitlab_api", missing)
    with pytest.raises(WatchError) as failed:
        await GitLabSource().poll({"project": "https://gitlab.com/g/p", "events": "comments"}, "")
    assert failed.value.code == "setup"
    assert "Install `glab`" in str(failed.value) and "sign-in" not in str(failed.value)


# -- GitLab --


@pytest.fixture
def gitlab(monkeypatch):
    answers = SimpleNamespace(merges=[], opened=[], events=[], notes=[], pipelines=[], read=[])

    def api(host: str, endpoint: str) -> object:
        answers.read.append((host, endpoint))
        for mark, rows in (
            ("/events?", answers.events),
            ("/notes?", answers.notes),
            ("/pipelines", answers.pipelines),
            ("state=opened", answers.opened),
        ):
            if mark in endpoint:
                return rows
        return answers.merges

    monkeypatch.setattr(gitlab_merge_request, "read_gitlab_api", api)
    monkeypatch.setattr(forges, "_gitlab_roots", lambda: {"gitlab.com": "", "gl.test": "/git"})
    return answers


@pytest.mark.asyncio
async def test_a_gitlab_project_reports_the_same_kinds_of_news(gitlab) -> None:
    params = GitLabSource().validate({"project": "https://gl.test/git/g/sub/p/-/merge_requests"})
    assert params["project"] == "https://gl.test/git/g/sub/p"
    first = await GitLabSource().poll(params, "")
    later = "2099-01-01T02:00:00+02:00"
    gitlab.merges = [
        {"iid": 3, "title": "T", "state": "opened", "draft": True, "sha": "abc", "created_at": later,
         "web_url": "https://gl.test/git/g/sub/p/-/merge_requests/3", "description": "SECRET"}
    ]  # fmt: skip
    note = {"id": 5, "noteable_type": "MergeRequest", "noteable_iid": 3, "body": "SECRET"}
    gitlab.events = [
        {"author_username": "ann", "created_at": later, "note": note},
        {"author_username": "ann", "created_at": later, "note": {**note, "id": 6, "noteable_type": "Issue"}},
    ]  # fmt: skip
    gitlab.pipelines = [
        {"id": 9, "status": "failed", "ref": "main", "updated_at": later, "web_url": "u"}
    ]
    second = await GitLabSource().poll(params, first.cursor)
    assert _new(second, first) == ["pr:3", "comment:5", "pipeline:9"]
    assert second.items[0].status == "draft"
    assert second.items[1].url == "https://gl.test/git/g/sub/p/-/merge_requests/3#note_5"
    assert "SECRET" not in repr(second)
    assert {host for host, _ in gitlab.read} == {"gl.test"}
    assert all("projects/g%2Fsub%2Fp/" in endpoint for _, endpoint in gitlab.read)


@pytest.mark.asyncio
async def test_one_merge_request_leaves_out_system_notes(gitlab) -> None:
    params = GitLabSource().validate(
        {"project": "g/p", "pull_request": "!3", "events": "comments, failed_checks"}
    )
    gitlab.notes = [
        {"id": 1, "system": True, "created_at": "", "author": {"username": "x"}},
        {"id": 2, "system": False, "created_at": "", "author": {"username": "ann"}},
    ]
    gitlab.pipelines = [{"id": 1, "status": "success"}, {"id": 2, "status": "failed"}]
    result = await GitLabSource().poll(params, "")
    assert [i.id for i in result.items] == ["comment:2", "pipeline:2"]
    gitlab.pipelines.insert(0, {"id": 3, "status": "failed"})
    later = await GitLabSource().poll(params, result.cursor)
    assert _new(later, result) == ["pipeline:3"]
    for status, news in (("running", []), ("failed", ["pipeline:3"]), ("failed", [])):
        gitlab.pipelines[0]["status"] = status
        before, later = later, await GitLabSource().poll(params, later.cursor)
        assert [n for n in _new(later, before) if n == "pipeline:3"] == news


def test_an_address_that_cannot_be_read_is_refused(gitlab) -> None:
    with pytest.raises(WatchError, match="group/project"):
        GitLabSource().validate({"project": "https://[gl.test/g/p"})


def test_a_gitlab_host_the_owner_did_not_allow_is_refused(gitlab) -> None:
    with pytest.raises(WatchError, match="gitlab_hosts"):
        GitLabSource().validate({"project": "https://other.test/g/p"})


@pytest.mark.asyncio
async def test_a_gitlab_host_taken_off_the_list_later_is_not_called(gitlab, monkeypatch) -> None:
    params = GitLabSource().validate({"project": "https://gl.test/git/g/p"})
    monkeypatch.setattr(forges, "_gitlab_roots", lambda: {"gitlab.com": ""})
    with pytest.raises(WatchError):
        await GitLabSource().poll(params, "")
    assert gitlab.read == []


@pytest.mark.asyncio
async def test_a_gitlab_failure_has_the_watchs_code(gitlab, monkeypatch) -> None:
    def refuse(host: str, endpoint: str) -> object:
        raise PullRequestProviderError(ProviderErrorKind.AUTHENTICATION)

    monkeypatch.setattr(gitlab_merge_request, "read_gitlab_api", refuse)
    with pytest.raises(WatchError) as failed:
        await GitLabSource().poll({"project": "https://gitlab.com/g/p", "events": "comments"}, "")
    assert failed.value.code == "auth"


@pytest.mark.asyncio
@pytest.mark.parametrize("source", [GitHubSource, GitLabSource])
async def test_a_slow_forge_is_asked_for_no_more_pages(monkeypatch, source) -> None:
    """Each request has its own limit, so the poll needs one over all of them."""
    clock = ManualClock()
    clock.install(monkeypatch, forges)
    asked = []

    def slow(*args) -> list[dict]:
        asked.append(args)
        clock.advance(forges._TIMEOUT_SECONDS - 1)
        return [_pull(n) for n in range(100)]

    monkeypatch.setattr(forges, "_gh_api", slow)
    monkeypatch.setattr(forges, "_glab_api", slow)
    params = {"repo": "o/r", "project": "https://gitlab.com/g/p", "events": "comments"}
    with pytest.raises(WatchError, match="too long to answer") as raised:
        await source().poll(params, forges._Cursor(start="2020-01-01T00:00:00Z").dump())
    assert raised.value.code == "unavailable"
    longest = len(asked) * forges._TIMEOUT_SECONDS
    assert forges._READS_SECONDS <= longest < service.POLL_TIMEOUT_SECONDS
