"""Tests for api_file_diff handler in dashboard/file_api/editor.py (served by handlers/files.py)."""

from __future__ import annotations

import json
import ntpath
import re
import shutil
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import urlencode

import pytest
from aiohttp import web
from aiohttp.test_utils import make_mocked_request
from dashboard_owner_helpers import as_owner
from push_guard_helpers import _fixture_git_env

from kiro_crew.dashboard.handlers import files as files_mod
from kiro_crew.dashboard.handlers.files import api_file_diff
from kiro_crew.platform import redact_via_context as redact
from kiro_crew.platform import update_governance
from kiro_crew.security import redaction_switch
from kiro_crew.security.redaction import redact_credentials
from kiro_crew.testing.synthetic_credentials import aws_secret, github_classic
from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

requires_git = pytest.mark.skipif(shutil.which("git") is None, reason="git not available")


def _git(cwd: Path, *args: str, env: dict[str, str] | None = None) -> None:
    """Run one fixture git command; the timeout fails a stalled child's test, not the worker."""
    subprocess.run(
        ["git", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )


@pytest.fixture(scope="session")
def git_seed(tmp_path_factory):
    """An empty repo with a committer identity, built once; ``_git_repo`` copies it.

    ``git init`` plus two ``git config`` calls cost three spawns per test. Session
    scope is safe because the seed is never handed to a test, only copied from.
    """
    root = tmp_path_factory.mktemp("file-diff-git-seed")
    if shutil.which("git") is None:
        return root
    # Session scope runs before the per-test git floor, so the host's git config,
    # templates and hooks are shut out here explicitly.
    env = _fixture_git_env()
    for args in (["init"], ["config", "user.email", "test@test.com"], ["config", "user.name", "Test"]):
        _git(root, *args, env=env)
    return root


@pytest.fixture(autouse=True)
def _redaction_on(_floor_monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """These cases pin what the diff view masks, so the owner's switch reads ON.

    The switch defaults to OFF, and with it off the owner's own view stands the
    credential pass down (``_owner_view_bypasses_credential_pass``).
    """
    _floor_monkeypatch.setattr(redaction_switch, "_path", lambda: tmp_path / "redaction.json")
    _floor_monkeypatch.setattr(redaction_switch, "DEFAULT_REDACTION_ENABLED", True)


# An opaque Bearer value (a placeholder such as `lp_your_token_here` stays visible).
PLACEHOLDER = "lp_Q7mVx9pLw2Kd8Rt4Ny6s"
BEARER_LINE = '"Authorization": "Bearer ' + PLACEHOLDER + '"'


def _req(path: str = "") -> make_mocked_request:
    """Create a mocked GET request with ?path= query param."""
    url = "/api/file-diff?" + urlencode({"path": path}) if path else "/api/file-diff"
    req = make_mocked_request("GET", url, app=as_owner(web.Application()))
    # The owner: /api/file-diff is owner-gated, and these tests are about the
    # diff, not the gate.
    req["user"] = "local-app"
    req["app"] = ""
    return req


def _mock_sel():
    sel = MagicMock()
    sel.log_api_access = MagicMock()
    return sel


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "path",
    [
        pytest.param("", id="empty_path"),
        pytest.param("/tmp/nonexistent_file_abc123.txt", id="nonexistent_file"),
    ],
)
async def test_no_file_returns_empty(path):
    """No path param, or a non-existent file, returns empty diff and original."""
    req = _req(path)
    with patch("kiro_crew.dashboard.handlers.files._sel", return_value=_mock_sel()):
        resp = await api_file_diff(req)
    assert resp.status == 200
    body = json.loads(resp.body)
    assert body == {"diff": "", "original": ""}


@pytest.mark.asyncio
async def test_sensitive_path_returns_403():
    """Sensitive paths are rejected with 403."""
    req = _req("/home/user/.ssh/id_rsa")
    with patch("kiro_crew.dashboard.handlers.files.is_sensitive_path", return_value=True), \
         patch("kiro_crew.dashboard.handlers.files.os.path.isfile", return_value=True), \
         patch("kiro_crew.dashboard.handlers.files._sel", return_value=_mock_sel()):
        resp = await api_file_diff(req)
    assert resp.status == 403
    body = json.loads(resp.body)
    assert body["error"] == "Access denied"


@pytest.mark.asyncio
async def test_file_not_in_git_repo(tmp_path, monkeypatch):
    """File outside a git repo returns not_git status."""
    f = tmp_path / "standalone.txt"
    f.write_text("hello")
    # "Outside a git repo" is a property of the fixture, not of where pytest
    # keeps its temp root: a `TMPDIR` under a checkout lets git's upward
    # discovery find THAT repository and answer "untracked". The handler
    # inherits the environment, so git's own ceiling stops the walk above
    # `tmp_path` (the ceiling entry itself is never descended into).
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path.parent))
    with patch("kiro_crew.dashboard.handlers.files._sel", return_value=_mock_sel()):
        req = _req(str(f))
        resp = await api_file_diff(req)
    assert resp.status == 200
    body = json.loads(resp.body)
    assert body["status"] == "not_git"
    assert body["diff"] == ""
    assert body["original"] == ""


@pytest.mark.asyncio
@requires_git
async def test_clean_file_in_git_repo(tmp_path, git_seed):
    """Committed file with no changes returns clean status."""
    # Set up a real git repo
    _git_repo(tmp_path, git_seed)
    f = tmp_path / "clean.txt"
    f.write_text("original content")
    _git(tmp_path, "add", "clean.txt")
    _git(tmp_path, "commit", "-m", "init")

    with patch("kiro_crew.dashboard.handlers.files._sel", return_value=_mock_sel()):
        req = _req(str(f))
        resp = await api_file_diff(req)
    assert resp.status == 200
    body = json.loads(resp.body)
    assert body["status"] == "clean"
    assert body["diff"] == ""
    assert body["original"] == "original content"


@pytest.mark.asyncio
@requires_git
async def test_a_name_holding_glob_characters_shows_only_its_own_diff(tmp_path, git_seed):
    """`te[s]t.txt` names one file, not the pattern that also matches `test.txt`."""
    _git_repo(tmp_path, git_seed)
    f = tmp_path / "te[s]t.txt"
    f.write_text("original content")
    (tmp_path / "test.txt").write_text("other file")
    subprocess.run(
        ["git", "add", "-A"],
        cwd=tmp_path,
        capture_output=True,
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    subprocess.run(
        ["git", "commit", "-m", "init"],
        cwd=tmp_path,
        capture_output=True,
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    (tmp_path / "test.txt").write_text("other file, edited")

    with patch("kiro_crew.dashboard.handlers.files._sel", return_value=_mock_sel()):
        resp = await api_file_diff(_req(str(f)))
    body = json.loads(resp.body)
    assert body["status"] == "clean"
    assert body["diff"] == ""


@pytest.mark.asyncio
@requires_git
@pytest.mark.parametrize(
    "mode", ["GIT_GLOB_PATHSPECS", "GIT_ICASE_PATHSPECS"]
)
async def test_a_pathspec_mode_in_the_env_does_not_break_the_diff(
    tmp_path, git_seed, monkeypatch, mode
):
    """git refuses `--literal-pathspecs` beside the glob or icase pathspec mode."""
    _git_repo(tmp_path, git_seed)
    f = tmp_path / "modified.txt"
    f.write_text("original content")
    subprocess.run(
        ["git", "add", "-A"],
        cwd=tmp_path,
        capture_output=True,
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    subprocess.run(
        ["git", "commit", "-m", "init"],
        cwd=tmp_path,
        capture_output=True,
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    f.write_text("edited content")
    monkeypatch.setenv(mode, "1")

    with patch("kiro_crew.dashboard.handlers.files._sel", return_value=_mock_sel()):
        resp = await api_file_diff(_req(str(f)))
    body = json.loads(resp.body)
    assert body["status"] == "modified"
    assert "edited content" in body["diff"]


@pytest.mark.asyncio
@requires_git
async def test_modified_file_in_git_repo(tmp_path, git_seed):
    """Modified file returns diff and original content."""
    _git_repo(tmp_path, git_seed)
    f = tmp_path / "modified.txt"
    f.write_text("original")
    _git(tmp_path, "add", "modified.txt")
    _git(tmp_path, "commit", "-m", "init")
    # Modify the file
    f.write_text("modified content")

    with patch("kiro_crew.dashboard.handlers.files._sel", return_value=_mock_sel()):
        req = _req(str(f))
        resp = await api_file_diff(req)
    assert resp.status == 200
    body = json.loads(resp.body)
    assert body["status"] == "modified"
    assert body["diff"] != ""
    assert "modified content" in body["diff"]
    assert body["original"] == "original"


@pytest.mark.asyncio
@requires_git
async def test_a_name_ending_in_a_space_shows_its_own_diff(tmp_path, git_seed):
    """``note `` beside ``note``: the trailing space is part of the name."""
    _git_repo(tmp_path, git_seed)
    (tmp_path / "note").write_text("plain\n")
    spaced = tmp_path / "note "
    spaced.write_text("spaced\n")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-m", "init")
    spaced.write_text("spaced, edited\n")

    with patch("kiro_crew.dashboard.handlers.files._sel", return_value=_mock_sel()):
        resp = await api_file_diff(_req(str(spaced)))
    body = json.loads(resp.body)
    assert body["status"] == "modified"
    assert body["original"] == "spaced\n"
    assert "spaced, edited" in body["diff"]


def test_no_dashboard_route_trims_the_path_it_is_given() -> None:
    """A space at either end of ``?path=`` is part of the name, in every route
    whose path names a file or folder on disk."""
    trimmed_path = re.compile(r"""query\.get\(\s*["']path["'][^)]*\)\s*\.strip\(""")
    dashboard = Path(__file__).resolve().parents[1] / "src" / "kiro_crew" / "dashboard"
    trimming = sorted(
        source.relative_to(dashboard).as_posix()
        for source in dashboard.rglob("*.py")
        if trimmed_path.search(source.read_text(encoding="utf-8"))
    )
    assert trimming == []
    assert trimmed_path.search('raw = request.query.get("path", "").strip()')


@pytest.mark.asyncio
@requires_git
async def test_untracked_file_in_git_repo(tmp_path, git_seed):
    """Untracked file returns untracked status with diff."""
    _git_repo(tmp_path, git_seed)
    # Need at least one commit for HEAD to exist
    (tmp_path / "init.txt").write_text("x")
    _git(tmp_path, "add", "init.txt")
    _git(tmp_path, "commit", "-m", "init")
    f = tmp_path / "untracked.txt"
    f.write_text("new file content")

    with patch("kiro_crew.dashboard.handlers.files._sel", return_value=_mock_sel()):
        req = _req(str(f))
        resp = await api_file_diff(req)
    assert resp.status == 200
    body = json.loads(resp.body)
    assert body["status"] == "untracked"
    assert body["diff"] != ""
    assert body["original"] == ""


@pytest.mark.asyncio
@requires_git
async def test_an_untracked_file_shows_when_the_repo_hides_untracked_files(tmp_path, git_seed):
    """``status.showUntrackedFiles=no`` empties the untracked probe's porcelain line."""
    _git_repo(tmp_path, git_seed)
    (tmp_path / "init.txt").write_text("x")
    subprocess.run(
        ["git", "add", "init.txt"],
        cwd=tmp_path,
        capture_output=True,
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    subprocess.run(
        ["git", "commit", "-m", "init"],
        cwd=tmp_path,
        capture_output=True,
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    subprocess.run(
        ["git", "config", "status.showUntrackedFiles", "no"],
        cwd=tmp_path,
        capture_output=True,
        check=True,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    f = tmp_path / "untracked.txt"
    f.write_text("new file content")

    with patch("kiro_crew.dashboard.handlers.files._sel", return_value=_mock_sel()):
        resp = await api_file_diff(_req(str(f)))
    assert resp.status == 200
    assert json.loads(resp.body)["status"] == "untracked"


@pytest.mark.asyncio
@requires_git
async def test_failed_git_diff_reports_error_not_clean(tmp_path, git_seed):
    """A non-zero `git diff` exit must surface as status "error", never "clean".

    Mapping the failure to an empty diff would fall through to the clean
    branch, reporting a git failure to the user as "no changes" — a false
    negative on a question people act on.
    """
    _git_repo(tmp_path, git_seed)
    f = tmp_path / "committed.txt"
    f.write_text("original content")
    _git(tmp_path, "add", "committed.txt")
    _git(tmp_path, "commit", "-m", "init")

    orig_run = subprocess.run

    def failing_diff_run(cmd, **kwargs):
        # Fail exactly the `git diff HEAD -- <path>` invocation; everything
        # else (rev-parse preflight, `git show` for the baseline) stays real.
        if "diff" in cmd and "HEAD" in cmd:
            return subprocess.CompletedProcess(cmd, returncode=128, stdout="", stderr="fatal: boom")
        return orig_run(cmd, **kwargs)

    with patch("kiro_crew.dashboard.handlers.files._sel", return_value=_mock_sel()), \
         patch("kiro_crew.dashboard.handlers.files.subprocess.run", side_effect=failing_diff_run):
        req = _req(str(f))
        resp = await api_file_diff(req)
    assert resp.status == 200
    body = json.loads(resp.body)
    assert body["status"] == "error"
    assert body["diff"] == ""
    # The baseline read succeeded before the diff failed; keep what we have.
    assert body["original"] == "original content"


@pytest.mark.asyncio
@requires_git
async def test_empty_repo_file_is_untracked_not_error(tmp_path, git_seed):
    """A freshly-initialized repo with no commits keeps the untracked verdict.

    `git diff HEAD` exits 128 there (`fatal: bad revision 'HEAD'`), which is the
    dominant real-world non-zero exit — the untracked probe must claim the file
    before the failure branch turns a healthy repo into a false "git failed".
    """
    _git_repo(tmp_path, git_seed)
    f = tmp_path / "first.txt"
    f.write_text("the very first file, no commit yet")

    with patch("kiro_crew.dashboard.handlers.files._sel", return_value=_mock_sel()):
        req = _req(str(f))
        resp = await api_file_diff(req)
    assert resp.status == 200
    body = json.loads(resp.body)
    assert body["status"] == "untracked"
    assert "the very first file" in body["diff"]


@pytest.mark.asyncio
@requires_git
async def test_timeout_after_preflight_reports_error_not_not_git(tmp_path, git_seed):
    """A timeout past the repository preflight must not masquerade as not_git.

    The client renders not_git as "there is no baseline" — a statement about
    the file. A slow repo timing out on `git diff` is a computation failure.
    """
    _git_repo(tmp_path, git_seed)
    f = tmp_path / "slow.txt"
    f.write_text("content")
    _git(tmp_path, "add", "slow.txt")
    _git(tmp_path, "commit", "-m", "init")

    orig_run = subprocess.run

    def slow_diff_run(cmd, **kwargs):
        if "diff" in cmd and "HEAD" in cmd:
            raise subprocess.TimeoutExpired(cmd, 10)
        return orig_run(cmd, **kwargs)

    with patch("kiro_crew.dashboard.handlers.files._sel", return_value=_mock_sel()), \
         patch("kiro_crew.dashboard.handlers.files.subprocess.run", side_effect=slow_diff_run):
        req = _req(str(f))
        resp = await api_file_diff(req)
    assert resp.status == 200
    body = json.loads(resp.body)
    assert body["status"] == "error"


@pytest.mark.asyncio
@requires_git
async def test_git_output_is_decoded_as_utf8(tmp_path, git_seed):
    """Every git text subprocess opts out of the Windows locale code page."""
    _git_repo(tmp_path, git_seed)
    (tmp_path / "init.txt").write_text("x")
    _git(tmp_path, "add", "init.txt")
    _git(tmp_path, "commit", "-m", "init")
    target = tmp_path / "unicode.txt"
    target.write_text("こんにちは\n", encoding="utf-8")

    calls = []
    original_run = subprocess.run

    def spy_run(cmd, **kwargs):
        # The repo-config preflight reads BYTES on purpose (raw stdout, see
        # update_governance._git_probe), and bytes have no code page to pick; the
        # text-mode calls whose output the handler returns are this test's subject.
        if "text" in kwargs or "encoding" in kwargs or "universal_newlines" in kwargs:
            calls.append(kwargs)
        return original_run(cmd, **kwargs)

    with patch("kiro_crew.dashboard.handlers.files._sel", return_value=_mock_sel()), \
         patch("kiro_crew.dashboard.handlers.files.subprocess.run", side_effect=spy_run):
        response = await api_file_diff(_req(str(target)))

    body = json.loads(response.body)
    assert body["status"] == "untracked"
    assert "こんにちは" in body["diff"]
    assert calls
    assert all(call.get("text") is True for call in calls)
    assert all(call.get("encoding") == "utf-8" for call in calls)
    assert all(call.get("errors") == "replace" for call in calls)


@pytest.mark.asyncio
@requires_git
async def test_textconv_hardening(tmp_path, git_seed):
    """Git commands use textconv/filter hardening flags."""
    _git_repo(tmp_path, git_seed)
    f = tmp_path / "test.txt"
    f.write_text("content")
    _git(tmp_path, "add", "test.txt")
    _git(tmp_path, "commit", "-m", "init")
    f.write_text("changed")

    calls = []
    orig_run = subprocess.run

    def spy_run(cmd, **kwargs):
        calls.append(cmd)
        return orig_run(cmd, **kwargs)

    with patch("kiro_crew.dashboard.handlers.files._sel", return_value=_mock_sel()), \
         patch("kiro_crew.dashboard.handlers.files.subprocess.run", side_effect=spy_run):
        req = _req(str(f))
        resp = await api_file_diff(req)

    assert resp.status == 200
    # Find the diff command and verify hardening flags
    diff_cmds = [c for c in calls if "diff" in c and "HEAD" in c]
    assert len(diff_cmds) >= 1
    diff_cmd = diff_cmds[0]
    assert "-c" in diff_cmd
    assert "diff.textconv=" in diff_cmd
    assert "core.attributesFile=/dev/null" in diff_cmd


@pytest.mark.asyncio
@requires_git
async def test_git_env_nosystem(tmp_path, git_seed):
    """GIT_ATTR_NOSYSTEM=1 is set in environment for git diff commands."""
    _git_repo(tmp_path, git_seed)
    f = tmp_path / "test.txt"
    f.write_text("content")
    _git(tmp_path, "add", "test.txt")
    _git(tmp_path, "commit", "-m", "init")
    f.write_text("changed")

    envs = []
    orig_run = subprocess.run

    def spy_run(cmd, **kwargs):
        if "env" in kwargs:
            envs.append(kwargs["env"])
        return orig_run(cmd, **kwargs)

    with patch("kiro_crew.dashboard.handlers.files._sel", return_value=_mock_sel()), \
         patch("kiro_crew.dashboard.handlers.files.subprocess.run", side_effect=spy_run):
        req = _req(str(f))
        await api_file_diff(req)

    # At least one call should have GIT_ATTR_NOSYSTEM
    assert any(e.get("GIT_ATTR_NOSYSTEM") == "1" for e in envs)


@pytest.mark.asyncio
async def test_timeout_returns_not_git(tmp_path):
    """Subprocess timeout returns not_git status."""
    f = tmp_path / "timeout.txt"
    f.write_text("content")

    def timeout_run(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, 5)

    with patch("kiro_crew.dashboard.handlers.files._sel", return_value=_mock_sel()), \
         patch("kiro_crew.dashboard.handlers.files.subprocess.run", side_effect=timeout_run), \
         patch("kiro_crew.dashboard.handlers.files.is_sensitive_path", return_value=False):
        req = _req(str(f))
        resp = await api_file_diff(req)
    assert resp.status == 200
    body = json.loads(resp.body)
    assert body["status"] == "not_git"


@pytest.mark.asyncio
async def test_sel_audit_logging_on_success(tmp_path):
    """SEL audit log is called on successful access."""
    f = tmp_path / "audit.txt"
    f.write_text("content")

    mock_sel = _mock_sel()
    with patch("kiro_crew.dashboard.handlers.files._sel", return_value=mock_sel), \
         patch("kiro_crew.dashboard.handlers.files.is_sensitive_path", return_value=False), \
         patch("kiro_crew.dashboard.handlers.files.subprocess.run", side_effect=subprocess.CalledProcessError(1, "git")):
        req = _req(str(f))
        await api_file_diff(req)

    mock_sel.log_api_access.assert_called_once()
    call_kwargs = mock_sel.log_api_access.call_args
    assert call_kwargs[1]["operation"] == "file_diff"
    assert call_kwargs[1]["outcome"] == "allowed"


def _git_repo(tmp_path, seed):
    """Make *tmp_path* a committable, commit-less git repo by copying the session seed."""
    shutil.copytree(seed / ".git", tmp_path / ".git")


def _credential_line(text: str) -> str:
    """The single line of *text* mentioning the bearer header."""
    return next(line for line in text.splitlines() if "Authorization" in line or "REDACTED" in line)


@pytest.mark.asyncio
@requires_git
async def test_head_content_is_redacted_like_the_panel_buffer(tmp_path, git_seed):
    """An unchanged credential line must not render as a diff hunk.

    The file panel's diff view puts ``api_file_read``'s already-redacted buffer
    beside this endpoint's ``original`` and diffs the two strings itself. Serving
    HEAD raw therefore invents a hunk on a line nobody touched, and leaks a
    secret committed in HEAD that ``/api/file-read`` masks.
    """
    _git_repo(tmp_path, git_seed)
    f = tmp_path / "config.json"
    f.write_text(BEARER_LINE + "\nkeep\n")
    _git(tmp_path, "add", "config.json")
    _git(tmp_path, "commit", "-m", "init")
    # Edit an unrelated line, which is what opens the panel's diff view.
    f.write_text(BEARER_LINE + "\nchanged\n")

    with patch("kiro_crew.dashboard.handlers.files._sel", return_value=_mock_sel()):
        resp = await api_file_diff(_req(str(f)))
    body = json.loads(resp.body)

    assert body["status"] == "modified"
    assert PLACEHOLDER not in body["original"]
    assert "[REDACTED: credential]" in body["original"]
    # Both panes agree on the untouched line, so it renders as unchanged.
    assert _credential_line(body["original"]) == _credential_line(redact(f.read_text()))


@pytest.mark.asyncio
@requires_git
async def test_untracked_diff_is_redacted(tmp_path, git_seed):
    """The untracked branch's ``diff`` is the whole file, so it is redacted too."""
    _git_repo(tmp_path, git_seed)
    (tmp_path / "init.txt").write_text("x")
    _git(tmp_path, "add", "init.txt")
    _git(tmp_path, "commit", "-m", "init")
    f = tmp_path / "new.json"
    f.write_text(BEARER_LINE + "\n")

    with patch("kiro_crew.dashboard.handlers.files._sel", return_value=_mock_sel()):
        resp = await api_file_diff(_req(str(f)))
    body = json.loads(resp.body)

    assert body["status"] == "untracked"
    assert PLACEHOLDER not in body["diff"]
    assert "[REDACTED: credential]" in body["diff"]


@pytest.mark.asyncio
@requires_git
async def test_a_credential_straddling_the_read_cap_is_still_masked(tmp_path, git_seed):
    """Neither field may be truncated before the redaction pass.

    Slicing first cuts the tail a credential pattern needs to match, and the
    surviving prefix is then served as real bytes. The offset is arrangeable by
    whoever writes the file, so this pins the ordering rather than the cap: the
    pass sees whole text, and truncating afterwards is the only safe order.
    """
    _git_repo(tmp_path, git_seed)
    f = tmp_path / "padded.txt"
    # Places the token across the byte offset the sibling endpoint caps at.
    # A 40-char GitHub token with a valid checksum, which the redactor reads bare; an
    # AWS key ID or a bare 40-character run stays visible, so neither can stand in.
    secret = github_classic(seed=341)
    padding = "a" * (files_mod._FILE_READ_CAP - 11) + " "
    f.write_text(padding + secret + "\nkeep\n")
    _git(tmp_path, "add", "padded.txt")
    _git(tmp_path, "commit", "-m", "init")
    f.write_text(padding + secret + "\nchanged\n")

    with patch("kiro_crew.dashboard.handlers.files._sel", return_value=_mock_sel()):
        resp = await api_file_diff(_req(str(f)))
    body = json.loads(resp.body)

    assert body["status"] == "modified"
    # Neither the whole token nor a prefix of it long enough to be the secret.
    assert secret not in body["original"]
    assert secret[:14] not in body["original"]
    assert "[REDACTED: credential]" in body["original"]


# --- The served patch is a diff of masked bodies, never a masked raw patch. ---
#
# Every value below is synthetic: seeded noise in a credential's shape, which the
# redactor matches but which authenticates nowhere.

_B64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
_ALNUM = _B64[:62]


def _noise(rng, alphabet: str, n: int) -> str:
    return "".join(rng.choice(alphabet) for _ in range(n))


def _fragments(secret: str, width: int = 8) -> set[str]:
    """Every *width*-char window of *secret*: what a split could leave behind."""
    return {secret[i:i + width] for i in range(len(secret) - width + 1)}


def _assert_no_fragment(body: dict, secrets: list[str]) -> None:
    served = json.dumps(body)
    for secret in secrets:
        leaked = sorted(f for f in _fragments(secret) if f in served)
        assert not leaked, f"credential fragment served: {leaked[:3]}"


def _commit_then_write(tmp_path, seed, name: str, old: str, new: str):
    _git_repo(tmp_path, seed)
    f = tmp_path / name
    f.write_text(old)
    _git(tmp_path, "add", name)
    _git(tmp_path, "commit", "-m", "init")
    f.write_text(new)
    return f


def _pem(kind: str, body: list[str]) -> str:
    """A key block in armour assembled at run time, so no literal sits here."""
    label = f"{kind} " + "PRI" + "VATE " + "KEY" if kind else "PRI" + "VATE " + "KEY"
    dash = "-" * 5
    return f"{dash}BEGIN {label}{dash}\n" + "\n".join(body) + f"\n{dash}END {label}{dash}\n"


@pytest.mark.asyncio
@requires_git
@pytest.mark.parametrize("kind", ["RSA", "OPENSSH", ""])
@pytest.mark.parametrize("edited", [3, 12, 21])
async def test_an_edit_inside_a_key_block_serves_no_key_text(tmp_path, git_seed, kind, edited):
    """An edit inside a key block serves no part of the key.

    Each edited line puts the hunk somewhere else in the block: near its start,
    its middle and its end.
    """
    import random
    rng = random.Random(f"{kind}-{edited}")
    body = [_noise(rng, _B64, 64) for _ in range(25)]
    new_body = list(body)
    new_body[edited] = _noise(rng, _B64, 64)
    filler = "\n".join(f"line {i}" for i in range(20)) + "\n"
    f = _commit_then_write(
        tmp_path, git_seed, "key.txt", filler + _pem(kind, body) + filler, filler + _pem(kind, new_body) + filler
    )

    with patch("kiro_crew.dashboard.handlers.files._sel", return_value=_mock_sel()):
        body_json = json.loads((await api_file_diff(_req(str(f)))).body)

    assert body_json["status"] == "modified"
    _assert_no_fragment(body_json, body + new_body)


@pytest.mark.asyncio
@requires_git
@pytest.mark.parametrize("shape", ["github", "aws"])
async def test_a_long_line_above_a_hunk_serves_no_token_text(tmp_path, git_seed, shape):
    """A long line above a hunk serves no part of a token it holds."""
    if shape == "github":
        # A GitHub token with a valid checksum: the redactor reads it bare.
        token, sep = github_classic(seed=342), " = "
    else:
        # A 40-char AWS secret is read under its key name; a bare run stays visible.
        token, sep = aws_secret(seed=343), " aws_secret_access_key = "
    line = "x" * (80 - len(sep) - 8) + sep + token
    assert token not in redact_credentials(line)[0], "fixture must be a shape the redactor masks"
    rows = [line] + [f"  row {i}" for i in range(30)]
    old = "\n".join(rows) + "\n"
    f = _commit_then_write(tmp_path, git_seed, "cfg.txt", old, old.replace("  row 20\n", "  row 20 edited\n"))

    with patch("kiro_crew.dashboard.handlers.files._sel", return_value=_mock_sel()):
        body = json.loads((await api_file_diff(_req(str(f)))).body)

    assert body["status"] == "modified"
    assert "row 20 edited" in body["diff"]
    _assert_no_fragment(body, [token])


@pytest.mark.asyncio
@requires_git
async def test_an_untracked_key_is_masked_whole(tmp_path, git_seed):
    """The untracked branch diffs the masked body too, not git's raw patch."""
    import random
    rng = random.Random("untracked")
    _git_repo(tmp_path, git_seed)
    (tmp_path / "init.txt").write_text("x")
    _git(tmp_path, "add", "init.txt")
    _git(tmp_path, "commit", "-m", "init")
    body = [_noise(rng, _B64, 64) for _ in range(10)]
    f = tmp_path / "new.pem"
    f.write_text(_pem("RSA", body))

    with patch("kiro_crew.dashboard.handlers.files._sel", return_value=_mock_sel()):
        resp = json.loads((await api_file_diff(_req(str(f)))).body)

    assert resp["status"] == "untracked"
    assert resp["diff"].startswith("diff --git")
    assert "--- /dev/null" in resp["diff"]
    _assert_no_fragment(resp, body)


@pytest.mark.asyncio
@requires_git
async def test_a_failed_masked_diff_serves_no_patch(tmp_path, git_seed):
    """If diffing the masked bodies fails, the raw patch is never the fallback."""
    f = _commit_then_write(tmp_path, git_seed, "a.txt", "one\n", "two\n")
    orig_run = subprocess.run

    def failing_no_index(cmd, **kwargs):
        if "--no-index" in cmd:
            return subprocess.CompletedProcess(cmd, returncode=2, stdout="", stderr="boom")
        return orig_run(cmd, **kwargs)

    with patch("kiro_crew.dashboard.handlers.files._sel", return_value=_mock_sel()), \
         patch("kiro_crew.dashboard.handlers.files.subprocess.run", side_effect=failing_no_index):
        body = json.loads((await api_file_diff(_req(str(f)))).body)

    assert body["status"] == "error"
    assert body["diff"] == ""


@pytest.mark.asyncio
@requires_git
async def test_a_refused_checked_open_serves_no_patch(tmp_path, git_seed):
    """The working file is read through the checked, no-follow open.

    A refusal there (a path swapped for a link after the first check) ends in
    ``error`` with no patch, never in a plain read of whatever is there now.
    """
    f = _commit_then_write(tmp_path, git_seed, "a.txt", "one\n", "two\n")
    denied = files_mod._OpenDenied("symlink_refused", str(f))

    with patch("kiro_crew.dashboard.handlers.files._sel", return_value=_mock_sel()), \
         patch("kiro_crew.dashboard.handlers.files._open_checked_file", return_value=denied) as opened:
        body = json.loads((await api_file_diff(_req(str(f)))).body)

    opened.assert_called_once()
    assert body["status"] == "error"
    assert body["diff"] == ""


@pytest.mark.asyncio
@requires_git
async def test_a_crlf_file_diffs_only_the_edited_line(tmp_path, git_seed):
    """HEAD comes through git's text-mode stdout, so the file is read the same way."""
    _git_repo(tmp_path, git_seed)
    f = tmp_path / "win.txt"
    f.write_bytes(b"a\r\nb\r\nc\r\n")
    _git(tmp_path, "-c", "core.autocrlf=false", "add", "win.txt")
    _git(tmp_path, "commit", "-m", "init")
    f.write_bytes(b"a\r\nB\r\nc\r\n")

    with patch("kiro_crew.dashboard.handlers.files._sel", return_value=_mock_sel()):
        body = json.loads((await api_file_diff(_req(str(f)))).body)

    changed = [ln for ln in body["diff"].splitlines() if ln[:1] in "+-" and not ln.startswith(("+++", "---"))]
    assert changed == ["-b", "+B"]


@pytest.mark.asyncio
@requires_git
async def test_a_form_feed_line_stays_one_patch_line(tmp_path, git_seed):
    """Only "\\n" ends a patch line; a form feed inside one does not split it."""
    f = _commit_then_write(tmp_path, git_seed, "ff.txt", "a\n\x0cb\nc\n", "a\n\x0cb\nC\n")

    with patch("kiro_crew.dashboard.handlers.files._sel", return_value=_mock_sel()):
        body = json.loads((await api_file_diff(_req(str(f)))).body)

    lines = body["diff"].split("\n")
    first = next(i for i, ln in enumerate(lines) if ln.startswith("@@"))
    assert lines[first + 1:] == [" a", " \x0cb", "-c", "+C"]


@pytest.mark.asyncio
@requires_git
@pytest.mark.parametrize("name", ["sub/f.txt", "a/b/f.txt"])
async def test_a_subfolder_file_keeps_its_baseline_with_windows_separators(
    tmp_path, git_seed, monkeypatch, name
):
    """``HEAD:sub\\f.txt`` made git exit 128, so the file showed as wholly added.

    Driven through ``ntpath``'s ``relpath`` and separator so the Windows spelling
    is asserted on every platform. Those are the stdlib's own, and the cached
    ``safe.directory`` read runs git from ``os.sep``, so it caches into a throwaway.
    """
    (tmp_path / name).parent.mkdir(parents=True)
    f = _commit_then_write(tmp_path, git_seed, name, "a\nb\n", "a\nB\n")
    monkeypatch.setattr(update_governance, "_safe_directory_cache", {})
    monkeypatch.setattr(files_mod.os, "sep", ntpath.sep)
    monkeypatch.setattr(files_mod.os.path, "relpath", ntpath.relpath)

    with patch("kiro_crew.dashboard.handlers.files._sel", return_value=_mock_sel()):
        body = json.loads((await api_file_diff(_req(str(f)))).body)

    assert body["status"] == "modified"
    assert body["original"] == "a\nb\n"
    changed = [ln for ln in body["diff"].splitlines() if ln[:1] in "+-"]
    assert changed == [f"--- a/{name}", f"+++ b/{name}", "-b", "+B"]


@pytest.mark.asyncio
@requires_git
@pytest.mark.parametrize("tracked", [False, True])
async def test_binary_diff_does_not_open_working_file(tmp_path, git_seed, monkeypatch, tracked):
    """Binary changes keep a redacted summary without opening the working body."""
    name = "fixture-name.bin"
    if tracked:
        f = _commit_then_write(tmp_path, git_seed, name, "old\0", "new\0")
    else:
        _git_repo(tmp_path, git_seed)
        f = tmp_path / name
    f.write_bytes(b"new\0" * 16)
    monkeypatch.setattr(files_mod, "_FILE_DIFF_MAX_BYTES", 8)
    monkeypatch.setattr(files_mod, "redact", lambda text: text.replace(name, "masked.bin"))

    with patch.object(files_mod, "_sel", return_value=_mock_sel()), \
         patch.object(files_mod, "_open_checked_file") as opened:
        body = json.loads((await api_file_diff(_req(str(f)))).body)

    opened.assert_not_called()
    assert body["status"] == ("modified" if tracked else "untracked")
    assert body["diff"] == (
        "diff --git a/masked.bin b/masked.bin\n"
        "Binary files a/masked.bin and b/masked.bin differ"
    )


@pytest.mark.asyncio
@requires_git
@pytest.mark.parametrize("source", ["untracked", "working", "head"])
@pytest.mark.parametrize("size", [8, 9])
async def test_text_diff_size_bound(tmp_path, git_seed, monkeypatch, source, size):
    """Whole bodies at the byte cap work; overflow is never redacted as a prefix."""
    cap = 8
    monkeypatch.setattr(files_mod, "_FILE_DIFF_MAX_BYTES", cap)
    text = "x" * size
    if source == "untracked":
        _git_repo(tmp_path, git_seed)
        f = tmp_path / "text.txt"
        f.write_text(text, encoding="utf-8")
    else:
        old, new = (text, "new\n") if source == "head" else ("old\n", text)
        f = _commit_then_write(tmp_path, git_seed, "text.txt", old, new)

    with patch.object(files_mod, "_sel", return_value=_mock_sel()), \
         patch.object(files_mod, "redact", wraps=files_mod.redact) as redacted:
        body = json.loads((await api_file_diff(_req(str(f)))).body)

    if size > cap and source != "head":
        assert body["status"] == "error"
        assert body["diff"] == ""
        assert all(call.args[0] not in (text, text[:cap]) for call in redacted.call_args_list)
    elif source == "head":
        # The cap bounds the working-file read only. HEAD is redacted whole,
        # as on main, and is never cut to a prefix before redaction.
        assert body["status"] == "modified"
        assert body["original"] == text
        assert text in body["diff"]
        assert all(call.args[0] != text[:cap] for call in redacted.call_args_list if size > cap)
    else:
        assert body["status"] == ("untracked" if source == "untracked" else "modified")
        assert text in body["diff"]


@pytest.mark.asyncio
@requires_git
async def test_unchanged_file_over_the_cap_is_clean(tmp_path, git_seed, monkeypatch):
    """The size bound guards the masked text diff only, not the clean verdict."""
    monkeypatch.setattr(files_mod, "_FILE_DIFF_MAX_BYTES", 8)
    text = "x" * 32 + "\n"
    f = _commit_then_write(tmp_path, git_seed, "text.txt", text, text)

    with patch.object(files_mod, "_sel", return_value=_mock_sel()):
        body = json.loads((await api_file_diff(_req(str(f)))).body)

    assert body["status"] == "clean"
    assert body["diff"] == ""
    assert body["original"] == text


@pytest.mark.asyncio
@requires_git
async def test_changed_binary_with_head_over_the_cap_keeps_the_summary(tmp_path, git_seed, monkeypatch):
    """A large committed binary still gets its summary, not an error."""
    name = "fixture-name.bin"
    f = _commit_then_write(tmp_path, git_seed, name, "old\0" * 16, "new\0")
    monkeypatch.setattr(files_mod, "_FILE_DIFF_MAX_BYTES", 8)
    monkeypatch.setattr(files_mod, "redact", lambda text: text.replace(name, "masked.bin"))

    with patch.object(files_mod, "_sel", return_value=_mock_sel()), \
         patch.object(files_mod, "_open_checked_file") as opened:
        body = json.loads((await api_file_diff(_req(str(f)))).body)

    opened.assert_not_called()
    assert body["status"] == "modified"
    assert body["diff"] == (
        "diff --git a/masked.bin b/masked.bin\n"
        "Binary files a/masked.bin and b/masked.bin differ"
    )
