"""push_guard.py's SAFE record and ``--verify-safe``.

A push check that exits 0 records the exact commit it passed, on its branch, and
``--verify-safe <branch>`` accepts a push only for that commit, on that branch and
origin, while the record is fresh.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import push_guard_helpers
import pytest
from push_guard_helpers import (
    _PG,
    _commit_tree,
    _feature,
    _git,
    _load_push_guard,
    _rev,
    _run_push_guard,
)

# pytest resolves a fixture in the requesting test's module, so each shared
# fixture this module uses is bound here by name.
_no_inherited_git_c = push_guard_helpers._no_inherited_git_c
_repo_pair_template = push_guard_helpers._repo_pair_template
repo_pair = push_guard_helpers.repo_pair


def _record_path(clone_dir: str, sha: str) -> Path:
    common = _git(clone_dir, "rev-parse", "--path-format=absolute", "--git-common-dir")
    return Path(common, _PG._SAFE_DIR, sha + ".json")


def _passed_feature(clone_dir: str) -> str:
    """A guard-built feature commit the plain check has passed; returns its sha."""
    head = _feature(clone_dir)
    rc, stdout, stderr = _run_push_guard(clone_dir)
    assert rc == 0, stderr
    assert "SAFE RECORD: " in stdout
    return head


def _verify(clone_dir: str, branch: str) -> tuple[int, str, str]:
    return _run_push_guard(clone_dir, ["--verify-safe", branch])


def _reason_at(monkeypatch, clone_dir: str, branch: str, now: float) -> str:
    monkeypatch.chdir(clone_dir)
    guard = _load_push_guard()
    git_dir = _git(clone_dir, "rev-parse", "--absolute-git-dir")
    return guard._safe_reject_reason(git_dir, branch, guard._branch_sha(branch), now)


class TestSafeRecordWritten:
    def test_a_passing_check_records_its_commit_and_branch(self, repo_pair):
        clone_dir, _ = repo_pair
        head = _passed_feature(clone_dir)

        record = json.loads(_record_path(clone_dir, head).read_text(encoding="utf-8"))
        assert record["head"] == head
        assert record["branch"] == "refs/heads/feature/x"
        origin = _git(clone_dir, "remote", "get-url", "origin")
        assert record["origin"] == origin
        assert record["push_urls"] == [origin]
        rc, stdout, stderr = _verify(clone_dir, "feature/x")
        assert rc == 0, stderr
        assert "SAFE RECORD FOUND" in stdout
        assert stdout.splitlines()[-1] == "SAFE SHA: " + head

    def test_the_vouched_sha_is_the_checked_commit_after_the_branch_moves_on(self, repo_pair):
        # The wrapper pushes the printed sha, so it must be the commit verify-safe checked,
        # never whatever the branch names by the time the push runs.
        clone_dir, _ = repo_pair
        head = _passed_feature(clone_dir)

        _, stdout, _ = _verify(clone_dir, "feature/x")
        _commit_tree(clone_dir, {"later.py": "# later\n"}, "feat: later")

        assert stdout.splitlines()[-1] == "SAFE SHA: " + head
        assert _rev(clone_dir, "feature/x") != head

    def test_origin_pushing_elsewhere_records_nothing(self, repo_pair, tmp_path):
        clone_dir, _ = repo_pair
        head = _feature(clone_dir)
        _git(clone_dir, "config", "remote.origin.pushurl", str(tmp_path / "other.git"))

        rc, _, stderr = _run_push_guard(clone_dir)

        assert rc == 0, stderr
        assert "no SAFE record was written" in stderr
        assert not _record_path(clone_dir, head).exists()

    def test_origin_mismatch_diagnostics_do_not_expose_url_credentials(self, repo_pair):
        clone_dir, _ = repo_pair
        head = _feature(clone_dir)
        token = "s3cr3t-token"
        credential_url = "https://user:{}@example.invalid/x.git".format(token)
        _git(clone_dir, "config", "remote.origin.pushurl", credential_url)

        rc, _, stderr = _run_push_guard(clone_dir)

        assert rc == 0, stderr
        assert token not in stderr
        assert "git remote -v" in stderr
        assert not _record_path(clone_dir, head).exists()

        _git(clone_dir, "config", "--unset-all", "remote.origin.pushurl")
        assert _run_push_guard(clone_dir)[0] == 0
        _git(clone_dir, "remote", "set-url", "origin", credential_url)

        rc, _, stderr = _verify(clone_dir, "feature/x")

        assert rc == _PG.EXIT_REFUSED
        assert token not in stderr
        assert "git remote -v" in stderr

    def test_a_push_rewrite_of_origin_records_nothing(self, repo_pair, tmp_path):
        clone_dir, _ = repo_pair
        head = _feature(clone_dir)
        origin = _git(clone_dir, "remote", "get-url", "origin")
        _git(clone_dir, "config", "url.{}.pushInsteadOf".format(tmp_path / "other.git"), origin)

        rc, _, stderr = _run_push_guard(clone_dir)

        assert rc == 0, stderr
        assert "no SAFE record was written" in stderr
        assert not _record_path(clone_dir, head).exists()

    def test_verify_safe_reads_the_commit_time_under_log_show_signature(self, repo_pair, tmp_path):
        # A signed commit under log.showSignature makes `git log` print a verification
        # line before the format output.
        ssh_keygen = shutil.which("ssh-keygen")
        if ssh_keygen is None:
            pytest.skip("ssh-keygen is not installed, so no commit can be signed")
        key = tmp_path / "signing-key"
        subprocess.run(
            [ssh_keygen, "-q", "-t", "ed25519", "-N", "", "-f", str(key)],
            check=True,
            capture_output=True,
            timeout=push_guard_helpers._SUBPROCESS_TIMEOUT_S,  # flake-ok: backstop for a hung binary
        )
        clone_dir, _ = repo_pair
        _git(clone_dir, "config", "gpg.format", "ssh")
        _git(clone_dir, "config", "user.signingkey", str(key))
        _git(clone_dir, "config", "commit.gpgSign", "true")
        _passed_feature(clone_dir)
        _git(clone_dir, "config", "log.showSignature", "true")

        rc, stdout, stderr = _verify(clone_dir, "feature/x")

        assert rc == 0, stderr
        assert "SAFE RECORD FOUND" in stdout

    def test_the_post_squash_check_records_its_commit_too(self, repo_pair):
        clone_dir, _ = repo_pair
        head = _feature(clone_dir)

        rc, _, stderr = _run_push_guard(clone_dir, ["--require-single-on-base"])

        assert rc == 0, stderr
        assert _record_path(clone_dir, head).is_file()
        assert _verify(clone_dir, "feature/x")[0] == 0

    def test_a_refused_check_records_nothing(self, repo_pair):
        clone_dir, _ = repo_pair
        _git(clone_dir, "checkout", "-q", "-b", "feature/x")
        Path(clone_dir, "hand.py").write_text("# by hand\n")
        _git(clone_dir, "add", "hand.py")
        _git(clone_dir, "commit", "-q", "-m", "feat: by hand")

        rc, _, _ = _run_push_guard(clone_dir)

        assert rc == _PG.EXIT_REFUSED
        assert not _record_path(clone_dir, _rev(clone_dir, "HEAD")).exists()
        rc, _, stderr = _verify(clone_dir, "feature/x")
        assert rc == _PG.EXIT_REFUSED
        assert "no push check passed feature/x" in stderr

    def test_a_git_read_that_fails_after_the_checks_records_nothing_and_raises_nothing(
        self, repo_pair, monkeypatch, capsys
    ):
        clone_dir, _ = repo_pair
        head = _feature(clone_dir)
        monkeypatch.chdir(clone_dir)
        guard = _load_push_guard()
        checked = guard._safe_context()

        def failing_top():
            raise guard.Refused()

        monkeypatch.setattr(guard, "_top", failing_top)
        guard.record_safe(_git(clone_dir, "rev-parse", "--absolute-git-dir"), checked)

        assert not _record_path(clone_dir, head).exists()
        assert "no SAFE record was written" in capsys.readouterr().err

    def test_a_branch_switched_during_the_checks_records_nothing(
        self, repo_pair, monkeypatch, capsys
    ):
        clone_dir, _ = repo_pair
        head = _feature(clone_dir)
        monkeypatch.chdir(clone_dir)
        guard = _load_push_guard()
        checked = guard._safe_context()
        _git(clone_dir, "checkout", "-q", "-b", "feature/y")

        guard.record_safe(_git(clone_dir, "rev-parse", "--absolute-git-dir"), checked)

        assert not _record_path(clone_dir, head).exists()
        assert "changed during the checks" in capsys.readouterr().err

    def test_an_origin_changed_during_the_checks_records_nothing(
        self, repo_pair, monkeypatch, capsys, tmp_path
    ):
        clone_dir, _ = repo_pair
        head = _feature(clone_dir)
        monkeypatch.chdir(clone_dir)
        guard = _load_push_guard()
        checked = guard._safe_context()
        _git(clone_dir, "remote", "set-url", "origin", str(tmp_path / "elsewhere.git"))

        guard.record_safe(_git(clone_dir, "rev-parse", "--absolute-git-dir"), checked)

        assert not _record_path(clone_dir, head).exists()
        assert "changed during the checks" in capsys.readouterr().err


class TestVerifySafeRefuses:
    def test_a_commit_made_after_the_check(self, repo_pair):
        clone_dir, _ = repo_pair
        _passed_feature(clone_dir)
        _commit_tree(clone_dir, {"later.py": "# later\n"}, "feat: later")

        rc, _, stderr = _verify(clone_dir, "feature/x")

        assert rc == _PG.EXIT_REFUSED
        assert "no push check passed feature/x" in stderr

    def test_another_branch_at_the_same_commit(self, repo_pair):
        clone_dir, _ = repo_pair
        _passed_feature(clone_dir)
        _git(clone_dir, "branch", "feature/y")

        rc, _, stderr = _verify(clone_dir, "feature/y")

        assert rc == _PG.EXIT_REFUSED
        assert "not on refs/heads/feature/y" in stderr

    def test_a_record_from_another_worktree(self, repo_pair, tmp_path):
        clone_dir, _ = repo_pair
        head = _passed_feature(clone_dir)
        path = _record_path(clone_dir, head)
        record = json.loads(path.read_text(encoding="utf-8"))
        record["repo"] = str(tmp_path / "another-worktree")
        path.write_text(json.dumps(record), encoding="utf-8")

        rc, _, stderr = _verify(clone_dir, "feature/x")

        assert rc == _PG.EXIT_REFUSED
        assert "the check passed in worktree" in stderr
        assert "not this worktree" in stderr

    def test_another_origin(self, repo_pair, tmp_path):
        clone_dir, _ = repo_pair
        _passed_feature(clone_dir)
        _git(clone_dir, "remote", "set-url", "origin", str(tmp_path / "elsewhere.git"))

        rc, _, stderr = _verify(clone_dir, "feature/x")

        assert rc == _PG.EXIT_REFUSED
        assert "the check passed" in stderr

    def test_a_push_url_added_after_the_check(self, repo_pair, tmp_path):
        clone_dir, _ = repo_pair
        _passed_feature(clone_dir)
        _git(clone_dir, "config", "remote.origin.pushurl", str(tmp_path / "other.git"))

        rc, _, stderr = _verify(clone_dir, "feature/x")

        assert rc == _PG.EXIT_REFUSED
        assert "pushes to" in stderr

    def test_a_branch_that_does_not_exist(self, repo_pair):
        clone_dir, _ = repo_pair

        rc, _, stderr = _verify(clone_dir, "feature/none")

        assert rc == _PG.EXIT_REFUSED
        assert "no local branch named feature/none" in stderr

    def test_a_record_past_its_age_limit(self, repo_pair, monkeypatch):
        clone_dir, _ = repo_pair
        head = _passed_feature(clone_dir)
        written = json.loads(_record_path(clone_dir, head).read_text(encoding="utf-8"))["time"]

        fresh = _reason_at(monkeypatch, clone_dir, "feature/x", written + _PG._SAFE_MAX_AGE_S)
        stale = _reason_at(monkeypatch, clone_dir, "feature/x", written + _PG._SAFE_MAX_AGE_S + 1)

        assert fresh == ""
        assert "over the 30-minute limit" in stale

    def test_a_record_dated_in_the_future(self, repo_pair, monkeypatch):
        clone_dir, _ = repo_pair
        head = _passed_feature(clone_dir)
        written = json.loads(_record_path(clone_dir, head).read_text(encoding="utf-8"))["time"]

        reason = _reason_at(
            monkeypatch, clone_dir, "feature/x", written - _PG._SAFE_CLOCK_SKEW_S - 1
        )

        assert "dated in the future" in reason

    def test_a_record_older_than_its_commit(self, repo_pair):
        clone_dir, _ = repo_pair
        head = _passed_feature(clone_dir)
        path = _record_path(clone_dir, head)
        record = json.loads(path.read_text(encoding="utf-8"))
        record["time"] = int(_git(clone_dir, "log", "-1", "--format=%ct", head)) - 1
        path.write_text(json.dumps(record), encoding="utf-8")

        rc, _, stderr = _verify(clone_dir, "feature/x")

        assert rc == _PG.EXIT_REFUSED
        assert "older than the commit itself" in stderr

    def test_a_record_naming_another_commit(self, repo_pair):
        clone_dir, _ = repo_pair
        head = _passed_feature(clone_dir)
        path = _record_path(clone_dir, head)
        record = json.loads(path.read_text(encoding="utf-8"))
        record["head"] = "0" * 40
        path.write_text(json.dumps(record), encoding="utf-8")

        rc, _, stderr = _verify(clone_dir, "feature/x")

        assert rc == _PG.EXIT_REFUSED
        assert "does not name " + head in stderr

    def test_verify_safe_takes_no_paths(self, repo_pair):
        clone_dir, _ = repo_pair

        rc, _, stderr = _run_push_guard(clone_dir, ["--verify-safe", "feature/x", "--", "a.py"])

        assert rc == _PG.EXIT_USAGE
        assert "--verify-safe takes one branch name and no paths" in stderr
