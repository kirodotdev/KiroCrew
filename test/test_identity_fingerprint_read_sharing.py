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
from kiro_crew import usage_limit_pause
from kiro_crew.acp import kas_route
from kiro_crew.testing.wait import await_until, default_timeout
from kiro_crew.usage_limit_contract import UsageWindowReading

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


def _pin_identity_components(
    monkeypatch: pytest.MonkeyPatch,
    *,
    store: list[str],
    api_key: list[str],
    vault: list[str],
    store_definitive: list[bool] | None = None,
    vault_owns_usage: bool = False,
    engine_kind: list[str] | None = None,
    key_definitive: list[bool] | None = None,
) -> None:
    definitive_store = store_definitive or [True]
    definitive_key = key_definitive or [True]

    def read_store(_path: Path, *, definitive=None, fresh: bool = False) -> str:
        if definitive is not None:
            definitive.append(definitive_store[0])
        return store[0]

    def read_key(_environ, _path: Path, *, definitive=None) -> str:
        if definitive is not None:
            definitive.append(definitive_key[0])
        # read_env_file_credential returns an empty claim with every answer that
        # is not definitive.
        return api_key[0] if definitive_key[0] else ""

    monkeypatch.setattr(kp, "store_identity_fingerprint", read_store)
    monkeypatch.setattr(kp, "_api_key_identity_claim", read_key)
    monkeypatch.setattr(kp, "_crew_vault_fingerprint", lambda: vault[0])
    monkeypatch.setattr(kp, "_crew_vault_holds_no_identity", lambda: not vault[0])
    monkeypatch.setattr(kp, "_store_choice_is_certain", lambda *_args: True)
    monkeypatch.setattr(
        "kiro_crew.dashboard.handlers.sessions_parts.vault_usage._vault_owns_usage_sync",
        lambda: vault_owns_usage,
    )
    from kiro_crew.agent_sdk import engine_sign_in as engine

    selected_kind = engine_kind or [engine.LOGIN]
    monkeypatch.setattr(
        engine,
        "engine_sign_in",
        lambda *, warn=True: SimpleNamespace(kind=selected_kind[0]),
    )


@pytest.mark.asyncio
async def test_proven_sign_out_advances_generation_and_drops_previous_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(tmp_path)
    store, api_key, vault = ["store-a"], [""], [""]
    _pin_identity_components(monkeypatch, store=store, api_key=api_key, vault=vault)
    usage_limit_pause.reset_state()
    try:
        assert await service.current_identity_fingerprint(allow_cached=False)
        generation = service.identity_account_generation
        usage_limit_pause.set_account_generation_reader(lambda: service.identity_account_generation)
        usage_limit_pause.note_usage_windows([UsageWindowReading("weekly", 95.0, 4_102_444_800.0)])
        assert usage_limit_pause.reading_windows()

        store[0] = ""
        assert await service.current_identity_fingerprint(allow_cached=False) == ""
        assert service.identity_account_generation == generation + 1
        assert service._identity_account_fingerprint == ""
        assert usage_limit_pause.reading_windows() == ()

        await service.current_identity_fingerprint(allow_cached=False)
        assert service.identity_account_generation == generation + 1
    finally:
        usage_limit_pause.reset_state()


@pytest.mark.asyncio
async def test_kiro_cli_store_sign_out_ends_pause_with_leftover_vault(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(tmp_path)
    store, api_key, vault = ["store-a"], [""], ["vault-a"]
    _pin_identity_components(
        monkeypatch,
        store=store,
        api_key=api_key,
        vault=vault,
        vault_owns_usage=False,
    )
    usage_limit_pause.reset_state()
    try:
        await service.current_identity_fingerprint(allow_cached=False)
        generation = service.identity_account_generation
        usage_limit_pause.set_account_generation_reader(lambda: service.identity_account_generation)
        usage_limit_pause.note_usage_windows([UsageWindowReading("weekly", 95.0, 4_102_444_800.0)])

        store[0] = ""
        await service.current_identity_fingerprint(allow_cached=False)

        assert service.identity_account_generation == generation + 1
        assert kp._identity_components(service._identity_account_fingerprint) == (
            "",
            "",
            "vault-a",
        )
        assert usage_limit_pause.reading_windows() == ()

        await service.current_identity_fingerprint(allow_cached=False)
        assert service.identity_account_generation == generation + 1
    finally:
        usage_limit_pause.reset_state()


@pytest.mark.asyncio
async def test_owner_sign_out_keeps_other_current_components_and_advances_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(tmp_path)
    store, api_key, vault = ["store-a"], ["key-a"], [""]
    _pin_identity_components(
        monkeypatch,
        store=store,
        api_key=api_key,
        vault=vault,
        vault_owns_usage=False,
    )

    await service.current_identity_fingerprint(allow_cached=False)
    generation = service.identity_account_generation
    store[0], api_key[0] = "store-b", ""
    await service.current_identity_fingerprint(allow_cached=False)

    assert service.identity_account_generation == generation + 1
    assert kp._identity_components(service._identity_account_fingerprint) == (
        "store-b",
        "",
        "",
    )
    await service.current_identity_fingerprint(allow_cached=False)
    assert service.identity_account_generation == generation + 1


@pytest.mark.asyncio
async def test_kas_store_sign_out_does_not_end_vault_pause(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(tmp_path)
    store, api_key, vault = ["store-a"], [""], ["vault-a"]
    _pin_identity_components(
        monkeypatch,
        store=store,
        api_key=api_key,
        vault=vault,
        vault_owns_usage=True,
    )
    usage_limit_pause.reset_state()
    try:
        await service.current_identity_fingerprint(allow_cached=False)
        generation = service.identity_account_generation
        usage_limit_pause.set_account_generation_reader(lambda: service.identity_account_generation)
        usage_limit_pause.note_usage_windows([UsageWindowReading("weekly", 95.0, 4_102_444_800.0)])

        store[0] = ""
        await service.current_identity_fingerprint(allow_cached=False)

        assert service.identity_account_generation == generation
        assert usage_limit_pause.reading_windows()
    finally:
        usage_limit_pause.reset_state()


@pytest.mark.asyncio
async def test_kas_key_first_vault_sign_out_does_not_end_key_pause(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.agent_sdk import engine_sign_in as engine

    service = _service(tmp_path)
    store, api_key, vault = [""], ["key-a"], ["vault-a"]
    engine_kind = [engine.API_KEY]
    _pin_identity_components(
        monkeypatch,
        store=store,
        api_key=api_key,
        vault=vault,
        vault_owns_usage=True,
        engine_kind=engine_kind,
    )
    usage_limit_pause.reset_state()
    try:
        await service.current_identity_fingerprint(allow_cached=False)
        generation = service.identity_account_generation
        usage_limit_pause.set_account_generation_reader(lambda: service.identity_account_generation)
        usage_limit_pause.note_usage_windows([UsageWindowReading("weekly", 95.0, 4_102_444_800.0)])

        vault[0] = ""
        await service.current_identity_fingerprint(allow_cached=False)

        assert service.identity_account_generation == generation
        assert usage_limit_pause.reading_windows()
    finally:
        usage_limit_pause.reset_state()


@pytest.mark.asyncio
async def test_kas_key_first_key_removal_ends_key_pause_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.agent_sdk import engine_sign_in as engine

    service = _service(tmp_path)
    store, api_key, vault = [""], ["key-a"], ["vault-a"]
    engine_kind = [engine.API_KEY]
    _pin_identity_components(
        monkeypatch,
        store=store,
        api_key=api_key,
        vault=vault,
        vault_owns_usage=True,
        engine_kind=engine_kind,
    )
    usage_limit_pause.reset_state()
    try:
        await service.current_identity_fingerprint(allow_cached=False)
        generation = service.identity_account_generation
        usage_limit_pause.set_account_generation_reader(lambda: service.identity_account_generation)
        usage_limit_pause.note_usage_windows([UsageWindowReading("weekly", 95.0, 4_102_444_800.0)])

        api_key[0] = ""
        engine_kind[0] = engine.LOGIN
        await service.current_identity_fingerprint(allow_cached=False)

        assert service.identity_account_generation == generation + 1
        assert kp._identity_components(service._identity_account_fingerprint) == (
            "",
            "",
            "vault-a",
        )
        assert usage_limit_pause.reading_windows() == ()
        await service.current_identity_fingerprint(allow_cached=False)
        assert service.identity_account_generation == generation + 1
    finally:
        usage_limit_pause.reset_state()


@pytest.mark.asyncio
@pytest.mark.parametrize("vault_owns_usage", [False, True], ids=["kiro-cli", "kas"])
async def test_failed_store_read_never_ends_pause(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, vault_owns_usage: bool
) -> None:
    service = _service(tmp_path)
    store, api_key, vault = ["store-a"], [""], ["vault-a"]
    store_definitive = [True]
    _pin_identity_components(
        monkeypatch,
        store=store,
        api_key=api_key,
        vault=vault,
        store_definitive=store_definitive,
        vault_owns_usage=vault_owns_usage,
    )
    usage_limit_pause.reset_state()
    try:
        await service.current_identity_fingerprint(allow_cached=False)
        generation = service.identity_account_generation
        usage_limit_pause.set_account_generation_reader(lambda: service.identity_account_generation)
        usage_limit_pause.note_usage_windows([UsageWindowReading("weekly", 95.0, 4_102_444_800.0)])

        store[0] = ""
        store_definitive[0] = False
        await service.current_identity_fingerprint(allow_cached=False)

        assert service.identity_account_generation == generation
        assert usage_limit_pause.reading_windows()
    finally:
        usage_limit_pause.reset_state()


@pytest.mark.asyncio
@pytest.mark.parametrize("unreadable", ["store", "key"])
@pytest.mark.parametrize(
    "key_left_first", [False, True], ids=["read-then-removal", "removal-then-read"]
)
async def test_kiro_cli_key_removal_ends_pause_after_a_read_that_withheld_the_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    unreadable: str,
    key_left_first: bool,
) -> None:
    service = _service(tmp_path)
    store, api_key, vault = [""], ["key-a"], ["vault-a"]
    store_definitive, key_definitive = [True], [True]
    _pin_identity_components(
        monkeypatch,
        store=store,
        api_key=api_key,
        vault=vault,
        store_definitive=store_definitive,
        key_definitive=key_definitive,
        vault_owns_usage=False,
    )
    usage_limit_pause.reset_state()
    try:
        await service.current_identity_fingerprint(allow_cached=False)
        generation = service.identity_account_generation
        usage_limit_pause.set_account_generation_reader(lambda: service.identity_account_generation)
        usage_limit_pause.note_usage_windows([UsageWindowReading("weekly", 95.0, 4_102_444_800.0)])

        # One read that cannot see the key, just before or just after it leaves .env.
        if key_left_first:
            api_key[0] = ""
        (store_definitive if unreadable == "store" else key_definitive)[0] = False
        await service.current_identity_fingerprint(allow_cached=False)
        assert service.identity_account_generation == generation
        assert usage_limit_pause.reading_windows()

        api_key[0] = ""
        store_definitive[0] = key_definitive[0] = True
        await service.current_identity_fingerprint(allow_cached=False)

        assert service.identity_account_generation == generation + 1
        assert usage_limit_pause.reading_windows() == ()
        await service.current_identity_fingerprint(allow_cached=False)
        assert service.identity_account_generation == generation + 1
    finally:
        usage_limit_pause.reset_state()


@pytest.mark.asyncio
@pytest.mark.parametrize("vault_owns_usage", [False, True], ids=["kiro-cli-owner", "vault-owner"])
async def test_relocated_key_withheld_for_a_new_store_keeps_the_pause(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, vault_owns_usage: bool
) -> None:
    """On a relocated host the key counts only while no store exists anywhere. A store
    that appears withholds the key, which is not a proven removal of it."""
    from kiro_crew.agent_sdk import engine_sign_in as engine

    service = _service(tmp_path)
    store, api_key, vault = [""], ["key-a"], [""]
    _pin_identity_components(
        monkeypatch,
        store=store,
        api_key=api_key,
        vault=vault,
        vault_owns_usage=vault_owns_usage,
        engine_kind=[engine.API_KEY],
    )
    monkeypatch.setattr(kp, "identity_store_is_relocated", lambda *_args: True)
    no_store_anywhere = [True]
    service._relocated_store_probe = SimpleNamespace(absent=lambda *_args: no_store_anywhere[0])
    usage_limit_pause.reset_state()
    try:
        assert "+key:" in await service.current_identity_fingerprint(allow_cached=False)
        generation = service.identity_account_generation
        usage_limit_pause.set_account_generation_reader(lambda: service.identity_account_generation)
        usage_limit_pause.note_usage_windows([UsageWindowReading("weekly", 95.0, 4_102_444_800.0)])

        no_store_anywhere[0] = False
        assert await service.current_identity_fingerprint(allow_cached=False) == ""
        assert service.identity_account_generation == generation
        assert usage_limit_pause.reading_windows()

        no_store_anywhere[0] = True
        api_key[0] = ""
        await service.current_identity_fingerprint(allow_cached=False)
        assert service.identity_account_generation == generation + 1
        assert usage_limit_pause.reading_windows() == ()
    finally:
        usage_limit_pause.reset_state()


@pytest.mark.asyncio
async def test_kiro_cli_store_sign_out_ends_pause_when_env_never_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(tmp_path)
    store, api_key, vault = ["store-a"], [""], ["vault-a"]
    _pin_identity_components(
        monkeypatch,
        store=store,
        api_key=api_key,
        vault=vault,
        key_definitive=[False],
        vault_owns_usage=False,
    )
    usage_limit_pause.reset_state()
    try:
        await service.current_identity_fingerprint(allow_cached=False)
        generation = service.identity_account_generation
        usage_limit_pause.set_account_generation_reader(lambda: service.identity_account_generation)
        usage_limit_pause.note_usage_windows([UsageWindowReading("weekly", 95.0, 4_102_444_800.0)])

        store[0] = ""
        await service.current_identity_fingerprint(allow_cached=False)

        assert service.identity_account_generation == generation + 1
        assert usage_limit_pause.reading_windows() == ()
        await service.current_identity_fingerprint(allow_cached=False)
        assert service.identity_account_generation == generation + 1
    finally:
        usage_limit_pause.reset_state()


@pytest.mark.asyncio
async def test_first_partial_then_complete_same_account_stays_one_generation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(tmp_path)
    store, api_key, vault = ["store-a"], [""], [""]
    _pin_identity_components(monkeypatch, store=store, api_key=api_key, vault=vault)

    await service.current_identity_fingerprint(allow_cached=False)
    generation = service.identity_account_generation
    vault[0] = "vault-a"
    await service.current_identity_fingerprint(allow_cached=False)

    assert service.identity_account_generation == generation
    assert kp._identity_components(service._identity_account_fingerprint) == (
        "store-a",
        "",
        "vault-a",
    )


@pytest.mark.asyncio
async def test_partial_switch_then_complete_new_account_advances_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(tmp_path)
    store, api_key, vault = ["store-a"], [""], ["vault-a"]
    _pin_identity_components(monkeypatch, store=store, api_key=api_key, vault=vault)

    await service.current_identity_fingerprint(allow_cached=False)
    generation = service.identity_account_generation
    store[0], vault[0] = "store-b", ""
    await service.current_identity_fingerprint(allow_cached=False)
    assert service.identity_account_generation == generation + 1
    assert kp._identity_components(service._identity_account_fingerprint) == (
        "store-b",
        "",
        "",
    )

    vault[0] = "vault-b"
    await service.current_identity_fingerprint(allow_cached=False)
    assert service.identity_account_generation == generation + 1
    assert kp._identity_components(service._identity_account_fingerprint) == (
        "store-b",
        "",
        "vault-b",
    )


@pytest.mark.asyncio
async def test_account_generation_ignores_an_absent_then_same_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = _service(tmp_path)
    first = await service.current_identity_fingerprint(allow_cached=False)
    generation = service.identity_account_generation
    assert first and generation == 1

    def absent(_path: Path, *, definitive=None, fresh: bool = False) -> str:
        if definitive is not None:
            definitive.append(False)
        return ""

    with monkeypatch.context() as blip:
        blip.setattr(kp, "store_identity_fingerprint", absent)
        assert await service.current_identity_fingerprint(allow_cached=False) == ""
    assert service.identity_account_generation == generation

    assert await service.current_identity_fingerprint(allow_cached=False) == first
    assert service.identity_account_generation == generation


@pytest.mark.asyncio
async def test_account_generation_changes_only_for_another_identity(tmp_path: Path) -> None:
    service = _service(tmp_path)
    store = _store(tmp_path)

    first = await service.current_identity_fingerprint(allow_cached=False)
    generation = service.identity_account_generation
    assert first and generation == 1

    assert await service.current_identity_fingerprint(allow_cached=False) == first
    assert service.identity_account_generation == generation

    _write_store(store, start_url="https://other.awsapps.com/start")
    _restamp(store, store.stat().st_mtime_ns + 2_000_000_000)
    assert await service.current_identity_fingerprint(allow_cached=False) != first
    assert service.identity_account_generation == generation + 1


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
