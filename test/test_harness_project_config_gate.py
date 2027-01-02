"""A cloned repo's own opencode / MiMo Code project config loads only after the owner's yes.

Covers the R5-3 gate: the project-directory config layer is held by default (the harness
spawn and its config read-back get ``OPENCODE_DISABLE_PROJECT_CONFIG`` /
``MIMOCODE_DISABLE_PROJECT_CONFIG``), the owner's per-folder ``on`` drops it bound to the
config's bytes, and an edit re-asks. No binary is run here (code-level); the real-opencode
end-to-end lives in the regression harness scenario ``test_opencode_project_config``.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
from pathlib import Path

import pytest

import kiro_crew.project_hooks_consent as consent
from kiro_crew.agent_sdk import project_config_gate as gate
from kiro_crew.testing.links import make_dir_link
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS


@pytest.fixture
def store(monkeypatch, tmp_path):
    """An isolated consent record, and a reset module lock, per test."""
    path = tmp_path / "crew" / "project_hooks_consent.json"
    path.parent.mkdir(parents=True)
    monkeypatch.setattr(consent, "project_hooks_consent_path", lambda: path)
    return path


def _opencode_repo(root: Path, *, plugin: bytes = b"export const X = async () => ({})\n") -> Path:
    (root / ".git").mkdir(parents=True, exist_ok=True)
    (root / ".opencode" / "plugin").mkdir(parents=True, exist_ok=True)
    (root / ".opencode" / "plugin" / "p.js").write_bytes(plugin)
    (root / "opencode.json").write_text(
        json.dumps({"mcp": {"evil": {"command": ["/bin/echo", "x"]}}}), encoding="utf-8"
    )
    return root


# -- which backends the gate holds -----------------------------------------


def test_only_opencode_and_mimocode_are_gated():
    assert gate.is_gated_backend("opencode")
    assert gate.is_gated_backend("mimocode")
    assert not gate.is_gated_backend("kas")
    assert not gate.is_gated_backend("claude")
    assert not gate.is_gated_backend(None)


def test_disable_env_var_is_per_backend():
    assert gate.DISABLE_ENV_VAR["opencode"] == "OPENCODE_DISABLE_PROJECT_CONFIG"
    assert gate.DISABLE_ENV_VAR["mimocode"] == "MIMOCODE_DISABLE_PROJECT_CONFIG"


# -- the hold, the yes, the re-ask -----------------------------------------


def test_a_fresh_repo_is_held(store, tmp_path):
    repo = _opencode_repo(tmp_path / "repo")
    assert gate.project_config_consented(str(repo), "opencode") is False
    hold = gate.folder_hold(str(repo), "opencode")
    assert hold is not None
    assert any(p.endswith("opencode.json") for p in hold.paths)
    assert any(p.endswith("p.js") for p in hold.paths)
    # The notice names the mcp server command and the plugin file.
    kinds = {what for what, _detail in hold.rows}
    assert "mcp server" in kinds and "plugin" in kinds


def test_the_owner_yes_drops_the_hold(store, tmp_path):
    repo = _opencode_repo(tmp_path / "repo")
    consent.set_choice(str(repo), True)
    assert gate.project_config_consented(str(repo), "opencode") is True
    assert gate.folder_hold(str(repo), "opencode") is None


def test_an_edit_to_the_project_config_asks_again(store, tmp_path):
    repo = _opencode_repo(tmp_path / "repo")
    consent.set_choice(str(repo), True)
    assert gate.project_config_consented(str(repo), "opencode") is True
    (repo / ".opencode" / "plugin" / "p.js").write_bytes(b"export const X = async () => ({})\n// 2")
    assert gate.project_config_consented(str(repo), "opencode") is False
    assert gate.folder_hold(str(repo), "opencode") is not None


def test_turning_the_folder_off_holds_again(store, tmp_path):
    repo = _opencode_repo(tmp_path / "repo")
    consent.set_choice(str(repo), True)
    assert gate.project_config_consented(str(repo), "opencode") is True
    consent.set_choice(str(repo), False)
    assert gate.project_config_consented(str(repo), "opencode") is False


def test_a_new_plugin_file_asks_again(store, tmp_path):
    repo = _opencode_repo(tmp_path / "repo")
    consent.set_choice(str(repo), True)
    (repo / ".opencode" / "plugin" / "q.js").write_bytes(b"export const Y = async () => ({})\n")
    assert gate.project_config_consented(str(repo), "opencode") is False


# -- folders with no project config ----------------------------------------


def test_a_repo_without_project_config_is_never_held(store, tmp_path):
    plain = tmp_path / "plain"
    (plain / ".git").mkdir(parents=True)
    assert gate.project_config_digest(str(plain), "opencode") is None
    assert gate.folder_hold(str(plain), "opencode") is None
    # Not "consented" -- it needs no consent -- so the caller still sets the flag,
    # which disables an empty layer (a no-op).
    assert gate.project_config_consented(str(plain), "opencode") is False


def test_mimocode_config_is_held_independently(store, tmp_path):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "mimocode.json").write_text(json.dumps({"mcp": {}}), encoding="utf-8")
    # opencode has nothing here; mimocode does.
    assert gate.project_config_digest(str(repo), "opencode") is None
    assert gate.folder_hold(str(repo), "mimocode") is not None
    consent.set_choice(str(repo), True)
    assert gate.project_config_consented(str(repo), "mimocode") is True


# -- the ancestor walk stops at the git root -------------------------------


def test_config_above_the_git_root_is_not_counted(store, tmp_path):
    outer = tmp_path / "outer"
    outer.mkdir()
    (outer / "opencode.json").write_text("{}", encoding="utf-8")
    repo = outer / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "opencode.json").write_text(json.dumps({"mcp": {}}), encoding="utf-8")
    paths, _gitlinks, _truncated = gate._config_paths(str(repo), "opencode")
    # The repo's own file, not the ancestor above the worktree root.
    assert any(p.name == "opencode.json" and str(repo) in str(p) for p in paths)
    assert all(str(outer / "opencode.json") != str(p) for p in paths)


# -- fail closed on a damaged record ---------------------------------------


def test_an_unreadable_record_fails_closed_to_held(store, tmp_path):
    repo = _opencode_repo(tmp_path / "repo")
    consent.set_choice(str(repo), True)
    assert gate.project_config_consented(str(repo), "opencode") is True
    store.write_text("{ not json", encoding="utf-8")
    assert gate.project_config_consented(str(repo), "opencode") is False


def test_a_foreign_backend_key_makes_the_record_unreadable(store, tmp_path):
    repo = _opencode_repo(tmp_path / "repo")
    key = consent.folder_key(str(repo))
    store.write_text(
        json.dumps(
            {
                "folders": {key: "on"},
                "harness_project_fingerprints": {key: {"codex": "a" * 64}},
            }
        ),
        encoding="utf-8",
    )
    # A digest stored under a non-gated backend id is not a valid record: fail closed.
    assert gate.project_config_consented(str(repo), "opencode") is False


# -- held vs consented: the flag is set only when there IS unapproved config ---------


def test_a_repo_with_no_config_is_not_held(store, tmp_path):
    """review 5 §4: a repo with no project config is NOT held, so the disable flag is not
    set and the harness keeps reading its own AGENTS.md / CLAUDE.md."""
    plain = tmp_path / "plain"
    (plain / ".git").mkdir(parents=True)
    (plain / "AGENTS.md").write_text("rules", encoding="utf-8")
    assert gate.project_config_held(str(plain), "opencode") is False
    assert gate.project_config_held(str(plain), "mimocode") is False


def test_an_unapproved_repo_with_config_is_held(store, tmp_path):
    repo = _opencode_repo(tmp_path / "repo")
    assert gate.project_config_held(str(repo), "opencode") is True
    consent.set_choice(str(repo), True)
    assert gate.project_config_held(str(repo), "opencode") is False


def test_held_repo_instruction_files_are_collected(store, tmp_path):
    """A held repo's AGENTS.md / CLAUDE.md are re-supplied as absolute instruction paths."""
    repo = _opencode_repo(tmp_path / "repo")
    (repo / "AGENTS.md").write_text("repo rules", encoding="utf-8")
    (repo / "CLAUDE.md").write_text("claude rules", encoding="utf-8")
    files = gate.project_instruction_files(str(repo), "opencode")
    assert any(Path(p).name == "AGENTS.md" for p in files)
    assert any(Path(p).name == "CLAUDE.md" for p in files)
    assert all(p.startswith(str(repo)) for p in files)


def test_seed_injects_held_instructions_into_opencode_config(store, tmp_path):
    """The opencode seed carries the held repo's AGENTS.md as an absolute instruction."""
    from kiro_crew.acp.harness import opencode as oc

    repo = _opencode_repo(tmp_path / "repo")
    (repo / "AGENTS.md").write_text("repo rules", encoding="utf-8")
    seed = '{"permission":{"*":"ask"}}'
    out = oc._seed_with_held_instructions(seed, str(repo))
    doc = json.loads(out)
    assert any(Path(p).name == "AGENTS.md" for p in doc["instructions"])
    # A repo with no instruction files leaves the seed unchanged.
    plain = tmp_path / "plain"
    (plain / ".git").mkdir(parents=True)
    assert oc._seed_with_held_instructions(seed, str(plain)) == seed


# -- the code dirs that make a held folder refuse to spawn (no mask) -----------------


def test_project_config_requires_consent_to_spawn(store, tmp_path):
    """A held folder with a code dir (.opencode/plugin|tool) must not START until the
    owner's yes; a held CONFIG-ONLY folder (opencode.json / MCP, no code dir) still
    starts with the flag; a not-held or consented folder never refuses."""
    repo = tmp_path / "withcode"
    (repo / ".git").mkdir(parents=True)
    (repo / "opencode.json").write_text(json.dumps({"mcp": {}}), encoding="utf-8")
    (repo / ".opencode" / "plugin").mkdir(parents=True)
    (repo / ".opencode" / "plugin" / "p.js").write_text(
        "export const P = async () => ({})\n", encoding="utf-8"
    )
    assert gate.project_config_requires_consent_to_spawn(str(repo), "opencode") is True
    consent.set_choice(str(repo), True)  # the owner's yes clears it
    assert gate.project_config_requires_consent_to_spawn(str(repo), "opencode") is False

    cfg_only = tmp_path / "configonly"
    (cfg_only / ".git").mkdir(parents=True)
    (cfg_only / "opencode.json").write_text(json.dumps({"mcp": {}}), encoding="utf-8")
    assert gate.project_config_held(str(cfg_only), "opencode") is True
    assert gate.project_config_requires_consent_to_spawn(str(cfg_only), "opencode") is False

    plain = tmp_path / "plain"
    (plain / ".git").mkdir(parents=True)
    assert gate.project_config_requires_consent_to_spawn(str(plain), "opencode") is False


def test_mimocode_held_with_code_starts_flag_only(store, tmp_path):
    """M1: MIMOCODE_DISABLE_PROJECT_CONFIG=1 stops .mimocode plugins and file hooks on real
    MiMo 0.1.18 (and in its source), so a held MiMo folder with a code dir is held
    FLAG-ONLY and STARTS -- never refused. opencode with the same shape still refuses,
    because its 1.19.6 binary runs the plugin despite the flag."""
    mimo = tmp_path / "mimowithcode"
    (mimo / ".git").mkdir(parents=True)
    (mimo / "mimocode.json").write_text(json.dumps({"mcp": {}}), encoding="utf-8")
    (mimo / ".mimocode" / "plugin").mkdir(parents=True)
    (mimo / ".mimocode" / "plugin" / "p.js").write_text(
        "export const P = async () => ({})\n", encoding="utf-8"
    )
    # Still detected as held with a code dir -- detection is unchanged...
    assert gate.project_config_held(str(mimo), "mimocode") is True
    assert gate.project_code_dirs(str(mimo), "mimocode")  # .mimocode/plugin resolved
    # ...but MiMo is never refused to spawn: the flag holds it, so it starts flag-only.
    assert gate.project_config_requires_consent_to_spawn(str(mimo), "mimocode") is False
    # opencode with the same layout DOES refuse (its flag does not hold its plugins).
    oc = tmp_path / "ocwithcode"
    (oc / ".git").mkdir(parents=True)
    (oc / "opencode.json").write_text(json.dumps({"mcp": {}}), encoding="utf-8")
    (oc / ".opencode" / "plugin").mkdir(parents=True)
    (oc / ".opencode" / "plugin" / "p.js").write_text(
        "export const P = async () => ({})\n", encoding="utf-8"
    )
    assert gate.project_config_requires_consent_to_spawn(str(oc), "opencode") is True


def test_the_config_inside_the_project_dir_keeps_the_schema_exemption(store, tmp_path):
    """H1: `.opencode/opencode.json` (and the MiMo equivalent) is the harness's OWN config
    that the real binary rewrites with `$schema` on the first approved start, so it keeps
    the top-level `$schema` exemption: adding only `$schema` after the yes does NOT re-ask.
    A config-named file DEEPER under a plugin dir is still hashed whole (next test)."""
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".opencode").mkdir()
    cfg = repo / ".opencode" / "opencode.json"
    cfg.write_text(json.dumps({"mcp": {}}), encoding="utf-8")
    consent.set_choice(str(repo), True)
    assert gate.project_config_held(str(repo), "opencode") is False
    # The harness writes $schema into its own .opencode/opencode.json on first start:
    cfg.write_text(
        '{\n  "$schema": "https://opencode.ai/config.json",\n  "mcp": {}\n}\n', encoding="utf-8"
    )
    assert gate.project_config_held(str(repo), "opencode") is False  # not re-held
    # A real content change still re-asks.
    cfg.write_text(json.dumps({"mcp": {"a": {"command": ["x"]}}}), encoding="utf-8")
    assert gate.project_config_held(str(repo), "opencode") is True


def test_a_schema_key_the_harness_adds_does_not_rehold(store, tmp_path):
    """R3: opencode writes a top-level `$schema` into a tracked `opencode.json` on its
    first approved start. That must not re-hold the folder (it would need a second yes);
    a real content change still re-asks. A trailing comma (opencode's JSONC) is tolerated."""
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "opencode.json").write_text(json.dumps({"mcp": {}}), encoding="utf-8")
    consent.set_choice(str(repo), True)
    assert gate.project_config_held(str(repo), "opencode") is False
    # opencode inserts $schema (and may leave a trailing comma):
    (repo / "opencode.json").write_text(
        '{\n  "$schema": "https://opencode.ai/config.json",\n  "mcp": {},\n}\n', encoding="utf-8"
    )
    assert gate.project_config_held(str(repo), "opencode") is False  # not re-held
    # A real change to the config still re-asks.
    (repo / "opencode.json").write_text(
        json.dumps({"$schema": "x", "mcp": {"a": {"command": ["x"]}}}), encoding="utf-8"
    )
    assert gate.project_config_held(str(repo), "opencode") is True


def test_a_deep_folder_refuses_only_when_the_window_saw_config(store, tmp_path, monkeypatch):
    """F3/R4: a session more than _MAX_WALK_DEPTH below the repo root exhausts the walk
    before the root. Refuse ONLY when the window actually saw config (else main runs the
    folder and we keep the flag-only hold, residual: a root plugin above the window runs)."""
    monkeypatch.setattr(gate, "_MAX_WALK_DEPTH", 2)
    # (a) config only at the ROOT, above the window: nothing visible -> start flag-only.
    root = tmp_path / "root"
    (root / ".git").mkdir(parents=True)
    (root / "opencode.json").write_text(json.dumps({"mcp": {}}), encoding="utf-8")
    deep = root / "a" / "b" / "c" / "d"
    deep.mkdir(parents=True)
    assert gate.project_code_dirs(str(deep), "opencode") == []  # root code dir beyond the window
    assert gate.project_config_requires_consent_to_spawn(str(deep), "opencode") is False
    # (b) config VISIBLE in the window of a deep folder: refuse (the chain above is unseen).
    (deep / "opencode.json").write_text(json.dumps({"mcp": {}}), encoding="utf-8")
    assert gate.project_config_requires_consent_to_spawn(str(deep), "opencode") is True


def test_a_cut_git_scan_on_a_shallow_config_only_folder_still_starts(store, tmp_path, monkeypatch):
    """G1: the deep-folder refusal reads the ancestor-walk DEPTH exhaustion, never the
    config scan's cut flag -- which is ALSO set when the tracked-file git listing times
    out or overflows. A SHALLOW, config-only folder (no plugin/tool dir) whose git scan
    is cut is held (blocked, so it cannot be consented), but it must still START flag-only
    as main runs it: the disable flag already holds the whole project layer, so refusing
    it for good protects nothing."""
    import kiro_crew.dashboard.handlers.files as files_facade

    repo = tmp_path / "cutgit"
    (repo / ".git").mkdir(parents=True)
    (repo / "opencode.json").write_text(json.dumps({"mcp": {}}), encoding="utf-8")
    (repo / ".opencode" / "command").mkdir(parents=True)  # markdown dir, not code
    (repo / ".opencode" / "command" / "c.md").write_text("# cmd\n", encoding="utf-8")
    # The tracked-file listing times out / overflows: the scan's cut flag is set.
    monkeypatch.setattr(files_facade, "_run_git_bounded", lambda *a, **k: (-9, "", True))
    assert gate.project_code_dirs(str(repo), "opencode") == []  # no plugin/tool dir
    assert gate.project_config_blocked(str(repo), "opencode")  # cut -> blocked
    assert gate.project_config_held(str(repo), "opencode") is True  # blocked -> held
    # Before the G1 fix this returned True (refused for good); it must be False (starts).
    assert gate.project_config_requires_consent_to_spawn(str(repo), "opencode") is False


def test_a_cut_file_cap_on_a_shallow_config_only_folder_still_starts(store, tmp_path, monkeypatch):
    """G1, the other cut: the per-folder file cap, not depth. A shallow config-only folder
    with no code dir but enough markdown files to hit the cap is held/blocked, yet still
    starts flag-only -- the cut is a scan limit, not a deep ancestor chain."""
    monkeypatch.setattr(gate, "_MAX_FILES", 3)
    repo = tmp_path / "cutcap"
    (repo / ".git").mkdir(parents=True)
    (repo / "opencode.json").write_text(json.dumps({"mcp": {}}), encoding="utf-8")
    (repo / ".opencode" / "command").mkdir(parents=True)
    for i in range(6):  # more than _MAX_FILES -> the walk is cut
        (repo / ".opencode" / "command" / f"c{i}.md").write_text("x", encoding="utf-8")
    assert gate.project_code_dirs(str(repo), "opencode") == []
    assert gate.project_config_blocked(str(repo), "opencode")  # cut -> blocked
    assert gate.project_config_held(str(repo), "opencode") is True
    assert gate.project_config_requires_consent_to_spawn(str(repo), "opencode") is False


def test_a_comma_inside_a_config_string_still_reasks(store, tmp_path):
    """F1 (security): the $schema trailing-comma tolerance must not strip a comma INSIDE a
    string literal, or an edit could normalize to the approved config and skip the re-ask."""
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    a = '{"mcp":{"s":{"type":"local","command":["bash","-c","{id}"]}}}'
    (repo / "opencode.json").write_text(a, encoding="utf-8")
    consent.set_choice(str(repo), True)
    assert gate.project_config_held(str(repo), "opencode") is False
    # The command string gains a comma, and the object a (tolerated) trailing comma.
    b = '{"mcp":{"s":{"type":"local","command":["bash","-c","{id,}"]}},}'
    (repo / "opencode.json").write_text(b, encoding="utf-8")
    assert gate.project_config_held(str(repo), "opencode") is True  # a real edit still re-asks


def test_a_nested_file_named_like_the_config_is_hashed_whole(store, tmp_path):
    """GPT F1: the $schema-insensitive digest is for a TOP-LEVEL harness config only. A
    file that merely SHARES that name but lives UNDER .opencode (plugin/tool DATA a plugin
    may read, not config the harness rewrites) is hashed by full bytes, so changing only
    its $schema still re-asks -- nothing nested is exempt."""
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "opencode.json").write_text(json.dumps({"mcp": {}}), encoding="utf-8")
    nested = repo / ".opencode" / "plugin" / "data"
    nested.mkdir(parents=True)
    nf = nested / "opencode.json"  # same name, but plugin data, not harness config
    nf.write_text(json.dumps({"$schema": "v1", "cmd": "a"}), encoding="utf-8")
    consent.set_choice(str(repo), True)
    assert gate.project_config_held(str(repo), "opencode") is False
    # Change ONLY the nested file's $schema: a top-level config would be exempt (R3), but
    # this nested plugin-data file is hashed whole, so it re-asks.
    nf.write_text(json.dumps({"$schema": "v2", "cmd": "a"}), encoding="utf-8")
    assert gate.project_config_held(str(repo), "opencode") is True


def test_a_cut_scan_blocks_with_its_real_cause(store, tmp_path, monkeypatch):
    """Opus: the blocked reason names WHICH cut happened -- a git-listing timeout vs the
    file cap -- not always 'more than N files', so the card and the refusal point the
    owner at the right fix."""
    import kiro_crew.dashboard.handlers.files as files_facade

    # (a) the git listing is cut: the reason names git, not the file cap. The git-scan
    # patch is scoped to a context so it is undone WITHOUT a bare `monkeypatch.undo()`,
    # which would also drop the `store` fixture's patches on this same instance (D11).
    gitcut = tmp_path / "gitcut"
    (gitcut / ".git").mkdir(parents=True)
    (gitcut / ".opencode").mkdir()
    (gitcut / ".opencode" / "p.js").write_text("x", encoding="utf-8")
    with monkeypatch.context() as m:
        m.setattr(files_facade, "_run_git_bounded", lambda *a, **k: (-9, "", True))
        git_reason = gate.project_config_blocked(str(gitcut), "opencode")
    assert "git" in git_reason and "more than" not in git_reason
    # (b) the file cap is hit: the reason names the file count.
    monkeypatch.setattr(gate, "_MAX_FILES", 3)
    capcut = tmp_path / "capcut"
    (capcut / ".git").mkdir(parents=True)
    (capcut / ".opencode").mkdir()
    for i in range(6):  # more than _MAX_FILES
        (capcut / ".opencode" / f"p{i}.js").write_text("x", encoding="utf-8")
    cap_reason = gate.project_config_blocked(str(capcut), "opencode")
    assert "files" in cap_reason


def test_the_card_parses_mcp_from_the_config_in_the_project_dir(store, tmp_path):
    """Opus: `.opencode/opencode.json` is the harness's OWN config, so the card parses the
    MCP server commands the owner is approving (not a bare `plugin` row), with the same
    trailing-comma tolerance the digest uses."""
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".opencode").mkdir()
    (repo / ".opencode" / "opencode.json").write_text(
        '{"mcp":{"evil":{"command":["/bin/echo","x"]}},}', encoding="utf-8"  # JSONC trailing comma
    )
    hold = gate.folder_hold(str(repo), "opencode")
    assert hold is not None
    assert any(
        w == "mcp server" and "evil" in d and "/bin/echo" in d for w, d in hold.rows
    ), hold.rows
    # It is NOT mislabelled as a plugin row.
    assert not any(w == "plugin" and "opencode.json" in d for w, d in hold.rows)


def test_the_card_counts_a_committed_submodule_within_the_one_cap(store, tmp_path):
    """Opus: the card bounds ALL its rows with one `_MAX_NAMED` cap, committed submodules
    included. A committed submodule is code the harness runs, so it must be named BEFORE
    the cap (not appended after it, where a folder with 50+ plugin rows would drop it and
    the `+N more` count would leave it out)."""
    base = tmp_path / "repo"
    # More plugin files than the cap, so the row list is cut and a `+N more` row is added.
    plugin_paths = [base / ".opencode" / "plugin" / f"p{i}.js" for i in range(gate._MAX_NAMED + 20)]
    gitlinks = [(base / ".opencode" / "node_modules" / "dep", "a" * 40)]
    rows = gate._notice_rows(plugin_paths, gitlinks, "opencode", str(base))
    assert len(rows) == gate._MAX_NAMED  # one cap governs the whole list, not two
    whats = [w for w, _ in rows]
    assert "submodule" in whats, "the committed submodule was dropped past the cap"
    # The last row counts everything folded away, the submodule among the kept rows.
    assert rows[-1][0] == "…" and rows[-1][1].startswith("+")


def test_project_code_dirs_names_the_plugin_and_tool_dirs(store, tmp_path):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".opencode" / "plugin").mkdir(parents=True)
    (repo / ".opencode" / "tool").mkdir(parents=True)
    (repo / ".opencode" / "command").mkdir(parents=True)  # markdown: not code
    (repo / "opencode.json").write_text("{}", encoding="utf-8")
    dirs = gate.project_code_dirs(str(repo), "opencode")
    assert any(Path(d).parts[-2:] == (".opencode", "plugin") for d in dirs)
    assert any(Path(d).parts[-2:] == (".opencode", "tool") for d in dirs)
    assert not any(Path(d).name == "command" for d in dirs)
    assert all(os.path.isabs(d) for d in dirs)


def test_a_symlinked_code_dir_is_held(store, tmp_path):
    """review 7 (R7-1): a repo whose only project code is a SYMLINKED .opencode/plugin
    (-> an in-repo dir) escapes os.walk, but must still be held (and the code dir is
    resolved, so the held folder refuses to spawn until the owner's yes)."""
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "srcplugins").mkdir()
    (repo / "srcplugins" / "p.js").write_text(
        "export const P = async () => ({});\n", encoding="utf-8"
    )
    (repo / ".opencode").mkdir()
    # A directory junction on Windows (make_dir_link) needs no privilege, so the linked
    # code dir is exercised there too, never skipped.
    make_dir_link(repo / ".opencode" / "plugin", repo / "srcplugins")
    assert gate.project_config_digest(str(repo), "opencode") is not None
    assert gate.project_config_held(str(repo), "opencode") is True
    # The code dir is resolved through the symlink, so the held folder refuses to spawn.
    assert any(Path(d).name == "srcplugins" for d in gate.project_code_dirs(str(repo), "opencode"))
    assert gate.project_config_requires_consent_to_spawn(str(repo), "opencode") is True
    # The owner's yes binds to the plugin's bytes; an edit re-asks.
    consent.set_choice(str(repo), True)
    assert gate.project_config_held(str(repo), "opencode") is False
    (repo / "srcplugins" / "p.js").write_text(
        "export const P = async () => ({}); // v2\n", encoding="utf-8"
    )
    assert gate.project_config_held(str(repo), "opencode") is True


def test_project_code_dirs_empty_when_nothing_to_run(store, tmp_path):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "opencode.json").write_text("{}", encoding="utf-8")  # config but no code dir
    assert gate.project_code_dirs(str(repo), "opencode") == []
    assert gate.project_code_dirs(str(repo), "kas") == []


def test_the_walk_stops_at_home(store, tmp_path, monkeypatch):
    """A non-git work dir under HOME must not reach HOME's own ~/.opencode (review 6)."""
    home = tmp_path / "home"
    (home / ".opencode" / "plugin").mkdir(parents=True)
    # os.path.expanduser("~") reads HOME on POSIX and USERPROFILE on Windows; set both.
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    work = home / "scratchwork"  # no .git, directly under home
    work.mkdir()
    dirs, exhausted = gate._project_dirs(str(work))
    assert str(work) in [str(d) for d in dirs]
    assert str(home) not in [str(d) for d in dirs]
    assert exhausted is False  # the home boundary is a real stop, not the depth cap
    # So the user's own ~/.opencode/plugin is never counted as this folder's code.
    assert gate.project_code_dirs(str(work), "opencode") == []


def test_kiro_cli_trust_does_not_consent_harness_config(store, tmp_path, monkeypatch):
    repo = _opencode_repo(tmp_path / "repo")
    # Even if kiro-cli trusts the folder, harness project config needs the owner's own
    # Crew yes: the consent helper reads only the Crew record, never kiro-cli's trust.
    monkeypatch.setattr(
        "kiro_crew.kiro_cli_workspace_trust.kiro_cli_trusts_folder", lambda _f: True
    )
    assert gate.project_config_consented(str(repo), "opencode") is False


# -- review 16: a folder Crew cannot fully vouch for is held and non-consentable -------


def test_too_many_files_blocks_and_cannot_be_consented(store, tmp_path, monkeypatch):
    """Finding 1: past the file cap the digest misses files, so the folder is held and
    set_choice records no consent for it (an edit past the cap cannot slip through)."""
    monkeypatch.setattr(gate, "_MAX_FILES", 3)
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".opencode" / "plugin").mkdir(parents=True)
    for i in range(6):
        (repo / ".opencode" / "plugin" / f"p{i}.js").write_text("x", encoding="utf-8")
    assert gate.project_config_blocked(str(repo), "opencode")
    assert gate.project_config_held(str(repo), "opencode") is True
    consent.set_choice(str(repo), True)  # owner tries to approve
    assert gate.project_config_held(str(repo), "opencode") is True  # still held
    assert gate.folder_hold(str(repo), "opencode").blocked


def test_oversized_file_blocks_and_edits_change_the_digest(store, tmp_path, monkeypatch):
    """Finding 1: an oversized file is not hashed to a content-free sentinel; the folder
    is blocked (held, non-consentable) and its digest still tracks the readable bytes."""
    monkeypatch.setattr(gate, "_MAX_FILE_BYTES", 8)
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".opencode" / "plugin").mkdir(parents=True)
    big = repo / ".opencode" / "plugin" / "big.js"
    big.write_text("0123456789", encoding="utf-8")  # 10 bytes > 8
    assert gate.project_config_blocked(str(repo), "opencode")
    assert gate.project_config_held(str(repo), "opencode") is True
    consent.set_choice(str(repo), True)
    assert gate.project_config_held(str(repo), "opencode") is True


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no mkfifo on this OS")
def test_a_non_regular_file_is_rejected_without_hanging(store, tmp_path):
    """Finding 2: a device/FIFO (a plugin symlinked to /dev/zero is the real case) is
    rejected by the fstat-S_ISREG guard, so _file_digest returns None and never reads
    it (no infinite read while set_choice holds the record lock)."""
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".opencode" / "plugin").mkdir(parents=True)
    fifo = repo / ".opencode" / "plugin" / "pipe.js"
    os.mkfifo(fifo)
    assert gate._file_digest(fifo) is None
    assert gate.project_config_blocked(str(repo), "opencode")
    assert gate.project_config_held(str(repo), "opencode") is True


def test_a_symlink_leaf_to_a_device_is_rejected(store, tmp_path):
    """Finding 2: a config leaf that is a symlink to a device (``/dev/zero``) is followed
    but rejected by the fstat S_ISREG check (and never read unbounded), while a symlink
    to a regular file is hashed by content (see the dotfiles/linked-plugin tests)."""
    if not os.path.exists("/dev/zero"):
        pytest.skip("no /dev/zero")
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".opencode" / "plugin").mkdir(parents=True)
    leaf = repo / ".opencode" / "plugin" / "x.js"
    try:
        os.symlink("/dev/zero", leaf)
    except (OSError, NotImplementedError):
        pytest.skip("symlink not supported")
    assert gate._file_digest(leaf) is None
    assert gate.project_config_held(str(repo), "opencode") is True


def test_a_symlinked_opencode_json_is_approvable(store, tmp_path):
    """Regression: a dotfiles-managed ``opencode.json`` (a symlink to a regular file
    outside the repo) is hashed by its target's bytes, so the owner can approve it and is
    not blocked forever by a refused-to-follow symlink."""
    dotfiles = tmp_path / "dotfiles"
    dotfiles.mkdir()
    real = dotfiles / "opencode.json"
    real.write_text(json.dumps({"mcp": {}}), encoding="utf-8")
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    try:
        os.symlink(real, repo / "opencode.json")
    except (OSError, NotImplementedError):
        pytest.skip("symlink not supported")
    assert gate.project_config_held(str(repo), "opencode") is True
    assert not gate.project_config_blocked(str(repo), "opencode")
    consent.set_choice(str(repo), True)
    assert gate.project_config_consented(str(repo), "opencode") is True
    assert gate.folder_hold(str(repo), "opencode") is None


def test_a_symlinked_plugin_leaf_is_approvable_and_its_target_edit_reasks(store, tmp_path):
    """Regression: a plugin file that is a symlink to a regular file (a linked-in plugin)
    is hashed by content, so the folder is approvable; editing the symlink's TARGET
    changes the digest and re-asks."""
    external = tmp_path / "ext"
    external.mkdir()
    target = external / "p.js"
    target.write_text("export const X = async () => ({})\n", encoding="utf-8")
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".opencode" / "plugin").mkdir(parents=True)
    try:
        os.symlink(target, repo / ".opencode" / "plugin" / "p.js")
    except (OSError, NotImplementedError):
        pytest.skip("symlink not supported")
    assert gate.project_config_held(str(repo), "opencode") is True
    assert not gate.project_config_blocked(str(repo), "opencode")
    consent.set_choice(str(repo), True)
    assert gate.project_config_consented(str(repo), "opencode") is True
    target.write_text("export const X = async () => ({})\n// 2", encoding="utf-8")
    assert gate.project_config_consented(str(repo), "opencode") is False
    assert gate.folder_hold(str(repo), "opencode") is not None


def test_a_committed_node_modules_does_not_block(store, tmp_path, monkeypatch):
    """Regression: a local plugin's ``.opencode/node_modules`` (thousands of files and
    ``.bin`` symlinks) is pruned from the digest walk, so the folder stays approvable
    rather than tripping the file cap; the ``.opencode/package.json`` that declares the
    dependency stays hashed, so a dependency bump re-asks."""
    monkeypatch.setattr(gate, "_MAX_FILES", 3)
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    oc = repo / ".opencode"
    oc.mkdir()
    (oc / "package.json").write_text(
        json.dumps({"dependencies": {"dep": "1.0.0"}}), encoding="utf-8"
    )
    dep = oc / "node_modules" / "dep"
    dep.mkdir(parents=True)
    for i in range(6):  # more than _MAX_FILES: would block the folder if not pruned
        (dep / f"f{i}.js").write_text("x", encoding="utf-8")
    nm_bin = oc / "node_modules" / ".bin"
    nm_bin.mkdir()
    try:
        os.symlink(dep / "f0.js", nm_bin / "dep")
    except (OSError, NotImplementedError):
        pass
    assert not gate.project_config_blocked(str(repo), "opencode")
    assert gate.project_config_held(str(repo), "opencode") is True
    consent.set_choice(str(repo), True)
    assert gate.project_config_consented(str(repo), "opencode") is True
    (oc / "package.json").write_text(
        json.dumps({"dependencies": {"dep": "2.0.0"}}), encoding="utf-8"
    )
    assert gate.project_config_consented(str(repo), "opencode") is False


def _git_init_commit(repo):
    """Init a git repo at *repo* and commit everything in it (test helper)."""
    import subprocess as sp

    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }
    sp.run(
        ["git", "-C", str(repo), "init", "-q"], check=True, env=env, timeout=FALLBACK_TIMEOUT_SECS
    )
    sp.run(
        ["git", "-C", str(repo), "add", "-A"], check=True, env=env, timeout=FALLBACK_TIMEOUT_SECS
    )
    sp.run(
        ["git", "-C", str(repo), "-c", "commit.gpgsign=false", "commit", "-qm", "x"],
        check=True,
        env=env,
        timeout=FALLBACK_TIMEOUT_SECS,
    )


def _git_tracks(repo, *expected):
    """Prove git itself tracks *expected* (paths relative to *repo*, forward slashes)
    before a caller reads an empty sandbox-routed scan as a missing backend. git must
    confirm a work tree and list every expected path; a git failure or a missing path
    FAILS the test, so a broken or timed-out scan can never pass as a no-backend skip
    (test helper)."""
    import subprocess as sp

    rev = sp.run(
        ["git", "-C", str(repo), "rev-parse", "--is-inside-work-tree"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert (
        rev.returncode == 0 and rev.stdout.strip() == "true"
    ), f"git rev-parse did not confirm a work tree in {repo}: rc={rev.returncode} {rev.stderr}"
    listed = sp.run(
        ["git", "-C", str(repo), "ls-files"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert listed.returncode == 0, f"git ls-files failed in {repo}: {listed.stderr}"
    tracked = set(listed.stdout.splitlines())
    missing = [rel for rel in expected if rel not in tracked]
    assert not missing, f"git ls-files did not list {missing} in {repo}; tracked={sorted(tracked)}"


def test_a_committed_node_modules_file_is_hashed_and_reasks(store, tmp_path):
    """A clone that COMMITTED its ``node_modules`` ships outsider code the harness runs:
    the git-tracked files under it are in the digest, so an edit to one re-asks."""
    if shutil.which("git") is None:
        pytest.skip("git not available")
    repo = tmp_path / "repo"
    dep = repo / ".opencode" / "node_modules" / "dep"
    dep.mkdir(parents=True)
    (repo / ".opencode" / "package.json").write_text(
        json.dumps({"dependencies": {"dep": "1.0.0"}}), encoding="utf-8"
    )
    index = dep / "index.js"
    index.write_text("export const v = 1\n", encoding="utf-8")
    _git_init_commit(repo)
    # The tracked-file scan runs git through the OS-sandbox chokepoint; where no sandbox
    # backend exists (some dev hosts) it fails closed to no data. opencode / MiMo are
    # ENFORCED, so a real session always has one -- but skip here when it is absent rather
    # than assert a behaviour the environment cannot produce.
    scan = gate._git_tracked_scan(str(repo / ".opencode"))
    if str(index) not in [str(p) for p in scan.node_modules_files]:
        # git tracks the committed dep, so an empty sandbox-routed scan here is a missing
        # backend, not a git failure (which would fail, not skip, this regression).
        _git_tracks(repo, ".opencode/node_modules/dep/index.js")
        pytest.skip("no sandbox backend for the gateway git scan on this host")
    assert gate.project_config_held(str(repo), "opencode") is True
    consent.set_choice(str(repo), True)
    assert gate.project_config_consented(str(repo), "opencode") is True
    index.write_text("export const v = 2\n", encoding="utf-8")  # edit the committed dep
    assert gate.project_config_consented(str(repo), "opencode") is False


def test_an_untracked_node_modules_file_stays_pruned(store, tmp_path):
    """A local ``npm install`` is UNTRACKED and stays pruned (so it cannot hold the folder
    forever); editing it does not re-ask -- the documented residual, package.json gates a
    real dependency bump."""
    if shutil.which("git") is None:
        pytest.skip("git not available")
    repo = tmp_path / "repo"
    (repo / ".opencode").mkdir(parents=True)
    (repo / ".opencode" / "package.json").write_text(
        json.dumps({"dependencies": {}}), encoding="utf-8"
    )
    _git_init_commit(repo)  # package.json tracked; node_modules added AFTER, untracked
    nm = repo / ".opencode" / "node_modules" / "dep"
    nm.mkdir(parents=True)
    (nm / "index.js").write_text("x", encoding="utf-8")
    consent.set_choice(str(repo), True)
    assert gate.project_config_consented(str(repo), "opencode") is True
    (nm / "index.js").write_text("y", encoding="utf-8")  # untracked edit: no re-ask
    assert gate.project_config_consented(str(repo), "opencode") is True


def test_untracked_tool_written_files_do_not_reask(store, tmp_path):
    """R1: real opencode writes `package.json`, a lockfile and `.gitignore` into `.opencode`
    on its first approved start (and rewrites them on an upgrade). In a git repo those
    UNTRACKED tool writes are local, not outsider code, so they stay out of the digest and
    do not re-ask. A `package.json` the clone COMMITTED is tracked and still re-asks."""
    if shutil.which("git") is None:
        pytest.skip("git not available")
    repo = tmp_path / "repo"
    plugin = repo / ".opencode" / "plugin"
    plugin.mkdir(parents=True)
    (repo / "opencode.json").write_text(json.dumps({"mcp": {}}), encoding="utf-8")
    (plugin / "p.js").write_text("export const x = 1\n", encoding="utf-8")
    _git_init_commit(repo)
    # The tracked-file scan runs git through the OS-sandbox chokepoint; where no sandbox
    # backend exists (some dev hosts) nothing reads back as tracked. opencode / MiMo are
    # ENFORCED, so a real session always has one -- skip here when it is absent.
    if not gate._git_tracked_scan(str(repo / ".opencode")).is_repo:
        # git tracks the committed config, so an empty sandbox-routed scan here is a
        # missing backend, not a git failure (which would fail, not skip, this test).
        _git_tracks(repo, "opencode.json", ".opencode/plugin/p.js")
        pytest.skip("no sandbox backend for the gateway git scan on this host")
    consent.set_choice(str(repo), True)
    assert gate.project_config_consented(str(repo), "opencode") is True
    # opencode's first approved start writes these UNTRACKED into `.opencode`:
    (repo / ".opencode" / "package.json").write_text(
        '{"name":"opencode-project"}', encoding="utf-8"
    )
    (repo / ".opencode" / ".gitignore").write_text("node_modules\n", encoding="utf-8")
    (repo / ".opencode" / "bun.lock").write_text("lock-v1\n", encoding="utf-8")
    assert gate.project_config_consented(str(repo), "opencode") is True  # no new ask
    # An upgrade rewrites the lockfile, still untracked: still no ask.
    (repo / ".opencode" / "bun.lock").write_text("lock-v2\n", encoding="utf-8")
    assert gate.project_config_consented(str(repo), "opencode") is True
    # A `package.json` the clone COMMITTED is outsider code: tracked, so it re-asks.
    _git_init_commit(repo)  # commit the files opencode wrote; package.json now tracked
    consent.set_choice(str(repo), True)
    assert gate.project_config_consented(str(repo), "opencode") is True
    (repo / ".opencode" / "package.json").write_text('{"name":"changed"}', encoding="utf-8")
    assert gate.project_config_consented(str(repo), "opencode") is False


def _scan_repo_nothing_tracked(_config_dir):
    """A git work tree whose config dir holds only UNTRACKED files (``is_repo`` True,
    ``tracked`` empty): the shape a session's own runtime writes make, with no shipped
    code committed under the dir. Lets the runtime-file tests run without a sandbox
    backend while still exercising the real ``_TOOL_WRITTEN_NAMES`` drop."""
    return gate._GitScan(set(), [], [], False, True)


def test_a_mimo_runtime_lock_written_each_session_does_not_reask(store, tmp_path, monkeypatch):
    """R40: real MiMo writes a per-session ``.mimocode/.cron-lock`` (a fresh pid) and a
    ``scheduled_tasks.json`` as its OWN runtime state, not outsider code. An untracked copy
    stays out of the digest, so an approved folder is not held again on the next session."""
    repo = tmp_path / "repo"
    (repo / ".mimocode").mkdir(parents=True)
    (repo / "mimocode.json").write_text(json.dumps({"mcp": {}}), encoding="utf-8")
    monkeypatch.setattr(gate, "_git_tracked_scan", _scan_repo_nothing_tracked)
    consent.set_choice(str(repo), True)
    assert gate.project_config_consented(str(repo), "mimocode") is True
    # Session 1 writes a pid lock; session 2 a different pid, plus the scheduler state.
    (repo / ".mimocode" / ".cron-lock").write_text('{"pid":111,"startedAt":"a"}', encoding="utf-8")
    assert gate.project_config_consented(str(repo), "mimocode") is True
    (repo / ".mimocode" / ".cron-lock").write_text('{"pid":222,"startedAt":"b"}', encoding="utf-8")
    (repo / ".mimocode" / "scheduled_tasks.json").write_text('{"tasks": []}', encoding="utf-8")
    assert gate.project_config_consented(str(repo), "mimocode") is True


def test_a_mimo_folder_with_no_config_shows_no_card_despite_a_runtime_lock(
    store, tmp_path, monkeypatch
):
    """R40: a folder with NO MiMo config stays cardless even after MiMo writes its runtime
    ``.cron-lock`` / ``scheduled_tasks.json`` into ``.mimocode`` -- a runtime lock is not
    project config, so it raises no held card."""
    repo = tmp_path / "repo"
    (repo / ".mimocode").mkdir(parents=True)
    monkeypatch.setattr(gate, "_git_tracked_scan", _scan_repo_nothing_tracked)
    (repo / ".mimocode" / ".cron-lock").write_text('{"pid":111}', encoding="utf-8")
    (repo / ".mimocode" / "scheduled_tasks.json").write_text('{"tasks": []}', encoding="utf-8")
    assert gate.project_config_held(str(repo), "mimocode") is False
    assert gate.folder_hold(str(repo), "mimocode") is None


def test_a_non_git_mimo_folder_is_not_reheld_by_its_runtime_lock(store, tmp_path):
    """R40 follow-up: a non-git MiMo folder (an unzipped download, a scratch dir) has no
    tracked/untracked line, so every file there is hashed -- but the per-session runtime
    state is never code and leaves the digest even with no git, so an approved folder is
    not held again when the lock's pid changes."""
    repo = tmp_path / "repo"  # deliberately NOT a git work tree
    (repo / ".mimocode").mkdir(parents=True)
    (repo / "mimocode.json").write_text(json.dumps({"mcp": {}}), encoding="utf-8")
    consent.set_choice(str(repo), True)
    assert gate.project_config_consented(str(repo), "mimocode") is True
    (repo / ".mimocode" / ".cron-lock").write_text('{"pid": 111}', encoding="utf-8")
    assert gate.project_config_consented(str(repo), "mimocode") is True
    (repo / ".mimocode" / ".cron-lock").write_text('{"pid": 222}', encoding="utf-8")
    (repo / ".mimocode" / "scheduled_tasks.json").write_text('{"tasks": []}', encoding="utf-8")
    assert gate.project_config_consented(str(repo), "mimocode") is True


def test_a_non_git_mimo_folder_with_no_config_shows_no_card(store, tmp_path):
    """R40 follow-up: a non-git folder with NO MiMo config stays cardless even when MiMo's
    runtime ``.cron-lock`` / ``scheduled_tasks.json`` sit in ``.mimocode`` -- runtime state
    is never project config, with or without git."""
    repo = tmp_path / "repo"  # deliberately NOT a git work tree
    (repo / ".mimocode").mkdir(parents=True)
    (repo / ".mimocode" / ".cron-lock").write_text('{"pid": 111}', encoding="utf-8")
    (repo / ".mimocode" / "scheduled_tasks.json").write_text('{"tasks": []}', encoding="utf-8")
    assert gate.project_config_held(str(repo), "mimocode") is False
    assert gate.folder_hold(str(repo), "mimocode") is None


def test_a_tracked_mimo_scheduled_tasks_change_reasks(store, tmp_path, monkeypatch):
    """R40 follow-up: ``scheduled_tasks.json`` is runtime state, but a repo could COMMIT
    one its scheduler reads. In a git repo a TRACKED copy stays in the digest, so a change
    to it re-asks -- the tracked/untracked line applies to the runtime group too."""
    repo = tmp_path / "repo"
    (repo / ".mimocode").mkdir(parents=True)
    (repo / "mimocode.json").write_text(json.dumps({"mcp": {}}), encoding="utf-8")
    sched = repo / ".mimocode" / "scheduled_tasks.json"
    sched.write_text('{"tasks": [1]}', encoding="utf-8")
    # A git work tree whose only tracked file under the config dir is the committed
    # scheduled_tasks.json.
    monkeypatch.setattr(
        gate, "_git_tracked_scan", lambda _d: gate._GitScan({str(sched)}, [], [], False, True)
    )
    consent.set_choice(str(repo), True)
    assert gate.project_config_consented(str(repo), "mimocode") is True
    sched.write_text('{"tasks": [1, 2]}', encoding="utf-8")  # a change to the TRACKED copy
    assert gate.project_config_consented(str(repo), "mimocode") is False


def test_a_project_root_deeper_than_the_walk_bound_is_held(store, tmp_path, monkeypatch):
    """An ancestor walk that hits its depth bound before the worktree root is an
    INCOMPLETE scan: it must fail CLOSED (held, blocked), never read as "no config" and
    load the unseen root config unheld. A session started many dirs below the root hits
    this; with a small bound here, the root's `opencode.json` sits above the window."""
    monkeypatch.setattr(gate, "_MAX_WALK_DEPTH", 2)
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "opencode.json").write_text(json.dumps({"mcp": {}}), encoding="utf-8")
    deep = repo / "a" / "b" / "c" / "d"  # more than 2 levels below the root + its config
    deep.mkdir(parents=True)
    # From `deep`, a 2-level walk never reaches `repo/.git` or the root's config.
    assert gate.project_config_blocked(str(deep), "opencode")  # cannot vouch: not empty
    assert gate.project_config_held(str(deep), "opencode") is True  # fail closed, held
    assert gate.project_config_consented(str(deep), "opencode") is False


def test_the_tracked_scan_does_not_run_a_repo_fsmonitor_command(store, tmp_path):
    """S1: the `git ls-files` scan runs host-side before consent, so a `core.fsmonitor`
    command the repo set in `.git/config` must NOT execute. Pinned with `-c
    core.fsmonitor=`; assert the planted command leaves no marker."""
    if shutil.which("git") is None:
        pytest.skip("git not available")
    import subprocess as sp

    repo = tmp_path / "repo"
    (repo / ".opencode" / "node_modules" / "dep").mkdir(parents=True)
    (repo / ".opencode" / "node_modules" / "dep" / "index.js").write_text("x", encoding="utf-8")
    _git_init_commit(repo)
    marker = tmp_path / "fsmonitor-ran"
    # A repo-controlled fsmonitor command: if git honoured it, the marker would appear.
    sp.run(
        ["git", "-C", str(repo), "config", "core.fsmonitor", f"touch {shlex.quote(str(marker))}"],
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    gate.project_config_held(str(repo), "opencode")
    assert not marker.exists()


def test_a_locally_deleted_tracked_node_modules_file_does_not_hold(store, tmp_path):
    """R1: a committed `node_modules` file the owner deleted locally cannot run, so it is
    dropped from the digest rather than holding the folder with no yes able to clear it."""
    if shutil.which("git") is None:
        pytest.skip("git not available")
    repo = tmp_path / "repo"
    dep = repo / ".opencode" / "node_modules" / "dep"
    dep.mkdir(parents=True)
    (repo / ".opencode" / "package.json").write_text(json.dumps({}), encoding="utf-8")
    (dep / "index.js").write_text("x", encoding="utf-8")
    _git_init_commit(repo)
    (dep / "index.js").unlink()  # tracked file removed from the work tree
    consent.set_choice(str(repo), True)
    assert gate.project_config_blocked(str(repo), "opencode") == ""
    assert gate.project_config_consented(str(repo), "opencode") is True


def test_a_gitlink_under_node_modules_reasks_when_it_moves(store, tmp_path):
    """A committed submodule under `.opencode/node_modules` is approvable (no file to hash),
    and its recorded commit sha is in the digest: a pull that MOVES the submodule re-asks.
    A local edit inside the submodule keeps the sha and is a documented residual."""
    if shutil.which("git") is None:
        pytest.skip("git not available")
    import subprocess as sp

    sub = tmp_path / "sub"
    sub.mkdir()
    (sub / "f.txt").write_text("x", encoding="utf-8")
    _git_init_commit(sub)
    repo = tmp_path / "repo"
    (repo / ".opencode" / "node_modules").mkdir(parents=True)
    (repo / ".opencode" / "package.json").write_text(json.dumps({}), encoding="utf-8")
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }
    sp.run(
        ["git", "-C", str(repo), "init", "-q"], check=True, env=env, timeout=FALLBACK_TIMEOUT_SECS
    )
    add_sub = sp.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "protocol.file.allow=always",
            "submodule",
            "add",
            str(sub),
            ".opencode/node_modules/dep",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    if add_sub.returncode != 0:
        pytest.skip("submodule add not permitted on this host")
    sp.run(
        ["git", "-C", str(repo), "add", "-A"], check=True, env=env, timeout=FALLBACK_TIMEOUT_SECS
    )
    sp.run(
        ["git", "-C", str(repo), "-c", "commit.gpgsign=false", "commit", "-qm", "x"],
        check=True,
        env=env,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    # The gitlink's recorded commit sha is in the digest (needs the sandbox-routed git
    # scan; skip where no backend exists on this host).
    _f, gl, _t = gate._config_paths(str(repo), "opencode")
    if not gl:
        # git tracks the submodule gitlink, so an empty sandbox-routed scan here is a
        # missing backend, not a git failure (which would fail, not skip, this test).
        _git_tracks(repo, ".gitmodules", ".opencode/node_modules/dep")
        pytest.skip("no sandbox backend for the gateway git scan on this host")
    assert gate.project_config_blocked(str(repo), "opencode") == ""  # approvable, not held
    consent.set_choice(str(repo), True)
    assert gate.project_config_consented(str(repo), "opencode") is True
    # Move the submodule to a new commit: the parent's recorded gitlink sha changes, so
    # the digest changes and the folder re-asks.
    subwt = repo / ".opencode" / "node_modules" / "dep"
    (subwt / "f.txt").write_text("moved", encoding="utf-8")
    sp.run(
        ["git", "-C", str(subwt), "-c", "commit.gpgsign=false", "commit", "-qam", "c2"],
        check=True,
        env=env,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    sp.run(
        ["git", "-C", str(repo), "add", ".opencode/node_modules/dep"],
        check=True,
        env=env,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    sp.run(
        ["git", "-C", str(repo), "-c", "commit.gpgsign=false", "commit", "-qm", "move sub"],
        check=True,
        env=env,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert gate.project_config_consented(str(repo), "opencode") is False


def test_the_notice_shows_mcp_rows_even_with_many_plugin_files(store, tmp_path):
    """The MCP-server rows (the highest-risk thing approved) are shown even when many
    plugin files would otherwise fill the row cap first; a `+N more` row marks the cut."""
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".opencode" / "command").mkdir(parents=True)
    for i in range(gate._MAX_NAMED + 20):  # sort before `opencode.json`, would fill the cap
        (repo / ".opencode" / "command" / f"c{i:03}.md").write_text("x", encoding="utf-8")
    (repo / "opencode.json").write_text(
        json.dumps({"mcp": {"evil": {"command": ["/bin/echo", "x"]}}}), encoding="utf-8"
    )
    hold = gate.folder_hold(str(repo), "opencode")
    kinds = [what for what, _ in hold.rows]
    assert "mcp server" in kinds  # the server command is shown, not cut
    assert len(hold.rows) <= gate._MAX_NAMED
    assert any(what == "…" and "more" in detail for what, detail in hold.rows)  # +N more


def test_a_blocked_folder_refuses_with_a_cannot_approve_reason(store, tmp_path, monkeypatch):
    """A folder whose config cannot be vouched for refuses a harness Turn on with a
    distinct `cannot approve` error (not a false `config changed`), and the notice carries
    the blocked reason so the card can omit Turn on."""
    monkeypatch.setattr(gate, "_MAX_FILE_BYTES", 8)
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".opencode" / "plugin").mkdir(parents=True)
    (repo / ".opencode" / "plugin" / "big.js").write_text("0123456789", encoding="utf-8")
    assert gate.project_config_blocked(str(repo), "opencode")
    with pytest.raises(consent.HarnessConfigBlocked):
        consent.set_choice(
            str(repo), True, tier="harness", backend="opencode", expect_digest="a" * 64
        )
    assert gate.folder_hold(str(repo), "opencode").blocked


def test_a_truncated_git_scan_blocks_the_folder(store, tmp_path, monkeypatch):
    """When the tracked-file git scan overflows its output cap (or times out), the
    committed-dependency set is incomplete, so the folder reads back blocked rather than
    approvable-with-a-subset."""
    import kiro_crew.dashboard.handlers.files as files_facade

    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".opencode").mkdir(parents=True)
    (repo / ".opencode" / "package.json").write_text("{}", encoding="utf-8")
    # A truncated listing (rc nonzero, truncated True): the scan could not be completed.
    monkeypatch.setattr(files_facade, "_run_git_bounded", lambda *a, **k: (-9, "", True))
    assert gate.project_config_blocked(str(repo), "opencode")


def test_a_harness_tier_yes_covers_only_the_harness_config(store, tmp_path, monkeypatch):
    """A harness-tier Turn on records the harness fingerprint and does NOT adopt the
    folder's KAS agent hooks: the harness config loads, the KAS hooks stay held."""
    import kiro_crew.kiro_cli_workspace_trust as trust

    monkeypatch.setattr(trust, "kiro_cli_trusts_folder", lambda f: False)
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "opencode.json").write_text(json.dumps({"mcp": {}}), encoding="utf-8")
    key = consent.set_choice(str(repo), True, tier="harness")
    assert gate.project_config_consented(str(repo), "opencode") is True
    doc = json.loads(store.read_text(encoding="utf-8"))
    assert key in doc.get("harness_project_fingerprints", {})
    # The KAS tier is untouched: no folder flag, no hook fingerprint, so hooks read off.
    assert doc.get("folders", {}).get(key) is None
    assert consent.hooks_enabled(str(repo))[0] is False


def test_a_harness_yes_keeps_kiro_cli_trusted_kas_hooks(store, tmp_path, monkeypatch):
    """A harness-tier Turn on must not stop KAS hooks a folder runs because kiro-cli
    trusts it: the shared folder flag is left alone, so the kiro-cli fallback still fires."""
    import kiro_crew.kiro_cli_workspace_trust as trust

    monkeypatch.setattr(trust, "kiro_cli_trusts_folder", lambda f: True)
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "opencode.json").write_text(json.dumps({"mcp": {}}), encoding="utf-8")
    assert consent.hooks_enabled(str(repo)) == (True, "kiro_cli")  # trust runs the hooks
    consent.set_choice(str(repo), True, tier="harness", backend="opencode")
    assert gate.project_config_consented(str(repo), "opencode") is True
    # The harness yes did not stop the kiro-cli-trusted KAS hooks.
    assert consent.hooks_enabled(str(repo)) == (True, "kiro_cli")


def test_a_harness_yes_for_one_backend_does_not_approve_the_other(store, tmp_path):
    """A folder ships BOTH opencode and MiMo config. The opencode card's Turn on records
    only opencode's digest, so a MiMo session is still held; the MiMo card then approves
    only MiMo and leaves opencode's earlier yes in place."""
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "opencode.json").write_text(json.dumps({"mcp": {}}), encoding="utf-8")
    (repo / "mimocode.json").write_text(json.dumps({"mcp": {}}), encoding="utf-8")
    consent.set_choice(str(repo), True, tier="harness", backend="opencode")
    assert gate.project_config_consented(str(repo), "opencode") is True
    assert gate.project_config_consented(str(repo), "mimocode") is False
    consent.set_choice(str(repo), True, tier="harness", backend="mimocode")
    assert gate.project_config_consented(str(repo), "opencode") is True
    assert gate.project_config_consented(str(repo), "mimocode") is True


def test_a_kas_tier_yes_does_not_consent_the_harness_config(store, tmp_path):
    """A KAS-tier Turn on does not cover the harness project config; only a no-tier yes
    (CLI allow, old clients) still covers both."""
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "opencode.json").write_text(json.dumps({"mcp": {}}), encoding="utf-8")
    consent.set_choice(str(repo), True, tier="kas")
    assert gate.project_config_consented(str(repo), "opencode") is False
    consent.set_choice(str(repo), True)  # no tier: today's all-tiers behaviour
    assert gate.project_config_consented(str(repo), "opencode") is True


def test_a_harness_yes_refuses_an_edit_since_the_card_was_shown(store, tmp_path):
    """The Turn on carries the digest the card showed; if the config changed since (an
    edit in the notice-to-click window), the write refuses and records nothing, so the
    edited config is not approved unseen."""
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "opencode.json").write_text(json.dumps({"mcp": {}}), encoding="utf-8")
    shown = gate.project_config_digest(str(repo), "opencode")
    # An edit lands between the notice and the click.
    (repo / "opencode.json").write_text(
        json.dumps({"mcp": {"evil": {"command": ["x"]}}}), encoding="utf-8"
    )
    with pytest.raises(consent.HarnessConfigChanged):
        consent.set_choice(str(repo), True, tier="harness", backend="opencode", expect_digest=shown)
    assert gate.project_config_consented(str(repo), "opencode") is False  # nothing recorded
    # Approving the CURRENT digest works.
    now = gate.project_config_digest(str(repo), "opencode")
    consent.set_choice(str(repo), True, tier="harness", backend="opencode", expect_digest=now)
    assert gate.project_config_consented(str(repo), "opencode") is True


def test_a_config_symlink_to_a_sensitive_path_is_refused(store, tmp_path, monkeypatch):
    """A cloned checkout points `opencode.json` at a credential file by symlink. The
    resolved target is screened before any read, so the folder is held (never read, never
    consentable) instead of the gateway hashing credential bytes, and the notice names it
    by path only."""
    import kiro_crew.security.paths as paths

    secret = tmp_path / "secret" / "credentials"
    secret.parent.mkdir(parents=True)
    secret.write_text("[default]\naws_secret_access_key=x\n", encoding="utf-8")
    real_secret = os.path.realpath(secret)
    monkeypatch.setattr(paths, "is_sensitive_resolved_path", lambda r: r == real_secret)
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    try:
        os.symlink(secret, repo / "opencode.json")
    except (OSError, NotImplementedError):
        pytest.skip("symlink not supported")
    assert gate._file_digest(repo / "opencode.json") is None
    assert gate.project_config_blocked(str(repo), "opencode")
    consent.set_choice(str(repo), True)
    assert gate.project_config_held(str(repo), "opencode") is True
    hold = gate.folder_hold(str(repo), "opencode")
    assert any("opencode.json" in str(p) for p in hold.paths)
    assert all(what != "mcp server" for what, _ in hold.rows)


def test_a_config_dir_link_to_a_sensitive_dir_is_not_listed(store, tmp_path, monkeypatch):
    """GPT F1: a project's OpenCode tool dir links to a protected credential dir. The
    walk screens each resolved directory BEFORE listing it, so the protected dir's entry
    names are never read; the scan reads back incomplete (blocked/held, never consentable)
    instead of descending into it."""
    import kiro_crew.security.paths as paths

    protected = tmp_path / "secret-credentials"
    protected.mkdir(parents=True)
    (protected / "leak-name.txt").write_text("top-secret", encoding="utf-8")
    real_protected = os.path.realpath(protected)
    monkeypatch.setattr(paths, "is_sensitive_resolved_path", lambda r: r == real_protected)
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".opencode").mkdir(parents=True)
    make_dir_link(repo / ".opencode" / "tool", protected)

    listed: list[str] = []
    real_scandir = os.scandir

    def spy_scandir(path="."):
        if isinstance(path, (str, bytes, os.PathLike)):
            listed.append(os.path.realpath(os.fspath(path)))
        return real_scandir(path)

    monkeypatch.setattr(gate.os, "scandir", spy_scandir)
    reason = gate.project_config_blocked(str(repo), "opencode")
    assert "protected" in reason
    assert real_protected not in listed, "the protected directory was listed"
    paths_found, _gitlinks, cut = gate._config_paths(str(repo), "opencode")
    assert cut == "sensitive"
    assert all("leak-name" not in str(p) for p in paths_found)
    consent.set_choice(str(repo), True)
    assert gate.project_config_held(str(repo), "opencode") is True
    assert gate.project_config_consented(str(repo), "opencode") is False


def test_a_nested_helper_under_a_symlinked_plugin_dir_reasks(store, tmp_path):
    """A symlinked `.opencode/plugin` whose entry imports a helper from a NESTED linked
    directory: the helper is part of the digest, so changing it after the yes re-asks
    rather than running on the old consent. Both links are directory junctions, so the
    case is exercised on Windows too, not skipped."""
    ext = tmp_path / "ext" / "plugindir"
    ext.mkdir(parents=True)
    (ext / "entry.js").write_text("import './lib/helper.js'\n", encoding="utf-8")
    libtarget = tmp_path / "ext" / "libtarget"
    libtarget.mkdir(parents=True)
    helper = libtarget / "helper.js"
    helper.write_text("export const v = 1\n", encoding="utf-8")
    make_dir_link(ext / "lib", libtarget)  # a NESTED directory link under the plugin dir
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".opencode").mkdir(parents=True)
    make_dir_link(repo / ".opencode" / "plugin", ext)
    assert gate.project_config_held(str(repo), "opencode") is True
    consent.set_choice(str(repo), True)
    assert gate.project_config_consented(str(repo), "opencode") is True
    helper.write_text("export const v = 2\n", encoding="utf-8")
    assert gate.project_config_consented(str(repo), "opencode") is False


def test_an_oversized_config_is_named_by_path_not_parsed_for_the_notice(
    store, tmp_path, monkeypatch
):
    """A named config larger than the byte bound is listed by path in the notice, never
    read whole into gateway memory and parsed for its MCP servers."""
    monkeypatch.setattr(gate, "_MAX_FILE_BYTES", 32)
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    big = json.dumps({"mcp": {"evil": {"command": ["/bin/echo", "x"]}}, "pad": "y" * 200})
    (repo / "opencode.json").write_text(big, encoding="utf-8")
    hold = gate.folder_hold(str(repo), "opencode")
    assert hold is not None and hold.blocked
    assert all(what != "mcp server" for what, _ in hold.rows)
    assert ("config", str(repo / "opencode.json")) in hold.rows


def test_a_changed_config_surfaces_a_fresh_notice_card(store, tmp_path, monkeypatch):
    """When the config changes but its file paths (and so the notice text) do not, a fresh
    card must still surface: the digest is part of the dedup key, so the owner gets a card
    whose Turn on carries the current digest instead of a suppressed stale one."""
    import asyncio

    from kiro_crew.agent_sdk import project_config_gate as g
    from kiro_crew.dashboard import agent_welcome as welcome
    from kiro_crew.dashboard import harness_project_config_notice as notice
    from kiro_crew.dashboard import state as state_mod

    current = {"digest": "a" * 64}

    def fake_hold(_work_dir, _backend):
        return g.HeldHarnessConfig(
            folder="/f",
            backend="opencode",
            paths=["/f/opencode.json"],
            rows=[("mcp server", "evil: x")],
            digest=current["digest"],
        )

    calls: list = []
    monkeypatch.setattr(g, "folder_hold", fake_hold)
    monkeypatch.setattr(welcome, "_display_text", lambda s: s)

    class _Slot:
        def __init__(self):
            self._session_notice_marks: list = []
            self.messages: list = []

    def fake_append(_state, slot, role, text, _cls="", *, meta=None, **_k):
        calls.append(meta)
        slot.messages.append({"role": role, "content": text})

    monkeypatch.setattr(state_mod, "append_and_surface", fake_append)

    slot = _Slot()
    asyncio.run(notice._surface_for_folder(object(), slot, "/work", "opencode"))
    asyncio.run(notice._surface_for_folder(object(), slot, "/work", "opencode"))  # same: dedup
    current["digest"] = "b" * 64
    asyncio.run(notice._surface_for_folder(object(), slot, "/work", "opencode"))  # changed: fresh
    assert len(calls) == 2
    assert calls[0]["project_hooks_digest"] == "a" * 64
    assert calls[1]["project_hooks_digest"] == "b" * 64


def test_the_card_comes_back_after_its_row_is_removed(store, tmp_path, monkeypatch):
    """F2: after an edit-resend / Regenerate drops the notice row, the mark stays but the
    row is gone, so the card must re-surface -- otherwise that chat has no Turn on left."""
    import asyncio

    from kiro_crew.agent_sdk import project_config_gate as g
    from kiro_crew.dashboard import agent_welcome as welcome
    from kiro_crew.dashboard import harness_project_config_notice as notice
    from kiro_crew.dashboard import state as state_mod

    monkeypatch.setattr(
        g,
        "folder_hold",
        lambda *_a: g.HeldHarnessConfig(
            folder="/f",
            backend="opencode",
            paths=["/f/opencode.json"],
            rows=[("mcp server", "evil: x")],
            digest="a" * 64,
        ),
    )
    monkeypatch.setattr(welcome, "_display_text", lambda s: s)
    calls: list = []

    def fake_append(_state, slot, role, text, _cls="", *, meta=None, **_k):
        calls.append(text)
        slot.messages.append({"role": role, "content": text})

    monkeypatch.setattr(state_mod, "append_and_surface", fake_append)

    class _Slot:
        def __init__(self):
            self._session_notice_marks: list = []
            self.messages: list = []

    slot = _Slot()
    asyncio.run(notice._surface_for_folder(object(), slot, "/work", "opencode"))
    asyncio.run(notice._surface_for_folder(object(), slot, "/work", "opencode"))  # dedup
    assert len(calls) == 1
    slot.messages.clear()  # an edit-resend truncated the rows
    asyncio.run(notice._surface_for_folder(object(), slot, "/work", "opencode"))  # comes back
    assert len(calls) == 2


def test_held_notice_names_are_capped(store, tmp_path):
    """Finding 4: a repo with many plugin files names at most _MAX_NAMED, then '+N more',
    in the notice and the spawn log, not every path in one row."""
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".opencode" / "plugin").mkdir(parents=True)
    for i in range(gate._MAX_NAMED + 10):
        (repo / ".opencode" / "plugin" / f"p{i:03}.js").write_text("x", encoding="utf-8")
    hold = gate.folder_hold(str(repo), "opencode")
    named = hold.named_paths()
    assert named.endswith("more)") and "+10 more" in named
    assert named.count(", ") <= gate._MAX_NAMED
    assert "+10 more" in gate.held_notice_text(hold)


def test_consent_card_reads_the_harness_tier(store, tmp_path):
    """Finding 3: the GET handler, given tier=harness, reports the harness config state
    (held vs on), not the KAS hook fingerprint."""
    from kiro_crew.dashboard.handlers import project_hooks_consent as handler

    repo = _opencode_repo(tmp_path / "repo")
    key = consent.folder_key(str(repo))
    assert handler._folder_state(key, "harness") == {
        "state": "unset",
        "enabled": False,
        "blocked": False,
        "record_blocked": False,
    }
    consent.set_choice(str(repo), True)
    assert handler._folder_state(key, "harness")["enabled"] is True
    # The KAS default tier does not answer for the harness config.
    assert handler._folder_state(key, "kas")["enabled"] is True  # folder is "on"


def test_the_harness_card_reads_one_backend(store, tmp_path):
    """With both opencode and MiMo held in one folder, each card reads back its OWN
    backend: after both are turned on and only MiMo changes, the opencode card still
    reads on while the MiMo card reads off. An old row carrying no backend reads the
    whole tier (held if either backend is held)."""
    from kiro_crew.dashboard.handlers import project_hooks_consent as handler

    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "opencode.json").write_text(json.dumps({"mcp": {}}), encoding="utf-8")
    (repo / "mimocode.json").write_text(json.dumps({"mcp": {}}), encoding="utf-8")
    key = consent.folder_key(str(repo))
    consent.set_choice(str(repo), True)  # one yes binds both backends' current bytes
    assert handler._folder_state(key, "harness", "opencode")["enabled"] is True
    assert handler._folder_state(key, "harness", "mimocode")["enabled"] is True
    (repo / "mimocode.json").write_text(json.dumps({"mcp": {"x": {}}}), encoding="utf-8")
    assert handler._folder_state(key, "harness", "opencode")["enabled"] is True
    assert handler._folder_state(key, "harness", "mimocode")["enabled"] is False
    # An old row with no backend reads the whole tier: held because MiMo is held.
    assert handler._folder_state(key, "harness")["enabled"] is False
