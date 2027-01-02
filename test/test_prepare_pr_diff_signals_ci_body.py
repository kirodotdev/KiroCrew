"""``diff_signals.py --check-body``: take-away readers (29), evidence (30), screenshots (31).

CI judges all three from the pull request body, so a miss costs a red run and a second
edit although nothing about them needs a runner. The first two are the base's own
scripts, run as PR Hygiene runs them; the third is inline in ``pr-policy.yml``, so the
copy is pinned to the workflow here.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from git_maintenance_helpers import git_maintenance_off_entries
from skill_script_helpers import load_skill_script

from kiro_crew.platform.update_governance import _GIT_LOCATION_VARS
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = (
    ROOT / "src/kiro_crew/builtin_skills/kirocrew-dev/kirocrew-prepare-pr/scripts/diff_signals.py"
)
POLICY = ROOT / ".github" / "workflows" / "pr-policy.yml"
HYGIENE = ROOT / ".github" / "workflows" / "pr-hygiene.yml"

ds = load_skill_script("prepare_pr_diff_signals_ci_body_under_test", SCRIPT)

CI_SCRIPTS = (ds.TAKE_AWAY_CHECK, *ds.TAKE_AWAY_NEEDS, ds.EVIDENCE_CHECK)
MODULE = "src/kiro_crew/thing.py"
READER = "Reader: src/kiro_crew/chat.py:run -- chat -- it calls the new name\n"


def _env() -> dict[str, str]:
    drop = _GIT_LOCATION_VARS | {"GIT_PREFIX", "GIT_CONFIG_PARAMETERS", "GITHUB_ACTIONS"}
    env = {k: v for k, v in os.environ.items() if k not in drop}
    env.update({"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull})
    env.update(git_maintenance_off_entries(env))
    return env


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=_env(),
        timeout=FALLBACK_TIMEOUT_SECS,
        check=True,
    )
    return done.stdout.strip()


def _write(repo: Path, name: str, text: str) -> None:
    path = repo / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))


def _repo(tmp_path: Path, *, scripts: bool = True, enforce_from: str = "2020-01-01") -> Path:
    """``origin/main`` with CI's scripts and one module; the caller commits the branch."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    if scripts:
        for name in CI_SCRIPTS:
            text = (ROOT / name).read_text(encoding="utf-8")
            if name == ds.EVIDENCE_CHECK:
                text, n = re.subn(
                    r"(?m)^ENFORCE_FROM: str \| None = .*$",
                    f'ENFORCE_FROM: str | None = "{enforce_from}"',
                    text,
                )
                assert n == 1
            _write(repo, name, text)
    _write(repo, MODULE, "def gone(a):\n    return a\n\n\ndef kept(a):\n    return a\n")
    _write(repo, "website/src/pages/Home.tsx", "export const a = 1\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "base")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    return repo


def _commit(repo: Path, name: str, text: str) -> str:
    _write(repo, name, text)
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "feat: x")
    return _git(repo, "rev-parse", "HEAD")


def _check(repo: Path, body: str, start: str = ".") -> tuple[int, str]:
    (repo / ".git" / ds.BODY_FILENAME).write_text(body, encoding="utf-8")
    done = subprocess.run(
        [sys.executable, "-B", str(SCRIPT), "main", "--check-body"],
        cwd=repo / start,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=_env(),
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    return done.returncode, done.stdout + done.stderr


def _body(*sections: str) -> str:
    changed = f"## What changed\n\n`{MODULE}` and `website/src/pages`.\n"
    return "\n".join((changed, *sections)) + "\n"


def _machine(base: str, head: str) -> str:
    return (
        "## Real-machine verification\n\nMachine: laptop\n"
        f"Before (main {base[:12]}): `x` -> red\nAfter (head {head[:12]}): `x` -> green\n"
        "Cleanup: none\n"
    )


# ------------------------------------------------------------ take-away (29)

REMOVED = "def kept(a):\n    return a\n"


def test_a_removed_public_def_without_readers_is_exit_29(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    head = _commit(repo, MODULE, REMOVED)
    machine = _machine(_git(repo, "rev-parse", "origin/main"), head)
    rc, out = _check(repo, _body(machine))
    assert rc == 29, out
    assert "TAKE-AWAY: This diff takes something away" in out
    assert "::error::" not in out


def test_a_reader_line_passes(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    head = _commit(repo, MODULE, REMOVED)
    machine = _machine(_git(repo, "rev-parse", "origin/main"), head)
    rc, out = _check(repo, _body("## Backwards compatibility\n\n" + READER, machine))
    assert rc == 0, out


def test_a_branch_cannot_weaken_its_own_copy(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _commit(repo, MODULE, REMOVED)
    for name in CI_SCRIPTS:
        _commit(repo, name, "raise SystemExit(0)\n")
    rc, out = _check(repo, _body("Touches `.github` and `scripts`."))
    assert rc == 29, out


def test_a_base_without_the_scripts_skips_both(tmp_path: Path) -> None:
    repo = _repo(tmp_path, scripts=False)
    _commit(repo, MODULE, REMOVED)
    rc, out = _check(repo, _body())
    assert (rc, "WARN" in out) == (0, False), out


def test_a_carriage_return_inside_a_line_starts_no_line_of_the_diff(tmp_path: Path) -> None:
    # Decoded as text, the CR below becomes a line break and the rest of the added
    # string reads as a removed `def` of its own.
    repo = _repo(tmp_path)
    text = (repo / MODULE).read_text(encoding="utf-8")
    head = _commit(repo, MODULE, text + 'NOTE = "a\r-def ghost(x):"\n')
    machine = _machine(_git(repo, "rev-parse", "origin/main"), head)
    rc, out = _check(repo, _body(machine))
    assert rc == 0, out


def test_a_run_from_a_subdirectory_under_diff_relative_reads_whole_paths(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _git(repo, "config", "diff.relative", "true")
    _commit(repo, MODULE, REMOVED)
    rc, out = _check(repo, _body(), start="website")
    assert rc == 29, out


def test_the_diff_command_is_the_workflow_steps() -> None:
    step = HYGIENE.read_text(encoding="utf-8").replace("\\\n", "")
    step = re.sub(r" +", " ", step)
    want = (
        "git -c diff.renameLimit=1000 diff --text --no-color --no-ext-diff --no-textconv "
        "--find-renames --src-prefix=a/ --dst-prefix=b/"
    )
    assert want in step
    words = re.findall(r'"([^"\n]+)"', SCRIPT.read_text(encoding="utf-8"))
    joined = " ".join(words)
    assert want in joined


# ------------------------------------------------------------ evidence (30)

EDITED = "def gone(a):\n    return a + 1\n\n\ndef kept(a):\n    return a\n"


def test_an_after_line_for_another_head_is_exit_30(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    base = _git(repo, "rev-parse", "origin/main")
    first = _commit(repo, MODULE, EDITED)
    _commit(repo, MODULE, EDITED.replace("a + 1", "a + 2"))
    rc, out = _check(repo, _body(_machine(base, first)))
    assert rc == 30, out
    assert f"names {first[:12]}, and {MODULE} changed after it" in out


def test_an_after_line_for_this_head_passes(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    head = _commit(repo, MODULE, EDITED)
    rc, out = _check(repo, _body(_machine(_git(repo, "rev-parse", "origin/main"), head)))
    assert rc == 0, out
    assert "PR evidence names this head." in out


def test_before_ci_enforces_it_a_finding_is_only_printed(tmp_path: Path) -> None:
    repo = _repo(tmp_path, enforce_from="2999-01-01")
    _commit(repo, MODULE, EDITED)
    rc, out = _check(repo, _body("## Real-machine verification\n\nNot run yet\n"))
    assert rc == 0, out
    assert "PR EVIDENCE (warning): Real-machine verification" in out


# ------------------------------------------------------------ screenshots (31)


def test_the_copied_step_is_the_workflows() -> None:
    text = POLICY.read_text(encoding="utf-8")
    step = text[text.index("Detect user-visible frontend changes") :]
    listed = step[step.index("--name-only HEAD^1 HEAD") : step.index("then\n")]
    assert tuple(re.findall(r"'([^']+)'", listed)) == ds.VISUAL_PATHSPECS
    for pattern in (ds.FRAME_RE, ds.WHY_NO_FRAME_RE):
        in_grep = pattern.replace(r"[\s]", "[[:space:]]").replace(r"\s", "[:space:]")
        assert f"grep -qiE '{in_grep}'" in text
    assert f"grep -qF -- '{ds.NO_VISUAL_DELTA}'" in text


@pytest.mark.parametrize(
    ("body", "ok"),
    [
        ("![after](https://x/y.png)", True),
        ('<img src="x">', True),
        ("https://github.com/user-attachments/assets/1", True),
        ("no frame", False),
        ("<!-- no-visual-delta -->", False),
        ("<!-- no-visual-delta -->\n**Why no screenshot:**", False),
        ("<!-- no-visual-delta -->\n**Why no screenshot:** a rename", True),
        ("**Why no screenshot:** a rename", False),
    ],
)
def test_the_body_rules(body: str, ok: bool) -> None:
    assert (ds.screenshot_problem(body) is None) is ok


def test_a_visual_change_without_a_frame_is_exit_31(tmp_path: Path) -> None:
    repo = _repo(tmp_path, scripts=False)
    _commit(repo, "website/src/pages/Home.tsx", "export const a = 2\n")
    rc, out = _check(repo, _body())
    assert rc == 31, out
    assert "first of 1: website/src/pages/Home.tsx" in out
    assert _check(repo, _body("![after](https://x/y.png)"))[0] == 0


def test_a_test_or_backend_change_needs_no_frame(tmp_path: Path) -> None:
    repo = _repo(tmp_path, scripts=False)
    _commit(repo, "website/src/pages/Home.test.tsx", "export {}\n")
    _commit(repo, MODULE, EDITED)
    rc, out = _check(repo, _body())
    assert rc == 0, out


def test_the_lowest_code_wins_and_every_check_prints(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    _commit(repo, MODULE, REMOVED)
    _commit(repo, "website/src/pages/Home.tsx", "export const a = 2\n")
    rc, out = _check(repo, _body("## Real-machine verification\n\nPending\n"))
    assert rc == 29, out
    assert "PR EVIDENCE (error)" in out
    assert "SCREENSHOTS:" in out
