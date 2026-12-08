"""``GET /api/sessions/{key}/meta``: the per-key probe a chat link resolves through.

Pinned here:

* a session on disk answers its list row, found by its transcript stem or by the
  slot key a chat link carries, a cron job's tab and a per-run cron tab included;
* a key with no transcript is a 404, never an empty 200 (``GET
  /api/sessions/{key}`` answers ``[]`` for both, which is why a link could not
  use it to tell them apart);
* the probe reads neither the transcript body nor the directory;
* an app caller sees only a transcript it owns, with the same uniform 404 as a
  missing key -- the probe grants nothing ``GET /api/sessions`` does not.

Real auth middleware and real route table, as in ``test_app_route_trust_gate``.
"""

from __future__ import annotations

import asyncio
import contextlib
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from app_token_records import mark_apps_live
from chat_test_helpers import _make_state

from kiro_crew.apps.manifest import AppManifest
from kiro_crew.dashboard import revocation_gen, token_auth
from kiro_crew.dashboard.routes import register_all
from kiro_crew.history import HistoryLockTimeout

_NOT_FOUND = {"error": "not found", "code": "slot_not_found"}
_APP = "meta-app"
_OTHER = "meta-other"


def _manifest(name: str) -> AppManifest:
    return AppManifest.from_dict(
        {
            "name": name,
            "version": "1.0.0",
            "displayName": name,
            "description": "session meta fixture",
            "permissions": {"api": ["/api/sessions", "/api/sessions/*"]},
        }
    )


_MANIFESTS = {_APP: _manifest(_APP), _OTHER: _manifest(_OTHER)}


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setattr("kiro_crew.config.loader.config_dir", lambda: tmp_path)
    monkeypatch.setattr("kiro_crew.dashboard.state.config_dir", lambda: tmp_path)
    monkeypatch.setattr(token_auth, "_get_secret", lambda: b"session-meta-key")
    mark_apps_live(monkeypatch)
    monkeypatch.setattr(token_auth, "_state", token_auth.TokenStateManager())
    monkeypatch.setattr(token_auth, "_app_perms_cache", {})
    # The app tokens here stand for owner-enabled apps (the sealed marker).
    monkeypatch.setattr("kiro_crew.apps.host_exec_grants.host_exec_granted", lambda _n: True)
    monkeypatch.setattr(token_auth, "_revoked_store_singleton", None)
    monkeypatch.setattr(revocation_gen, "_gen", 0)
    monkeypatch.setattr("kiro_crew.apps.manager.get_app_manifest", _MANIFESTS.get)
    monkeypatch.setattr("kiro_crew.apps.permissions.get_app_manifest", _MANIFESTS.get)
    monkeypatch.setattr("kiro_crew.apps.permissions.is_app_enabled", _MANIFESTS.__contains__)
    from kiro_crew.apps.manager import InstalledApp

    monkeypatch.setattr(
        "kiro_crew.apps.permissions._read_installed",
        lambda name, **_kw: InstalledApp(name=name) if name in _MANIFESTS else None,
    )
    st = _make_state(tmp_path)
    st.broadcast_ws = MagicMock()
    st.push_slots_update = MagicMock()
    st.owner_id = ""
    st.crons = None
    return st


@contextlib.asynccontextmanager
async def _serve(state):
    app = web.Application(middlewares=[token_auth.token_auth_middleware()])
    app["state"] = state
    register_all(app)
    async with TestClient(TestServer(app)) as client:
        yield client


def _q(app_name: str = "") -> dict[str, str]:
    return {"token": token_auth.generate_token("local-app", app=app_name)}


def _write_transcript(state, key: str, title: str, app_name: str) -> None:
    log = state.conversation_log
    log.append(key, "user", "hello")
    log.append(key, "assistant", "noted")
    meta = {"title": title}
    if app_name:
        meta["app"] = app_name
    log.update_metadata(key, meta)


async def _transcript(state, key: str, title: str, app_name: str = "") -> None:
    """Seed a transcript the way an async gateway caller must: off the loop.

    ``update_metadata`` ends in ``atomic_write.replace_with_retry``, which makes
    one rename attempt on the event-loop thread by design. A Windows sharing
    violation on the transcript just appended to then fails the setup outright.
    On a worker thread the bounded retry applies.
    """
    await asyncio.to_thread(_write_transcript, state, key, title, app_name)


@pytest.mark.asyncio
@pytest.mark.parametrize("asked", ["chat-7-1784661951", "dashboard_chat-7-1784661951"])
async def test_closed_session_answers_its_row_by_slot_key_or_stem(state, asked):
    await _transcript(state, "dashboard:chat-7-1784661951", "Earlier work")
    async with _serve(state) as client:
        resp = await client.get(f"/api/sessions/{asked}/meta", params=_q())
        assert resp.status == 200
        body = await resp.json()
    assert body == {"key": "dashboard_chat-7-1784661951", "title": "Earlier work"}


_CRON_JOB = "abcdef12"
_CRON_RUN = "0123abcd"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("asked", "stem", "title"),
    [
        (f"cron-{_CRON_JOB}-{_CRON_RUN}", f"cron_{_CRON_JOB}_{_CRON_RUN}", "One run's tab"),
        (f"cron_{_CRON_JOB}_{_CRON_RUN}", f"cron_{_CRON_JOB}_{_CRON_RUN}", "One run's tab"),
        (f"cron-{_CRON_JOB}", f"cron_{_CRON_JOB}", "The job's tab"),
    ],
)
async def test_closed_cron_tab_answers_its_row_by_tab_name_or_stem(state, asked, stem, title):
    # A ``new_chat_per_run`` run's tab is ``cron-<job>-<run>``, linked to
    # ``cron:<job>:<run>``; the job's own tab is ``cron-<job>``.
    await _transcript(state, f"cron:{_CRON_JOB}", "The job's tab")
    await _transcript(state, f"cron:{_CRON_JOB}:{_CRON_RUN}", "One run's tab")
    async with _serve(state) as client:
        resp = await client.get(f"/api/sessions/{asked}/meta", params=_q())
        assert resp.status == 200
        body = await resp.json()
    assert body == {"key": stem, "title": title}


@pytest.mark.asyncio
async def test_a_tab_named_like_a_cron_run_is_not_diverted(state):
    # A client-chosen tab name whose job part is no minted job id names only its
    # own ``dashboard:`` transcript, never a cron session's.
    await _transcript(state, "cron:nightly:run", "Not this one")
    async with _serve(state) as client:
        resp = await client.get("/api/sessions/cron-nightly-run/meta", params=_q())
        assert (resp.status, await resp.json()) == (404, _NOT_FOUND)


@pytest.mark.asyncio
async def test_missing_key_is_404_not_an_empty_answer(state):
    async with _serve(state) as client:
        resp = await client.get("/api/sessions/chat-9-1700000000/meta", params=_q())
        assert (resp.status, await resp.json()) == (404, _NOT_FOUND)


@pytest.mark.asyncio
async def test_probe_reads_no_transcript_body_and_scans_no_directory(state, monkeypatch):
    await _transcript(state, "dashboard:chat-7-1784661951", "Earlier work")
    log = state.conversation_log
    read = MagicMock(side_effect=AssertionError("transcript body read"))
    monkeypatch.setattr(log, "read_messages", read)
    real_list = log.list_sessions
    calls: list[object] = []

    def _list(*, keys=None):
        calls.append(keys)
        assert keys is not None, "full directory scan"
        return real_list(keys=keys)

    monkeypatch.setattr(log, "list_sessions", _list)
    async with _serve(state) as client:
        resp = await client.get("/api/sessions/chat-7-1784661951/meta", params=_q())
        assert resp.status == 200
    read.assert_not_called()
    assert calls == [("dashboard:chat-7-1784661951",)]


@pytest.mark.asyncio
@pytest.mark.parametrize("owner", ["", _OTHER])
async def test_app_cannot_probe_a_transcript_it_does_not_own(state, owner):
    await _transcript(state, "dashboard:chat-7-1784661951", "Not yours", owner)
    async with _serve(state) as client:
        resp = await client.get("/api/sessions/chat-7-1784661951/meta", params=_q(_APP))
        assert (resp.status, await resp.json()) == (404, _NOT_FOUND)


@pytest.mark.asyncio
@pytest.mark.parametrize("owner", ["", _OTHER])
async def test_app_cannot_probe_a_cron_run_transcript_it_does_not_own(state, owner):
    await _transcript(state, f"cron:{_CRON_JOB}:{_CRON_RUN}", "Not yours", owner)
    async with _serve(state) as client:
        resp = await client.get(f"/api/sessions/cron-{_CRON_JOB}-{_CRON_RUN}/meta", params=_q(_APP))
        assert (resp.status, await resp.json()) == (404, _NOT_FOUND)


@pytest.mark.asyncio
async def test_app_probes_its_own_transcript(state):
    await _transcript(state, "dashboard:chat-7-1784661951", "Mine", _APP)
    async with _serve(state) as client:
        resp = await client.get("/api/sessions/chat-7-1784661951/meta", params=_q(_APP))
        assert resp.status == 200
        assert (await resp.json())["title"] == "Mine"


@pytest.mark.asyncio
async def test_app_ownership_is_rechecked_under_the_transcript_lock(state, monkeypatch):
    """A recreate by another owner between the first check and the read is refused."""
    key = "dashboard:chat-7-1784661951"
    await _transcript(state, key, "Mine", _APP)
    log = state.conversation_log
    real_locked = log._locked
    taken_over: list[bool] = []

    @contextlib.contextmanager
    def _locked_after_takeover(k):
        # The transcript changes hands just as the probe takes the lock. The
        # takeover's own write takes the lock too, so it runs on the real one.
        if not taken_over:
            taken_over.append(True)
            monkeypatch.setattr(log, "_locked", real_locked)
            log.update_metadata(key, {"app": _OTHER, "title": "Not yours"})
        with real_locked(k):
            yield

    monkeypatch.setattr(log, "_locked", _locked_after_takeover)
    async with _serve(state) as client:
        resp = await client.get("/api/sessions/chat-7-1784661951/meta", params=_q(_APP))
        assert (resp.status, await resp.json()) == (404, _NOT_FOUND)


@pytest.mark.asyncio
async def test_app_probe_answers_busy_on_a_lock_timeout(state, monkeypatch):
    await _transcript(state, "dashboard:chat-7-1784661951", "Mine", _APP)
    monkeypatch.setattr(
        state.conversation_log, "_locked", MagicMock(side_effect=HistoryLockTimeout("busy"))
    )
    async with _serve(state) as client:
        resp = await client.get("/api/sessions/chat-7-1784661951/meta", params=_q(_APP))
        assert resp.status == 503
        assert (await resp.json())["code"] == "session_busy"
