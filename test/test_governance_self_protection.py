"""Self-protection of the governance trust-root files (KEYSTONE).

Under "secure by default, not by mandate", what prevents a prompt-injected agent
from rewriting its own ceiling is that the policy/profile files are on the
sensitive-path floor (read + write blocked on every file-tool surface via
``is_sensitive_path``) and that the OS sandbox mounts them read-only for the
agent's shell. These tests pin the ``is_sensitive_path`` half; the shell half is
the sandbox's, not a matcher over command text.
"""

from __future__ import annotations

import fnmatch
import json
import os

import pytest

from conftest import requires_symlinks
from kiro_crew import security
from kiro_crew.hooks import TOOL_DENY, HookManager, validate_file_path
from kiro_crew.platform.context import PlatformCompositionError
from kiro_crew.platform.governance import assert_governance_paths_protected
from kiro_crew.security import paths as security_paths

# The data home moved from the top-level ``~/.kirocrew`` to ``~/.kiro/crew``.
# The security floor gates the trust-root files under EVERY known crew-home
# prefix (current ``~/.kiro/crew``, the archived rollback copy, and the pre-move
# legacy ``~/.kirocrew``), so pin both the new default and the still-gated legacy
# location.
_GOV_FILES = (
    "~/.kiro/crew/security_policy.json",
    "~/.kiro/crew/profiles/app-deploy-web.json",
    "~/.kiro/crew/admission_policy.json",
    "~/.kirocrew/security_policy.json",
    "~/.kirocrew/profiles/app-deploy-web.json",
    "~/.kirocrew/admission_policy.json",
)


def test_profiles_dir_and_children_blocked():
    assert security.is_sensitive_path("~/.kiro/crew/profiles")
    assert security.is_sensitive_path("~/.kiro/crew/profiles/anything.json")
    assert security.is_sensitive_path("~/.kiro/crew/profiles/nested/deep.json")
    # Legacy pre-move home is still gated.
    assert security.is_sensitive_path("~/.kirocrew/profiles")
    assert security.is_sensitive_path("~/.kirocrew/profiles/anything.json")
    assert security.is_sensitive_path("~/.kirocrew/profiles/nested/deep.json")


def test_non_governance_crew_paths_still_readable():
    # The crew home itself is NOT blanket-sensitive — only the trust-root
    # files are.  A normal state file under it must remain accessible.
    assert not security.is_sensitive_path("~/.kiro/crew/sessions.db")
    assert not security.is_sensitive_path("~/.kiro/crew/config.json")
    assert not security.is_sensitive_path("~/.kirocrew/sessions.db")
    assert not security.is_sensitive_path("~/.kirocrew/config.json")


def test_agent_fs_write_to_policy_denied_at_gate():
    # The PreToolUse host gate treats a path-like title via is_sensitive_path.
    hooks = HookManager()
    home = os.path.expanduser("~")
    result = hooks.on_tool_call(f"{home}/.kiro/crew/security_policy.json")
    assert result.action == TOOL_DENY


# ── run-marker exec dir (mint execs its contents unsandboxed) ─────────────────
# The run/ dir holds paths the gateway execs outside the sandbox (sandbox
# launcher scripts + the remote-instance run-marker mint reads over SSH). A
# prompt-injected agent that could write there could plant an exec path — pin
# that the whole dir is on the read+write sensitive floor.
_RUN_EXEC_PATHS = (
    "~/.kirocrew/run",
    "~/.kirocrew/run/gateway-7781.bin",
    "~/.kirocrew/run/kirocrew_sandbox_abc.py",
)


_SENSITIVE_CASES = [
    *(("test_governance_files_are_sensitive", p) for p in _GOV_FILES),
    *(("test_run_exec_dir_is_sensitive", p) for p in _RUN_EXEC_PATHS),
]
_WRITE_GATE_CASES = [
    *(("test_validate_file_path_rejects_governance_files", p) for p in _GOV_FILES),
    *(("test_validate_file_path_rejects_run_exec_dir", p) for p in _RUN_EXEC_PATHS),
]


@pytest.mark.parametrize(("origin", "path"), _SENSITIVE_CASES)
def test_trust_root_path_is_sensitive(origin, path):
    assert security.is_sensitive_path(path)


@pytest.mark.parametrize(("origin", "path"), _WRITE_GATE_CASES)
def test_validate_file_path_rejects_trust_root_path(origin, path):
    # The dashboard / taskrunner / skills write path gate rejects them.
    assert validate_file_path(path) is None


def test_agent_fs_write_to_run_marker_denied_at_gate():
    hooks = HookManager()
    home = os.path.expanduser("~")
    result = hooks.on_tool_call(f"{home}/.kirocrew/run/gateway-7781.bin")
    assert result.action == TOOL_DENY


def test_the_named_ceiling_and_secret_leaves_are_fenced_at_the_OS_LAYER():
    """The leaves this file names are fenced where a SUBPROCESS is actually bound.

    This assertion must not run ``is_sensitive_bash_command`` over eight attached-redirect
    spellings (``>~/.kiro/crew/./<leaf>`` and the ``<`` input forms). It was testing the
    wrong layer, and the layer it tested could not hold: a spawned shell reaches a file
    through an ``open()`` that never routes through the tool gate, so a path fenced only
    there is readable in any sandbox mode whatever the text matcher recognises. Matching
    one more spelling never converges (``/./``, a glued redirect, ``pushd``, an
    assignment, a conditional assignment).

    What binds a subprocess is the OS layer in :mod:`kiro_crew.sandbox`, so that is what
    is pinned: every leaf named here carries a HIDDEN (bind-masked in every mode) or
    READONLY (readable in-sandbox, never writable) disposition.

    Two residuals are stated rather than asserted away, because the OS layer does not
    close either and no text matcher can:

    * READONLY permits the READ, so an in-sandbox reader can still open
      ``security_policy.json``. Only its WRITE is refused, in every mode.
    * ``sel_hmac.key`` is VISIBLE, not fenced at all: in-sandbox code needs read AND
      write, so by the sandbox's own design it "stays on the tool gate alone". Only
      ``is_sensitive_path`` on the file-tool path refuses it; no bash-layer fence
      remains. Closing that properly
      means moving its in-sandbox reader behind the gateway so the leaf can become
      HIDDEN -- a sandbox change, not another regex.

    ``test_sandbox_governance_mask.py`` pins the dispositions themselves.
    """
    from kiro_crew import sandbox

    fenced = sandbox._CREW_HIDDEN_LEAVES + sandbox._CREW_READONLY_LEAVES

    def _carries(leaf: str, entries: "tuple[str, ...]") -> bool:
        return any(entry == leaf or entry.endswith("/" + leaf) for entry in entries)

    for leaf in ("live_target.json", "security_policy.json", ".env"):
        assert _carries(leaf, fenced), leaf

    # Pinned as VISIBLE on purpose: if it ever becomes maskable this assertion fails and
    # the residual above is what should be revisited.
    assert _carries("sel_hmac.key", sandbox._CREW_SANDBOX_VISIBLE_LEAVES)
    assert not _carries("sel_hmac.key", fenced)


def test_home_var_expansion_survives_windows_backslashes(monkeypatch):
    """$HOME expansion must not be defeated by Windows backslash home paths.

    The fix: $HOME is expanded per-token AFTER shlex.split, so backslashes in
    the expanded path are never reinterpreted as escape characters by shlex."""
    import os as _os

    from kiro_crew.security import normalize_shell_command

    win_home = r"C:\Users\runneradmin"
    monkeypatch.setattr(_os.path, "expanduser", lambda _p: win_home)

    tokens = normalize_shell_command("cat $HOME/.kiro/crew/live_target.json")
    assert tokens[0] == "cat"
    # The path must contain the FULL Windows home (backslashes intact),
    # not the mangled 'C:Usersrunneradmin' that shlex would produce.
    assert win_home in tokens[1], f"Expected {win_home!r} in {tokens[1]!r}"
    assert ".kiro/crew/live_target.json" in tokens[1]


# Browser Mode's enable/engine gate is a keystone: presence of the enable file
# authorizes browser operation (and in attach mode, driving the operator's real
# logged-in browser), so a prompt-injected agent must not be able to author it.
_BROWSER_KEYSTONE = (
    "~/.kiro/crew/browser-mode-enabled",
    "~/.kiro/crew/browser-engine",
    "~/.kirocrew/browser-mode-enabled",
)


@pytest.mark.parametrize("path", _BROWSER_KEYSTONE)
def test_browser_mode_gate_is_sensitive(path):
    assert security.is_sensitive_path(path)
    assert validate_file_path(path) is None


def test_case_variant_policy_path_is_sensitive():
    # Case-fold keystone: an alternate-case policy path (the same file on a
    # case-insensitive FS) must still be treated as sensitive.
    assert security.is_sensitive_path("~/.kiro/crew/Security_Policy.json")
    assert security.is_sensitive_path("~/.KIRO/CREW/profiles/x.json")
    # Legacy pre-move home is still gated.
    assert security.is_sensitive_path("~/.kirocrew/Security_Policy.json")
    assert security.is_sensitive_path("~/.KIROCREW/profiles/x.json")


def test_boot_assertion_passes_with_paths_present():
    assert_governance_paths_protected()  # no raise — default list has them


def test_boot_assertion_fails_if_paths_dropped(monkeypatch):
    # Simulate a refactor that dropped the governance entries → fail closed.
    monkeypatch.setattr(security, "_SENSITIVE_HOME_DIRS", [".aws", ".ssh"])
    with pytest.raises(PlatformCompositionError):
        assert_governance_paths_protected()


@requires_symlinks
@pytest.mark.parametrize("env", ["KIROCREW_SECURITY_POLICY", "KIROCREW_ADMISSION_POLICY"])
def test_the_file_a_policy_variable_names_is_fenced_like_its_home_leaf(env, monkeypatch, tmp_path):
    """Read gate, write gate and sandbox mask, under the link it is named by and its target.

    The value is read as its loader reads it, so the padding is stripped; unset, nothing moves.
    """
    for var in ("KIROCREW_SECURITY_POLICY", "KIROCREW_ADMISSION_POLICY"):
        monkeypatch.delenv(var, raising=False)
    real = tmp_path / "ops" / "policy.json"
    real.parent.mkdir()
    real.write_text("{}", encoding="utf-8")
    link = tmp_path / "policy-link.json"
    link.symlink_to(real)
    security._home_targets_cache.clear()
    unset_mask = set(security.sandbox_credential_targets())
    assert not security.is_sensitive_path(str(link))
    assert not security.is_sensitive_write_path(str(real))

    monkeypatch.setenv(env, f" {link} ")
    security._home_targets_cache.clear()
    for spelling in (str(link), str(real)):
        assert security.is_sensitive_path(spelling)
        assert security.is_sensitive_write_path(spelling)
    added = set(security.sandbox_credential_targets()) - unset_mask
    assert added == {os.path.realpath(real)}


@pytest.mark.parametrize("env", ["KIROCREW_SECURITY_POLICY", "KIROCREW_ADMISSION_POLICY"])
def test_a_folder_a_policy_variable_names_fences_nothing(env, monkeypatch, tmp_path):
    """Its loader reads no folder, and fencing or masking one would refuse every file in it."""
    for var in ("KIROCREW_SECURITY_POLICY", "KIROCREW_ADMISSION_POLICY"):
        monkeypatch.delenv(var, raising=False)
    folder = tmp_path / "policy-folder"
    folder.mkdir()
    security._home_targets_cache.clear()
    unset_mask = set(security.sandbox_credential_targets())

    monkeypatch.setenv(env, str(folder))
    security._home_targets_cache.clear()
    inside = str(folder / "notes.md")
    assert not security.is_sensitive_path(inside)
    assert not security.is_sensitive_write_path(inside)
    assert set(security.sandbox_credential_targets()) == unset_mask
    security._home_targets_cache.clear()


@pytest.mark.skipif(os.name == "nt", reason="Win32 folds a '..' as text, as the loader does")
def test_the_resolver_child_answers_a_named_file_only_where_its_spelling_walks(tmp_path):
    """A ``..`` after a missing name, or a folder, has no answer; a missing leaf has one."""
    import struct

    from kiro_crew.security import _child_realpath
    from kiro_crew.subprocess_pool import OP_REALPATH_FILE_IN_FOLDER, pack_strings, unpack_strings

    ops = tmp_path.resolve() / "ops"
    ops.mkdir()
    paths = [f"{ops}/gone/../policy.json", str(ops), str(ops / "policy.json")]
    request = pack_strings([os.fsencode(path) for path in paths])
    response = _child_realpath._handle(struct.pack(">IB", 9, OP_REALPATH_FILE_IN_FOLDER) + request)
    assert response[:5] == struct.pack(">IB", 9, 0)  # its id, answered
    assert unpack_strings(response[5:]) == [b"", b"", os.fsencode(str(ops / "policy.json"))]


def test_boot_assertion_fails_if_a_policy_variable_leaves_the_floor(monkeypatch):
    rows = security_paths._POLICY_FILE_ENVS
    monkeypatch.setattr(security_paths, "_POLICY_FILE_ENVS", rows[:1])
    with pytest.raises(PlatformCompositionError, match="KIROCREW_ADMISSION_POLICY"):
        assert_governance_paths_protected()


@requires_symlinks
@pytest.mark.skipif(os.name == "nt", reason="the POSIX sandbox launchers")
@pytest.mark.parametrize("backend", ["namespace", "seatbelt"])
def test_the_native_sandbox_seals_the_file_a_policy_variable_names(backend, monkeypatch, tmp_path):
    """Read-only as the loader spells it and resolved, with the link guarded against a repoint."""
    from kiro_crew import sandbox
    from kiro_crew.sandbox_plan import SandboxRequest, plan_confinement

    real = tmp_path / "ops" / "policy.json"
    real.parent.mkdir()
    real.write_text("{}", encoding="utf-8")
    link = tmp_path / "policy-link.json"
    link.symlink_to(real)
    monkeypatch.delenv("KIROCREW_ADMISSION_POLICY", raising=False)
    monkeypatch.setenv("KIROCREW_SECURITY_POLICY", str(link))
    request = SandboxRequest(tier="standard", backend=backend)
    host = sandbox._live_plan_host(request)
    plan = plan_confinement(request, host)
    assert {str(link), os.path.realpath(real)} <= set(plan.readonly)
    assert str(link) in host.project_ancestor_guards
    assert plan.refusals == ()


@requires_symlinks
@pytest.mark.skipif(os.name == "nt", reason="the POSIX sandbox launchers")
@pytest.mark.parametrize("backend", ["namespace", "seatbelt"])
def test_the_native_seal_follows_a_padded_value_the_way_its_loader_reads_it(
    backend, monkeypatch, tmp_path
):
    """Stripped, and a ``..`` after a link taken after the link, as the kernel walks it."""
    from kiro_crew import sandbox
    from kiro_crew.sandbox_plan import SandboxRequest, plan_confinement

    real = tmp_path / "ops" / "policy.json"
    (tmp_path / "ops" / "sub").mkdir(parents=True)
    real.write_text("{}", encoding="utf-8")
    (tmp_path / "ws").mkdir()
    (tmp_path / "ws" / "link").symlink_to(tmp_path / "ops" / "sub")
    monkeypatch.delenv("KIROCREW_ADMISSION_POLICY", raising=False)
    monkeypatch.setenv("KIROCREW_SECURITY_POLICY", f" {tmp_path}/ws/link/../policy.json ")
    request = SandboxRequest(tier="standard", backend=backend)
    plan = plan_confinement(request, sandbox._live_plan_host(request))
    assert os.path.realpath(real) in plan.readonly
    assert plan.refusals == ()


@requires_symlinks
@pytest.mark.skipif(os.name == "nt", reason="the POSIX sandbox launchers")
@pytest.mark.parametrize("ending", ["", "/", "/."], ids=["plain", "slash", "slash-dot"])
@pytest.mark.parametrize("backend", ["namespace", "seatbelt"])
def test_a_link_a_written_dotdot_climbs_out_of_is_guarded(backend, ending, monkeypatch, tmp_path):
    """Retargeting the link or renaming the folder its ``..`` leaves would swap the file.

    The loader reads the value as a ``Path``, which drops a trailing ``/`` or ``/.``.
    """
    from kiro_crew import sandbox
    from kiro_crew.sandbox_plan import SandboxRequest, plan_confinement

    root = tmp_path.resolve()
    (root / "ops" / "sub").mkdir(parents=True)
    (root / "ops" / "policy.json").write_text("{}", encoding="utf-8")
    (root / "ws").mkdir()
    (root / "ws" / "link").symlink_to(root / "ops" / "sub")
    monkeypatch.delenv("KIROCREW_ADMISSION_POLICY", raising=False)
    monkeypatch.setenv("KIROCREW_SECURITY_POLICY", f" {root}/ws/link/../policy.json{ending} ")
    request = SandboxRequest(tier="standard", backend=backend)
    plan = plan_confinement(request, sandbox._live_plan_host(request))
    guarded = {str(root / "ws" / "link"), str(root / "ops" / "sub")}
    assert guarded <= set(plan.runtime_ancestor_guards)
    assert plan.refusals == ()


@requires_symlinks
@pytest.mark.skipif(os.name == "nt", reason="the POSIX sandbox launchers")
@pytest.mark.parametrize("backend", ["namespace", "seatbelt"])
def test_a_written_dotdot_guards_the_folder_the_kernel_reaches_not_its_text_fold(
    backend, monkeypatch, tmp_path
):
    """``ws/link/../q`` reaches ``ops/q`` through the link; ``ws/q`` is another folder."""
    from kiro_crew import sandbox
    from kiro_crew.sandbox_plan import SandboxRequest, plan_confinement

    root = tmp_path.resolve()
    (root / "ops" / "sub").mkdir(parents=True)
    (root / "ops" / "q").mkdir()
    (root / "ops" / "q" / "policy.json").write_text("{}", encoding="utf-8")
    (root / "ws" / "q").mkdir(parents=True)
    (root / "ws" / "link").symlink_to(root / "ops" / "sub")
    monkeypatch.delenv("KIROCREW_ADMISSION_POLICY", raising=False)
    monkeypatch.setenv("KIROCREW_SECURITY_POLICY", f"{root}/ws/link/../q/policy.json")
    request = SandboxRequest(tier="standard", backend=backend)
    host = sandbox._live_plan_host(request)
    plan = plan_confinement(request, host)
    assert str(root / "ops" / "q" / "policy.json") in plan.readonly
    guarded = {str(root / "ws" / "link"), str(root / "ops" / "sub"), str(root / "ops" / "q")}
    assert guarded <= set(plan.runtime_ancestor_guards)
    unrelated = str(root / "ws" / "q")
    assert unrelated not in host.project_ancestor_guards
    assert unrelated not in plan.runtime_ancestor_guards
    assert plan.refusals == ()
    security._home_targets_cache.clear()
    reached = str(root / "ops" / "q" / "policy.json")
    assert security.is_sensitive_path(reached) and security.is_sensitive_write_path(reached)
    security._home_targets_cache.clear()


@pytest.mark.skipif(os.name == "nt", reason="the POSIX sandbox launchers")
@pytest.mark.parametrize("backend", ["namespace", "seatbelt"])
def test_a_value_its_loader_cannot_open_fences_nothing_its_text_folds_to(
    backend, monkeypatch, tmp_path
):
    """``ops/current/../admission.json`` with no ``ops/current`` fails the loader's open;
    ``ops/admission.json``, which a non-strict ``realpath`` folds it to, is another file."""
    from kiro_crew import sandbox
    from kiro_crew.sandbox_plan import SandboxRequest, plan_confinement

    root = tmp_path.resolve()
    unrelated = root / "ops" / "admission.json"
    unrelated.parent.mkdir()
    unrelated.write_text("{}", encoding="utf-8")
    for var in ("KIROCREW_SECURITY_POLICY", "KIROCREW_ADMISSION_POLICY"):
        monkeypatch.delenv(var, raising=False)
    request = SandboxRequest(tier="standard", backend=backend)

    def built():
        security._home_targets_cache.clear()
        host = sandbox._live_plan_host(request)
        plan = plan_confinement(request, host)
        guards = (host.project_ancestor_guards, plan.runtime_ancestor_guards)
        return host, plan, guards, set(security.sandbox_credential_targets())

    _host, unset_plan, unset_guards, unset_mask = built()
    monkeypatch.setenv("KIROCREW_ADMISSION_POLICY", f"{root}/ops/current/../admission.json")
    host, plan, guards, mask = built()
    assert not security.is_sensitive_path(str(unrelated))
    assert not security.is_sensitive_write_path(str(unrelated))
    security._home_targets_cache.clear()
    assert str(unrelated) not in plan.readonly
    assert str(unrelated) not in host.project_mcp_targets
    assert set(plan.readonly) == set(unset_plan.readonly)
    assert guards == unset_guards
    assert mask == unset_mask
    assert plan.refusals == ()


@pytest.mark.parametrize(
    ("name", "unrelated"),
    [("p[1].json", "p1.json"), ("p*.json", "pX.json"), ("p?.json", "pX.json"), ("p{a,b}", "pa")],
)
def test_a_glob_character_in_a_credential_target_is_excluded_as_itself(
    name, unrelated, monkeypatch, tmp_path
):
    """ripgrep skips the named file only, never another its name would match as a glob."""
    from kiro_crew.dashboard.handlers import files

    root = tmp_path.resolve()
    monkeypatch.setattr(files, "sandbox_credential_targets", lambda *_a, **_k: [str(root / name)])
    flag, pattern = files._grep_sensitive_globs(str(root))
    assert flag == "--iglob" and pattern.startswith("!/")
    assert fnmatch.fnmatchcase(f"/{name}", pattern[1:])
    assert not fnmatch.fnmatchcase(f"/{unrelated}", pattern[1:])
    assert not {"{", "}"} & set(pattern.replace("[{]", "").replace("[}]", ""))


@pytest.mark.skipif(os.name == "nt", reason="the POSIX sandbox launchers")
@pytest.mark.parametrize("backend", ["namespace", "seatbelt"])
def test_a_named_policy_file_that_does_not_exist_is_not_sealed_or_guarded(
    backend, monkeypatch, tmp_path
):
    """Nothing to protect, so the folder it would sit in stays free to rename."""
    from kiro_crew import sandbox
    from kiro_crew.sandbox_plan import SandboxRequest, plan_confinement

    parent = tmp_path.resolve() / "ops"
    parent.mkdir()
    missing = parent / "policy.json"
    monkeypatch.delenv("KIROCREW_ADMISSION_POLICY", raising=False)
    monkeypatch.setenv("KIROCREW_SECURITY_POLICY", str(missing))
    request = SandboxRequest(tier="standard", backend=backend)
    host = sandbox._live_plan_host(request)
    plan = plan_confinement(request, host)
    assert str(missing) not in plan.readonly
    assert str(parent) not in host.project_ancestor_guards
    assert str(parent) not in plan.runtime_ancestor_guards
    assert plan.refusals == ()


@requires_symlinks
@pytest.mark.skipif(os.name == "nt", reason="the POSIX sandbox launchers")
@pytest.mark.parametrize("backend", ["namespace", "seatbelt"])
def test_a_value_the_seal_cannot_hold_is_left_out_of_the_plan(backend, monkeypatch, tmp_path):
    """A folder or a link loop is not sealed: that would lock a folder or stop every spawn."""
    from kiro_crew import sandbox
    from kiro_crew.sandbox_plan import SandboxRequest, plan_confinement

    folder = tmp_path / "policy-folder"
    folder.mkdir()
    loop = tmp_path / "loop.json"
    loop.symlink_to(loop)
    monkeypatch.setenv("KIROCREW_SECURITY_POLICY", str(loop))
    monkeypatch.setenv("KIROCREW_ADMISSION_POLICY", str(folder))
    request = SandboxRequest(tier="standard", backend=backend)
    plan = plan_confinement(request, sandbox._live_plan_host(request))
    assert not {str(loop), str(folder), os.path.realpath(folder)} & set(plan.readonly)
    assert plan.refusals == ()


@pytest.mark.skipif(os.name == "nt", reason="the POSIX sandbox launchers")
@pytest.mark.parametrize("masked", [False, True], ids=["native", "enforced-harness-mask"])
@pytest.mark.parametrize("backend", ["namespace", "seatbelt"])
def test_a_policy_file_inside_an_operator_write_exception_keeps_the_exception(
    backend, masked, monkeypatch, tmp_path
):
    """The named file is sealed on its own; the exception that holds it stays writable."""
    from kiro_crew import sandbox, sandbox_tiers
    from kiro_crew.config import config_path
    from kiro_crew.security.paths import sandbox_credential_targets

    monkeypatch.setattr(sandbox_tiers, "_READONLY_LAYER_CACHE", {}, raising=False)
    monkeypatch.setattr(sandbox_tiers, "_READONLY_LAYER_WARNED", set(), raising=False)
    drive = tmp_path / "drive"
    mine = drive / "Users" / "me"
    policy = mine / "ops" / "policy.json"
    policy.parent.mkdir(parents=True)
    policy.write_text("{}", encoding="utf-8")
    monkeypatch.delenv("KIROCREW_ADMISSION_POLICY", raising=False)
    monkeypatch.setenv("KIROCREW_SECURITY_POLICY", str(policy))
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    agent_cfg = {"sandbox_readonly_paths": [str(drive)], "sandbox_readonly_exceptions": [str(mine)]}
    path.write_text(json.dumps({"agent": agent_cfg}), encoding="utf-8")
    # An enforced harness is handed the credential mask, which hides the named file too.
    hidden = sandbox_credential_targets() if masked else ()
    assert (os.path.realpath(policy) in hidden) is masked
    plan = sandbox._spawn_plan(backend, "standard", extra_hidden_dirs=hidden)
    assert plan.operator_writable == (os.path.realpath(mine),)
    assert plan.refusals == ()
    if masked:
        assert os.path.realpath(policy) in {mask.path for mask in plan.masks}
    else:
        assert str(policy) in plan.readonly
