"""A pod on an attached host never signs in with the machine user's own sign-in.

The machine user has a Kiro Crew of their own: ``~/.kiro/crew`` holds their key and a
pods' key, and a user manager whose environment carries ``KIRO_API_KEY`` (a key they
exported for their own services). A pod there boots from one of two runners:

* ``detached``: the job's own process, whose environment is the confined one
  (``host_pod_job_env.confined``: ``HOME`` inside the host pods folder, the keys dropped);
* ``unit``: a ``systemd --user`` unit, once lingering is on, which boots with the user
  manager's environment: the machine user's real ``HOME`` and whatever that manager holds.

The boot runs the real sign-in path (``pod_sign_in.resolve``, ``build_pod_env``,
``apply_to_env``) with ``HOST_HOME`` the pods' confined data home, as ``pod up`` records it
there. What is pinned: in both runners the pod gets no key of the machine user's when no
key was ever carried and after a ``key_remove``, because the host job records ``none`` for
every pod on an attached host that has no delivered key (``host_pod_job_key``); and the
control that makes that necessary: under ``host`` (or ``api_key`` with no key saved), a unit
pod passes the user manager's ``KIRO_API_KEY`` straight to its gateway.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest
from pod_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _fake_node_toolchain,
    _isolate_pod_host_state,
)

from kiro_crew import pod_host_sign_in
from kiro_crew.cloud import host_pod_job as job_mod
from kiro_crew.cloud import host_pod_job_key as job_key
from kiro_crew.config.loader_credentials import CRED_KIRO_API_KEY, CRED_POD_KIRO_API_KEY
from kiro_crew.pod import runtime as rt
from kiro_crew.pod import sign_in as pod_sign_in
from kiro_crew.pod.config import PodConfig, environment_vars
from kiro_crew.testing.synthetic_credentials import synth

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the attach lane is POSIX")

MACHINE_KEY = "ksk_" + synth(40, seed=41)
MACHINE_POD_KEY = "ksk_" + synth(40, seed=43)
CARRIED_KEY = "ksk_" + synth(40, seed=47)
POD = "fix-login"
RUNNERS = ("detached", "unit")


def _machine(root: Path) -> Path:
    """The machine user's real home, with a Kiro Crew of their own signed in."""
    home = root / "machine-user"
    own = home / ".kiro" / "crew"
    own.mkdir(parents=True)
    (own / ".env").write_text(
        f"{CRED_KIRO_API_KEY}={MACHINE_KEY}\n{CRED_POD_KIRO_API_KEY}={MACHINE_POD_KEY}\n",
        encoding="utf-8",
    )
    (own / "config.json").write_text(json.dumps({"pods": {"sign_in": "api_key"}}))
    return home


def _boot_env(runner: str, home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The environment the pod's boot starts with under *runner*."""
    monkeypatch.delenv("KIROCREW_HOME", raising=False)
    monkeypatch.delenv(CRED_POD_KIRO_API_KEY, raising=False)
    if runner == "unit":
        # The user manager's environment: the real HOME, and the user's own key.
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv(CRED_KIRO_API_KEY, MACHINE_KEY)
    else:
        # The confined job's environment (``detached.child_env`` copies its HOME).
        monkeypatch.setenv("HOME", str(home / "kirocrew-host-pods" / "home"))
        monkeypatch.delenv(CRED_KIRO_API_KEY, raising=False)


def _boot(home: Path, env_data: dict[str, str], tmp_path: Path) -> tuple[str, dict[str, str]]:
    """``(mode, the pod gateway's environment)`` as ``runtime_boot.boot`` builds them."""
    crew = home / "kirocrew-host-pods" / "crew"
    data = {pod_host_sign_in.HOST_HOME_KEY: str(crew), **env_data}
    sign_in = pod_sign_in.resolve(data, data[pod_host_sign_in.HOST_HOME_KEY])
    env = rt.build_pod_env(PodConfig.load(), tmp_path / "pod", 7811, tmp_path, host_home=str(crew))
    pod_sign_in.apply_to_env(env, sign_in)
    return sign_in.mode, env


def _carry(crew: Path) -> None:
    """What a delivered pack leaves in the pods' data home (``host_pod_key.py open``)."""
    assert job_key.save_key(str(crew), CARRIED_KEY) == ""


def _no_machine_key(env: dict[str, str]) -> None:
    text = json.dumps(env)
    assert MACHINE_KEY not in text and MACHINE_POD_KEY not in text
    assert CRED_KIRO_API_KEY not in env


@pytest.mark.parametrize("runner", RUNNERS)
def test_no_key_ever_carried_starts_the_pod_signed_out(runner, tmp_path, monkeypatch) -> None:
    home = _machine(tmp_path)
    _boot_env(runner, home, monkeypatch)
    mode, env = _boot(home, {pod_sign_in.SIGN_IN_KEY: job_key.SIGNED_OUT}, tmp_path)
    assert mode == pod_sign_in.MODE_NONE
    _no_machine_key(env)


@pytest.mark.parametrize("runner", RUNNERS)
def test_after_a_removal_the_pod_starts_signed_out(runner, tmp_path, monkeypatch) -> None:
    home = _machine(tmp_path)
    crew = home / "kirocrew-host-pods" / "crew"
    _carry(crew)
    _boot_env(runner, home, monkeypatch)
    mode, env = _boot(home, {pod_sign_in.SIGN_IN_KEY: "api_key"}, tmp_path)
    assert mode == pod_sign_in.MODE_API_KEY and env[CRED_KIRO_API_KEY] == CARRIED_KEY
    # The removal: the key line goes, and every pod of the job records the signed-out mode.
    monkeypatch.setattr(job_mod, "ROOT", str(home / "kirocrew-host-pods"))
    monkeypatch.setenv("KCHP_CONFINE", "1")
    monkeypatch.setenv("KCHP_LOGIN_PATH", "")
    monkeypatch.setenv(job_mod.BACKEND_ENV, "systemd" if runner == "unit" else "detached")
    monkeypatch.setattr(
        job_mod, "pod_runner", lambda: "systemd" if runner == "unit" else "detached"
    )
    job_mod.write_state(POD, phase="up")
    monkeypatch.setenv("KIROCREW_POD_ENV_DIR", str(home / "unrelated-registry"))
    with monkeypatch.context() as pod_process:
        for k, v in job_mod.pod_env().items():
            pod_process.setenv(k, v)
        cfg = PodConfig.load()
        # The service-manager definition must carry the CLI's registry even when
        # the CLI itself has a confined HOME (as on a launchd host).
        assert environment_vars(cfg)["KIROCREW_POD_ENV_DIR"] == str(cfg.pods_dir)
        rt.write_env_file(cfg, POD, {"PORT": "7811", pod_sign_in.SIGN_IN_KEY: "api_key"})
    assert job_key.remove(job_mod) == {"removed": True, "key_saved": False}
    recorded = rt.read_env_file(cfg, POD)
    assert cfg.pods_dir.is_relative_to(Path(job_mod.ROOT))
    assert recorded == {"PORT": "7811", pod_sign_in.SIGN_IN_KEY: job_key.SIGNED_OUT}
    _boot_env(runner, home, monkeypatch)
    mode, env = _boot(home, recorded, tmp_path)
    assert mode == pod_sign_in.MODE_NONE
    _no_machine_key(env)
    assert CARRIED_KEY not in json.dumps(env)
    # A different pod's later delivery must not sign the old pod back in.
    _carry(crew)
    mode, env = _boot(home, recorded, tmp_path)
    assert mode == pod_sign_in.MODE_NONE
    _no_machine_key(env)
    assert CARRIED_KEY not in json.dumps(env)


def test_under_host_a_unit_pod_would_take_the_user_managers_key(tmp_path, monkeypatch) -> None:
    """Why the job records ``none``: ``host`` changes nothing in the boot's environment, and
    a unit boots with the user manager's, so the machine user's own key would sign it in."""
    home = _machine(tmp_path)
    _boot_env("unit", home, monkeypatch)
    mode, env = _boot(home, {}, tmp_path)
    assert mode == pod_sign_in.MODE_HOST and env[CRED_KIRO_API_KEY] == MACHINE_KEY
    mode, env = _boot(home, {pod_sign_in.SIGN_IN_KEY: "api_key"}, tmp_path)
    assert mode == pod_sign_in.MODE_HOST and env[CRED_KIRO_API_KEY] == MACHINE_KEY


def test_a_unit_pod_booting_while_its_key_is_removed_starts_signed_out(
    tmp_path, monkeypatch
) -> None:
    """The env file still records ``api_key`` when the key line is already gone: the boot
    of an attached host's pod starts signed out instead of taking the user manager's key."""
    from kiro_crew.cloud import host_pod_job_env
    from kiro_crew.pod import runtime_boot

    home = _machine(tmp_path)
    crew = home / "kirocrew-host-pods" / "crew"
    _boot_env("unit", home, monkeypatch)
    monkeypatch.setenv("KIROCREW_POD_UNIT_PREFIX", host_pod_job_env.POD_UNIT_PREFIX)
    cfg = PodConfig.load()
    assert runtime_boot.ATTACHED_UNIT_PREFIX == host_pod_job_env.POD_UNIT_PREFIX
    data = {pod_host_sign_in.HOST_HOME_KEY: str(crew), pod_sign_in.SIGN_IN_KEY: "api_key"}
    sign_in = runtime_boot._boot_sign_in(cfg, data, str(crew))
    env = rt.build_pod_env(cfg, tmp_path / "pod", 7811, tmp_path, host_home=str(crew))
    pod_sign_in.apply_to_env(env, sign_in)
    assert sign_in.mode == pod_sign_in.MODE_NONE
    _no_machine_key(env)


# ── what the host job passes ``pod up`` ──


@pytest.fixture()
def host_job(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(job_mod, "ROOT", str(tmp_path / "kirocrew-host-pods"))
    monkeypatch.setenv("KCHP_CONFINE", "1")
    monkeypatch.setenv("KCHP_LOGIN_PATH", "")
    monkeypatch.setenv(job_mod.BACKEND_ENV, "detached")
    return job_mod


def _up_argv(host_job: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[str]:
    seen: list[list[str]] = []

    def _run(argv: list, **_kw: Any) -> Any:
        seen.append(list(argv))
        return type("Done", (), {"returncode": 0, "stdout": "{}", "stderr": ""})()

    monkeypatch.setattr(host_job, "run", _run)
    choice = {"driver": "installed", "reason": "", "bin": "/opt/kirocrew"}
    monkeypatch.setattr(host_job, "choose_driver", lambda: choice)
    module = tmp_path / "src" / "kiro_crew" / "pod" / "sign_in.py"  # a commit that applies it
    module.parent.mkdir(parents=True, exist_ok=True)
    module.write_text("", encoding="utf-8")
    host_job.up_pod(POD, str(tmp_path), 10**9)
    (up,) = [a for a in seen if a[1:3] == ["pod", "up"]]
    return up


def test_an_up_on_an_attached_host_records_none_without_a_delivered_key(
    host_job, monkeypatch, tmp_path
) -> None:
    up = _up_argv(host_job, monkeypatch, tmp_path)
    assert up[up.index("--sign-in") + 1] == "none"


def test_an_up_with_the_key_delivered_records_api_key(host_job, monkeypatch, tmp_path) -> None:
    _carry(Path(job_key.crew_dir(host_job)))
    host_job.write_state(POD, key_state=job_key.DELIVERED)
    up = _up_argv(host_job, monkeypatch, tmp_path)
    assert up[up.index("--sign-in") + 1] == "api-key"


def test_a_launched_host_passes_no_sign_in(host_job, monkeypatch, tmp_path) -> None:
    monkeypatch.delenv("KCHP_CONFINE")
    assert "--sign-in" not in _up_argv(host_job, monkeypatch, tmp_path)


def test_an_installed_driver_without_sign_in_is_not_used_on_an_attached_host(
    host_job, monkeypatch
) -> None:
    help_text = (
        "usage: pod up --checkout --provision --json --no-token\n"
        "up status url api token down logs restart"
    )

    def _run(argv: list, **_kw: Any) -> Any:
        return type("Done", (), {"returncode": 0, "stdout": help_text, "stderr": ""})()

    monkeypatch.setattr(host_job, "run", _run)
    assert "--sign-in" in host_job.able("/opt/kirocrew", "detached")
    monkeypatch.delenv("KCHP_CONFINE")
    assert "--sign-in" not in host_job.able("/opt/kirocrew", "detached")


def test_revocation_updates_the_existing_detached_registry(host_job) -> None:
    root = Path(host_job.ROOT)
    crew = Path(job_key.crew_dir(host_job))
    _carry(crew)
    host_job.write_state(POD, phase="up")
    old = root / "home" / ".kiro" / "crew" / "pods" / f"{POD}.env"
    old.parent.mkdir(parents=True, exist_ok=True)
    old.write_text("PORT='7811'\nSIGN_IN='api_key'\n", encoding="utf-8")
    assert job_key.remove(host_job)["removed"] is True
    assert rt._parse_env_text(old.read_text(encoding="utf-8")) == {
        "PORT": "7811",
        "SIGN_IN": "none",
    }


@pytest.mark.parametrize("phase", ["up", "failed"])
def test_an_unknown_live_registry_is_not_reported_as_revoked(host_job, phase) -> None:
    crew = Path(job_key.crew_dir(host_job))
    _carry(crew)
    # A status read in the pinned registry may mark a pod that ran outside it failed.
    # It cannot attest that the old service has retired its restart record.
    host_job.write_state(POD, phase=phase, pod={"status": "up"})
    with pytest.raises(host_job.JobError) as error:
        job_key.remove(host_job)
    assert error.value.code == job_key.SAVE_FAILED
    assert job_key.has_key(str(crew))  # Do not switch a still-keyed boot to host fallback.


def test_the_flags_are_the_pod_clis_own() -> None:
    assert job_key.SIGNED_OUT == pod_sign_in.MODE_NONE
    assert {job_key.SIGN_IN_FLAG_KEY, job_key.SIGN_IN_FLAG_NONE} <= set(pod_sign_in.CLI_CHOICES)
    assert pod_sign_in.mode_from_flag(job_key.SIGN_IN_FLAG_KEY) == pod_sign_in.MODE_API_KEY
