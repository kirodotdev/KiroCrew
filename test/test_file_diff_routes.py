"""The ``/api/file-diff/*`` routes, and the owner/OFF rule on ``/api/file-read`` and ``/api/file-diff``.

The owner with their credential-redaction switch OFF gets NO redaction pass on any
of these routes; every other requester keeps the unconditional pass. Jobs run
synchronously here (``_sync_jobs``), so no case depends on a worker thread's timing.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import urlencode

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer, make_mocked_request
from dashboard_owner_helpers import as_owner
from push_guard_helpers import _fixture_git_env

from kiro_crew.dashboard.file_diff import engine, formats
from kiro_crew.dashboard.file_diff import handlers as routes
from kiro_crew.dashboard.file_diff import media_mime
from kiro_crew.dashboard.handlers import files as files_mod
from kiro_crew.security import redact as bare_redact
from kiro_crew.testing.synthetic_credentials import ALNUM, github_classic, synth
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not available")

SECRET = github_classic(seed=911)


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=_fixture_git_env(),
        capture_output=True,
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init")
    _git(root, "config", "user.email", "t@example.test")
    _git(root, "config", "user.name", "T")
    return root


def _commit(repo: Path, name: str, data: bytes) -> Path:
    f = repo / name
    f.write_bytes(data)
    _git(repo, "add", name)
    _git(repo, "commit", "-m", "c")
    return f


@pytest.fixture(autouse=True)
def _sync_jobs(_floor_monkeypatch):
    """Each job computes in the request's own call, finished before ``wait``."""

    def submit(req):
        job = engine.Job()
        job.future.set_result(engine.compute(req, job))
        return job

    _floor_monkeypatch.setattr(engine, "submit", submit)
    _floor_monkeypatch.setattr(files_mod, "_sel", lambda: MagicMock())


@pytest.fixture
def owner_off(monkeypatch):
    """The owner with the switch OFF: any redaction call fails the test."""
    monkeypatch.setattr(
        files_mod, "_owner_view_bypasses_credential_pass", AsyncMock(return_value=True)
    )
    boom = MagicMock(side_effect=AssertionError("a redaction pass ran"))
    monkeypatch.setattr(files_mod, "redact", boom)
    monkeypatch.setattr(files_mod, "redact_owner_view_via_context", boom)
    return boom


@pytest.fixture
def redacted_audience(monkeypatch):
    monkeypatch.setattr(
        files_mod, "_owner_view_bypasses_credential_pass", AsyncMock(return_value=False)
    )
    spy = MagicMock(side_effect=bare_redact)
    monkeypatch.setattr(files_mod, "redact", spy)
    return spy


def _req(url: str, /, **query: str):
    req = make_mocked_request("GET", url + "?" + urlencode(query), app=as_owner(web.Application()))
    req["user"] = "local-app"
    req["app"] = ""
    return req


async def _json(handler, url: str, /, **query: str) -> tuple[int, dict]:
    resp = await handler(_req(url, **query))
    return resp.status, json.loads(resp.body)


async def _summary(**query: str) -> tuple[int, dict]:
    return await _json(routes.api_file_diff_summary, "/api/file-diff/summary", **query)


@pytest.mark.asyncio
async def test_the_summary_expands_its_path_off_the_event_loop(repo, owner_off, monkeypatch):
    # ``~user`` is an account lookup: under a slow directory service it would hold
    # every chat and the heartbeat if it ran on the loop.
    import asyncio

    f = _commit(repo, "t.txt", b"a\n")
    f.write_bytes(b"b\n")
    on_loop: list[bool] = []
    real = routes._target_path

    def spy(raw: str):
        try:
            asyncio.get_running_loop()
            on_loop.append(True)
        except RuntimeError:
            on_loop.append(False)
        return real(raw)

    monkeypatch.setattr(routes, "_target_path", spy)
    status, _body = await _summary(path=str(f))

    assert status == 200
    assert on_loop == [False]


# ── the owner/OFF rule ────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_owner_off_summary_runs_no_redaction(repo, owner_off):
    f = _commit(repo, "c.txt", b"k = x\n")
    f.write_bytes(f"k = {SECRET}\n".encode())
    status, body = await _summary(path=str(f))
    assert status == 200 and body["status"] == "modified"
    assert body["redacted"] is False
    assert SECRET in body["small"]["current"]
    owner_off.assert_not_called()


@pytest.mark.asyncio
async def test_another_audience_is_still_redacted(repo, redacted_audience):
    f = _commit(repo, "c.txt", b"k = x\n")
    f.write_bytes(f"k = {SECRET}\n".encode())
    status, body = await _summary(path=str(f))
    assert status == 200 and body["redacted"] is True
    assert SECRET not in json.dumps(body)
    redacted_audience.assert_called()


@pytest.mark.asyncio
async def test_owner_off_file_read_runs_no_redaction(tmp_path, owner_off):
    from kiro_crew.dashboard.handlers import api_file_read

    f = tmp_path / "secret.txt"
    # Bytes, so Windows text mode adds no carriage return to compare against.
    f.write_bytes(f"token {SECRET}\n".encode())
    resp = await api_file_read(_req("/api/file-read", path=str(f)))
    assert resp.status == 200
    assert resp.text == f"token {SECRET}\n"
    assert "X-Redacted" not in resp.headers
    owner_off.assert_not_called()


@pytest.mark.asyncio
async def test_non_owner_file_read_is_still_redacted(tmp_path, redacted_audience):
    from kiro_crew.dashboard.handlers import api_file_read

    f = tmp_path / "secret.txt"
    f.write_text(f"token {SECRET}\n")
    resp = await api_file_read(_req("/api/file-read", path=str(f)))
    assert SECRET not in resp.text
    assert resp.headers.get("X-Redacted") == "true"


@pytest.mark.asyncio
async def test_owner_off_old_file_diff_runs_no_redaction(repo, owner_off):
    from kiro_crew.dashboard.handlers import api_file_diff

    f = _commit(repo, "c.txt", f"k = {SECRET}\nkeep\n".encode())
    f.write_bytes(f"k = {SECRET}\nchanged\n".encode())
    status, body = await _json(api_file_diff, "/api/file-diff", path=str(f))
    assert body["status"] == "modified"
    assert SECRET in body["original"]
    assert "+changed" in body["diff"]
    owner_off.assert_not_called()


@pytest.mark.asyncio
async def test_a_buffer_past_the_decoded_bound_reads_as_the_diff_it_is_compared_with(
    repo, redacted_audience
):
    # The panel compares the editor buffer with the old diff's ``original``. A
    # private-key block masks to one tag, so a working file well past the decoded
    # reading's loop bound still fits the pair budget; the buffer is masked off the
    # loop as both diff sides are, so the line both files share reads alike and
    # draws no hunk.
    from kiro_crew.dashboard.handlers import api_file_diff, api_file_read

    token = "hf_" + synth(34, ALNUM, 21)
    shared = json.dumps({"out": "ok\n" + token}) + "\n"
    key = "\n".join("A" * 64 for _ in range(4100))
    kind = "RSA PRIVATE" + " KEY"
    pem = f"-----BEGIN {kind}-----\n{key}\n-----END {kind}-----\n"
    f = _commit(repo, "k.txt", ("line one\n" + shared).encode())
    f.write_bytes(("line one changed\n" + shared + pem).encode())

    resp = await api_file_read(_req("/api/file-read", path=str(f)))
    status, body = await _json(api_file_diff, "/api/file-diff", path=str(f))

    assert resp.status == 200 and status == 200 and body["status"] == "modified"
    assert token not in resp.text
    assert resp.text.splitlines()[1] == body["original"].splitlines()[1]


@pytest.mark.asyncio
async def test_old_file_diff_over_the_pair_budget_starts_no_paged_diff(repo, owner_off):
    from kiro_crew.dashboard.handlers import api_file_diff

    rows = [f"row {i}" for i in range(1000)]
    f = _commit(repo, "big.txt", ("\n".join(rows) + "\n").encode())
    rows[500] = "row 500 edited"
    f.write_bytes(("\n".join(rows) + "\n").encode())

    status, body = await _json(api_file_diff, "/api/file-diff", path=str(f))

    assert status == 200
    # No bodies past the budget, but git's status, so the panel still opens a
    # real edit in the paged diff.
    assert (body["status"], body["reason"], body["diff"], body["original"]) == (
        "modified",
        "too_large",
        "",
        "",
    )
    # The old route stages and diffs nothing; the paged view asks the summary.
    assert "diff_id" not in body
    _, summary = await _summary(path=str(f))
    _, page = await _json(
        routes.api_file_diff_hunks, "/api/file-diff/hunks", diff_id=summary["diff_id"]
    )
    assert page["total"] == 1 and "+row 500 edited" in page["hunks"][0]["patch"]


@pytest.mark.asyncio
@pytest.mark.parametrize("edit, status", [(True, "modified"), (False, "clean")])
async def test_an_over_budget_answer_carries_gits_own_status(repo, owner_off, edit, status):
    # The status comes from git itself, with no paged diff computed, so the
    # panel opens a real edit and leaves a clean file alone.
    from kiro_crew.dashboard.handlers import api_file_diff

    rows = [f"row {i}" for i in range(1000)]
    f = _commit(repo, "slow.txt", ("\n".join(rows) + "\n").encode())
    if edit:
        rows[10] = "row 10 edited"
        f.write_bytes(("\n".join(rows) + "\n").encode())

    _, body = await _json(api_file_diff, "/api/file-diff", path=str(f))

    assert (body["status"], body["reason"]) == (status, "too_large"), body


@pytest.mark.asyncio
async def test_an_over_budget_status_reads_the_file_name_literally(repo, owner_off, monkeypatch):
    # As a glob, `te[s]t.txt` also names `test.txt`, whose edit would then show
    # as a change to the clean file that was asked about.
    from kiro_crew.dashboard.handlers import api_file_diff

    monkeypatch.setattr(files_mod, "bytes_over_budget", lambda size: True)
    rows = [f"row {i}" for i in range(1000)]
    asked = _commit(repo, "te[s]t.txt", ("\n".join(rows) + "\n").encode())
    other = _commit(repo, "test.txt", ("\n".join(rows) + "\n").encode())
    rows[10] = "row 10 edited"
    other.write_bytes(("\n".join(rows) + "\n").encode())

    _, body = await _json(api_file_diff, "/api/file-diff", path=str(asked))

    assert (body["status"], body["reason"]) == ("clean", "too_large"), body


@pytest.mark.asyncio
async def test_a_status_probe_that_times_out_degrades_only_the_status(repo, owner_off, monkeypatch):
    # A stat-dirty file of HEAD's size makes `git diff --quiet` hash both bodies,
    # which can outrun its timeout: only the status degrades.
    import subprocess as subprocess_mod

    from kiro_crew.dashboard.handlers import api_file_diff

    rows = [f"row {i}" for i in range(1000)]
    f = _commit(repo, "hashed.txt", ("\n".join(rows) + "\n").encode())
    rows[3] = "row 3 EDITED"
    f.write_bytes(("\n".join(rows) + "\n").encode())
    real = files_mod.platform_compat.run_killing_tree_on_timeout

    def slow_quiet(argv, *a, **k):
        if "--quiet" in argv:
            raise subprocess_mod.TimeoutExpired(argv, 10)
        return real(argv, *a, **k)

    monkeypatch.setattr(files_mod.platform_compat, "run_killing_tree_on_timeout", slow_quiet)
    # Over the size check that runs before any body is read.
    monkeypatch.setattr(files_mod, "bytes_over_budget", lambda size: True)

    _, body = await _json(api_file_diff, "/api/file-diff", path=str(f))

    assert (body["status"], body["reason"]) == ("error", "too_large"), body
    assert "diff_id" not in body


@pytest.mark.asyncio
async def test_a_delivered_git_base_summary_is_recomputed_after_a_stage(repo, owner_off):
    # The job key names the working file only. After its summary went out, a
    # stage changes the index without touching the file: the next summary must
    # read the index again instead of reusing the finished job.
    f = _commit(repo, "s.txt", b"one\n")
    f.write_bytes(b"two\n")
    _, before = await _json(
        routes.api_file_diff_summary, "/api/file-diff/summary", path=str(f), base="index"
    )
    assert before["status"] == "modified", before
    _git(repo, "add", "s.txt")

    _, after = await _json(
        routes.api_file_diff_summary, "/api/file-diff/summary", path=str(f), base="index"
    )

    assert after["status"] == "clean", after


@pytest.mark.asyncio
async def test_the_summary_submits_off_the_event_loop(repo, owner_off, monkeypatch):
    # submit checks a kept job's cache entry on disk, so it runs on a worker thread.
    import threading

    f = _commit(repo, "t.txt", b"a\n")
    f.write_bytes(b"b\n")
    loop_thread = threading.get_ident()
    threads: list[int] = []
    real = engine.submit

    def tracked(req):
        threads.append(threading.get_ident())
        return real(req)

    monkeypatch.setattr(engine, "submit", tracked)
    status, _ = await _json(routes.api_file_diff_summary, "/api/file-diff/summary", path=str(f))
    assert status == 200 and threads and loop_thread not in threads


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["summary", "legacy"])
async def test_an_untrusted_unc_path_is_refused_before_any_probe(
    repo, owner_off, monkeypatch, route
):
    # On Windows a stat or realpath of \\host\share already sends the user's
    # credentials to that host, so the path is refused on its text alone.
    import os as os_mod

    from kiro_crew.dashboard.handlers import api_file_diff

    # Windows' verdict on this path, on any host: the refusal itself is lexical.
    monkeypatch.setattr(files_mod, "_unc_path_refused", lambda raw: "evil-host" in raw)
    probed: list[str] = []
    for name in ("lstat", "stat", "path.realpath"):
        owner = os_mod.path if name.startswith("path.") else os_mod
        attr = name.rsplit(".", 1)[-1]
        real = getattr(owner, attr)

        def spy(p, *a, _real=real, **k):
            if "evil-host" in str(p):
                probed.append(str(p))
            return _real(p, *a, **k)

        monkeypatch.setattr(owner, attr, spy)
    unc = "\\\\evil-host\\share\\x.txt"
    sel = MagicMock()
    monkeypatch.setattr(files_mod, "_sel", lambda: sel)
    monkeypatch.setattr(routes, "_target_path", lambda raw: raw or None)
    handler = routes.api_file_diff_summary if route == "summary" else api_file_diff
    status, body = await _json(handler, "/api/file-diff", path=unc)

    assert (status, body.get("code")) == (400, "unc_path_refused"), body
    assert probed == []
    # The refusal is an audited denial that names the path, as every other UNC refusal is.
    (call,) = [
        c for c in sel.log_api_access.call_args_list if c.kwargs.get("error") == "unc_path_refused"
    ]
    assert call.kwargs["operation"] == ("file_diff_summary" if route == "summary" else "file_diff")
    assert (call.kwargs["outcome"], call.kwargs["error"], call.kwargs["resources"]) == (
        "denied",
        "unc_path_refused",
        unc,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["summary", "legacy"])
async def test_a_share_under_a_mapped_drive_is_diffed_in_the_drives_spelling(
    repo, owner_off, monkeypatch, route
):
    # The file browser spells a mapped drive's files as the share; the viewer's
    # file routes admit that spelling as the drive letter's, and so must these.
    from kiro_crew.dashboard.handlers import api_file_diff

    f = _commit(repo, "m.txt", b"a\n")
    f.write_bytes(b"b\n")
    share = "\\\\fs\\team\\sub\\m.txt"
    monkeypatch.setattr(files_mod, "_unc_path_refused", lambda raw: raw.startswith("\\\\"))
    seen: list[str] = []

    def drive_spelling(raw: str) -> str | None:
        seen.append(raw)
        return str(f) if raw == share else None

    monkeypatch.setattr(files_mod, "_drive_spelling", drive_spelling)
    monkeypatch.setattr(routes, "_target_path", lambda raw: raw or None)
    handler = routes.api_file_diff_summary if route == "summary" else api_file_diff

    status, body = await _json(handler, "/api/file-diff", path=share)

    assert status == 200 and body.get("code") != "unc_path_refused", body
    assert body["status"] == "modified"
    assert seen == [share]
    # A share that no drive is mapped to is refused as before.
    status, body = await _json(handler, "/api/file-diff", path="\\\\other\\team\\sub\\m.txt")
    assert (status, body.get("code")) == (400, "unc_path_refused")


_DRIVES = {"Y:": "\\\\fs\\Team\\sub", "Z:": "\\\\FS\\team", "W:": "\\\\other\\Team\\sub"}
_ADMITTED = "Y:\\proj\\README.md"


def _recorded(monkeypatch, changes, target=_ADMITTED):
    """``routes._recorded_change`` over a transcript of *changes*, on a stood-in Windows."""
    from types import SimpleNamespace

    from kiro_crew.dashboard import chat_folders_paths, session_files

    monkeypatch.setattr(files_mod.platform_compat, "IS_WINDOWS", True)
    monkeypatch.setattr(chat_folders_paths, "_mapped_drives", lambda: dict(_DRIVES))
    rows = [{"role": "assistant", "meta": {"file_changes": [c]}} for c in changes]
    monkeypatch.setattr(session_files, "_read_rows", lambda *a, **k: rows)
    monkeypatch.setattr(session_files, "_pending_paths", lambda slot: [])
    # Recorded paths are absolute Windows paths here; the host's own join is not used.
    monkeypatch.setattr(session_files, "_resolve", lambda path, project: path)
    monkeypatch.setattr("kiro_crew.dashboard.chat_utils_slots.slot_history_key", lambda s: "k")
    state = SimpleNamespace(conversation_log=object())
    return routes._recorded_change(state, SimpleNamespace(project=""), target)


@pytest.mark.parametrize(
    "recorded",
    [
        "\\\\fs\\Team\\sub\\proj\\README.md",  # the share, as the file browser spells it
        "\\\\FS\\TEAM\\SUB\\proj\\readme.md",  # the same share in another case
        "\\\\?\\UNC\\fs\\Team\\sub\\proj\\README.md",  # its long-path form
        "Y:\\proj\\README.md",  # the drive the route admits
        "y:/proj/README.md",  # lower case, forward slashes
        "Z:\\sub\\proj\\README.md",  # a letter mapped to the folder above
        "\\\\?\\Y:\\proj\\README.md",
        "\\\\?\\y:/proj/README.md",
    ],
)
def test_a_recorded_change_is_found_under_every_spelling_of_a_mapped_drives_file(
    monkeypatch, recorded
):
    # The route admits a share in its drive's spelling, but the transcript keeps
    # whatever spelling was written: the snapshot lookup must know them as one file.
    change = {"path": recorded, "before": "a\n", "after": "b\n"}

    assert _recorded(monkeypatch, [change]) == ("", change, recorded)


@pytest.mark.parametrize(
    "recorded",
    [
        "W:\\proj\\README.md",  # a letter mapped to another host's share
        "\\\\fs\\Team\\subx\\proj\\README.md",  # a share whose name only starts alike
        "\\\\fs\\Team\\sub\\proj\\..\\README.md",  # steps out of the folder
        "Y:\\proj\\other.md",
        "C:\\proj\\README.md",
    ],
)
def test_a_recorded_change_to_another_file_is_never_matched(monkeypatch, recorded):
    change = {"path": recorded, "before": "a\n", "after": "b\n"}

    assert _recorded(monkeypatch, [change])[:2] == ("not_edited", None)


@pytest.mark.parametrize(
    "recorded", ["\\\\?\\Y:\\proj\\README.md.", "\\\\?\\UNC\\fs\\Team\\sub\\proj\\README.md."]
)
def test_a_verbatim_only_name_never_matches_its_plain_spelling(monkeypatch, recorded):
    change = {"path": recorded, "before": "a\n", "after": "b\n"}

    assert _recorded(monkeypatch, [change], "Y:\\proj\\README.md.")[:2] == ("not_edited", None)
    assert _recorded(monkeypatch, [change], recorded) == ("", change, recorded)


def test_the_newest_recorded_change_wins_whichever_spelling_it_was_written_under(monkeypatch):
    first = {"path": "Y:\\proj\\README.md", "before": "v0\n", "after": "v1\n"}
    second = {"path": "Z:\\sub\\proj\\README.md", "before": "v1\n", "after": "v2\n"}

    assert _recorded(monkeypatch, [first, second]) == ("", second, second["path"])
    assert _recorded(monkeypatch, [second, first]) == ("", first, first["path"])


def test_a_recorded_path_is_matched_exactly_where_files_have_one_spelling(monkeypatch):
    from types import SimpleNamespace

    from kiro_crew.dashboard import session_files

    monkeypatch.setattr(files_mod.platform_compat, "IS_WINDOWS", False)
    change = {"path": "/repo/README.md", "before": "a\n", "after": "b\n"}
    rows = [{"role": "assistant", "meta": {"file_changes": [change]}}]
    monkeypatch.setattr(session_files, "_read_rows", lambda *a, **k: rows)
    monkeypatch.setattr(session_files, "_pending_paths", lambda slot: [])
    monkeypatch.setattr("kiro_crew.dashboard.chat_utils_slots.slot_history_key", lambda s: "k")
    state, slot = SimpleNamespace(conversation_log=object()), SimpleNamespace(project="")

    # The route hands the lookup a normalized path, which is the platform's own
    # spelling: backslashes on a Windows runner that is merely told it is not one.
    target = os.path.normpath("/repo/README.md")
    assert routes._recorded_change(state, slot, target) == ("", change, target)
    assert routes._recorded_change(state, slot, os.path.normpath("/repo/readme.md"))[:2] == (
        "not_edited",
        None,
    )


@pytest.mark.asyncio
async def test_a_stalled_sensitive_path_check_is_a_retry_not_a_denial(repo, owner_off, monkeypatch):
    # The gate refuses a path it could not verify in time exactly as it refuses a
    # match; told apart by its reason, a stall answers 503 and records no match.
    from kiro_crew.security import paths as paths_mod

    f = _commit(repo, "s.txt", b"a\n")
    f.write_bytes(b"b\n")
    monkeypatch.setattr(files_mod, "is_sensitive_path", lambda p: True)
    stall = paths_mod.UNVERIFIABLE_PATH_PREFIX + ": " + str(f)
    monkeypatch.setattr(paths_mod, "sensitive_path_refusal", lambda p, base_dir=None: stall)

    status, body = await _summary(path=str(f))

    assert (status, body.get("code")) == (503, "path_probe_busy"), body
    # A real match is still denied.
    match = "Blocked: access to sensitive path: " + str(f)
    monkeypatch.setattr(paths_mod, "sensitive_path_refusal", lambda p, base_dir=None: match)
    status, body = await _summary(path=str(f))
    assert (status, body.get("code")) == (403, "access_denied")


# ── the routes ────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_hunks_and_lines_pages(repo, owner_off):
    rows = [f"r{i}" for i in range(600)]
    f = _commit(repo, "p.txt", ("\n".join(rows) + "\n").encode())
    rows[100] = "R100"
    rows[500] = "R500"
    f.write_bytes(("\n".join(rows) + "\n").encode())
    _, s = await _summary(path=str(f))
    assert "small" not in s and s["stats"]["hunks"] == 2

    status, page = await _json(
        routes.api_file_diff_hunks,
        "/api/file-diff/hunks",
        diff_id=s["diff_id"],
        start="1",
        count="1",
    )
    assert status == 200 and page["total"] == 2
    assert page["hunks"][0]["index"] == 1 and "+R500" in page["hunks"][0]["patch"]

    status, lines = await _json(
        routes.api_file_diff_lines,
        "/api/file-diff/lines",
        diff_id=s["diff_id"],
        side="old",
        start="104",
        count="3",
    )
    assert status == 200
    assert lines == {"start": 104, "lines": ["r103", "r104", "r105"], "total_lines": 600}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "route,query,code",
    [
        ("hunks", {"count": "201"}, "invalid_page"),
        ("hunks", {"start": "-1"}, "invalid_page"),
        ("lines", {"side": "old", "count": "2001"}, "invalid_page"),
        ("lines", {"side": "both"}, "invalid_side"),
        ("lines", {"side": "new", "start": "0"}, "invalid_page"),
        # Digits by ``str.isdigit`` that ``int`` refuses.
        ("hunks", {"start": "\u00b2"}, "invalid_page"),
        ("hunks", {"count": "\u00b2"}, "invalid_page"),
        ("lines", {"side": "new", "count": "\u2460"}, "invalid_page"),
    ],
)
async def test_page_bounds(repo, owner_off, route, query, code):
    f = _commit(repo, "a.txt", b"a\n")
    f.write_bytes(b"b\n")
    _, s = await _summary(path=str(f))
    handler = routes.api_file_diff_hunks if route == "hunks" else routes.api_file_diff_lines
    status, body = await _json(handler, f"/api/file-diff/{route}", diff_id=s["diff_id"], **query)
    assert (status, body["code"]) == (400, code)


@pytest.mark.asyncio
async def test_an_unknown_or_malformed_diff_id(owner_off):
    status, body = await _json(routes.api_file_diff_hunks, "/api/file-diff/hunks", diff_id="0" * 64)
    assert (status, body["code"]) == (404, "diff_expired")
    status, body = await _json(routes.api_file_diff_hunks, "/api/file-diff/hunks", diff_id="../x")
    assert (status, body["code"]) == (400, "invalid_diff_id")


@pytest.mark.asyncio
async def test_an_unredacted_diff_is_not_paged_to_a_request_that_needs_redaction(
    repo, owner_off, monkeypatch
):
    f = _commit(repo, "a.txt", b"a\n")
    f.write_bytes(b"b\n")
    _, s = await _summary(path=str(f))
    monkeypatch.setattr(
        files_mod, "_owner_view_bypasses_credential_pass", AsyncMock(return_value=False)
    )
    sel = MagicMock()
    monkeypatch.setattr(files_mod, "_sel", lambda: sel)
    status, body = await _json(
        routes.api_file_diff_hunks, "/api/file-diff/hunks", diff_id=s["diff_id"]
    )
    assert (status, body["code"]) == (404, "diff_expired")
    # The refused page is an audited denial, naming the diff and the modes.
    (call,) = sel.log_api_access.call_args_list
    assert call.kwargs["operation"] == "file_diff_hunks"
    assert call.kwargs["outcome"] == "denied"
    assert call.kwargs["resources"] == f"diff_id={s['diff_id']}"
    assert call.kwargs["error"] == "redaction none < credentials"


@pytest.mark.asyncio
async def test_an_owner_view_diff_is_never_paged_to_a_request_needing_the_full_pass(
    repo, monkeypatch
):
    # On a composed companion the owner's view runs only the companion's patterns
    # (the core pass stood down). That entry keys apart from a fully redacted one
    # and is never served to an audience that needs the full pass.
    f = _commit(repo, "a.txt", b"a\n")
    f.write_bytes(b"b\n")
    owner_pass = files_mod._owner_view_pass
    monkeypatch.setattr(files_mod, "redact_owner_view_via_context", lambda text: text)
    monkeypatch.setattr(files_mod, "_file_view_redactor", AsyncMock(return_value=owner_pass))
    _, owner = await _summary(path=str(f))
    monkeypatch.setattr(files_mod, "_file_view_redactor", AsyncMock(return_value=bare_redact))
    _, full = await _summary(path=str(f))
    assert owner["diff_id"] != full["diff_id"]
    status, body = await _json(
        routes.api_file_diff_hunks, "/api/file-diff/hunks", diff_id=owner["diff_id"]
    )
    assert (status, body["code"]) == (404, "diff_expired")
    # A more redacted entry still answers the owner.
    monkeypatch.setattr(files_mod, "_file_view_redactor", AsyncMock(return_value=owner_pass))
    status, _ = await _json(
        routes.api_file_diff_hunks, "/api/file-diff/hunks", diff_id=full["diff_id"]
    )
    assert status == 200


def test_the_redaction_mode_names_the_owner_view_pass_apart():
    assert engine.redaction_mode(None) == engine.REDACTION_NONE
    assert engine.redaction_mode(files_mod._owner_view_pass) == engine.REDACTION_OWNER_VIEW
    assert engine.redaction_mode(bare_redact) == engine.REDACTION_CREDENTIALS
    assert engine.serves(engine.REDACTION_CREDENTIALS, engine.REDACTION_NONE)
    assert not engine.serves(engine.REDACTION_OWNER_VIEW, engine.REDACTION_CREDENTIALS)
    assert not engine.serves(engine.REDACTION_NONE, engine.REDACTION_OWNER_VIEW)


@pytest.mark.asyncio
async def test_a_sensitive_path_is_403(repo, owner_off, monkeypatch):
    f = _commit(repo, "a.txt", b"a\n")
    monkeypatch.setattr(files_mod, "is_sensitive_path", lambda p: True)
    status, body = await _summary(path=str(f))
    assert (status, body) == (403, {"error": "Access denied", "code": "access_denied"})


@pytest.mark.asyncio
async def test_a_link_to_a_sensitive_file_is_403(repo, owner_off, monkeypatch):
    target = _commit(repo, "inner.txt", b"a\n")
    link = repo / "outer.txt"
    # A file link needs a real symlink: listed in test/requires-real-symlinks.txt.
    link.symlink_to(target)
    real = files_mod.is_sensitive_path
    monkeypatch.setattr(files_mod, "is_sensitive_path", lambda p: p == str(target) or real(p))
    status, _ = await _summary(path=str(link))
    assert status == 403


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "query,status,code",
    [
        ({"path": "relative.txt"}, 400, "path_required"),
        ({"path": "/x", "base": "tip"}, 400, "invalid_base"),
        ({"path": "/x", "view": "zip"}, 400, "invalid_view"),
    ],
)
async def test_summary_argument_errors(owner_off, query, status, code):
    got, body = await _summary(**query)
    assert (got, body["code"]) == (status, code)


@pytest.mark.asyncio
async def test_an_option_shaped_ref_is_base_missing(repo, owner_off):
    f = _commit(repo, "a.txt", b"a\n")
    status, body = await _summary(path=str(f), base="ref:--output=/tmp/pwn")
    assert (status, body["reason"]) == (200, "base_missing")


@pytest.mark.asyncio
async def test_a_still_running_job_answers_computing(repo, owner_off, monkeypatch):
    f = _commit(repo, "a.txt", b"a\n")
    monkeypatch.setattr(engine, "wait", AsyncMock(return_value=None))
    status, body = await _summary(path=str(f))
    assert (status, body["status"]) == (200, "computing")


@pytest.mark.asyncio
async def test_the_owner_gate_refuses_before_any_work(repo, monkeypatch):
    f = _commit(repo, "a.txt", b"a\n")
    refused = web.json_response({"error": "owner only", "code": "owner_only"}, status=403)
    monkeypatch.setattr(
        files_mod, "require_owner_dashboard_request", AsyncMock(return_value=refused)
    )
    monkeypatch.setattr(engine, "submit", MagicMock(side_effect=AssertionError("computed")))
    for handler, url in (
        (routes.api_file_diff_summary, "/api/file-diff/summary"),
        (routes.api_file_diff_hunks, "/api/file-diff/hunks"),
        (routes.api_file_diff_lines, "/api/file-diff/lines"),
        (routes.api_file_diff_blob, "/api/file-diff/blob"),
    ):
        resp = await handler(_req(url, path=str(f), diff_id="0" * 64))
        assert resp.status == 403


def test_a_pdf_is_served_as_a_pdf_whatever_its_name_says():
    assert media_mime.media_mime("scan.png", b"%PDF-1.7\n") == "application/pdf"
    assert media_mime.media_mime("a.png", b"\x89PNG\r\n\x1a\n" + bytes(8)) == "image/png"
    # A name alone types nothing: bytes no rule recognizes are an opaque download.
    assert media_mime.media_mime("a.png", b"plain text\n") == media_mime.OCTET_STREAM


@pytest.mark.asyncio
async def test_each_media_side_is_served_under_its_own_type(repo, owner_off):
    """A PNG replaced by a JPEG under the same name: each side is typed by its own bytes."""
    png = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 4
    jpeg = b"\xff\xd8\xff\xe0" + bytes(range(256)) * 4
    f = _commit(repo, "pic.png", png)
    f.write_bytes(jpeg)
    _, s = await _summary(path=str(f))
    assert s["view"] == "media", s

    app = as_owner(web.Application())
    app.router.add_get("/api/file-diff/blob", routes.api_file_diff_blob)
    async with TestClient(TestServer(app, host="127.0.0.1", port=0)) as client:
        types = {}
        for side in ("old", "new"):
            resp = await client.get(
                "/api/file-diff/blob", params={"diff_id": s["diff_id"], "side": side}
            )
            assert resp.status == 200
            types[side] = resp.headers["Content-Type"]
    assert types == {"old": "image/png", "new": "image/jpeg"}


@pytest.mark.asyncio
async def test_an_svg_side_is_served_sandboxed(repo, owner_off, monkeypatch):
    """An SVG opened in its own tab is an inert document: no script, no form, opaque origin."""
    svg = b'<svg xmlns="http://www.w3.org/2000/svg"><foreignObject><form action="/x"/></foreignObject></svg>\n'
    f = _commit(repo, "pic.svg", svg)
    f.write_bytes(svg + b" ")
    monkeypatch.setattr(formats, "detect_kind", lambda path, head: "svg")
    monkeypatch.setattr(formats, "available_views", lambda kind: ["media"])
    _, s = await _summary(path=str(f))

    app = as_owner(web.Application())
    app.router.add_get("/api/file-diff/blob", routes.api_file_diff_blob)
    async with TestClient(TestServer(app, host="127.0.0.1", port=0)) as client:
        resp = await client.get(
            "/api/file-diff/blob", params={"diff_id": s["diff_id"], "side": "old"}
        )
    assert resp.status == 200
    assert resp.headers["Content-Type"] == "image/svg+xml"
    policy = {part.strip() for part in resp.headers["Content-Security-Policy"].split(";")}
    assert {"script-src 'none'", "form-action 'none'", "sandbox"} <= policy


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("base", "masked"), [("snapshot", True), ("head", False)], ids=["transcript", "disk"]
)
async def test_the_owners_disk_switch_does_not_unmask_a_recorded_change(
    repo, owner_off, monkeypatch, base, masked
):
    # The sides of a recorded change are transcript text, which the session-file route
    # delivers masked whatever the owner's switch says. The switch is for files on disk.
    f = _commit(repo, "a.txt", b"a\n")
    seen: list = []

    async def fake_snapshot_change(request, target):
        return {"path": target}, "recorded", None

    async def fake_start_diff(path, **kwargs):
        seen.append(kwargs["redactor"])
        return engine.Job(), {"status": "clean", "diff_id": "a" * 64}

    monkeypatch.setattr(routes, "_snapshot_change", fake_snapshot_change)
    monkeypatch.setattr(routes, "start_diff", fake_start_diff)
    status, _ = await _summary(path=str(f), base=base, slot="s1")
    assert status == 200
    assert (seen == [files_mod.redact]) is masked
    if not masked:
        assert files_mod.redact not in seen  # the disk view still follows the switch


@pytest.mark.asyncio
async def test_a_snapshot_base_without_a_slot_is_refused(repo, owner_off):
    f = _commit(repo, "a.txt", b"a\n")
    status, body = await _summary(path=str(f), base="snapshot")
    assert (status, body["code"]) == (400, "slot_required")


@pytest.mark.asyncio
async def test_a_media_side_is_served_with_range(repo, owner_off, monkeypatch):
    png = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 4
    f = _commit(repo, "pic.png", png)
    f.write_bytes(png[::-1])
    monkeypatch.setattr(formats, "detect_kind", lambda path, head: "image")
    monkeypatch.setattr(formats, "available_views", lambda kind: ["media"])
    _, s = await _summary(path=str(f))
    assert s["view"] == "media" and s["stats"]["hunks"] == 0

    app = as_owner(web.Application())
    app.router.add_get("/api/file-diff/blob", routes.api_file_diff_blob)
    async with TestClient(TestServer(app, host="127.0.0.1", port=0)) as client:
        full = await client.get(
            "/api/file-diff/blob", params={"diff_id": s["diff_id"], "side": "old"}
        )
        assert full.status == 200
        assert await full.read() == png
        assert full.headers["Content-Type"] == "image/png"
        assert full.headers["X-Content-Type-Options"] == "nosniff"
        # A cached copy would skip the audience check a later view must pass.
        assert full.headers["Cache-Control"] == "no-store"
        part = await client.get(
            "/api/file-diff/blob",
            params={"diff_id": s["diff_id"], "side": "new"},
            headers={"Range": "bytes=0-7"},
        )
        assert part.status == 206
        assert await part.read() == png[::-1][:8]
        text_side = await client.get(
            "/api/file-diff/blob", params={"diff_id": "0" * 64, "side": "new"}
        )
        assert text_side.status == 404


def _audit_rows(sel: MagicMock, operation: str) -> list:
    return [c for c in sel.log_api_access.call_args_list if c.kwargs.get("operation") == operation]


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["summary", "legacy"])
async def test_a_repo_named_driver_refusal_is_an_audited_denial(
    repo, owner_off, monkeypatch, route
):
    # A safety refusal answers HTTP 200 with a reason; the audit still records a denial.
    from kiro_crew.dashboard.handlers import api_file_diff

    f = _commit(repo, "a.txt", b"a\n")
    f.write_bytes(b"b\n")
    _git(repo, "config", "filter.planted.clean", "cat")
    sel = MagicMock()
    monkeypatch.setattr(files_mod, "_sel", lambda: sel)
    handler = routes.api_file_diff_summary if route == "summary" else api_file_diff
    status, body = await _json(handler, "/api/file-diff", path=str(f))

    assert (status, body["reason"]) == (200, "unsafe_repo_driver"), body
    (call,) = _audit_rows(sel, "file_diff_summary" if route == "summary" else "file_diff")
    assert (call.kwargs["outcome"], call.kwargs["error"]) == ("denied", "unsafe_repo_driver")


@pytest.mark.asyncio
async def test_a_clean_pair_whose_media_side_was_refused_is_an_audited_denial(
    repo, redacted_audience, monkeypatch
):
    # The pair is unchanged, so the answer is "no changes"; the side it would have
    # served raw held a credential, which the audit records though the answer hides it.
    png = b"\x89PNG\r\n\x1a\n" + bytes(8) + SECRET.encode() + bytes(8)
    f = _commit(repo, "pic.png", png)
    sel = MagicMock()
    monkeypatch.setattr(files_mod, "_sel", lambda: sel)
    status, body = await _summary(path=str(f))

    assert (status, body["status"]) == (200, "clean"), body
    assert not any(key.startswith("_") for key in body), body
    (call,) = _audit_rows(sel, "file_diff_summary")
    assert (call.kwargs["outcome"], call.kwargs["error"]) == (
        "denied",
        "unsupported:media_credential_detected",
    )


@pytest.mark.asyncio
async def test_a_refused_open_on_the_panel_diff_is_an_audited_denial(repo, owner_off, monkeypatch):
    # The checked open refuses a link swapped in after the path check: the panel's
    # answer fails closed as before, and the audit names a denial with its code.
    from kiro_crew.dashboard.handlers import api_file_diff

    f = _commit(repo, "a.txt", b"a\n")
    f.write_bytes(b"b\n")
    sel = MagicMock()
    monkeypatch.setattr(files_mod, "_sel", lambda: sel)
    monkeypatch.setattr(
        files_mod,
        "_open_checked_file",
        lambda path, **_k: files_mod._OpenDenied("symlink_refused", path),
    )
    status, body = await _json(api_file_diff, "/api/file-diff", path=str(f))

    assert (status, body["status"], body["diff"]) == (200, "error", ""), body
    assert not any(key.startswith("_") for key in body), body
    (call,) = _audit_rows(sel, "file_diff")
    assert (call.kwargs["outcome"], call.kwargs["error"]) == (
        "denied",
        "unreadable:symlink_refused",
    )


@pytest.mark.asyncio
async def test_a_pdf_extractor_timeout_is_a_timeout_not_a_denial(
    repo, redacted_audience, monkeypatch
):
    f = _commit(repo, "a.pdf", b"%PDF-1.4\n1\n")
    f.write_bytes(b"%PDF-1.4\n2\n")
    real = formats.normalize_to_file

    def timed_out(kind, view, src, dst, **kwargs):
        if (kind, view) == ("pdf", "extracted"):
            return formats.NormalizeResult(ok=False, reason="timeout")
        return real(kind, view, src, dst, **kwargs)

    monkeypatch.setattr(formats, "normalize_to_file", timed_out)
    sel = MagicMock()
    monkeypatch.setattr(files_mod, "_sel", lambda: sel)
    status, body = await _summary(path=str(f), view="media")

    assert (status, body["status"], body["reason"]) == (200, "error", "timeout"), body
    (call,) = _audit_rows(sel, "file_diff_summary")
    assert (call.kwargs["outcome"], call.kwargs["error"]) == ("allowed", "timeout")


@pytest.mark.asyncio
async def test_the_lines_route_reads_a_part_of_a_line_from_a_byte_offset(repo, owner_off):
    f = _commit(repo, "a.txt", b"a\n")
    f.write_bytes(b"abcdef\n")
    _, s = await _summary(path=str(f))
    lines = routes.api_file_diff_lines
    status, page = await _json(
        lines, "/api/file-diff/lines", diff_id=s["diff_id"], side="new", start="1", offset="2"
    )
    assert (status, page["lines"], page["offset"], page["next_offset"]) == (200, ["cdef"], 2, None)
    status, body = await _json(
        lines, "/api/file-diff/lines", diff_id=s["diff_id"], side="new", start="1", offset="-1"
    )
    assert (status, body["code"]) == (400, "invalid_page")
