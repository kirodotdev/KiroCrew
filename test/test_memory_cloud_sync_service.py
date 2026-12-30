"""Memory cloud sync: when a round runs, what it covers, and what it leaves on record.

``memory_cloud_sync.service.gateway_visit`` is called from the gateway's memory repair
loop every visit. A round runs when one is due, this Crew's own controls allow it (the
owner's setting, off by default, and the installed security policy) and Crew holds a
Kiro sign-in. It covers the stores that are one person's own memory, keeps the
instance's identity and its state for the account they were made with, and must not
keep calling a service that said to stop.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest
from member_memory_helpers import forget_declared_stores, write_member_home
from memory_cloud_sync_helpers import (  # noqa: F401 -- fake_rows is a fixture
    FakeBff,
    FakeInstance,
    allow_sync,
    bff_error,
    fake_login,
    fake_rows,
    install_sync_policy,
    owner_only,
    refuse_sync,
    signed_login,
    turn_sync_setting,
)

from kiro_crew.memory_cloud_sync import cloud, control, instance, records, service
from kiro_crew.memory_cloud_sync import state as sync_state
from kiro_crew.memory_cloud_sync.cloud import CloudError
from kiro_crew.memory_cloud_sync.engine import PassResult
from kiro_crew.testing.clock import ManualClock


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
    write_member_home(tmp_path, "alice", "bob")
    turn_sync_setting(tmp_path, True)  # the owner's choice; it is off by default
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

#: The short items saved here are not whole native rows (see the fixture).
pytestmark = pytest.mark.usefixtures("fake_rows")


def _visit() -> bool:
    return asyncio.run(service.gateway_visit(ORCHESTRATOR))


def test_no_round_sends_anything_by_default(rounds, home, monkeypatch) -> None:
    """A home that never chose: no sign-in is read, nothing is registered or uploaded."""
    from kiro_crew.config.loader import KiroCrewConfig

    write_member_home(home, "alice", "bob")  # the config as a home has it before any choice
    forget_declared_stores(monkeypatch)
    assert KiroCrewConfig.load().memory.cloud_sync_enabled is False
    _no_sign_in_is_read(monkeypatch)

    assert _visit() is True

    status = service.read_status()
    assert status["stopped"] == control.OFF_SETTING and status["sign_in"] == ""
    _nothing_left_the_machine(rounds, home)


def test_a_round_runs_once_the_owner_turned_sync_on_and_crew_is_signed_in(rounds, home) -> None:
    from kiro_crew.config.loader import KiroCrewConfig

    # The fixture's home holds the owner's choice; no policy names the row.
    assert KiroCrewConfig.load().memory.cloud_sync_enabled is True
    assert _visit() is True

    status = service.read_status()
    ((instance_id, sign_in),) = rounds.passes
    assert sign_in == "gen-1" and records.is_instance_id(instance_id)
    assert status["instance"]["id"] == instance_id and status["pass"]["pushed"] == 2
    assert status["stopped"] == "" and rounds.records == [instance_id]


# ── this Crew's own controls ─────────────────────────────────────────────────


def _nothing_left_the_machine(rounds, home) -> None:
    assert rounds.bff.calls == [] and rounds.passes == []
    assert not (home / "memory_cloud_sync" / instance.INSTANCE_FILE).exists()


def _no_sign_in_is_read(monkeypatch) -> None:
    monkeypatch.setattr(service, "_sign_in", lambda: pytest.fail("a refused round read the vault"))

    async def no_login(cls):
        pytest.fail("a refused round signed a request")

    monkeypatch.setattr(cloud.UploadSession, "from_login", classmethod(no_login))


@pytest.mark.parametrize("how", ["setting", "policy"])
def test_a_round_this_crew_turned_off_reads_no_sign_in_and_sends_nothing(
    rounds, home, monkeypatch, how
) -> None:
    """No registration request, no upload: the round stops before the vault is read."""
    code = refuse_sync(monkeypatch, home, how)
    _no_sign_in_is_read(monkeypatch)

    assert _visit() is True

    status = service.read_status()
    assert status["stopped"] == code and status["sign_in"] == "" and "error" not in status
    assert status["next_round_at"] - status["finished_at"] == service.REFUSED_RETRY_SECS
    _nothing_left_the_machine(rounds, home)


def test_a_policy_that_forbids_sync_wins_over_a_setting_that_is_on(
    rounds, home, monkeypatch
) -> None:
    turn_sync_setting(home, True)
    install_sync_policy(monkeypatch, False)
    _no_sign_in_is_read(monkeypatch)

    assert _visit() is True

    assert service.read_status()["stopped"] == control.OFF_POLICY
    _nothing_left_the_machine(rounds, home)


def test_a_policy_that_names_the_row_as_on_changes_nothing(rounds, home, monkeypatch) -> None:
    install_sync_policy(monkeypatch, True)

    assert _visit() is True

    assert service.read_status()["stopped"] == "" and len(rounds.passes) == 1


@pytest.mark.parametrize("how", ["setting", "policy"])
def test_allowing_sync_again_ends_the_wait_without_waiting_an_hour(
    rounds, home, monkeypatch, how
) -> None:
    refuse_sync(monkeypatch, home, how)
    assert _visit() is True
    # Still refused and not due: no second round, and no second status write.
    refused = service.read_status()
    assert _visit() is False and service.read_status() == refused

    allow_sync(monkeypatch, home, how)

    assert _visit() is True
    assert service.read_status()["stopped"] == "" and len(rounds.passes) == 1


@pytest.mark.parametrize("how", ["setting", "policy"])
def test_turning_sync_off_between_two_uploads_of_a_round_sends_nothing_after_it(
    login, home, monkeypatch, how
) -> None:
    """The controls are asked when each request is sent, not only when the round begins.

    The real upload session sends a round's two items. The owner turns sync off (or a
    policy forbids it) as soon as the first one has reached the service: the second
    is never sent, and the round ends as a round refused at its start does.
    """
    from kiro_crew.apps import kiro_calls
    from kiro_crew.memory_cloud_sync import engine
    from kiro_crew.memory_provider.contract import NewItem

    local = FakeInstance()
    local.save(NewItem(kind="fact", text="Eastern time", title="user.timezone"))
    local.save(NewItem(kind="fact", text="Tabs", title="user.indent"))
    monkeypatch.setattr(service, "InstanceLocal", lambda stores, cursors: local)
    monkeypatch.setattr(engine, "WRITE_PAUSE_SECS", 0.0)
    reach_service = kiro_calls.call_kiro_as_crew
    uploads: list[str] = []
    codes: list[str] = []

    async def reach_then_turn_off(operation, payload, **how_sent):
        answer = await reach_service(operation, payload, **how_sent)
        if operation == "PutMemory" and payload["namespace"] != records.INSTANCES_NAMESPACE:
            uploads.append(payload["content"])
            if not codes:
                codes.append(refuse_sync(monkeypatch, home, how))
        return answer

    monkeypatch.setattr(kiro_calls, "call_kiro_as_crew", reach_then_turn_off)

    status = asyncio.run(service.run_round())

    assert len(uploads) == 1, "the first item was sent, the second was not"
    assert login.sign_in.sent[-1][0] == "PutMemory", "no request followed that upload"
    assert status["stopped"] == codes[0] and "error" not in status and "pass" not in status
    assert status["next_round_at"] - status["finished_at"] == service.REFUSED_RETRY_SECS
    sent_before = list(login.sign_in.sent)
    # Still off: the next visit asks the controls and sends nothing.
    assert _visit() is False and login.sign_in.sent == sent_before

    allow_sync(monkeypatch, home, how)
    assert _visit() is True

    again = service.read_status()
    assert again["stopped"] == "" and "error" not in again and len(uploads) == 2


def test_settings_that_cannot_be_read_send_nothing(rounds, home, monkeypatch) -> None:
    """The loader then serves defaults: the owner's choice is unknown, and nothing is sent on one."""
    from kiro_crew.config import loader

    loader.config_path().write_text("{ not json", encoding="utf-8")
    _no_sign_in_is_read(monkeypatch)

    assert _visit() is True

    assert service.read_status()["stopped"] == control.UNREADABLE
    _nothing_left_the_machine(rounds, home)


def test_a_refusal_by_the_policy_is_written_to_the_security_log_and_a_permit_is_not(
    home, monkeypatch
) -> None:
    from kiro_crew import edition_locks

    audited: list[tuple[str, bool]] = []
    monkeypatch.setattr(
        edition_locks,
        "_audit_policy_decision",
        lambda tool, scope, item, permitted, layer: audited.append((tool, permitted)),
    )
    install_sync_policy(monkeypatch, True)
    assert control.refusal(audit_tool="memory_cloud_sync_round") == ""
    assert audited == []

    install_sync_policy(monkeypatch, False)
    assert (
        control.refusal() == control.OFF_POLICY and audited == []
    )  # a read asks, and writes nothing
    assert control.refusal(audit_tool="memory_cloud_sync_round") == control.OFF_POLICY
    assert audited == [("memory_cloud_sync_round", False)]


def test_the_instance_id_is_minted_once_and_kept(home) -> None:
    directory = home / "memory_cloud_sync"

    first = instance.load_or_create(directory, credential_pin="a" * 64, sign_in="gen-1")
    again = instance.load_or_create(directory, credential_pin="a" * 64, sign_in="gen-1")

    assert first == again and records.is_instance_id(first.id) and first.name
    assert owner_only(directory / instance.INSTANCE_FILE)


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


def test_registration_failure_never_sends_items_and_another_sign_in_cannot_finish_it(
    rounds, monkeypatch
) -> None:
    rounds.bff.fail_next["PutMemory"] = bff_error(503, "ServiceUnavailableException")
    first = asyncio.run(service.run_round())
    old = first["instance"]["id"]
    assert first["stopped"] == cloud.KIND_UNAVAILABLE and not rounds.passes
    assert rounds.bff.calls == [("PutMemory", old)]
    # Another sign-in never finishes or rebinds that registration: it begins its own.
    other = FakeBff(owner_binding="2" * 64)
    fake_login(monkeypatch, other, pin="b" * 64)
    second = asyncio.run(service.run_round())
    new = second["instance"]["id"]
    assert "error" not in second and new != old, second
    assert other.calls[:2] == [("PutMemory", new), ("GetMemory", new)]
    assert not any(old in payload for payload in other.payloads) and len(rounds.passes) == 1
    # The first sign-in, back again, meets an instance that has an owner: nothing is sent.
    fake_login(monkeypatch, rounds.bff)
    back = asyncio.run(service.run_round())
    assert back["stopped"] == cloud.KIND_ACCOUNT_UNVERIFIED and len(rounds.passes) == 1
    assert rounds.bff.calls[1:] == [("GetMemory", new)]


# ── a sign-in keeps its identity while its token is renewed ──────────────────────


@pytest.fixture
def login(home, monkeypatch):
    """The real upload session over a sign-in a test can renew or replace."""
    bff = FakeBff()
    monkeypatch.setattr(service, "targets", lambda: [])
    return SimpleNamespace(bff=bff, sign_in=signed_login(monkeypatch, bff))


IDENTITY_CHANGES = ["sign_in", "profile", "provider", "endpoint"]


def _become_another_identity(sign_in, changed: str) -> None:
    if changed == "sign_in":
        sign_in.generation = "gen-2"
    elif changed == "profile":
        sign_in.profile = sign_in.profile.replace("EXAMPLE", "OTHER")
    elif changed == "provider":
        sign_in.idp = "Github"
    else:
        sign_in.base_url = "https://other.example"
    sign_in.renew_token()


def _item(memory, record_id: str) -> dict[str, str]:
    return {"namespace": memory.namespace, "clientToken": record_id, "content": "private A"}


def test_a_renewed_token_finishes_the_registration_the_service_first_refused(login) -> None:
    login.bff.fail_next["PutMemory"] = bff_error(403, "MemorySyncDisabledException")
    first = asyncio.run(service.run_round())
    iid = first["instance"]["id"]
    assert first["stopped"] == cloud.KIND_DISABLED
    assert first["next_round_at"] - first["finished_at"] == service.REFUSED_RETRY_SECS
    stale = login.sign_in.token

    # The hour's wait outlives the access token; the sign-in itself is the same.
    renewed = login.sign_in.renew_token()
    second = asyncio.run(service.run_round())

    assert "error" not in second and second["stopped"] == "", second
    assert login.bff.calls[:3] == [("PutMemory", iid), ("PutMemory", iid), ("GetMemory", iid)]
    assert login.sign_in.sent[0] == ("PutMemory", stale)
    assert {bearer for _operation, bearer in login.sign_in.sent[1:]} == {renewed}
    saved = json.loads((service._dir() / instance.INSTANCE_FILE).read_text())
    assert saved["owner_binding"] == login.bff.owner_binding and "credential_pin" not in saved


# Where the first round stopped: before the registry record was written, or after it
# was written and before the service's owner proof was read back.
UNFINISHED_AT = ["PutMemory", "GetMemory"]


def _leave_a_registration_unfinished(login, stopped_at: str) -> str:
    login.bff.fail_next[stopped_at] = bff_error(403, "MemorySyncDisabledException")
    first = asyncio.run(service.run_round())
    saved = json.loads((service._dir() / instance.INSTANCE_FILE).read_text())
    assert first["stopped"] == cloud.KIND_DISABLED and "owner_binding" not in saved
    assert ("instance_record_at" in first) == (stopped_at == "GetMemory")
    return first["instance"]["id"]


async def _upload_one_item(local, memory, state):
    await memory.put(_item(memory, "r1"))
    return PassResult(pushed=1)


@pytest.mark.parametrize("stopped_at", UNFINISHED_AT)
def test_the_same_person_signing_out_and_in_before_registration_finishes_registers_and_uploads(
    login, monkeypatch, stopped_at
) -> None:
    old = _leave_a_registration_unfinished(login, stopped_at)
    sent = len(login.bff.calls)
    monkeypatch.setattr(service, "sync_instance", _upload_one_item)

    # The same profile, provider and endpoint: only the vault's sign-in generation moved.
    _become_another_identity(login.sign_in, "sign_in")
    second = asyncio.run(service.run_round())

    new = second["instance"]["id"]
    assert "error" not in second and second["stopped"] == "", second
    assert records.is_instance_id(new) and new != old and second["pass"]["pushed"] == 1
    assert login.bff.calls[sent:] == [("PutMemory", new), ("GetMemory", new), ("PutMemory", "r1")]
    assert login.bff.contents(records.namespace_for_instance(new)) == ["private A"]
    assert not any(old in payload for payload in login.bff.payloads[sent:])
    saved = json.loads((service._dir() / instance.INSTANCE_FILE).read_text())
    assert saved["id"] == new and saved["owner_binding"] == login.bff.owner_binding
    assert "credential_pin" not in saved and "first_sign_in" not in saved
    # The home is an ordinary registered one from here on.
    third = asyncio.run(service.run_round())
    assert "error" not in third and third["instance"]["id"] == new


@pytest.mark.parametrize("stopped_at", UNFINISHED_AT)
@pytest.mark.parametrize("changed", IDENTITY_CHANGES)
def test_another_identity_begins_its_own_registration_and_never_sends_the_old_instance_id(
    login, monkeypatch, changed, stopped_at
) -> None:
    old = _leave_a_registration_unfinished(login, stopped_at)
    sent, signed = len(login.bff.calls), len(login.sign_in.sent)
    monkeypatch.setattr(service, "sync_instance", _upload_one_item)

    _become_another_identity(login.sign_in, changed)
    login.bff.owner_binding = "2" * 64  # the service's proof for the identity now signed in
    second = asyncio.run(service.run_round())
    third = asyncio.run(service.run_round())

    new = second["instance"]["id"]
    assert "error" not in second and second["stopped"] == "", second
    assert "error" not in third and third["instance"]["id"] == new, third
    assert records.is_instance_id(new) and new != old
    # The registration the first identity began is never finished and never named again.
    assert all(memory_id != old for _operation, memory_id in login.bff.calls[sent:])
    assert not any(old in payload for payload in login.bff.payloads[sent:])
    assert login.bff.calls[sent : sent + 3] == [
        ("PutMemory", new),
        ("GetMemory", new),
        ("PutMemory", "r1"),
    ]
    assert {bearer for _operation, bearer in login.sign_in.sent[signed:]} == {login.sign_in.token}
    saved = json.loads((service._dir() / instance.INSTANCE_FILE).read_text())
    assert saved["id"] == new and saved["owner_binding"] == "2" * 64
    assert old not in (service._dir() / service.STATUS_FILE).read_text()


@pytest.mark.parametrize("changed", IDENTITY_CHANGES)
def test_another_identity_never_takes_over_a_registration_the_service_confirmed(
    login, changed
) -> None:
    first = asyncio.run(service.run_round())
    assert "error" not in first and first["stopped"] == "", first
    path = service._dir() / instance.INSTANCE_FILE
    before, sent = path.read_bytes(), len(login.bff.calls)

    _become_another_identity(login.sign_in, changed)
    login.bff.owner_binding = "2" * 64
    second = asyncio.run(service.run_round())

    # An instance with an owner keeps its id and its record; the other identity sends no item.
    assert second["stopped"] == cloud.KIND_ACCOUNT_UNVERIFIED, second
    assert path.read_bytes() == before
    assert [operation for operation, _id in login.bff.calls[sent:]] == ["GetMemory"]


def test_an_unfinished_registration_is_replaced_only_when_nothing_was_sent_under_it(home) -> None:
    directory = home / "memory_cloud_sync"
    began = instance.load_or_create(directory, credential_pin="a" * 64, sign_in="gen-1")
    path = directory / instance.INSTANCE_FILE
    forgotten: list[str] = []

    def forget() -> None:
        forgotten.append(json.loads(path.read_text())["id"])

    def again(pin: str = "b" * 64):
        return instance.begin_again(directory, credential_pin=pin, sign_in="gen-2", forget=forget)

    # The sign-in that began it has nothing to replace.
    assert again("a" * 64) is None and forgotten == []
    # Sync state for a namespace means an item pass ran: the record stays, and stays refused.
    state = directory / f"{records.namespace_for_instance(began.id)}.json"
    state.write_text("{}")
    assert again() is None and forgotten == []
    with pytest.raises(CloudError):
        instance.load_or_create(directory, credential_pin="b" * 64, sign_in="gen-2")
    state.unlink()
    # A record with no owner that names no sign-in is not an unfinished registration.
    unfinished = path.read_text()
    path.write_text(json.dumps({"id": began.id, "name": "old", "created_at": 1.0}))
    assert again() is None and forgotten == []
    with pytest.raises(CloudError):
        instance.load_or_create(directory, credential_pin="b" * 64, sign_in="gen-2")
    path.write_text(unfinished)

    replaced = again()

    # What the caller keeps about the old id is dropped while the old record is still there.
    assert forgotten == [began.id]
    assert replaced is not None and replaced.id != began.id and replaced.name == began.name
    assert (replaced.first_sign_in, replaced.credential_pin) == ("gen-2", "b" * 64)
    assert instance.load_or_create(directory, credential_pin="b" * 64, sign_in="gen-2") == replaced
    assert owner_only(path)


def test_a_replacement_that_cannot_forget_the_old_id_leaves_the_old_record(home) -> None:
    directory = home / "memory_cloud_sync"
    instance.load_or_create(directory, credential_pin="a" * 64, sign_in="gen-1")
    path = directory / instance.INSTANCE_FILE
    before = path.read_bytes()

    def forget() -> None:
        raise OSError("the status could not be written")

    with pytest.raises(OSError):
        instance.begin_again(directory, credential_pin="b" * 64, sign_in="gen-2", forget=forget)
    assert path.read_bytes() == before


def test_a_token_renewed_in_the_middle_of_a_pass_does_not_stop_the_pass(login, monkeypatch) -> None:
    stale = login.sign_in.token

    async def renew_between_items(local, memory, state):
        await memory.put(_item(memory, "r1"))
        login.sign_in.renew_token()
        await memory.put(_item(memory, "r2"))
        return PassResult(pushed=2)

    monkeypatch.setattr(service, "sync_instance", renew_between_items)
    status = asyncio.run(service.run_round())

    assert "error" not in status and status["pass"]["pushed"] == 2, status
    assert login.bff.calls[-2:] == [("PutMemory", "r1"), ("PutMemory", "r2")]
    # The request after the renewal carries the renewed token, not the lapsing one.
    assert login.sign_in.sent[-2:] == [("PutMemory", stale), ("PutMemory", login.sign_in.token)]
    assert login.sign_in.token != stale


@pytest.mark.parametrize("changed", IDENTITY_CHANGES)
def test_another_identity_in_the_middle_of_a_pass_is_refused_and_sends_nothing(
    login, monkeypatch, changed
) -> None:
    first_identity = login.sign_in.token

    async def change_between_items(local, memory, state):
        await memory.put(_item(memory, "r1"))
        _become_another_identity(login.sign_in, changed)
        await memory.put(_item(memory, "r2"))
        return PassResult(pushed=2)

    monkeypatch.setattr(service, "sync_instance", change_between_items)
    status = asyncio.run(service.run_round())

    assert status["stopped"] == cloud.KIND_ACCOUNT_UNVERIFIED and "pass" not in status
    assert login.bff.calls[-1] == ("PutMemory", "r1")
    assert {bearer for _operation, bearer in login.sign_in.sent} == {first_identity}


class _Vault:
    """The vault calls :func:`cloud.stored_sign_in` makes, with the lock made visible."""

    def __init__(self, generation: str = "gen-1", signed_in: bool = True) -> None:
        self.generation, self.signed_in, self.locked = generation, signed_in, False
        self.read_locked: list[bool] = []

    def with_signout_lock(self, action) -> None:
        self.locked = True
        try:
            action()
        finally:
            self.locked = False

    def resolve(self):
        self.read_locked.append(self.locked)
        return object() if self.signed_in else None

    def signin_generation(self) -> str:
        self.read_locked.append(self.locked)
        return self.generation


def test_the_sign_in_is_read_under_the_lock_a_sign_in_saves_under(monkeypatch) -> None:
    from kiro_crew.auth import bridge
    from kiro_crew.auth.store import TokenStoreError

    vault = _Vault()
    monkeypatch.setattr(bridge, "default_token_store", lambda: vault)

    # A generation read outside the lock can belong to a sign-in whose credential
    # is not saved yet, while the vault still answers with the one before it.
    assert cloud.stored_sign_in() == "gen-1" and service._sign_in() == "gen-1"
    assert vault.read_locked and all(vault.read_locked)

    vault.signed_in = False
    assert cloud.stored_sign_in() == "" and service._sign_in() is None

    def busy(action) -> None:
        raise TokenStoreError("could not take the sign-out lock")

    vault.signed_in, vault.with_signout_lock = True, busy
    with pytest.raises(CloudError) as failed:
        cloud.stored_sign_in()
    assert failed.value.kind == cloud.KIND_UNAVAILABLE and service._sign_in() is None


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


# ── a registration the service has not enrolled ──────────────────────────────


class UnenrolledBff(FakeBff):
    """An account that refuses item writes under a registration it has not enrolled.

    A registration made before the service published snapshots is one. The service
    enrolls it when its owner writes it again; ``enrolls`` says whether this one does.
    """

    def __init__(self, *, enrolls: bool) -> None:
        super().__init__()
        self.enrolls = enrolls
        self.enrolled = True

    async def __call__(self, operation: str, payload: dict) -> dict:
        registry = payload["namespace"] == records.INSTANCES_NAMESPACE
        if not registry and not self.enrolled and operation in ("PutMemory", "DeleteMemory"):
            self.calls.append((operation, payload.get("clientToken") or payload["memoryId"]))
            raise bff_error(403, "AccessDeniedException")
        answer = await super().__call__(operation, payload)
        if registry and operation == "PutMemory" and self.enrolls:
            self.enrolled = True
        return answer


def _registered_with_one_item_to_send(home, monkeypatch, *, enrolls: bool) -> SimpleNamespace:
    """A registered, owner-verified instance that then has one fact to send."""
    from kiro_crew.memory_cloud_sync import engine
    from kiro_crew.memory_provider.contract import NewItem

    bff = UnenrolledBff(enrolls=enrolls)
    sign_in = signed_login(monkeypatch, bff)
    local = FakeInstance()
    monkeypatch.setattr(service, "targets", lambda: [])
    monkeypatch.setattr(service, "InstanceLocal", lambda stores, cursors: local)
    monkeypatch.setattr(engine, "WRITE_PAUSE_SECS", 0.0)
    first = asyncio.run(service.run_round())
    assert first["stopped"] == "" and "error" not in first, first
    iid = first["instance"]["id"]
    local.save(NewItem(kind="fact", text="Eastern time", title="user.timezone"))
    bff.calls.clear()
    return SimpleNamespace(
        bff=bff, sign_in=sign_in, iid=iid, namespace=records.namespace_for_instance(iid)
    )


def _puts(bff: FakeBff, iid: str) -> list[str]:
    """Each ``PutMemory`` sent, in order: the registration's, or an item's."""
    return ["registration" if rid == iid else "item" for op, rid in bff.calls if op == "PutMemory"]


def test_an_item_write_refused_under_an_old_registration_rewrites_it_and_sends_the_item(
    home, monkeypatch
) -> None:
    """The record is written after the pass, which a pass with something to send never reached."""
    crew = _registered_with_one_item_to_send(home, monkeypatch, enrolls=True)
    crew.bff.enrolled = False

    status = asyncio.run(service.run_round())

    assert status["stopped"] == "" and "error" not in status, status
    assert _puts(crew.bff, crew.iid) == ["item", "registration", "item"]
    assert crew.bff.calls[0] == ("GetMemory", crew.iid), "the owner was verified first"
    assert status["pass"]["pushed"] == 1
    assert crew.bff.contents(crew.namespace) == ["Eastern time"]
    crew.bff.calls.clear()
    again = asyncio.run(service.run_round())
    assert again["stopped"] == "" and _puts(crew.bff, crew.iid) == []


def test_an_account_that_keeps_refusing_item_writes_stops_the_round_after_one_retry(
    home, monkeypatch
) -> None:
    crew = _registered_with_one_item_to_send(home, monkeypatch, enrolls=False)
    crew.bff.enrolled = False

    status = asyncio.run(service.run_round())

    assert status["stopped"] == status["error"] == cloud.KIND_FORBIDDEN
    assert _puts(crew.bff, crew.iid) == ["item", "registration", "item"]
    assert status["next_round_at"] - status["finished_at"] == service.REFUSED_RETRY_SECS
    assert crew.bff.contents(crew.namespace) == []
    crew.bff.calls.clear()
    # The next round is a round of its own: one retry again, and no more.
    assert asyncio.run(service.run_round())["stopped"] == cloud.KIND_FORBIDDEN
    assert _puts(crew.bff, crew.iid) == ["item", "registration", "item"]


def test_a_refused_item_write_in_the_round_that_registers_writes_no_second_registration(
    home, monkeypatch
) -> None:
    """That round holds no revision to write over: the registration is its own, just made."""
    from kiro_crew.memory_cloud_sync import engine
    from kiro_crew.memory_provider.contract import NewItem

    bff = UnenrolledBff(enrolls=False)
    bff.enrolled = False
    signed_login(monkeypatch, bff)
    local = FakeInstance()
    local.save(NewItem(kind="fact", text="Eastern time", title="user.timezone"))
    monkeypatch.setattr(service, "targets", lambda: [])
    monkeypatch.setattr(service, "InstanceLocal", lambda stores, cursors: local)
    monkeypatch.setattr(engine, "WRITE_PAUSE_SECS", 0.0)

    status = asyncio.run(service.run_round())

    assert status["stopped"] == cloud.KIND_FORBIDDEN
    assert _puts(bff, status["instance"]["id"]) == ["registration", "item"]


@pytest.mark.parametrize("how", ["setting", "policy"])
def test_an_item_write_this_crews_own_controls_stop_writes_no_registration(
    home, monkeypatch, how
) -> None:
    """Sync is turned off while the listing is asked for: nothing is sent after it."""
    from kiro_crew.apps import kiro_calls

    crew = _registered_with_one_item_to_send(home, monkeypatch, enrolls=True)
    crew.bff.enrolled = False
    reach_service = kiro_calls.call_kiro_as_crew
    codes: list[str] = []

    async def turn_off_then_reach(operation, payload, **how_sent):
        if operation == "ListMemoryChanges" and not codes:
            codes.append(refuse_sync(monkeypatch, home, how))
        return await reach_service(operation, payload, **how_sent)

    monkeypatch.setattr(kiro_calls, "call_kiro_as_crew", turn_off_then_reach)

    status = asyncio.run(service.run_round())

    assert status["stopped"] == codes[0] and "error" not in status
    assert _puts(crew.bff, crew.iid) == [], "neither the item nor the registration was sent"
    assert crew.bff.calls[-1][0] == "ListMemoryChanges"


def test_a_refused_listing_writes_no_registration(home, monkeypatch) -> None:
    """Only a refused item write is what a registration write may end."""
    crew = _registered_with_one_item_to_send(home, monkeypatch, enrolls=True)
    crew.bff.fail_next["ListMemoryChanges"] = bff_error(403, "AccessDeniedException")

    status = asyncio.run(service.run_round())

    assert status["stopped"] == cloud.KIND_FORBIDDEN
    assert _puts(crew.bff, crew.iid) == []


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
    assert owner_only(directory / instance.INSTANCE_FILE)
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


def test_interrupted_restored_registration_is_finished_by_the_owner_signing_in_again(
    account, restored, monkeypatch
) -> None:
    """The first write never reached the service; the same account signs in again."""
    account.bff.fail_next["PutMemory"] = bff_error(503, "ServiceUnavailableException")
    assert asyncio.run(service.run_round())["stopped"] == cloud.KIND_UNAVAILABLE
    assert account.bff.calls == [("GetMemory", account.iid), ("PutMemory", restored.id)]
    account.bff.calls.clear()
    fake_login(monkeypatch, account.bff, pin="c" * 64)
    monkeypatch.setattr(service, "_sign_in", lambda: "gen-2")

    result = asyncio.run(service.run_round())

    assert "error" not in result and result["stopped"] == "", result
    # The source's owner is verified first, then the absent record is created, read
    # back for its owner, and only then is an item sent.
    assert account.bff.calls == [
        ("GetMemory", account.iid),
        ("PutMemory", restored.id),
        ("GetMemory", restored.id),
        ("PutMemory", "r"),
    ]
    saved = json.loads((service._dir() / instance.INSTANCE_FILE).read_text())
    assert saved["owner_binding"] == account.bff.owner_binding and "source_id" not in saved


def test_interrupted_restored_registration_is_never_finished_by_another_account(
    account, restored, monkeypatch
) -> None:
    account.bff.fail_next["PutMemory"] = bff_error(503, "ServiceUnavailableException")
    assert asyncio.run(service.run_round())["stopped"] == cloud.KIND_UNAVAILABLE
    other = FakeBff(owner_binding="2" * 64)
    other.records = account.bff.records.copy()
    fake_login(monkeypatch, other, pin="c" * 64)
    monkeypatch.setattr(service, "_sign_in", lambda: "gen-2")
    before = (service._dir() / instance.INSTANCE_FILE).read_bytes()

    assert asyncio.run(service.run_round())["stopped"] == cloud.KIND_ACCOUNT_UNVERIFIED
    assert other.calls == [("GetMemory", account.iid)]
    assert (service._dir() / instance.INSTANCE_FILE).read_bytes() == before


def test_a_restored_registration_removed_in_the_account_is_not_created_again_on_relogin(
    account, restored, monkeypatch
) -> None:
    """The create landed and its reply was lost; the owner then deleted the record."""
    whole = account.session.call

    async def lose_the_reply(operation, payload):
        answer = await whole(operation, payload)
        if operation == "PutMemory":
            raise bff_error(503, "ServiceUnavailableException")
        return answer

    account.session.call = lose_the_reply
    assert asyncio.run(service.run_round())["stopped"] == cloud.KIND_UNAVAILABLE
    account.bff.records[records.INSTANCES_NAMESPACE][restored.id]["retired"] = True
    account.bff.calls.clear()
    fake_login(monkeypatch, account.bff, pin="c" * 64)
    monkeypatch.setattr(service, "_sign_in", lambda: "gen-2")

    assert asyncio.run(service.run_round())["stopped"] == cloud.KIND_ACCOUNT_UNVERIFIED
    assert not account.bff.live(records.INSTANCES_NAMESPACE).get(restored.id)
    assert ("PutMemory", "r") not in account.bff.calls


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


@pytest.mark.parametrize("body", [b"{", b"[]", b"\xff"])
def test_unreadable_status_prevents_a_round_before_local_or_remote_work(rounds, body):
    asyncio.run(service.run_round())
    path = service._dir() / service.STATUS_FILE
    path.write_bytes(body)
    rounds.bff.calls.clear()

    assert service.read_status() == {}
    with pytest.raises(ValueError):
        asyncio.run(service.run_round())
    assert path.read_bytes() == body and not rounds.bff.calls


def test_the_status_file_holds_counts_never_memory(rounds) -> None:
    asyncio.run(service.run_round())

    status = json.loads(
        (service._dir() / service.STATUS_FILE).read_text()  # noqa: SLF001 - the file under test
    )

    assert set(status) <= {
        "stores_with_more_inventory",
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
