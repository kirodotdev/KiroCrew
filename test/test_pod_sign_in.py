"""``pods.sign_in`` and ``POD_KIRO_API_KEY``: a pod booted in ``api_key`` mode signs in with the key.

The saved mode lives in the host's ``config.json``, the key in the host's ``.env``.
The pod's boot hands the key to the gateway it ``exec``s and writes it nowhere in the
pod's home, so ``pod restart`` reads it again and ``pod down`` leaves nothing behind.
The fixtures come from ``pod_helpers.py``.
"""

from __future__ import annotations

import argparse
import json
import os
import stat
from pathlib import Path

import pytest
from pod_helpers import (  # noqa: F401 -- the autouse fixtures register by import
    _fake_node_toolchain,
    _isolate_pod_host_state,
    _ready_worktree,
    _systemd_backend,
    requires_posix_pod_lifecycle,
)

from conftest import plant_day_link
from kiro_crew import pod_host_sign_in
from kiro_crew.config.loader_credentials import CRED_POD_KIRO_API_KEY, CREDENTIAL_KEYS
from kiro_crew.config.sections_pods import PodsConfig, coerce_pod_sign_in
from kiro_crew.pod import runtime as rt
from kiro_crew.pod import sign_in as pod_sign_in
from kiro_crew.pod.config import PodConfig
from kiro_crew.testing.synthetic_credentials import synth

_KEY = "ksk_" + synth(40)
_HOST_KEY = "ksk_" + synth(40, seed=5)


def _host_home(root: Path, *, mode: str | None = "api_key", key: str | None = _KEY) -> Path:
    """A host data home holding *mode* as ``pods.sign_in`` and *key* for pods."""
    home = root / "host-crew"
    home.mkdir(parents=True, exist_ok=True)
    doc: dict = {} if mode is None else {"pods": {"sign_in": mode}}
    (home / "config.json").write_text(json.dumps(doc), encoding="utf-8")
    if key is not None:
        (home / ".env").write_text(f"OTHER=1\n{CRED_POD_KIRO_API_KEY}={key}\n", encoding="utf-8")
    return home


class TestTheSetting:
    def test_host_is_the_default_and_unknown_values_read_as_host(self) -> None:
        assert PodsConfig().sign_in == "host"
        assert PodsConfig.from_raw(None).sign_in == "host"
        assert PodsConfig.from_raw({"sign_in": "api_key"}).sign_in == "api_key"
        for value in ("API_KEY", "none", 1, None, ["api_key"]):
            assert coerce_pod_sign_in(value) == "host"

    def test_the_loader_reads_and_round_trips_it(self, tmp_path, monkeypatch) -> None:
        from kiro_crew.config.loader import KiroCrewConfig

        crew = tmp_path / "crew"
        crew.mkdir()
        (crew / "config.json").write_text(json.dumps({"pods": {"sign_in": "api_key"}}))
        monkeypatch.setenv("KIROCREW_HOME", str(crew))
        cfg = KiroCrewConfig.load()
        assert cfg.pods.sign_in == "api_key"
        assert cfg.to_dict()["pods"] == {"sign_in": "api_key", "host_login_allowed": False}

    def test_the_key_is_a_credential_no_agent_child_or_pod_inherits(
        self, tmp_path, monkeypatch
    ) -> None:
        from kiro_crew.sandbox_tiers import _AGENT_DENIED_ENV_KEYS

        assert CRED_POD_KIRO_API_KEY in CREDENTIAL_KEYS
        assert CRED_POD_KIRO_API_KEY in _AGENT_DENIED_ENV_KEYS
        monkeypatch.setenv(CRED_POD_KIRO_API_KEY, _KEY)
        env = rt.build_pod_env(PodConfig.load(), tmp_path / "pod", 7811, tmp_path)
        assert CRED_POD_KIRO_API_KEY not in env


class TestResolve:
    def test_the_saved_mode_and_key_sign_the_pod_in(self, tmp_path) -> None:
        home = _host_home(tmp_path)
        got = pod_sign_in.resolve({}, str(home))
        assert (got.mode, got.key) == ("api_key", _KEY)
        assert _KEY not in got.note and _KEY not in repr(got)

    def test_with_no_key_saved_the_pod_signs_in_as_before(self, tmp_path) -> None:
        home = _host_home(tmp_path, key=None)
        got = pod_sign_in.resolve({}, str(home))
        assert (got.mode, got.key) == ("host", "")
        assert "no Kiro API key is saved" in got.note

    def test_the_pods_own_choice_wins_over_the_saved_one(self, tmp_path) -> None:
        home = _host_home(tmp_path, mode="host")
        assert pod_sign_in.resolve({"SIGN_IN": "api_key"}, str(home)).key == _KEY
        assert pod_sign_in.resolve({"SIGN_IN": "none"}, str(_host_home(tmp_path))).mode == "none"
        assert pod_sign_in.resolve({"SIGN_IN": "host"}, str(_host_home(tmp_path))).mode == "host"

    def test_no_host_home_or_an_unknown_value_is_the_host_mode(self, tmp_path) -> None:
        assert pod_sign_in.resolve({}, "").mode == "host"
        assert pod_sign_in.resolve({"SIGN_IN": "api_key"}, "relative/home").mode == "host"
        home = _host_home(tmp_path, mode="host")
        assert pod_sign_in.resolve({"SIGN_IN": "sideways"}, str(home)).mode == "host"

    def test_the_cli_flag_records_one_mode(self) -> None:
        assert pod_sign_in.from_cli(argparse.Namespace(sign_in="api-key")) == (
            {"SIGN_IN": "api_key"},
            ["--sign-in api-key"],
        )
        assert pod_sign_in.from_cli(argparse.Namespace(sign_in=None)) == ({}, [])
        assert pod_sign_in.from_cli(argparse.Namespace()) == ({}, [])

    def test_the_parser_offers_the_three_spellings(self) -> None:
        from kiro_crew import cli_parser_admin

        parser = argparse.ArgumentParser()
        cli_parser_admin.register_pod_parser(parser.add_subparsers(dest="command"))
        args = parser.parse_args(["pod", "up", "wt", "--sign-in", "none"])
        assert args.sign_in == "none"
        with pytest.raises(SystemExit):
            parser.parse_args(["pod", "up", "wt", "--sign-in", "api_key"])


class TestApplyToEnv:
    def test_api_key_hands_over_only_the_pod_key(self) -> None:
        env = {"KIRO_API_KEY": _HOST_KEY, pod_host_sign_in.SOCKET_ENV: "/s/dashboard-1.sock"}
        pod_sign_in.apply_to_env(env, pod_sign_in.PodSignIn("api_key", _KEY))
        assert env == {"KIRO_API_KEY": _KEY}

    def test_none_drops_every_sign_in(self) -> None:
        env = {"KIRO_API_KEY": _HOST_KEY, pod_host_sign_in.SOCKET_ENV: "/s/dashboard-1.sock"}
        pod_sign_in.apply_to_env(env, pod_sign_in.PodSignIn("none"))
        assert env == {}

    def test_host_changes_nothing(self) -> None:
        env = {"KIRO_API_KEY": _HOST_KEY, pod_host_sign_in.SOCKET_ENV: "/s/dashboard-1.sock"}
        pod_sign_in.apply_to_env(env, pod_sign_in.PodSignIn())
        assert env["KIRO_API_KEY"] == _HOST_KEY and pod_host_sign_in.SOCKET_ENV in env


class TestConfigFlags:
    def test_the_flags_are_turned_on_owner_only_and_once(self, tmp_path) -> None:
        home = tmp_path / "pod"
        home.mkdir()
        (home / "config.json").write_text(json.dumps({"tunnel": {"enabled": False}}))
        assert pod_sign_in.write_pod_config_flags(home) is True
        doc = json.loads((home / "config.json").read_text())
        assert doc["agent"] == {"kas_api_key_sign_in": True, "kas_api_key_first": True}
        assert doc["tunnel"] == {"enabled": False}
        if os.name == "posix":
            assert stat.S_IMODE((home / "config.json").stat().st_mode) == 0o600
        assert pod_sign_in.write_pod_config_flags(home) is False

    def test_clearing_takes_out_only_what_the_api_key_boot_turned_on(self, tmp_path) -> None:
        home = tmp_path / "pod"
        home.mkdir()
        doc = {"agent": {"kas_api_key_first": True, "kas_api_key_sign_in": False}}
        (home / "config.json").write_text(json.dumps(doc))
        assert pod_sign_in.write_pod_config_flags(home) is True
        assert json.loads((home / "config.json").read_text())["agent"] == {
            "kas_api_key_first": True,
            "kas_api_key_sign_in": True,
        }
        assert pod_sign_in.clear_pod_config_flags(home) is True
        # The pod's own values come back, the one already on and the one it turned off.
        assert json.loads((home / "config.json").read_text()) == doc
        assert not (home / pod_sign_in.FLAGS_RECORD_NAME).exists()
        assert pod_sign_in.clear_pod_config_flags(home) is False

    def test_a_record_that_cannot_be_written_leaves_the_config_as_it_was(
        self, tmp_path, monkeypatch
    ) -> None:
        home = tmp_path / "pod"
        home.mkdir()
        doc = json.dumps({"agent": {"kas_api_key_sign_in": False}})
        (home / "config.json").write_text(doc)

        def _full(*_a, **_k):
            raise rt.PodError("No space left on device")

        monkeypatch.setattr(pod_sign_in, "_write_flags_record", _full)
        with pytest.raises(rt.PodError):
            pod_sign_in.write_pod_config_flags(home)
        assert (home / "config.json").read_text() == doc

    def test_a_settings_record_that_is_not_a_regular_file_changes_nothing(self, tmp_path) -> None:
        home = tmp_path / "pod"
        home.mkdir()
        doc = json.dumps({"agent": {"kas_api_key_first": True}})
        (home / "config.json").write_text(doc)
        (tmp_path / "elsewhere").write_text("kas_api_key_first=false\n")
        plant_day_link(home / pod_sign_in.FLAGS_RECORD_NAME, tmp_path / "elsewhere")
        with pytest.raises(rt.PodError):
            pod_sign_in.write_pod_config_flags(home)
        with pytest.raises(rt.PodError):
            pod_sign_in.clear_pod_config_flags(home)
        assert (home / "config.json").read_text() == doc

    @pytest.mark.parametrize(
        "record",
        [
            "kas_api_key_first=false kas_api_key_sign_in=fal\n",
            "kas_api_key_first=false",
            "kas_api_key_first=false other=true\n",
            "kas_api_key_first=false kas_api_key_first=true\n",
        ],
    )
    def test_a_damaged_settings_record_changes_nothing_and_is_kept(self, tmp_path, record) -> None:
        home = tmp_path / "pod"
        home.mkdir()
        doc = json.dumps({"agent": {"kas_api_key_first": True, "kas_api_key_sign_in": True}})
        (home / "config.json").write_text(doc)
        (home / pod_sign_in.FLAGS_RECORD_NAME).write_text(record)
        with pytest.raises(rt.PodError):
            pod_sign_in.clear_pod_config_flags(home)
        assert (home / "config.json").read_text() == doc
        assert (home / pod_sign_in.FLAGS_RECORD_NAME).read_text() == record

    def test_a_non_object_config_is_refused(self, tmp_path) -> None:
        home = tmp_path / "pod"
        home.mkdir()
        (home / "config.json").write_text('{"agent": []}')
        with pytest.raises(rt.PodError):
            pod_sign_in.write_pod_config_flags(home)
        assert (home / "config.json").read_text() == '{"agent": []}'

    @pytest.mark.skipif(os.name != "posix", reason="a file symlink needs POSIX here")
    def test_a_planted_link_is_refused(self, tmp_path) -> None:
        home = tmp_path / "pod"
        home.mkdir()
        victim = tmp_path / "victim.json"
        victim.write_text("{}")
        (home / "config.json").symlink_to(victim)
        with pytest.raises(rt.PodError):
            pod_sign_in.write_pod_config_flags(home)
        assert victim.read_text() == "{}"

    @pytest.mark.skipif(os.name != "posix", reason="config provenance is enforced on Linux only")
    def test_where_provenance_is_enforced_the_endorsed_copy_gets_the_flags_too(
        self, tmp_path, monkeypatch
    ) -> None:
        from kiro_crew.config import loosening_provenance
        from kiro_crew.config.loosening_provenance import LEAF_CONFIG

        home = tmp_path / "pod"
        home.mkdir()
        doc = json.dumps({"tunnel": {"enabled": False}}, indent=2)
        (home / "config.json").write_text(doc)
        monkeypatch.setattr(loosening_provenance, "enforcement_active", lambda: True)
        fd = os.open(home, os.O_RDONLY | os.O_DIRECTORY)
        try:
            with loosening_provenance.endorsing_at(fd, LEAF_CONFIG, doc):
                pass
            assert pod_sign_in.write_pod_config_flags(home) is True
            # What the pod's gateway serves, not only what is on disk.
            copy = json.loads(loosening_provenance.endorsed_copy_at(fd, LEAF_CONFIG))
            assert copy["agent"] == {"kas_api_key_sign_in": True, "kas_api_key_first": True}
            assert pod_sign_in.clear_pod_config_flags(home) is True
            assert "agent" not in json.loads(loosening_provenance.endorsed_copy_at(fd, LEAF_CONFIG))
        finally:
            os.close(fd)
        assert "agent" not in json.loads((home / "config.json").read_text())

    @pytest.mark.skipif(os.name != "posix", reason="config provenance is enforced on Linux only")
    def test_a_change_waiting_for_review_is_left_as_it_is(self, tmp_path, monkeypatch) -> None:
        from kiro_crew.config import loosening_provenance
        from kiro_crew.config.loosening_provenance import LEAF_CONFIG

        home = tmp_path / "pod"
        home.mkdir()
        monkeypatch.setattr(loosening_provenance, "enforcement_active", lambda: True)
        endorsed = json.dumps({"agent": {"kas_api_key_first": False}}, indent=2)
        on_disk = json.dumps({"agent": {"kas_api_key_first": True}}, indent=2)
        (home / "config.json").write_text(on_disk)
        fd = os.open(home, os.O_RDONLY | os.O_DIRECTORY)
        try:
            with loosening_provenance.endorsing_at(fd, LEAF_CONFIG, endorsed):
                pass
            with pytest.raises(rt.PodError, match="waiting for review"):
                pod_sign_in.write_pod_config_flags(home)
            copy = loosening_provenance.endorsed_copy_at(fd, LEAF_CONFIG).decode()
        finally:
            os.close(fd)
        # Both the owner's pending edit and what the gateway serves stay as they were.
        assert copy == endorsed and (home / "config.json").read_text() == on_disk
        assert not (home / pod_sign_in.FLAGS_RECORD_NAME).exists()

    def test_a_later_stop_using_key_in_the_pod_is_kept(self, tmp_path) -> None:
        home = tmp_path / "pod"
        home.mkdir()
        (home / "config.json").write_text("{}")
        assert pod_sign_in.write_pod_config_flags(home) is True
        # Inside the pod, the owner then presses "Stop using key".
        doc = json.loads((home / "config.json").read_text())
        doc["agent"]["kas_api_key_sign_in"] = False
        (home / "config.json").write_text(json.dumps(doc))
        pod_sign_in.clear_pod_config_flags(home)
        agent = json.loads((home / "config.json").read_text())["agent"]
        assert agent == {"kas_api_key_sign_in": False}

    @pytest.mark.parametrize(
        "agent",
        [{"kas_api_key_first": False}, {"kas_api_key_sign_in": None}, {"kas_api_key_first": 0}],
    )
    def test_a_pod_override_of_either_setting_is_refused(self, tmp_path, agent) -> None:
        home = tmp_path / "pod"
        home.mkdir()
        (home / "config.json").write_text("{}")
        (home / "config.local.json").write_text(json.dumps({"agent": agent}))
        with pytest.raises(rt.PodError, match="config.local.json"):
            pod_sign_in.write_pod_config_flags(home)
        assert (home / "config.json").read_text() == "{}"

    @pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a FIFO")
    def test_a_fifo_override_refuses_without_blocking(self, tmp_path) -> None:
        home = tmp_path / "pod"
        home.mkdir()
        (home / "config.json").write_text("{}")
        os.mkfifo(home / "config.local.json")
        with pytest.raises(rt.PodError, match="not a regular file"):
            pod_sign_in.write_pod_config_flags(home)

    @pytest.mark.parametrize("bad", ["ksk_" + "a" * 20 + "\x00x", "ksk_ with space", "\x7f" * 30])
    def test_a_key_no_environment_can_carry_is_no_key(self, bad) -> None:
        assert pod_sign_in.usable_key(bad) == ""
        assert pod_sign_in.usable_key(_KEY) == _KEY

    def test_a_second_api_key_boot_keeps_the_pods_later_stop_using_key(self, tmp_path) -> None:
        home = tmp_path / "pod"
        home.mkdir()
        (home / "config.json").write_text("{}")
        pod_sign_in.write_pod_config_flags(home)
        doc = json.loads((home / "config.json").read_text())
        doc["agent"]["kas_api_key_sign_in"] = False  # "Stop using key" in the pod
        (home / "config.json").write_text(json.dumps(doc))
        pod_sign_in.write_pod_config_flags(home)  # an api_key boot again
        pod_sign_in.clear_pod_config_flags(home)  # then host
        agent = json.loads((home / "config.json").read_text())["agent"]
        assert agent == {"kas_api_key_sign_in": False}

    @pytest.mark.parametrize("value", ['"false"', "0", "null"])
    def test_a_setting_that_is_not_true_or_false_is_left_alone(self, tmp_path, value) -> None:
        home = tmp_path / "pod"
        home.mkdir()
        doc = '{"agent": {"kas_api_key_sign_in": %s}}' % value
        (home / "config.json").write_text(doc)
        with pytest.raises(rt.PodError, match="not true or false"):
            pod_sign_in.write_pod_config_flags(home)
        assert (home / "config.json").read_text() == doc

    @pytest.mark.parametrize("body", ["[]", '"x"', "1"])
    def test_an_override_that_is_not_an_object_is_refused(self, tmp_path, body) -> None:
        home = tmp_path / "pod"
        home.mkdir()
        (home / "config.json").write_text("{}")
        (home / "config.local.json").write_text(body)
        with pytest.raises(rt.PodError, match="not a JSON object"):
            pod_sign_in.write_pod_config_flags(home)

    @pytest.mark.parametrize(
        "value",
        ["x", "short12", "ksk_" + "a" * 20, "ksk_a#b" + "c" * 10, "ksk_a'b" + "c" * 10, "k" * 4097],
    )
    def test_a_resolved_key_follows_the_typed_key_rule(self, value) -> None:
        from kiro_crew.dashboard.handlers.kas_api_key import key_problem

        assert (pod_sign_in.usable_key(value) == "") == bool(key_problem(value))

    def test_a_config_nested_past_the_decoder_limit_refuses_cleanly(self, tmp_path) -> None:
        home = tmp_path / "pod"
        home.mkdir()
        (home / "config.json").write_text("[" * 100000 + "]" * 100000)
        with pytest.raises(rt.PodError):
            pod_sign_in.write_pod_config_flags(home)

    def test_a_key_longer_than_an_environment_entry_takes_is_no_key(self) -> None:
        assert pod_sign_in.usable_key("k" * 5000) == ""

    def test_a_pod_override_that_turns_key_sign_in_off_is_refused(self, tmp_path) -> None:
        home = tmp_path / "pod"
        home.mkdir()
        (home / "config.json").write_text("{}")
        (home / "config.local.json").write_text(
            json.dumps({"agent": {"kas_api_key_sign_in": False}})
        )
        with pytest.raises(rt.PodError, match="config.local.json"):
            pod_sign_in.write_pod_config_flags(home)
        assert (home / "config.json").read_text() == "{}"


def _all_bytes(root: Path) -> bytes:
    return b"".join(p.read_bytes() for p in root.rglob("*") if p.is_file() and not p.is_symlink())


@requires_posix_pod_lifecycle
class TestBoot:
    def _boot(self, root: Path, monkeypatch, env_file: dict[str, str]) -> tuple[PodConfig, dict]:
        monkeypatch.setenv("KIROCREW_POD_ENV_DIR", str(root / "env"))
        monkeypatch.setenv("KIROCREW_POD_ROOT", str(root / "pods"))
        # A key the service manager's environment carries must not reach an api_key pod.
        monkeypatch.setenv("KIRO_API_KEY", _HOST_KEY)
        c = PodConfig.load()
        rt.pin_checkout(c, "x", _ready_worktree(root, "x"))
        rt.write_env_file(c, "x", env_file)
        seen: list[dict[str, str]] = []
        monkeypatch.setattr(rt, "derive_port", lambda cfg, n: 7811)
        monkeypatch.setattr(os, "execve", lambda path, argv, e: seen.append(e))
        rt.boot(c, "x")
        assert len(seen) == 1, "boot did not exec exactly once"
        return c, seen[0]

    def test_an_api_key_pod_gets_the_key_in_its_env_and_nowhere_on_disk(
        self, tmp_path, monkeypatch, capsys
    ) -> None:
        home = _host_home(tmp_path)
        c, env = self._boot(tmp_path, monkeypatch, {"HOST_HOME": str(home)})
        assert env["KIRO_API_KEY"] == _KEY
        assert CRED_POD_KIRO_API_KEY not in env
        assert pod_host_sign_in.SOCKET_ENV not in env
        pod_home = c.home_dir("x")
        agent = json.loads((pod_home / "config.json").read_text())["agent"]
        assert agent["kas_api_key_sign_in"] is True and agent["kas_api_key_first"] is True
        assert _KEY.encode() not in _all_bytes(pod_home)
        assert _KEY not in capsys.readouterr().out
        assert pod_sign_in.applied_mode(pod_home) == "api_key"
        # `pod restart` boots again from the same home and reads the key again.
        seen: list[dict[str, str]] = []
        monkeypatch.setattr(os, "execve", lambda path, argv, e: seen.append(e))
        rt.boot(c, "x")
        assert seen[0]["KIRO_API_KEY"] == _KEY
        # `pod down`: the home goes, and with it every trace of the sign-in.
        assert rt.cleanup_home(c, "x") == 0
        assert not pod_home.exists()

    def test_a_host_mode_pod_boots_as_before(self, tmp_path, monkeypatch) -> None:
        home = _host_home(tmp_path, mode="host")
        c, env = self._boot(tmp_path, monkeypatch, {"HOST_HOME": str(home)})
        assert env["KIRO_API_KEY"] == _HOST_KEY
        assert "agent" not in json.loads((c.home_dir("x") / "config.json").read_text())
        assert pod_sign_in.applied_mode(c.home_dir("x")) == "host"

    def test_the_boot_records_its_mode_in_the_host_home_for_the_exec_d_process(
        self, tmp_path, monkeypatch
    ) -> None:
        """The record the lend reads: in the host's data home, bound to this process,
        which the boot replaces with the gateway (#57207)."""
        home = _host_home(tmp_path, mode="host")
        self._boot(tmp_path, monkeypatch, {"HOST_HOME": str(home)})
        assert pod_sign_in.booted_mode(home, "x", os.getpid()) == "host"
        assert pod_sign_in.booted_mode(home, "x", os.getpid() + 1) is None

    @pytest.mark.parametrize("leave", ["mode", "key"])
    def test_a_boot_after_api_key_puts_the_keys_settings_back(
        self, tmp_path, monkeypatch, leave
    ) -> None:
        home = _host_home(tmp_path)
        c, _env = self._boot(tmp_path, monkeypatch, {"HOST_HOME": str(home)})
        pod_config = c.home_dir("x") / "config.json"
        assert json.loads(pod_config.read_text())["agent"]["kas_api_key_first"] is True
        # The owner switches pods back to host, or removes the key (api_key reads as host).
        _host_home(tmp_path, **({"mode": "host"} if leave == "mode" else {"key": None}))
        if leave == "key":
            (home / ".env").write_text("OTHER=1\n", encoding="utf-8")
        seen: list[dict[str, str]] = []
        monkeypatch.setattr(os, "execve", lambda path, argv, e: seen.append(e))
        rt.boot(c, "x")
        # As a pod that never signed in with the saved key: an inherited key does not
        # jump ahead of a stored sign-in.
        assert seen[0]["KIRO_API_KEY"] == _HOST_KEY
        assert "agent" not in json.loads(pod_config.read_text())
        assert pod_sign_in.applied_mode(c.home_dir("x")) == "host"

    def test_a_pod_up_sign_in_none_starts_signed_out(self, tmp_path, monkeypatch) -> None:
        home = _host_home(tmp_path)
        c, env = self._boot(tmp_path, monkeypatch, {"HOST_HOME": str(home), "SIGN_IN": "none"})
        assert "KIRO_API_KEY" not in env
        assert pod_sign_in.applied_mode(c.home_dir("x")) == "none"

    def test_an_api_key_boot_that_falls_back_to_host_puts_the_settings_back(
        self, tmp_path, monkeypatch
    ) -> None:
        home = _host_home(tmp_path)
        c, _env = self._boot(tmp_path, monkeypatch, {"HOST_HOME": str(home)})
        pod_home = c.home_dir("x")
        assert json.loads((pod_home / "config.json").read_text())["agent"]["kas_api_key_first"]
        # The pod's own override now pins a setting: the next api_key boot falls back.
        (pod_home / "config.local.json").write_text('{"agent": {"kas_api_key_first": false}}')
        seen: list[dict[str, str]] = []
        monkeypatch.setattr(os, "execve", lambda path, argv, e: seen.append(e))
        rt.boot(c, "x")
        assert pod_sign_in.applied_mode(pod_home) == "host"
        assert "agent" not in json.loads((pod_home / "config.json").read_text())

    def test_a_refused_restart_leaves_the_last_applied_mode(self, tmp_path, monkeypatch) -> None:
        from kiro_crew.pod import env_overrides

        home = _host_home(tmp_path)
        c, _env = self._boot(tmp_path, monkeypatch, {"HOST_HOME": str(home)})
        assert pod_sign_in.applied_mode(c.home_dir("x")) == "api_key"
        _host_home(tmp_path, mode="host")
        # The pod's engine root does not resolve now: the restart refuses before the gateway.
        monkeypatch.setattr(env_overrides, "engine_root_unhonoured", lambda data, applied: True)
        execs: list[object] = []
        monkeypatch.setattr(os, "execve", lambda *a: execs.append(a))
        assert rt.boot(c, "x") != 0 and not execs
        assert pod_sign_in.applied_mode(c.home_dir("x")) == "api_key"
        # Nor did the refused boot put the key's settings back: nothing it wrote.
        agent = json.loads((c.home_dir("x") / "config.json").read_text())["agent"]
        assert agent["kas_api_key_sign_in"] is True

    def test_an_engine_probe_that_times_out_refuses_before_any_sign_in_write(
        self, tmp_path, monkeypatch
    ) -> None:
        import subprocess

        from kiro_crew.pod import env_overrides

        home = _host_home(tmp_path)
        c, _env = self._boot(tmp_path, monkeypatch, {"HOST_HOME": str(home)})
        pod_config = (c.home_dir("x") / "config.json").read_bytes()
        _host_home(tmp_path, mode="host")
        root = tmp_path / "engine-root"
        root.mkdir()
        rt.write_env_file(
            c, "x", {"HOST_HOME": str(home), env_overrides.KAS_ENGINE_DIR_KEY: str(root)}
        )
        real = subprocess.run

        def _run(argv, *a, **k):
            if env_overrides._ENGINE_PROBE in argv:
                raise subprocess.TimeoutExpired(argv, k.get("timeout", 0))
            return real(argv, *a, **k)

        monkeypatch.setattr(subprocess, "run", _run)
        execs: list[object] = []
        monkeypatch.setattr(os, "execve", lambda *a: execs.append(a))
        assert rt.boot(c, "x") != 0 and not execs
        assert pod_sign_in.applied_mode(c.home_dir("x")) == "api_key"
        assert (c.home_dir("x") / "config.json").read_bytes() == pod_config

    @pytest.mark.parametrize(
        "env_text, why",
        [
            ("OTHER=1\n", "no Kiro API key is saved"),
            (f"{CRED_POD_KIRO_API_KEY}=secret://gone\n", "resolves to no usable key"),
            (None, ".env could not be read"),
        ],
    )
    def test_an_api_key_boot_with_no_key_says_why(self, tmp_path, env_text, why) -> None:
        home = _host_home(tmp_path, key=None)
        if env_text is None:
            (home / ".env").write_bytes("OTHER=1\n".encode("utf-16"))
        else:
            (home / ".env").write_text(env_text, encoding="utf-8")
        got = pod_sign_in.resolve({}, str(home))
        assert got.mode == "host" and why in got.note, got.note

    def test_a_record_the_disk_refuses_does_not_stop_the_boot(self, tmp_path, monkeypatch) -> None:
        home = _host_home(tmp_path, mode="host")

        def _full(*_a, **_k):
            raise OSError(28, "No space left on device")

        # An earlier boot recorded api_key; this one cannot write its own record.
        c, _env = self._boot(tmp_path, monkeypatch, {"HOST_HOME": str(_host_home(tmp_path))})
        assert pod_sign_in.applied_mode(c.home_dir("x")) == "api_key"
        home = _host_home(tmp_path, mode="host")
        monkeypatch.setattr(pod_sign_in, "record_applied", _full)
        _c, env = self._boot(tmp_path, monkeypatch, {"HOST_HOME": str(home)})
        assert env["KIRO_API_KEY"] == _HOST_KEY
        # The earlier record does not speak for this boot (the lend reads it).
        assert pod_sign_in.applied_mode(c.home_dir("x")) is None

    def test_api_key_with_no_key_saved_records_what_it_applied(self, tmp_path, monkeypatch) -> None:
        home = _host_home(tmp_path, key=None)
        c, _env = self._boot(tmp_path, monkeypatch, {"HOST_HOME": str(home)})
        assert pod_sign_in.applied_mode(c.home_dir("x")) == "host"

    @pytest.mark.parametrize("mode", ["api_key", "host", "none"])
    def test_a_detached_boot_applies_each_mode_and_the_key_stays_off_argv(
        self, tmp_path, monkeypatch, mode
    ) -> None:
        from kiro_crew.pod import detached

        home = _host_home(tmp_path)
        monkeypatch.setenv(CRED_POD_KIRO_API_KEY, _KEY)
        run_id = "r" * 32
        monkeypatch.setenv(detached.RUN_ID_ENV, run_id)
        attached: list[dict[str, str]] = []
        # The real one points this process's stdout and stderr at gateway.log.
        monkeypatch.setattr(detached, "attach_gateway_output", lambda h, e: attached.append(e))
        sign_in = {"api_key": {}, "host": {"SIGN_IN": "host"}, "none": {"SIGN_IN": "none"}}[mode]
        monkeypatch.setenv("KIROCREW_POD_ENV_DIR", str(tmp_path / "env"))
        monkeypatch.setenv("KIROCREW_POD_ROOT", str(tmp_path / "pods"))
        c = PodConfig.load()
        rt.pin_checkout(c, "x", _ready_worktree(tmp_path, "x"))
        rt.write_env_file(c, "x", {"HOST_HOME": str(home), **sign_in})
        monkeypatch.setattr(rt, "derive_port", lambda cfg, n: 7811)
        execs: list[tuple[list[str], dict[str, str]]] = []
        monkeypatch.setattr(os, "execve", lambda path, argv, e: execs.append((list(argv), e)))
        rt.boot(c, "x")
        assert len(execs) == 1, "boot did not exec exactly once"
        argv, env = execs[0]
        assert attached and attached[0] is env
        assert pod_sign_in.applied_mode(c.home_dir("x")) == mode
        assert argv[1] == "gateway" and all(_KEY not in arg for arg in argv)
        if mode == "api_key":
            assert env["KIRO_API_KEY"] == _KEY
        if mode == "none":
            assert "KIRO_API_KEY" not in env
        # What `pod up` hands the detached boot carries neither key, whatever its shell held.
        child = detached.child_env(c, run_id)
        assert "KIRO_API_KEY" not in child and CRED_POD_KIRO_API_KEY not in child
        assert child[detached.RUN_ID_ENV] == run_id


class TestAppliedMode:
    """What ``pod status --json`` and ``pod ls --json`` report as ``sign_in``."""

    def test_a_recorded_mode_reads_back_and_holds_no_key(self, tmp_path) -> None:
        for mode in pod_sign_in.MODES:
            pod_sign_in.record_applied(tmp_path, mode)
            assert pod_sign_in.applied_mode(tmp_path) == mode
        record = tmp_path / pod_sign_in.RECORD_NAME
        assert record.read_text() == "host_login\n"
        if os.name == "posix":
            assert stat.S_IMODE(record.stat().st_mode) == 0o600
        with pytest.raises(ValueError):
            pod_sign_in.record_applied(tmp_path, _KEY)

    def test_a_pod_booted_before_the_record_existed_reports_null(self, tmp_path) -> None:
        assert pod_sign_in.applied_mode(tmp_path) is None
        assert pod_sign_in.applied_mode(tmp_path / "no-such-home") is None

    @pytest.mark.parametrize("body", ["sideways\n", "", "api_key" * 20, "\xff"])
    def test_a_record_that_is_not_a_mode_reports_null(self, tmp_path, body) -> None:
        (tmp_path / pod_sign_in.RECORD_NAME).write_bytes(body.encode("latin-1"))
        assert pod_sign_in.applied_mode(tmp_path) is None

    def test_a_linked_record_is_not_read(self, tmp_path) -> None:
        target = tmp_path / "elsewhere"
        target.write_text("api_key\n")
        home = tmp_path / "home"
        home.mkdir()
        plant_day_link(home / pod_sign_in.RECORD_NAME, target)
        assert pod_sign_in.applied_mode(home) is None


class TestCliJson:
    @pytest.fixture
    def plane(self, tmp_path, monkeypatch) -> PodConfig:
        monkeypatch.setenv("KIROCREW_POD_ROOT", str(tmp_path / "pods"))
        monkeypatch.setenv("KIROCREW_POD_ENV_DIR", str(tmp_path / "env"))
        monkeypatch.setattr(rt, "_git_worktrees", lambda ref: {})
        monkeypatch.setattr(rt, "require_backend", lambda: None)
        monkeypatch.setattr(rt, "derive_port", lambda cfg, n: 7811)
        monkeypatch.setattr(rt, "is_active", lambda cfg, n: False)
        monkeypatch.setattr(rt, "health", lambda cfg, n, p, timeout=3: 0)
        monkeypatch.setattr(rt, "active_names", lambda cfg: {"alpha", "beta"})
        cfg = PodConfig.load()
        cfg.pods_dir.mkdir(parents=True)
        return cfg

    def test_status_and_ls_report_the_recorded_mode_or_null(self, plane, capsys) -> None:
        from kiro_crew.pod import cli as pod_cli

        home = rt.pod_home(plane, "alpha")
        home.mkdir(parents=True)
        pod_sign_in.record_applied(home, "api_key")
        pod_cli._status(plane, argparse.Namespace(name="alpha", json=True))
        assert json.loads(capsys.readouterr().out)["sign_in"] == "api_key"
        pod_cli._status(plane, argparse.Namespace(name="beta", json=True))
        assert json.loads(capsys.readouterr().out)["sign_in"] is None
        pod_cli._ls(plane, argparse.Namespace(json=True))
        rows = {row["name"]: row["sign_in"] for row in json.loads(capsys.readouterr().out)}
        assert rows == {"alpha": "api_key", "beta": None}
