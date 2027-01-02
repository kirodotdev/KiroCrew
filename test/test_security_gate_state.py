"""``security.gate_state``: where two states are equal, so is every verdict they stand for.

A bulk reader keeps what it made from screened files while the state stays equal, so the
claim under test is one-sided. A state may move where no verdict does, which costs that
reader a rebuild. Whatever moves the verdict of a canonical path must move the state too.
"""

from __future__ import annotations

import ast
import json
import os
from pathlib import Path

import pytest

from kiro_crew import security
from kiro_crew.agent_scratch_trees import TREE_INDEX_FILENAME
from kiro_crew.agent_sdk import kas_machine
from kiro_crew.apps import credential_masks
from kiro_crew.config.paths import SCRATCH_ROOT_ENV
from kiro_crew.security import gate_state, paths, paths_targets
from kiro_crew.testing.links import make_dir_link

pytestmark = pytest.mark.skipif(
    os.name == "nt", reason="on Windows the state decides no path, so each is asked itself"
)


@pytest.fixture(name="home")
def home_fixture(tmp_path, monkeypatch):
    """A ``$HOME`` with skills, a credential folder behind a link and a data home."""
    home = Path(os.path.realpath(tmp_path)) / "home"
    for folder in ("skills/deploy", "vault", "other", ".kiro/crew/apps", "scratch"):
        (home / folder).mkdir(parents=True)
    make_dir_link(home / ".aws", home / "vault")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("KIROCREW_HOME", str(home / ".kiro" / "crew"))
    monkeypatch.delenv(SCRATCH_ROOT_ENV, raising=False)
    monkeypatch.setattr(credential_masks, "config_dir", lambda: home / ".kiro" / "crew")
    monkeypatch.setattr(paths, "_home_targets_cache", {})
    _forget_the_listing()
    yield home
    _forget_the_listing()


def _forget_the_listing() -> None:
    """The gate lists the installed apps again, as it does once its listing is due."""
    credential_masks.clear_cache()
    paths_targets._APP_CREDENTIAL_MASK_ROWS.reset()


def _judged(home: Path) -> list[str]:
    """Canonical paths, one for each way the gate can come to a verdict and some plain ones."""
    return [
        str(path)
        for path in (
            home / "vault" / "SKILL.md",
            home / "skills" / "deploy" / "SKILL.md",
            home / "other" / ".env",
            home / ".kiro" / "crew" / ".env",
            home / ".kiro" / "crew" / "apps" / "demo" / "data" / "secrets" / "key.json",
            home / "moved" / ".aws" / "credentials",
            home / "other" / "machine-token",
            home / "scratch" / TREE_INDEX_FILENAME,
            home / "notes.md",
            Path("/etc/hosts"),
        )
    ]


def _look(home: Path) -> tuple[tuple, dict[str, bool]]:
    judged = _judged(home)
    assert all(gate_state.gate_state_decides(path) for path in judged)
    return (
        gate_state.canonical_gate_state(),
        {path: security.is_sensitive_resolved_path(path) for path in judged},
    )


def _move_the_data_home(home: Path, monkeypatch) -> None:
    monkeypatch.setenv("KIROCREW_HOME", str(home / "other"))


def _move_home(home: Path, monkeypatch) -> None:
    (home / "moved").mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home / "moved"))
    monkeypatch.setenv("HOME", str(home / "moved"))


def _relink_the_credential_folder(home: Path, _monkeypatch) -> None:
    (home / ".aws").unlink()
    make_dir_link(home / ".aws", home / "skills" / "deploy")
    paths._home_targets_cache.clear()  # the gate resolves its targets again once they are due


def _install_an_app_with_a_mask(home: Path, _monkeypatch) -> None:
    app = home / ".kiro" / "crew" / "apps" / "demo"
    (app / "data").mkdir(parents=True)
    manifest = {"name": "demo", "version": "1.0.0", "credentialMasks": ["secrets/"]}
    (app / "app.json").write_text(json.dumps(manifest), encoding="utf-8")
    _forget_the_listing()


def _configure_a_machine_token(home: Path, monkeypatch) -> None:
    token = str(home / "other" / "machine-token")
    monkeypatch.setattr(kas_machine, "fenced_token_path", lambda: token)


def _override_the_scratch_root(home: Path, monkeypatch) -> None:
    monkeypatch.setenv(SCRATCH_ROOT_ENV, str(home / "scratch"))


@pytest.mark.parametrize(
    "change",
    [
        _move_the_data_home,
        _move_home,
        _relink_the_credential_folder,
        _install_an_app_with_a_mask,
        _configure_a_machine_token,
        _override_the_scratch_root,
    ],
)
def test_what_moves_a_verdict_moves_the_state(home, monkeypatch, change):
    state, verdicts = _look(home)
    assert _look(home) == (state, verdicts), "asking changes nothing"
    change(home, monkeypatch)
    now, decided = _look(home)
    assert decided != verdicts, "the change moves no verdict, so this case proves nothing"
    assert now != state


def test_files_the_gate_does_not_fence_leave_the_state_alone(home):
    """A skill written or deleted must not end every kept answer."""
    state, verdicts = _look(home)
    skill = home / "skills" / "deploy" / "SKILL.md"
    skill.write_text("---\nname: deploy\n---\n", encoding="utf-8")
    (home / "notes.md").write_text("x", encoding="utf-8")
    assert _look(home) == (state, verdicts)
    skill.unlink()
    assert _look(home) == (state, verdicts)


def test_a_variable_in_a_path_is_not_the_states_to_decide(home, monkeypatch):
    """The gate expands it, so the verdict follows a variable the state does not hold."""
    spelled = str(home / "skills" / "$VAULT_NAME" / "credentials")
    monkeypatch.setenv("VAULT_NAME", "deploy")
    state, allowed = gate_state.canonical_gate_state(), security.is_sensitive_resolved_path(spelled)
    monkeypatch.setenv("VAULT_NAME", "../.aws")
    assert (allowed, security.is_sensitive_resolved_path(spelled)) == (False, True)
    assert gate_state.canonical_gate_state() == state
    assert not gate_state.gate_state_decides(spelled)


@pytest.mark.parametrize("name", ["~/.aws/x", "/srv/%HOME%/x", "/srv/a/x.tmp", "/srv/a/X.LOCK"])
def test_other_spellings_the_state_does_not_decide(name):
    assert not gate_state.gate_state_decides(name)


#: Every name the two matchers of the read gate call. Those that read the environment, the
#: config or the disk are the parts of the state; the others work on the path they are given.
_MATCHER_CALLS = {
    "_matches_gate_rows": {
        "_app_credential_mask_rows",
        "_candidate_forms",
        "_decision_roots",
        "_fold_windows_alias",
        "_is_device_namespace",
        "_is_keystone_publish_artifact",
        "_machine_token_targets",
        "_match_fold",
        "_path_in_home_dirs",
    },
    "_path_in_home_dirs": {
        "_candidate_forms",
        "_has_target_ancestor",
        "_home_dir_targets",
        "_match_fold",
        "_raise_if_fenced",
        "scratch_root_override_path_hint",
    },
}


def test_the_gate_reads_nothing_the_state_leaves_out():
    """A new input of the gate needs its part in ``canonical_gate_state`` and a case above."""
    tree = ast.parse(Path(paths.__file__).read_text(encoding="utf-8"))
    builtin = set(dir(__builtins__) if not isinstance(__builtins__, dict) else __builtins__)
    called = {
        function.name: {
            node.func.id
            for node in ast.walk(function)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        }
        - builtin
        - {"under"}
        for function in tree.body
        if isinstance(function, ast.FunctionDef) and function.name in _MATCHER_CALLS
    }
    assert called == _MATCHER_CALLS
