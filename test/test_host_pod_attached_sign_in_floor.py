"""A pod on an attached host never signs in with the machine user's own sign-in.

The machine user has a Kiro Crew of their own: ``~/.kiro/crew`` holds their key and a
pods' key, and a user manager whose environment carries ``KIRO_API_KEY`` (a key they
exported for their own services). A pod there boots from one of two runners:

* ``detached``: the job's own process, whose environment is the confined one
  (``host_pod_job_env.confined``: ``HOME`` inside the host pods folder, the keys dropped);
* ``unit``: a ``systemd --user`` unit, once lingering is on, which boots with the user
  manager's environment: the machine user's real ``HOME`` and whatever that manager holds.

The host job passes every ``pod up`` on an attached host ``--sign-in none``
(``host_pod_job.CONFINED_SIGN_IN``), which the pod CLI records as ``SIGN_IN='none'`` in the
pod's env file in the confined data home. The boot runs the real sign-in path
(``pod_sign_in.resolve``, ``build_pod_env``, ``apply_to_env``) with ``HOST_HOME`` that data
home, as ``pod up`` records it there. What is pinned: in both runners the pod gets no key of
the machine user's; and the control that makes the flag necessary: with no ``SIGN_IN``
recorded, a unit pod passes the user manager's ``KIRO_API_KEY`` straight to its gateway.
"""

from __future__ import annotations

import argparse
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
from kiro_crew.config.loader_credentials import CRED_KIRO_API_KEY, CRED_POD_KIRO_API_KEY
from kiro_crew.pod import runtime as rt
from kiro_crew.pod import sign_in as pod_sign_in
from kiro_crew.pod.config import PodConfig
from kiro_crew.testing.synthetic_credentials import synth

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the attach lane is POSIX")

MACHINE_KEY = "ksk_" + synth(40, seed=41)
MACHINE_POD_KEY = "ksk_" + synth(40, seed=43)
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
        # The confined job's environment (``host_pod_job_env.confined``).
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


def _no_machine_key(env: dict[str, str]) -> None:
    text = json.dumps(env)
    assert MACHINE_KEY not in text and MACHINE_POD_KEY not in text
    assert CRED_KIRO_API_KEY not in env


def _recorded(flag: str) -> dict[str, str]:
    """What ``pod up --sign-in <flag>`` writes into the pod's env file (``pod/cli.py``)."""
    updates, _notes = pod_sign_in.from_cli(argparse.Namespace(sign_in=flag))
    return updates


@pytest.mark.parametrize("runner", RUNNERS)
def test_a_pod_on_an_attached_host_starts_signed_out(runner, tmp_path, monkeypatch) -> None:
    home = _machine(tmp_path)
    _boot_env(runner, home, monkeypatch)
    mode, env = _boot(home, _recorded(job_mod.CONFINED_SIGN_IN), tmp_path)
    assert mode == pod_sign_in.MODE_NONE
    _no_machine_key(env)


def test_without_the_flag_a_unit_pod_would_take_the_user_managers_key(
    tmp_path, monkeypatch
) -> None:
    """Why the job passes ``none``: with nothing recorded (or ``host``) the boot changes
    nothing in its environment, and a unit boots with the user manager's, so the machine
    user's own key would sign it in."""
    home = _machine(tmp_path)
    _boot_env("unit", home, monkeypatch)
    mode, env = _boot(home, {}, tmp_path)
    assert mode == pod_sign_in.MODE_HOST and env[CRED_KIRO_API_KEY] == MACHINE_KEY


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


@pytest.mark.parametrize("runner", RUNNERS)
def test_every_up_on_an_attached_host_passes_sign_in_none(
    runner, host_job, monkeypatch, tmp_path
) -> None:
    monkeypatch.setenv(job_mod.BACKEND_ENV, "detached" if runner == "detached" else "systemd")
    up = _up_argv(host_job, monkeypatch, tmp_path)
    assert up[up.index("--sign-in") + 1] == job_mod.CONFINED_SIGN_IN == "none"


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


def test_the_flag_is_the_pod_clis_signed_out_mode() -> None:
    assert job_mod.CONFINED_SIGN_IN in pod_sign_in.CLI_CHOICES
    assert pod_sign_in.mode_from_flag(job_mod.CONFINED_SIGN_IN) == pod_sign_in.MODE_NONE
    assert _recorded(job_mod.CONFINED_SIGN_IN) == {pod_sign_in.SIGN_IN_KEY: "none"}
