"""``kirocrew policy profile`` and ``policy validate`` name why a profile failed to load.

A profile whose ``bind`` has no ``type`` runs as the fallback profile. The command
names the failing field in plain words, prints no traceback, and prints each
control in words rather than as a dataclass repr.
"""

from __future__ import annotations

import argparse
import json
import types

import pytest

from kiro_crew.cli_commands_security import _policy
from kiro_crew.cli_policy_text import control_text, profile_load_error
from kiro_crew.platform import context as ctx_mod
from kiro_crew.platform import governance_profiles as gp
from kiro_crew.platform.governance_parts.archetypes import (
    CapabilityGate,
    OrdinalControl,
    ScopedMap,
    ScopedRuleset,
)


@pytest.fixture(autouse=True)
def _standalone_host(_floor_monkeypatch, tmp_path):
    _floor_monkeypatch.setattr(
        ctx_mod, "current_context", lambda: types.SimpleNamespace(governance=None)
    )
    _floor_monkeypatch.setattr(gp, "_PROFILES_DIR", tmp_path)
    gp.reset_store()
    yield
    gp.reset_store()


def _write(tmp_path, name: str, body: object) -> None:
    text = body if isinstance(body, str) else json.dumps(body)
    (tmp_path / f"{name}.json").write_text(text, encoding="utf-8")


def _run(action: str, **kw) -> object:
    try:
        _policy(argparse.Namespace(policy_action=action, **kw))
    except SystemExit as exc:
        return exc.code
    return 0


def test_profile_names_the_missing_bind_type_and_prints_no_repr(tmp_path, capsys):
    _write(tmp_path, "deny-cron", {"name": "deny-cron", "bind": {"id": "web"}})
    assert _run("profile", name="deny-cron") == 0
    out = capsys.readouterr()
    assert "profile bind.type must be surface|app|task, got ''" in out.err
    assert "failed to load" in out.err
    assert "ScopedRuleset(" not in out.out and "CapabilityGate(" not in out.out
    assert "allow nothing" in out.out


def test_validate_names_the_cause_under_the_invalid_profile(tmp_path, capsys):
    _write(tmp_path, "deny-cron", {"name": "deny-cron", "bind": {"id": "web"}})
    assert _run("validate") == 1
    out = capsys.readouterr().out
    assert "profile deny-cron.json: INVALID→deny-all" in out
    assert "cause: profile bind.type must be surface|app|task, got ''" in out


def test_validate_prints_no_cause_for_a_valid_profile(tmp_path, capsys):
    _write(tmp_path, "ok", {"name": "ok", "bind": {"type": "surface", "id": "web"}})
    assert _run("validate") == 0
    out = capsys.readouterr().out
    assert "profile ok.json: OK" in out and "cause:" not in out


@pytest.mark.parametrize(
    "body, cause",
    [
        ("{not json", "the file is not valid JSON"),
        ("[]", "the file is not a JSON object"),
        (b"\xff\xfe", "the file is not UTF-8 text"),
    ],
)
def test_profile_load_error_names_each_unparseable_shape(tmp_path, body, cause):
    path = tmp_path / "bad.json"
    if isinstance(body, bytes):
        path.write_bytes(body)
    else:
        path.write_text(body, encoding="utf-8")
    assert (profile_load_error("bad") or "").startswith(cause)


def test_profile_load_error_is_none_for_a_parsing_or_absent_file(tmp_path):
    _write(tmp_path, "ok", {"name": "ok", "extends": "absent-parent"})
    assert profile_load_error("ok") is None
    assert profile_load_error("absent") is None


def test_profile_load_error_names_an_unreadable_file(tmp_path):
    (tmp_path / "dir.json").mkdir()
    assert (profile_load_error("dir") or "").startswith("the file cannot be read")


def test_control_text_reads_each_archetype_in_words():
    assert control_text(ScopedRuleset(mode="allow", allow=("a", "b"))) == "allow only: a, b"
    assert control_text(ScopedRuleset(mode="allow")) == "allow nothing"
    assert control_text(ScopedRuleset(mode="deny", deny=("x",))) == "allow all except: x"
    assert control_text(ScopedRuleset(mode="deny")) == "allow all"
    assert control_text(OrdinalControl(scale="approval", value="auto")) == "auto"
    gate = CapabilityGate(enabled=True, scopes={"hosts": ScopedRuleset(mode="deny")})
    assert control_text(gate) == "enabled; hosts: allow all"
    assert control_text(CapabilityGate(enabled=False)) == "disabled"
    members = ScopedMap(
        members=ScopedRuleset(mode="allow", allow=("slack",)),
        posture={"slack": {"users": ScopedRuleset(mode="deny")}},
    )
    assert control_text(members) == "allow only: slack; slack.users: allow all"
    both = types.SimpleNamespace(outer=ScopedRuleset(mode="deny"), inner=ScopedRuleset("allow"))
    assert control_text(both) == "allow all, and allow nothing"
    assert control_text(7) == "7"
