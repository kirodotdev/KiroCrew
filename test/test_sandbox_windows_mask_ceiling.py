"""The Windows harness mask's hold on a named policy file (its ``ceiling``).

``KIROCREW_SECURITY_POLICY`` or ``KIROCREW_ADMISSION_POLICY`` can name a policy file
outside the data home. These tests pin which value the plan holds, that a file this
account may only read is left as it is, and that the start refuses, before anything is
labelled, while a folder the harness writes holds the file, and the keeper stops the
harness while any folder above it lets Low write. The keeper stand-in is
``test_sandbox_windows_mask``'s.
"""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest
from test_sandbox_windows_mask import _keeper

from kiro_crew import sandbox_windows
from kiro_crew import sandbox_windows_launcher as launcher
from kiro_crew.testing.links import make_dir_link


@pytest.mark.parametrize("kind", ["folder", "missing", "file-and-separator"])
def test_the_ceiling_holds_a_policy_value_naming_a_file_only(kind, monkeypatch, tmp_path) -> None:
    """A folder would refuse the start and a missing file has nothing to hold. Its loader
    drops a trailing separator, so the file it reads is held, not that spelling (no file)."""
    named = tmp_path / "ops" / "admission_policy.json"
    named.parent.mkdir()
    if kind == "folder":
        named.mkdir()
    held = kind == "file-and-separator"
    if held:
        named.write_text("{}", encoding="utf-8")
    monkeypatch.delenv("KIROCREW_SECURITY_POLICY", raising=False)
    monkeypatch.setenv("KIROCREW_ADMISSION_POLICY", f"{named}{os.sep if held else ''}")
    (tmp_path / "run").mkdir()
    monkeypatch.setattr(sandbox_windows, "_ensure_run_dir", lambda: str(tmp_path / "run"))
    monkeypatch.setattr(sandbox_windows, "config_dir", lambda: tmp_path / "data")
    _argv, plan_path = sandbox_windows.mask_argv(
        ["codex"], mode="auto", hidden=[str(tmp_path / ".aws")], state=()
    )
    wanted = list(dict.fromkeys([str(named), os.path.realpath(named)])) if held else []
    assert launcher.load_plan(plan_path)["ceiling"] == wanted


def test_a_policy_file_the_account_may_only_read_is_left_as_it_is(monkeypatch, tmp_path) -> None:
    """A managed policy file this account may not relabel answers "access denied" and stays
    as it is while neither it nor a folder above it lets Low write. A Low folder above it,
    a Low link on the path its loader opens, a Low label on it or a link at it refuses the
    start and stops the harness like any hidden path."""
    policy = tmp_path / "managed" / "admission_policy.json"
    policy.parent.mkdir()
    policy.write_text("{}", encoding="utf-8")
    make_dir_link(tmp_path / "linked", policy.parent)
    spelled = str(tmp_path / "linked" / policy.name)
    monkeypatch.delenv("KIROCREW_SECURITY_POLICY", raising=False)
    monkeypatch.setenv("KIROCREW_ADMISSION_POLICY", f" {spelled} ")
    (tmp_path / "run").mkdir()
    monkeypatch.setattr(sandbox_windows, "_ensure_run_dir", lambda: str(tmp_path / "run"))
    monkeypatch.setattr(sandbox_windows, "config_dir", lambda: tmp_path / "data")
    _argv, plan_path = sandbox_windows.mask_argv(
        ["codex"], mode="auto", hidden=[str(policy)], state=()
    )
    plan = launcher.load_plan(plan_path)
    real = os.path.realpath(policy)
    assert plan["ceiling"] == [spelled, real], "as its loader spells it, and resolved"
    mask, written, _home = _keeper(
        monkeypatch, tmp_path, set(), hide=plan["hide"], ceiling=plan["ceiling"]
    )
    fake_open = launcher.open_entry

    def open_entry(kernel32, path):
        if path == real:
            raise OSError(5, "access denied")
        return fake_open(kernel32, path)

    facts: dict[str, tuple] = {}
    monkeypatch.setattr(launcher, "open_entry", open_entry)
    monkeypatch.setattr(launcher, "entry_label", lambda _a, _k, path: facts.get(path, (0, None)))
    mask._kernel32 = SimpleNamespace(Sleep=lambda _ms: None)
    mask.apply(b"user")
    for _ in range(launcher.KEEP_FAILURE_TICKS):
        assert mask.keep() is False
    assert written == []

    refused = r"1 hidden path\(s\) could not be protected \(first error 5\)"

    def refuses(name: str, attributes: int, label: tuple | None, why: str) -> None:
        facts[name] = (attributes, label)
        with pytest.raises(launcher.Refusal, match=refused):
            mask.apply(b"user")
        for _ in range(launcher.KEEP_FAILURE_TICKS - 1):
            assert mask.keep() is False
        assert mask.keep() is True, why
        del facts[name]
        assert mask.keep() is False, "unlabelled again: the keeper accepts it"

    low = (*launcher.WRITABLE, 0)
    folder, link = launcher._FILE_ATTRIBUTE_DIRECTORY, launcher._FILE_ATTRIBUTE_REPARSE_POINT
    # One Low folder above it lets Low move the file aside and write another at its name.
    refuses(os.path.dirname(real), folder, low, "a file in a Low folder must stop the harness")
    refuses(os.path.dirname(spelled), link, low, "so must a Low link on the path it is read by")
    refuses(real, 0, low, "a policy file Low can write must stop the harness")
    refuses(real, link, None, "a policy file that is a link must stop the harness")
    assert written == []


def test_a_hidden_policy_file_in_a_folder_low_may_write_refuses(monkeypatch, tmp_path) -> None:
    """Hiding a policy file in a project folder is not enough: the harness could rename
    the folder, make it again and write another file at the name. So the start refuses
    and the keeper stops the harness until no folder above the file lets Low write."""
    policy = tmp_path / "project" / "sub" / "admission_policy.json"
    policy.parent.mkdir(parents=True)
    policy.write_text("{}", encoding="utf-8")
    hide = [str(policy)]
    mask, written, _home = _keeper(monkeypatch, tmp_path, set(), hide=hide, ceiling=hide)
    facts = {str(policy.parent): (launcher._FILE_ATTRIBUTE_DIRECTORY, (*launcher.WRITABLE, 0))}

    def entry_label(_advapi32, _kernel32, path):
        os.lstat(path)  # A missing name raises error 2, as the real one does.
        return facts.get(path, (0, None))

    monkeypatch.setattr(launcher, "entry_label", entry_label)
    refused = r"1 hidden path\(s\) could not be protected \(first error 5\)"
    with pytest.raises(launcher.Refusal, match=refused):
        mask.apply(b"user")
    for _ in range(launcher.KEEP_FAILURE_TICKS - 1):
        assert mask.keep() is False
    assert mask.keep() is True, "a hidden policy file Low can replace must stop the harness"
    facts.clear()
    mask.apply(b"user")
    assert mask.keep() is False
    assert written == ["project/sub/admission_policy.json"]
    assert written.wanted["project/sub/admission_policy.json"] == launcher.HIDE
    # A write folder above the file refuses before anything is labelled: labelling it
    # Low first would leave the folder writable after the refusal.
    write = [str(policy.parent.parent)]
    again = tmp_path / "again"  # A home of its own: ``_keeper`` makes one afresh.
    mask, written, _home = _keeper(monkeypatch, again, set(), hide=hide, ceiling=hide, write=write)
    with pytest.raises(launcher.Refusal, match="a folder the harness writes holds a governance"):
        mask.apply(b"user")
    assert written == []
    # So does a state folder that holds it, named by the harness's own variable.
    state = [{"env": "CODEX_HOME", "home": [".codex"], "leaf": ""}]
    held = tmp_path / "held"
    mask, written, _home = _keeper(monkeypatch, held, set(), hide=hide, ceiling=hide, state=state)
    mask = launcher.Mask(mask._plan, None, None, {"CODEX_HOME": str(policy.parent)})
    with pytest.raises(launcher.Refusal, match="a folder the harness writes holds a governance"):
        mask.apply(b"user")
    assert written == []
    # A policy file that is not there yet is not protected (its loader fails closed).
    policy.unlink()
    gone = tmp_path / "gone"
    mask, written, _home = _keeper(monkeypatch, gone, set(), hide=hide, ceiling=hide, write=write)
    mask.apply(b"user")
    assert mask.keep() is False, "a write folder that would hold it starts, as before"
