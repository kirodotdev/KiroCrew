"""Coverage for ``dashboard/handlers/worktree.py`` refusal and cleanup branches.

``test_worktree_create.py`` already covers this module end-to-end, but every one
of its git-touching tests goes through ``_require_sandbox_exec()`` and SKIPS on a
host where the OS sandbox cannot establish isolation -- which is most CI runners.
The result is that the module's interesting halves (the config probes, the
cleanup unwind, ``_create_worktree_sync``'s eight refusal returns and the
endpoint's audit-and-refuse paths) are unmeasured there.

So nothing here runs git. The boundary is injected at exactly two seams:
``_run_git`` (a table-driven stand-in returning canned
``subprocess.CompletedProcess`` values) and, for the endpoint tests,
``_toplevel_probe`` / ``_create_worktree_sync``. No subprocess is spawned, no
network is touched, and every filesystem write lands under ``tmp_path`` or the
autouse-isolated ``KIROCREW_HOME`` from ``conftest.py``.

Style follows ``test_worktree_create.py`` (aiohttp ``TestClient`` +
``TestServer`` for endpoint work, direct calls for the sync helpers) and
``test_dashboard_handlers_core_coverage.py`` (``monkeypatch``-swapped seams, a
recorder in place of the SEL audit).
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from git_maintenance_helpers import git_maintenance_off_entries

from kiro_crew import git_config_hooks
from kiro_crew.dashboard.handlers import worktree as wt
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

# ── injected git boundary ────────────────────────────────────────────────


def _proc(args, returncode=0, stdout="", stderr=""):
    return subprocess.CompletedProcess(list(args), returncode, stdout, stderr)


class FakeGit:
    """Table-driven stand-in for ``_run_git``.

    ``table`` maps an argv PREFIX tuple to ``(returncode, stdout, stderr)``.
    First matching prefix wins, so insertion order puts the specific entries
    ahead of the general ones; anything unmatched gets ``default``.
    """

    def __init__(self, table=None, default=(0, "", "")):
        self.table = dict(table or {})
        self.default = default
        self.calls: list[tuple[tuple[str, ...], str]] = []
        self.envs: list[dict[str, str] | None] = []

    def __call__(self, args, cwd, *, stdout_decoder=None, env=None, scan_git_stderr=False):
        # ``stdout_decoder`` and ``scan_git_stderr`` mirror the real ``_run_git``
        # signature; the table's canned stdout is already a str, which every
        # decoder passes through unchanged, and no hook-config scan runs here,
        # so the double records the call and ignores both.
        self.calls.append((tuple(args), cwd))
        self.envs.append(env)
        for prefix, result in self.table.items():
            if tuple(args[: len(prefix)]) == tuple(prefix):
                return _proc(args, *result)
        return _proc(args, *self.default)

    def ran(self, *prefix) -> bool:
        return any(call[: len(prefix)] == prefix for call, _ in self.calls)


@pytest.fixture
def git(monkeypatch):
    """Install a :class:`FakeGit` and hand it back for per-test programming."""
    fake = FakeGit()
    monkeypatch.setattr(wt, "_run_git", fake)
    return fake


@pytest.fixture
def audit(monkeypatch):
    """Swap the SEL audit seam for a recorder."""
    recorder = MagicMock()
    monkeypatch.setattr(wt, "sel", lambda: recorder)
    return recorder


def _outcomes(recorder) -> list[str]:
    return [c.kwargs.get("error", "") for c in recorder.log_api_access.call_args_list]


# ── _run_git ─────────────────────────────────────────────────────────────


class TestRunGit:
    """The sandbox chokepoint, the temp-file cleanup, and the launcher probe."""

    @staticmethod
    def _spawn(cleanup=None):
        def fake(argv, mode="standard", **kw):
            return list(argv), {}, cleanup

        return fake

    def test_missing_backend_becomes_sandbox_unavailable(self, monkeypatch):
        monkeypatch.setattr(
            wt, "sandboxed_spawn_argv", MagicMock(side_effect=RuntimeError("no backend"))
        )
        with pytest.raises(wt.SandboxUnavailable, match="no backend"):
            wt._run_git(["--version"], os.getcwd())

    def test_terminal_prompt_is_disabled_and_overrides_are_prepended(self, monkeypatch, tmp_path):
        seen: dict = {}

        def fake_spawn(argv, mode="standard", **kw):
            seen["argv"] = list(argv)
            return list(argv), {}, None

        def fake_run(argv, **kwargs):
            seen["env"] = kwargs.get("env")
            seen["timeout"] = kwargs.get("timeout")
            return _proc(argv)

        monkeypatch.setattr(wt, "sandboxed_spawn_argv", fake_spawn)
        monkeypatch.setattr(wt.subprocess, "run", fake_run)
        wt._run_git(["status"], str(tmp_path))
        assert seen["argv"][0] == "git"
        assert f"core.hooksPath={os.devnull}" in seen["argv"]
        assert seen["env"]["GIT_TERMINAL_PROMPT"] == "0"
        assert seen["timeout"] == wt._GIT_TIMEOUT

    def test_cleanup_file_is_unlinked(self, monkeypatch, tmp_path):
        scratch = tmp_path / "wrapper.json"
        scratch.write_text("{}", encoding="utf-8", newline="\n")
        monkeypatch.setattr(wt, "sandboxed_spawn_argv", self._spawn(str(scratch)))
        monkeypatch.setattr(wt.subprocess, "run", lambda argv, **kw: _proc(argv))
        wt._run_git(["status"], str(tmp_path))
        assert not scratch.exists()

    def test_missing_cleanup_file_is_suppressed(self, monkeypatch, tmp_path):
        """``os.unlink`` on an already-gone wrapper must not surface as an error."""
        monkeypatch.setattr(
            wt, "sandboxed_spawn_argv", self._spawn(str(tmp_path / "never-created"))
        )
        monkeypatch.setattr(wt.subprocess, "run", lambda argv, **kw: _proc(argv))
        assert wt._run_git(["status"], str(tmp_path)).returncode == 0

    def test_cleanup_runs_even_when_the_spawn_raises(self, monkeypatch, tmp_path):
        scratch = tmp_path / "wrapper.json"
        scratch.write_text("{}", encoding="utf-8", newline="\n")
        monkeypatch.setattr(wt, "sandboxed_spawn_argv", self._spawn(str(scratch)))

        def boom(argv, **kw):
            raise subprocess.TimeoutExpired(argv, wt._GIT_TIMEOUT)

        monkeypatch.setattr(wt.subprocess, "run", boom)
        with pytest.raises(subprocess.TimeoutExpired):
            wt._run_git(["status"], str(tmp_path))
        assert not scratch.exists()

    def test_launcher_stderr_prefix_is_a_refusal(self, monkeypatch, tmp_path):
        monkeypatch.setattr(wt, "sandboxed_spawn_argv", self._spawn())
        monkeypatch.setattr(
            wt.subprocess,
            "run",
            lambda argv, **kw: _proc(argv, 1, "", f"{wt._SANDBOX_LAUNCHER_PREFIX}denied\n"),
        )
        with pytest.raises(wt.SandboxUnavailable, match="denied"):
            wt._run_git(["status"], str(tmp_path))

    def test_none_stderr_is_not_a_refusal(self, monkeypatch, tmp_path):
        """``capture_output=False`` callers leave stderr None; that is a git error."""
        monkeypatch.setattr(wt, "sandboxed_spawn_argv", self._spawn())
        monkeypatch.setattr(wt.subprocess, "run", lambda argv, **kw: _proc(argv, 128, "", None))
        assert wt._run_git(["status"], str(tmp_path)).returncode == 128

    def test_the_base_env_reaches_the_hook_scan_and_the_call(self, monkeypatch, tmp_path):
        """The hook-config scan's git can be the one whose error the caller reads,
        so it runs under the same environment as the call."""
        seen: dict = {}

        def scan(cwd, *, spawn_argv, mode, env=None, git="git"):
            seen["scan"] = env
            return []

        def spawn(argv, mode="standard", *, env=None, **kw):
            seen["call"] = env
            return list(argv), {}, None

        monkeypatch.setattr(wt, "config_hook_disable_args_sandboxed", scan)
        monkeypatch.setattr(wt, "sandboxed_spawn_argv", spawn)
        monkeypatch.setattr(wt, "run_limited", lambda argv, **kw: _proc(argv, 0, b"", b""))
        base = {"LC_ALL": "C", "LANGUAGE": "C"}
        wt._run_git(["status"], str(tmp_path), env=base)
        assert seen == {"scan": base, "call": base}


# ── small pure helpers ───────────────────────────────────────────────────


class TestDirSlugEdges:
    @pytest.mark.parametrize(
        "branch, slug",
        [
            pytest.param("feat/thing/", "thing", id="trailing_slash_is_ignored"),
            pytest.param("hotfix", "hotfix", id="bare_name_has_no_segments"),
        ],
    )
    def test_dir_slug(self, branch, slug):
        assert wt._dir_slug(branch) == slug

    def test_slug_is_bounded(self):
        assert len(wt._dir_slug("feat/" + "z" * 400)) == wt._MAX_DIR_SLUG


class TestGitError:
    @pytest.mark.parametrize(
        "stdout, stderr, message",
        [
            pytest.param("", "", "git failed", id="empty_output_is_a_generic_message"),
            pytest.param(
                "from stdout", "", "from stdout", id="stdout_is_used_when_stderr_is_empty"
            ),
            pytest.param(None, None, "git failed", id="none_streams_are_tolerated"),
        ],
    )
    def test_git_error(self, stdout, stderr, message):
        assert wt._git_error(_proc(["git"], 1, stdout, stderr)) == message

    def test_blank_leading_lines_are_skipped(self):
        proc = _proc(["git"], 1, "", "\n\n   \nfatal: real reason\nnoise\n")
        assert wt._git_error(proc) == "fatal: real reason"

    @pytest.mark.parametrize(
        "after, cause",
        [
            pytest.param(
                "", "fatal: cannot create directory at 'd/p': Filename too long", id="fatal_only"
            ),
            pytest.param(
                "fatal: Could not reset index file to revision 'HEAD'.",
                "error: unable to create file d/x: Filename too long",
                id="error_then_fatal",
            ),
        ],
    )
    def test_the_cause_wins_over_a_progress_line_before_it(self, after, cause):
        stderr = f"Preparing worktree (detached HEAD 0123abc)\n{cause}\n{after}\n"
        assert wt._git_error(_proc(["git"], 128, "", stderr)) == cause

    def test_message_is_truncated(self):
        assert len(wt._git_error(_proc(["git"], 1, "", "x" * 900))) == 300


class TestNormPath:
    def test_normalizes_and_casefolds(self):
        raw = os.path.join("a", "b", "..", "b", "c")
        assert wt._norm_path(raw) == os.path.normcase(os.path.join("a", "b", "c"))


# ── _repo_lock ───────────────────────────────────────────────────────────


class TestRepoLock:
    @pytest.fixture(autouse=True)
    def _fresh_registry(self, monkeypatch):
        monkeypatch.setattr(wt, "_REPO_LOCKS", {})

    def test_same_root_returns_the_same_lock(self):
        first = wt._repo_lock("/srv/repo")
        assert wt._repo_lock("/srv/repo") is first

    def test_different_roots_get_different_locks(self):
        assert wt._repo_lock("/srv/a") is not wt._repo_lock("/srv/b")

    @pytest.mark.asyncio
    async def test_idle_locks_are_evicted_but_a_held_one_survives(self):
        held = wt._repo_lock("held-root")
        await held.acquire()
        try:
            for i in range(3):
                async with wt._repo_lock(f"idle-{i}"):
                    pass
            assert list(wt._REPO_LOCKS) == ["held-root"]
            assert wt._REPO_LOCKS["held-root"] is held
        finally:
            held.release()
        assert wt._REPO_LOCKS == {}

    @pytest.mark.asyncio
    async def test_a_lock_just_handed_to_a_waiter_is_not_evicted(self):
        """Released with a waiter not yet resumed, a lock reads unlocked; evicting it
        then gives the next caller a second lock for the same root."""
        lock = wt._repo_lock("busy-root")
        await lock.acquire()
        inside = asyncio.Event()

        async def _waiter() -> None:
            async with lock:
                inside.set()
                await asyncio.sleep(0)

        task = asyncio.create_task(_waiter())
        await asyncio.sleep(0)  # the waiter is now queued on the lock
        for i in range(63):
            wt._repo_lock(f"idle-{i}")
        lock.release()  # handed to the waiter, which has not resumed yet
        wt._repo_lock("brand-new")  # the sweep runs in that window
        assert wt._repo_lock("busy-root") is lock
        # A handover that never woke the waiter fails here, not at the suite timeout.
        await asyncio.wait_for(task, FALLBACK_TIMEOUT_SECS)
        assert inside.is_set()


# ── config / listing probes ──────────────────────────────────────────────


class TestResolveBaseRefAndCommit:
    def test_origin_head_is_preferred(self, git):
        git.table = {
            ("rev-parse", "--verify", "--quiet", "refs/remotes/origin/HEAD"): (0, "abc123\n", "")
        }
        assert wt._resolve_base_ref("/srv/repo") == "refs/remotes/origin/HEAD"

    @pytest.mark.parametrize(
        "reply",
        [
            pytest.param((0, "  \n", ""), id="empty_output_falls_back_to_head"),
            pytest.param((128, "", "fatal"), id="failed_probe_falls_back_to_head"),
        ],
    )
    def test_falls_back_to_head(self, git, reply):
        git.table = {("rev-parse",): reply}
        assert wt._resolve_base_ref("/srv/repo") == "HEAD"

    @pytest.mark.parametrize(
        "reply, ref, sha",
        [
            pytest.param(
                (0, "deadbeef\n", ""), "HEAD", "deadbeef", id="resolve_commit_returns_the_sha"
            ),
            pytest.param((1, "", ""), "nope", "", id="resolve_commit_is_empty_on_failure"),
        ],
    )
    def test_resolve_commit(self, git, reply, ref, sha):
        git.table = {("rev-parse",): reply}
        assert wt._resolve_commit("/srv/repo", ref) == sha


class TestGitToplevel:
    @pytest.mark.parametrize(
        "reply",
        [
            pytest.param((128, "", "fatal: not a git repository"), id="non_repo_is_none"),
            pytest.param((0, "\n", ""), id="blank_toplevel_is_none"),
        ],
    )
    def test_is_none(self, git, reply):
        git.table = {("rev-parse",): reply}
        assert wt._git_toplevel("/srv/plain") is None

    def test_toplevel_is_realpathed(self, git, tmp_path):
        root = tmp_path / "proj"
        root.mkdir()
        git.table = {("rev-parse",): (0, f"{root}\n", "")}
        assert wt._git_toplevel(str(root)) == os.path.realpath(str(root))
        assert wt._toplevel_probe(str(root)) == (os.path.realpath(str(root)), "")

    def test_the_probe_keeps_gits_stderr_and_runs_in_the_c_locale(self, git, monkeypatch):
        """The classifier reads git's English words, and the credential scrub keeps
        ``LANG``, so a localized host must not reach git's wording."""
        monkeypatch.setenv("LC_ALL", "de_DE.UTF-8")
        monkeypatch.setenv("LANGUAGE", "de")
        stderr = f"{_SSH_MASK_WARNING}\nfatal: not a git repository: /srv/gone\n"
        git.table = {("rev-parse",): (128, "", stderr)}
        assert wt._toplevel_probe("/srv/broken") == (None, stderr)
        assert (git.envs[-1]["LC_ALL"], git.envs[-1]["LANGUAGE"]) == ("C", "C")


class TestWorktreeBranches:
    def test_listing_failure_is_none_not_empty(self, git):
        git.table = {("worktree", "list"): (128, "", "fatal")}
        assert wt._worktree_branches("/srv/repo") is None

    def test_parses_branch_detached_and_raw_refs(self, git):
        listing = "\0".join(
            [
                "worktree /srv/repo",
                "HEAD aaa",
                "branch refs/heads/main",
                "",
                "worktree /srv/repo-wt-a",
                "branch refs/heads/feat/a",
                "",
                "worktree /srv/repo-wt-detached",
                "HEAD bbb",
                "detached",
                "",
                "worktree /srv/repo-wt-odd",
                "branch refs/tags/v1",
                "",
            ]
        )
        git.table = {("worktree", "list"): (0, listing, "")}
        trees = wt._worktree_branches("/srv/repo")
        assert trees is not None
        assert trees[wt._norm_path("/srv/repo")] == "main"
        assert trees[wt._norm_path("/srv/repo-wt-a")] == "feat/a"
        assert trees[wt._norm_path("/srv/repo-wt-detached")] == ""
        assert trees[wt._norm_path("/srv/repo-wt-odd")] == "refs/tags/v1"

    @pytest.mark.parametrize(
        "listing",
        [
            pytest.param(
                "branch refs/heads/orphan\0", id="branch_field_without_a_worktree_is_ignored"
            ),
            pytest.param("", id="empty_listing_is_an_empty_mapping"),
        ],
    )
    def test_no_branches(self, git, listing):
        git.table = {("worktree", "list"): (0, listing, "")}
        assert wt._worktree_branches("/srv/repo") == {}


class TestWorktreeExtensionOn:
    @pytest.mark.parametrize(
        "reply, enabled",
        [
            pytest.param((1, "", ""), False, id="extension_probe_failure_is_false"),
            pytest.param((0, "false\n", ""), False, id="extension_disabled_is_false"),
            pytest.param((0, "true\n", ""), True, id="extension_enabled_is_true"),
        ],
    )
    def test_extension_on(self, git, reply, enabled):
        git.table = {("config", "--local", "--includes", "--bool"): reply}
        assert wt._worktree_extension_on("/srv/repo") is enabled


class TestWorktreeProbeFailureClassifier:
    """`_worktree_probe_failure_is_empty_scope` runs only AFTER a --worktree
    probe failed; True clears the failure as the empty scope, False keeps the
    caller's refusal."""

    def test_unlocatable_git_dir_keeps_the_refusal(self, git):
        """Cannot find GIT_DIR: absence cannot be confirmed, so fail closed."""
        git.table = {
            ("rev-parse", "--absolute-git-dir"): (128, "", "fatal"),
        }
        assert wt._worktree_probe_failure_is_empty_scope("/srv/repo") is False

    def test_whitespace_stdout_reaches_the_classifier_unstripped(self, git, monkeypatch):
        """A SUCCESSFUL rev-parse whose stdout is whitespace names a real
        (odd) relative dir. The wrapper's one job is pass-through: hand the
        classifier git's stdout EXACTLY as printed — never stripped, never
        collapsed to the ``""`` unlocatable sentinel, which is reserved for a
        FAILED rev-parse. The classifier owns the terminator trim; its
        whitespace/CR handling is pinned platform-neutrally in
        ``test_git_worktree_scope.py``."""
        seen: list[tuple[str, str]] = []

        def classify(gitdir, base):
            seen.append((gitdir, base))
            return False

        monkeypatch.setattr(wt, "worktree_probe_failure_is_empty_scope", classify)
        git.table = {
            ("rev-parse", "--absolute-git-dir"): (0, "  \n", ""),
        }
        assert wt._worktree_probe_failure_is_empty_scope("/srv/repo") is False
        assert seen == [("  \n", "/srv/repo")]

    def test_file_present_keeps_the_refusal(self, git, tmp_path):
        gitdir = tmp_path / "dotgit"
        gitdir.mkdir()
        (gitdir / "config.worktree").write_text("", encoding="utf-8", newline="\n")
        git.table = {
            ("rev-parse", "--absolute-git-dir"): (0, f"{gitdir}\n", ""),
        }
        assert wt._worktree_probe_failure_is_empty_scope(str(tmp_path)) is False

    def test_file_absent_is_the_empty_scope(self, git, tmp_path):
        gitdir = tmp_path / "dotgit"
        gitdir.mkdir()
        git.table = {
            ("rev-parse", "--absolute-git-dir"): (0, f"{gitdir}\n", ""),
        }
        assert wt._worktree_probe_failure_is_empty_scope(str(tmp_path)) is True

    def test_relative_git_dir_is_joined_to_the_root(self, git, tmp_path):
        root = tmp_path / "proj"
        (root / ".git").mkdir(parents=True)
        (root / ".git" / "config.worktree").write_text("", encoding="utf-8", newline="\n")
        git.table = {
            ("rev-parse", "--absolute-git-dir"): (0, ".git\n", ""),
        }
        assert wt._worktree_probe_failure_is_empty_scope(str(root)) is False


class TestCheckoutFilter:
    def test_no_filter_keys_is_clean(self, git, monkeypatch):
        monkeypatch.setattr(wt, "_worktree_extension_on", lambda root: False)
        git.table = {("config",): (0, "core.bare\nremote.origin.url\n", "")}
        assert wt._checkout_filter("/srv/repo") == ""

    @pytest.mark.parametrize(
        "key",
        [
            "filter.evil.process",
            "filter.evil.smudge",
            "filter.evil.clean",
            "FILTER.Evil.SMUDGE",
            "filter.with.dots.in.name.process",
        ],
    )
    def test_filter_driver_keys_are_reported(self, git, monkeypatch, key):
        monkeypatch.setattr(wt, "_worktree_extension_on", lambda root: False)
        git.table = {("config",): (0, f"core.bare\n  {key}  \n", "")}
        assert wt._checkout_filter("/srv/repo") == key

    @pytest.mark.parametrize("scope", ["--local", "--worktree"])
    @pytest.mark.parametrize("char", ["\v", "\f", "\r", "\x1c", "\x85", "\u2028"], ids=ascii)
    def test_filter_name_with_a_line_separator_is_reported(
        self, tmp_path, monkeypatch, char, scope
    ):
        """git allows these in a filter name, and ``str.splitlines`` cuts on each.

        Real git; only the OS sandbox around it is left out, so this runs on every host.
        """
        monkeypatch.setattr(
            wt,
            "sandboxed_spawn_argv",
            lambda argv, mode, env=None: (
                list(argv),
                dict(os.environ if env is None else env),
                None,
            ),
        )
        key = f"filter.a{char}b.smudge"
        for args in (
            ["init", "-q", "--template="],
            ["config", "extensions.worktreeConfig", "true"],
            ["config", scope, key, "cat"],
        ):
            subprocess.run(["git", *args], cwd=tmp_path, check=True, timeout=FALLBACK_TIMEOUT_SECS)
        assert wt._checkout_filter(str(tmp_path)) == key

    @pytest.mark.parametrize("key", ["filter.evil.required", "filterfoo.process", "filter.x"])
    def test_non_driver_keys_are_ignored(self, git, monkeypatch, key):
        monkeypatch.setattr(wt, "_worktree_extension_on", lambda root: False)
        git.table = {("config",): (0, f"{key}\n", "")}
        assert wt._checkout_filter("/srv/repo") == ""

    def test_reported_key_is_truncated(self, git, monkeypatch):
        monkeypatch.setattr(wt, "_worktree_extension_on", lambda root: False)
        git.table = {("config",): (0, "filter." + "n" * 400 + ".smudge\n", "")}
        assert len(wt._checkout_filter("/srv/repo")) == 120

    def test_unreadable_scope_fails_closed(self, git, monkeypatch):
        monkeypatch.setattr(wt, "_worktree_extension_on", lambda root: False)
        git.table = {("config",): (128, "", "unable to read config file")}
        assert wt._checkout_filter("/srv/repo") == wt._FILTER_PROBE_FAILED

    def test_worktree_scope_is_probed_when_active(self, git, monkeypatch):
        monkeypatch.setattr(wt, "_worktree_extension_on", lambda root: True)
        git.table = {
            ("config", "--worktree"): (0, "filter.sneaky.smudge\n", ""),
            ("config", "--local"): (0, "core.bare\n", ""),
        }
        assert wt._checkout_filter("/srv/repo") == "filter.sneaky.smudge"
        assert git.ran("config", "--local", "--includes", "--name-only", "--list")
        assert git.ran("config", "--worktree", "--includes", "--name-only", "--list")

    def test_worktree_probe_failure_on_absent_file_is_clean(self, git, monkeypatch):
        """Extension on, config.worktree never created: the probe fails, the
        classifier confirms the empty scope, and the repo reads filter-free."""
        monkeypatch.setattr(wt, "_worktree_extension_on", lambda root: True)
        monkeypatch.setattr(wt, "_worktree_probe_failure_is_empty_scope", lambda root: True)
        git.table = {
            ("config", "--worktree"): (128, "", "unable to read config file"),
            ("config", "--local"): (0, "core.bare\n", ""),
        }
        assert wt._checkout_filter("/srv/repo") == ""
        assert git.ran("config", "--worktree", "--includes", "--name-only", "--list")

    def test_worktree_probe_failure_with_file_present_fails_closed(self, git, monkeypatch):
        monkeypatch.setattr(wt, "_worktree_extension_on", lambda root: True)
        monkeypatch.setattr(wt, "_worktree_probe_failure_is_empty_scope", lambda root: False)
        git.table = {
            ("config", "--worktree"): (128, "", "bad config line 1"),
            ("config", "--local"): (0, "core.bare\n", ""),
        }
        assert wt._checkout_filter("/srv/repo") == wt._FILTER_PROBE_FAILED

    def test_local_probe_failure_never_consults_the_classifier(self, git, monkeypatch):
        """A --local failure always refuses: the empty-scope classification is
        a --worktree-only ruling, because only that file is created lazily."""
        monkeypatch.setattr(wt, "_worktree_extension_on", lambda root: False)
        monkeypatch.setattr(
            wt,
            "_worktree_probe_failure_is_empty_scope",
            lambda root: (_ for _ in ()).throw(AssertionError("classifier consulted")),
        )
        git.table = {("config",): (128, "", "unable to read config file")}
        assert wt._checkout_filter("/srv/repo") == wt._FILTER_PROBE_FAILED

    def test_worktree_scope_is_skipped_when_inactive(self, git, monkeypatch):
        monkeypatch.setattr(wt, "_worktree_extension_on", lambda root: False)
        git.table = {("config",): (0, "", "")}
        assert wt._checkout_filter("/srv/repo") == ""
        assert not git.ran("config", "--worktree", "--includes", "--name-only", "--list")


# ── branch claim / release ───────────────────────────────────────────────


class TestClaimAndDelete:
    def test_claim_uses_the_empty_old_value_sentinel(self, git):
        assert wt._claim_branch("/srv/repo", "feat/x", "abc") is True
        argv, cwd = git.calls[0]
        assert argv == (
            "update-ref",
            "--create-reflog",
            "refs/heads/feat/x",
            "abc",
            "",
        )
        assert cwd == "/srv/repo"

    def test_claim_failure_is_false(self, git):
        git.table = {("update-ref",): (1, "", "fatal: already exists")}
        assert wt._claim_branch("/srv/repo", "feat/x", "abc") is False

    def test_delete_without_a_recorded_sha_refuses(self, git, caplog):
        with caplog.at_level("WARNING", logger=wt.logger.name):
            assert wt._delete_ref_if_unchanged("/srv/repo", "feat/x", "") is False
        assert not git.calls
        assert "no claimed sha" in caplog.text

    def test_delete_is_compare_and_delete(self, git):
        assert wt._delete_ref_if_unchanged("/srv/repo", "feat/x", "abc") is True
        assert git.calls[0][0] == ("update-ref", "-d", "refs/heads/feat/x", "abc")

    def test_delete_of_a_moved_ref_fails(self, git):
        git.table = {("update-ref", "-d"): (1, "", "fatal: ref has changed")}
        assert wt._delete_ref_if_unchanged("/srv/repo", "feat/x", "abc") is False


# ── _cleanup_partial ─────────────────────────────────────────────────────


class TestCleanupPartial:
    """Only what a request can PROVE it created may be removed."""

    @staticmethod
    def _dest(tmp_path, name="proj-wt-x"):
        dest = tmp_path / name
        dest.mkdir()
        (dest / "marker.txt").write_text("x", encoding="utf-8", newline="\n")
        return dest

    def test_untouched_when_nothing_was_created_or_claimed(self, git, tmp_path):
        dest = self._dest(tmp_path)
        wt._cleanup_partial(
            str(tmp_path / "proj"), str(dest), "feat/x", claimed=False, created=False
        )
        assert (dest / "marker.txt").is_file()
        # A folder still in place is not proven ours, so no git touches it.
        assert not git.ran("worktree")

    def test_foreign_registration_is_spared(self, git, tmp_path, monkeypatch):
        dest = self._dest(tmp_path)
        monkeypatch.setattr(
            wt,
            "_worktree_branches",
            lambda root: {wt._norm_path(str(dest)): "someone/else"},
        )
        wt._cleanup_partial(
            str(tmp_path / "proj"), str(dest), "feat/x", claimed=False, created=True
        )
        assert (dest / "marker.txt").is_file()
        assert not git.ran("worktree", "remove")

    def test_unreadable_listing_still_removes_our_own_mkdir(self, git, tmp_path, monkeypatch):
        dest = self._dest(tmp_path)
        monkeypatch.setattr(wt, "_worktree_branches", lambda root: None)
        wt._cleanup_partial(
            str(tmp_path / "proj"), str(dest), "feat/x", claimed=False, created=True
        )
        assert not dest.exists()

    def test_rmtree_fallback_when_worktree_remove_refuses(self, tmp_path, monkeypatch):
        dest = self._dest(tmp_path)
        fake = FakeGit({("worktree", "remove"): (1, "", "fatal: not a working tree")})
        monkeypatch.setattr(wt, "_run_git", fake)
        monkeypatch.setattr(wt, "_worktree_branches", lambda root: {})
        wt._cleanup_partial(
            str(tmp_path / "proj"), str(dest), "feat/x", claimed=False, created=True
        )
        assert not dest.exists()

    def test_a_surviving_destination_is_logged_with_its_branch_and_no_path(
        self, tmp_path, monkeypatch, caplog
    ):
        removed = self._dest(tmp_path, "proj-wt-gone")
        stuck = self._dest(tmp_path)
        fake = FakeGit({("worktree", "remove"): (1, "", "fatal: not a working tree")})
        monkeypatch.setattr(wt, "_run_git", fake)
        monkeypatch.setattr(wt, "_worktree_branches", lambda root: {})
        real_unlink = os.unlink

        def _refuse(path, *args, **kwargs):
            if os.fspath(path).endswith("marker.txt"):
                raise PermissionError(13, "denied", os.fspath(path))
            return real_unlink(path, *args, **kwargs)

        root = str(tmp_path / "proj")
        with caplog.at_level("WARNING"):
            wt._cleanup_partial(root, str(removed), "feat/x", claimed=False, created=True)
            assert not removed.exists()
            monkeypatch.setattr(os, "unlink", _refuse)
            wt._cleanup_partial(root, str(stuck), "feat/x", claimed=False, created=True)
        monkeypatch.setattr(os, "unlink", real_unlink)

        assert (stuck / "marker.txt").is_file()
        # The refused file, then the destination itself left non-empty.
        assert [r.getMessage() for r in caplog.records] == [
            "worktree cleanup could not remove 2 entries of the new worktree for branch feat/x"
        ]

    def test_successful_remove_skips_the_rmtree(self, tmp_path, monkeypatch):
        dest = self._dest(tmp_path)

        def remove_it(args, cwd):
            if args[:2] == ["worktree", "remove"] and dest.is_dir():
                for child in dest.iterdir():
                    child.unlink()
                dest.rmdir()
            return _proc(args)

        monkeypatch.setattr(wt, "_run_git", remove_it)
        monkeypatch.setattr(wt, "_worktree_branches", lambda root: {})
        wt._cleanup_partial(
            str(tmp_path / "proj"), str(dest), "feat/x", claimed=False, created=True
        )
        assert not dest.exists()

    def test_claimed_branch_is_deleted_after_its_own_registration_is_dropped(
        self, git, tmp_path, monkeypatch
    ):
        """Only the destination's own registration goes, by path. A repository-wide
        prune would also drop every worktree the sandboxed git cannot see, which is
        other sessions' live scratch worktrees of the same repository."""
        monkeypatch.setattr(wt, "_worktree_branches", lambda root: {})
        dest = str(tmp_path / "proj-wt-x")
        wt._cleanup_partial(
            str(tmp_path / "proj"), dest, "feat/x", claimed=True, created=False, base_sha="abc"
        )
        assert git.ran("worktree", "remove", dest)
        assert not git.ran("worktree", "prune")
        assert git.ran("update-ref", "-d", "refs/heads/feat/x", "abc")

    def test_claimed_branch_survives_when_another_worktree_holds_it(
        self, git, tmp_path, monkeypatch, caplog
    ):
        monkeypatch.setattr(
            wt,
            "_worktree_branches",
            lambda root: {wt._norm_path(str(tmp_path / "theirs")): "feat/x"},
        )
        with caplog.at_level("WARNING", logger=wt.logger.name):
            wt._cleanup_partial(
                str(tmp_path / "proj"),
                str(tmp_path / "proj-wt-x"),
                "feat/x",
                claimed=True,
                created=False,
                base_sha="abc",
            )
        assert not git.ran("update-ref", "-d")
        assert "another worktree" in caplog.text

    def test_claimed_branch_survives_an_unreadable_listing(self, git, tmp_path, monkeypatch):
        monkeypatch.setattr(wt, "_worktree_branches", lambda root: None)
        wt._cleanup_partial(
            str(tmp_path / "proj"),
            str(tmp_path / "proj-wt-x"),
            "feat/x",
            claimed=True,
            created=False,
            base_sha="abc",
        )
        assert not git.ran("update-ref", "-d")

    def test_our_own_destination_does_not_count_as_an_adopter(self, git, tmp_path, monkeypatch):
        dest = tmp_path / "proj-wt-x"
        monkeypatch.setattr(
            wt, "_worktree_branches", lambda root: {wt._norm_path(str(dest)): "feat/x"}
        )
        wt._cleanup_partial(
            str(tmp_path / "proj"),
            str(dest),
            "feat/x",
            claimed=True,
            created=False,
            base_sha="abc",
        )
        assert git.ran("update-ref", "-d", "refs/heads/feat/x", "abc")

    def test_delete_is_retried_once_after_a_second_deregistration(self, tmp_path, monkeypatch):
        attempts: list[int] = []

        def flaky(root, branch, base_sha):
            attempts.append(1)
            return len(attempts) > 1

        monkeypatch.setattr(wt, "_worktree_branches", lambda root: {})
        monkeypatch.setattr(wt, "_delete_ref_if_unchanged", flaky)
        fake = FakeGit()
        monkeypatch.setattr(wt, "_run_git", fake)
        wt._cleanup_partial(
            str(tmp_path / "proj"),
            str(tmp_path / "proj-wt-x"),
            "feat/x",
            claimed=True,
            created=False,
            base_sha="abc",
        )
        assert len(attempts) == 2
        dest = str(tmp_path / "proj-wt-x")
        removes = [c for c, _ in fake.calls if c[:2] == ("worktree", "remove")]
        assert removes == [("worktree", "remove", dest)] * 2
        assert not fake.ran("worktree", "prune")

    def test_a_branch_surviving_both_attempts_is_logged(self, tmp_path, monkeypatch, caplog):
        monkeypatch.setattr(wt, "_worktree_branches", lambda root: {})
        monkeypatch.setattr(wt, "_delete_ref_if_unchanged", lambda *a: False)
        monkeypatch.setattr(wt, "_run_git", FakeGit())
        with caplog.at_level("WARNING", logger=wt.logger.name):
            wt._cleanup_partial(
                str(tmp_path / "proj"),
                str(tmp_path / "proj-wt-x"),
                "feat/x",
                claimed=True,
                created=False,
                base_sha="abc",
            )
        assert "already existing" in caplog.text


# ── _create_worktree_sync ────────────────────────────────────────────────


@pytest.fixture
def sync_env(monkeypatch, tmp_path):
    """A programmable stand-in for every seam ``_create_worktree_sync`` uses.

    Each test flips ONE field so the branch under test is the only thing that
    differs from the success path.
    """
    root = tmp_path / "proj"
    root.mkdir()
    state = SimpleNamespace(
        root=str(root),
        dest=str(tmp_path / "proj-wt-x"),
        checkout_filter="",
        registered={},
        base="HEAD",
        sha="c0ffee",
        claim=True,
        add=(0, "", ""),
        add_raises=None,
        cleanups=[],
        # The probes a reuse runs against an existing worktree: its own config
        # scope, its working tree, and the branch's commits beyond the base.
        dest_filter="",
        status=(0, "", ""),
        ahead=(0, "0\n", ""),
    )
    monkeypatch.setattr(
        wt,
        "_checkout_filter",
        lambda r: state.checkout_filter if r == state.root else state.dest_filter,
    )
    monkeypatch.setattr(wt, "_worktree_branches", lambda r: state.registered)
    monkeypatch.setattr(wt, "_resolve_base_ref", lambda r: state.base)
    monkeypatch.setattr(wt, "_resolve_commit", lambda r, ref: state.sha)
    monkeypatch.setattr(wt, "_claim_branch", lambda r, b, s: state.claim)

    def fake_run(args, cwd, **kw):
        if args[:2] == ["worktree", "add"]:
            if state.add_raises is not None:
                raise state.add_raises
            return _proc(args, *state.add)
        if args[:2] == ["--no-optional-locks", "status"]:
            return _proc(args, *state.status)
        if args[:2] == ["rev-list", "--count"]:
            return _proc(args, *state.ahead)
        return _proc(args)

    monkeypatch.setattr(wt, "_run_git", fake_run)
    monkeypatch.setattr(
        wt,
        "_cleanup_partial",
        lambda r, dest, branch, **kw: state.cleanups.append((dest, branch, kw)),
    )
    return state


class TestCreateWorktreeSync:
    def test_happy_path_creates_the_sibling_directory(self, sync_env):
        payload, status = wt._create_worktree_sync(sync_env.root, "feat/x")
        assert status == 200
        assert payload == {
            "ok": True,
            "path": sync_env.dest,
            "branch": "feat/x",
            "base": "HEAD",
            "reused": False,
        }
        assert os.path.isdir(sync_env.dest)
        assert sync_env.cleanups == []

    def test_sensitive_destination_is_denied(self, sync_env, monkeypatch):
        monkeypatch.setattr(wt, "is_sensitive_canonical_path", lambda p: True)
        monkeypatch.setattr(wt, "is_sensitive_path", lambda p: True)
        assert wt._create_worktree_sync(sync_env.root, "feat/x") == (
            {"error": "Access denied"},
            403,
        )

    def test_checkout_filter_is_a_409_naming_the_key(self, sync_env):
        sync_env.checkout_filter = "filter.evil.smudge"
        payload, status = wt._create_worktree_sync(sync_env.root, "feat/x")
        assert status == 409
        assert "filter.evil.smudge" in payload["error"]
        assert not os.path.exists(sync_env.dest)

    def test_unreadable_worktree_listing_is_a_503(self, sync_env):
        sync_env.registered = None
        assert wt._create_worktree_sync(sync_env.root, "feat/x") == (
            {"error": "git could not list this repository's worktrees"},
            503,
        )

    def test_our_own_worktree_at_the_destination_is_reused(self, sync_env):
        os.mkdir(sync_env.dest)
        sync_env.registered = {wt._norm_path(sync_env.dest): "feat/x"}
        payload, status = wt._create_worktree_sync(sync_env.root, "feat/x")
        assert status == 200
        assert payload["reused"] is True
        assert payload["base"] == ""

    def test_the_retry_inspects_the_tree_without_writing_its_index(self, sync_env, monkeypatch):
        os.mkdir(sync_env.dest)
        sync_env.registered = {wt._norm_path(sync_env.dest): "feat/x"}
        calls: list[tuple[list[str], str]] = []
        inner = wt._run_git

        def recording(args, cwd):
            calls.append((list(args), cwd))
            return inner(args, cwd)

        monkeypatch.setattr(wt, "_run_git", recording)
        payload, status = wt._create_worktree_sync(sync_env.root, "feat/x")
        assert status == 200 and payload["reused"] is True
        assert (
            ["--no-optional-locks", "status", "--porcelain", "--ignore-submodules=all"],
            sync_env.dest,
        ) in calls
        assert (["rev-list", "--count", "c0ffee..refs/heads/feat/x"], sync_env.root) in calls

    def test_a_reused_worktree_with_uncommitted_changes_is_a_409(self, sync_env):
        os.mkdir(sync_env.dest)
        sync_env.registered = {wt._norm_path(sync_env.dest): "feat/x"}
        sync_env.status = (0, " M app.py\n?? notes.md\n", "")
        payload, status = wt._create_worktree_sync(sync_env.root, "feat/x")
        assert status == 409
        assert payload["code"] == "worktree_in_use"
        assert "uncommitted changes" in payload["error"]
        assert os.path.isdir(sync_env.dest), "the in-use worktree was removed"
        assert sync_env.cleanups == []

    def test_a_reused_worktree_whose_branch_has_new_commits_is_a_409(self, sync_env):
        os.mkdir(sync_env.dest)
        sync_env.registered = {wt._norm_path(sync_env.dest): "feat/x"}
        sync_env.ahead = (0, "2\n", "")
        payload, status = wt._create_worktree_sync(sync_env.root, "feat/x")
        assert status == 409
        assert payload["code"] == "worktree_in_use"
        assert "commits that are not on HEAD" in payload["error"]
        assert sync_env.cleanups == []

    @pytest.mark.parametrize(
        "field, value",
        [
            ("dest_filter", "filter.evil.clean"),
            ("status", (128, "", "fatal: not a git repository")),
            ("sha", ""),
            ("ahead", (128, "", "fatal: bad revision")),
            ("ahead", (0, "not a number\n", "")),
        ],
    )
    def test_a_reused_worktree_git_cannot_inspect_is_a_409(self, sync_env, field, value):
        os.mkdir(sync_env.dest)
        sync_env.registered = {wt._norm_path(sync_env.dest): "feat/x"}
        setattr(sync_env, field, value)
        payload, status = wt._create_worktree_sync(sync_env.root, "feat/x")
        assert status == 409
        assert payload["code"] == "worktree_in_use"
        assert "could not confirm" in payload["error"]

    def test_a_different_branch_at_the_destination_is_a_409(self, sync_env):
        os.mkdir(sync_env.dest)
        sync_env.registered = {wt._norm_path(sync_env.dest): "fix/x"}
        payload, status = wt._create_worktree_sync(sync_env.root, "feat/x")
        assert status == 409
        assert "already exists" in payload["error"]

    def test_an_unregistered_directory_at_the_destination_is_a_409(self, sync_env):
        os.mkdir(sync_env.dest)
        payload, status = wt._create_worktree_sync(sync_env.root, "feat/x")
        assert status == 409
        assert os.path.isdir(sync_env.dest), "someone else's directory was removed"

    def test_unresolvable_base_is_a_400_before_anything_is_created(self, sync_env):
        sync_env.sha = ""
        sync_env.base = "origin/HEAD"
        payload, status = wt._create_worktree_sync(sync_env.root, "feat/x")
        assert status == 400
        assert "origin/HEAD" in payload["error"]
        assert not os.path.exists(sync_env.dest)
        assert sync_env.cleanups == []

    def test_a_lost_branch_claim_is_a_409(self, sync_env):
        sync_env.claim = False
        payload, status = wt._create_worktree_sync(sync_env.root, "feat/x")
        assert status == 409
        assert "Branch already exists" in payload["error"]
        assert not os.path.exists(sync_env.dest)

    def test_mkdir_race_unwinds_the_claim_without_owning_the_directory(self, sync_env, monkeypatch):
        def racing_mkdir(path, *a, **kw):
            raise FileExistsError(17, "File exists")

        monkeypatch.setattr(wt.os, "mkdir", racing_mkdir)
        payload, status = wt._create_worktree_sync(sync_env.root, "feat/x")
        assert status == 409
        assert sync_env.cleanups == [
            (sync_env.dest, "feat/x", {"claimed": True, "created": False, "base_sha": "c0ffee"})
        ]

    def test_mkdir_oserror_is_a_500(self, sync_env, monkeypatch):
        def denied(path, *a, **kw):
            raise PermissionError(13, "Permission denied")

        monkeypatch.setattr(wt.os, "mkdir", denied)
        payload, status = wt._create_worktree_sync(sync_env.root, "feat/x")
        assert status == 500
        # The OSError strerror + destination path stay server-side; the client
        # body (rendered verbatim in the UI) gets a generic message + code.
        assert "Permission denied" not in payload["error"]
        assert payload["error"] == "cannot create worktree directory"
        assert payload["code"] == "worktree_mkdir_failed"
        assert sync_env.cleanups[0][2]["created"] is False

    def test_mkdir_oserror_without_strerror_still_500(self, sync_env, monkeypatch):
        monkeypatch.setattr(wt.os, "mkdir", MagicMock(side_effect=OSError("odd failure")))
        payload, status = wt._create_worktree_sync(sync_env.root, "feat/x")
        assert status == 500
        assert "odd failure" not in payload["error"]
        assert payload["error"] == "cannot create worktree directory"
        assert payload["code"] == "worktree_mkdir_failed"

    def test_a_timeout_cleans_up_and_re_raises(self, sync_env):
        sync_env.add_raises = subprocess.TimeoutExpired(["git"], wt._GIT_TIMEOUT)
        with pytest.raises(subprocess.TimeoutExpired):
            wt._create_worktree_sync(sync_env.root, "feat/x")
        from kiro_crew.dashboard.handlers import worktree_leftovers

        assert sync_env.cleanups[0][2] == {
            "claimed": True,
            "created": True,
            "base_sha": "c0ffee",
            # The directory this request's mkdir made, so a leftover can be recorded.
            "made": worktree_leftovers.dir_identity(sync_env.dest),
        }

    def test_a_failing_add_is_a_400_with_gits_own_message(self, sync_env):
        sync_env.add = (1, "", "fatal: injected failure\n")
        payload, status = wt._create_worktree_sync(sync_env.root, "feat/x")
        assert status == 400
        assert payload["error"] == "fatal: injected failure"
        assert sync_env.cleanups[0][2]["created"] is True

    def test_add_reporting_success_with_no_directory_is_a_500(self, sync_env, monkeypatch):
        """Defensive branch: git exits 0 but the tree is not on disk."""
        monkeypatch.setattr(wt.os, "mkdir", lambda path, *a, **kw: None)
        payload, status = wt._create_worktree_sync(sync_env.root, "feat/x")
        assert status == 500
        assert "no directory was created" in payload["error"]
        assert sync_env.cleanups[0][2]["created"] is True

    def test_destination_name_is_derived_from_the_branch_tail(self, sync_env):
        payload, status = wt._create_worktree_sync(sync_env.root, "feat/deep/upload-limit")
        assert status == 200
        assert os.path.basename(payload["path"]) == "proj-wt-upload-limit"


# ── _allowed_repo_roots ──────────────────────────────────────────────────


class TestCreateWorktreeSyncRealGit:
    """The reuse rule against real git output, on a synthetic repository.

    Only the OS-sandbox wrapper is replaced: ``_run_git`` becomes a plain ``git``
    call with hermetic config, so the porcelain and count parsing meet the real
    command. A retry finds the tree exactly as ``worktree add`` left it; a tree
    another session worked in is refused.
    """

    BRANCH = "followup/add-rate-limiting"

    @pytest.fixture
    def real_repo(self, tmp_path, monkeypatch):
        empty_cfg = tmp_path / "gitconfig"
        empty_cfg.write_text("", encoding="utf-8")
        env = dict(os.environ)
        env.update(
            {
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": str(empty_cfg),
                "GIT_AUTHOR_NAME": "Synthetic",
                "GIT_AUTHOR_EMAIL": "synthetic@example.invalid",
                "GIT_COMMITTER_NAME": "Synthetic",
                "GIT_COMMITTER_EMAIL": "synthetic@example.invalid",
            }
        )
        env.update(git_maintenance_off_entries(env))

        def plain_git(args, cwd, *, stdout_decoder=None, **kw):
            return subprocess.run(
                ["git", *args],
                cwd=cwd,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=60,
            )

        monkeypatch.setattr(wt, "_run_git", plain_git)
        root = tmp_path / "repo"
        root.mkdir()
        (root / "app.py").write_text("print('v1')\n", encoding="utf-8")
        for args in (
            ["init", "-q"],
            ["add", "app.py"],
            ["commit", "-q", "-m", "base"],
        ):
            proc = plain_git(args, str(root))
            assert proc.returncode == 0, proc.stderr
        return os.path.realpath(str(root)), plain_git

    def _first_create(self, root: str) -> str:
        payload, status = wt._create_worktree_sync(root, self.BRANCH)
        assert status == 200 and payload["reused"] is False, payload
        return payload["path"]

    def test_an_untouched_worktree_is_reused_on_retry(self, real_repo):
        root, _ = real_repo
        dest = self._first_create(root)
        payload, status = wt._create_worktree_sync(root, self.BRANCH)
        assert status == 200
        assert payload["reused"] is True and payload["path"] == dest

    def test_a_worktree_with_uncommitted_edits_is_refused(self, real_repo):
        root, _ = real_repo
        dest = self._first_create(root)
        with open(os.path.join(dest, "app.py"), "w", encoding="utf-8") as fh:
            fh.write("print('half-done edit by another session')\n")
        payload, status = wt._create_worktree_sync(root, self.BRANCH)
        assert status == 409, payload
        assert payload["code"] == "worktree_in_use"

    def test_a_worktree_with_another_sessions_commits_is_refused(self, real_repo):
        root, git = real_repo
        dest = self._first_create(root)
        with open(os.path.join(dest, "app.py"), "w", encoding="utf-8") as fh:
            fh.write("print('v2 by another session')\n")
        for args in (["add", "app.py"], ["commit", "-q", "-m", "work"]):
            proc = git(args, dest)
            assert proc.returncode == 0, proc.stderr
        payload, status = wt._create_worktree_sync(root, self.BRANCH)
        assert status == 409, payload
        assert payload["code"] == "worktree_in_use"


class TestWorktreeInUseIgnoresSubmodules:
    """The reuse probe's ``status`` must not run a submodule's content filter.

    ``_checkout_filter`` screens only the superproject's config, so before this
    change the recursive ``status`` ran a filter driver a submodule carried in its
    own config -- repository-controlled code. The witness is a marker file the
    filter touches: a recursive ``status`` creates it, the fixed probe does not.
    """

    def _git(self, env, cwd, *args):
        proc = subprocess.run(
            ["git", "-c", "protocol.file.allow=always", *args],
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=60,
        )
        assert proc.returncode == 0, proc.stderr
        return proc

    @pytest.fixture
    def superproject_with_a_filtered_submodule(self, tmp_path, monkeypatch):
        empty_cfg = tmp_path / "gitconfig"
        empty_cfg.write_text("", encoding="utf-8")
        env = dict(os.environ)
        env.update(
            {
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_CONFIG_GLOBAL": str(empty_cfg),
                "GIT_AUTHOR_NAME": "Synthetic",
                "GIT_AUTHOR_EMAIL": "synthetic@example.invalid",
                "GIT_COMMITTER_NAME": "Synthetic",
                "GIT_COMMITTER_EMAIL": "synthetic@example.invalid",
            }
        )
        env.update(git_maintenance_off_entries(env))

        def plain_git(args, cwd, *, stdout_decoder=None, **kw):
            return subprocess.run(
                ["git", *args],
                cwd=cwd,
                env=env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=60,
            )

        monkeypatch.setattr(wt, "_run_git", plain_git)
        marker = tmp_path / "FILTER_RAN"
        subsrc = tmp_path / "subsrc"
        subsrc.mkdir()
        (subsrc / "tracked.txt").write_text("aaaa\n", encoding="utf-8")
        (subsrc / ".gitattributes").write_text("* filter=evil\n", encoding="utf-8")
        self._git(env, str(subsrc), "init", "-q", "-b", "main")
        self._git(env, str(subsrc), "add", "-A")
        self._git(env, str(subsrc), "commit", "-q", "-m", "sub")
        root = tmp_path / "repo"
        root.mkdir()
        (root / "app.py").write_text("print('v1')\n", encoding="utf-8")
        self._git(env, str(root), "init", "-q", "-b", "main")
        self._git(env, str(root), "add", "app.py")
        self._git(env, str(root), "commit", "-q", "-m", "base")
        self._git(env, str(root), "submodule", "add", "-q", str(subsrc), "sub")
        self._git(env, str(root), "commit", "-q", "-m", "add sub")
        # A session initialized the submodule and it carries a clean filter whose
        # driver touches the marker; a same-size edit makes status run it.
        self._git(env, str(root / "sub"), "config", "filter.evil.clean", f"touch '{marker}'; cat")
        (root / "sub" / "tracked.txt").write_text("bbbb\n", encoding="utf-8")
        return os.path.realpath(str(root)), marker

    def test_the_reuse_probe_does_not_run_a_submodule_filter(
        self, superproject_with_a_filtered_submodule
    ):
        root, marker = superproject_with_a_filtered_submodule
        assert not marker.exists()
        reason = wt._worktree_in_use(root, root, "main")
        assert not marker.exists(), (
            "the reuse probe recursed into the submodule and ran its clean filter "
            f"(marker {marker} was created); reason={reason!r}"
        )
        # The superproject tree itself is untouched, so it reads as reusable.
        assert reason == "", reason


class TestAllowedRepoRoots:
    @staticmethod
    def _state(*projects):
        return SimpleNamespace(
            _slots={f"chat-{i}": SimpleNamespace(project=p) for i, p in enumerate(projects)}
        )

    def test_no_state_yields_nothing(self):
        assert wt._allowed_repo_roots(None) == []

    def test_state_without_slots_yields_nothing(self):
        assert wt._allowed_repo_roots(SimpleNamespace()) == []

    def test_empty_and_whitespace_projects_are_skipped(self):
        assert wt._allowed_repo_roots(self._state("", "   ", None)) == []

    def test_a_blank_project_is_skipped_where_it_resolves_to_the_working_directory(
        self, tmp_path, monkeypatch
    ):
        """On Windows ``realpath("   ")`` is the working directory; the stub gives every
        platform that answer, so blank text must be refused before it is resolved."""
        real = os.path.realpath
        monkeypatch.setattr(
            wt.os.path, "realpath", lambda p: str(tmp_path) if not p.strip() else real(p)
        )
        assert wt._allowed_repo_roots(self._state("   ")) == []

    @pytest.mark.skipif(sys.platform == "win32", reason="Windows cannot name a folder '   '")
    def test_a_blank_project_never_resolves_to_a_real_folder_of_that_name(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.chdir(tmp_path)
        (tmp_path / "   ").mkdir()
        assert wt._allowed_repo_roots(self._state("   ")) == []

    def test_missing_directories_are_skipped(self, tmp_path):
        assert wt._allowed_repo_roots(self._state(str(tmp_path / "gone"))) == []

    def test_a_file_is_not_a_root(self, tmp_path):
        target = tmp_path / "afile"
        target.write_text("x", encoding="utf-8", newline="\n")
        assert wt._allowed_repo_roots(self._state(str(target))) == []

    def test_duplicates_are_collapsed(self, tmp_path):
        proj = tmp_path / "proj"
        proj.mkdir()
        roots = wt._allowed_repo_roots(self._state(str(proj), str(proj)))
        assert roots == [os.path.realpath(str(proj))]

    def test_projects_are_kept_as_stored_not_stripped(self, tmp_path):
        """A folder name can end in a space, so padding names another folder, not ``proj``."""
        proj = tmp_path / "proj"
        proj.mkdir()
        roots = wt._allowed_repo_roots(self._state(f"  {proj}  "))
        assert roots == []

    def test_non_string_project_is_coerced_then_skipped(self):
        assert wt._allowed_repo_roots(self._state(12345)) == []


class TestMatchAllowedRootEdges:
    def test_trailing_separator_on_the_root_still_matches_a_child(self):
        root = os.path.join(os.sep + "srv", "repo") + os.sep
        child = os.path.join(os.sep + "srv", "repo", "src")
        assert wt._match_allowed_root(child, [root]) == root

    def test_case_differences_match_where_the_platform_ignores_case(self):
        root = os.path.join(os.sep + "srv", "Repo")
        probe = os.path.join(os.sep + "srv", "repo")
        expected = root if os.path.normcase(probe) == os.path.normcase(root) else None
        assert wt._match_allowed_root(probe, [root]) == expected


# ── api_worktree_create ──────────────────────────────────────────────────


def _make_app(*projects: str, internal: bool = True) -> web.Application:
    """App whose state exposes one slot per allowed project directory.

    ``internal_auth`` is the one caller shape ``deny_non_dashboard_caller``
    admits without an owner identity (it is how every MCP call arrives), so it
    keeps these tests on the handler's own logic rather than on the auth seam --
    which ``test_worktree_create.py::TestCallerIsolation`` already covers.
    """

    @web.middleware
    async def claims(request: web.Request, handler):
        request["user"] = "dashboard"
        if internal:
            request["internal_auth"] = True
        else:
            request["app"] = "some-app"
        return await handler(request)

    app = web.Application(middlewares=[claims])
    state = SimpleNamespace(
        owner_id="owner",
        _slots={f"chat-{i}": SimpleNamespace(project=p) for i, p in enumerate(projects) if p},
    )
    app["state"] = state
    app.router.add_post("/api/worktree/create", wt.api_worktree_create)
    return app


@pytest.fixture
def repo_dir(tmp_path):
    root = tmp_path / "proj"
    root.mkdir()
    return root


class TestEndpointValidation:
    @pytest.mark.asyncio
    async def test_non_dashboard_caller_is_refused(self, repo_dir, audit):
        app = _make_app(str(repo_dir), internal=False)
        async with TestClient(TestServer(app)) as client:
            resp = await client.post(
                "/api/worktree/create", json={"repo": str(repo_dir), "branch": "feat/x"}
            )
            assert resp.status == 403

    @pytest.mark.asyncio
    async def test_malformed_json_body(self, audit):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.post(
                "/api/worktree/create",
                data="{not json",
                headers={"Content-Type": "application/json"},
            )
            assert resp.status == 400
            assert (await resp.json())["error"] == "invalid JSON"

    @pytest.mark.asyncio
    async def test_a_json_list_body_is_refused(self, audit):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.post("/api/worktree/create", json=["repo", "branch"])
            assert resp.status == 400
            assert (await resp.json())["error"] == "invalid JSON"

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "body",
        [
            {"repo": 1, "branch": "feat/x"},
            {"repo": "/srv/repo", "branch": None},
            {},
        ],
    )
    async def test_non_string_inputs(self, audit, body):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.post("/api/worktree/create", json=body)
            assert resp.status == 400
            assert "must be strings" in (await resp.json())["error"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "body", [{"repo": "  ", "branch": "feat/x"}, {"repo": "/r", "branch": " "}]
    )
    async def test_blank_inputs_are_required_errors(self, audit, body):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.post("/api/worktree/create", json=body)
            assert resp.status == 400
            assert "are required" in (await resp.json())["error"]

    @pytest.mark.asyncio
    async def test_over_long_branch_is_audited_and_refused(self, audit):
        long_branch = "feat/" + "a" * (wt.MAX_FOLLOWUP_BRANCH + 10)
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.post(
                "/api/worktree/create", json={"repo": "/srv/repo", "branch": long_branch}
            )
            assert resp.status == 400
            assert (await resp.json())["error"] == "Invalid branch name"
        assert "invalid branch name" in _outcomes(audit)

    @pytest.mark.asyncio
    async def test_repo_outside_every_slot_project_is_audited_and_refused(self, repo_dir, audit):
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.post(
                "/api/worktree/create", json={"repo": str(repo_dir), "branch": "feat/x"}
            )
            assert resp.status == 403
            assert "project directory of an existing session" in (await resp.json())["error"]
        assert "outside slot project directories" in _outcomes(audit)

    @pytest.mark.asyncio
    async def test_a_granted_path_that_is_not_a_directory_is_a_400(
        self, tmp_path, audit, monkeypatch
    ):
        """The grant is served from slot state, so it can name a path since removed.

        The allow-list seam is replaced rather than ``os.path.isdir``: the
        endpoint and ``_allowed_repo_roots`` share that call, so patching it
        globally empties the allow-list and the request 403s for the wrong
        reason.
        """
        missing = str(tmp_path / "was-here")
        monkeypatch.setattr(wt, "_allowed_repo_roots", lambda state: [missing])
        async with TestClient(TestServer(_make_app())) as client:
            resp = await client.post(
                "/api/worktree/create", json={"repo": missing, "branch": "feat/x"}
            )
            assert resp.status == 400
            assert (await resp.json())["error"] == "repo is not a directory"

    @pytest.mark.asyncio
    async def test_sensitive_repo_is_audited_and_refused(self, repo_dir, audit, monkeypatch):
        monkeypatch.setattr(wt, "is_sensitive_canonical_path", lambda p: True)
        async with TestClient(TestServer(_make_app(str(repo_dir)))) as client:
            resp = await client.post(
                "/api/worktree/create", json={"repo": str(repo_dir), "branch": "feat/x"}
            )
            assert resp.status == 403
            assert (await resp.json())["error"] == "Access denied"
        assert "sensitive path" in _outcomes(audit)

    @pytest.mark.asyncio
    async def test_a_tilde_repo_is_expanded_before_matching(self, tmp_path, audit, monkeypatch):
        monkeypatch.setenv("HOME", str(tmp_path))
        monkeypatch.setenv("USERPROFILE", str(tmp_path))
        proj = tmp_path / "proj"
        proj.mkdir()
        expanded = os.path.expanduser(os.path.join("~", "proj"))
        if os.path.realpath(expanded) != os.path.realpath(str(proj)):
            pytest.skip("HOME is not honored by expanduser on this host")
        monkeypatch.setattr(wt, "_toplevel_probe", lambda p: (os.path.realpath(p), ""))
        monkeypatch.setattr(wt, "_create_worktree_sync", lambda root, branch: ({"ok": True}, 200))
        async with TestClient(TestServer(_make_app(str(proj)))) as client:
            resp = await client.post(
                "/api/worktree/create",
                json={"repo": os.path.join("~", "proj"), "branch": "feat/x"},
            )
            assert resp.status == 200, await resp.text()


class TestEndpointGitBoundary:
    @pytest.fixture(autouse=True)
    def _no_real_git(self, monkeypatch):
        monkeypatch.setattr(wt, "_create_worktree_sync", lambda root, branch: ({"ok": True}, 200))

    @pytest.mark.asyncio
    async def test_sandbox_unavailable_on_the_toplevel_probe_is_a_503(
        self, repo_dir, audit, monkeypatch
    ):
        monkeypatch.setattr(
            wt, "_toplevel_probe", MagicMock(side_effect=wt.SandboxUnavailable("no backend"))
        )
        async with TestClient(TestServer(_make_app(str(repo_dir)))) as client:
            resp = await client.post(
                "/api/worktree/create", json={"repo": str(repo_dir), "branch": "feat/x"}
            )
            assert resp.status == 503
            assert (await resp.json())["error"] == wt._SANDBOX_REFUSAL
        assert "sandbox backend unavailable" in _outcomes(audit)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "exc", [OSError("git missing"), subprocess.SubprocessError("spawn failed")]
    )
    async def test_a_spawn_failure_on_the_toplevel_probe_is_a_503(
        self, repo_dir, audit, monkeypatch, exc
    ):
        monkeypatch.setattr(wt, "_toplevel_probe", MagicMock(side_effect=exc))
        async with TestClient(TestServer(_make_app(str(repo_dir)))) as client:
            resp = await client.post(
                "/api/worktree/create", json={"repo": str(repo_dir), "branch": "feat/x"}
            )
            assert resp.status == 503
            assert (await resp.json())["error"] == "git is unavailable"
        rows = [c.kwargs for c in audit.log_api_access.call_args_list]
        assert [(r["operation"], r["outcome"]) for r in rows] == [("worktree_create", "error")]
        assert rows[0]["error"].startswith("git is unavailable")

    @pytest.mark.asyncio
    async def test_a_non_repo_is_a_400(self, repo_dir, audit, monkeypatch):
        line = "fatal: not a git repository (or any of the parent directories): .git"
        monkeypatch.setattr(wt, "_toplevel_probe", lambda p: (None, line))
        async with TestClient(TestServer(_make_app(str(repo_dir)))) as client:
            resp = await client.post(
                "/api/worktree/create", json={"repo": str(repo_dir), "branch": "feat/x"}
            )
            assert resp.status == 400
            body = await resp.json()
        assert body == {
            "error": "Not a git repository",
            "code": "not_a_git_repository",
            "detail": line,
        }

    @pytest.mark.asyncio
    async def test_a_broken_gitfile_keeps_gits_reason_and_is_audited(
        self, repo_dir, audit, monkeypatch
    ):
        """A ``.git`` file naming a missing directory is not answered as if the
        folder had no repository: the cause and git's own line reach the card, and
        the refusal is on the audit trail like every other refusal here."""
        line = "fatal: not a git repository: /srv/gone/.git/worktrees/proj"
        monkeypatch.setattr(wt, "_toplevel_probe", lambda p: (None, line))
        async with TestClient(TestServer(_make_app(str(repo_dir)))) as client:
            resp = await client.post(
                "/api/worktree/create", json={"repo": str(repo_dir), "branch": "feat/x"}
            )
            assert resp.status == 400
            body = await resp.json()
        assert body["code"] == "broken_gitfile"
        assert body["error"] != "Not a git repository"
        assert body["detail"] == "fatal: not a git repository: /srv/gone/.git/worktrees/proj"
        rows = [c.kwargs for c in audit.log_api_access.call_args_list]
        assert [(r["operation"], r["outcome"]) for r in rows] == [("worktree_create", "denied")]
        assert rows[0]["resources"] == f"repo={repo_dir}"
        assert "broken_gitfile" in rows[0]["error"]
        assert "/srv/gone/.git/worktrees/proj" in rows[0]["error"]

    @pytest.mark.asyncio
    async def test_the_detail_is_redacted(self, repo_dir, audit, monkeypatch):
        """git echoes the ``gitdir:`` line, which is file content anyone who can
        write the folder chose, so it is redacted before it reaches the browser."""
        monkeypatch.setattr(
            wt, "_toplevel_probe", lambda p: (None, "fatal: not a git repository: /x/SECRET")
        )
        monkeypatch.setattr(wt, "redact_via_context", lambda text: text.replace("SECRET", "***"))
        async with TestClient(TestServer(_make_app(str(repo_dir)))) as client:
            resp = await client.post(
                "/api/worktree/create", json={"repo": str(repo_dir), "branch": "feat/x"}
            )
            body = await resp.json()
        assert body["detail"] == "fatal: not a git repository: /x/***"

    @pytest.mark.asyncio
    async def test_a_toplevel_above_every_grant_is_audited_and_refused(
        self, tmp_path, audit, monkeypatch
    ):
        nested = tmp_path / "proj" / "src"
        nested.mkdir(parents=True)
        monkeypatch.setattr(
            wt, "_toplevel_probe", lambda p: (os.path.realpath(str(tmp_path / "proj")), "")
        )
        async with TestClient(TestServer(_make_app(str(nested)))) as client:
            resp = await client.post(
                "/api/worktree/create", json={"repo": str(nested), "branch": "feat/x"}
            )
            assert resp.status == 403
            body = await resp.json()
        assert body["error"] == ("The repository root is outside this session's project directory.")
        assert "git toplevel outside slot project directories" in _outcomes(audit)

    @pytest.mark.asyncio
    async def test_a_sensitive_toplevel_is_audited_and_refused(self, repo_dir, audit, monkeypatch):
        """The SECOND sensitive-path screen: the grant is clean, the toplevel is not.

        ``is_sensitive_canonical_path`` must reject only the resolved toplevel here --
        rejecting the granted root as well short-circuits at the earlier screen,
        which answers the same 403 for a different reason and leaves this branch
        unexercised.
        """
        inner = os.path.realpath(str(repo_dir / "inner"))
        monkeypatch.setattr(wt, "_toplevel_probe", lambda p: (inner, ""))
        monkeypatch.setattr(
            wt, "is_sensitive_canonical_path", lambda p: os.path.realpath(p) == inner
        )
        async with TestClient(TestServer(_make_app(str(repo_dir)))) as client:
            resp = await client.post(
                "/api/worktree/create", json={"repo": str(repo_dir), "branch": "feat/x"}
            )
            assert resp.status == 403
            assert (await resp.json())["error"] == "Access denied"
        assert _outcomes(audit) == ["sensitive path"]
        assert audit.log_api_access.call_args.kwargs["resources"] == f"root={inner}"


#: The launcher's advisories, as it prints them before it execs git: ``~/.ssh`` is a
#: dangling link (``mask_stages``), and an expose file it could not read.
_SSH_MASK_WARNING = (
    "sandbox: WARNING -- /home/u/.ssh is not a directory (a dangling link, or a link "
    "to a file); nothing to hide there, continuing without the ssh key mask"
)
_EXPOSE_WARNING = (
    "sandbox: WARNING \u2014 cannot read /home/u/.aws/config ([Errno 13] Permission denied: "
    "'/home/u/.aws/config'); it will be ABSENT inside the sandbox. Anything depending on it "
    "(e.g. credential_process in ~/.aws/config) will fail."
)

#: git's line for a ``.git`` file whose ``gitdir:`` names no git directory. Older git
#: names the missing target; newer git (2.56 on CI) names the ``.git`` file itself.
_DANGLING_GITFILE_WORDS = (
    "not a git repository: ",
    "gitfile does not point to a valid repository: ",
)


class TestNotARepoRefusal:
    @pytest.mark.parametrize(
        "line, code",
        [
            pytest.param(
                "fatal: not a git repository (or any of the parent directories): .git",
                "not_a_git_repository",
                id="no_repository",
            ),
            pytest.param(
                "fatal: not a git repository (or any parent up to mount point /)",
                "not_a_git_repository",
                id="no_repository_up_to_a_mount",
            ),
            pytest.param(
                "fatal: not a git repository: /srv/gone/.git/worktrees/proj",
                "broken_gitfile",
                id="gitdir_target_missing",
            ),
            pytest.param(
                "fatal: invalid gitfile format: /srv/proj/.git", "broken_gitfile", id="bad_gitfile"
            ),
            pytest.param(
                "fatal: detected dubious ownership in repository at '/srv/proj'",
                "git_dubious_ownership",
                id="safe_directory",
            ),
            pytest.param(
                "fatal: failed to stat '/srv/proj/.git': Permission denied",
                "git_permission_denied",
                id="permission",
            ),
            pytest.param("git failed", "git_probe_failed", id="anything_else"),
        ],
    )
    def test_names_why_git_refused(self, line, code):
        got, message, detail = wt._not_a_repo_refusal(line)
        assert (got, detail) == (code, line)
        assert message

    def test_the_hook_scan_prefix_is_removed_so_gits_own_line_is_shown(self, monkeypatch, tmp_path):
        """When the hook-config scan's git is the one that refuses, the probe reads
        that git's own stderr, so the scan's wrapper never stands in for git's line;
        every other caller of ``_run_git`` still gets the scan's one-line error."""
        line = "fatal: detected dubious ownership in repository at '/srv/proj'"
        monkeypatch.setattr(
            wt, "sandboxed_spawn_argv", lambda argv, mode="standard", **kw: (list(argv), {}, None)
        )
        err = f"{line}\nTo add an exception for this directory, call:\n".encode()
        monkeypatch.setattr(git_config_hooks, "_run", lambda argv, **kw: _proc(argv, 128, b"", err))
        root, stderr = wt._toplevel_probe(str(tmp_path))
        assert (root, stderr) == (None, err.decode())
        code, _message, detail = wt._not_a_repo_refusal(stderr)
        assert (code, detail) == ("git_dubious_ownership", line)
        other = wt._run_git(["worktree", "list"], str(tmp_path)).stderr
        assert other == f"fatal: could not list git hook config (128): {err.decode().strip()}"

    @pytest.mark.parametrize(
        "line, code",
        [
            pytest.param(
                "fatal: not a git repository (or any parent up to mount point /)",
                "not_a_git_repository",
                id="plain",
            ),
            pytest.param(
                "fatal: not a git repository: /srv/gone/.git/worktrees/proj",
                "broken_gitfile",
                id="broken_gitfile",
            ),
        ],
    )
    def test_a_launcher_warning_ahead_of_gits_line_is_not_the_reason(self, line, code):
        stderr = (
            f"{_SSH_MASK_WARNING}\n{line}\n"
            "Stopping at filesystem boundary (GIT_DISCOVERY_ACROSS_FILESYSTEM not set).\n"
        )
        got, _message, detail = wt._not_a_repo_refusal(stderr)
        assert (got, detail) == (code, line)

    def test_a_hook_scan_tail_that_starts_inside_a_warning_is_not_the_reason(
        self, monkeypatch, tmp_path
    ):
        """The hook-config scan keeps only the end of a stderr longer than its bound,
        so git's line can follow a piece of a launcher advisory cut before its prefix,
        here one naming another file's "Permission denied"."""
        line = "fatal: not a git repository: /srv/g"
        err = f"{_EXPOSE_WARNING}\n{line}\n".encode()
        cut = err.index(b" cannot read")
        monkeypatch.setattr(git_config_hooks, "_SCAN_STDERR_LIMIT", len(err) - cut)
        monkeypatch.setattr(
            wt, "sandboxed_spawn_argv", lambda argv, mode="standard", **kw: (list(argv), {}, None)
        )
        monkeypatch.setattr(git_config_hooks, "_run", lambda argv, **kw: _proc(argv, 128, b"", err))
        root, stderr = wt._toplevel_probe(str(tmp_path))
        assert root is None
        assert "Permission denied" in stderr.splitlines()[0]
        assert "sandbox: WARNING" not in stderr
        code, _message, detail = wt._not_a_repo_refusal(stderr)
        assert (code, detail) == ("broken_gitfile", line)

    def test_a_launcher_line_with_no_git_line_is_the_detail(self):
        exec_failure = "sandbox: FATAL -- cannot exec git (No such file or directory)"
        code, _message, detail = wt._not_a_repo_refusal(f"{_SSH_MASK_WARNING}\n{exec_failure}\n")
        assert (code, detail) == ("git_probe_failed", exec_failure)

    def test_a_reason_after_a_long_path_is_read_before_the_detail_is_clipped(self):
        """git can name its reason after the path ("failed to stat '<path>':
        Permission denied"), so a path longer than the detail keeps must not hide it."""
        line = f"fatal: failed to stat '/srv/{'x' * 400}/.git': Permission denied"
        code, _message, detail = wt._not_a_repo_refusal(line)
        assert (code, detail) == ("git_permission_denied", line)

    @pytest.mark.asyncio
    async def test_a_long_missing_gitdir_path_still_reads_as_a_broken_gitfile(
        self, tmp_path, monkeypatch, audit
    ):
        """git's line for a ``.git`` file naming a missing directory opens with its
        reason and ends with a path (on older git, that missing path), and the
        hook-config scan is the git that says it. A path longer than that scan keeps
        for display must not cut the reason off before the refusal is classified, in
        the answer or in the audit row."""
        monkeypatch.setattr(
            wt, "sandboxed_spawn_argv", lambda argv, mode="standard", **kw: (list(argv), {}, None)
        )
        project = tmp_path / "project"
        project.mkdir()
        gone = tmp_path / ("gone-" + "x" * 220) / ".git" / "worktrees" / "project"
        (project / ".git").write_text(f"gitdir: {gone}\n")
        async with TestClient(TestServer(_make_app(str(project)))) as client:
            resp = await client.post(
                "/api/worktree/create", json={"repo": str(project), "branch": "feat/x"}
            )
            assert resp.status == 400
            body = await resp.json()
        assert body["code"] == "broken_gitfile"
        assert body["detail"].startswith("fatal: ")
        assert any(words in body["detail"] for words in _DANGLING_GITFILE_WORDS)
        rows = [c.kwargs for c in audit.log_api_access.call_args_list]
        assert [(r["operation"], r["outcome"]) for r in rows] == [("worktree_create", "denied")]
        assert "broken_gitfile" in rows[0]["error"]


class TestEndpointCreateOutcomes:
    @pytest.fixture(autouse=True)
    def _toplevel(self, monkeypatch):
        monkeypatch.setattr(wt, "_toplevel_probe", lambda p: (os.path.realpath(p), ""))

    @pytest.mark.asyncio
    async def test_success_is_audited_as_allowed(self, repo_dir, audit, monkeypatch, caplog):
        created = str(repo_dir.parent / "proj-wt-x")
        monkeypatch.setattr(
            wt,
            "_create_worktree_sync",
            lambda root, branch: (
                {"ok": True, "path": created, "branch": branch, "base": "HEAD", "reused": False},
                200,
            ),
        )
        with caplog.at_level("INFO", logger=wt.logger.name):
            async with TestClient(TestServer(_make_app(str(repo_dir)))) as client:
                resp = await client.post(
                    "/api/worktree/create", json={"repo": str(repo_dir), "branch": "feat/x"}
                )
                assert resp.status == 200, await resp.text()
                assert (await resp.json())["path"] == created
        assert audit.log_api_access.call_args.kwargs["outcome"] == "allowed"
        assert "Created worktree" in caplog.text

    @pytest.mark.asyncio
    @pytest.mark.parametrize("scoped_to", ["", "proj-wt-x", os.path.join("proj-wt-x", "src")])
    async def test_a_reused_worktree_open_in_a_session_is_refused(
        self, repo_dir, audit, monkeypatch, scoped_to
    ):
        reused = repo_dir.parent / "proj-wt-x"
        (reused / "src").mkdir(parents=True)
        reused_path = os.path.realpath(str(reused))
        monkeypatch.setattr(
            wt,
            "_create_worktree_sync",
            lambda root, branch: (
                {"ok": True, "path": reused_path, "branch": branch, "base": "", "reused": True},
                200,
            ),
        )
        projects = [str(repo_dir)] + ([str(repo_dir.parent / scoped_to)] if scoped_to else [])
        async with TestClient(TestServer(_make_app(*projects))) as client:
            resp = await client.post(
                "/api/worktree/create", json={"repo": str(repo_dir), "branch": "feat/x"}
            )
            body = await resp.json()
        if not scoped_to:
            assert resp.status == 200 and body["reused"] is True
            return
        assert resp.status == 409
        assert body["code"] == "worktree_in_use"
        assert "a session is already open in it" in body["error"]
        assert audit.log_api_access.call_args.kwargs["outcome"] == "error"

    @pytest.mark.asyncio
    async def test_a_refusal_status_is_audited_as_error(self, repo_dir, audit, monkeypatch):
        monkeypatch.setattr(
            wt, "_create_worktree_sync", lambda root, branch: ({"error": "nope"}, 409)
        )
        async with TestClient(TestServer(_make_app(str(repo_dir)))) as client:
            resp = await client.post(
                "/api/worktree/create", json={"repo": str(repo_dir), "branch": "feat/x"}
            )
            assert resp.status == 409
        kwargs = audit.log_api_access.call_args.kwargs
        assert kwargs["outcome"] == "error"
        assert kwargs["error"] == "nope"

    @pytest.mark.asyncio
    async def test_a_git_timeout_is_a_504(self, repo_dir, audit, monkeypatch):
        def timeout(root, branch):
            raise subprocess.TimeoutExpired(["git"], wt._GIT_TIMEOUT)

        monkeypatch.setattr(wt, "_create_worktree_sync", timeout)
        async with TestClient(TestServer(_make_app(str(repo_dir)))) as client:
            resp = await client.post(
                "/api/worktree/create", json={"repo": str(repo_dir), "branch": "feat/x"}
            )
            assert resp.status == 504
            assert (await resp.json())["error"] == "git timed out"
        assert "git timeout" in _outcomes(audit)

    @pytest.mark.asyncio
    async def test_sandbox_unavailable_during_create_is_a_503(self, repo_dir, audit, monkeypatch):
        def refuse(root, branch):
            raise wt.SandboxUnavailable("no backend")

        monkeypatch.setattr(wt, "_create_worktree_sync", refuse)
        async with TestClient(TestServer(_make_app(str(repo_dir)))) as client:
            resp = await client.post(
                "/api/worktree/create", json={"repo": str(repo_dir), "branch": "feat/x"}
            )
            assert resp.status == 503
            assert (await resp.json())["error"] == wt._SANDBOX_REFUSAL
        assert "sandbox backend unavailable" in _outcomes(audit)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("exc", [OSError("disk full"), subprocess.SubprocessError("git died")])
    async def test_an_unexpected_failure_during_create_is_a_500(
        self, repo_dir, audit, monkeypatch, exc
    ):
        def blow_up(root, branch):
            raise exc

        monkeypatch.setattr(wt, "_create_worktree_sync", blow_up)
        async with TestClient(TestServer(_make_app(str(repo_dir)))) as client:
            resp = await client.post(
                "/api/worktree/create", json={"repo": str(repo_dir), "branch": "feat/x"}
            )
            assert resp.status == 500
            assert (await resp.json())["error"] == "worktree creation failed"

    @pytest.mark.asyncio
    async def test_same_repo_requests_are_serialized_by_the_repo_lock(
        self, repo_dir, audit, monkeypatch
    ):
        """Two concurrent same-root requests must not interleave the create."""
        monkeypatch.setattr(wt, "_REPO_LOCKS", {})
        overlap = {"max": 0, "now": 0}

        def slow_create(root, branch):
            overlap["now"] += 1
            overlap["max"] = max(overlap["max"], overlap["now"])
            try:
                import time

                time.sleep(0.05)
                return ({"ok": True, "path": root, "branch": branch}, 200)
            finally:
                overlap["now"] -= 1

        monkeypatch.setattr(wt, "_create_worktree_sync", slow_create)
        async with TestClient(TestServer(_make_app(str(repo_dir)))) as client:
            responses = await asyncio.gather(
                *[
                    client.post(
                        "/api/worktree/create",
                        json={"repo": str(repo_dir), "branch": f"feat/x{i}"},
                    )
                    for i in range(3)
                ]
            )
        assert [r.status for r in responses] == [200, 200, 200]
        assert overlap["max"] == 1, "the per-repo lock did not serialize the create"


# ── module constants ─────────────────────────────────────────────────────


class TestModuleContract:
    def test_sandbox_mode_and_hook_sink_are_pinned(self):
        assert wt._SANDBOX_MODE == "strict"
        assert wt._HOOKS_SINK == os.devnull
        assert not os.path.isdir(wt._HOOKS_SINK)

    def test_filter_regex_only_matches_driver_keys(self):
        assert wt._FILTER_KEY_RE.match("filter.a.process")
        assert wt._FILTER_KEY_RE.match("filter.a.b.clean")
        # Git accepts an empty filter name (`[filter ""]`, bound by `filter=`) and
        # runs its driver, so the empty subsection is a driver key too.
        assert wt._FILTER_KEY_RE.match("filter..process")
        assert not wt._FILTER_KEY_RE.match("filter.a.required")

    def test_probe_failure_sentinel_is_not_a_plausible_key(self):
        assert not wt._FILTER_KEY_RE.match(wt._FILTER_PROBE_FAILED)
