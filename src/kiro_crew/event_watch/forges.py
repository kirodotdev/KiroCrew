"""GitHub and GitLab as watch sources, through the ``gh`` and ``glab`` sign-ins.

Both read a few list endpoints per poll and never a comment's body. The calls are the
ones the pull-request monitors make: ``github_runner.run_gh`` and
``monitoring.gitlab_merge_request.read_gitlab_api``, with those CLIs' own credentials.

A list endpoint shows the most recently updated entries, so an old pull request that gets
a comment appears in it although nothing worth a wake changed. The cursor remembers each
pull request's last version and when the watch started, which tells the two apart. It also
remembers how far each list was read, so a busy project is read back to there.
"""

from __future__ import annotations

import json
import math
import re
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import quote, urlparse

from kiro_crew.event_watch.sources import (
    PollResult,
    WatchError,
    WatchField,
    WatchItem,
    required_text,
)

EVENTS = ("pull_requests", "comments", "failed_checks")
_EVENTS_HELP = "What to look at: pull_requests, comments, failed_checks. All when empty."
_SELF_HELP = "Comments by this account do not wake the agent. Use the one it posts with."

_TIMEOUT_SECONDS = 30.0
#: After this long a poll asks for no further page, so its last request still ends inside
#: ``service.POLL_TIMEOUT_SECONDS`` and its worker is free once the poll is given up.
_READS_SECONDS = 90.0
_PAGE = 50
#: Pages of one list a poll reads. What is past them is reported as one item of its own.
_PAGES_MAX = 4
#: Pages read of a list whose old rows can fail again without moving up in it.
_RERUN_PAGES = 2
#: A list position older than every row: read the list to its end.
_BEGINNING = "0"
#: Before the version of an old request that was only recorded.
_QUIET = "~"
_VERSIONS_MAX = 1000
_ACCOUNT_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._\[\]-]{0,99}")

_MESSAGES = {
    "auth": "{label} refused the sign-in. Sign in with `{cli} auth login`, then resume.",
    "setup": "Kiro Crew cannot run `{cli}` on its computer. Install `{cli}` there, then try again.",
    "not_found": "{label} has no such project, or this sign-in cannot see it.",
    "rate_limited": "{label} is rate limiting this sign-in.",
    "unavailable": "{label} did not answer.",
}


@dataclass
class _Cursor:
    """What a forge watch remembers: when it started, each request's last version, and
    the newest time each list showed."""

    start: str = ""
    versions: dict[str, str] = field(default_factory=dict)
    newest: dict[str, str] = field(default_factory=dict)
    #: Every open request has a version here, so an open one without was closed before.
    complete: bool = False
    #: Set by a first poll that found more open requests than it reads. Not stored.
    partial: bool = False

    @classmethod
    def load(cls, raw: str) -> _Cursor:
        if not raw:
            return cls()
        try:
            data = json.loads(raw)
            versions, newest = (
                {str(k): str(v) for k, v in data[name].items()} for name in ("versions", "newest")
            )
            return cls(str(data["start"]), versions, newest, data.get("complete") is True)
        except (ValueError, KeyError, TypeError, AttributeError):
            raise WatchError("invalid", "the watch's saved position is damaged") from None

    def dump(self) -> str:
        excess = max(0, len(self.versions) - _VERSIONS_MAX)
        # The longest unchanged go first, and a closed one before an open one.
        ended = [key for key, version in self.versions.items() if not _is_open(version)]
        spare = [*ended, *(key for key in self.versions if key not in set(ended))]
        dropped = set(spare[:excess])
        return json.dumps(
            {
                "start": self.start,
                "versions": {k: v for k, v in self.versions.items() if k not in dropped},
                "newest": self.newest,
                "complete": self.complete and excess <= len(ended),
            }
        )


def _is_open(version: str) -> bool:
    return version.partition("@")[0].endswith((":open", ":draft"))


@dataclass(frozen=True)
class _Request:
    """One pull or merge request, in the words both forges share."""

    number: int
    title: str
    url: str
    state: str
    sha: str
    created: str
    updated: str
    #: When it was merged or closed; empty while it is open.
    ended: str = ""


def _requests(rows: list[_Request], cursor: _Cursor, *, first: bool, noun: str) -> list[WatchItem]:
    """The items for *rows*, with *cursor* brought up to date.

    A request the watch has no version for is news only when it was opened, merged or
    closed after the watch started, or is open although it was not then. Any other is only
    recorded, and stays out until its version changes.
    """
    items = []
    for row in rows:
        key = str(row.number)
        now = f"{row.sha[:12]}:{row.state}@"
        known = cursor.versions.pop(key, None)
        # Kept while nothing here changed. The time tells a request that was closed and
        # opened again at one commit from the open one it was before.
        same = known is not None and known.removeprefix(_QUIET).startswith(now)
        version = known.removeprefix(_QUIET) if known and same else now + row.updated
        reopened = cursor.complete and _is_open(now)
        old = known is None and max(row.created, row.ended) < cursor.start and not reopened
        quiet = not first and (old or known == _QUIET + version)
        cursor.versions[key] = _QUIET + version if quiet else version
        if quiet:
            continue
        items.append(
            WatchItem(f"pr:{key}", version, f"{noun} {key}: {row.title}", row.url, row.state)
        )
    return items


def _rows(raw: object) -> list[dict[str, Any]]:
    if not isinstance(raw, list) or not all(isinstance(row, dict) for row in raw):
        raise WatchError("unavailable", "the answer was not a list")
    return raw


#: ``until``: when the poll on this worker stops asking for more.
_reads = threading.local()


def _require_time() -> None:
    if time.monotonic() >= getattr(_reads, "until", math.inf):
        raise WatchError("unavailable", "it took too long to answer")


def _pages(
    read: Callable[[str], list[dict[str, Any]]], size: int, *, by: str, since: str, least: int = 1
) -> tuple[list[dict[str, Any]], bool]:
    """The rows of a newest-first list back to *since*, and whether more were left.

    *read* takes what to add to the address for a page. *by* is the time the list is
    sorted by; *least* pages are read whatever it says. With no *since* that is enough:
    there is nothing to compare. A row that moved to the next page meanwhile is there
    twice, which makes no second item.
    """
    rows: list[dict[str, Any]] = []
    for page in range(1, _PAGES_MAX + 1):
        _require_time()
        got = read(f"&page={page}" if page > 1 else "")
        rows += got
        if len(got) < size:
            return rows, False
        if page < least or since == _BEGINNING:
            continue
        if not since or _stamp(got[-1].get(by)) < since:
            return rows, False
    # A last page that is just full may have nothing after it, or nothing of this time.
    _require_time()
    rest = read(f"&page={_PAGES_MAX + 1}")
    whole = not since or since == _BEGINNING
    return rows, bool(rest) and (whole or _stamp(rest[0].get(by)) >= since)


def _now() -> str:
    return datetime.fromtimestamp(time.time(), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _stamp(value: object) -> str:
    """An ISO 8601 time as UTC to the second, so two forges' times compare as text."""
    if not value:
        return ""
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return ""
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _common(clean: dict[str, str]) -> dict[str, str]:
    """Check the settings both forges share."""
    if "pull_request" in clean:
        number = clean["pull_request"].lstrip("#!")
        if not (number.isascii() and number.isdigit() and len(number) <= 9 and int(number)):
            raise WatchError("invalid", "The pull request must be its number")
        clean["pull_request"] = number
    events = [name for name in re.split(r"[\s,]+", clean.get("events", "")) if name]
    unknown = [name for name in events if name not in EVENTS]
    if unknown:
        raise WatchError("invalid", f"Unknown event: {unknown[0][:40]}")
    clean["events"] = ",".join(name for name in EVENTS if not events or name in events)
    account = clean.get("self", "").lstrip("@")
    if account:
        if _ACCOUNT_RE.fullmatch(account) is None:
            raise WatchError("invalid", "That is not an account name")
        clean["self"] = account
    return clean


def _failure(kind: str, *, label: str, cli: str) -> WatchError:
    """A provider error kind (``ProviderErrorKind.value``) as the watch's own code."""
    code = {
        "authentication": "auth",
        "authorization": "auth",
        "setup": "setup",
        "not_found": "not_found",
        "rate_limited": "rate_limited",
    }.get(kind, "unavailable")
    return WatchError(code, _MESSAGES[code].format(label=label, cli=cli))


def _second_before(stamp: str) -> str:
    """One second before *stamp*: a list read from there shows that second's late rows too."""
    return _stamp(datetime.fromisoformat(stamp.replace("Z", "+00:00")) - timedelta(seconds=1))


def _last_part(address: object) -> str:
    return str(address or "").rpartition("/")[2]


def _by_self(login: str, params: dict[str, str]) -> bool:
    return bool(login) and login.casefold() == params.get("self", "").casefold()


# -- GitHub --


def _gh_api(path: str, jq: str) -> list[dict[str, Any]]:
    """One GET through ``gh``; *jq* drops every field that is not used, bodies included."""
    from kiro_crew.github_runner import run_gh
    from kiro_crew.monitoring.github_provider_errors import (
        classify_cli_error,
        provider_exception_kind,
        shared_cooldown,
    )
    from kiro_crew.monitoring.provider_cli import resolve_monitor_gh

    if shared_cooldown(time.time()) is not None:
        raise _failure("rate_limited", label="GitHub", cli="gh")
    try:
        proc = run_gh(
            [resolve_monitor_gh(), "api", path, "--jq", jq],
            timeout=_TIMEOUT_SECONDS,
            audit_caller="core:event-watch",
            audit_source="event-watch",
            pin_host="github.com",
        )
    except Exception as exc:
        kind = provider_exception_kind(exc).value
        raise _failure(kind, label="GitHub", cli="gh") from exc
    if proc.returncode != 0:
        kind = classify_cli_error(proc.stderr or "").value
        raise _failure(kind, label="GitHub", cli="gh")
    try:
        return _rows(json.loads(proc.stdout or ""))
    except ValueError as exc:
        raise WatchError("unavailable", "GitHub's answer could not be read") from exc


_GH_PULL = (
    "{number, title, html_url, state, draft, merged_at, closed_at, created_at, updated_at, "
    "sha: .head.sha}"
)
_GH_COMMENT = "{id, html_url, created_at, login: .user.login, pull_request_url}"
_GH_TALK = "{id, html_url, created_at, updated_at, login: .user.login}"
#: ``said``: a review without text of its own is news through its comments on the code.
#: One without a time is a draft its author has not sent.
_GH_REVIEW = (
    "{id, html_url, created_at: .submitted_at, login: .user.login, state, "
    'said: ((.body // "") != "")}'
)
_GH_RUN = "{id, name, html_url, run_attempt, created_at, updated_at, conclusion, head_branch}"
_GH_CHECK = "{id, name, html_url, completed_at, conclusion}"
_GH_STATUS = "{id, context, target_url, updated_at, state}"


def _gh_request(row: dict[str, Any]) -> _Request:
    state = "merged" if row.get("merged_at") else str(row.get("state") or "")
    if state == "open" and row.get("draft"):
        state = "draft"
    return _Request(
        number=int(row["number"]),
        title=str(row.get("title") or ""),
        url=str(row.get("html_url") or ""),
        state=state,
        sha=str(row.get("sha") or ""),
        created=_stamp(row.get("created_at")),
        updated=_stamp(row.get("updated_at")),
        ended=_stamp(row.get("closed_at")),
    )


class _Forge:
    """What both sources do around their reads."""

    kind = ""
    label = ""
    min_interval_seconds = 60
    choices = {"events": EVENTS}

    async def poll(self, params: dict[str, str], cursor: str) -> PollResult:
        from kiro_crew.event_watch.executor import run_blocking

        return await run_blocking(self._poll, params, cursor)

    def _poll(self, params: dict[str, str], cursor: str) -> PollResult:
        _reads.until = time.monotonic() + _READS_SECONDS
        position = _Cursor.load(cursor)
        first = not position.start
        started = _now()
        try:
            items, newest = self._read(params, position, first)
        except (KeyError, TypeError, AttributeError) as exc:
            raise WatchError("unavailable", f"{self.label}'s answer had no such field") from exc
        if first:
            # The forge's own clock when it gave one: this machine's may be ahead of it.
            position.start = newest or started
        return PollResult(tuple(items), position.dump(), position.partial)

    def _read(
        self, params: dict[str, str], position: _Cursor, first: bool
    ) -> tuple[list[WatchItem], str]:
        raise NotImplementedError

    def _news(
        self,
        name: str,
        read: Callable[[str], list[dict[str, Any]]],
        size: int,
        position: _Cursor,
        items: list[WatchItem],
        *,
        by: str,
        least: int = 1,
    ) -> list[dict[str, Any]]:
        """The rows of the list *name* since the last poll; an item says when some are left.

        *least* is for a list sorted by when a row was made whose rows change later.
        """
        since = position.newest.get(name) or position.start
        rows, more = _pages(read, size, by=by, since=since, least=least)
        newest = max([since, *(_stamp(row.get(by)) for row in rows)])
        position.newest[name] = newest
        if more:
            title = f"More {name} than one check lists. Look on {self.label} for the rest"
            items.append(WatchItem(f"more:{name}", newest, title))
        return rows


class GitHubSource(_Forge):
    kind = "github"
    label = "GitHub"
    fields = (
        WatchField("repo", "Repository", help="owner/name, or the repository's address."),
        WatchField(
            "pull_request", "Pull request", required=False, help="Its number. All when empty."
        ),
        WatchField("events", "Events", required=False, help=_EVENTS_HELP),
        WatchField("self", "Ignore comments by", required=False, help=_SELF_HELP),
    )

    def validate(self, params: dict[str, str]) -> dict[str, str]:
        from kiro_crew.github_runner import RepoUrlError, parse_github_repo_url

        clean = required_text(params, self.fields)
        link = clean["repo"] if "://" in clean["repo"] else f"https://github.com/{clean['repo']}"
        try:
            owner, name = parse_github_repo_url(link)
        except (RepoUrlError, ValueError):
            raise WatchError("invalid", "Use owner/name or a github.com address") from None
        if "://" not in clean["repo"] and clean["repo"].count("/") != 1:
            raise WatchError("invalid", "Use owner/name or a github.com address")
        clean["repo"] = f"{owner}/{name}"
        return _common(clean)

    def _read(
        self, params: dict[str, str], position: _Cursor, first: bool
    ) -> tuple[list[WatchItem], str]:
        repo = f"repos/{params['repo']}"
        number = params.get("pull_request", "")
        events = params["events"].split(",")
        items: list[WatchItem] = []
        stamps: list[str] = []
        sha = ""
        # A first poll takes the forge's time from it, so no older comment is news later.
        if number and (first or events != ["comments"]):
            pulls = _gh_api(f"{repo}/pulls/{number}", f"[{_GH_PULL}]")
            sha = str(pulls[0].get("sha") or "")
        elif not number and "pull_requests" in events:
            query = f"{repo}/pulls?sort=updated&direction=desc"

            def pulls_in(state: str, size: int) -> Callable[[str], list[dict[str, Any]]]:
                address = f"{query}&state={state}&per_page={size}"
                return lambda page: _gh_api(address + page, f"[.[] | {_GH_PULL}]")

            pulls = self._news(
                "pull requests", pulls_in("all", _PAGE), _PAGE, position, items,
                by="updated_at",
            )  # fmt: skip
            if first:
                # The versions of the open ones, so the first push to an old one is seen.
                open_ones, more = _pages(pulls_in("open", 100), 100, by="", since=_BEGINNING)
                position.complete, position.partial = not more, more
                listed = {row["number"] for row in pulls}
                pulls = [*(r for r in open_ones if r["number"] not in listed), *pulls]
        else:
            pulls = []
        stamps += [_stamp(row.get("updated_at")) for row in pulls]
        if "pull_requests" in events:
            rows = [_gh_request(row) for row in pulls]
            items += _requests(rows, position, first=first or bool(number), noun="Pull request")
        if "comments" in events:
            for name, what, on, row in self._comments(repo, number, position, items):
                created = _stamp(row.get("created_at"))
                stamps.append(created)
                login = str(row.get("login") or "")
                if (not first and created < position.start) or _by_self(login, params):
                    continue
                title = f"New {what} by {login or 'someone'} on pull request {on}"
                url, status = str(row.get("html_url") or ""), str(row.get("state") or "").lower()
                items.append(WatchItem(f"{name}:{row['id']}", "", title, url, status))
        if "failed_checks" in events:
            items += self._failed_checks(repo, sha, position, first, stamps)
        return items, max(stamps, default="")

    def _comments(
        self, repo: str, number: str, position: _Cursor, items: list[WatchItem]
    ) -> list[tuple[str, str, str, dict[str, Any]]]:
        """``(item name, what it is, pull request, row)`` of the latest comments and reviews.

        GitHub keeps them in three lists: the comments on the code, the conversation, and
        the reviews' own text, which it lists for one pull request only.
        """
        scope = f"{repo}/pulls/{number}" if number else f"{repo}/pulls"
        newest_first = "sort=created&direction=desc&per_page=100"
        on_code = self._news(
            "comments",
            lambda page: _gh_api(
                f"{scope}/comments?{newest_first}{page}", f"[.[] | {_GH_COMMENT}]"
            ),
            100, position, items, by="created_at",
        )  # fmt: skip
        found = [
            ("comment", "review comment", _last_part(row.get("pull_request_url")), row)
            for row in on_code
        ]
        if not number:
            # This list holds the comments on issues too.
            talk = self._news(
                "conversation comments",
                lambda page: _gh_api(
                    f"{repo}/issues/comments?{newest_first}{page}", f"[.[] | {_GH_TALK}]"
                ),
                100, position, items, by="created_at",
            )  # fmt: skip
            for row in talk:
                address = str(row.get("html_url") or "").partition("#")[0]
                if address.rsplit("/", 2)[-2:-1] == ["pull"]:
                    found.append(("conversation", "comment", _last_part(address), row))
            return found
        # Oldest first and only from a time on, so what one poll leaves is in the next.
        since = position.newest.get("conversation comments") or position.start
        after = f"&since={_second_before(since)}" if since else ""
        talk, _ = _pages(
            lambda page: _gh_api(
                f"{repo}/issues/{number}/comments?per_page=100{after}{page}",
                f"[.[] | {_GH_TALK}]",
            ),
            100, by="", since=_BEGINNING,
        )  # fmt: skip
        position.newest["conversation comments"] = max(
            [since, *(_stamp(row.get("updated_at")) for row in talk)]
        )
        reviews, more = _pages(
            lambda page: _gh_api(f"{scope}/reviews?per_page=100{page}", f"[.[] | {_GH_REVIEW}]"),
            100, by="", since=_BEGINNING,
        )  # fmt: skip
        if more:
            title = "This pull request has more reviews than one check lists"
            items.append(WatchItem("more:reviews", "", title))
        found += [("conversation", "comment", number, row) for row in talk]
        found += [
            ("review", "review", number, row)
            for row in reviews
            if row.get("said") and row.get("created_at")
        ]
        return found

    def _failed_checks(
        self, repo: str, sha: str, position: _Cursor, first: bool, stamps: list[str]
    ) -> list[WatchItem]:
        items: list[WatchItem] = []
        if sha:
            commit = f"{repo}/commits/{quote(sha, safe='')}"
            checks, more = _pages(
                lambda page: _gh_api(
                    f"{commit}/check-runs?filter=latest&per_page=100{page}",
                    f"[.check_runs[] | {_GH_CHECK}]",
                ),
                100, by="", since=_BEGINNING,
            )  # fmt: skip
            # A CI service outside GitHub Actions may report this older way instead.
            statuses, more_statuses = _pages(
                lambda page: _gh_api(
                    f"{commit}/status?per_page=100{page}", f"[.statuses[] | {_GH_STATUS}]"
                ),
                100, by="", since=_BEGINNING,
            )  # fmt: skip
            if more or more_statuses:
                title = "This commit has more checks than one check lists"
                items.append(WatchItem("more:checks", sha, title))
            for row in checks:
                stamps.append(_stamp(row.get("completed_at")))
                if row.get("conclusion") not in ("failure", "timed_out"):
                    continue
                title = f"Check failed: {row.get('name') or ''}"
                url, status = str(row.get("html_url") or ""), str(row.get("conclusion") or "")
                items.append(WatchItem(f"check:{row['id']}", "", title, url, status))
            for row in statuses:
                stamps.append(_stamp(row.get("updated_at")))
                status = str(row.get("state") or "")
                if status not in ("failure", "error"):
                    continue
                title = f"Check failed: {row.get('context') or ''}"
                url = str(row.get("target_url") or "")
                items.append(WatchItem(f"status:{row['id']}", "", title, url, status))
            return items
        address = f"{repo}/actions/runs?status=failure&per_page=100"
        runs = self._news(
            "failed runs",
            lambda page: _gh_api(address + page, f"[.workflow_runs[] | {_GH_RUN}]"),
            100, position, items, by="created_at", least=_RERUN_PAGES,
        )  # fmt: skip
        for row in runs:
            updated = _stamp(row.get("updated_at"))
            stamps.append(updated)
            if not first and updated < position.start:
                continue
            title = f"Check failed: {row.get('name') or ''} on {row.get('head_branch') or ''}"
            url, status = str(row.get("html_url") or ""), str(row.get("conclusion") or "")
            attempt = str(row.get("run_attempt") or 1)
            items.append(WatchItem(f"run:{row['id']}", attempt, title, url, status))
        return items


# -- GitLab --

_GITLAB_COM = "gitlab.com"
_GITLAB_SEGMENT = r"(?!\.{1,2}(?:/|\Z))[A-Za-z0-9_.][A-Za-z0-9_.+-]{0,254}"
_GITLAB_PROJECT_RE = re.compile(rf"{_GITLAB_SEGMENT}(?:/{_GITLAB_SEGMENT})+")


def _gitlab_roots() -> dict[str, str]:
    """``{host: url root}`` of the instances the owner allows (``dashboard.gitlab_hosts``)."""
    from kiro_crew.config.loader import KiroCrewConfig
    from kiro_crew.config.sections import split_gitlab_host_entry

    hosts = KiroCrewConfig.load().dashboard.gitlab_hosts
    return {_GITLAB_COM: "", **dict(split_gitlab_host_entry(entry) for entry in hosts)}


def _gitlab_project(address: str) -> tuple[str, str]:
    """``(host, project path)`` of a stored project address, held to the allowed hosts."""
    try:
        parsed = urlparse(address)
    except ValueError:
        raise WatchError("invalid", "Use group/project or the project's address") from None
    host = parsed.netloc.lower().removeprefix("www.")
    roots = _gitlab_roots()
    if parsed.scheme != "https" or host not in roots:
        raise WatchError(
            "auth", "Add this GitLab host to dashboard.gitlab_hosts in config.json first"
        )
    path = parsed.path.removeprefix(roots[host]).partition("/-/")[0].strip("/")
    path = path.removesuffix(".git")
    if _GITLAB_PROJECT_RE.fullmatch(path) is None:
        raise WatchError("invalid", "Use group/project or the project's address")
    return host, path


def _glab_api(host: str, endpoint: str) -> list[dict[str, Any]]:
    from kiro_crew.monitoring.github_provider_errors import provider_exception_kind
    from kiro_crew.monitoring.gitlab_merge_request import read_gitlab_api
    from kiro_crew.monitoring.pull_request import PullRequestProviderError

    try:
        raw = read_gitlab_api(host, endpoint)
    except PullRequestProviderError as exc:
        raise _failure(exc.kind.value, label="GitLab", cli="glab") from exc
    except ValueError as exc:
        raise WatchError("unavailable", "GitLab's answer could not be read") from exc
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        kind = provider_exception_kind(exc).value
        raise _failure(kind, label="GitLab", cli="glab") from exc
    return _rows([raw] if isinstance(raw, dict) else raw)


def _gl_request(row: dict[str, Any]) -> _Request:
    state = str(row.get("state") or "")
    if state == "opened":
        state = "draft" if row.get("draft") else "open"
    return _Request(
        number=int(row["iid"]),
        title=str(row.get("title") or ""),
        url=str(row.get("web_url") or ""),
        state=state,
        sha=str(row.get("sha") or ""),
        created=_stamp(row.get("created_at")),
        updated=_stamp(row.get("updated_at")),
        ended=max(_stamp(row.get("merged_at")), _stamp(row.get("closed_at"))),
    )


def _failures(position: _Cursor, row: dict[str, Any]) -> str:
    """How often the pipeline *row* was seen to turn to failed, for a row with no time."""
    key, state = f"pipeline:{row['id']}", str(row.get("status") or "")
    count, _, last = position.versions.pop(key, "0:").partition(":")
    if state == "failed" != last:
        count = str(int(count) + 1)
    position.versions[key] = f"{count}:{state}"
    return count


class GitLabSource(_Forge):
    kind = "gitlab"
    label = "GitLab"
    fields = (
        WatchField("project", "Project", help="group/project, or the project's address."),
        WatchField(
            "pull_request", "Merge request", required=False, help="Its number. All when empty."
        ),
        WatchField("events", "Events", required=False, help=_EVENTS_HELP),
        WatchField("self", "Ignore comments by", required=False, help=_SELF_HELP),
    )

    def validate(self, params: dict[str, str]) -> dict[str, str]:
        clean = required_text(params, self.fields)
        address = clean["project"]
        if "://" not in address:
            address = f"https://{_GITLAB_COM}/{address}"
        host, path = _gitlab_project(address)
        clean["project"] = f"https://{host}{_gitlab_roots()[host]}/{path}"
        return _common(clean)

    def _read(
        self, params: dict[str, str], position: _Cursor, first: bool
    ) -> tuple[list[WatchItem], str]:
        host, path = _gitlab_project(params["project"])
        api = f"projects/{quote(path, safe='')}"
        number = params.get("pull_request", "")
        events = params["events"].split(",")
        items: list[WatchItem] = []
        stamps: list[str] = []
        if "pull_requests" in events:
            if number:
                merges = _glab_api(host, f"{api}/merge_requests/{number}")
            else:
                query = f"{api}/merge_requests?order_by=updated_at&sort=desc"
                merges = self._news(
                    "merge requests",
                    lambda page: _glab_api(host, f"{query}&state=all&per_page={_PAGE}{page}"),
                    _PAGE, position, items, by="updated_at",
                )  # fmt: skip
                if first:
                    open_ones, more = _pages(
                        lambda page: _glab_api(host, f"{query}&state=opened&per_page=100{page}"),
                        100, by="", since=_BEGINNING,
                    )  # fmt: skip
                    position.complete, position.partial = not more, more
                    listed = {row["iid"] for row in merges}
                    merges = [*(r for r in open_ones if r["iid"] not in listed), *merges]
            stamps += [_stamp(row.get("updated_at")) for row in merges]
            rows = [_gl_request(row) for row in merges]
            items += _requests(rows, position, first=first or bool(number), noun="Merge request")
        if "comments" in events:
            for note_id, created, login, on in self._notes(host, api, number, position, items):
                stamps.append(created)
                if (not first and created < position.start) or _by_self(login, params):
                    continue
                title = f"New comment by {login or 'someone'} on merge request {on}"
                url = f"{params['project']}/-/merge_requests/{on}#note_{note_id}"
                items.append(WatchItem(f"comment:{note_id}", "", title, url))
        if "failed_checks" in events:
            if number:
                address = f"{api}/merge_requests/{number}/pipelines?per_page={_PAGE}"
                by, least = "created_at", _RERUN_PAGES
            else:
                address = f"{api}/pipelines?status=failed&order_by=updated_at&per_page={_PAGE}"
                by, least = "updated_at", 1
            pipelines = self._news(
                "failed pipelines",
                lambda page: _glab_api(host, address + page),
                _PAGE, position, items, by=by, least=least,
            )  # fmt: skip
            failures = {
                row["id"]: _failures(position, row)
                for row in pipelines
                if not _stamp(row.get("updated_at"))
            }
            for row in pipelines:
                updated = _stamp(row.get("updated_at"))
                stamps.append(updated)
                # The list of one merge request may give no time; its IDs tell what is new.
                old = not first and bool(updated) and updated < position.start
                if row.get("status") != "failed" or old:
                    continue
                title = f"Pipeline failed on {row.get('ref') or ''}"
                url = str(row.get("web_url") or "")
                version = updated or failures[row["id"]]
                items.append(WatchItem(f"pipeline:{row['id']}", version, title, url, "failed"))
        return items, max(stamps, default="")

    def _notes(
        self, host: str, api: str, number: str, position: _Cursor, items: list[WatchItem]
    ) -> list[tuple[int, str, str, str]]:
        """``(id, created, author, merge request)`` of the latest people's comments."""
        if number:
            query = f"merge_requests/{number}/notes?sort=desc&order_by=created_at"
        else:
            query = "events?action=commented&target_type=note"
        rows = self._news(
            "comments",
            lambda page: _glab_api(host, f"{api}/{query}&per_page=100{page}"),
            100, position, items, by="created_at",
        )  # fmt: skip
        found = []
        if number:
            for row in rows:
                if row.get("system"):
                    continue
                login = str((row.get("author") or {}).get("username") or "")
                found.append((int(row["id"]), _stamp(row.get("created_at")), login, number))
            return found
        for row in rows:
            note = row.get("note") or {}
            if note.get("noteable_type") != "MergeRequest" or note.get("system"):
                continue
            login = str(row.get("author_username") or "")
            on = str(note.get("noteable_iid") or "")
            found.append((int(note["id"]), _stamp(row.get("created_at")), login, on))
        return found
