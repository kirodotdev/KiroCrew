"""``ctx.pods.cli``: the gateway runs an app's pod CLI calls on a detached-pod host.

The grammar, the gates in order (host, grant, timeout, grammar, restart's pin), what
reaches the child (the gateway's own ``python -m kiro_crew``, no credential, no sandbox
marker), the credential pass on both streams and the one ``pod.cli`` row per call. The
spawn itself is stubbed: no pod CLI runs here.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from kiro_crew.apps import pods_cli
from kiro_crew.apps import pods_sdk as pods
from kiro_crew.testing.synthetic_credentials import github_classic

APP = "fleet-app"
CHECKOUT = "/work/repo/wt"


@pytest.fixture()
def seam(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """A detached host, the grant held, the spawn and the audit recorded."""
    state: dict[str, Any] = {"required": True, "refusal": "", "spawned": [], "rows": []}
    state["answer"] = (0, '{"ok": true}', "")
    state["pin"] = ""
    monkeypatch.setattr(pods_cli, "required", lambda: state["required"])
    monkeypatch.setattr(pods, "lifecycle_refusal", lambda _app: state["refusal"])
    monkeypatch.setattr(pods_cli, "pin_refusal", lambda name, expected: state["pin"])

    def spawn(args: list[str], timeout: int) -> tuple[int, str, str]:
        state["spawned"].append((args, timeout))
        return state["answer"]

    monkeypatch.setattr(pods_cli, "_spawn_cli", spawn)
    monkeypatch.setattr(pods, "_audit", lambda app, row: state["rows"].append(row))
    return state


def _cli(args: list[str], **kwargs: Any) -> tuple[int, str, str]:
    kwargs.setdefault("timeout", 60)
    return asyncio.run(pods.AppPodsSDK(APP).cli(args, **kwargs))


UP = ["up", "wt", "--json", "--memory", "8G", "--checkout", CHECKOUT, "--no-token"]


@pytest.mark.parametrize(
    "args",
    [
        ["ls", "--json"],
        ["ls", "--json", "--orphans", "--usage"],
        ["status", "wt", "--json"],
        ["logs", "wt", "--json", "-n", "200"],
        ["down", "wt", "--json", "--expect-checkout", CHECKOUT],
        ["down", "wt", "--json", "--expect-checkout", CHECKOUT, "--expect-missing"],
        UP,
        [*UP, "--env=KIROCREW_FAKE_ACP_SCRIPT=/x/y", "--sign-in=api-key", "--wait-secs", "120"],
        [*UP, "--sign-in=host-login"],
        [*UP, "--sign-in", "host-login"],
        ["restart", "wt", "--json", "--cpu", "400%"],
    ],
)
def test_the_grammar_admits_what_dev_fleet_runs(args: list[str]) -> None:
    assert pods_cli.admission(args, CHECKOUT) == ""


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["ls"],
        ["ls", "--json", "--all"],
        ["status", "../x", "--json"],
        ["logs", "wt", "--json", "-n", "5000"],
        ["down", "wt", "--json"],
        ["down", "wt", "--json", "--expect-checkout", "relative"],
        ["up", "wt", "--json", "--checkout", CHECKOUT],  # no --no-token
        ["up", "wt", "--json", "--no-token"],  # no --checkout
        [*UP, "--provision"],
        [*UP, "--seed", "/home/me/.kiro/crew"],
        [*UP, "--approval", "yolo"],
        [*UP, "--crons"],
        [*UP, "--no-embeddings"],
        [*UP, "--sign-in=bogus"],
        [*UP, "--memory", "--crons"],
        [*UP, "--memory", "4G"],  # twice
        [*UP, "--env=KIROCREW_FAKE_ACP_SCRIPT=/x/y", "--env=KIROCREW_BUNDLED_KAS_DIR=/x/y"],
        [*UP, "--env=lower=x"],
        [*UP, "--env", "lower=x"],  # only the --env= spelling, which checks the key
        ["restart", "wt", "--json", "--expect-checkout", CHECKOUT],  # the SDK adds it
        ["restart", "wt", "--json", "--checkout", CHECKOUT],
        ["exec", "wt", "--", "status"],
        ["install"],
        ["prune", "--all"],
    ],
)
def test_the_grammar_refuses_everything_else(args: list[str]) -> None:
    assert pods_cli.admission(args, CHECKOUT) != ""


@pytest.mark.parametrize("expected", [None, 5, "relative/wt"])
def test_restart_needs_the_expected_checkout(expected: Any) -> None:
    assert pods_cli.admission(["restart", "wt", "--json"], expected) != ""


def test_an_admitted_call_runs_and_both_streams_take_the_credential_pass(
    seam: dict[str, Any],
) -> None:
    secret = github_classic()
    seam["answer"] = (0, f'{{"note": "{secret}"}}', f"warn {secret}")
    rc, out, err = _cli(UP, timeout=180)  # flake-ok: the seam's argument, never waited on
    assert rc == 0
    assert secret not in out and secret not in err
    assert seam["spawned"] == [(UP, 180)]
    (row,) = seam["rows"]
    assert (row.operation, row.outcome) == ("pod.cli", "allowed")
    assert row.resources == "verb=up name=wt rc=0"


def test_a_host_with_a_service_manager_refuses_before_anything(seam: dict[str, Any]) -> None:
    seam["required"] = False
    with pytest.raises(pods.AppPodRefused) as refused:
        _cli(["ls", "--json"])
    assert refused.value.code == pods.CLI_NOT_REQUIRED
    assert seam["spawned"] == [] and seam["rows"][0].outcome == "denied"


def test_the_grant_is_read_on_every_call(seam: dict[str, Any]) -> None:
    seam["refusal"] = pods.NOT_ENABLED
    with pytest.raises(pods.AppPodRefused) as refused:
        _cli(["ls", "--json"])
    assert refused.value.code == pods.NOT_ENABLED and seam["spawned"] == []


@pytest.mark.parametrize("timeout", [0, 601, 1.5, True])
def test_a_timeout_out_of_bounds_is_refused(seam: dict[str, Any], timeout: Any) -> None:
    with pytest.raises(pods.AppPodRefused) as refused:
        _cli(["ls", "--json"], timeout=timeout)
    assert refused.value.code == pods.INVALID_ARGUMENT and seam["spawned"] == []


def test_a_call_outside_the_grammar_is_refused(seam: dict[str, Any]) -> None:
    with pytest.raises(pods.AppPodRefused) as refused:
        _cli([*UP, "--seed", "/home/me/.kiro/crew"])
    assert refused.value.code == pods.CLI_NOT_ADMITTED and seam["spawned"] == []


def test_restart_of_a_pod_pinned_elsewhere_is_refused(seam: dict[str, Any]) -> None:
    seam["pin"] = "pinned to /other"
    with pytest.raises(pods.AppPodRefused) as refused:
        _cli(["restart", "wt", "--json"], expected_checkout=CHECKOUT)
    assert refused.value.code == pods.CHECKOUT_MISMATCH and seam["spawned"] == []
    seam["pin"] = ""
    assert _cli(["restart", "wt", "--json"], expected_checkout=CHECKOUT)[0] == 0
    # The child compares the pin again under the pod's lock, before it stops anything.
    assert seam["spawned"][-1][0] == ["restart", "wt", "--json", "--expect-checkout", CHECKOUT]


def test_a_failed_call_is_returned_and_recorded(seam: dict[str, Any]) -> None:
    seam["answer"] = (1, "", "pod: refusing")
    assert _cli(["status", "wt", "--json"]) == (1, "", "pod: refusing")
    assert seam["rows"][0].outcome == "failure" and seam["rows"][0].error == "rc=1"


def test_required_is_the_detached_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    from kiro_crew.pod import detached

    monkeypatch.setattr(detached, "selected", lambda: True)
    assert pods.AppPodsSDK(APP).cli_required() is True
    monkeypatch.setattr(detached, "selected", lambda: False)
    assert pods.AppPodsSDK(APP).cli_required() is False


def test_the_child_gets_no_credential_and_no_sandbox_marker() -> None:
    """Only the names it needs: a model provider's key, unknown to any list, stays out."""
    from kiro_crew.config.loader import CREDENTIAL_KEYS

    kept = {
        "HOME": "/home/me",
        "KIROCREW_HOME": "/home/me/.kiro/crew",
        "KIROCREW_POD_ROOT": "/home/me/pods",
        "PATH": "/usr/bin",
        "LC_ALL": "C.UTF-8",
        "PYTHONPATH": "/src/kiro-crew",
        "PIP_NO_INDEX": "1",
        "PIP_FIND_LINKS": "/wheels",
        "UV_INDEX_URL": "https://pypi.example/simple",
    }
    environ = {
        **kept,
        "GITHUB_TOKEN": "x",
        "AWS_SECRET_ACCESS_KEY": "x",
        "SLACK_SIGNING": "x",
        "OPENAI_API_KEY": "x",
        "ANTHROPIC_API_KEY": "x",
        "SOME_VENDOR_SECRET": "x",
        "KIROCREW_CONNECTIONS_GITHUB_CLIENT_SECRET": "x",
        "KIROCREW_SOME_PASSWORD": "x",
        "PIP_INDEX_URL_TOKEN": "x",
        "PIP_PROXY": "http://user:pass@proxy.example:3128",
        "HTTPS_PROXY": "http://user:pass@proxy.example:3128",
        "https_proxy": "//user:pass@proxy.example:3128",
        "PIP_EXTRA_INDEX_URL": "https://a.example/simple https://u:p@b.example/simple",
        "KIROCREW_SANDBOX_ACTIVE": "1",
        **{key: "x" for key in CREDENTIAL_KEYS},
    }
    assert pods_cli.child_env(environ) == kept


def test_a_relative_value_names_in_the_child_what_it_names_in_the_gateway(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """The child keeps the gateway's working directory, so a relative registry agrees."""
    import os
    import subprocess

    from kiro_crew import platform_compat
    from kiro_crew.pod.config import PodConfig

    seen: dict[str, Any] = {}

    def fake_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
        seen.update(kwargs)
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("KIROCREW_POD_ENV_DIR", "rel/env")
    monkeypatch.setenv("PYTHONPATH", "rel/src")
    monkeypatch.setattr(platform_compat, "run_killing_tree_on_timeout", fake_run)
    pods_cli._spawn_cli(["restart", "demo", "--json"], 30)
    child_cwd = seen.get("cwd") or os.getcwd()
    child_env = seen["env"]
    registry = os.path.abspath(os.path.join(child_cwd, child_env["KIROCREW_POD_ENV_DIR"]))
    assert registry == str(PodConfig.load().pods_dir)
    import_root = os.path.abspath(os.path.join(child_cwd, child_env["PYTHONPATH"]))
    assert import_root == os.path.abspath("rel/src")


def test_the_child_is_the_gateways_own_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    import subprocess

    from kiro_crew import platform_compat

    seen: dict[str, Any] = {}

    def fake_run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
        seen["argv"], seen["kwargs"] = argv, kwargs
        return subprocess.CompletedProcess(argv, 0, stdout="out", stderr="")

    monkeypatch.setenv("KIROCREW_POD_NO_BUILD", "0")
    monkeypatch.setattr(platform_compat, "run_killing_tree_on_timeout", fake_run)
    assert pods_cli._spawn_cli(["ls", "--json"], 30) == (0, "out", "")
    expected = platform_compat.isolated_python_argv("-P", "-m", "kiro_crew")
    assert seen["argv"] == [*expected, "pod", "ls", "--json"]
    assert seen["kwargs"]["timeout"] == 30 and seen["kwargs"]["start_new_session"] is True
    assert "KIROCREW_SANDBOX_ACTIVE" not in seen["kwargs"]["env"]
    assert seen["kwargs"]["env"]["KIROCREW_POD_NO_BUILD"] == "1"

    def timed_out(argv: list[str], **kwargs: Any) -> None:
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"])

    monkeypatch.setattr(platform_compat, "run_killing_tree_on_timeout", timed_out)
    assert pods_cli._spawn_cli(["ls", "--json"], 30) == (-1, "", "timeout (30s)")
