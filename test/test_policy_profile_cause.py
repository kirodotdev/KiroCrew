"""``kirocrew policy profile`` and ``policy validate`` name why a profile did not load.

The profile store logs a broken file's cause in plain words, with no traceback, and
keeps it for the command to print. Controls print in words, not as dataclass reprs.
"""

from __future__ import annotations

import argparse
import json
import logging
import types

import pytest

from kiro_crew import cli_commands_security
from kiro_crew.cli_commands_security import _policy
from kiro_crew.platform import context as ctx_mod
from kiro_crew.platform import governance_profiles as gp
from kiro_crew.platform.governance import (
    CapabilityGate,
    OrdinalControl,
    ScopedMap,
    ScopedRuleset,
    _AndRuleset,
)

_NO_BIND_TYPE = "it is not a valid profile: profile bind.type must be surface|app|task, got ''"
_DENY_CRON = {"name": "deny-cron", "bind": {"id": "cron"}}
_REPRS = ("ScopedRuleset(", "CapabilityGate(", "OrdinalControl(", "ScopedMap(")


@pytest.fixture
def profiles_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(ctx_mod, "current_context", lambda: types.SimpleNamespace(governance=None))
    monkeypatch.setattr(gp, "_PROFILES_DIR", tmp_path)
    gp.reset_store()
    yield tmp_path
    gp.reset_store()


def _control_text(control: object) -> str:
    # Looked up per call so prove.py's reverted tree fails this by assertion.
    render = getattr(cli_commands_security, "_control_text", None)
    assert render is not None, "policy prints controls without a renderer"
    return render(control)


def _run(action: str, **kw: object) -> object:
    try:
        _policy(argparse.Namespace(policy_action=action, **kw))
    except SystemExit as exc:
        return exc.code
    return 0


@pytest.mark.parametrize(
    "body, cause",
    [
        (json.dumps(_DENY_CRON).encode(), _NO_BIND_TYPE),
        (b"\xff", "the file could not be read: 'utf-8' codec can't decode byte 0xff"),
        (json.dumps({"name": "deny-cron", "extends": "gone"}).encode(), "it extends 'gone'"),
    ],
    ids=["no-bind-type", "not-utf8", "missing-parent"],
)
def test_profile_names_the_cause_with_no_traceback(profiles_dir, caplog, capsys, body, cause):
    (profiles_dir / "deny-cron.json").write_bytes(body)
    with caplog.at_level(logging.WARNING, logger=gp.__name__):
        assert _run("profile", name="deny-cron") == 0
    out = capsys.readouterr()
    assert f"failed to load ({cause}" in out.err
    store_records = [r for r in caplog.records if r.name == gp.__name__]
    assert store_records and not any(r.exc_info for r in store_records)
    assert "📄 Profile 'deny-cron'" in out.out
    assert not any(repr_start in out.out for repr_start in _REPRS)


def test_validate_prints_the_cause_under_the_invalid_profile(profiles_dir, capsys):
    (profiles_dir / "deny-cron.json").write_text(json.dumps(_DENY_CRON), encoding="utf-8")
    (profiles_dir / "ok.json").write_text(
        json.dumps({"name": "ok", "bind": {"type": "surface", "id": "web"}}), encoding="utf-8"
    )
    assert _run("validate") == 1
    lines = capsys.readouterr().out.splitlines()
    at = lines.index("   profile deny-cron.json: INVALID, unbound (no bind recovered on this load)")
    assert lines[at + 1] == f"      cause: {_NO_BIND_TYPE}"
    assert lines[-1] == "   profile ok.json: OK"


def test_each_control_prints_in_words():
    open_set = ScopedRuleset(mode="deny")
    assert _control_text(ScopedRuleset(mode="allow", allow=("a", "b"))) == "allow only: a, b"
    assert _control_text(ScopedRuleset(mode="allow")) == "allow nothing"
    assert _control_text(ScopedRuleset(mode="deny", deny=("x",))) == "allow all except: x"
    assert _control_text(ScopedRuleset(mode="allow", allow=("a\x1b[2Jb",))) == "allow only: ab"
    assert _control_text(_AndRuleset(open_set, ScopedRuleset(mode="allow"))) == (
        "allow all, and allow nothing"
    )
    assert _control_text(OrdinalControl(scale="approval", value="auto")) == "auto"
    gate = CapabilityGate(enabled=True, scopes={"hosts": open_set, "x\x1b[2Jy": open_set})
    assert _control_text(gate) == "enabled; hosts: allow all; xy: allow all"
    members = ScopedMap(
        members=ScopedRuleset(mode="allow", allow=("web",)), posture={"web": {"users": open_set}}
    )
    assert _control_text(members) == "allow only: web; web.users: allow all"
