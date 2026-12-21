"""The cloud memory picker's boundary: only the host owner, only before first start."""

import json
import os
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from kiro_crew import cli
from kiro_crew import cli_setup_restore as picker
from kiro_crew.mcp_caller import SOURCE_PROTECTED, OwnIdentity
from kiro_crew.memory_cloud_sync import control as sync_control


@pytest.fixture
def real_restore():
    """The restore module itself. Ask for it before ``setup``, which puts a stand-in
    in its place."""
    from kiro_crew.memory_cloud_sync import restore

    return restore


@pytest.fixture
def setup(tmp_path, monkeypatch):
    home = tmp_path / "signed-in"
    home.mkdir(mode=0o700)
    monkeypatch.setenv("KIROCREW_HOME", str(home))
    terminal = SimpleNamespace(isatty=lambda: True)
    monkeypatch.setattr(
        picker, "sys", SimpleNamespace(stdin=terminal, stdout=SimpleNamespace(isatty=lambda: True))
    )
    monkeypatch.setattr(picker.sandbox_launch_mark, "launched_in_sandbox", lambda: False)
    monkeypatch.setattr(picker, "agent_confinement_evidence", lambda: None)
    monkeypatch.setattr(picker.workload_identity, "active", lambda: False)
    monkeypatch.setattr(picker, "resolve_own_identity", OwnIdentity)
    monkeypatch.setattr(picker, "boot_platform", lambda cfg: None)
    monkeypatch.setattr(picker, "KiroCrewConfig", SimpleNamespace(load=lambda: object()))
    # The picker's flow is the same wherever it runs; the host that cannot restore
    # has its own test, which replaces this answer.
    monkeypatch.setattr(sync_control, "host_can_restore", lambda: True)

    store = Mock()
    store.signin_generation.return_value = "original"
    store.refresh_rejected_strict.return_value = None
    store.refused_in_process.return_value = False
    store.resolve.return_value.is_usable.return_value = True
    locked = []

    def with_lock(action):
        assert not locked
        locked.append(True)
        try:
            action()
        finally:
            locked.pop()

    store.with_signout_lock.side_effect = with_lock
    monkeypatch.setattr(picker, "default_token_store", lambda: store)
    remote = SimpleNamespace(
        list_instances=Mock(return_value={"id-1": "Laptop", "id-2": "Workstation"}),
        restore_instance=Mock(return_value=7),
    )
    monkeypatch.setitem(sys.modules, "kiro_crew.memory_cloud_sync.restore", remote)
    return SimpleNamespace(
        remote=remote, store=store, target=tmp_path / "new-home", home=home, locked=locked
    )


def test_actual_setup_dispatch_picks_before_setup_writes(setup, monkeypatch, capsys):
    def list_instances():
        assert setup.locked and not setup.target.exists()
        return {"id-1": "Laptop", "id-2": "Workstation"}

    def choose(_):
        assert not setup.locked and not setup.target.exists()
        return "2"

    def install(instance_id, *, destination):
        assert setup.locked and instance_id == "id-2"
        assert destination == setup.target and not destination.exists()
        assert os.environ["KIROCREW_HOME"] == str(setup.home)
        destination.mkdir(mode=0o700)
        return 7

    setup.remote.list_instances.side_effect = list_instances
    setup.remote.restore_instance.side_effect = install
    monkeypatch.setattr("builtins.input", choose)
    monkeypatch.setattr(sys, "argv", ["kirocrew", "setup", "--restore-memory", "new-home"])
    for writer in (
        "_detect_project_dir",
        "ensure_data_home",
        "_setup_cli_logging",
        "_lazy_command",
    ):
        monkeypatch.setattr(
            cli, writer, lambda *args: pytest.fail("entered the normal setup prologue")
        )
    cli.main()
    shown = capsys.readouterr().out
    assert "2. Workstation" in shown and "Restored 7 memory records" in shown
    assert "id-2" not in shown and str(setup.target) not in shown
    assert setup.target.is_dir() and not list(setup.home.iterdir())


@pytest.mark.parametrize(
    "denial",
    [
        "stdin",
        "stdout",
        "sandbox",
        "confinement",
        "session",
        "broken-identity",
        "protected",
        "workload",
        "policy",
        "no-login",
        "unmarked-login",
        "expired",
        "rejected-refresh",
    ],
)
def test_denied_before_any_cloud_call(denial, setup, monkeypatch):
    if denial in {"stdin", "stdout"}:
        monkeypatch.setattr(getattr(picker.sys, denial), "isatty", lambda: False)
    elif denial == "sandbox":
        monkeypatch.setattr(picker.sandbox_launch_mark, "launched_in_sandbox", lambda: True)
    elif denial == "confinement":
        monkeypatch.setattr(picker, "agent_confinement_evidence", lambda: "confined")
    elif denial in {"session", "broken-identity", "protected"}:
        identities = {
            "session": OwnIdentity(session_key="agent"),
            "broken-identity": OwnIdentity(failed=True),
            "protected": OwnIdentity(source=SOURCE_PROTECTED),
        }
        monkeypatch.setattr(picker, "resolve_own_identity", lambda: identities[denial])
    elif denial == "workload":
        monkeypatch.setattr(picker.workload_identity, "active", lambda: True)
    elif denial == "policy":
        monkeypatch.setattr(
            picker, "boot_platform", Mock(side_effect=ValueError("private diagnostic"))
        )
    elif denial == "no-login":
        setup.store.resolve.return_value = None
    elif denial == "unmarked-login":
        setup.store.signin_generation.return_value = ""
    elif denial == "expired":
        setup.store.resolve.return_value.is_usable.return_value = False
    else:
        setup.store.refresh_rejected_strict.return_value = object()
    with pytest.raises(SystemExit) as refused:
        picker.restore_memory("new-home")
    assert "private diagnostic" not in str(refused.value)
    setup.remote.list_instances.assert_not_called()
    setup.remote.restore_instance.assert_not_called()
    assert not setup.target.exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("save_fails", [False, True], ids=["saved", "vault-write-failed"])
async def test_restore_requires_dashboard_login_to_finish(setup, monkeypatch, save_fails):
    from test_kas_login_api import _FakeRequest
    from test_kas_login_profile_choice import _START, _three_profiles, _token
    from test_kas_login_service import _begin_oidc, _FakeResp, _service

    from kiro_crew.auth.store import TokenStore, TokenStoreError
    from kiro_crew.dashboard.handlers import kas_login
    from kiro_crew.memory_cloud_sync import restore_live

    # Use a fresh reader of the same on-disk vault, as a separate terminal would.
    monkeypatch.setattr(picker, "default_token_store", lambda: TokenStore(setup.home))
    setup.remote.list_instances.return_value = {}
    setup.remote._login = AsyncMock()
    responses = [_FakeResp(400, {"error": "authorization_pending"}), _token(), *_three_profiles()]
    service, _ = _service(setup.home, responses)
    monkeypatch.setattr(kas_login, "_audit", AsyncMock())
    begun = await _begin_oidc(service, monkeypatch, "idc", start_url=_START)

    async def poll(**fields):
        request = _FakeRequest(service, {"login_id": begun["login_id"], **fields})
        response = await kas_login.api_kas_login_poll(request)
        assert response.status == 200
        return json.loads(response.text)

    async def assert_refused():
        assert TokenStore(setup.home).resolve() is None
        with pytest.raises(SystemExit, match="Sign in with"):
            picker.restore_memory("new-home")
        with pytest.raises(restore_live.LoadRefused) as denied:
            await restore_live._pinned_login()
        assert denied.value.code == "not_signed_in"
        setup.remote._login.assert_not_awaited()
        setup.remote.list_instances.assert_not_called()
        setup.remote.restore_instance.assert_not_called()
        assert not setup.target.exists()

    try:
        assert (await poll())["status"] == "pending"
        await assert_refused()
        choice = await poll()
        assert choice["status"] == "choose_profile"
        await assert_refused()  # The service now has a token, but only in memory.
        if save_fails:
            monkeypatch.setattr(service._store, "save", Mock(side_effect=TokenStoreError()))
        result = await poll(profile_arn=choice["selected"])
        generation = TokenStore(setup.home).signin_generation()
        assert generation  # The generation moves even when the following save fails.
        if save_fails:
            assert result == {"status": "error", "code": "token_store_failed"}
            await assert_refused()
        else:
            assert result["status"] == "authorized"
            picker.restore_memory("new-home")
            setup.remote.list_instances.assert_called_once_with()
            assert (await restore_live._pinned_login())[0] == generation
            setup.remote._login.assert_awaited_once_with()
    finally:
        await service.close()


@pytest.mark.parametrize("name", ["signed-in", "../new", "a/b", "", "AUX", "new-home"])
def test_existing_or_unusable_destination_never_lists(setup, name):
    setup.target.mkdir()  # Even an empty directory is already claimed.
    with pytest.raises(SystemExit):
        picker.restore_memory(name)
    setup.remote.list_instances.assert_not_called()
    assert setup.target.is_dir()


@pytest.mark.skipif(os.name == "nt", reason="POSIX mode and symlink boundary")
@pytest.mark.parametrize(
    "kind", ["dangling-link", "foreign-owner", "writable-parent", "nonprivate-home"]
)
def test_untrusted_paths_never_list(setup, kind, monkeypatch):
    if kind == "dangling-link":
        setup.target.symlink_to(setup.target.with_name("missing"))
    elif kind == "foreign-owner":
        monkeypatch.setattr(os, "geteuid", lambda: setup.home.stat().st_uid + 1)
    elif kind == "writable-parent":
        setup.home.parent.chmod(0o770)
    else:
        setup.home.chmod(0o755)
    with pytest.raises(SystemExit):
        picker.restore_memory("new-home")
    setup.remote.list_instances.assert_not_called()


@pytest.mark.parametrize(
    "change", ["switched", "signed-out", "claimed", "cancel", "bad-choice", "eof", "interrupt"]
)
def test_no_restore_after_prompt_without_same_authorized_choice(change, setup, monkeypatch):
    def answer(_):
        if change == "switched":
            setup.store.signin_generation.return_value = "other"
        if change == "signed-out":
            setup.store.resolve.return_value = None
        if change == "claimed":
            setup.target.mkdir()
            (setup.target / "gateway.lock").touch()
        if change == "eof":
            raise EOFError
        if change == "interrupt":
            raise KeyboardInterrupt
        return {"cancel": "", "bad-choice": "id-1"}.get(change, "1")

    monkeypatch.setattr("builtins.input", answer)
    if change == "cancel":
        picker.restore_memory("new-home")
    else:
        with pytest.raises(SystemExit):
            picker.restore_memory("new-home")
    setup.remote.list_instances.assert_called_once_with()
    setup.remote.restore_instance.assert_not_called()
    assert (setup.target / "gateway.lock").exists() == (change == "claimed")


def test_empty_listing_does_not_initialize_a_new_instance(setup, capsys):
    setup.remote.list_instances.return_value = {}
    picker.restore_memory("new-home")
    assert "No Crew memory backups" in capsys.readouterr().out
    setup.remote.restore_instance.assert_not_called()
    assert not setup.target.exists()


def test_cloud_diagnostics_and_unsafe_labels_do_not_reach_terminal(setup, monkeypatch, capsys):
    setup.remote.list_instances.return_value = {
        "opaque-id": "https://service.invalid/private?token=SECRET",
        "another-id": "/home/user/file",
        "third-id": "a\x1b[2J",
    }
    setup.remote.restore_instance.side_effect = RuntimeError(
        "/secret https://service.invalid/private?token=SECRET"
    )
    monkeypatch.setattr("builtins.input", lambda _: "1")
    with pytest.raises(SystemExit) as error:
        picker.restore_memory("new-home")
    output = capsys.readouterr().out + str(error.value)
    assert output.count("Unnamed instance") == 3
    for private in ("opaque-id", "/home/user", "https://", "SECRET", "/secret", "\x1b"):
        assert private not in output


def test_other_setup_flags_refused_before_listing(setup, monkeypatch):
    monkeypatch.setattr(
        sys, "argv", ["kirocrew", "setup", "--restore-memory", "new-home", "--clean"]
    )
    with pytest.raises(SystemExit) as refused:
        cli.main()
    assert refused.value.code == 2
    setup.remote.list_instances.assert_not_called()
    assert not setup.target.exists()


def test_same_named_instances_remain_distinguishable(setup, monkeypatch, capsys):
    left, right = "a" * 32, "b" * 32
    setup.remote.list_instances.return_value = {left: "Laptop", right: "Laptop"}
    monkeypatch.setattr("builtins.input", lambda _: "2")
    picker.restore_memory("new-home")
    output = capsys.readouterr().out
    assert f"Laptop ({left})" in output and f"Laptop ({right})" in output
    setup.remote.restore_instance.assert_called_once_with(right, destination=setup.target)


def test_a_caller_that_must_not_wait_is_refused_while_the_vault_lock_is_held(tmp_path):
    """The sign-out lock of a real store: a holder makes the non-waiting form answer
    at once, without running the action, and the lock is free again afterwards."""
    from kiro_crew.auth.store import TokenStore

    store = TokenStore(tmp_path)
    ran: list[str] = []
    seen: list[bool] = []

    store.with_signout_lock(
        lambda: seen.append(store.try_with_signout_lock(lambda: ran.append("held")))
    )

    assert seen == [False] and ran == []
    assert store.try_with_signout_lock(lambda: ran.append("free")) is True
    assert ran == ["free"]
    # Released: the waiting form is not left behind a lock nobody holds.
    store.with_signout_lock(lambda: ran.append("again"))
    assert ran == ["free", "again"]


def test_the_owner_check_without_waiting_refuses_a_held_vault_as_in_progress(setup):
    setup.store.try_with_signout_lock.return_value = False
    action = Mock()

    with pytest.raises(picker._Refused) as refused:
        picker._as_signed_in_owner(setup.store, action, wait=False)

    assert refused.value.code == "in_progress"
    action.assert_not_called()
    setup.store.with_signout_lock.assert_not_called()


def test_a_host_that_cannot_restore_is_told_so_before_anything_is_listed(
    setup, monkeypatch, capsys
) -> None:
    """Windows, where publication has no form: the command says so first, and neither
    reads the sign-in nor lists a backup the owner could never restore."""
    from kiro_crew.memory_cloud_sync import control

    monkeypatch.setattr(control, "host_can_restore", lambda: False)
    monkeypatch.setattr(picker, "peek_data_home", lambda: pytest.fail("inspected the home"))
    monkeypatch.setattr("builtins.input", lambda _: pytest.fail("asked for a choice"))

    with pytest.raises(SystemExit) as stopped:
        picker.restore_memory("new-home")

    assert "not available on this operating system" in str(stopped.value)
    assert "sign-in" not in str(stopped.value)
    setup.remote.list_instances.assert_not_called()
    setup.remote.restore_instance.assert_not_called()
    setup.store.with_signout_lock.assert_not_called()
    assert not setup.target.exists() and capsys.readouterr().out == ""


@pytest.mark.parametrize(
    "refused, named",
    [("sync_off", "memory.cloud_sync_enabled"), ("sync_forbidden", "security policy")],
)
def test_a_crew_with_account_sync_off_restores_nothing_and_lists_nothing(
    setup, monkeypatch, refused, named
) -> None:
    from kiro_crew.memory_cloud_sync import control

    asked: list[str] = []

    def refusal(*, audit_tool=""):
        asked.append(audit_tool)
        return refused

    monkeypatch.setattr(control, "refusal", refusal)
    monkeypatch.setattr("builtins.input", lambda _: pytest.fail("asked for a choice"))

    with pytest.raises(SystemExit) as stopped:
        picker.restore_memory("new-home")

    assert named in str(stopped.value) and "Nothing was restored" in str(stopped.value)
    assert asked == ["memory_restore_cli"]
    setup.remote.list_instances.assert_not_called()
    setup.store.with_signout_lock.assert_not_called()
    assert not setup.target.exists()


@pytest.mark.skipif(os.name == "nt", reason="the restore itself publishes under POSIX checks")
@pytest.mark.parametrize(
    "how, named",
    [("setting", "memory.cloud_sync_enabled"), ("policy", "security policy")],
)
def test_sync_turned_off_while_the_picker_is_open_starts_no_download(
    real_restore, setup, monkeypatch, capsys, how, named
) -> None:
    """The restore module itself runs under the picker; only the call function is a fake.

    The list is fetched and shown. The owner turns sync off (or a policy forbids it)
    before choosing. The choice then sends nothing: no owner check, no Files session,
    no snapshot, and the command ends with the sentence its entry check gives.
    """
    from memory_cloud_sync_helpers import refuse_sync

    from kiro_crew.apps import kiro_calls
    from kiro_crew.memory_cloud_sync import records, restore_remote

    (setup.home / "config.json").write_text("{}", encoding="utf-8")
    monkeypatch.setitem(sys.modules, "kiro_crew.memory_cloud_sync.restore", real_restore)
    login = restore_remote.RestoreRemote()
    login._signed = kiro_calls.SignedCall(
        "https://kiro.example", {"Authorization": "Bearer synthetic"}, rejected="synthetic"
    )
    login._origin, login._token_type = "https://files.example", "SSO_OIDC"

    async def from_login(cls):
        return login

    monkeypatch.setattr(restore_remote.RestoreRemote, "from_login", classmethod(from_login))
    source = "c" * 32
    row = records.instance_input(source, "Laptop", host="host", version="1", synced_at=123)
    listed = {**row, "memoryId": row["clientToken"], "status": "active"}
    sent: list[str] = []

    async def call(operation, payload, *, signed=None, upstream=None):
        sent.append(operation)
        return {"memories": [listed]} if operation == "ListMemories" else {}

    monkeypatch.setattr(kiro_calls, "call_kiro_as_crew", call)
    monkeypatch.setattr(
        restore_remote.aiohttp, "ClientSession", lambda **_: pytest.fail("a download began")
    )

    def choose(_prompt: str) -> str:
        refuse_sync(monkeypatch, setup.home, how)
        return "1"

    monkeypatch.setattr("builtins.input", choose)

    with pytest.raises(SystemExit) as stopped:
        picker.restore_memory("new-home")

    assert "1. Laptop" in capsys.readouterr().out, "the list was shown before the change"
    assert named in str(stopped.value) and "Nothing was restored" in str(stopped.value)
    assert sent == ["ListMemories"], "nothing was sent after the owner turned sync off"
    assert not setup.target.exists()
    assert not list(setup.home.parent.glob(".crew-restore-*"))
