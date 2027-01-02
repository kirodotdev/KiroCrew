"""The managed-environment launch engine against a fake service, box and registry."""

from __future__ import annotations

import re
import threading
from dataclasses import replace
from typing import Any

import pytest
from managed_env_fake_box import FakeBox, FakeRegistry
from managed_env_fake_service import FakeService

from kiro_crew.cloud.launch_job import RegistrationUnavailable
from kiro_crew.config import KiroCrewConfig
from kiro_crew.managed_env import PROVISIONER_ID
from kiro_crew.managed_env import engine as engine_mod
from kiro_crew.managed_env import remote
from kiro_crew.managed_env.client import Credential, SandboxClient
from kiro_crew.managed_env.engine import SandboxEngineError, SandboxLaunchEngine
from kiro_crew.managed_env.guard import SandboxGuard
from kiro_crew.managed_env.settings import LaneSettings
from kiro_crew.platform import build_default_context
from kiro_crew.platform import context as context_mod
from kiro_crew.platform import set_context
from kiro_crew.platform.context import LOG_WITHHELD_PLACEHOLDER, PlatformCompositionError
from kiro_crew.platform.defaults import DefaultCredentialPolicy
from kiro_crew.security import redact
from kiro_crew.security.redaction_structured.checks import base62_crc32
from kiro_crew.testing.synthetic_credentials import synth

TAG = "kc-0a1b2c"


def _settings(endpoint: str, **over) -> LaneSettings:
    base = dict(
        endpoint=endpoint,
        ssh_region="ex-test-1",
        kas_endpoint="https://runtime.example.com",
        kas_control_plane_endpoint="https://control.example.com",
        kas_region="ex-test-1",
        box_token_path="/var/example/token",
        box_env_drop=("EXAMPLE_TOKEN",),
    )
    return LaneSettings(**{**base, **over})


@pytest.fixture
def svc():
    f = FakeService()
    yield f
    f.close()


@pytest.fixture
def world(svc, tmp_path):
    lane: dict[str, Any] = {"settings": _settings(svc.endpoint), "shipped": True, "ssh_block": True}
    clock = {"t": 1_000_000.0}

    def sleep(s):
        clock["t"] += s

    client = SandboxClient(
        lambda: Credential("tok", "a"),
        SandboxGuard(tmp_path / "state", now=lambda: clock["t"]),
        settings=lambda: lane["settings"],
        sleep=sleep,
    )
    box, reg = FakeBox(), FakeRegistry()
    engine = SandboxLaunchEngine(
        client=client,
        registry_factory=lambda: reg,
        run=box,
        settings=lambda: lane["settings"],
        sleep=lambda s: None,
        machine_shipped=lambda: lane["shipped"],
        ssh_block=lambda: lane["ssh_block"],
    )
    return engine, box, reg, lane


def _launch(engine):
    engine.preflight("crew-a", "")
    host = engine.provision(tag=TAG, profile="crew-a")
    handle = engine.begin_signin(instance_id=host, profile="crew-a", region="")
    assert handle.already_logged_in and handle.error == "" and handle.wait(threading.Event())
    engine.register(instance_id=host, tag=TAG, profile="crew-a", region="")
    return host


def _run_all(svc):
    for row in svc.sandboxes.values():
        row["status"] = "RUNNING"


def test_a_launch_creates_installs_signs_in_and_registers(world, svc):
    engine, box, reg, _ = world
    svc.answer("GetSandbox", 200, {"execEnvironmentId": "env-001", "status": "RUNNING"})
    host = _launch(engine)
    assert host == "crew-sbx-env-001"
    assert svc.sandboxes["env-001"]["displayName"] == f"crew-a-{TAG}"
    assert box.steps() == [
        "install",
        "machine-config",
        "hook-write",
        "whoami",
        "hook-run",
        "health",
    ]
    (row,) = reg.list()
    assert (row.name, row.ssh_host, row.provisioner_id) == ("crew-a", host, PROVISIONER_ID)
    assert row.remote_bin == remote.WRAPPER


def test_a_missing_setting_is_refused_by_name_before_any_call(world, svc):
    engine, box, _, lane = world
    lane["settings"] = LaneSettings(endpoint=svc.endpoint)
    with pytest.raises(SandboxEngineError) as ei:
        engine.preflight("crew-a", "")
    assert ei.value.code == "not_configured"
    for key in ("managed_env_ssh_region", "managed_env_kas_endpoint", "managed_env_box_token_path"):
        assert key in str(ei.value)
    with pytest.raises(SandboxEngineError):
        engine.provision(tag=TAG, profile="crew-a")
    assert svc.requests == [] and box.scripts == []
    assert engine.teardown(tag=TAG, profile="crew-a", region="") is True  # nothing was made


def test_a_bad_crew_name_is_refused(world, svc):
    engine, *_ = world
    with pytest.raises(SandboxEngineError) as ei:
        engine.preflight("Bad Name", "")
    assert ei.value.code == "bad_crew_name"


@pytest.mark.parametrize("step", ["install", "machine-config", "hook-write"])
def test_a_failed_install_step_deletes_the_environment_by_its_id(world, svc, step):
    engine, box, *_ = world
    svc.answer("GetSandbox", 200, {"execEnvironmentId": "env-001", "status": "RUNNING"})
    box.fail.add(step)
    with pytest.raises(SandboxEngineError) as ei:
        engine.provision(tag=TAG, profile="crew-a")
    assert ei.value.code == "install_failed" and "could not be installed" in str(ei.value)
    assert svc.ops()[-1] == "DeleteSandbox" and "env-001" not in svc.sandboxes


def test_a_failed_install_names_the_installers_own_line_with_credentials_redacted(
    world, svc, caplog
):
    engine, box, *_ = world
    svc.answer("GetSandbox", 200, {"execEnvironmentId": "env-001", "status": "RUNNING"})
    # A bare GitHub token in the last line, and one behind a header, both scrubbed by the
    # repo's own redactor. Built from parts so the file carries no token-shaped literal;
    # a GitHub token is only one with its CRC32 tail.
    body = "Zq8vN3tLm0Rx5Yb2Kc7Wd1Hf4Pj6Ga"
    secret = "ghp" + "_" + body + base62_crc32(body)
    header = "Bearer " + "sk8Qw2Er4Ty6Ui8Op0As2Df4Gh6Jk8Lz0Xc2Vb4"
    cause = "kirocrew-install: installing the wheel into /projects/.crew/home-venv failed."
    stdout = "".join(f"progress {i}\n" for i in range(40)) + "Resolving the wheel\n"
    stderr = f"> Authorization: {header}\ncurl: (22) retry with {secret}\n{cause}\n"

    def run(host, script, **kw):
        if box.step_of(script) == "install":
            return remote.RemoteResult(1, stdout, stderr)
        return box(host, script, **kw)

    engine._run = run
    with caplog.at_level("WARNING", logger="kiro_crew.managed_env.engine"):
        with pytest.raises(SandboxEngineError) as ei:
            engine.provision(tag=TAG, profile="crew-a")
    message = str(ei.value)
    assert "install exit 1: " in message and cause in message
    logged = caplog.text
    assert cause in logged and "Resolving the wheel" in logged and "progress 0\n" not in logged
    assert "(install exit 1: curl: (22) retry with [REDACTED" in message
    for value in (secret, header.split()[1]):
        assert value not in message and value not in logged
    assert svc.ops()[-1] == "DeleteSandbox"


@pytest.mark.parametrize("terminated", [True, False], ids=["terminated", "unterminated"])
def test_a_failed_install_redacts_a_private_key_before_taking_the_tail(
    world, svc, caplog, terminated
):
    engine, box, *_ = world
    svc.answer("GetSandbox", 200, {"execEnvironmentId": "env-001", "status": "RUNNING"})
    body = [synth(64, seed=i) for i in range(25)]
    end = ["-" * 5 + "END " + "PRIVATE KEY" + "-" * 5] if terminated else []
    # Unterminated, the last body line is the error's fallback cause line.
    stderr = "\n".join(["-" * 5 + "BEGIN " + "PRIVATE KEY" + "-" * 5, *body, *end])

    def run(host, script, **kw):
        if box.step_of(script) == "install":
            return remote.RemoteResult(1, "", stderr)
        return box(host, script, **kw)

    engine._run = run
    with caplog.at_level("WARNING", logger="kiro_crew.managed_env.engine"):
        with pytest.raises(SandboxEngineError) as ei:
            engine.provision(tag=TAG, profile="crew-a")
    message = str(ei.value)
    logged = caplog.text
    assert ei.value.code == "install_failed" and "install exit 1" in message
    for line in body:
        assert line not in message and line not in logged
    assert "[REDACTED: credential]" in logged
    assert svc.ops()[-1] == "DeleteSandbox"


def test_a_failed_step_hands_its_output_to_the_launch_card(world, svc):
    """The environment is deleted next, so the error carries what the step printed;
    ``run_launch`` keeps it on the job as ``failure_log``."""
    engine, *_ = world
    svc.answer("GetSandbox", 200, {"execEnvironmentId": "env-001", "status": "RUNNING"})
    engine._run = lambda *a, **kw: remote.RemoteResult(
        1, "python=/usr/bin/python3", "curl: (6) no host"
    )
    with pytest.raises(SandboxEngineError) as ei:
        engine.provision(tag=TAG, profile="crew-a")
    assert ei.value.code == "install_failed"
    assert ei.value.failure_log.splitlines() == ["python=/usr/bin/python3", "curl: (6) no host"]


@pytest.fixture
def failed_step_output(world, svc, caplog):
    engine, *_ = world
    svc.answer("GetSandbox", 200, {"execEnvironmentId": "env-001", "status": "RUNNING"})

    def fail(stdout="", stderr=""):
        engine._run = lambda *args, **kwargs: remote.RemoteResult(1, stdout, stderr)
        with caplog.at_level("WARNING", logger="kiro_crew.managed_env.engine"):
            with pytest.raises(SandboxEngineError) as ei:
                engine.provision(tag=TAG, profile="crew-a")
        (record,) = [r for r in caplog.records if r.name == "kiro_crew.managed_env.engine"]
        assert ei.value.code == "install_failed"
        assert svc.ops()[-1] == "DeleteSandbox"
        return str(ei.value), record.getMessage()

    return fail


@pytest.mark.parametrize("stream", ["stdout", "stderr"])
@pytest.mark.parametrize("line_count", [1, 25])
def test_a_failed_step_bounds_each_logged_line(failed_step_output, stream, line_count):
    line_chars = 1024 * 1024 if line_count == 1 else 1000
    line = "progress " * (line_chars // len("progress "))
    _, logged = failed_step_output(**{stream: "\n".join([line] * line_count)})
    block = logged.split("last output:\n", 1)[1]
    marker = " [truncated]"
    # The fallback keeps the regression an output assertion on an engine without the bound.
    limit = getattr(engine_mod, "LOG_LINE_CHARS", 400)
    assert len(block) <= engine_mod.TAIL_LINES * (limit + len(marker) + 1)
    assert len(block.splitlines()) == min(line_count, engine_mod.TAIL_LINES)
    assert all(len(part) <= limit + len(marker) for part in block.splitlines())
    assert all(part.endswith(marker) for part in block.splitlines())
    prefix = logged.split("last output:\n", 1)[0] + "last output:\n"
    assert len(logged) <= len(prefix) + engine_mod.TAIL_LINES * (limit + len(marker) + 1)


@pytest.mark.parametrize("stream", ["stdout", "stderr"])
def test_a_failed_step_applies_the_installed_credential_policy(failed_step_output, stream):
    secret = "EXTRA-CREDENTIAL-ONLY"
    assert redact(secret) == secret

    class Policy(DefaultCredentialPolicy):
        def redact(self, text):
            return re.sub(re.escape(secret), "[REDACTED: extra]", super().redact(text))

    set_context(replace(build_default_context(KiroCrewConfig()), credentials=Policy()))
    message, logged = failed_step_output(**{stream: f"ERROR: {secret}"})
    for output in (message, logged):
        assert secret not in output
        assert "[REDACTED: extra]" in output


@pytest.mark.parametrize("stream", ["stdout", "stderr"])
def test_a_failed_step_withholds_output_when_policy_composition_fails(failed_step_output, stream):
    secret = "EXTRA-CREDENTIAL-ONLY"

    class Policy(DefaultCredentialPolicy):
        def redact(self, text):
            raise PlatformCompositionError("credential policy could not be composed")

    set_context(replace(build_default_context(KiroCrewConfig()), credentials=Policy()))
    message, logged = failed_step_output(**{stream: f"ERROR: {secret}"})
    for output in (message, logged):
        assert secret not in output
        assert LOG_WITHHELD_PLACEHOLDER in output


@pytest.mark.parametrize("stream", ["stdout", "stderr"])
def test_a_failed_step_withholds_output_when_no_context_can_be_composed(
    failed_step_output, monkeypatch, stream
):
    secret = "EXTRA-CREDENTIAL-" + synth(20, seed=44757)
    assert redact(secret) == secret
    context_mod.reset_context()
    assert context_mod.installed_context() is None

    def cannot_compose():
        raise PlatformCompositionError("credential policy could not be composed")

    monkeypatch.setattr(context_mod, "current_context", cannot_compose)
    message, logged = failed_step_output(**{stream: f"ERROR: {secret}"})
    for output in (message, logged):
        assert secret not in output
        assert LOG_WITHHELD_PLACEHOLDER in output


def test_an_environment_that_never_runs_is_deleted(world, svc):
    engine, box, *_ = world
    svc.answer("GetSandbox", 200, {"execEnvironmentId": "env-001", "status": "FAILED"})
    with pytest.raises(SandboxEngineError) as ei:
        engine.provision(tag=TAG, profile="crew-a")
    assert ei.value.code == "not_running"
    assert "env-001" not in svc.sandboxes and box.scripts == []


def test_a_create_at_the_cap_says_so(world, svc):
    engine, *_ = world
    svc.answer("CreateSandbox", 429, {"__type": "x#ServiceQuotaExceededException"})
    with pytest.raises(SandboxEngineError) as ei:
        engine.provision(tag=TAG, profile="crew-a")
    assert ei.value.code == "quota"
    # nothing was created, so the core's rollback must not say it removed something
    assert engine.resource_exists(tag=TAG, profile="crew-a", region="") is False
    assert engine.resource_exists(tag="kc-other", profile="crew-a", region="") is True


@pytest.mark.parametrize(
    "account, hook, want",
    [
        ("user", "started", "signin"),
        ("machine", "not_machine", "register"),
        ("machine", "failed", "register"),
    ],
)
def test_a_box_not_on_machine_mode_stops_with_a_line(world, svc, account, hook, want):
    engine, box, *_ = world
    svc.answer("GetSandbox", 200, {"execEnvironmentId": "env-001", "status": "RUNNING"})
    box.account, box.hook = account, hook
    host = engine.provision(tag=TAG, profile="crew-a")
    handle = engine.begin_signin(instance_id=host, profile="crew-a", region="")
    if want == "signin":
        assert not handle.already_logged_in and "machine" in handle.error
        return
    with pytest.raises(RegistrationUnavailable):
        engine.register(instance_id=host, tag=TAG, profile="crew-a", region="")


def test_another_identity_is_refused_at_preflight_and_at_sign_in(world, svc):
    from kiro_crew.cloud.launch_job import _check_signin_target_supported
    from kiro_crew.cloud.login_target import KiroLoginTarget

    engine, box, *_ = world
    target = KiroLoginTarget(
        license="pro", start_url="https://example.awsapps.com/start", region="ex-test-1"
    )
    assert engine.login_target_refusal(KiroLoginTarget()) == ""
    assert engine.login_target_refusal(None) == ""
    assert "machine sign-in" in engine.login_target_refusal(target)
    job = type("J", (), {"login_target": target, "provider_id": PROVISIONER_ID})()
    with pytest.raises(RuntimeError, match="cannot sign in as"):
        _check_signin_target_supported(engine, job)
    # a sign-in retry that reaches the handle is refused there too, with no ssh call
    svc.answer("GetSandbox", 200, {"execEnvironmentId": "env-001", "status": "RUNNING"})
    host = engine.provision(tag=TAG, profile="crew-a")
    ran = len(box.scripts)
    handle = engine.begin_signin(instance_id=host, profile="crew-a", region="", login_target=target)
    assert not handle.already_logged_in and "machine sign-in" in handle.error
    assert len(box.scripts) == ran


def test_a_gateway_that_never_answers_stops_register(world, svc, monkeypatch):
    engine, box, *_ = world
    svc.answer("GetSandbox", 200, {"execEnvironmentId": "env-001", "status": "RUNNING"})
    box.healthy = False
    monkeypatch.setattr(remote, "PROBE_UP_TO_SECS", 0)
    host = engine.provision(tag=TAG, profile="crew-a")
    with pytest.raises(RegistrationUnavailable) as ei:
        engine.register(instance_id=host, tag=TAG, profile="crew-a", region="")
    assert "did not answer" in str(ei.value)


@pytest.mark.parametrize(
    "listed, confirmed", [("absent", True), ("DELETED", True), ("DELETING", False)]
)
def test_teardown_deletes_unfinished_ledger_ids_and_removes_nothing(world, svc, listed, confirmed):
    engine, box, reg, _ = world
    svc.answer("GetSandbox", 200, {"execEnvironmentId": "env-001", "status": "RUNNING"})
    _launch(engine)
    other = svc.add("RUNNING", f"crew-b-{TAG}")  # another client's environment, same tag
    if listed != "absent":
        svc.answer(
            "ListSandboxes",
            200,
            {"sandboxes": [{"execEnvironmentId": "env-001", "status": listed}]},
        )
    assert engine.teardown(tag=TAG, profile="crew-a", region="") is confirmed
    assert other in svc.sandboxes and "env-001" not in svc.sandboxes
    assert svc.ops().count("DeleteSandbox") == 1 and svc.ops()[-1] == "ListSandboxes"
    # It removes nothing: the Remote Crew row and the ledger row both stay.
    assert len(reg.list()) == 1
    (row,) = engine.client._guard.ledger()
    assert row["execEnvironmentId"] == "env-001" and "deletedAt" in row
    # A retry sends no second Delete for an id whose Delete was accepted.
    engine.teardown(tag=TAG, profile="crew-a", region="")
    assert svc.ops().count("DeleteSandbox") == 1


def test_a_refused_fresh_delete_is_not_confirmed(world, svc):
    engine, box, reg, _ = world
    svc.answer("GetSandbox", 200, {"execEnvironmentId": "env-001", "status": "RUNNING"})
    _launch(engine)
    svc.answer("DeleteSandbox", 500, {})
    assert engine.teardown(tag=TAG, profile="crew-a", region="") is False


def test_a_failed_list_stops_preflight(world, svc):
    engine, *_ = world
    svc.answer("ListSandboxes", 500, {})
    with pytest.raises(SandboxEngineError):
        engine.preflight("crew-a", "")


def test_register_updates_an_existing_row_for_the_same_box(world, svc):
    engine, box, reg, _ = world
    reg.add(name="old", ssh_host="crew-sbx-env-001", provisioner_id="")
    engine.register(instance_id="crew-sbx-env-001", tag=TAG, profile="crew-a", region="")
    (row,) = reg.list()
    assert row.name == "old" and row.provisioner_id == PROVISIONER_ID
    with pytest.raises(RegistrationUnavailable):
        engine.register(instance_id="not-an-alias", tag=TAG, profile="crew-a", region="")


def test_an_unreadable_ledger_deletes_nothing(world, svc):
    engine, *_ = world
    (engine.client._guard._dir / "ledger.json").write_text("{", encoding="utf-8")
    assert engine.teardown(tag=TAG, profile="crew-a", region="") is False
    assert svc.requests == []


def test_the_shared_client_is_one_per_gateway(monkeypatch, tmp_path):
    import kiro_crew.managed_env.engine as eng

    monkeypatch.setattr(eng, "_state_dir", lambda: tmp_path / "state")
    monkeypatch.setattr(eng, "_shared", None)
    assert eng.shared_client() is eng.shared_client()
    assert SandboxLaunchEngine().client is eng.shared_client()


@pytest.mark.parametrize(
    "missing, code", [("shipped", "no_machine_mode"), ("ssh_block", "ssh_config_missing")]
)
def test_preflight_refuses_before_any_create(world, svc, missing, code):
    engine, box, _, lane = world
    lane[missing] = False
    with pytest.raises(SandboxEngineError) as ei:
        engine.preflight("crew-a", "")
    assert ei.value.code == code
    assert "CreateSandbox" not in svc.ops() and box.scripts == []


def test_a_passing_outage_while_starting_costs_a_read_not_the_launch(world, svc):
    engine, *_ = world
    svc.answer("GetSandbox", 503, {})
    svc.answer("GetSandbox", 200, {"execEnvironmentId": "env-001", "status": "RUNNING"})
    assert engine.provision(tag=TAG, profile="crew-a") == "crew-sbx-env-001"


def test_the_cleanup_delete_is_sent_inside_the_backoff(world, svc, monkeypatch):
    engine, *_ = world
    svc.answer("GetSandbox", 200, {"execEnvironmentId": "env-001", "status": "RUNNING"})

    def install_fails_during_an_outage(host, cell):
        engine.client._guard.note_reply("ListSandboxes", 503, "", "a")
        raise RuntimeError("install")

    monkeypatch.setattr(engine, "_install", install_fails_during_an_outage)
    with pytest.raises(SandboxEngineError):
        engine.provision(tag=TAG, profile="crew-a")
    assert "env-001" not in svc.sandboxes


def test_a_create_reply_with_no_id_is_not_read_as_nothing_made(world, svc):
    engine, *_ = world
    svc.answer("CreateSandbox", 200, {"status": "PENDING"})
    with pytest.raises(SandboxEngineError):
        engine.provision(tag=TAG, profile="crew-a")
    # nothing to delete by id, and the rollback must not report the launch as clean
    assert engine.teardown(tag=TAG, profile="crew-a", region="") is False


@pytest.mark.parametrize("kind", ["no_token", "not_configured"])
def test_an_unsent_create_confirms_nothing_was_made(world, svc, monkeypatch, kind):
    engine, box, _, _ = world
    engine.preflight("crew-a", "")
    if kind == "no_token":
        monkeypatch.setattr(engine.client, "_credential", lambda: Credential(""))
    else:
        monkeypatch.setattr(engine.client, "_settings", lambda: LaneSettings())
    with pytest.raises(SandboxEngineError) as ei:
        engine.provision(tag=TAG, profile="crew-a")
    assert ei.value.code == kind
    assert svc.ops() == ["ListSandboxes"] and box.scripts == []
    assert engine.client._guard.ledger() == []
    assert engine.resource_exists(tag=TAG, profile="crew-a", region="") is False
    assert engine.teardown(tag=TAG, profile="crew-a", region="") is True


@pytest.mark.parametrize("kind", ["unreachable", "bad_reply", "unknown"])
def test_an_uncertain_create_is_not_confirmed_as_never_created(world, svc, monkeypatch, kind):
    from kiro_crew.managed_env.client import SandboxError

    engine, *_ = world

    def failed_post(*args):
        raise SandboxError("CreateSandbox", kind)

    monkeypatch.setattr(engine.client, "_post", failed_post)
    with pytest.raises(SandboxEngineError) as ei:
        engine.provision(tag=TAG, profile="crew-a")
    assert ei.value.code == kind
    assert svc.requests == []
    assert engine.resource_exists(tag=TAG, profile="crew-a", region="") is True
    assert engine.teardown(tag=TAG, profile="crew-a", region="") is False


# ---- rollback sends as before; a 404 under another sign-in marks nothing ----------------------


@pytest.fixture
def switching(svc, tmp_path):
    """An engine whose sign-in can change mid-launch (``cred["now"]``)."""
    cred = {"now": Credential("tok", "a")}
    client = SandboxClient(
        lambda: cred["now"],
        SandboxGuard(tmp_path / "state"),
        settings=lambda: _settings(svc.endpoint),
        sleep=lambda s: None,
    )
    box, reg = FakeBox(), FakeRegistry()
    engine = SandboxLaunchEngine(
        client=client,
        registry_factory=lambda: reg,
        run=box,
        settings=lambda: _settings(svc.endpoint),
        sleep=lambda s: None,
        machine_shipped=lambda: True,
        ssh_block=lambda: True,
    )
    return engine, box, cred


def _fail_install_and_switch(engine, box, cred, sign_in):
    """The install step fails; the sign-in id changes while it runs."""
    real = engine._run

    def run(host, script, **kw):
        if box.step_of(script) == "install":
            cred["now"] = sign_in
        return real(host, script, **kw)

    engine._run = run
    box.fail.add("install")


def _marked(engine) -> bool:
    (row,) = engine.client._guard.ledger()
    return "deletedAt" in row


def test_a_rollback_under_another_persons_sign_in_marks_nothing(switching, svc):
    """Switched to another person mid-launch: both passes send the Delete, as before; the
    404 marks nothing, so the creator can still manage the environment (row L9)."""
    engine, box, cred = switching
    svc.answer("GetSandbox", 200, {"execEnvironmentId": "env-001", "status": "RUNNING"})
    _fail_install_and_switch(engine, box, cred, Credential("tok", "b"))
    for _ in range(2):
        svc.answer("DeleteSandbox", 404, {"__type": "x#ResourceNotFoundException"})
    with pytest.raises(SandboxEngineError):
        engine.provision(tag=TAG, profile="crew-a")
    assert engine.teardown(tag=TAG, profile="crew-a", region="") is False
    assert svc.ops().count("DeleteSandbox") == 2 and not _marked(engine)
    cred["now"] = Credential("tok", "a")
    assert engine.client.stop_sandbox("env-001")["status"] == "STOPPING"


def test_a_cancel_rollback_under_another_persons_sign_in_marks_nothing(switching, svc):
    """A cancel after provision, under another person's sign-in (row L11)."""
    engine, box, cred = switching
    svc.answer("GetSandbox", 200, {"execEnvironmentId": "env-001", "status": "RUNNING"})
    engine.provision(tag=TAG, profile="crew-a")
    cred["now"] = Credential("tok", "b")
    svc.answer("DeleteSandbox", 404, {"__type": "x#ResourceNotFoundException"})
    assert engine.teardown(tag=TAG, profile="crew-a", region="") is False
    assert not _marked(engine)
    cred["now"] = Credential("tok", "a")
    assert engine.client.stop_sandbox("env-001")["status"] == "STOPPING"


@pytest.mark.parametrize("list_answer", [(503, {}), (200, {"sandboxes": []})], ids=["503", "lag"])
def test_a_rollback_after_a_refresh_sends_its_delete_as_before(switching, svc, list_answer):
    """A refresh mid-launch, with the List failing or not listing the new id yet: the
    cleanup Delete goes out as before and reads no List."""
    engine, box, cred = switching
    svc.answer("GetSandbox", 200, {"execEnvironmentId": "env-001", "status": "RUNNING"})
    svc.answer("ListSandboxes", *list_answer)
    _fail_install_and_switch(engine, box, cred, Credential("tok", "a-rotated"))
    with pytest.raises(SandboxEngineError):
        engine.provision(tag=TAG, profile="crew-a")
    assert "env-001" not in svc.sandboxes and _marked(engine)
    assert svc.ops()[-1] == "DeleteSandbox" and "ListSandboxes" not in svc.ops()


def test_a_cancel_rollback_after_a_refresh_sends_its_delete_as_before(switching, svc):
    engine, box, cred = switching
    svc.answer("GetSandbox", 200, {"execEnvironmentId": "env-001", "status": "RUNNING"})
    engine.provision(tag=TAG, profile="crew-a")
    cred["now"] = Credential("tok", "a-rotated")
    assert engine.teardown(tag=TAG, profile="crew-a", region="") is True
    assert "env-001" not in svc.sandboxes and _marked(engine)
    assert svc.ops()[-2:] == ["DeleteSandbox", "ListSandboxes"]
