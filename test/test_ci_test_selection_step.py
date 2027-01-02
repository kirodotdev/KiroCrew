"""Contract tests for scripts/ci_test_selection_step.py and its steps in ci.yml.

Pinned:

* TRUST -- a record is taken only from a run GitHub reports as a successful
  `test-map.yml` run on this repository's main, and only when the file names
  that run's commit, can be read and is fresh.
* FAIL CLOSED -- every other answer is verdict `full` with the reason, in at
  most three requests, none repeated, and the token goes to the API alone.
* NO SIDE EFFECT -- the steps run on pull requests only, come after every step
  that sets an output but the test-selection one, set no output, cannot fail the
  job, and write a verdict the miss ledger reads.
"""

from __future__ import annotations

import copy
import io
import json
import re
import socketserver
import threading
import zipfile
from collections.abc import Iterator
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

import pytest
import yaml
from ci_test_deps_project import SIZES, Small, edit
from test_ci_additional_fleet_routes import _evaluate

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS
from scripts import ci_test_selection as cts
from scripts import ci_test_selection_ledger as ledger
from scripts import ci_test_selection_step as step

ROOT = Path(__file__).resolve().parents[1]
REPO = "octo/crew"
TOKEN = "token-for-the-api"
BLOB_URL = "https://blobs.example.invalid/archive?sig=1"
FACTS = b"what the guards know"
# A run as the API lists it, with the fields the trust rule reads.
RUN = {
    "id": 7,
    "path": f".github/workflows/{step.WORKFLOW}",
    "head_branch": step.BRANCH,
    "status": "completed",
    "conclusion": "success",
    "event": step.EVENTS[0],
    "head_sha": "",
    "repository": {"full_name": REPO},
    "head_repository": {"full_name": REPO},
}
# For each field of the rule, values a run that must not be trusted can carry.
UNTRUSTED = {
    "id": [None, "7"],
    "path": [".github/workflows/ci.yml", f"{step.WORKFLOW}", None],
    "head_branch": ["feature", "release/1", None],
    "status": ["in_progress", None],
    "conclusion": ["failure", "cancelled", None],
    "event": ["pull_request", "pull_request_target", "push", None],
    "repository": [{"full_name": "fork/crew"}, None, "octo/crew"],
    "head_repository": [{"full_name": "fork/crew"}, None, {}],
}


class Published(Small):
    """A record of the small repository, whose checkout is one commit ahead of it."""

    def __init__(self, folder: Path) -> None:
        super().__init__(folder)
        self.root = self.project.root
        self.head = self.project.commit(edit(SIZES, "size / 2", "size / 3"), on=self.base)
        self.built_at = step.commit_time("HEAD", self.root)

    def archive(self, age: timedelta = timedelta(hours=5), **changed: Any) -> bytes:
        """The run's artifact; its record was built *age* before the head commit."""
        meta = {"built_at": (self.built_at - age).isoformat(), **changed}
        with zipfile.ZipFile(self.record.path) as record:
            members = {name: record.read(name) for name in record.namelist()}
        told = {**json.loads(members["meta.json"]), **meta}
        members["meta.json"] = json.dumps({k: v for k, v in told.items() if v is not None}).encode()
        return _zip({step.MEMBER: _zip(members), step.FACTS: FACTS})


@pytest.fixture(scope="module")
def published(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Published]:
    yield Published(tmp_path_factory.mktemp("step"))


def _zip(members: dict[str, bytes]) -> bytes:
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as zipped:
        for name, body in members.items():
            zipped.writestr(name, body)
    return data.getvalue()


class Api:
    """The three answers of the API, each replaceable, and every request it was sent."""

    def __init__(self, commit: str, archive: bytes) -> None:
        run = {**copy.deepcopy(RUN), "head_sha": commit}
        self.runs: Any = (200, {}, {"workflow_runs": [run]})
        artifact = {"id": 9, "name": step.ARTIFACT, "expired": False, "workflow_run": {"id": 7}}
        self.artifacts: Any = (200, {}, {"artifacts": [artifact]})
        self.zip: Any = (302, {"location": BLOB_URL}, b"")
        self.blob: Any = (200, {}, archive)
        self.sent: list[tuple[str, str]] = []

    def __call__(self, url: str, token: str) -> tuple[int, dict[str, str], bytes]:
        self.sent.append((url, token))
        if url == BLOB_URL:
            answer = self.blob
        elif "/workflows/" in url:
            answer = self.runs
        elif url.endswith("/zip"):
            answer = self.zip
        else:
            answer = self.artifacts
        status, headers, body = answer
        return status, headers, body if isinstance(body, bytes) else json.dumps(body).encode()


def _score(root: Path, tmp_path: Path, api: Api, **kwargs: Any) -> tuple[dict[str, Any], Path]:
    """The verdict, and where the file facts are."""
    facts = tmp_path / step.FACTS_DIR / step.FACTS
    facts.parent.mkdir(exist_ok=True)
    env = {"GITHUB_REPOSITORY": REPO, "GH_TOKEN": TOKEN}
    verdict, _parts, _age = step.score(root, tmp_path, kwargs.pop("env", env), get=api, **kwargs)
    return verdict, facts


def test_only_a_run_github_reports_as_the_recording_of_main_is_trusted() -> None:
    for event in step.EVENTS:
        assert step.trusted_run({**RUN, "event": event}, REPO)
    assert set(UNTRUSTED) == set(RUN) - {"head_sha"}
    for field, values in UNTRUSTED.items():
        for value in values:
            assert not step.trusted_run({**RUN, field: value}, REPO), (field, value)
        assert not step.trusted_run({k: v for k, v in RUN.items() if k != field}, REPO), field
    # The same run is not this repository's when the step runs for another one.
    assert not step.trusted_run(RUN, "fork/crew")
    assert not step.trusted_run(None, REPO) and not step.trusted_run([RUN], REPO)


def test_a_trusted_record_is_scored_in_three_requests(published: Published, tmp_path: Path) -> None:
    api = Api(published.base, published.archive())
    # A newer run that is not trusted is passed over, not followed.
    api.runs[2]["workflow_runs"].insert(0, {**RUN, "id": 8, "event": "pull_request"})
    verdict, facts = _score(published.root, tmp_path, api)
    assert verdict["verdict"] == "select" and verdict["reason"] is None
    assert verdict["bundle_commit"] == published.base
    assert [verdict["base"], verdict["head"]] == [published.base, published.head]
    assert "test/test_shapes.py" in verdict["partly"]
    assert verdict["would_skip"] == [
        "test/test_clock.py",
        "test/test_files.py",
        "test/test_guards.py",
        "test/test_looks.py",
        "test/test_pack.py",
    ]
    assert facts.read_bytes() == FACTS
    urls = [url for url, _token in api.sent]
    assert len(urls) == len(set(urls)) == 3 + 1  # three API reads and the redirect's target
    assert "/actions/runs/7/artifacts" in urls[1] and "/actions/artifacts/9/zip" in urls[2]
    # The token goes to the API and nowhere else.
    for url, token in api.sent:
        assert token == (TOKEN if url.startswith(step.API_URL + "/") else "")
    assert api.sent[-1] == (BLOB_URL, "")


def _cases(published: Published) -> dict[str, tuple[Any, str, int]]:
    """Name -> (change to the API's answers, a part of the reason, API reads made)."""
    limited = (403, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1"}, b"")

    def runs(answer: Any) -> Any:
        return lambda api: setattr(api, "runs", answer)

    def artifacts(answer: Any) -> Any:
        return lambda api: setattr(api, "artifacts", answer)

    def blob(body: bytes) -> Any:
        return lambda api: setattr(api, "blob", (200, {}, body))

    def record(**changed: Any) -> Any:
        return blob(published.archive(**changed))

    days = timedelta(days=step.MAX_BUNDLE_AGE_DAYS, minutes=1)
    one = {"id": 9, "name": step.ARTIFACT, "expired": False, "workflow_run": {"id": 7}}
    cases: dict[str, tuple[Any, str, int]] = {
        "no run": (runs((200, {}, {"workflow_runs": []})), "no trusted", 1),
        "no trusted run": (
            runs((200, {}, {"workflow_runs": [{**RUN, "head_branch": "x"}]})),
            "no trusted",
            1,
        ),
        "runs not a listing": (runs((200, {}, [])), "did not return a list", 1),
        "rate limit": (runs(limited), "primary rate limit", 1),
        "server error": (runs((500, {}, b"")), "HTTP 500", 1),
        "not JSON": (runs((200, {}, b"<html>")), "JSONDecodeError", 1),
        "no artifact": (artifacts((200, {}, {"artifacts": []})), "no live", 2),
        "expired": (artifacts((200, {}, {"artifacts": [{**one, "expired": True}]})), "no live", 2),
        "another name": (
            artifacts((200, {}, {"artifacts": [{**one, "name": "test-selection-verdict"}]})),
            "no live",
            2,
        ),
        "another run's": (
            artifacts((200, {}, {"artifacts": [{**one, "workflow_run": {"id": 8}}]})),
            "no live",
            2,
        ),
        "artifacts refused": (artifacts(limited), "primary rate limit", 2),
        "archive refused": (lambda api: setattr(api, "zip", (404, {}, b"")), "HTTP 404", 3),
        "blob refused": (lambda api: setattr(api, "blob", (403, {}, b"")), "HTTP 403", 3),
        "not a zip": (blob(b"not a zip"), "unreadable archive", 3),
        "no record": (blob(_zip({step.FACTS: b""})), "does not hold exactly", 3),
        "no file facts": (blob(_zip({step.MEMBER: b""})), "does not hold exactly", 3),
        "over the size cap": (blob(b"0" * (step.MAX_ARCHIVE_BYTES + 1)), "is over", 3),
        "damaged record": (
            blob(_zip({step.MEMBER: b"PK0", step.FACTS: b""})),
            "BadZipFile",
            3,
        ),
        "another schema": (record(schema=-1), "not a schema-", 3),
        "another commit": (record(commit="b" * 40), "is not of run 7's commit", 3),
        "no build time": (record(built_at=None), "does not say when", 3),
        "a build time that is not one": (record(built_at="yesterday"), "does not say when", 3),
        "a build time with no offset": (
            record(built_at="2026-01-01T00:00:00"),
            "does not say when",
            3,
        ),
        "stale": (record(age=days), "bundle_stale", 3),
    }
    return cases


def test_every_other_answer_is_a_full_verdict_and_is_not_asked_again(
    published: Published, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    good = published.archive()
    monkeypatch.setattr(step, "MAX_ARCHIVE_BYTES", 2 * len(good))
    monkeypatch.setattr(step.download, "__defaults__", (2 * len(good),))
    for name, (change, reason, reads) in _cases(published).items():
        api = Api(published.base, good)
        change(api)
        verdict, _ = _score(published.root, tmp_path, api)
        assert verdict["verdict"] == "full", name
        assert verdict["reason"].startswith("no_bundle: ") and reason in verdict["reason"], (
            name,
            verdict["reason"],
        )
        assert verdict["would_skip"] == [] and verdict["would_run_share"] == 1.0, name
        assert verdict["windows"]["verdict"] == "full", name
        assert verdict["bundle_commit"] is None, name
        urls = [url for url in dict(api.sent) if url.startswith(step.API_URL)]
        assert len(urls) == reads and len(api.sent) == len(set(api.sent)), name
        assert ledger.verdicts.parse_verdict(json.dumps(verdict)) is not None, name
    # A record a day inside the limit is still read.
    fresh = published.archive(timedelta(days=step.MAX_BUNDLE_AGE_DAYS - 1))
    verdict, _ = _score(published.root, tmp_path, Api(published.base, fresh))
    assert verdict["verdict"] == "select"


def test_no_request_is_made_without_a_repository_and_no_scoring_without_time(
    published: Published, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, api = published.root, Api(published.base, published.archive())
    for bad in ("", "octo", "octo/crew/x", "octo/crew?x=1"):
        env = {"GITHUB_REPOSITORY": bad, "GH_TOKEN": TOKEN}
        verdict, _ = _score(root, tmp_path, api, env=env)
        assert verdict["verdict"] == "full" and "GITHUB_REPOSITORY" in verdict["reason"]
    assert api.sent == []
    # The fetch used the step's time: what is left is below the scorer's least.
    late = step.BUDGET_SECS - step.MIN_SCORE_SECS + 1
    ticks = iter([0.0, late, late])
    verdict, _ = _score(root, tmp_path, api, clock=lambda: next(ticks))
    assert verdict["verdict"] == "full" and "were left to score in" in verdict["reason"]
    # What the fetch took is in the verdict, and nothing else is: the diff was not scored.
    assert verdict["timings"] == {"fetch": late}
    # The scorer gets what is left, never the whole budget again.
    seen: list[float] = []
    ticks = iter([0.0, 20.0, 20.0])
    real = cts.run

    def run(record: Path, root: Path, base: str, head: str, timeout: float, env: Any) -> Any:
        seen.append(timeout)
        return real(record, root, base, head, environment=env)

    monkeypatch.setattr(step.selection, "run", run)
    api = Api(published.base, published.archive())
    verdict, _ = _score(root, tmp_path, api, clock=lambda: next(ticks))
    assert seen == [step.BUDGET_SECS - 20.0]
    # The step's fetch time leads the scorer's own timings, which are kept as the scorer wrote them.
    assert set(verdict["timings"]) == {*step.TIMED, "modified_py"}
    assert verdict["timings"]["fetch"] == 20.0


def test_main_writes_what_the_ledger_reads_and_never_fails(
    published: Published, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    repo, api = published.root, Api(published.base, published.archive())
    summary = tmp_path / "summary.md"
    env = {
        "GITHUB_REPOSITORY": REPO,
        "GH_TOKEN": TOKEN,
        "RUNNER_TEMP": str(tmp_path / "runner"),
        "GITHUB_STEP_SUMMARY": str(summary),
        "WINDOWS_PATHS": "false",
    }
    assert step.main(env, repo, api) == 0
    written = tmp_path / "runner" / step.VERDICT_DIR / step.VERDICT_NAME
    # One JSON file in the directory's listing of them, as the ledger takes an artifact.
    assert sorted(written.parent.rglob("*.json")) == [written]
    assert written.stat().st_size <= ledger.MAX_VERDICT_BYTES
    row = ledger.verdicts.parse_verdict(written.read_text(encoding="utf-8"))
    assert row is not None and row["verdict"] == "select"
    assert (tmp_path / "runner" / step.FACTS_DIR / step.FACTS).read_bytes() == FACTS
    beside = tmp_path / "runner" / step.PARTS_DIR / step.PARTS_NAME
    parts = json.loads(beside.read_text(encoding="utf-8"))
    in_part = ["test/test_shapes.py", "test/test_state.py"]
    assert sorted(parts["linux"]) == in_part
    # One test of this file takes another way on Windows.
    assert sorted(parts["windows"]) == ["test/test_pack.py", *in_part]
    line = summary.read_text(encoding="utf-8")
    assert line == capsys.readouterr().out
    verdict = json.loads(written.read_text(encoding="utf-8"))
    for part in ("verdict `select`", "reason: None", "record 5.0 h old"):
        assert part in line
    # The line ends with the verdict's own timings, in the order the step names them, and the count.
    timings = verdict["timings"]
    assert set(step.TIMED) | {"modified_py"} == set(timings)
    took = ", ".join(f"{name} {timings[name]:.1f} s" for name in step.TIMED)
    assert line.rstrip().endswith(f"Took: {took}; {timings['modified_py']} modified .py files.")
    assert timings["modified_py"] == 1
    for share in (verdict["would_run_share"], verdict["windows"]["would_run_share"]):
        assert f"{share:.1%}" in line
    # With no record the line says so, and the verdict is still the ledger's to read.
    api.runs = (500, {}, b"")
    assert step.main(env, repo, api) == 0
    assert "verdict `full`" in summary.read_text(encoding="utf-8").splitlines()[-1]
    assert "no record" in summary.read_text(encoding="utf-8").splitlines()[-1]
    # A diff that was not scored names the fetch alone.
    last = summary.read_text(encoding="utf-8").splitlines()[-1]
    assert re.search(r"Took: fetch \d+\.\d s\.$", last), last
    # A long reason is cut in the line, never in the file.
    long = cts.unscored({}, "x" * (step.SUMMARY_REASON_CHARS + 50))
    assert "x" * step.SUMMARY_REASON_CHARS + "," in step.summary_line(long, None)
    # Nowhere to write, or a tree that is not a repository: exit 0, a notice, nothing raised.
    for broken, root in (({}, repo), ({**env, "RUNNER_TEMP": str(summary)}, repo)):
        assert step.main(broken, root, api) == 0
        assert "::notice::Test selection: no verdict written" in capsys.readouterr().out
    assert step.main({**env, "RUNNER_TEMP": str(tmp_path / "elsewhere")}, tmp_path, api) == 0
    elsewhere = tmp_path / "elsewhere" / step.VERDICT_DIR / step.VERDICT_NAME
    assert json.loads(elsewhere.read_text(encoding="utf-8"))["verdict"] == "full"


class _LoopbackServer(HTTPServer):
    """Binds without the host-name lookup `HTTPServer.server_bind` makes."""

    def server_bind(self) -> None:
        socketserver.TCPServer.server_bind(self)
        self.server_port = self.server_address[1]


def _serve(answer: Any) -> tuple[HTTPServer, threading.Thread, list[dict[str, str]]]:
    """A loopback server on a free port that answers one GET with `answer(handler)`."""
    seen: list[dict[str, str]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802  (the handler's fixed method name)
            seen.append({key.lower(): value for key, value in self.headers.items()})
            answer(self)

        def log_message(self, *args: Any) -> None:
            pass

    server = _LoopbackServer(("127.0.0.1", 0), Handler)
    server.timeout = FALLBACK_TIMEOUT_SECS
    thread = threading.Thread(target=server.handle_request, daemon=True)
    thread.start()
    return server, thread, seen


def test_the_archive_redirect_is_followed_without_the_token() -> None:
    archive = _zip({step.MEMBER: b"record"})

    def blob(handler: BaseHTTPRequestHandler) -> None:
        handler.send_response(200)
        handler.send_header("Content-Length", str(len(archive)))
        handler.end_headers()
        handler.wfile.write(archive)

    store, store_thread, store_seen = _serve(blob)

    def api(handler: BaseHTTPRequestHandler) -> None:
        handler.send_response(302)
        handler.send_header("Location", f"http://127.0.0.1:{store.server_port}/blob")
        handler.send_header("Content-Length", "0")
        handler.end_headers()

    front, front_thread, front_seen = _serve(api)
    try:
        status, headers, _body = step.http_get(
            f"http://127.0.0.1:{front.server_port}/zip", TOKEN, schemes=("http",)
        )
        # The transport hands the redirect back; it does not follow it with the token.
        assert status == 302 and store_seen == []
        assert front_seen[0]["authorization"] == f"Bearer {TOKEN}"
        status, _headers, body = step.http_get(headers["location"], "", schemes=("http",))
        assert status == 200 and step.member(body) == b"record"
        assert "authorization" not in store_seen[0]
    finally:
        for server, thread in ((front, front_thread), (store, store_thread)):
            thread.join(FALLBACK_TIMEOUT_SECS)
            server.server_close()
    with pytest.raises(step.NoBundle):
        step.http_get(f"http://127.0.0.1:{front.server_port}/zip", TOKEN)


def test_an_archive_damaged_anywhere_is_its_member_or_no_bundle() -> None:
    body = b"record " * 200
    held = io.BytesIO()
    with zipfile.ZipFile(held, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(step.MEMBER, body)
    sound = held.getvalue()
    damaged = [sound[:at] + bytes([sound[at] ^ 0xFF]) + sound[at + 1 :] for at in range(len(sound))]
    damaged += [sound[:size] for size in range(len(sound))]
    said = set()
    for archive in damaged:
        # One changed byte or a cut-short archive gives the member as uploaded or
        # `NoBundle`; nothing else escapes to the caller.
        try:
            assert step.member(archive) == body
        except step.NoBundle as error:
            said.add(str(error))
    # Among them, compressed data that does not inflate (`zlib.error`).
    assert "unreadable archive: error" in said


# -- the workflow wiring ----------------------------------------------------


def _ci() -> dict[str, Any]:
    return yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))


FIND = "Find the tests this change can affect"
DECIDE = "Decide test selection"
UPLOADS = {
    "Upload the test-selection verdict": f"{step.VERDICT_DIR}/{step.VERDICT_NAME}",
    "Upload the parts of the test selection": f"{step.PARTS_DIR}/{step.PARTS_NAME}",
    "Upload the file facts": f"{step.FACTS_DIR}/{step.FACTS}",
}


def test_the_steps_come_last_and_cannot_fail_the_job() -> None:
    changes = _ci()["jobs"]["changes"]
    steps = {s.get("name"): s for s in changes["steps"]}
    verdict, parts, facts = UPLOADS
    # Every other job waits for this one, so they run after all that sets its outputs.
    assert list(steps)[-5:] == [FIND, verdict, parts, DECIDE, facts]
    assert all(steps[name]["continue-on-error"] is True for name in list(steps)[-5:])
    for name in (FIND, verdict, parts):
        assert steps[name]["if"] == "github.event_name == 'pull_request'"
    # Nothing reads the verdict but the decision, which needs both uploads.
    assert "id" not in steps[FIND]
    uploaded = steps[DECIDE]["env"]["VERDICT_UPLOAD"]
    for first, second, expected in (
        ("success", "success", "success"),
        ("failure", "success", False),
        ("success", "failure", "failure"),
    ):
        known = {"steps.verdict_upload.outcome": first, "steps.parts_upload.outcome": second}
        assert _evaluate(uploaded, known) == expected
    # The script bounds itself well inside the step's timeout, which is seconds of the job's.
    minutes = steps[FIND]["timeout-minutes"]
    assert step.BUDGET_SECS + step.REQUEST_TIMEOUT <= minutes * 60
    assert minutes <= changes["timeout-minutes"] // 5
    assert 4 * step.REQUEST_TIMEOUT + step.MIN_SCORE_SECS <= step.BUDGET_SECS
    assert step.BUDGET_SECS <= cts.TIMEOUT_SECONDS


def test_the_step_gets_a_read_token_and_what_it_writes_is_uploaded() -> None:
    changes = _ci()["jobs"]["changes"]
    steps = {s.get("name"): s for s in changes["steps"]}
    # Read scopes only; `actions` is the one the artifact of another run needs.
    assert set(changes["permissions"].values()) == {"read"}
    assert "actions" in changes["permissions"]
    assert steps[FIND]["env"] == {
        "GH_TOKEN": "${{ github.token }}",
        "WINDOWS_PATHS": "${{ steps.filter.outputs.windows }}",
    }
    assert steps[FIND]["run"].strip() == "python3 scripts/ci_test_selection_step.py"
    for name, path in UPLOADS.items():
        assert steps[name]["with"]["path"] == "${{ runner.temp }}/" + path
        # A shard downloads all three by this prefix, and the ledger two by their names.
        assert steps[name]["with"]["name"] == path.partition("/")[0]
        assert path.startswith("test-selection-")
        assert steps[name]["with"]["overwrite"] is True


def _recording() -> dict[str, Any]:
    path = ROOT / ".github" / "workflows" / step.WORKFLOW
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def test_the_recording_can_write_nothing_and_no_merge_cuts_it_short() -> None:
    doc = _recording()
    assert doc["permissions"] == {"contents": "read"}
    assert doc["concurrency"]["cancel-in-progress"] is False
    for job in doc["jobs"].values():
        assert "permissions" not in job
        checkouts = [s["with"] for s in job["steps"] if "actions/checkout@" in str(s.get("uses"))]
        assert [given["persist-credentials"] for given in checkouts] == [False]


def test_only_the_recording_loads_the_recorder_and_it_keeps_no_answers() -> None:
    """The recorder slows every test, and a kept answer hides from it the code that gives one."""
    loads = []
    for path in (ROOT / ".github" / "workflows").glob("*.yml"):
        if "ci_test_deps_record" in path.read_text(encoding="utf-8"):
            loads.append(path.name)
    assert loads == [step.WORKFLOW]
    for name in ("setup.cfg", "pyproject.toml"):
        assert "ci_test_deps_record" not in (ROOT / name).read_text(encoding="utf-8")
    shard = json.dumps(_recording()["jobs"]["shard"])
    assert "-p scripts.ci_test_deps_record" in shard and "KIROCREW_FILE_FACTS" not in shard


def test_the_recording_workflow_publishes_what_the_step_asks_for() -> None:
    doc = _recording()
    # The events the step trusts are the only ones that start the publisher.
    assert set(doc.get("on") or doc[True]) == set(step.EVENTS)
    jobs = doc["jobs"]
    last = jobs["record"]["steps"][-1]["with"]
    assert (last["name"], last["path"]) == (step.ARTIFACT, "${{ runner.temp }}/out/*.zip")
    # Into that folder go the two files the step reads, and nothing else.
    build = next(s for s in jobs["record"]["steps"] if "ci_test_map.py" in s.get("run", ""))
    assert set(re.findall(r"RUNNER_TEMP/out/([\w.-]+)", build["run"])) == {step.MEMBER}
    (facts,) = [
        s["with"] for s in jobs["facts"]["steps"] if "upload-artifact@" in str(s.get("uses"))
    ]
    assert facts["path"] == "${{ runner.temp }}/" + step.FACTS
    fetched = [
        s["with"] for s in jobs["record"]["steps"] if "download-artifact@" in str(s.get("uses"))
    ]
    assert {"name": facts["name"], "path": "${{ runner.temp }}/out"} in fetched
    # A lost shard, a failed guard run or a record that does not pass its check leaves
    # readers the record of the run before. Without pipefail, `| tee` would hide the last.
    assert set(jobs["record"]["needs"]) == {"shard", "facts"} and "if" not in jobs["record"]
    assert re.findall(r"ci_test_map\.py (\w+)", build["run"]) == ["build", "check"]
    assert build["shell"] == "bash"
    assert not any({"if", "continue-on-error"} & set(s) for s in jobs["record"]["steps"])
    assert last["retention-days"] > step.MAX_BUNDLE_AGE_DAYS
