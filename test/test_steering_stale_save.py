"""A steering PUT on a stale ``base_hash`` answers 409; a current or absent one writes."""

from __future__ import annotations

import asyncio
import hashlib
import threading
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from kiro_crew.dashboard.handlers import steering
from kiro_crew.testing.links import make_dir_link

pytestmark = pytest.mark.asyncio

_OWNER = "U0OWNER0000"
_TEXT = "# Style\n\n- No emoji.\n"
_STEER = Path(".kiro", "steering")


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    (home / _STEER).mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("KIROCREW_HOME", raising=False)
    monkeypatch.setattr(Path, "home", lambda: home)
    return home


@web.middleware
async def _owner(request: web.Request, handler: Any) -> web.StreamResponse:
    request["user"] = _OWNER
    request["app"] = ""
    return await handler(request)


def _client(project: Path | None = None) -> TestClient:
    slot = MagicMock(project=str(project) if project else "", is_restricted=False)
    app = web.Application(middlewares=[_owner])
    app["state"] = MagicMock(_slots={"default": slot}, _restricted_keys=set(), owner_id=_OWNER)
    app.router.add_get("/api/steering/{key:.+}", steering.api_steering_detail)
    app.router.add_put("/api/steering/{key:.+}", steering.api_steering_detail)
    return TestClient(TestServer(app))


async def _base(client: TestClient, key: str, headers: dict | None = None) -> str:
    resp = await client.get(f"/api/steering/{key}", headers=headers)
    assert resp.status == 200
    return (await resp.json())["hash"]


async def _put(client: TestClient, key: str, content: str, base: Any, headers: dict | None = None):
    body = {"content": content} | ({} if base is ... else {"base_hash": base})
    resp = await client.put(f"/api/steering/{key}", json=body, headers=headers)
    return resp.status, await resp.json()


def _seed(root: Path, rel: str, data: bytes = _TEXT.encode()) -> Path:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


@pytest.mark.parametrize("other", ["agent", "tab"])
async def test_a_change_made_after_the_read_is_kept(home, other):
    path, newer = _seed(home / _STEER, "style.md"), _TEXT + "- Newer rule.\n"
    async with _client() as a, _client() as b:
        base = await _base(a, "user/style.md")
        if other == "agent":
            path.write_bytes(newer.encode())
        else:
            fresh = await _base(b, "user/style.md")
            assert (await _put(b, "user/style.md", newer, fresh))[0] == 200
        status, body = await _put(a, "user/style.md", "# A\n", base)
    assert (status, body["code"]) == (409, "content_conflict")
    assert path.read_bytes() == newer.encode()


async def test_a_current_base_writes_under_the_lock_and_answers_the_next_base(home, monkeypatch):
    path, held, real = _seed(home / _STEER, "style.md"), [], steering._base_refusal
    lock = steering._STEERING_WRITE_LOCK
    monkeypatch.setattr(
        steering, "_base_refusal", lambda *a: held.append(lock.locked()) or real(*a)
    )
    async with _client() as tab:
        base = await _base(tab, "user/style.md")
        status, body = await _put(tab, "user/style.md", "# New\n", base)
        assert status == 200 and body["hash"] == await _base(tab, "user/style.md")
        assert (await _put(tab, "user/style.md", "# Newer\n", body["hash"]))[0] == 200
        assert (await _put(tab, "user/style.md", "# No base\n", ...))[0] == 200
    assert path.read_bytes() == b"# No base\n" and held == [True, True]


@pytest.mark.parametrize("bad", ["abc", 7, "G" * 64, None])
async def test_a_malformed_base_is_refused_and_writes_nothing(home, bad):
    path = _seed(home / _STEER, "style.md")
    async with _client() as tab:
        status, body = await _put(tab, "user/style.md", "# New\n", bad)
    assert (status, body["code"]) == (400, "base_hash_required")
    assert path.read_bytes() == _TEXT.encode()


@pytest.mark.parametrize("gone", [False, True])  # changed: 409; deleted: 404, not recreated
async def test_a_project_file_changed_or_deleted_since_the_read_is_not_written(
    home, tmp_path, gone
):
    project = tmp_path / "proj"
    path = _seed(project / _STEER, "api.md")
    headers = {steering.STEERING_PROJECT_HEADER: steering._project_key(project)}
    async with _client(project) as tab:
        base = await _base(tab, "workspace/api.md", headers)
        path.unlink() if gone else path.write_bytes(b"# Agent\n")
        status, _ = await _put(tab, "workspace/api.md", "# A\n", base, headers)
    want = (404, False) if gone else (409, b"# Agent\n")
    assert (status, path.exists() and path.read_bytes()) == want


@pytest.mark.parametrize(
    "stored, content",
    [
        (b"\xef\xbb\xbf# Win\r\n\r\n- Rule.\r\n", "# Win\r\n- Two.\r\n"),  # CRLF file with a BOM
        (_TEXT.encode(), "\ufeff# B\n"),  # a save that starts with a BOM
        (_TEXT.encode(), "\ufeff\ufeff# B\n"),  # and one that starts with two
    ],
)
async def test_crlf_and_byte_order_marks_save_from_their_own_base(home, stored, content):
    path = _seed(home / _STEER, "win.md", stored)
    async with _client() as tab:
        status, body = await _put(tab, "user/win.md", content, await _base(tab, "user/win.md"))
        assert status == 200 and path.read_bytes() == content.encode()
        assert body["hash"] == await _base(tab, "user/win.md")
        assert (await _put(tab, "user/win.md", "# C\n", body["hash"]))[0] == 200


async def test_a_based_save_of_a_file_the_read_refuses_writes_nothing(home, tmp_path):
    project = tmp_path / "proj"
    outside = _seed(project, "docs/notes.md")
    (project / _STEER).mkdir(parents=True)
    make_dir_link(project / _STEER / "linked", project / "docs")
    headers = {steering.STEERING_PROJECT_HEADER: steering._project_key(project)}
    base = hashlib.sha256(_TEXT.encode()).hexdigest()
    async with _client(project) as tab:
        read = await tab.get("/api/steering/workspace/linked/notes.md", headers=headers)
        status, _ = await _put(tab, "workspace/linked/notes.md", "# A\n", base, headers)
    assert (read.status, status) == (404, 404) and outside.read_bytes() == _TEXT.encode()


async def test_a_folder_swapped_in_after_the_pin_does_not_take_the_stale_save(home, monkeypatch):
    _seed(home / _STEER, "nested/style.md")
    real = steering.safe_read_file_bytes_nolink

    def swap_then_read(*a: Any, **kw: Any) -> bytes | None:  # an agent moves the folder away
        (home / _STEER / "nested").rename(home / _STEER / "moved")  # rename-ok: the test swap
        _seed(home / _STEER, "moved/style.md", b"# Agent\n")
        _seed(home / _STEER, "nested/style.md")  # and puts the old text back by name
        return real(*a, **kw)

    async with _client() as tab:
        base = await _base(tab, "user/nested/style.md")
        monkeypatch.setattr(steering, "safe_read_file_bytes_nolink", swap_then_read)
        await _put(tab, "user/nested/style.md", "# Stale\n", base)
    assert (home / _STEER / "moved" / "style.md").read_bytes() == b"# Agent\n"


async def test_a_save_reads_the_steering_roots_off_the_event_loop(home, monkeypatch):
    _seed(home / _STEER, "style.md")
    on_loop, real = [], steering.steering_roots

    def roots(*a: Any) -> Any:
        try:
            asyncio.get_running_loop()
            on_loop.append(True)
        except RuntimeError:
            on_loop.append(False)
        return real(*a)

    async with _client() as tab:
        base = await _base(tab, "user/style.md")
        monkeypatch.setattr(steering, "steering_roots", roots)
        assert (await _put(tab, "user/style.md", "# New\n", base))[0] == 200
        assert (await _put(tab, "user/style.md", "# No base\n", ...))[0] == 200
    assert on_loop and not any(on_loop)


async def test_an_edit_that_decodes_to_the_same_text_is_still_a_change(home):
    # Windows-1252 bytes: an editor turns "café" into "cafè", and both decode to "caf\ufffd".
    path = _seed(home / _STEER, "legacy.md", b"caf\xe9\n")
    async with _client() as tab:
        base = await _base(tab, "user/legacy.md")
        path.write_bytes(b"caf\xe8\n")
        assert await _base(tab, "user/legacy.md") != base
        status, body = await _put(tab, "user/legacy.md", "# Mine\n", base)
    assert (status, body["code"]) == (409, "content_conflict")
    assert path.read_bytes() == b"caf\xe8\n"


@pytest.mark.parametrize("stage", ["atomic_write", "_resolve_blocking"])
async def test_stalled_saves_run_off_the_discovery_pool_and_hold_no_read(home, monkeypatch, stage):
    _seed(home / _STEER, "style.md")
    _seed(home / _STEER, "other.md")
    loop = asyncio.get_running_loop()
    entered: asyncio.Future[None] = loop.create_future()
    release, ran_on, real = threading.Event(), [], getattr(steering, stage)

    def stalled(*a: Any, **kw: Any) -> Any:  # a save on a mount that stopped answering
        if not str(a[0]).endswith("style.md"):  # only this test's saves stall
            return real(*a, **kw)
        ran_on.append(threading.current_thread().name)
        loop.call_soon_threadsafe(lambda: entered.done() or entered.set_result(None))
        if not release.wait(30):
            raise TimeoutError("the test never released the stalled save")
        return real(*a, **kw)

    monkeypatch.setattr(steering, stage, stalled)
    async with _client() as tab:
        # More saves than the discovery pool has workers.
        saves = [
            asyncio.ensure_future(_put(tab, "user/style.md", f"# {n}\n", ...)) for n in range(5)
        ]
        try:
            await asyncio.wait_for(entered, 30)
            read = await asyncio.wait_for(tab.get("/api/steering/user/other.md"), 30)
            assert read.status == 200
        finally:
            release.set()
            await asyncio.wait_for(asyncio.gather(*saves), 30)
    assert len(ran_on) == 5 and all(n.startswith("mc-steering-write") for n in ran_on)


async def test_a_based_save_of_a_file_grown_past_the_cap_gets_the_reads_refusal(home):
    path = _seed(home / _STEER, "style.md")
    grown = b"- Rule.\n" * (steering.STEERING_FILE_MAX_BYTES // 8 + 1)
    async with _client() as tab:
        base = await _base(tab, "user/style.md")
        path.write_bytes(grown)
        read = await tab.get("/api/steering/user/style.md")
        status, body = await _put(tab, "user/style.md", "# Mine\n", base)
        refusal = await read.json()
    assert (read.status, status) == (413, 413) and body == refusal
    assert body["code"] == "file_too_large" and path.read_bytes() == grown


async def test_two_first_saves_build_one_write_pool_off_the_event_loop(home, monkeypatch):
    _seed(home / _STEER, "a.md")
    _seed(home / _STEER, "b.md")
    monkeypatch.setattr(steering, "_write_pool", None)
    real, built_on = steering.EnqueueOnlyThreadPoolExecutor, []

    def build(*a: Any, **kw: Any) -> Any:  # the constructor starts the pool's threads
        built_on.append(threading.current_thread())
        return real(*a, **kw)

    monkeypatch.setattr(steering, "EnqueueOnlyThreadPoolExecutor", build)
    try:
        async with _client() as tab:
            saves = [_put(tab, f"user/{n}.md", "# New\n", ...) for n in ("a", "b")]
            assert [s for s, _ in await asyncio.wait_for(asyncio.gather(*saves), 30)] == [200, 200]
    finally:
        if steering._write_pool is not None:
            steering._write_pool.shutdown(wait=False)
    assert len(built_on) == 1 and built_on[0] is not threading.current_thread()
