"""Contract tests for scripts/ci_shard_retry_ledger.py and its place in the nightly ledger pass.

Pinned:

* WRITER -- every record here is written by the shard retry's own writer
  (`ci_shard_retry.record_path`, `ci_shard_retry_record.row` and `.append`, the
  calls the plugin makes), so a field the plugin changes reaches these tests.
* CASE -- a test retried green on two pull requests that share no head commit
  is a case; one pull request, two that share a head, or a test that failed
  again is not.
* TRUST -- only a `pull_request` run of `ci.yml` in this repository counts; its
  pull request and head come from the API, and record text reaches the
  summary only through `ledger.cell`.
* UNREAD -- a record that cannot be read is listed as unread and read by a
  later pass, never counted as no retry; the calls are capped, and the oldest
  record is read first.
* CHAIN -- `retries.jsonl` rides the ledger's artifact: restored, extended, no
  record read twice, rows older than the window dropped; a failure in it never
  costs the ledger its pass.
* WIRING -- the prefixes, the groups and the window are `ci.yml`'s.
"""

from __future__ import annotations

import io
import json
import re
import zipfile
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
import yaml
from ci_shards_helpers import full_run_shards

from scripts import ci_shard_retry as RETRY
from scripts import ci_shard_retry_ledger as retries
from scripts import ci_shard_retry_record as record
from scripts import ci_test_selection_ledger_night as night
from scripts import ci_test_selection_step as step

ROOT = Path(__file__).resolve().parents[1]
REPO = "octo/crew"
BRANCH = "trunk"
TOKEN = "token-for-the-api"
BLOBS = "https://blobs.example.invalid/retry/"
TODAY = datetime(2026, 11, 30, 5, 11, tzinfo=timezone.utc)
ENV = {"GITHUB_REPOSITORY": REPO, "DEFAULT_BRANCH": BRANCH, "GH_TOKEN": TOKEN}
WINDOWS, LINUX = retries.ARTIFACTS
FLAKY = "test/test_kept.py::test_flaky"
OTHER = "test/test_other.py::test_once"
# The ledger's own artifact on the previous night's run, for a restore.
KEPT_RUN, KEPT_ARTIFACT = 900, 1


def _zip(members: dict[str, bytes]) -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as zipped:
        for name, body in members.items():
            zipped.writestr(name, body)
    return data.getvalue()


def _record(tmp_path: Path, *tests: tuple[str, bool], shard: str = "windows-3") -> bytes:
    """An uploaded record: the shard's writer on a runner, zipped as the upload stores it."""
    runner = tmp_path / f"runner-{len(list(tmp_path.glob('runner-*')))}"
    path = RETRY.record_path({"RUNNER_TEMP": str(runner)})
    rows = [
        record.row(nodeid, "AssertionError: 1 != 2", passed, shard, "sha-the-record-names")
        for nodeid, passed in tests
    ]
    record.append(path, rows)
    return _zip({path.name: path.read_bytes()})


def _run(run_id: int, pull: int | None = None, sha: str | None = None, **changed: Any) -> dict:
    """A `pull_request` run of `ci.yml` in this repository, as the API answers it."""
    return {
        "id": run_id,
        "path": retries.WORKFLOW_PATH,
        "event": retries.EVENT,
        "head_sha": sha or f"{run_id:040x}",
        "head_branch": f"branch-{run_id}",
        "html_url": f"https://github.com/{REPO}/actions/runs/{run_id}",
        "repository": {"full_name": REPO},
        "head_repository": {"full_name": REPO},
        "pull_requests": [{"number": pull}] if pull else [],
        **changed,
    }


class Api:
    """GitHub as a night reads it: the ledger's own artifact, and the shards' retry records."""

    def __init__(self) -> None:
        self.listed: dict[str, list[dict[str, Any]]] = {}
        self.runs: dict[int, dict[str, Any]] = {}
        self.archives: dict[int, bytes | tuple[int, dict[str, str], bytes]] = {}
        self.answers: dict[str, tuple[int, dict[str, str], bytes]] = {}
        self.sent: list[str] = []

    def upload(
        self,
        run: dict,
        group: int,
        archive: Any,
        day: datetime = TODAY,
        expired: bool = False,
        prefix: str = WINDOWS,
    ) -> int:
        artifact = 1000 + len(self.archives)
        self.runs[run["id"]] = run
        self.listed.setdefault(f"{prefix}{group}", []).insert(
            0,
            {
                "id": artifact,
                "name": f"{prefix}{group}",
                "expired": expired,
                "created_at": day.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "workflow_run": {"id": run["id"]},
            },
        )
        self.archives[artifact] = archive
        return artifact

    def keep(self, archive: bytes) -> None:
        """The previous night's ledger artifact, for the restore to find."""
        self.archives[KEPT_ARTIFACT] = archive

    def __call__(self, url: str, token: str) -> tuple[int, dict[str, str], bytes]:
        self.sent.append(url)
        assert token == ("" if url.startswith(BLOBS) else TOKEN)
        for part, answer in self.answers.items():
            if part in url:
                return answer
        if url.startswith(BLOBS):
            held = self.archives[int(url[len(BLOBS) :])]
            return held if isinstance(held, tuple) else (200, {}, held)
        listing = re.fullmatch(
            r".*/actions/artifacts\?name=([\w-]+)&per_page=(\d+)&page=(\d+)", url
        )
        if listing:
            name, per, page = listing.group(1), int(listing.group(2)), int(listing.group(3))
            items = self.listed.get(name, [])[(page - 1) * per : page * per]
            return 200, {}, json.dumps({"artifacts": items}).encode()
        zipped = re.fullmatch(r".*/actions/artifacts/(\d+)/zip", url)
        if zipped:
            return 302, {"location": f"{BLOBS}{zipped.group(1)}"}, b""
        if "/actions/workflows/" in url:
            runs = [_kept_run()] if KEPT_ARTIFACT in self.archives else []
            return 200, {}, json.dumps({"total_count": len(runs), "workflow_runs": runs}).encode()
        if re.fullmatch(rf".*/actions/runs/{KEPT_RUN}/artifacts\?name={night.ARTIFACT}", url):
            kept = {"id": KEPT_ARTIFACT, "name": night.ARTIFACT, "expired": False}
            return (
                200,
                {},
                json.dumps({"artifacts": [{**kept, "workflow_run": {"id": KEPT_RUN}}]}).encode(),
            )
        one = re.fullmatch(r".*/actions/runs/(\d+)", url)
        if one and int(one.group(1)) in self.runs:
            return 200, {}, json.dumps(self.runs[int(one.group(1))]).encode()
        if one:
            return 404, {}, b""
        raise AssertionError(f"not a request a night makes: {url}")

    def reads(self) -> int:
        return len([url for url in self.sent if url.startswith(step.API_URL)])

    def downloads(self) -> list[int]:
        return [int(url[len(BLOBS) :]) for url in self.sent if url.startswith(BLOBS)]


def _kept_run() -> dict[str, Any]:
    return {
        "id": KEPT_RUN,
        "path": f".github/workflows/{night.WORKFLOW}",
        "head_branch": BRANCH,
        "status": "completed",
        "conclusion": "success",
        "event": "schedule",
        "created_at": "2026-11-29T05:11:00Z",
        "repository": {"full_name": REPO},
        "head_repository": {"full_name": REPO},
    }


def _pass(api: Api, out: Path, low: str | None = None, today: datetime = TODAY) -> str:
    out.mkdir(exist_ok=True)
    return retries.night_pass(api, ENV, out, today, lambda: low)


def _kept(out: Path) -> list[dict[str, Any]]:
    rows, _marks, bad = retries.kept_rows(out / retries.RETRIES_NAME, "0000-00-00")
    assert bad == 0
    return rows


def _case_tests(section: str) -> list[str]:
    return re.findall(r"^\*\*Test:\*\* `([^`]*)`$", section, re.M)


def test_a_test_retried_green_on_two_unrelated_pull_requests_is_a_case(tmp_path: Path) -> None:
    api = Api()
    api.upload(_run(11, pull=1), 3, _record(tmp_path, (FLAKY, True), (OTHER, True)))
    api.upload(_run(12, pull=2), 5, _record(tmp_path, (FLAKY, True)))
    section = _pass(api, tmp_path / "out")
    assert _case_tests(section) == [FLAKY]
    table = section.split(f"`{FLAKY}`", 1)[1]
    for run_id, pull in ((11, 1), (12, 2)):
        # The pull request and head are the run's, from the API, not what the record names.
        assert (
            f"| #{pull} | [run {run_id}](https://github.com/{REPO}/actions/runs/{run_id}) "
            f"| {f'{run_id:040x}'[:10]} | windows-3 | AssertionError: 1 ?? 2 |"
        ) in table
    assert "sha-the-record-names" not in section
    assert "on 2 pull requests that share no head commit" in section
    assert (
        "Retried green on one pull request only (or only on ones sharing a head): 1 tests."
        in section
    )
    assert "Read 2 new retry records (3 rows)" in section
    assert "Unread records" not in section


def test_a_linux_shards_record_is_read_and_counted_beside_a_windows_one(tmp_path: Path) -> None:
    api = Api()
    api.upload(_run(11, pull=1), 3, _record(tmp_path, (FLAKY, True)))
    api.upload(_run(12, pull=2), 5, _record(tmp_path, (FLAKY, True), shard="linux-5"), prefix=LINUX)
    section = _pass(api, tmp_path / "out")
    assert f"name={LINUX}5&" in " ".join(api.sent)
    assert {row["shard"] for row in _kept(tmp_path / "out")} == {"windows-3", "linux-5"}
    # One test retried green on a Windows shard of one pull request and a Linux
    # shard of another is one case, each row naming its shard.
    assert _case_tests(section) == [FLAKY]
    assert "| linux-5 |" in section and "| windows-3 |" in section
    assert "Read 2 new retry records (2 rows)" in section


@pytest.mark.parametrize(
    "second",
    [
        pytest.param(
            _run(12, pull=1, head_branch="branch-11"), id="the same pull request, a new head"
        ),
        pytest.param(
            _run(12, pull=2, sha=f"{11:040x}"), id="another pull request on the same head"
        ),
    ],
)
def test_retries_that_share_a_pull_request_or_a_head_are_no_case(
    tmp_path: Path, second: dict
) -> None:
    api = Api()
    api.upload(_run(11, pull=1), 3, _record(tmp_path, (FLAKY, True)))
    api.upload(second, 3, _record(tmp_path, (FLAKY, True)))
    section = _pass(api, tmp_path / "out")
    assert _case_tests(section) == []
    assert "No test was retried green on two or more pull requests" in section
    assert len(_kept(tmp_path / "out")) == 2


def test_two_pull_requests_with_no_shared_head_make_a_case_whatever_a_third_shares() -> None:
    # The first pull request shares a head with each of the others; those two share none.
    rows = [
        {"nodeid": FLAKY, "outcome": record.PASSED_ON_RETRY, "pull": pull, "head_sha": sha}
        | {"created": "2026-11-29T01:00:00Z", "run": number}
        for number, (pull, sha) in enumerate(
            [("#1", "a"), ("#1", "b"), ("#2", "a"), ("#2", "c"), ("#3", "b"), ("#3", "d")]
        )
    ]
    assert [nodeid for nodeid, _rows in retries.cases(rows)] == [FLAKY]
    assert retries.cases(rows[:4]) == []


def test_a_test_that_failed_again_is_no_flaky_pass(tmp_path: Path) -> None:
    api = Api()
    api.upload(_run(11, pull=1), 3, _record(tmp_path, (FLAKY, False)))
    api.upload(_run(12, pull=2), 3, _record(tmp_path, (FLAKY, False)))
    section = _pass(api, tmp_path / "out")
    assert _case_tests(section) == []
    assert "one pull request only (or only on ones sharing a head): 0 tests." in section
    assert {row["outcome"] for row in _kept(tmp_path / "out")} == {record.FAILED_AGAIN}


@pytest.mark.parametrize(
    "changed",
    [
        pytest.param({"event": "push"}, id="a push"),
        pytest.param({"path": ".github/workflows/other.yml"}, id="another workflow"),
        pytest.param({"repository": {"full_name": "fork/crew"}}, id="another repository"),
    ],
)
def test_a_record_not_from_a_pull_request_run_of_ci_yml_is_not_counted(
    tmp_path: Path, changed: dict
) -> None:
    api = Api()
    api.upload(_run(11, pull=1), 3, _record(tmp_path, (FLAKY, True)))
    elsewhere = api.upload(_run(12, pull=2, **changed), 3, _record(tmp_path, (FLAKY, True)))
    section = _pass(api, tmp_path / "out")
    assert [row["run"] for row in _kept(tmp_path / "out")] == [11]
    assert elsewhere not in api.downloads()
    assert _case_tests(section) == [] and "Unread records" not in section


def test_a_fork_pull_request_is_named_by_its_branch(tmp_path: Path) -> None:
    api = Api()
    fork = _run(12, head_repository={"full_name": "someone/crew"})
    api.upload(_run(11, pull=1), 3, _record(tmp_path, (FLAKY, True)))
    api.upload(fork, 3, _record(tmp_path, (FLAKY, True)))
    section = _pass(api, tmp_path / "out")
    assert _case_tests(section) == [FLAKY]
    assert "| someone/crew:branch-12 |" in section


def test_a_pull_request_read_before_and_after_it_closed_counts_once(tmp_path: Path) -> None:
    # The API lists a run's pull request only while it is open, so its later runs read
    # with none. Two heads of one branch are one pull request, not two unrelated ones.
    api = Api()
    api.upload(_run(11, pull=5, head_branch="topic"), 3, _record(tmp_path, (FLAKY, True)))
    api.upload(_run(12, head_branch="topic"), 3, _record(tmp_path, (FLAKY, True)))
    section = _pass(api, tmp_path / "out")
    assert _case_tests(section) == []
    assert {row["pull"] for row in _kept(tmp_path / "out")} == {"#5", f"{REPO}:topic"}
    # Another branch with its own head is unrelated, and makes the case.
    api.upload(_run(13, pull=6, head_branch="other"), 3, _record(tmp_path, (FLAKY, True)))
    section = _pass(api, tmp_path / "out")
    assert _case_tests(section) == [FLAKY]
    assert "on 2 pull requests that share no head commit" in section


def test_a_record_that_cannot_be_read_is_unread_and_read_by_a_later_pass(tmp_path: Path) -> None:
    api = Api()
    good = api.upload(_run(11, pull=1), 3, _record(tmp_path, (FLAKY, True)))
    failed = api.upload(_run(12, pull=2), 3, (500, {}, b""))
    other_member = api.upload(_run(13, pull=3), 4, _zip({"elsewhere.txt": b"{}"}))
    no_rows = api.upload(_run(14, pull=4), 4, _zip({record.NAME: b'not json\n{"x": 1}\n'}))
    lost_run = api.upload(_run(15, pull=5), 4, _record(tmp_path, (FLAKY, True)))
    del api.runs[15]
    section = _pass(api, tmp_path / "out")
    unread = section.split("#### Unread records", 1)[1]
    for artifact, run_id in ((failed, 12), (other_member, 13), (no_rows, 14), (lost_run, 15)):
        assert f"- artifact {artifact} (run {run_id}): NoBundle: " in unread
    assert "HTTP 500 for the archive" in unread and "HTTP 404 from the API" in unread
    assert [row["artifact"] for row in _kept(tmp_path / "out")] == [good]
    # Nothing it could not read is remembered as read: the next pass tries each again.
    api.archives[failed] = _record(tmp_path, (FLAKY, True))
    api.sent.clear()
    section = _pass(api, tmp_path / "out")
    assert good not in api.downloads() and failed in api.downloads()
    assert _case_tests(section) == [FLAKY]


def test_a_listing_that_cannot_be_read_is_unread(tmp_path: Path) -> None:
    api = Api()
    api.upload(_run(11, pull=1), 3, _record(tmp_path, (FLAKY, True)))
    api.answers[f"name={WINDOWS}2&"] = (502, {}, b"")
    section = _pass(api, tmp_path / "out")
    assert f"- the `{WINDOWS}2` listing: NoBundle: HTTP 502 from the API" in section
    assert len(_kept(tmp_path / "out")) == 1


def test_the_calls_are_capped_the_oldest_record_first_and_the_rest_unread(tmp_path: Path) -> None:
    api = Api()
    count = retries.MAX_CALLS
    for number in range(count):
        day = TODAY - timedelta(hours=count - number)
        api.upload(
            _run(100 + number, pull=number + 1),
            1 + number % 8,
            _record(tmp_path, (FLAKY, True)),
            day,
        )
    section = _pass(api, tmp_path / "out")
    assert api.reads() == retries.MAX_CALLS
    read = [row["run"] for row in _kept(tmp_path / "out")]
    # Two calls a record after the listings, oldest first.
    first = (retries.MAX_CALLS - len(retries.LISTINGS)) // 2
    assert read == list(range(100, 100 + first))
    unread = section.split("#### Unread records", 1)[1]
    assert f"this pass made its {retries.MAX_CALLS} calls" in unread
    assert unread.count("- ") == min(count - first, retries.MAX_UNREAD_SHOWN) + (
        count - first > retries.MAX_UNREAD_SHOWN
    )
    api.sent.clear()
    _pass(api, tmp_path / "out")
    assert not set(api.downloads()) & {row["artifact"] for row in _kept(tmp_path / "out")[:first]}
    assert [row["run"] for row in _kept(tmp_path / "out")][: 2 * first] == list(
        range(100, 100 + 2 * first)
    )


def test_a_rate_limit_ends_the_reads_and_keeps_the_rest_unread(tmp_path: Path) -> None:
    api = Api()
    api.upload(_run(11, pull=1), 3, _record(tmp_path, (FLAKY, True)))
    api.answers["/actions/runs/"] = (
        403,
        {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1"},
        b"",
    )
    section = _pass(api, tmp_path / "out")
    assert "GitHub refused a request for a primary rate limit" in section
    assert _kept(tmp_path / "out") == []


def test_a_low_pool_reads_nothing_and_keeps_the_rows(tmp_path: Path) -> None:
    api = Api()
    api.upload(_run(11, pull=1), 3, _record(tmp_path, (FLAKY, True)))
    _pass(api, tmp_path / "out")
    api.upload(_run(12, pull=2), 3, _record(tmp_path, (FLAKY, True)))
    api.sent.clear()
    section = _pass(api, tmp_path / "out", low="the pool holds 3 requests")
    assert api.sent == []
    assert "No retry record was read tonight: the pool holds 3 requests." in section
    assert [row["run"] for row in _kept(tmp_path / "out")] == [11]


def test_rows_and_records_older_than_the_window_leave(tmp_path: Path) -> None:
    api = Api()
    old = TODAY - timedelta(days=retries.WINDOW_DAYS - 1)
    api.upload(_run(11, pull=1), 3, _record(tmp_path, (FLAKY, True)), old)
    _pass(api, tmp_path / "out")
    assert len(_kept(tmp_path / "out")) == 1
    later = TODAY + timedelta(days=2)
    api.upload(_run(12, pull=2), 3, _record(tmp_path, (FLAKY, True)), later)
    gone = api.upload(_run(13, pull=3), 4, _record(tmp_path, (FLAKY, True)), old)
    api.sent.clear()
    section = _pass(api, tmp_path / "out", today=later)
    assert [row["run"] for row in _kept(tmp_path / "out")] == [12]
    assert gone not in api.downloads() and _case_tests(section) == []


def test_an_expired_record_is_not_read(tmp_path: Path) -> None:
    api = Api()
    api.upload(_run(11, pull=1), 3, _record(tmp_path, (FLAKY, True)), expired=True)
    section = _pass(api, tmp_path / "out")
    assert api.downloads() == [] and "Unread records" not in section


def test_a_restored_line_that_is_not_a_retry_row_is_dropped_and_said(tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    (out / retries.RETRIES_NAME).write_text('{"nodeid": "x"}\nnot json\n', encoding="utf-8")
    section = _pass(Api(), out)
    assert "2 restored lines were not retry rows and were dropped." in section
    assert _kept(out) == []


def test_record_text_cannot_add_markup(tmp_path: Path) -> None:
    api = Api()
    loud = "test/t.py::test_x[`a`|@team\n# heading]"
    api.upload(_run(11, pull=1), 3, _record(tmp_path, (loud, True)))
    api.upload(_run(12, pull=2), 3, _record(tmp_path, (loud, True)))
    section = _pass(api, tmp_path / "out")
    (shown,) = _case_tests(section)
    assert re.fullmatch(r"[A-Za-z0-9 _./:#?-]+", shown)
    assert "@" not in section and "\n# heading" not in section


# -- A record's content never ends the pass: one test per cap, each with a bad record ----
#
# A pull request's own run uploads the record, so it can hold anything. Each record
# here is the plugin's writer's output where the writer can produce it, with the bad
# part added to that file otherwise.

# Far deeper than any parser's recursion limit, and far under `MAX_RECORD_BYTES`.
TOO_DEEP = "[" * 200000


def _written(tmp_path: Path, rows: list[dict[str, Any]], tail: str = "") -> bytes:
    """A record from the plugin's writer, `tail` appended, zipped as the upload stores it."""
    runner = tmp_path / f"runner-{len(list(tmp_path.glob('runner-*')))}"
    path = RETRY.record_path({"RUNNER_TEMP": str(runner)})
    record.append(path, rows)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(tail)
    return _zip({path.name: path.read_bytes()})


def _green(nodeid: str = FLAKY, failure: str = "AssertionError: x", shard: Any = "windows-3"):
    return record.row(nodeid, failure, True, shard, None)


def test_a_line_nested_too_deep_to_parse_is_no_row_and_the_pass_reads_on(
    tmp_path: Path,
) -> None:
    api = Api()
    api.upload(_run(11, pull=1), 3, _record(tmp_path, (FLAKY, True)), TODAY - timedelta(hours=3))
    # The oldest unread record is read first: this one, then the two after it.
    mixed = _written(tmp_path, [_green()], TOO_DEEP + "\n")
    api.upload(_run(12, pull=2), 4, mixed, TODAY - timedelta(hours=2))
    only = api.upload(_run(13, pull=3), 5, _written(tmp_path, [], TOO_DEEP + "\n"))
    api.upload(_run(14, pull=4), 6, _record(tmp_path, (FLAKY, True)), TODAY)
    section = _pass(api, tmp_path / "out")
    assert [row["run"] for row in _kept(tmp_path / "out")] == [11, 12, 14]
    assert f"- artifact {only} (run 13): NoBundle: the record holds no row" in section
    assert _case_tests(section) == [FLAKY]


def test_the_plugins_own_summary_reads_past_a_line_nested_too_deep(tmp_path: Path) -> None:
    path = tmp_path / record.NAME
    record.append(path, [_green()])
    with path.open("a", encoding="utf-8") as handle:
        handle.write(TOO_DEEP + "\n")
    assert [row["nodeid"] for row in RETRY.read_record(path)] == [FLAKY]


def test_a_restored_line_nested_too_deep_is_dropped_and_said(tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    (out / retries.RETRIES_NAME).write_text(TOO_DEEP + "\n", encoding="utf-8")
    section = _pass(Api(), out)
    assert "1 restored lines were not retry rows and were dropped." in section


def test_a_record_with_more_rows_than_a_shard_writes_is_unread(tmp_path: Path) -> None:
    # One session that loads the retry per shard, and at most this many retried tests.
    assert retries.MAX_RECORD_ROWS == RETRY.MAX_RETRY
    api = Api()
    rows = [_green(f"test/test_{n}.py::test_flaky") for n in range(retries.MAX_RECORD_ROWS + 1)]
    many = api.upload(_run(11, pull=1), 3, _written(tmp_path, rows))
    api.upload(_run(12, pull=2), 3, _written(tmp_path, rows[: retries.MAX_RECORD_ROWS]))
    section = _pass(api, tmp_path / "out")
    assert (
        f"- artifact {many} (run 11): NoBundle: the record holds {len(rows)} rows; "
        f"a shard writes at most {retries.MAX_RECORD_ROWS}"
    ) in section
    assert {row["run"] for row in _kept(tmp_path / "out")} == {12}


def test_a_record_with_an_overlong_node_id_is_unread(tmp_path: Path) -> None:
    api = Api()
    long_id = "test/test_long.py::test_" + "x" * retries.MAX_NODEID_CHARS
    long_one = api.upload(_run(11, pull=1), 3, _written(tmp_path, [_green(long_id)]))
    at_cap = long_id[: retries.MAX_NODEID_CHARS]
    api.upload(_run(12, pull=2), 3, _written(tmp_path, [_green(at_cap)]))
    section = _pass(api, tmp_path / "out")
    assert f"- artifact {long_one} (run 11): NoBundle: a node id in the record is over" in section
    assert [row["nodeid"] for row in _kept(tmp_path / "out")] == [at_cap]


def test_a_records_text_fields_are_kept_as_strings_cut_to_length(tmp_path: Path) -> None:
    api = Api()
    rows = [
        _green(failure="E" * (retries.MAX_FAILURE_CHARS + 50), shard="w" * 100),
        _green(OTHER, failure=["not", "text"], shard={"group": 3}),  # type: ignore[arg-type]
    ]
    api.upload(_run(11, pull=1), 3, _written(tmp_path, rows))
    _pass(api, tmp_path / "out")
    first, second = sorted(_kept(tmp_path / "out"), key=lambda row: row["nodeid"])
    assert first["first_failure"] == "E" * retries.MAX_FAILURE_CHARS
    assert first["shard"] == "w" * retries.MAX_SHARD_CHARS
    assert (second["first_failure"], second["shard"]) == ("", "")


def _deflated(tmp_path: Path) -> bytes:
    """A record from the plugin's writer, deflated as `actions/upload-artifact` stores it."""
    runner = tmp_path / f"runner-{len(list(tmp_path.glob('runner-*')))}"
    path = RETRY.record_path({"RUNNER_TEMP": str(runner)})
    record.append(path, [_green()])
    held = io.BytesIO()
    with zipfile.ZipFile(held, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.write(path, path.name)
    return held.getvalue()


def test_a_record_archive_damaged_anywhere_never_ends_the_pass(tmp_path: Path) -> None:
    sound = _deflated(tmp_path)
    later = _record(tmp_path, (FLAKY, True))
    damaged = [sound[:at] + bytes([sound[at] ^ 0xFF]) + sound[at + 1 :] for at in range(len(sound))]
    damaged += [sound[:size] for size in range(len(sound))]
    said: set[str] = set()
    for archive in damaged:
        api = Api()
        first = api.upload(_run(11, pull=1), 3, archive, TODAY - timedelta(hours=1))
        api.upload(_run(12, pull=2), 3, later, TODAY)
        done = retries.read(api, REPO, TOKEN, set(), "2026-11-23")
        fresh, unread = done.fresh, done.unread
        # The damaged record is read whole (its one row) or listed as unread, and the
        # record after it is read either way.
        runs = [row["run"] for row in fresh]
        assert runs in ([11, 12], [12])
        assert (runs == [12]) == any(line.startswith(f"artifact {first} ") for line in unread)
        said.update(line.split(": ", 1)[1] for line in unread)
    # Among the damages, compressed data that does not inflate (`zlib.error`).
    assert any(line.startswith("NoBundle: unreadable archive: error ") for line in said)


def test_a_listing_that_is_not_json_is_unread(tmp_path: Path) -> None:
    api = Api()
    api.upload(_run(11, pull=1), 3, _record(tmp_path, (FLAKY, True)))
    api.answers[f"name={WINDOWS}2&"] = (200, {}, b"not json")
    section = _pass(api, tmp_path / "out")
    assert f"- the `{WINDOWS}2` listing: JSONDecodeError: " in section
    assert len(_kept(tmp_path / "out")) == 1


# -- The boundary must not hide a bug in the reader itself ------------------------------


def _always(error: type[Exception]) -> Any:
    def raising(*_args: Any) -> Any:
        raise error("from the reader")

    return raising


def test_an_unread_line_names_its_error_type_so_a_bug_reads_apart_from_bad_bytes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = Api()
    damaged = api.upload(_run(11, pull=1), 3, (500, {}, b""), TODAY - timedelta(hours=1))
    api.upload(_run(12, pull=2), 3, _record(tmp_path, (FLAKY, True)), TODAY)
    monkeypatch.setattr(retries, "_pull", _always(AttributeError))
    section = _pass(api, tmp_path / "out")
    assert f"- artifact {damaged} (run 11): NoBundle: HTTP 500 for the archive" in section
    assert "- artifact 1001 (run 12): AttributeError: from the reader" in section


def test_a_pass_whose_every_tried_record_fails_is_loud(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    api = Api()
    for number in range(3):
        api.upload(_run(11 + number, pull=1 + number), 3, _record(tmp_path, (FLAKY, True)))
    monkeypatch.setattr(retries, "_pull", _always(AttributeError))
    section = _pass(api, tmp_path / "out")
    loud = (
        "Every retry record this pass tried failed (AttributeError x3): bad bytes read as "
        "NoBundle, so any other type points at the reader."
    )
    # First thing under the heading, and a warning on the run's annotations.
    assert section.split("\n\n")[1] == f"**{loud}**"
    assert f"::warning::shard retries: {loud}" in capsys.readouterr().out


def test_a_pass_whose_every_listing_fails_is_loud(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    api = Api()
    api.answers["/actions/artifacts?name="] = (200, {}, b"not json")
    section = _pass(api, tmp_path / "out")
    loud = f"Every retry listing failed tonight (JSONDecodeError x{len(retries.LISTINGS)})"
    assert section.split("\n\n")[1].startswith(f"**{loud}")
    assert f"::warning::shard retries: {loud}" in capsys.readouterr().out


@pytest.mark.parametrize("night", ["one record of two fails", "low pool", "calls run out"])
def test_a_pass_that_read_something_or_tried_nothing_is_not_loud(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    night: str,
) -> None:
    api = Api()
    api.upload(_run(11, pull=1), 3, (500, {}, b""), TODAY - timedelta(hours=1))
    api.upload(_run(12, pull=2), 3, _record(tmp_path, (FLAKY, True)), TODAY)
    if night == "calls run out":
        # Only the listings fit: nothing is tried, so nothing failed.
        monkeypatch.setattr(retries, "MAX_CALLS", len(retries.LISTINGS))
    section = _pass(api, tmp_path / "out", low="the pool is low" if night == "low pool" else None)
    assert "**Every" not in section and "::warning::" not in capsys.readouterr().out


# -- What a pass tried is settled: no record is paid for every night ----------------------


def _marks(out: Path) -> dict[int, dict[str, Any]]:
    _rows, marks, bad = retries.kept_rows(out / retries.RETRIES_NAME, "0000-00-00")
    assert bad == 0
    return marks


def _runs_asked(api: Api) -> list[str]:
    return [url for url in api.sent if re.search(r"/actions/runs/\d+$", url)]


def test_a_record_set_aside_as_not_a_pull_request_run_is_not_asked_about_again(
    tmp_path: Path,
) -> None:
    api = Api()
    pushed = api.upload(_run(12, pull=2, event="push"), 3, _record(tmp_path, (FLAKY, True)))
    section = _pass(api, tmp_path / "out")
    assert _marks(tmp_path / "out")[pushed]["state"] == retries.SKIPPED
    assert (
        "Set aside, not from a pull_request run of .github/workflows/ci.yml: 1 records." in section
    )
    api.sent.clear()
    _pass(api, tmp_path / "out")
    assert _runs_asked(api) == [] and api.downloads() == []


def test_a_record_that_keeps_failing_is_given_up_after_max_tries(tmp_path: Path) -> None:
    api = Api()
    failing = api.upload(_run(11, pull=1), 3, (500, {}, b""))
    for tries in range(1, retries.MAX_TRIES + 1):
        section = _pass(api, tmp_path / "out")
        last = ", given up" if tries == retries.MAX_TRIES else ""
        assert (
            f"- artifact {failing} (run 11): NoBundle: HTTP 500 for the archive "
            f"(try {tries} of {retries.MAX_TRIES}{last})"
        ) in section
    assert f"#### Given up after {retries.MAX_TRIES} failed reads" in section
    assert f"- artifact {failing} (run 11): NoBundle: HTTP 500 for the archive" in section
    api.sent.clear()
    section = _pass(api, tmp_path / "out")
    assert api.downloads() == [] and _runs_asked(api) == []
    assert "Unread records" not in section and "#### Given up" in section


def test_a_record_no_pass_has_tried_is_read_before_one_that_failed_before(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = Api()
    older = api.upload(_run(11, pull=1), 3, (500, {}, b""), TODAY - timedelta(hours=2))
    _pass(api, tmp_path / "out")
    assert _marks(tmp_path / "out")[older]["tries"] == 1
    api.upload(_run(12, pull=2), 3, _record(tmp_path, (FLAKY, True)), TODAY)
    # Room for the listings and one record: its run and its archive.
    monkeypatch.setattr(retries, "MAX_CALLS", len(retries.LISTINGS) + 2)
    section = _pass(api, tmp_path / "out")
    assert [row["run"] for row in _kept(tmp_path / "out")] == [12]
    assert f"- artifact {older} (run 11): this pass made its {retries.MAX_CALLS} calls" in section
    assert _marks(tmp_path / "out")[older]["tries"] == 1


def test_a_record_that_failed_and_then_reads_keeps_its_rows_and_loses_its_mark(
    tmp_path: Path,
) -> None:
    api = Api()
    flaky = api.upload(_run(11, pull=1), 3, (500, {}, b""))
    _pass(api, tmp_path / "out")
    assert _marks(tmp_path / "out")[flaky]["state"] == retries.FAILED
    api.archives[flaky] = _record(tmp_path, (FLAKY, True))
    _pass(api, tmp_path / "out")
    assert [row["artifact"] for row in _kept(tmp_path / "out")] == [flaky]
    assert _marks(tmp_path / "out") == {}


def test_marks_age_out_with_the_window(tmp_path: Path) -> None:
    api = Api()
    early = TODAY - timedelta(days=retries.WINDOW_DAYS - 1)
    old = api.upload(_run(11, pull=1), 3, (500, {}, b""), early)
    recent = api.upload(_run(12, pull=2), 3, (500, {}, b""), TODAY)
    _pass(api, tmp_path / "out")
    assert set(_marks(tmp_path / "out")) == {old, recent}
    _pass(api, tmp_path / "out", today=TODAY + timedelta(days=2))
    assert set(_marks(tmp_path / "out")) == {recent}


def test_an_error_text_from_the_boundary_cannot_add_markup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = Api()
    api.upload(_run(11, pull=1), 3, _record(tmp_path, (FLAKY, True)))

    def loud_error(*_args: Any) -> Any:
        raise AttributeError("`x`|@team\n# heading [link](https://example.invalid)")

    monkeypatch.setattr(retries, "_pull", loud_error)
    section = _pass(api, tmp_path / "out")
    (line,) = [line for line in section.splitlines() if line.startswith("- artifact ")]
    assert "AttributeError: " in line
    assert "@" not in line and "`" not in line and "|" not in line and "[" not in line
    assert "\n# heading" not in section


# -- The input sweep: each input when missing, damaged, too large, repeated or stale -------


def test_a_listed_artifact_whose_created_is_not_a_date_is_not_read(tmp_path: Path) -> None:
    api = Api()
    api.upload(_run(11, pull=1), 3, _record(tmp_path, (FLAKY, True)))
    api.listed[f"{WINDOWS}3"][0]["created_at"] = "not a date"
    _pass(api, tmp_path / "out")
    # Compared as a string, it would sort after every real date and never age out.
    assert api.downloads() == [] and _kept(tmp_path / "out") == []


def test_a_restored_line_whose_created_is_not_a_date_is_dropped(tmp_path: Path) -> None:
    api = Api()
    api.upload(_run(11, pull=1), 3, _record(tmp_path, (FLAKY, True)))
    _pass(api, tmp_path / "out")
    path = tmp_path / "out" / retries.RETRIES_NAME
    (row,) = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    path.write_text(json.dumps({**row, "created": "zzzz"}) + "\n", encoding="utf-8")
    section = _pass(Api(), tmp_path / "out")
    assert "1 restored lines were not retry rows and were dropped." in section


def test_an_artifact_listed_twice_is_read_once(tmp_path: Path) -> None:
    api = Api()
    twice = api.upload(_run(11, pull=1), 3, _record(tmp_path, (FLAKY, True)))
    api.listed[f"{WINDOWS}3"].append(dict(api.listed[f"{WINDOWS}3"][0]))
    _pass(api, tmp_path / "out")
    assert api.downloads() == [twice] and len(_kept(tmp_path / "out")) == 1


def test_a_run_answer_for_another_run_is_not_trusted(tmp_path: Path) -> None:
    api = Api()
    asked = api.upload(_run(12, pull=2), 3, _record(tmp_path, (FLAKY, True)))
    api.runs[12] = _run(99, pull=9)
    section = _pass(api, tmp_path / "out")
    assert f"- artifact {asked} (run 12): NoBundle: the API did not answer for run 12" in section
    assert _kept(tmp_path / "out") == []


def test_a_pass_with_no_restored_file_says_the_count_starts_from_tonight(tmp_path: Path) -> None:
    said = f"No {retries.RETRIES_NAME} was restored, so the count starts from tonight's reads."
    assert said in _pass(Api(), tmp_path / "out")
    assert said not in _pass(Api(), tmp_path / "out")


def test_a_restored_row_repeated_is_kept_once(tmp_path: Path) -> None:
    api = Api()
    api.upload(_run(11, pull=1), 3, _record(tmp_path, (FLAKY, True)))
    _pass(api, tmp_path / "out")
    path = tmp_path / "out" / retries.RETRIES_NAME
    path.write_text(path.read_text(encoding="utf-8") * 2, encoding="utf-8")
    assert len(_kept(tmp_path / "out")) == 1


def test_a_page_holding_one_older_artifact_does_not_end_the_listing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The fake lists the newest upload first: pages [A, B] and [C], with B older than the
    # window. An order the API does not promise must not hide C.
    monkeypatch.setattr(retries, "PER_PAGE", 2)
    api = Api()
    beyond = TODAY - timedelta(days=retries.WINDOW_DAYS + 1)
    api.upload(_run(13, pull=3), 3, _record(tmp_path, (FLAKY, True)), TODAY - timedelta(hours=1))
    api.upload(_run(12, pull=2), 3, _record(tmp_path, (FLAKY, True)), beyond)
    api.upload(_run(11, pull=1), 3, _record(tmp_path, (FLAKY, True)), TODAY)
    _pass(api, tmp_path / "out")
    assert sorted(row["run"] for row in _kept(tmp_path / "out")) == [11, 13]


@pytest.mark.parametrize(
    "error", [TypeError, KeyError, RecursionError, EOFError, zlib.error, LookupError]
)
def test_any_record_shaped_failure_is_unread_and_the_pass_reads_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    api = Api()
    bad = api.upload(
        _run(11, pull=1), 3, _record(tmp_path, (FLAKY, True)), TODAY - timedelta(hours=1)
    )
    api.upload(_run(12, pull=2), 3, _record(tmp_path, (FLAKY, True)), TODAY)
    parse = retries.record.parse

    def failing_once(text: str) -> list[dict[str, Any]]:
        if not getattr(failing_once, "done", False):
            failing_once.done = True  # type: ignore[attr-defined]
            raise error("from the record")
        return parse(text)

    monkeypatch.setattr(retries.record, "parse", failing_once)
    section = _pass(api, tmp_path / "out")
    assert f"- artifact {bad} (run 11): {error.__name__}: " in section
    assert [row["run"] for row in _kept(tmp_path / "out")] == [12]


def test_retries_jsonl_stays_under_its_cap_and_the_oldest_rows_leave_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Half the restore's limit: the next pass always restores the file it writes.
    assert 2 * retries.MAX_FILE_BYTES <= night.causes.MAX_NOTES_BYTES
    api = Api()
    for number in range(3):
        day = TODAY - timedelta(hours=3 - number)
        api.upload(_run(11 + number, pull=1 + number), 3, _record(tmp_path, (FLAKY, True)), day)
    _pass(api, tmp_path / "full")
    sizes = [len(json.dumps(row, sort_keys=True)) + 1 for row in _kept(tmp_path / "full")]
    monkeypatch.setattr(retries, "MAX_FILE_BYTES", sum(sizes[1:]))
    section = _pass(api, tmp_path / "out")
    assert [row["run"] for row in _kept(tmp_path / "out")] == [12, 13]
    assert (tmp_path / "out" / retries.RETRIES_NAME).stat().st_size <= retries.MAX_FILE_BYTES
    assert f"The 1 oldest rows were dropped to keep {retries.RETRIES_NAME} under" in section


def test_the_record_rows_are_the_plugins_fields() -> None:
    row = record.row("test/a.py::t", "Boom", True, None, "")
    assert row == {
        "nodeid": "test/a.py::t",
        "first_failure": "Boom",
        "outcome": record.PASSED_ON_RETRY,
        "shard": None,
        "head_sha": None,
    }
    assert RETRY.read_record is not None and RETRY.PASSED_ON_RETRY == record.PASSED_ON_RETRY
    assert RETRY.record_path({}).name == record.NAME


# -- CHAIN: in the night's pass ------------------------------------------------


def _ledger_pass(argv: list[str]) -> int:
    """`ledger.main` for these tests: reads nothing, reports one line."""
    if "--summary-out" in argv:
        Path(argv[argv.index("--summary-out") + 1]).write_text("Ledger report.\n", encoding="utf-8")
    return 0


def _uploaded(out: Path) -> bytes:
    return _zip({path.name: path.read_bytes() for path in sorted(out.iterdir())})


def test_the_rows_ride_the_ledger_artifact_from_night_to_night(tmp_path: Path) -> None:
    api = Api()
    first = api.upload(_run(11, pull=1), 3, _record(tmp_path, (FLAKY, True)))
    out = tmp_path / "night-0"
    out.mkdir()
    calls: list[list[str]] = []

    def ledger_pass(argv: list[str]) -> int:
        calls.append(argv)
        return _ledger_pass(argv)

    night.night(
        out, {**ENV, "START_EMPTY": "true"}, api, ledger_pass, TODAY, tmp_path, lambda: None
    )
    assert [row["artifact"] for row in _kept(out)] == [first]
    # The ledger read keeps its whole budget: the retry reads come after it.
    collect = calls[0]
    assert collect[collect.index("--max-calls") + 1] == str(night.MAX_CALLS)
    summary = (out / night.SUMMARY_NAME).read_text(encoding="utf-8")
    assert summary.index("Ledger report.") < summary.index("### Shard retries")

    api.keep(_uploaded(out))
    api.upload(_run(12, pull=2), 5, _record(tmp_path, (FLAKY, True)))
    api.sent.clear()
    out = tmp_path / "night-1"
    out.mkdir()
    night.night(out, ENV, api, _ledger_pass, TODAY + timedelta(days=1), tmp_path, lambda: None)
    assert [row["run"] for row in _kept(out)] == [11, 12]
    assert api.downloads().count(first) == 0
    summary = (out / night.SUMMARY_NAME).read_text(encoding="utf-8")
    assert _case_tests(summary) == [FLAKY]


def test_a_failure_in_the_retry_reads_never_costs_the_ledger_its_pass(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(*_args: Any) -> str:
        raise RuntimeError("a bug")

    output = tmp_path / "output"
    env = {**ENV, "START_EMPTY": "true", "GITHUB_OUTPUT": str(output)}
    status = night.main(
        ["--out", str(tmp_path / "out")],
        env,
        Api(),
        _ledger_pass,
        TODAY,
        pool=lambda: None,
        retries=broken,
    )
    assert status == 0 and output.read_text(encoding="utf-8") == "upload=true\n"
    summary = (tmp_path / "out" / night.SUMMARY_NAME).read_text(encoding="utf-8")
    assert "The shard retry records were not read: RuntimeError." in summary
    assert "::warning::shard retries: RuntimeError: a bug" in capsys.readouterr().out


# -- WIRING --------------------------------------------------------------------


@pytest.mark.parametrize("prefix", retries.ARTIFACTS)
def test_the_groups_and_the_window_are_the_backend_shards_upload(prefix: str) -> None:
    jobs = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8"))["jobs"]
    uploads = [
        (job, step_["with"])
        for job in jobs.values()
        for step_ in job.get("steps", [])
        if str((step_.get("with") or {}).get("name", "")).startswith(prefix)
    ]
    # Whatever jobs upload the record, each upload holds the contract the reader reads,
    # and together their groups are the reader's: each group once, none missing.
    assert uploads, f"no job of ci.yml uploads a {prefix}<group> artifact"
    groups: list[int] = []
    for job, upload in uploads:
        assert upload["name"] == prefix + "${{ matrix.group }}"
        assert upload["path"].endswith("/" + record.NAME)
        assert upload["retention-days"] == retries.WINDOW_DAYS
        groups += full_run_shards(job)
    assert sorted(groups) == sorted(set(groups)) == sorted(retries.GROUPS)
