"""``local_review.collect_intent`` reads a signed commit's subject under ``log.showSignature``.

With no pull request yet, the intent comes from ``git log -1 --pretty=%B``. Under
``log.showSignature`` git prints a signed commit's verification lines before the
message, so they would be read as its title.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from push_guard_helpers import _git
from skill_script_helpers import load_skill_script

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "src"
    / "kiro_crew"
    / "builtin_skills"
    / "kirocrew-dev"
    / "kirocrew-prepare-pr"
    / "scripts"
    / "local_review.py"
)

local_review = load_skill_script("_pp_local_review_signed_commit", SCRIPT)


def test_a_published_body_keeps_its_leading_whitespace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CI's capture counts it toward its cap, so the local cut falls on the same byte."""
    for body, kept in (("\n\n  Why.\n\n", "\n\n  Why."), (" \n", " "), ("", "(none)")):
        answer = json.dumps({"title": "feat: x", "body": body})
        monkeypatch.setattr(local_review, "run", lambda *_a, _out=answer, **_k: (0, _out, ""))
        intent, source = local_review.collect_intent(str(tmp_path), "(none)")
        assert (intent, source) == (f"Title: feat: x\n\nDescription:\n{kept}", "pull request")


def test_intent_title_is_the_subject_of_a_signed_commit_under_show_signature(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ssh_keygen = shutil.which("ssh-keygen")
    if ssh_keygen is None:
        pytest.skip("ssh-keygen is not installed, so no commit can be signed")
    key = tmp_path / "signing-key"
    subprocess.run(
        [ssh_keygen, "-q", "-t", "ed25519", "-N", "", "-f", str(key)],
        check=True,
        capture_output=True,
        timeout=FALLBACK_TIMEOUT_SECS,  # flake-ok: backstop for a hung binary
    )
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(str(repo), "init", "-q", "-b", "main")
    _git(str(repo), "config", "gpg.format", "ssh")
    _git(str(repo), "config", "user.signingkey", str(key))
    _git(str(repo), "commit", "-q", "-S", "--allow-empty", "-m", "feat(thing): add VALUE")
    _git(str(repo), "config", "log.showSignature", "true")

    real_run = local_review.run

    def no_gh(args, cwd=None):
        if args and args[0] == "gh":
            return 127, "", "gh: not found"
        return real_run(args, cwd=cwd)

    monkeypatch.setattr(local_review, "run", no_gh)

    intent, source = local_review.collect_intent(str(repo), "(no description provided)")

    assert source == "commit message"
    assert intent.startswith("Title: feat(thing): add VALUE\n")
