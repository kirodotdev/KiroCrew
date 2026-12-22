"""Local review reads the change the way CI's review workflows read it, on their edges.

The patch takes the base commit's attributes and builder, never the head's
``.gitattributes``; a gh sign-in that lapses leaves the PR's labels unread; the PR text
a lane reads is stripped and capped as CI's capture writes it; the security surface
counts a file moved out of it; committed evidence that only moved, or is over CI's
ceiling, is not admitted; and every page of a check run's annotations is read.
Hermetic: the synthetic repo is the parity repo of ``test_prepare_pr_local_review.py``.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest
import test_prepare_pr_local_review as _lr
from push_guard_helpers import _git

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

local_review = _lr.local_review
_parity_repo_template = _lr._parity_repo_template
parity_repo = _lr.parity_repo
no_gh = _lr.no_gh
_no_model_listing = _lr._no_model_listing
pr_status = _lr._load("_pp_status_ci_edges", "pr_status.py")
PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 16


def _commit(repo: Path, files: dict[str, bytes], message: str = "feat: an edge") -> None:
    for rel, body in files.items():
        path = repo / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(body)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", message)


def _on_base(repo: Path, files: dict[str, bytes]) -> None:
    _git(repo, "checkout", "-q", "main")
    _commit(repo, files, "chore: base files")
    _git(repo, "checkout", "-q", "feature")
    _git(repo, "merge", "-q", "--no-edit", "main")


def _assemble(repo: Path, tmp_path: Path, evidence=None):
    return local_review.assemble(
        str(repo), "main", str(tmp_path / "out"), str(tmp_path / "stage"), evidence=evidence
    )


def _stage_diff(repo: Path, tmp_path: Path) -> str:
    stage = tmp_path / "stage-diff"
    stage.mkdir()
    base_sha = _git(repo, "merge-base", "HEAD", "main")
    head_sha = _git(repo, "rev-parse", "HEAD")
    path, _ = local_review.stage_diff(str(repo), base_sha, head_sha, str(stage))
    return Path(path).read_text(encoding="utf-8")


def test_the_heads_gitattributes_cannot_hide_its_own_change(parity_repo, tmp_path):
    _commit(parity_repo, {".gitattributes": b"*.py -diff\n", "changed.py": b"VALUE = 2\n"})
    patch = _stage_diff(parity_repo, tmp_path)
    assert "+VALUE = 2" in patch
    assert "Binary files" not in patch


def _git_has_attr_source() -> bool:
    done = subprocess.run(
        ["git", "version"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    found = re.search(r"(\d+)\.(\d+)", done.stdout)
    return bool(found) and (int(found.group(1)), int(found.group(2))) >= (2, 40)


@pytest.mark.skipif(not _git_has_attr_source(), reason="git --attr-source needs git 2.40")
def test_the_target_tips_attributes_render_the_patch(parity_repo, tmp_path):
    merge_base = _git(parity_repo, "merge-base", "HEAD", "main")
    _commit(parity_repo, {"changed.py": b"VALUE = 2\n"})
    head_sha = _git(parity_repo, "rev-parse", "HEAD")
    _git(parity_repo, "checkout", "-q", "main")
    _commit(parity_repo, {".gitattributes": b"changed.py -diff\n"}, "chore: attributes")
    _git(parity_repo, "checkout", "-q", "feature")
    stage = tmp_path / "stage-tip"
    stage.mkdir()
    path, _ = local_review.stage_diff(str(parity_repo), merge_base, head_sha, str(stage), "main")
    # As CI reads it: the target tip says changed.py has no text diff.
    assert "Binary files" in Path(path).read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "answer",
    [(4, "", "To get started with GitHub CLI, please run:  gh auth login")],
    ids=["signed-out"],
)
def test_a_lapsed_sign_in_leaves_the_labels_unread(parity_repo, tmp_path, monkeypatch, answer):
    real = local_review.run

    def fake(args, cwd=None):
        if args and args[0] == "gh":
            return answer
        return real(args, cwd=cwd)

    monkeypatch.setattr(local_review, "run", fake)
    summary = _assemble(parity_repo, tmp_path)
    assert "security-scope" in summary["tasks"]


@pytest.mark.parametrize(
    "error",
    [PermissionError(13, "Permission denied"), FileNotFoundError(2, "No such interpreter")],
    ids=["refused", "launcher-target-gone"],
)
def test_a_tool_that_does_not_start_is_not_read_as_missing(monkeypatch, error):
    def refuse(*args, **kwargs):
        raise error

    monkeypatch.setattr(local_review.subprocess, "run", refuse)
    assert local_review.run(["git", "--version"])[0] == 126


def test_the_pr_text_is_stripped_and_capped_as_ci_captures_it(parity_repo, tmp_path, no_gh):
    body = tmp_path / "body.md"
    body.write_text("![shot](https://x/user-attachments/a.png)\n" + "é" * 5000, encoding="utf-8")
    _assemble(parity_repo, tmp_path, evidence=local_review._action.Evidence([], str(body)))
    # Read as text: the staged file is written in text mode, so Windows ends lines with CRLF.
    text = (tmp_path / "stage" / "pr-intent.txt").read_text(encoding="utf-8")
    assert "[image removed]" in text and "user-attachments" not in text
    assert text.endswith("\n\n[description TRUNCATED at 8000 bytes]\n")
    kept = text.split("\n\n[description TRUNCATED")[0]
    assert len(kept.encode("utf-8")) <= 8001


def test_the_pr_text_keeps_its_leading_indentation(parity_repo, tmp_path, no_gh):
    body = tmp_path / "body.md"
    body.write_text("\n    an indented block\n\n\n", encoding="utf-8")
    _assemble(parity_repo, tmp_path, evidence=local_review._action.Evidence([], str(body)))
    text = (tmp_path / "stage" / "pr-intent.txt").read_text(encoding="utf-8")
    assert text.endswith("Description:\n\n    an indented block\n")


def test_a_file_moved_out_of_the_security_surface_runs_that_lane(parity_repo, tmp_path, no_gh):
    _on_base(parity_repo, {"src/kiro_crew/hooks.py": b"GUARD = True\n" * 20})
    _git(parity_repo, "mv", "src/kiro_crew/hooks.py", "src/kiro_crew/old_hooks.py")
    _git(parity_repo, "commit", "-q", "-m", "refactor: move the hooks")
    summary = _assemble(parity_repo, tmp_path)
    assert "security-scope" in summary["tasks"]


def test_evidence_moved_unchanged_is_not_admitted(parity_repo, tmp_path, no_gh):
    _on_base(parity_repo, {"temp-screenshots/old.png": PNG})
    _git(parity_repo, "mv", "temp-screenshots/old.png", "temp-screenshots/new.png")
    _commit(parity_repo, {"website/src/Pill.tsx": b"export const Pill = 1;\n"})
    shot = tmp_path / "given.png"
    shot.write_bytes(PNG)
    _assemble(parity_repo, tmp_path, evidence=local_review._action.Evidence([str(shot)], None))
    shots = (tmp_path / "stage" / "ux-screenshot-map.txt").read_text(encoding="utf-8")
    assert shots == "shot-01.png\t{}\n".format(shot)


def test_evidence_over_the_ceiling_is_not_admitted(parity_repo, tmp_path, no_gh, monkeypatch):
    monkeypatch.setattr(local_review._action, "_MAX_EVIDENCE_BYTES", len(PNG) - 1)
    _commit(parity_repo, {"website/src/Pill.tsx": b"x\n", "temp-screenshots/big.png": PNG})
    shot = tmp_path / "given.png"
    shot.write_bytes(PNG)
    _assemble(parity_repo, tmp_path, evidence=local_review._action.Evidence([str(shot)], None))
    shots = (tmp_path / "stage" / "ux-screenshot-map.txt").read_text(encoding="utf-8")
    assert "big.png" not in shots


def test_every_annotation_page_is_read(monkeypatch):
    calls = []
    pages = [[{"message": "page one"}, {"message": "two\nlines"}], [{"message": "AI review hold"}]]

    def fake(args, *a, **k):
        calls.append(args)
        return 0, json.dumps(pages), ""

    monkeypatch.setattr(pr_status, "run", fake)
    entry = {"detailsUrl": "https://github.com/o/r/actions/runs/1/job/77"}
    assert pr_status.check_annotations("o/r", entry) == ["page one", "two\nlines", "AI review hold"]
    assert "--paginate" in calls[0] and "--slurp" in calls[0]
    assert not any("|" in arg for arg in calls[0])
