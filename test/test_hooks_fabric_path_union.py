"""With the runtime fabric on, the two path tiers keep every refusal main's tiers give.

``hooks_fabric.rule_sensitive_path`` and ``hooks_fabric.tier_param_paths`` run main's
tier first and return its refusal; only when main allows do they judge a KAS built-in's
path again against the session's folder (``ToolCall.path_base_dir``). So on refuses
whenever main refuses, and also whenever the session-anchored check refuses.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from kiro_crew import hooks, hooks_fabric, security
from kiro_crew.hooks import TOOL_DENY, HookManager
from kiro_crew.testing.links import make_dir_link

pytestmark = pytest.mark.xdist_group("hooks_fabric_path_union")


def _secret() -> Path:
    return Path.home() / ".ssh" / "id_rsa"


def _via_root(target: Path, anchor: Path) -> str:
    """``target`` relative to ``anchor``, climbing all the way to the root first.

    Not ``os.path.relpath``, which raises on Windows when the two sit on different
    drives. The climb stops at the root, so the same text also lands on ``target`` when
    it is read from the process directory instead of ``anchor``, as main reads it.
    """
    return "/".join([".."] * (len(anchor.parts) - 1) + list(target.parts[1:]))


def _facts(raw_params: dict | None, base: str | None, **extra: object) -> SimpleNamespace:
    call = SimpleNamespace(
        raw_params=raw_params, path_base_dir=base, names_fetch_url=lambda _t: False
    )
    fields: dict[str, object] = {
        "exempt_command": None,
        "exempt_identity": None,
        "judged_normalized": None,
    }
    fields.update(extra)
    return SimpleNamespace(call=call, **fields)


@pytest.fixture
def dirs(tmp_path, tmp_path_factory, monkeypatch):
    """``<tmp>`` is the process directory; ``<tmp>/sess`` is the session's folder.

    The home is a sibling of ``<tmp>`` under pytest's base directory, with a ``.ssh`` in
    it: a Windows junction is refused when its target is missing, and a runner's real
    home need not have one. Outside ``<tmp>`` so a climb from it still climbs.
    """
    home = tmp_path_factory.mktemp("home")
    (home / ".ssh").mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    security._home_targets_cache.clear()
    sess = tmp_path / "sess"
    sess.mkdir()
    monkeypatch.chdir(tmp_path)
    yield tmp_path, sess
    security._home_targets_cache.clear()


def _kas_read(path: str, cwd: str):
    return HookManager().on_tool_call(
        "notes",
        agent="kirocrew-worker",
        tool_kind="read",
        raw_params={"path": path},
        spec_write_cwd=cwd,
        mcp_identity_trusted=True,
        kas_builtin_ids=True,
    )


@pytest.mark.parametrize("on", [False, True], ids=["off", "on"])
def test_a_climb_main_refuses_at_the_process_directory_is_refused(request, dirs, on) -> None:
    if on:
        request.getfixturevalue("runtime_fabric_on")
    tmp, sess = dirs
    climb = _via_root(_secret(), tmp)
    result = _kas_read(climb, str(sess))
    assert result.action == TOOL_DENY and result.tier == "param-paths", result.reason


def test_a_path_sensitive_only_at_the_session_folder_is_refused(dirs) -> None:
    _tmp, sess = dirs
    make_dir_link(sess / "keys", _secret().parent)  # only the session folder has it
    rel = "keys/id_rsa"
    assert hooks._tier_param_paths(_facts({"path": rel}, None), None) is None
    verdict = hooks_fabric.tier_param_paths(_facts({"path": rel}, str(sess)), None)
    assert verdict is not None and verdict.action == TOOL_DENY
    assert hooks_fabric.rule_sensitive_path(_facts(None, str(sess)), rel)


def test_a_path_sensitive_at_neither_is_allowed(dirs) -> None:
    _tmp, sess = dirs
    facts = _facts({"path": "calc.py"}, str(sess))
    assert hooks_fabric.tier_param_paths(facts, None) is None
    assert hooks_fabric.rule_sensitive_path(facts, "calc.py") is None


def test_an_absolute_sensitive_path_is_refused_with_or_without_a_base(dirs) -> None:
    _tmp, sess = dirs
    secret = str(_secret())
    for base in (None, str(sess)):
        assert hooks_fabric.tier_param_paths(_facts({"path": secret}, base), None)
        assert hooks_fabric.rule_sensitive_path(_facts(None, base), secret)


def test_with_no_base_each_tier_is_mains_answer(dirs) -> None:
    tmp, _sess = dirs
    climb = _via_root(_secret(), tmp)
    for path in (climb, "calc.py", str(_secret())):
        facts = _facts({"path": path}, None)
        on = hooks_fabric.tier_param_paths(facts, None)
        main = hooks._tier_param_paths(facts, None)
        assert (on and on.reason) == (main and main.reason)
        assert hooks_fabric.rule_sensitive_path(facts, path) == hooks._rule_sensitive_path(
            facts, path
        )


def test_the_truncated_arguments_deny_still_fires(dirs) -> None:
    _tmp, sess = dirs
    big = {"operations": [{"path": f"f{i}.txt"} for i in range(5000)]}
    verdict = hooks_fabric.tier_param_paths(_facts(big, str(sess)), None)
    assert verdict is not None and "too large to verify" in (verdict.reason or "")


def test_mains_exemptions_skip_the_anchored_check_too(dirs) -> None:
    _tmp, sess = dirs
    make_dir_link(sess / "keys", _secret().parent)
    rel = "keys/id_rsa"
    assert hooks_fabric.rule_sensitive_path(_facts(None, str(sess)), rel)
    for field in ("exempt_command", "exempt_identity"):
        assert (
            hooks_fabric.rule_sensitive_path(_facts(None, str(sess), **{field: rel}), rel) is None
        )


def _inputs(tmp: Path, sess: Path) -> list[str]:
    home = Path.home()
    secret = _secret()
    to_proc = _via_root(secret, tmp)
    to_sess = _via_root(secret, sess)
    make_dir_link(tmp / "proc-link", home / ".ssh")
    make_dir_link(sess / "sess-link", home / ".ssh")
    make_dir_link(tmp / "plain-link", sess)
    return [
        to_proc,
        to_sess,
        "./" + to_proc,
        "./" + to_sess,
        to_proc.replace("/", "//"),
        to_sess + "/../id_rsa",
        "../" + to_sess,
        "~/.ssh/id_rsa",
        "~/.ssh",
        "~/.aws/credentials",
        "~/notes.txt",
        str(secret),
        str(home / ".ssh"),
        str(home / ".aws" / "credentials"),
        str(sess / ".." / _via_root(secret, tmp)),
        "proc-link/id_rsa",
        "sess-link/id_rsa",
        "plain-link/calc.py",
        "plain-link/sess-link/id_rsa",
        "calc.py",
        "sub/dir/file.txt",
        "../sess/calc.py",
        "..",
        ".",
        "../../../../../../../../../../etc/hostname",
        "Read File",
        "List Directory",
        "Write File",
        _via_root(home / ".aws" / "credentials", tmp),
        _via_root(home / ".aws" / "credentials", sess),
        _via_root(home / ".ssh", tmp),
        _via_root(home / ".ssh", sess),
    ]


@pytest.mark.parametrize("key", ["path", "file_path", "filePath"])
def test_on_refuses_every_input_main_refuses(dirs, key) -> None:
    tmp, sess = dirs
    inputs = _inputs(tmp, sess)
    assert len(inputs) >= 30
    main_refused = 0
    for value in inputs:
        for raw in ({key: value}, {"nested": {key: value}}):
            main = hooks._tier_param_paths(_facts(raw, None), None)
            on = hooks_fabric.tier_param_paths(_facts(raw, str(sess)), None)
            if main is not None:
                main_refused += 1
                assert on is not None, (raw, main.reason)
        main_title = hooks._rule_sensitive_path(_facts(None, None), value)
        if main_title:
            assert hooks_fabric.rule_sensitive_path(_facts(None, str(sess)), value), value
    assert main_refused
