"""``pod up --env KEY=VALUE``: allowlisted test-double overrides for one pod.

Checked at ``pod up``, recorded in the per-pod env file, re-checked and applied at
boot after the env scrub, and honoured by the child-viability probe. The fixtures
come from ``pod_helpers.py``.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import pytest
from pod_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _cp,
    _fake_node_toolchain,
    _isolate_pod_host_state,
    _ready_worktree,
    _systemd_backend,
    requires_posix_pod_lifecycle,
)

from kiro_crew.constants import BUNDLED_KAS_DIR_ENV
from kiro_crew.pod import cli as pod_cli
from kiro_crew.pod import env_overrides
from kiro_crew.pod import runtime as rt
from kiro_crew.pod.config import PodConfig

KEY = BUNDLED_KAS_DIR_ENV
RETIRED = "KIROCREW_KIRO_BIN"
LINE_BREAKS = ("\v", "\f", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029", "\n", "\r")


def _fake_bin(tmp_path: Path) -> Path:
    """A fake KAS engine root, written by the packaged writer the recipe uses."""
    from kiro_crew.testing.fake_kas_engine import fake_kas_engine_root

    return fake_kas_engine_root(tmp_path / "fake-engine")


# Parsing and the allowlist


def test_an_allowed_key_with_an_engine_root_is_accepted(tmp_path: Path) -> None:
    fake = _fake_bin(tmp_path)
    assert env_overrides.parse_assignments([f"{KEY}={fake}"]) == {KEY: str(fake)}


@pytest.mark.parametrize(
    "entry",
    [
        "AWS_SECRET_ACCESS_KEY=abc",
        "SLACK_BOT_TOKEN=xoxb-1",
        "PATH=/tmp",
        "KIROCREW_HOME=/tmp/x",
    ],
)
def test_a_key_outside_the_allowlist_is_refused(entry: str) -> None:
    # The allowlist is what keeps secrets and isolation knobs out of a pod: the
    # overrides are applied after the scrub, so any key admitted here would land.
    with pytest.raises(env_overrides.EnvOverrideError, match="not an allowed key"):
        env_overrides.parse_assignments([entry])


def test_an_unusable_engine_root_is_refused(tmp_path: Path) -> None:
    # The resolver silently skips a root without the pinned engine and falls back
    # to the real one, so each of these would boot a pod that only looks overridden.
    stray = tmp_path / "file"
    stray.write_text("x")
    for entry, why in (
        (f"{KEY}=relative/engine", "not an absolute path to a directory"),
        (f"{KEY}={tmp_path / 'missing'}", "not an absolute path to a directory"),
        (f"{KEY}={stray}", "not an absolute path to a directory"),
    ):
        with pytest.raises(env_overrides.EnvOverrideError, match=why):
            env_overrides.parse_assignments([entry])


def _with_python(checkout: Path, *, pin: str = "") -> Path:
    """Give *checkout*'s venv a ``python`` that runs this interpreter, so the resolver
    question is answered by real code; *pin* stands in for a checkout pinned elsewhere."""
    from kiro_crew.pod import provision

    python = provision.venv_bin_dir(checkout) / "python"
    python.parent.mkdir(parents=True, exist_ok=True)
    pin_line = f"KIROCREW_KAS_VERSION={pin}; export KIROCREW_KAS_VERSION\n" if pin else ""
    python.write_text(f'#!/bin/sh\n{pin_line}exec "{sys.executable}" "$@"\n')
    python.chmod(0o755)
    return checkout


@requires_posix_pod_lifecycle
class TestEngineRootTheGatewayRuns:
    """``engine_root_refusal`` asks the pod checkout's own resolver with the pod's home."""

    def test_a_fake_root_the_resolver_picks_is_accepted(self, tmp_path: Path) -> None:
        co = _with_python(_ready_worktree(tmp_path, "co"))
        root = str(_fake_bin(tmp_path))
        assert env_overrides.engine_root_refusal(root, co, tmp_path / "absent-home") == ""

    def test_a_root_with_an_empty_launcher_is_refused(self, tmp_path: Path) -> None:
        """The checkout's resolver reads an empty launcher as no complete engine."""
        from kiro_crew.agent_sdk.kas_bundle import pinned_version

        co = _with_python(_ready_worktree(tmp_path, "co"))
        root = _fake_bin(tmp_path)
        launcher = root / pinned_version() / "node"
        launcher.write_text("")
        launcher.chmod(0o755)
        why = env_overrides.engine_root_refusal(str(root), co, tmp_path / "absent-home")
        assert "holds no complete engine" in why

    def test_a_root_without_a_complete_engine_is_refused(self, tmp_path: Path) -> None:
        from kiro_crew.agent_sdk.kas_bundle import pinned_version

        co = _with_python(_ready_worktree(tmp_path, "co"))
        root = _fake_bin(tmp_path)
        # The record stays; the launcher it names is gone, so the resolver skips it.
        (root / pinned_version() / "node").unlink()
        why = env_overrides.engine_root_refusal(str(root), co, tmp_path / "absent-home")
        assert "holds no complete engine" in why and "fake_kas_engine" in why

    def test_an_engine_in_the_pod_home_wins_and_refuses_the_root(self, tmp_path: Path) -> None:
        from kiro_crew.testing.fake_kas_engine import fake_kas_engine_root

        co = _with_python(_ready_worktree(tmp_path, "co"))
        home = tmp_path / "pod-home"
        fake_kas_engine_root(home / "engines" / "kas")
        why = env_overrides.engine_root_refusal(str(_fake_bin(tmp_path)), co, home)
        assert "picks engine" in why and str(home / "engines" / "kas") in why

    def test_the_checkout_pin_decides_not_the_cli(self, tmp_path: Path) -> None:
        co = _with_python(_ready_worktree(tmp_path, "co"), pin="0.0.1-other")
        why = env_overrides.engine_root_refusal(str(_fake_bin(tmp_path)), co, tmp_path / "h")
        assert "holds no complete engine 0.0.1-other" in why

    def test_a_checkout_that_cannot_answer_is_refused(self, tmp_path: Path) -> None:
        co = _ready_worktree(tmp_path, "co")
        why = env_overrides.engine_root_refusal(str(_fake_bin(tmp_path)), co, tmp_path / "h")
        assert "could not be checked" in why

    def test_an_absent_pod_home_is_not_created(self, tmp_path: Path) -> None:
        co = _with_python(_ready_worktree(tmp_path, "co"))
        env_overrides.engine_root_refusal(str(_fake_bin(tmp_path)), co, tmp_path / "h")
        assert not (tmp_path / "h").exists()

    def test_boot_drops_a_root_the_gateway_would_not_run(self, tmp_path: Path) -> None:
        from kiro_crew.agent_sdk.kas_bundle import pinned_version

        co = _with_python(_ready_worktree(tmp_path, "co"))
        root = _fake_bin(tmp_path)
        (root / pinned_version() / "node").unlink()
        applied, refused = env_overrides.overrides_from_env_data(
            {KEY: str(root)}, checkout=co, home=tmp_path / "h"
        )
        assert applied == {} and "holds no complete engine" in refused[0]


def test_the_service_env_drops_the_callers_engine_pins_and_takes_the_planes(
    tmp_path: Path,
) -> None:
    env = env_overrides.service_engine_env(
        {"KIROCREW_KAS_VERSION": "shell", KEY: "/shell", "PATH": "/bin"},
        tmp_path / "absent-home",
        {KEY: "/plane"},
    )
    assert env == {KEY: "/plane", "PATH": "/bin"}


def test_the_service_env_keeps_the_pods_own_data_home(tmp_path: Path) -> None:
    """The plane's ``KIROCREW_HOME`` is the service's data home, never the pod's."""
    env = env_overrides.service_engine_env(
        {"KIROCREW_HOME": "/pod-home"},
        tmp_path / "absent-home",
        {"KIROCREW_HOME": "/cli-home", KEY: "/plane"},
    )
    assert env == {"KIROCREW_HOME": "/pod-home", KEY: "/plane"}


def test_the_kiro_cli_launcher_is_refused_with_the_engine_root_to_use(tmp_path: Path) -> None:
    # Chats never start kiro-cli, so a fake one would boot a pod that only looks
    # overridden; the refusal names the engine-root key and its writer.
    launcher = tmp_path / "kiro-cli"
    launcher.write_text("#!/bin/sh\n")
    launcher.chmod(0o755)
    with pytest.raises(env_overrides.EnvOverrideError) as raised:
        env_overrides.parse_assignments([f"{RETIRED}={launcher}"])
    assert f"--env {KEY}=" in str(raised.value)
    assert "kiro_crew.testing.fake_kas_engine" in str(raised.value)


def test_a_retired_key_left_in_an_env_file_is_named_and_cleared(tmp_path: Path) -> None:
    # A pod recorded before the key retired: boot says why it is ignored, and the
    # next up clears the line.
    applied, refused = env_overrides.overrides_from_env_data({RETIRED: "/old/kiro-cli"})
    assert applied == {}
    assert len(refused) == 1 and refused[0].startswith(f"--env {RETIRED}: ")
    assert env_overrides.env_file_updates({}, {RETIRED: "/old/kiro-cli"}) == {RETIRED: ""}


@pytest.mark.parametrize("key", env_overrides.FAKE_FILE_KEYS)
def test_a_fake_file_must_be_an_absolute_file(key: str, tmp_path: Path) -> None:
    body = tmp_path / "fake.json"
    body.write_text("{}")
    assert env_overrides.parse_assignments([f"{key}={body}"]) == {key: str(body)}
    for value in ("relative/fake.json", str(tmp_path / "missing.json"), str(tmp_path)):
        with pytest.raises(env_overrides.EnvOverrideError, match="not an absolute path to a file"):
            env_overrides.parse_assignments([f"{key}={value}"])


def test_malformed_and_repeated_entries_are_refused(tmp_path: Path) -> None:
    fake = _fake_bin(tmp_path)
    with pytest.raises(env_overrides.EnvOverrideError, match="expected KEY=VALUE"):
        env_overrides.parse_assignments([KEY])
    with pytest.raises(env_overrides.EnvOverrideError, match="more than once"):
        env_overrides.parse_assignments([f"{KEY}={fake}", f"{KEY}={fake}"])
    with pytest.raises(env_overrides.EnvOverrideError, match="single line"):
        env_overrides.parse_assignments([f"{KEY}={fake}\nPATH=/tmp"])
    with pytest.raises(env_overrides.EnvOverrideError, match="KEY=VALUE strings"):
        env_overrides.parse_assignments([{KEY: str(fake)}])  # type: ignore[list-item]


@pytest.mark.parametrize("value", ["", "plain", "with spaces", "quote'and=equals", "\t"])
def test_single_line_env_values_are_accepted(value: str) -> None:
    assert env_overrides.is_single_line_env_value(value)


@pytest.mark.parametrize("separator", LINE_BREAKS + ("\x00",))
def test_single_line_validator_refuses_separators_and_nul(separator: str) -> None:
    assert not env_overrides.is_single_line_env_value(separator)
    assert not env_overrides.is_single_line_env_value(f"before{separator}after")
    assert not env_overrides.is_single_line_env_value(f"before{separator}")


@pytest.mark.parametrize("separator", LINE_BREAKS + ("\x00",))
def test_parse_assignments_refuses_env_line_injection(tmp_path: Path, separator: str) -> None:
    fake = _fake_bin(tmp_path)
    with pytest.raises(env_overrides.EnvOverrideError, match="must be a single line"):
        env_overrides.parse_assignments([f"{KEY}={fake}{separator}APPROVAL=yolo"])


@pytest.mark.parametrize("separator", LINE_BREAKS + ("\x00",))
def test_boot_recheck_refuses_env_line_injection(tmp_path: Path, separator: str) -> None:
    fake = _fake_bin(tmp_path)
    applied, refused = env_overrides.overrides_from_env_data(
        {KEY: f"{fake}{separator}APPROVAL=yolo"}
    )
    assert applied == {}
    assert refused == [f"--env {KEY}: value must be a single line"]


@pytest.mark.parametrize("separator", LINE_BREAKS + ("\x00",))
@pytest.mark.parametrize("existing", [False, True], ids=["updates", "merged"])
def test_write_env_file_refuses_env_line_injection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, separator: str, existing: bool
) -> None:
    monkeypatch.setenv("KIROCREW_POD_ENV_DIR", str(tmp_path / "env"))
    monkeypatch.setenv("KIROCREW_POD_ROOT", str(tmp_path / "pods"))
    cfg = PodConfig.load()
    values = {"SEED": f"/seed{separator}APPROVAL=yolo"}
    if existing:
        # The merge reads its base strictly (``_read_env_bytes_for_write``) and
        # decodes it with ``_decode_env_file``; stand in for a file whose stored
        # value already carries the break.
        monkeypatch.setattr(rt, "_read_env_bytes_for_write", lambda path: b"stored")
        monkeypatch.setattr(rt, "_decode_env_file", lambda path, raw: values.copy())
    with pytest.raises(rt.PodError, match="must be single-line"):
        rt.write_env_file(cfg, "x", {} if existing else values)
    assert not cfg.env_file("x").exists()


def test_an_empty_value_asks_for_no_override() -> None:
    assert env_overrides.parse_assignments([f"{KEY}="]) == {}


def test_the_parser_collects_each_env_flag() -> None:
    from kiro_crew import cli_parser_admin

    parser = argparse.ArgumentParser()
    cli_parser_admin.register_pod_parser(parser.add_subparsers(dest="command"))
    up = parser.parse_args(["pod", "up", "wt", "--env", f"{KEY}=/a", "--env=X=1"])
    assert up.env == [f"{KEY}=/a", "X=1"]
    assert parser.parse_args(["pod", "up", "wt"]).env is None


def test_an_up_clears_only_an_override_the_pod_already_had(tmp_path: Path) -> None:
    fake = str(_fake_bin(tmp_path))
    assert env_overrides.env_file_updates({}, {}) == {}
    assert env_overrides.env_file_updates({}, {KEY: fake}) == {KEY: ""}
    assert env_overrides.env_file_updates({KEY: fake}, {}) == {KEY: fake}


def test_boot_reads_only_allowed_keys_and_rechecks_them(tmp_path: Path) -> None:
    fake = str(_fake_bin(tmp_path))
    applied, refused = env_overrides.overrides_from_env_data(
        {KEY: fake, "SLACK_BOT_TOKEN": "xoxb-1", "PATH": "/tmp"}
    )
    assert applied == {KEY: fake}
    assert refused == []
    applied, refused = env_overrides.overrides_from_env_data({KEY: "relative/x"})
    assert applied == {}
    assert len(refused) == 1 and "not an absolute path" in refused[0]


# Boot, pod exec and pod up


def _plane(root: Path, monkeypatch: pytest.MonkeyPatch) -> PodConfig:
    monkeypatch.setenv("KIROCREW_POD_ENV_DIR", str(root / "env"))
    monkeypatch.setenv("KIROCREW_POD_ROOT", str(root / "pods"))
    monkeypatch.delenv(KEY, raising=False)
    c = PodConfig.load()
    rt.pin_checkout(c, "x", _with_python(_ready_worktree(root, "x")))
    return c


def _boot(c: PodConfig, monkeypatch: pytest.MonkeyPatch) -> dict:
    """Boot pod ``x``; return the exec env."""
    execs: list[dict] = []
    monkeypatch.setattr(rt, "derive_port", lambda cfg, n: 7811)
    monkeypatch.setattr(os, "execve", lambda path, argv, e: execs.append(e))
    rt.boot(c, "x")
    assert len(execs) == 1, "boot did not exec exactly once"
    return execs[0]


@requires_posix_pod_lifecycle
def test_boot_hands_the_override_to_the_gateway(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    c = _plane(tmp_path, monkeypatch)
    fake = str(_fake_bin(tmp_path))
    rt.write_env_file(c, "x", {KEY: fake})
    env = _boot(c, monkeypatch)
    assert env[KEY] == fake


@requires_posix_pod_lifecycle
def test_boot_without_an_override_sets_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    c = _plane(tmp_path, monkeypatch)
    env = _boot(c, monkeypatch)
    assert KEY not in env


@requires_posix_pod_lifecycle
def test_boot_refuses_an_engine_root_it_cannot_honour(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """A kept root that does not resolve stops the boot instead of starting the
    real engine, and the override stays recorded for the operator to repair or clear."""
    c = _plane(tmp_path, monkeypatch)
    rt.write_env_file(c, "x", {KEY: "relative/engine"})
    execs: list[dict] = []
    monkeypatch.setattr(rt, "derive_port", lambda cfg, n: 7811)
    monkeypatch.setattr(os, "execve", lambda path, argv, e: execs.append(e))
    assert rt.boot(c, "x") == 3
    assert execs == []
    out = capsys.readouterr().out
    assert "does not start on another engine" in out and f"without --env {KEY}" in out
    assert rt.read_env_file(c, "x")[KEY] == "relative/engine"


@requires_posix_pod_lifecycle
def test_pod_exec_refuses_an_engine_root_it_cannot_honour(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    c = _plane(tmp_path, monkeypatch)
    rt.write_env_file(c, "x", {KEY: "relative/engine"})
    with pytest.raises(rt.PodError, match="does not start on another engine"):
        rt.pod_context(c, "x")


@requires_posix_pod_lifecycle
def test_pod_exec_is_never_lent_the_host_sign_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the pod's gateway is answered, so a `pod exec` command gets no socket."""
    from kiro_crew import pod_host_sign_in as phs

    c = _plane(tmp_path, monkeypatch)
    rt.write_env_file(c, "x", {})
    monkeypatch.setattr(phs, "host_socket_for_pod", lambda port: "/run/host-dashboard.sock")
    _, env = rt.pod_context(c, "x")
    assert phs.SOCKET_ENV not in env


@requires_posix_pod_lifecycle
def test_pod_exec_sees_the_override(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    c = _plane(tmp_path, monkeypatch)
    fake = str(_fake_bin(tmp_path))
    rt.write_env_file(c, "x", {KEY: fake})
    _, env = rt.pod_context(c, "x")
    assert env[KEY] == fake


def _data_home_pin(c: PodConfig, name: str, pin: str) -> None:
    """Write *pin* as ``KIROCREW_KAS_VERSION`` in pod *name*'s data-home ``.env``."""
    home = c.home_dir(name)
    home.mkdir(parents=True, exist_ok=True)
    (home / ".env").write_text(f"KIROCREW_KAS_VERSION={pin}\n")


@requires_posix_pod_lifecycle
def test_pod_exec_checks_the_root_with_the_service_pin_not_the_callers_shell(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The booted service never sees a pin the caller's shell exports, so neither
    # the check nor the command run against the pod takes it.
    c = _plane(tmp_path, monkeypatch)
    fake = str(_fake_bin(tmp_path))
    rt.write_env_file(c, "x", {KEY: fake})
    monkeypatch.setenv("KIROCREW_KAS_VERSION", "0.0.1-shell-only")
    _, env = rt.pod_context(c, "x")
    assert env[KEY] == fake
    assert "KIROCREW_KAS_VERSION" not in env


@requires_posix_pod_lifecycle
def test_pod_exec_keeps_the_host_engine_share(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew.acp import kas_bundle

    c = _plane(tmp_path, monkeypatch)
    rt.write_env_file(c, "x", {})
    host_engines = tmp_path / "host-engines"
    host_engines.mkdir()
    monkeypatch.setattr(kas_bundle, "kas_engines_root", lambda home=None: host_engines)
    monkeypatch.setenv("KIROCREW_KAS_VERSION", "0.0.1-shell-only")
    monkeypatch.setenv(KEY, str(tmp_path / "shell-staged"))
    _, env = rt.pod_context(c, "x")
    assert env[KEY] == str(host_engines)


@requires_posix_pod_lifecycle
def test_pod_exec_probes_with_the_data_home_env_pin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    c = _plane(tmp_path, monkeypatch)
    rt.write_env_file(c, "x", {KEY: str(_fake_bin(tmp_path))})
    _data_home_pin(c, "x", "0.0.1-dotenv-only")
    with pytest.raises(rt.PodError, match="no complete engine 0.0.1-dotenv-only"):
        rt.pod_context(c, "x")


@requires_posix_pod_lifecycle
def test_boot_probes_with_the_data_home_env_pin_and_leaves_it_to_the_gateway(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    c = _plane(tmp_path, monkeypatch)
    fake = str(_fake_bin(tmp_path))
    rt.write_env_file(c, "x", {KEY: fake})
    _data_home_pin(c, "x", "0.0.1-dotenv-only")
    monkeypatch.setattr(rt, "derive_port", lambda cfg, n: 7811)
    monkeypatch.setattr(os, "execve", lambda path, argv, e: pytest.fail("booted"))
    assert rt.boot(c, "x") == 3
    assert "no complete engine 0.0.1-dotenv-only" in capsys.readouterr().out
    # With the matching pin the boot runs, and the .env line is not copied into
    # the service env, where it would override the gateway's own .env load.
    from kiro_crew.agent_sdk.kas_bundle import pinned_version

    _data_home_pin(c, "x", pinned_version())
    env = _boot_exec_env(c, monkeypatch)
    assert env[KEY] == fake and "KIROCREW_KAS_VERSION" not in env


def _boot_exec_env(c: PodConfig, monkeypatch: pytest.MonkeyPatch) -> dict:
    execs: list[dict] = []
    monkeypatch.setattr(os, "execve", lambda path, argv, e: execs.append(e))
    rt.boot(c, "x")
    assert len(execs) == 1, "boot did not exec exactly once"
    return execs[0]


def test_the_service_env_keeps_the_service_pins_and_adds_the_data_home_env(
    tmp_path: Path,
) -> None:
    (tmp_path / ".env").write_text(
        f"KIROCREW_KAS_VERSION=dotenv\n{KEY}=/dotenv\nKIRO_API_KEY=secret\n"
    )
    env = env_overrides.service_engine_env({KEY: "/service", "PATH": "/bin"}, tmp_path)
    assert env == {KEY: "/service", "PATH": "/bin", "KIROCREW_KAS_VERSION": "dotenv"}
    env = env_overrides.service_engine_env({"KIROCREW_KAS_VERSION": "svc"}, tmp_path)
    assert env == {"KIROCREW_KAS_VERSION": "svc", KEY: "/dotenv"}


@pytest.mark.parametrize("windows", [False, True])
def test_the_data_home_env_pin_matches_its_name_as_the_gateway_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, windows: bool
) -> None:
    """Windows ``os.environ`` is case-insensitive, so boot takes the first non-empty
    spelling of a name; POSIX names are case-sensitive, so a lower-case line is
    another name there."""
    from kiro_crew import platform_compat

    monkeypatch.setattr(platform_compat, "IS_WINDOWS", windows)
    (tmp_path / ".env").write_text(
        "kirocrew_kas_version=\nKirocrew_Kas_Version=first\nKIROCREW_KAS_VERSION=last\n"
    )
    env = env_overrides.service_engine_env({}, tmp_path)
    assert env == {"KIROCREW_KAS_VERSION": "first" if windows else "last"}
    (tmp_path / ".env").write_text("kirocrew_kas_version=lower\n")
    env = env_overrides.service_engine_env({}, tmp_path)
    assert env == ({"KIROCREW_KAS_VERSION": "lower"} if windows else {})


@requires_posix_pod_lifecycle
class TestPodUp:
    def _prep(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> PodConfig:
        monkeypatch.setenv("KIROCREW_POD_WORKTREES_ROOT", str(tmp_path / "wts"))
        monkeypatch.setenv("KIROCREW_POD_ROOT", str(tmp_path / "pods"))
        monkeypatch.setenv("KIROCREW_POD_ENV_DIR", str(tmp_path / "env"))
        monkeypatch.setattr(rt, "_git_worktrees", lambda ref: {})
        monkeypatch.setattr(rt, "require_backend", lambda: None)
        _with_python(_ready_worktree(tmp_path / "wts", "demo"))
        monkeypatch.setattr(rt, "derive_port", lambda cfg, n: 7811)
        self.active = False
        monkeypatch.setattr(rt, "is_active", lambda cfg, n: self.active)
        monkeypatch.setattr(rt, "systemctl", lambda *a, **k: _cp(returncode=0))
        monkeypatch.setattr(pod_cli, "_wait_healthy", lambda cfg, n, p, tries=0, **_kw: 403)
        monkeypatch.setattr(rt, "mint_token", lambda cfg, n, ttl: "tok-9")
        self.audits: list[tuple] = []
        monkeypatch.setattr(pod_cli, "_audit", lambda *a, **k: self.audits.append((a, k)))
        return PodConfig.load()

    def _up(self, c: PodConfig, env: list[str] | None) -> None:
        pod_cli._up(
            c,
            argparse.Namespace(
                name="demo",
                json=False,
                seed="",
                ttl="2h",  # flake-ok: the token lifetime string `up` echoes, not a wait
                provision=False,
                env=env,
            ),
        )

    def test_up_records_the_override_and_a_later_up_clears_it(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        c = self._prep(tmp_path, monkeypatch)
        fake = str(_fake_bin(tmp_path))
        self._up(c, [f"{KEY}={fake}"])
        assert rt.read_env_file(c, "demo")[KEY] == fake
        # The audit row names the key, never where it points.
        (row,) = [a[2] for a, _ in self.audits if a[:2] == ("pod.up", "allowed")]
        assert f"env={KEY}" in row and fake not in row
        self._up(c, None)
        assert rt.read_env_file(c, "demo")[KEY] == ""

    def test_up_without_env_writes_no_override_line(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        c = self._prep(tmp_path, monkeypatch)
        self._up(c, None)
        assert KEY not in rt.read_env_file(c, "demo")

    def test_a_root_the_gateway_would_not_run_stops_up_before_anything_changes(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
    ) -> None:
        from kiro_crew.agent_sdk.kas_bundle import pinned_version

        c = self._prep(tmp_path, monkeypatch)
        root = _fake_bin(tmp_path)
        (root / pinned_version() / "node").unlink()
        with pytest.raises(SystemExit):
            self._up(c, [f"{KEY}={root}"])
        assert "holds no complete engine" in capsys.readouterr().err
        assert not c.env_file("demo").exists()

    def test_up_asks_with_the_service_pin_not_the_callers_shell(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The booted service never sees a pin the caller's shell exports.
        c = self._prep(tmp_path, monkeypatch)
        root = str(_fake_bin(tmp_path))
        monkeypatch.setenv("KIROCREW_KAS_VERSION", "0.0.1-shell-only")
        self._up(c, [f"{KEY}={root}"])
        assert rt.read_env_file(c, "demo")[KEY] == root

    def test_up_asks_with_the_data_home_env_pin(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
    ) -> None:
        # A kept pod home's .env pin is what its gateway will load, so up asks with it.
        c = self._prep(tmp_path, monkeypatch)
        _data_home_pin(c, "demo", "0.0.1-dotenv-only")
        with pytest.raises(SystemExit):
            self._up(c, [f"{KEY}={_fake_bin(tmp_path)}"])
        assert "no complete engine 0.0.1-dotenv-only" in capsys.readouterr().err

    def test_a_refused_key_stops_up_before_anything_changes(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
    ) -> None:
        c = self._prep(tmp_path, monkeypatch)
        with pytest.raises(SystemExit):
            self._up(c, ["AWS_SECRET_ACCESS_KEY=abc"])
        assert "not an allowed key" in capsys.readouterr().err
        assert not c.env_file("demo").exists()

    def test_clearing_on_a_running_pod_says_it_applies_next_boot(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
    ) -> None:
        # The running gateway keeps the double until it reboots, so the clear
        # must be reported like any other boot-time setting.
        monkeypatch.setattr(rt, "IS_WINDOWS", False)
        c = self._prep(tmp_path, monkeypatch)
        self._up(c, [f"{KEY}={_fake_bin(tmp_path)}"])
        capsys.readouterr()
        self.active = True
        self._up(c, None)
        assert rt.read_env_file(c, "demo")[KEY] == ""
        err = capsys.readouterr().err
        assert "already running" in err and f"--env {KEY}=" in err
        rows = [a[2] for a, _ in self.audits if a[:2] == ("pod.up", "allowed")]
        assert "applied=next_boot" in rows[-1]
