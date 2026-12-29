"""A cached redacted file diff answers only under the rule set that redacted it.

``engine.rules_token`` names that rule set: a value new in every gateway process,
the platform's governance generation and the owner's published redaction setting.
A redacted entry (``owner_view`` or ``credentials``) is keyed on it and pages only
under it; a ``none`` entry ran no pass and is kept across rule sets. Each case
computes synchronously in the test's own thread; the cache lives under the
per-test ``KIROCREW_HOME`` the conftest floor pins.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import urlencode

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from dashboard_owner_helpers import as_owner
from push_guard_helpers import _fixture_git_env

from kiro_crew import redaction_seams
from kiro_crew.dashboard.file_diff import cache, engine
from kiro_crew.dashboard.file_diff import handlers as routes
from kiro_crew.dashboard.handlers import files as files_mod
from kiro_crew.platform import context as platform_context
from kiro_crew.security import redact
from kiro_crew.testing.synthetic_credentials import github_classic
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not available")

SECRET = github_classic(seed=4242)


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


def _secret_file(repo: Path) -> Path:
    f = repo / "c.txt"
    f.write_bytes(b"k = x\n")
    _git(repo, "add", "c.txt")
    _git(repo, "commit", "-m", "c")
    f.write_bytes(f"k = {SECRET}\n".encode())
    return f


def _misses_the_secret(text: str) -> str:
    """A credential pass from a rule set with no detector for this credential."""
    return text


def _new_process(monkeypatch) -> None:
    """What a gateway restart changes: the process's own rules value."""
    monkeypatch.setattr(engine, "_PROCESS_RULES", "another-process", raising=False)


def _count_texts(monkeypatch) -> list[int]:
    calls: list[int] = []
    real = engine._texts

    def counting(*args, **kwargs):
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(engine, "_texts", counting)
    return calls


# ── the engine ────────────────────────────────────────────────────────────────


def test_a_redacted_entry_is_not_served_under_another_rule_set(repo, monkeypatch):
    f = _secret_file(repo)
    old = engine.compute(engine.DiffRequest(path=str(f), redactor=_misses_the_secret))
    assert SECRET in old["small"]["current"]  # the older rules let it through
    _new_process(monkeypatch)

    new = engine.compute(engine.DiffRequest(path=str(f), redactor=redact))

    assert SECRET not in json.dumps(new)
    assert new["redacted"] is True
    assert new["diff_id"] != old["diff_id"]


def test_an_entry_with_no_pass_is_kept_across_rule_sets(repo, monkeypatch):
    f = _secret_file(repo)
    first = engine.compute(engine.DiffRequest(path=str(f)))
    texts = _count_texts(monkeypatch)
    _new_process(monkeypatch)
    generation = platform_context.governance_generation()
    monkeypatch.setattr(platform_context, "_GOVERNANCE_GENERATION", generation + 1)

    again = engine.compute(engine.DiffRequest(path=str(f)))

    assert again["diff_id"] == first["diff_id"]
    assert texts == []  # answered from the cached entry
    assert SECRET in again["small"]["current"]
    assert engine.DiffRequest(path=str(f)).rules == ""


@pytest.mark.parametrize("moves", ["governance", "setting"])
def test_a_rule_change_inside_one_process_computes_afresh(repo, monkeypatch, moves):
    f = _secret_file(repo)
    before = engine.DiffRequest(path=str(f), redactor=redact)
    first = engine.compute(before)
    texts = _count_texts(monkeypatch)
    if moves == "governance":
        generation = platform_context.governance_generation()
        monkeypatch.setattr(platform_context, "_GOVERNANCE_GENERATION", generation + 1)
    else:
        monkeypatch.setattr(redaction_seams, "_generation", redaction_seams.generation() + 1)

    after = engine.DiffRequest(path=str(f), redactor=redact)
    again = engine.compute(after)

    assert after.rules != before.rules
    assert after.job_key() != before.job_key()
    assert after.slot_key() != before.slot_key()
    assert again["diff_id"] != first["diff_id"]
    assert texts == [1]
    assert SECRET not in json.dumps(again)


def test_an_entry_whose_rules_moved_while_it_was_computed_answers_only_the_old_rules(
    repo, monkeypatch
):
    # The rules are read when the request is made, before any pass runs. An entry
    # whose rules move during its computation stays keyed under the rules read
    # then: no request made after the move hits it, and its pages are refused.
    f = _secret_file(repo)
    real = engine._texts

    def moving(*args, **kwargs):
        out = real(*args, **kwargs)
        generation = platform_context.governance_generation()
        monkeypatch.setattr(platform_context, "_GOVERNANCE_GENERATION", generation + 1)
        return out

    monkeypatch.setattr(engine, "_texts", moving)
    first = engine.compute(engine.DiffRequest(path=str(f), redactor=redact))
    monkeypatch.setattr(engine, "_texts", real)
    mode, rules = engine.entry_state(first["diff_id"]) or ("", "")

    assert cache.entry(first["diff_id"]) is not None
    assert not engine.current_rules(mode, rules)
    again = engine.compute(engine.DiffRequest(path=str(f), redactor=redact))
    assert again["diff_id"] != first["diff_id"]
    mode, rules = engine.entry_state(again["diff_id"]) or ("", "")
    assert engine.current_rules(mode, rules)


# ── the page routes ───────────────────────────────────────────────────────────


@pytest.fixture
def routes_harness(_floor_monkeypatch, monkeypatch):
    """Jobs compute in the request's own call; every request needs the full pass."""

    def submit(req):
        job = engine.Job()
        job.future.set_result(engine.compute(req, job))
        return job

    _floor_monkeypatch.setattr(engine, "submit", submit)
    sel = MagicMock()
    monkeypatch.setattr(files_mod, "_sel", lambda: sel)
    monkeypatch.setattr(files_mod, "_file_view_redactor", AsyncMock(return_value=redact))
    return sel


def _request(url: str, /, **query: str):
    req = make_mocked_request("GET", url + "?" + urlencode(query), app=as_owner(web.Application()))
    req["user"] = "local-app"
    req["app"] = ""
    return req


async def _json(handler, url: str, /, **query: str) -> tuple[int, dict]:
    resp = await handler(_request(url, **query))
    return resp.status, json.loads(resp.body)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("handler", "url", "query"),
    [
        (routes.api_file_diff_hunks, "/api/file-diff/hunks", {}),
        (routes.api_file_diff_lines, "/api/file-diff/lines", {"side": "new"}),
    ],
)
async def test_a_page_of_a_redacted_entry_from_other_rules_is_refused_then_recomputed(
    repo, routes_harness, monkeypatch, handler, url, query
):
    f = _secret_file(repo)
    status, old = await _json(routes.api_file_diff_summary, "/api/file-diff/summary", path=str(f))
    assert status == 200 and old["redacted"] is True
    _new_process(monkeypatch)
    routes_harness.reset_mock()

    status, body = await _json(handler, url, diff_id=old["diff_id"], **query)

    assert (status, body["code"]) == (404, "diff_expired")
    (call,) = routes_harness.log_api_access.call_args_list
    assert call.kwargs["outcome"] == "denied"
    assert call.kwargs["resources"] == f"diff_id={old['diff_id']}"
    assert call.kwargs["error"] == "redaction credentials rules changed"
    # The client's recovery asks for the summary again and pages the new entry.
    status, new = await _json(routes.api_file_diff_summary, "/api/file-diff/summary", path=str(f))
    assert status == 200 and new["diff_id"] != old["diff_id"]
    status, page = await _json(handler, url, diff_id=new["diff_id"], **query)
    assert status == 200
    assert SECRET not in json.dumps(page)


@pytest.mark.asyncio
async def test_an_owner_entry_with_no_pass_still_pages_under_new_rules(
    repo, routes_harness, monkeypatch
):
    f = _secret_file(repo)
    monkeypatch.setattr(files_mod, "_file_view_redactor", AsyncMock(return_value=None))
    _, summary = await _json(routes.api_file_diff_summary, "/api/file-diff/summary", path=str(f))
    _new_process(monkeypatch)

    status, _ = await _json(
        routes.api_file_diff_hunks, "/api/file-diff/hunks", diff_id=summary["diff_id"]
    )

    assert status == 200
