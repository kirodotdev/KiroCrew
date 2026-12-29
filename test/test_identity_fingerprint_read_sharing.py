"""How often polled answers read kiro-cli's identity store (``identity_fingerprint``).

Every read writes an ``invoked`` and a terminal SEL audit row. The readiness card
(``GET /api/kiro-prerequisite``) and the credit pill poll every 30 s per open tab,
so reads that land together must share one read, and each read that still happens
keeps both of its rows.

Real kiro-cli identity store in a temporary home; the SEL emitter is wrapped to
count rows, never replaced.
"""

from __future__ import annotations

import asyncio
import os
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from external_logout_detection_helpers import (  # noqa: F401 - autouse fixture
    _private_sel_root_per_test,
    _write_store,
)

from kiro_crew import hooks
from kiro_crew import kiro_prerequisite as kp
from kiro_crew import lts_sign_in as sign_in
from kiro_crew.acp import kas_route
from kiro_crew.testing.wait import await_until, default_timeout

_READ_ID = "kiro_prerequisite.identity_fingerprint"
# Read at import, before any test could replace it.
_real_kiro_cli_signed_out = kas_route.kiro_cli_signed_out


def _count_rows(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    rows: list[str] = []
    real_emit = hooks.emit_internal_read_audit

    def _emit(read_id: str, outcome: str) -> bool:
        if read_id == _READ_ID:
            rows.append(outcome)
        return real_emit(read_id, outcome)

    monkeypatch.setattr(hooks, "emit_internal_read_audit", _emit)
    return rows


def _service(home: Path) -> kp.KiroPrerequisiteService:
    service = kp.KiroPrerequisiteService(
        platform_name=sys.platform, environ={"HOME": str(home)}, home=home
    )
    _write_store(kp.kiro_identity_store_path(sys.platform, home, {}))
    return service


@pytest.mark.asyncio
async def test_concurrent_polls_share_one_store_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(tmp_path)
    rows = _count_rows(monkeypatch)

    answers = await asyncio.gather(*(service.current_identity_fingerprint() for _ in range(3)))

    assert answers[0] and len(set(answers)) == 1
    # One read, with both of its audit rows.
    assert rows == ["invoked", "success"]


@pytest.mark.asyncio
async def test_a_fresh_read_never_joins_one_already_in_flight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A turn gate reads the store itself: a read that began before it may predate a logout."""
    service = _service(tmp_path)
    rows = _count_rows(monkeypatch)
    # An unknown stat: the shared read may not reuse the fresh one's answer, so the
    # count shows only whether the fresh caller joined the shared read.
    monkeypatch.setattr(kp, "_store_stat_key", lambda path: None)

    await asyncio.gather(
        service.current_identity_fingerprint(),
        service.current_identity_fingerprint(allow_cached=False),
        service.current_identity_fingerprint(),
    )

    # The first and third share a read; the fresh caller reads on its own. The two
    # reads run in their own worker threads, so their rows interleave in any order.
    assert sorted(rows) == ["invoked", "invoked", "success", "success"]


def _store(home: Path) -> Path:
    return kp.kiro_identity_store_path(sys.platform, home, {})


def _restamp(path: Path, mtime_ns: int) -> None:
    """Give *path* a write time of its own, as a later write would (D3: set the timestamps)."""
    os.utime(path, ns=(mtime_ns, mtime_ns))


@pytest.mark.asyncio
async def test_an_idle_poll_does_not_reopen_an_unchanged_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(tmp_path)
    rows = _count_rows(monkeypatch)

    first = await service.current_identity_fingerprint()
    service._identity_cache_at = 0.0
    second = await service.current_identity_fingerprint()

    assert first and second == first
    # The second poll reused the store's answer: no read, so no audit rows.
    assert rows == ["invoked", "success"]


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["rewrite", "wal-appears"])
async def test_a_changed_store_is_read_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    service = _service(tmp_path)
    store = _store(tmp_path)
    rows = _count_rows(monkeypatch)

    first = await service.current_identity_fingerprint()
    if change == "rewrite":
        _write_store(store, start_url="https://other.awsapps.com/start")
        # Two seconds, so the stamp also moves on a volume that stores two-second stamps.
        _restamp(store, store.stat().st_mtime_ns + 2_000_000_000)
    else:
        Path(f"{store}-wal").write_bytes(b"")
    service._identity_cache_at = 0.0
    second = await service.current_identity_fingerprint()

    assert rows == ["invoked", "success", "invoked", "success"]
    assert (second != first) is (change == "rewrite")


@pytest.mark.asyncio
async def test_an_unchanged_store_is_read_again_at_the_max_age(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, manual_clock
) -> None:
    from kiro_crew import kiro_prerequisite_identity as identity

    manual_clock.install(monkeypatch, identity)
    service = _service(tmp_path)
    rows = _count_rows(monkeypatch)

    await service.current_identity_fingerprint()
    manual_clock.advance(identity._STORE_READ_MAX_AGE_SECS - 1)
    service._identity_cache_at = 0.0
    await service.current_identity_fingerprint()
    assert rows == ["invoked", "success"]

    manual_clock.advance(1)
    service._identity_cache_at = 0.0
    await service.current_identity_fingerprint()
    assert rows == ["invoked", "success"] * 2


@pytest.mark.asyncio
async def test_a_fresh_read_always_reads_an_unchanged_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The turn gate, a probe, a spawn stamp and the boot seed never take a reused answer."""
    service = _service(tmp_path)
    rows = _count_rows(monkeypatch)

    await service.current_identity_fingerprint()
    await service.current_identity_fingerprint(allow_cached=False)

    assert rows == ["invoked", "success"] * 2


def test_an_answer_that_is_not_definitive_is_never_reused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _store(tmp_path)
    _write_store(store)
    reads: list[Path] = []

    def _unidentified(path: Path, *, definitive: list[bool] | None = None) -> str:
        reads.append(path)
        if definitive is not None:
            definitive.append(False)
        return ""

    monkeypatch.setattr(kp, "identity_fingerprint", _unidentified)
    for _ in range(2):
        definitive: list[bool] = []
        assert kp.store_identity_fingerprint(store, definitive=definitive) == ""
        assert definitive == [False]
    assert len(reads) == 2


def test_the_kas_route_check_reuses_the_services_read_of_an_unchanged_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = _store(tmp_path)
    _write_store(store)
    rows = _count_rows(monkeypatch)
    monkeypatch.delenv("KIRO_API_KEY", raising=False)
    monkeypatch.setattr(kas_route, "kiro_cli_api_key_set", lambda environ: False)

    # The readiness service's cached read, then two route checks on the same store.
    kp.store_identity_fingerprint(store, definitive=[])
    for _ in range(2):
        assert _real_kiro_cli_signed_out(environ={}, home=tmp_path) is False

    assert rows == ["invoked", "success"]


@pytest.mark.asyncio
async def test_a_cancelled_poll_does_not_cancel_the_read_others_share(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(tmp_path)
    loop = asyncio.get_running_loop()
    entered = asyncio.Event()
    release = threading.Event()
    reads: list[Path] = []
    real_read = kp.identity_fingerprint

    def _held_read(path: Path, **kwargs: object) -> str:
        reads.append(path)
        loop.call_soon_threadsafe(entered.set)
        assert release.wait(default_timeout())
        return real_read(path, **kwargs)

    # Through the facade: more than one member of the family binds this name.
    monkeypatch.setattr(kp, "identity_fingerprint", _held_read)
    first = asyncio.create_task(service.current_identity_fingerprint())
    await await_until(entered, what="the shared store read to start")
    first.cancel()
    release.set()

    assert await service.current_identity_fingerprint()
    assert len(reads) == 1
    with pytest.raises(asyncio.CancelledError):
        await first


def test_the_relay_checks_identity_read_is_kept_per_block_when_definitive() -> None:
    answers = iter([("", True), ("", True)])
    calls: list[int] = []

    def _read() -> tuple[str, bool]:
        calls.append(1)
        return next(answers)

    path = Path("/store.sqlite3")
    with sign_in.one_kiro_cli_store_read():
        assert sign_in.kiro_cli_identity_read(path, _read) == ("", True)
        assert sign_in.kiro_cli_identity_read(path, _read) == ("", True)
    assert len(calls) == 1
    # Outside a block every call reads.
    sign_in.kiro_cli_identity_read(path, _read)
    assert len(calls) == 2


def test_an_answer_that_is_not_definitive_is_read_again() -> None:
    calls: list[int] = []

    def _read() -> tuple[str, bool]:
        calls.append(1)
        return ("", False)

    with sign_in.one_kiro_cli_store_read():
        sign_in.kiro_cli_identity_read(Path("/store.sqlite3"), _read)
        sign_in.kiro_cli_identity_read(Path("/store.sqlite3"), _read)
    assert len(calls) == 2


class _FakeRequest:
    """The parts of an aiohttp request the KAS engine status reply reads."""

    def __init__(self) -> None:
        self.app = {"state": SimpleNamespace(owner_id="")}
        self.path = "/api/kas-bundle"
        self._items = {"app": "", "user": "local-app"}

    def __getitem__(self, key):
        return self._items[key]

    def __contains__(self, key):
        return key in self._items

    def get(self, key, default=""):
        return self._items.get(key, default)


@pytest.fixture(name="kiro_cli_only")
def kiro_cli_only_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """A KAS host with only kiro-cli signed in. Returns the identity store's audit rows.

    The real ``kiro_cli_signed_out`` stays in place, so a reply that asked it would
    read the store and write its rows.
    """
    from kiro_crew.config.loader_locations import config_path

    home = tmp_path / "home"
    # The store is read under Path.home(), which is USERPROFILE on Windows, and a
    # redirected data-home variable is a relocated store: point every one at this
    # home's default.
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_DATA_HOME", str(home / ".local" / "share"))
    monkeypatch.setenv("LOCALAPPDATA", str(home / "AppData" / "Local"))
    monkeypatch.setenv("APPDATA", str(home / "AppData" / "Roaming"))
    monkeypatch.delenv("KIRO_API_KEY", raising=False)
    _write_store(kp.kiro_identity_store_path(sys.platform, home, {}))
    config = config_path()
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text('{"agent": {"acp_backend": "kas"}}', encoding="utf-8")
    return _count_rows(monkeypatch)


@pytest.mark.asyncio
async def test_a_kas_engine_reply_never_reads_the_kiro_cli_store(
    kiro_cli_only: list[str],
) -> None:
    """Every KAS spawn runs Kiro Crew's own engine, so the engine status the
    dashboard polls asks nothing about kiro-cli's sign-in and writes no rows."""
    from kiro_crew.dashboard.handlers import kas_bundle as handler

    body = await handler._reply_payload(_FakeRequest())

    assert body["engine_choice"] == "engine"
    assert kiro_cli_only == []
    await handler._reply_payload(_FakeRequest())
    assert kiro_cli_only == []
