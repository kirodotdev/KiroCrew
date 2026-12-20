"""Memory cloud sync: when a round runs, what it covers, and what it leaves on record.

``memory_cloud_sync.service.gateway_visit`` is called from the gateway's memory repair
loop every visit. It has no switch of its own: a round runs when one is due and Crew
holds a Kiro sign-in, covers the stores that are one person's own memory, keeps the
instance's identity and its state for the account they were made with, and must not
keep calling a service that said to stop.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from member_memory_helpers import forget_declared_stores, write_member_home
from memory_cloud_sync_helpers import FakeBff, bff_error, fake_login

from kiro_crew.memory_cloud_sync import cloud, instance, records, service
from kiro_crew.memory_cloud_sync import state as sync_state
from kiro_crew.memory_cloud_sync.cloud import CloudError
from kiro_crew.memory_cloud_sync.engine import PassResult
from kiro_crew.testing.clock import ManualClock


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    write_member_home(tmp_path, "alice", "bob")
    forget_declared_stores(monkeypatch)
    return tmp_path


class Rounds:
    """Stands in for the pass and the instance record; records what was asked for."""

    def __init__(self, monkeypatch) -> None:
        self.passes: list[tuple[str, str]] = []
        self.bff = FakeBff()
        fake_login(monkeypatch, self.bff)
        self.fail: Exception | None = None
        self.result = PassResult(pushed=2)
        self.sign_in: str | None = "gen-1"
        monkeypatch.setattr(service, "_sign_in", lambda: self.sign_in)
        monkeypatch.setattr(service, "_shared_crew", lambda: False)
        monkeypatch.setattr(service, "targets", lambda: [])
        monkeypatch.setattr(service, "sync_instance", self._sync)

    async def _sync(self, local, memory, state) -> PassResult:
        self.passes.append(
            (memory.namespace.removeprefix(records.INSTANCE_NAMESPACE_PREFIX), state.sign_in)
        )
        if self.fail is not None:
            raise self.fail
        return self.result

    @property
    def records(self) -> list[str]:
        return [rid for op, rid in self.bff.calls if op == "PutMemory"]


@pytest.fixture
def rounds(home, monkeypatch) -> Rounds:
    return Rounds(monkeypatch)


ORCHESTRATOR = SimpleNamespace(_auto_migrate_task=None)


def _visit() -> bool:
    return asyncio.run(service.gateway_visit(ORCHESTRATOR))


def test_a_round_runs_with_no_switch_once_crew_is_signed_in(rounds, home) -> None:
    from kiro_crew.config.loader import KiroCrewConfig

    assert not hasattr(KiroCrewConfig.load().memory, "cloud_sync")
    assert _visit() is True

    status = service.read_status()
    ((instance_id, sign_in),) = rounds.passes
    assert sign_in == "gen-1" and records.is_instance_id(instance_id)
    assert status["instance"]["id"] == instance_id and status["pass"]["pushed"] == 2
    assert status["stopped"] == "" and rounds.records == [instance_id]


def test_the_instance_id_is_minted_once_and_kept(home) -> None:
    directory = home / "memory_cloud_sync"

    first = instance.load_or_create(directory, credential_pin="a" * 64, sign_in="gen-1")
    again = instance.load_or_create(directory, credential_pin="a" * 64, sign_in="gen-1")

    assert first == again and records.is_instance_id(first.id) and first.name
    assert (directory / instance.INSTANCE_FILE).stat().st_mode & 0o077 == 0


@pytest.mark.parametrize("body", ["not json", "[]", '{"id": "short"}'])
def test_a_damaged_instance_record_is_refused_never_replaced_by_a_new_id(home, body) -> None:
    directory = home / "memory_cloud_sync"
    directory.mkdir()
    (directory / instance.INSTANCE_FILE).write_text(body)

    # A second id would start a second copy of this instance's memory in the account.
    with pytest.raises(ValueError):
        instance.load_or_create(directory, credential_pin="a" * 64, sign_in="gen-1")
    assert (directory / instance.INSTANCE_FILE).read_text() == body


def test_a_round_covers_the_global_store_and_each_crewmates_store(home) -> None:
    assert service.targets() == [
        ("", "", "global"),
        ("member-alice", "alice", "member:alice"),
        ("member-bob", "bob", "member:bob"),
    ]


def test_a_store_a_memory_provider_replaces_is_left_out(home, monkeypatch) -> None:
    from kiro_crew.memory_provider import resolver

    monkeypatch.setattr(
        resolver, "builtin_background_allowed", lambda store=None, config=None: store is not None
    )

    assert [label for _s, _m, label in service.targets()] == ["member:alice", "member:bob"]


def test_a_round_is_not_run_again_until_it_is_due(rounds, monkeypatch) -> None:
    assert _visit() is True
    rounds.passes.clear()

    assert _visit() is False and rounds.passes == []

    status = service.read_status()
    ManualClock(status["next_round_at"] + 1).install(monkeypatch, service)
    assert _visit() is True and len(rounds.passes) == 1
    assert status["next_round_at"] - status["finished_at"] == service.ROUND_INTERVAL_SECS


def test_the_instance_record_is_written_when_something_changed_or_a_day_passed(
    rounds, monkeypatch
) -> None:
    asyncio.run(service.run_round())
    rounds.result = PassResult()

    asyncio.run(service.run_round())
    assert len(rounds.records) == 1, "nothing changed: the record is not written again"

    rounds.result = PassResult(pushed_removed=1)
    asyncio.run(service.run_round())
    assert len(rounds.records) == 2

    rounds.result = PassResult()
    written = service.read_status()["instance_record_at"]
    ManualClock(written + service.INSTANCE_RECORD_SECS + 1).install(monkeypatch, service)
    asyncio.run(service.run_round())
    assert len(rounds.records) == 3


def test_a_shared_crew_syncs_nothing(rounds, monkeypatch) -> None:
    monkeypatch.setattr(service, "_shared_crew", lambda: True)

    assert _visit() is False and rounds.passes == []


def test_nothing_runs_while_the_boot_migration_still_owns_the_stores(rounds) -> None:
    busy = SimpleNamespace(_auto_migrate_task=SimpleNamespace(done=lambda: False))

    assert asyncio.run(service.gateway_visit(busy)) is False and rounds.passes == []


def test_without_a_sign_in_nothing_is_read_or_sent_and_the_wait_ends_at_a_sign_in(
    rounds, home
) -> None:
    rounds.sign_in = None

    assert _visit() is True
    status = service.read_status()
    assert status["stopped"] == "sign_in" and rounds.passes == [] and "instance" not in status
    assert not (home / "memory_cloud_sync" / instance.INSTANCE_FILE).exists()
    assert status["next_round_at"] - status["finished_at"] == service.REFUSED_RETRY_SECS
    assert _visit() is False, "still signed out: the wait stands"

    rounds.sign_in = "gen-2"
    assert _visit() is True and len(rounds.passes) == 1


@pytest.mark.parametrize(
    ("kind", "wait"),
    [
        ("disabled", service.REFUSED_RETRY_SECS),
        ("forbidden", service.REFUSED_RETRY_SECS),
        ("throttled", service.RETRY_SECS),
        ("unavailable", service.RETRY_SECS),
    ],
)
def test_an_answer_to_stop_ends_the_round_and_delays_the_next(rounds, kind, wait) -> None:
    rounds.fail = CloudError("PutMemory", kind)

    _visit()

    status = service.read_status()
    assert (
        status["stopped"] == kind
        and status["error"] == kind
        and rounds.records == [status["instance"]["id"]]
    )
    assert status["next_round_at"] - status["finished_at"] == wait
    assert _visit() is False


def test_memory_that_cannot_be_read_is_reported_and_tried_again_next_round(rounds) -> None:
    rounds.fail = ValueError("the sync state is not JSON")

    _visit()

    status = service.read_status()
    assert status["error"] == "local:ValueError" and status["stopped"] == ""
    assert status["next_round_at"] - status["finished_at"] == service.ROUND_INTERVAL_SECS


# ── the state belongs to one account ─────────────────────────────────────────────


@pytest.fixture
def account(home, monkeypatch):
    """The real ``_sync`` over an instance with no stores, against a fake account."""
    bff = FakeBff()
    session = fake_login(monkeypatch, bff)
    monkeypatch.setattr(service, "targets", lambda: [])
    monkeypatch.setattr(service, "_sign_in", lambda: "gen-1")
    first = asyncio.run(service.run_round())
    assert "error" not in first, first
    iid = first["instance"]["id"]
    path = home / "memory_cloud_sync" / f"{records.namespace_for_instance(iid)}.json"
    state = sync_state.load(path)
    state.cursor = "v4"
    state.put(sync_state.Row("r-dead", sync_state.DEAD, "global|fact:a", 0))
    state.save()
    bff.calls.clear()
    return SimpleNamespace(bff=bff, session=session, iid=iid, path=path)


@pytest.mark.parametrize("generation", ["gen-1", "gen-2"])
def test_refreshed_credential_of_verified_owner_keeps_checkpoint(
    account, monkeypatch, generation
) -> None:
    fake_login(monkeypatch, account.bff, pin="b" * 64)
    monkeypatch.setattr(service, "_sign_in", lambda: generation)
    account.bff.pruned.add("v4")
    status = asyncio.run(service.run_round())
    assert "error" not in status, status
    assert account.bff.calls[0] == ("GetMemory", account.iid)
    kept = sync_state.load(account.path)
    assert kept.sign_in == generation and kept.get("r-dead").status == sync_state.DEAD


@pytest.mark.parametrize("generation", ["gen-1", "gen-2"])
def test_a_restarted_gateway_never_rebinds_even_to_a_copied_registry(
    account, monkeypatch, generation
) -> None:
    other = FakeBff(owner_binding="2" * 64)
    other.records = account.bff.records.copy()
    fake_login(monkeypatch, other, pin="b" * 64)
    monkeypatch.setattr(service, "_sign_in", lambda: generation)
    before = account.path.read_bytes()
    status = asyncio.run(service.run_round())
    assert status["stopped"] == cloud.KIND_ACCOUNT_UNVERIFIED
    assert other.calls == [("GetMemory", account.iid)] and account.path.read_bytes() == before


@pytest.mark.parametrize(
    "bad_registry", ["missing", "retired", "wrong_kind", "wrong_namespace", "no_proof", "bad_proof"]
)
def test_a_missing_or_malformed_registration_after_login_blocks_the_round(
    account, monkeypatch, bad_registry
) -> None:
    monkeypatch.setattr(service, "_sign_in", lambda: "gen-2")
    registry = account.bff.records[records.INSTANCES_NAMESPACE]
    if bad_registry == "missing":
        registry.clear()
    elif bad_registry in ("no_proof", "bad_proof"):
        account.bff.owner_binding = None if bad_registry == "no_proof" else "1" * 64 + "\n"
    elif bad_registry == "retired":
        registry[account.iid]["retired"] = True
    else:
        key = records.META_KIND if bad_registry == "wrong_kind" else "crew.namespace"
        registry[account.iid]["entry"]["metadata"][key] = "other"
    before = account.path.read_bytes()
    status = asyncio.run(service.run_round())
    assert status["stopped"] == cloud.KIND_ACCOUNT_UNVERIFIED
    assert account.bff.calls == [("GetMemory", account.iid)]
    assert account.path.read_bytes() == before


def test_each_round_verifies_its_captured_login_before_touching_items(account) -> None:
    account.bff.pruned.add("v4")
    status = asyncio.run(service.run_round())
    assert "error" not in status, status
    assert account.bff.calls[0] == ("GetMemory", account.iid)
    assert sync_state.load(account.path).get("r-dead") is not None


def test_first_registration_precedes_even_the_first_item_write(home, monkeypatch) -> None:
    bff = FakeBff()
    fake_login(monkeypatch, bff)
    monkeypatch.setattr(service, "_sign_in", lambda: "gen-1")
    monkeypatch.setattr(service, "targets", lambda: [])

    async def send_item(local, memory, state):
        saved = json.loads((service._dir() / instance.INSTANCE_FILE).read_text())
        assert saved["owner_binding"] == bff.owner_binding and "credential_pin" not in saved
        await memory.put(
            {"namespace": memory.namespace, "clientToken": "r", "content": "private A"}
        )
        return PassResult(pushed=1)

    monkeypatch.setattr(service, "sync_instance", send_item)
    first = asyncio.run(service.run_round())
    assert "error" not in first, first
    iid = first["instance"]["id"]
    assert bff.calls == [("PutMemory", iid), ("GetMemory", iid), ("PutMemory", "r")]


def test_registration_failure_never_sends_items_and_a_restart_cannot_rebind(
    rounds, monkeypatch
) -> None:
    rounds.bff.fail_next["PutMemory"] = bff_error(503, "ServiceUnavailableException")
    first = asyncio.run(service.run_round())
    assert first["stopped"] == cloud.KIND_UNAVAILABLE and not rounds.passes
    assert rounds.bff.calls == [("PutMemory", first["instance"]["id"])]
    other = FakeBff()
    fake_login(monkeypatch, other, pin="b" * 64)
    assert asyncio.run(service.run_round())["stopped"] == cloud.KIND_ACCOUNT_UNVERIFIED
    assert not other.calls and not rounds.passes
    fake_login(monkeypatch, rounds.bff)
    resumed = asyncio.run(service.run_round())
    assert "error" not in resumed and len(rounds.passes) == 1


def test_old_exact_pin_home_can_adopt_proof_only_under_original_credential(
    account, monkeypatch
) -> None:
    path = service._dir() / instance.INSTANCE_FILE
    old = json.loads(path.read_text())
    del old["owner_binding"]
    old.update(first_sign_in="gen-1", credential_pin="a" * 64)
    path.write_text(json.dumps(old))
    fake_login(monkeypatch, account.bff, pin="b" * 64)
    assert asyncio.run(service.run_round())["stopped"] == cloud.KIND_ACCOUNT_UNVERIFIED
    assert not account.bff.calls and json.loads(path.read_text()) == old
    fake_login(monkeypatch, account.bff)
    assert "error" not in asyncio.run(service.run_round())
    assert account.bff.calls[0] == ("GetMemory", account.iid)
    assert json.loads(path.read_text())["owner_binding"] == account.bff.owner_binding


def test_heartbeat_never_recreates_a_registration_removed_since_verification(
    account, monkeypatch
) -> None:
    async def remove_after_check(local, memory, state):
        account.bff.records[records.INSTANCES_NAMESPACE].pop(account.iid)
        return PassResult(pushed=1)

    monkeypatch.setattr(service, "_sign_in", lambda: "gen-2")
    monkeypatch.setattr(service, "sync_instance", remove_after_check)
    assert asyncio.run(service.run_round())["error"] == cloud.KIND_CONFLICT
    assert not account.bff.live(records.INSTANCES_NAMESPACE)
    account.bff.calls.clear()
    assert asyncio.run(service.run_round())["stopped"] == cloud.KIND_ACCOUNT_UNVERIFIED
    assert account.bff.calls == [("GetMemory", account.iid)]


def test_legacy_home_without_credential_proof_does_not_register(rounds, home) -> None:
    directory = home / "memory_cloud_sync"
    directory.mkdir()
    body = json.dumps({"id": "f" * 32, "name": "old", "created_at": 1})
    path = directory / instance.INSTANCE_FILE
    path.write_text(body)
    assert asyncio.run(service.run_round())["stopped"] == cloud.KIND_ACCOUNT_UNVERIFIED
    assert not rounds.bff.calls and path.read_text() == body


def test_missing_instance_file_after_binding_never_mints_another(rounds, home, monkeypatch) -> None:
    asyncio.run(service.run_round())
    (home / "memory_cloud_sync" / instance.INSTANCE_FILE).unlink()
    other = FakeBff()
    fake_login(monkeypatch, other, pin="b" * 64)
    assert asyncio.run(service.run_round())["stopped"] == cloud.KIND_ACCOUNT_UNVERIFIED
    assert not other.calls


@pytest.mark.parametrize("proof", [None, "", "A" * 64, "1" * 63])
def test_unsupported_registry_never_releases_items_or_rewrites_on_relogin(rounds, proof) -> None:
    rounds.bff.owner_binding = proof
    first = asyncio.run(service.run_round())
    iid = first["instance"]["id"]
    assert first["stopped"] == cloud.KIND_ACCOUNT_UNVERIFIED
    assert rounds.bff.calls == [("PutMemory", iid), ("GetMemory", iid)] and not rounds.passes

    rounds.bff.calls.clear()
    rounds.sign_in = "gen-2"
    assert asyncio.run(service.run_round())["stopped"] == cloud.KIND_ACCOUNT_UNVERIFIED
    assert rounds.bff.calls == [("GetMemory", iid)] and not rounds.passes


def test_failed_local_proof_save_stops_before_item_exchange(rounds, monkeypatch) -> None:
    save = instance._save

    def fail_on_proof(directory, identity):
        if identity.owner_binding is not None:
            raise OSError("sync directory unavailable")
        return save(directory, identity)

    monkeypatch.setattr(instance, "_save", fail_on_proof)
    first = asyncio.run(service.run_round())
    iid = first["instance"]["id"]
    assert first["error"] == "local:OSError" and not rounds.passes
    assert rounds.bff.calls == [("PutMemory", iid), ("GetMemory", iid)]


@pytest.fixture
def restored(account, home, monkeypatch):
    # Installer contract: this is the staged *sync directory*, never the source home.
    directory = home / "staging" / "memory_cloud_sync"
    identity = instance.create_restored(directory, account.iid, account.bff.owner_binding)
    assert records.is_instance_id(identity.id) and identity.id != account.iid
    assert identity.source_id == account.iid and not account.bff.calls
    assert (directory / instance.INSTANCE_FILE).stat().st_mode & 0o077 == 0
    monkeypatch.setattr(service, "_dir", lambda: directory)

    async def send_item(local, memory, state):
        saved = json.loads((directory / instance.INSTANCE_FILE).read_text())
        assert saved["owner_binding"] == account.bff.owner_binding and "source_id" not in saved
        await memory.put(
            {"namespace": memory.namespace, "clientToken": "r", "content": "restored fact"}
        )
        return PassResult(pushed=1)

    monkeypatch.setattr(service, "sync_instance", send_item)
    return identity


def test_restored_home_checks_source_before_registering_then_uses_only_its_own_id(
    account, restored, monkeypatch
) -> None:
    fake_login(monkeypatch, account.bff, pin="c" * 64)
    monkeypatch.setattr(service, "_sign_in", lambda: "gen-new-home")
    result = asyncio.run(service.run_round())
    assert "error" not in result, result
    assert account.bff.calls == [
        ("GetMemory", account.iid),
        ("PutMemory", restored.id),
        ("GetMemory", restored.id),
        ("PutMemory", "r"),
    ]
    account.bff.calls.clear()
    account.bff.records[records.INSTANCES_NAMESPACE].pop(account.iid)
    assert "error" not in asyncio.run(service.run_round())
    assert account.bff.calls[0] == ("GetMemory", restored.id)
    assert ("GetMemory", account.iid) not in account.bff.calls


@pytest.mark.parametrize(
    "refusal", ["different_owner", "unsupported", "missing_source", "forbidden"]
)
def test_restored_home_cannot_even_register_until_source_owner_is_verified(
    account, restored, monkeypatch, refusal
) -> None:
    other = FakeBff(owner_binding=None if refusal == "unsupported" else "2" * 64)
    if refusal != "missing_source":
        other.records = account.bff.records.copy()
    if refusal == "forbidden":
        other.fail_next["GetMemory"] = bff_error(403, "ForbiddenException")
    fake_login(monkeypatch, other, pin="b" * 64)
    path = service._dir() / instance.INSTANCE_FILE
    before = path.read_bytes()
    result = asyncio.run(service.run_round())
    assert result["stopped"] == (
        cloud.KIND_FORBIDDEN if refusal == "forbidden" else cloud.KIND_ACCOUNT_UNVERIFIED
    )
    assert path.read_bytes() == before and other.calls == [("GetMemory", account.iid)]
    assert not (service._dir() / f"{records.namespace_for_instance(restored.id)}.json").exists()


def test_restored_home_compares_destination_proof_before_releasing_items(account, restored) -> None:
    original = account.session.call

    async def inconsistent(operation, payload):
        answer = await original(operation, payload)
        if operation == "GetMemory" and payload["memoryId"] == restored.id:
            answer["memory"]["metadata"][records.META_OWNER_BINDING] = "2" * 64
        return answer

    account.session.call = inconsistent
    status = asyncio.run(service.run_round())
    assert status["stopped"] == cloud.KIND_ACCOUNT_UNVERIFIED
    assert account.bff.calls == [
        ("GetMemory", account.iid),
        ("PutMemory", restored.id),
        ("GetMemory", restored.id),
    ]
    assert (
        json.loads((service._dir() / instance.INSTANCE_FILE).read_text())["source_id"]
        == account.iid
    )


def test_interrupted_restored_registration_does_not_recreate_missing_record_on_relogin(
    account, restored, monkeypatch
) -> None:
    account.bff.fail_next["PutMemory"] = bff_error(503, "ServiceUnavailableException")
    assert asyncio.run(service.run_round())["stopped"] == cloud.KIND_UNAVAILABLE
    assert account.bff.calls == [("GetMemory", account.iid), ("PutMemory", restored.id)]
    account.bff.calls.clear()
    monkeypatch.setattr(service, "_sign_in", lambda: "gen-2")
    assert asyncio.run(service.run_round())["stopped"] == cloud.KIND_ACCOUNT_UNVERIFIED
    assert account.bff.calls == [("GetMemory", account.iid), ("GetMemory", restored.id)]


@pytest.mark.parametrize(
    ("source", "proof"), [("f" * 32 + "\n", "1" * 64), ("f" * 32, ""), ("not-an-id", "1" * 64)]
)
def test_restore_requires_valid_source_proof_before_creating_local_files(
    home, source, proof
) -> None:
    directory = home / "staging" / "memory_cloud_sync"
    with pytest.raises(ValueError):
        instance.create_restored(directory, source, proof)
    assert not directory.exists()


def test_staging_never_replaces_an_existing_instance(account) -> None:
    directory = service._dir()
    before = (directory / instance.INSTANCE_FILE).read_bytes()
    with pytest.raises(CloudError, match="account_unverified"):
        instance.create_restored(directory, account.iid, account.bff.owner_binding)
    assert (directory / instance.INSTANCE_FILE).read_bytes() == before and not account.bff.calls


# ── wiring ───────────────────────────────────────────────────────────────────────


def test_the_gateways_memory_repair_loop_gives_sync_its_turn() -> None:
    import inspect

    from kiro_crew.slack.gateway_runtime import memory_lifecycle

    loop = inspect.getsource(memory_lifecycle._repair_member_memory)

    assert "memory_cloud_sync.gateway_visit(self)" in loop


def test_the_state_directory_is_one_the_sandbox_seals() -> None:
    from kiro_crew import sandbox_precreate
    from kiro_crew.config.loader_locations import memory_cloud_sync_dir

    assert memory_cloud_sync_dir().name == "memory_cloud_sync"
    assert "memory_cloud_sync" in sandbox_precreate._CREW_PRECREATE_READONLY_DIR_LEAVES


def test_the_status_file_holds_counts_never_memory(rounds) -> None:
    asyncio.run(service.run_round())

    status = json.loads(
        (service._dir() / service.STATUS_FILE).read_text()  # noqa: SLF001 - the file under test
    )

    assert set(status) <= {
        "started_at",
        "finished_at",
        "next_round_at",
        "stopped",
        "sign_in",
        "instance",
        "pass",
        "instance_record_at",
        "instance_record_name",
    }


@pytest.mark.parametrize("damaged", [b"", b"not json", b"{}", b"\xff"])
def test_a_damaged_restore_receipt_never_publishes_partial_memory(rounds, damaged):
    from kiro_crew.memory_cloud_sync.restore_record import RECORD_FILE

    folder = service._dir()
    folder.mkdir(exist_ok=True)
    (folder / RECORD_FILE).write_bytes(damaged)
    assert asyncio.run(service.run_round())["stopped"] == "restore_incomplete"
    assert not rounds.bff.calls and not rounds.passes
