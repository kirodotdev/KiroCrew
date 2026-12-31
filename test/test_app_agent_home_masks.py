"""An app's own agents run with folders of the person's home hidden: ``agentHomeMasks``.

An app lists ``$HOME``-relative paths in ``app.json`` (``hide``), and may name one AWS
profile (``awsProfile``). Every agent process Kiro Crew starts for a session bound to the
app's own agent (``apps.agent_launch.bind_session_app_agent``) runs with those paths
masked, and with ``~/.aws`` masked when a profile is named, also while the gateway's
``agent.sandbox`` is ``off``: the spawn is raised to the ``standard`` tier for it. A
session that is not bound to an app's agent is unchanged. These cases pin the manifest
field, the launch tail's resolution, the pool and runtime-sharing refusals, the AWS
profile config, and the standard tier's ``.config/glab-cli`` entry. The real-kernel
proof is ``test_app_agent_home_masks_real_sandbox.py``.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from kiro_crew.apps import agent_home_masks, agent_launch
from kiro_crew.apps.manifest import AppManifest
from kiro_crew.platform.interfaces import SpawnIdentity

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX paths only")

_DECL = {"hide": [".config/glab-cli", ".netrc", ".git-credentials"], "awsProfile": "app-ro"}


@pytest.fixture
def home(tmp_path, monkeypatch) -> Path:
    home = (tmp_path / "home").resolve()
    (home / ".config" / "glab-cli").mkdir(parents=True)
    (home / ".config" / "glab-cli" / "config.yml").write_text("token: stand-in\n")
    (home / ".netrc").write_text("machine example.invalid password stand-in\n")
    (home / ".aws").mkdir()
    (home / ".aws" / "credentials").write_text("[default]\nkey = stand-in\n")
    monkeypatch.setenv("HOME", str(home))
    # The gateway's own AWS config, which the test floor may point elsewhere.
    monkeypatch.setenv("AWS_CONFIG_FILE", str(home / ".aws" / "config"))
    # The runner's own ssh-agent socket folder would join the hidden set.
    monkeypatch.delenv("SSH_AUTH_SOCK", raising=False)
    # A host that can apply the masks, so these tests do not need a working sandbox;
    # the real-sandbox file runs them on one.
    monkeypatch.setattr("kiro_crew.sandbox.credential_mask_applies", lambda mode: True)
    return home


@pytest.fixture
def bound(monkeypatch):
    """Bind session ``app-sess`` to app ``demo``'s agent and serve *declaration* for it."""
    served: dict[str, object] = {"manifest": AppManifest.from_dict(_manifest(_DECL))}
    monkeypatch.setattr(agent_home_masks, "_registration_manifest", lambda app: served["manifest"])
    agent_launch.bind_session_app_agent("app-sess", "demo", "builder")
    yield served
    agent_launch.unbind_session_app_agent("app-sess")


def _manifest(decl: object) -> dict:
    return {"name": "demo", "version": "1.0.0", "agentHomeMasks": decl}


class TestTheManifestField:
    def test_it_round_trips_validates_and_is_signed(self):
        manifest = AppManifest.from_dict(_manifest(_DECL))
        assert not [error for error in manifest.validate() if "agentHomeMasks" in error]
        assert manifest.agentHomeMasks == _DECL
        assert manifest.to_dict()["agentHomeMasks"] == _DECL
        assert "agentHomeMasks" not in manifest.extra
        assert json.loads(manifest.signing_payload())["agentHomeMasks"] == _DECL
        plain = AppManifest.from_dict({"name": "demo", "version": "1.0.0"})
        assert b"agentHomeMasks" not in plain.signing_payload()

    @pytest.mark.parametrize(
        "entry",
        [
            "/etc/passwd",
            "../x",
            "a/../../b",
            "",
            ".",
            "a\\b",
            "a/./b",
            "a//b",
            "a/",
            "./a",
            ".kiro",
            ".kiro/crew/x",
            ".kirocrew",
            "c:x",
        ],
    )
    def test_an_entry_outside_the_home_or_over_the_data_home_refuses_the_manifest(self, entry):
        manifest = AppManifest.from_dict(_manifest({"hide": [entry, ".netrc"]}))
        assert manifest.agentHomeMasks == {"hide": [".netrc"]}
        assert any("agentHomeMasks.hide[0]" in error for error in manifest.validate())

    @pytest.mark.parametrize(
        "decl, message",
        [
            ([".netrc"], "agentHomeMasks must be an object"),
            ({"hide": ".netrc"}, "agentHomeMasks.hide must be a list of paths"),
            ({"hide": [".x"] * 33}, "agentHomeMasks.hide must list at most 32 paths"),
            ({"awsProfile": "bad name"}, "agentHomeMasks.awsProfile must be an AWS profile name"),
            ({"awsProfile": 3}, "agentHomeMasks.awsProfile must be an AWS profile name"),
            ({"hide": [], "other": 1}, "agentHomeMasks has an unknown key: other"),
        ],
    )
    def test_a_malformed_declaration_refuses_the_manifest(self, decl, message):
        manifest = AppManifest.from_dict(_manifest(decl))
        assert message in manifest.validate()

    def test_a_profile_masks_the_aws_folder(self):
        parsed = agent_home_masks.parse({"hide": [".netrc"], "awsProfile": "app-ro"})
        assert parsed.paths() == (".netrc", ".aws")
        assert agent_home_masks.parse(None).paths() == ()


class TestTheLaunchTail:
    def test_a_bound_app_session_is_masked_even_with_the_sandbox_off(self, home, bound):
        from kiro_crew.acp.launch_app_masks import resolve_app_home_masks

        masks = resolve_app_home_masks(SpawnIdentity("app-sess"), "off")
        assert masks.mode == "standard"
        assert set(masks.hidden_dirs) == {str(home / ".config" / "glab-cli"), str(home / ".aws")}
        # ``.git-credentials`` is absent on this home, so there is nothing to bind over.
        assert masks.hidden_files == (str(home / ".netrc"),)
        assert masks.aws_profile == "app-ro"

    def test_a_stricter_configured_tier_is_kept(self, home, bound):
        from kiro_crew.acp.launch_app_masks import resolve_app_home_masks

        assert resolve_app_home_masks(SpawnIdentity("app-sess"), "strict").mode == "strict"

    def test_a_session_not_bound_to_an_app_is_unchanged(self, home, bound):
        from kiro_crew.acp.launch_app_masks import resolve_app_home_masks

        for key in ("other-sess", ""):
            masks = resolve_app_home_masks(SpawnIdentity(key), "off")
            assert masks.mode == "off"
            assert (masks.hidden_dirs, masks.hidden_files, masks.aws_profile) == ((), (), "")

    def test_an_app_without_the_key_is_unchanged(self, home, bound):
        from kiro_crew.acp.launch_app_masks import resolve_app_home_masks

        bound["manifest"] = AppManifest.from_dict({"name": "demo", "version": "1.0.0"})
        masks = resolve_app_home_masks(SpawnIdentity("app-sess"), "off")
        assert masks.mode == "off" and masks.hidden_dirs == () and masks.hidden_files == ()

    def test_an_unreadable_manifest_refuses_the_spawn(self, home, bound):
        from kiro_crew.acp.launch import SessionMaskRefused
        from kiro_crew.acp.launch_app_masks import resolve_app_home_masks

        bound["manifest"] = None
        with pytest.raises(SessionMaskRefused, match="could not read"):
            resolve_app_home_masks(SpawnIdentity("app-sess"), "off")

    def test_a_host_that_cannot_mask_refuses_the_spawn(self, home, bound, monkeypatch):
        from kiro_crew.acp.launch import SessionMaskRefused
        from kiro_crew.acp.launch_app_masks import resolve_app_home_masks

        monkeypatch.setattr("kiro_crew.sandbox.credential_mask_applies", lambda mode: False)
        with pytest.raises(SessionMaskRefused, match="cannot hide"):
            resolve_app_home_masks(SpawnIdentity("app-sess"), "off")


class TestTheLaunchRequest:
    def _request(self, key: str):
        from kiro_crew.acp.launch import LaunchRequest

        async def _env(env, binary):
            return env

        return LaunchRequest(
            argv=["agent"],
            backend="kiro",
            sandbox_mode="off",
            extra_env={},
            scratch_label=key,
            env_before_scrub=_env,
            extra_hidden_dirs=("/already",),
            identity=SpawnIdentity(key),
        )

    def test_an_app_session_request_is_raised_and_masked(self, home, bound):
        import asyncio

        from kiro_crew.acp.launch_app_masks import apply_app_home_masks

        request, masks = asyncio.run(apply_app_home_masks(self._request("app-sess"), False))
        assert request.sandbox_mode == "standard"
        assert request.extra_hidden_dirs[0] == "/already"
        assert str(home / ".aws") in request.extra_hidden_dirs
        assert masks.masked
        assert masks.wrap_options() == {"extra_hidden_files": (str(home / ".netrc"),)}

    def test_another_session_request_is_returned_as_it_is(self, home, bound):
        import asyncio

        from kiro_crew.acp.launch_app_masks import apply_app_home_masks

        before = self._request("other-sess")
        request, masks = asyncio.run(apply_app_home_masks(before, False))
        assert request is before
        assert masks.wrap_options() == {} and not masks.masked


class TestSharedProcesses:
    def test_a_bound_app_session_does_not_take_a_pooled_process(self, home, bound):
        from kiro_crew.session_allocation_parts.cold_start_reads import (
            _session_masks_need_cold_start,
        )

        assert _session_masks_need_cold_start("app-sess") is True
        assert _session_masks_need_cold_start("other-sess") is False

    def test_a_bound_app_session_does_not_share_a_chat_runtime(self, home, bound):
        from kiro_crew.metrics.chat_runtime_share import REFUSAL_REASONS
        from kiro_crew.providers import chat_share

        # ``resolve_chat_share`` refuses with this reason, read off the loop.
        assert chat_share.session_declares_masks("app-sess") is True
        assert chat_share.session_declares_masks("other-sess") is False
        assert "app_home_masks" in REFUSAL_REASONS

    def test_an_unreadable_manifest_keeps_the_session_out_of_shared_processes(self, home, bound):
        bound["manifest"] = None
        assert agent_home_masks.session_declares_masks("app-sess") is True


class TestTheAwsProfile:
    def test_the_agent_config_holds_the_named_profile_only(self, home, tmp_path):
        (home / ".aws" / "config").write_text(
            "[default]\nregion = us-east-1\n\n"
            "[profile app-ro]\ncredential_process = stand-in --role ReadOnly\n"
            "sso_session = corp\n\n"
            "[profile admin]\ncredential_process = stand-in --role Admin\n\n"
            "[sso-session corp]\nsso_region = us-east-1\n"
        )
        scratch = tmp_path / "scratch"
        scratch.mkdir()
        env = agent_home_masks.aws_profile_env("app-ro", scratch)
        assert env["AWS_PROFILE"] == "app-ro"
        text = Path(env["AWS_CONFIG_FILE"]).read_text()
        assert "[profile app-ro]" in text and "ReadOnly" in text and "[sso-session corp]" in text
        assert "Admin" not in text and "[default]" not in text
        assert Path(env["AWS_SHARED_CREDENTIALS_FILE"]).read_text() == ""
        assert Path(env["AWS_CONFIG_FILE"]).parent.parent == scratch

    def test_a_profile_the_home_does_not_define_gets_an_empty_config(self, home, tmp_path):
        scratch = tmp_path / "scratch"
        scratch.mkdir()
        env = agent_home_masks.aws_profile_env("app-ro", scratch)
        assert env["AWS_PROFILE"] == "app-ro"
        assert Path(env["AWS_CONFIG_FILE"]).read_text() == ""

    def test_with_no_scratch_folder_nothing_is_readable(self, home):
        import os

        env = agent_home_masks.aws_profile_env("app-ro", None)
        assert env["AWS_CONFIG_FILE"] == os.devnull
        assert env["AWS_SHARED_CREDENTIALS_FILE"] == os.devnull


def test_every_tier_hides_glab_sign_in() -> None:
    from kiro_crew import sandbox_tiers

    for tier in (sandbox_tiers._STANDARD_DIRS, sandbox_tiers._STRICT_DIRS, sandbox_tiers._CC_DIRS):
        assert ".config/glab-cli" in tier


@pytest.mark.parametrize("backend", ["namespace", "seatbelt"])
def test_the_plan_masks_the_hidden_files(home, backend) -> None:
    from kiro_crew import sandbox_argv, sandbox_plan
    from kiro_crew.sandbox_app_layer import AppLayer

    netrc = str(home / ".netrc")
    plan = sandbox_argv._spawn_plan(
        getattr(sandbox_plan, f"BACKEND_{backend.upper()}"),
        "standard",
        app_layer=AppLayer(hidden_files=(netrc,)),
    )
    assert netrc in plan.sensitive_files
    plain = sandbox_argv._spawn_plan(
        getattr(sandbox_plan, f"BACKEND_{backend.upper()}"), "standard"
    )
    assert netrc not in plain.sensitive_files
