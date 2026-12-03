"""Tests for the file-explorer builtin app backend (server.py).

Covers path safety, sensitive path blocking, directory listing, file reading,
search, git status parsing, and HTTP handler routing. Targets ≥60% new line
coverage for Coverlay.
"""

import os
import tempfile
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch
from urllib.parse import urlencode

import pytest

from kiro_crew.apps.builtins.file_explorer import server
from kiro_crew.sandbox import SandboxUnavailableError


def _can_create_symlink() -> bool:
    """Whether this host lets the test process create a directory symlink."""
    with tempfile.TemporaryDirectory() as tmp:
        target = os.path.join(tmp, "target")
        os.mkdir(target)
        try:
            os.symlink(target, os.path.join(tmp, "link"))
        except (OSError, NotImplementedError, AttributeError):
            return False
        return True


# Defined here rather than imported from core's test/conftest.py: the app's tests
# carry no import from core's test tree, and a bare ``conftest`` import resolves
# to the rootdir conftest under mypy, which has no such marker.
requires_symlinks = pytest.mark.skipif(
    not _can_create_symlink(),
    reason="creating a symlink needs SeCreateSymbolicLinkPrivilege on Windows",
)


@pytest.fixture
def tmp_tree(tmp_path):
    """Create a temp directory tree for testing."""
    (tmp_path / "file.txt").write_text("hello world")
    (tmp_path / "code.py").write_text("print('hi')\n")
    (tmp_path / "image.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 100)
    (tmp_path / "subdir").mkdir()
    (tmp_path / "subdir" / "nested.md").write_text("# Title\n")
    (tmp_path / ".ssh").mkdir()
    (tmp_path / ".ssh" / "id_rsa").write_text("PRIVATE KEY")
    (tmp_path / ".git").mkdir()
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "pkg.js").write_text("module")
    return tmp_path


@pytest.fixture(autouse=True)
def patch_allowed_roots(tmp_tree):
    """Allow the tmp_path in ALLOWED_ROOTS and mock security/sel functions."""

    def mock_is_sensitive(path_str):
        """Check sensitive dirs by path component (excluding .kirocrew which is handled
        granularly)."""
        parts = Path(path_str).parts
        return any(s in parts for s in server.SENSITIVE_DIRS)

    def mock_wrap_argv(argv, mode="auto"):
        return argv, None

    with patch.object(server, "ALLOWED_ROOTS", [tmp_tree]):
        with patch.object(server, "_HOME", tmp_tree):
            with patch.object(server, "is_sensitive_path", mock_is_sensitive):
                with patch.object(server, "sel", MagicMock()):
                    with patch.object(server, "wrap_argv", mock_wrap_argv):
                        yield


class TestPathSafety:
    def test_expand_empty_raises(self):
        with pytest.raises(server.PathError, match="path is required"):
            server._expand("")

    def test_expand_resolves_path(self, tmp_tree):
        p = server._expand(str(tmp_tree / "file.txt"))
        assert p == tmp_tree / "file.txt"

    def test_safe_path_allowed(self, tmp_tree):
        p = server._safe_path(str(tmp_tree / "file.txt"))
        assert p == tmp_tree / "file.txt"

    def test_safe_path_outside_denied(self, tmp_tree):
        with pytest.raises(server.PathError) as exc_info:
            server._safe_path("/etc/passwd")
        assert exc_info.value.status == 403

    def test_safe_path_not_found(self, tmp_tree):
        with pytest.raises(server.PathError) as exc_info:
            server._safe_path(str(tmp_tree / "nonexistent"))
        assert exc_info.value.status == 404

    def test_safe_path_sensitive_blocked(self, tmp_tree):
        with pytest.raises(server.PathError) as exc_info:
            server._safe_path(str(tmp_tree / ".ssh" / "id_rsa"))
        assert exc_info.value.status == 403


class TestIsSensitive:
    def test_ssh_is_sensitive(self, tmp_tree):
        assert server._is_sensitive(tmp_tree / ".ssh" / "id_rsa") is True

    def test_aws_is_sensitive(self, tmp_tree):
        assert server._is_sensitive(Path("/home/otheruser/.aws/credentials")) is True

    def test_kirocrew_is_sensitive(self, tmp_tree):
        assert server._is_sensitive(tmp_tree / ".kirocrew" / ".env") is True

    def test_crew_home_nonsafe_file_is_sensitive(self, tmp_tree):
        # config.json (Slack tokens) is NOT a safe subdir → blocked under both
        # crew-home spellings.
        assert server._is_sensitive(tmp_tree / ".kiro" / "crew" / "config.json") is True
        assert server._is_sensitive(tmp_tree / ".kirocrew" / "config.json") is True

    def test_crew_home_marker_match_is_case_insensitive(self, tmp_tree):
        # SECURITY regression: on a case-INSENSITIVE filesystem (macOS/Windows)
        # ~/.KIRO/crew/config.json opens the same inode as ~/.kiro/crew but
        # Path.resolve() keeps the typed case. A case-SENSITIVE marker match would
        # let the uppercase path slip past deny-by-default and leak the crew
        # home's non-keystone files (config.json Slack tokens, sessions, PII).
        # _crew_home_index must casefold both sides so all spellings are blocked.
        for variant in (
            tmp_tree / ".KIRO" / "crew" / "config.json",
            tmp_tree / ".kiro" / "CREW" / "config.json",
            tmp_tree / ".KiRo" / "CrEw" / "sessions" / "s.json",
            tmp_tree / ".KIROCREW" / "config.json",
        ):
            assert server._is_sensitive(variant) is True, variant

    def test_crew_home_safe_subdir_still_allowed(self, tmp_tree):
        # The fix must not over-block: a genuine safe subdir stays accessible.
        assert server._is_sensitive(tmp_tree / ".kiro" / "crew" / "workspace" / "a.txt") is False

    # A synthetic absolute base whose own parts contain no crew-home marker, so
    # the crew-home policy keys on the ``.kiro/crew`` (or ``.kirocrew``) segment
    # written into each case rather than on an incidental marker in the prefix.
    # (``tmp_path`` can itself live under the real data home, which would make the
    # FIRST marker match win on the prefix -- the same reason the crew-home cases
    # above build from it only when the prefix is marker-free.)
    _CREW_BASE = Path("/synthetic-home")

    @pytest.mark.parametrize(
        "relpath",
        (
            ".kiro/crew/members/atlas/drafts/note.md",
            ".kiro/crew/members/atlas/briefing.md",
            ".kiro/crew/members/atlas/activity.jsonl",
            ".kiro/crew/members/atlas/welcome_owed.json",
            ".kirocrew/members/atlas/drafts/note.md",
        ),
    )
    def test_member_space_files_are_accessible(self, relpath):
        """A crewmate's own non-secret working files open in the file explorer.

        The chat file preview already opens these (its gate is the sensitive-path
        list, which names nothing under ``members/``); before ``members`` was in
        ``_KIROCREW_SAFE_SUBDIRS`` the explorer refused the same file as a
        sensitive path. These are the only kinds of file a member space holds: an
        activity log, a first-welcome marker, the self-briefing, and agent-written
        notes/drafts -- no credential, token, session or database.
        """
        assert server._is_sensitive(self._CREW_BASE / relpath) is False, relpath

    @pytest.mark.parametrize(
        "relpath",
        (
            # Per-crewmate rules, goals and DM bindings -- a SIBLING of members/.
            "member-records/atlas/rules.json",
            "member-records/atlas/goals.json",
            # Retained V1 member-memory bindings (hold a raw session key).
            "member-memory-bindings/sessions/abc/binding.json",
            # Managed memory stores.
            "memory_stores/atlas/memory.db",
            # The data-home root and an unlisted leaf stay refused as before.
            "config.json",
            "sessions.db",
        ),
    )
    def test_secret_siblings_of_members_stay_refused(self, relpath):
        """Admitting ``members`` must not reach the secret-holding leaves beside it.

        The member secrets live in SIBLING directories of ``members/`` under the
        data home, each a name the deny-by-default crew-home policy never lists in
        ``_KIROCREW_SAFE_SUBDIRS`` (and the shared sensitive-path list denies them
        by name too). They are children of the data home, not of ``members/``, so
        the new allow-list entry does not reach them.
        """
        assert server._is_sensitive(self._CREW_BASE / ".kiro" / "crew" / relpath) is True, relpath
        assert server._is_sensitive(self._CREW_BASE / ".kirocrew" / relpath) is True, relpath

    def test_members_allowlist_does_not_fold_case(self):
        """``members`` is on the allow-list, which is deliberately case-SENSITIVE.

        Same direction-of-failure reasoning as the other safe subdirs: on a
        case-sensitive volume ``crew/Members`` is a different directory from the
        safe ``crew/members``, so the capitalised spelling stays refused.
        """
        assert server._is_safe_crew_subdir("members") is True
        assert server._is_safe_crew_subdir("Members") is False
        assert (
            server._is_sensitive(self._CREW_BASE / ".kiro" / "crew" / "Members" / "atlas" / "x.md")
            is True
        )

    def test_member_path_traversal_and_escape_still_refused(self):
        """A path that climbs out of members/ or whose root is NOT the crew home
        gets no pass from the new allow-list entry.

        ``_is_sensitive`` walks resolved path parts, so a ``..`` that lands on a
        secret sibling resolves to that sibling and is refused; a ``members``
        directory outside the crew home is not matched by the crew-home policy at
        all (and _safe_path's ALLOWED_ROOTS + resolve() is the traversal boundary).
        """
        # ../ out of a member space onto the fenced member-records sibling.
        escaped = (
            self._CREW_BASE
            / ".kiro"
            / "crew"
            / "members"
            / "atlas"
            / ".."
            / ".."
            / "member-records"
            / "x.json"
        )
        # os.path.normpath-style collapse without touching the filesystem.
        collapsed = Path(os.path.normpath(escaped))
        assert server._is_sensitive(collapsed) is True
        # A 'members' directory that is NOT under the crew home is not blessed by
        # the crew-home allow-list (it is just an ordinary directory here).
        assert server._is_sensitive(self._CREW_BASE / "members" / "atlas" / "note.md") is False

    @pytest.mark.parametrize(
        "relpath",
        (
            ".kube/admin.conf",
            ".KUBE/admin.conf",
            ".Kube/admin.conf",
            ".docker/contexts/tls/key.pem",
            ".DOCKER/contexts/tls/key.pem",
            ".ssh/id_rsa",
            ".SSH/id_rsa",
            ".aws/credentials",
            ".AWS/credentials",
            ".GnuPG/secring.gpg",
            ".NETRC",
        ),
    )
    def test_credential_dirs_are_blocked_in_any_letter_case(self, tmp_tree, relpath):
        """Same case-insensitive-volume reasoning as the crew-home marker above.

        `SENSITIVE_DIRS` was compared case-SENSITIVELY, so ``~/.KUBE/admin.conf``
        -- the same inode as ``~/.kube/admin.conf`` on macOS and Windows -- was
        served. ``.kube`` and ``.docker`` had no second gate to fall back on
        either: the shared `is_sensitive_path` fences the specific leaves
        ``.kube/config`` and ``.docker/config.json``, so a kubeconfig or a client
        key under any other name was reachable through an authenticated read.
        """
        assert server._is_sensitive(tmp_tree / relpath) is True, relpath

    def test_the_safe_subdir_allowlist_is_case_SENSITIVE(self, tmp_tree):
        """The allow-list must NOT fold case, unlike the deny-list beside it.

        The two point in opposite directions, so the same operation is safe on one and
        unsafe on the other. Folding a deny-list can only deny more; folding an
        allow-list can only allow more -- and on a case-sensitive filesystem
        ``crew/Skills`` is a genuinely different directory from the safe
        ``crew/skills``, so folding would hand out a path deny-by-default withholds.

        Erring the other way costs a spurious denial of a capitalised spelling on a
        case-insensitive volume, which is the correct direction for this list.
        """
        assert server._is_sensitive(tmp_tree / ".kiro" / "crew" / "Skills" / "s.md") is True
        assert server._is_sensitive(tmp_tree / ".kiro" / "crew" / "WORKSPACE" / "a.txt") is True
        # The exact spelling still resolves, which is what the allow-list is for.
        assert server._is_sensitive(tmp_tree / ".kiro" / "crew" / "skills" / "s.md") is False

    def test_sensitive_dir_predicate_is_the_single_lookup(self):
        """Pin the predicate itself: the call sites all route through it."""
        assert server._is_sensitive_dir_name(".kube")
        assert server._is_sensitive_dir_name(".KUBE")
        assert server._is_sensitive_dir_name(".Docker")
        assert not server._is_sensitive_dir_name("kube")
        assert not server._is_sensitive_dir_name("src")
        assert server._is_safe_crew_subdir("skills")
        # NOT folded: an allow-list that folds case grants a distinct directory on any
        # case-sensitive filesystem. See `_is_safe_crew_subdir`.
        assert not server._is_safe_crew_subdir("SKILLS")
        assert not server._is_safe_crew_subdir("Skills")
        assert not server._is_safe_crew_subdir("config.json")

    def test_crew_home_root_detection_case_insensitive(self, tmp_tree):
        assert server._is_crew_home_root(tmp_tree / ".KIRO" / "crew") is True
        assert server._is_crew_home_root(tmp_tree / ".kiro" / "crew") is True

    def test_regular_file_not_sensitive(self, tmp_tree):
        assert server._is_sensitive(tmp_tree / "file.txt") is False

    def test_subdir_not_sensitive(self, tmp_tree):
        assert server._is_sensitive(tmp_tree / "subdir" / "nested.md") is False


class TestMemberSpaceReadGateResolvesLinksAndTraversal:
    """The REAL read gate (`_safe_path`, which resolve()s before `_is_sensitive`)
    refuses a `..` climb or a symlink that lands on a fenced member sibling.

    Admitting ``members`` to the explorer's allow-list opens member working
    files; it must not become a hop to the secret-holding siblings beside them
    (``member-records/``, ``config.json``, ``sessions.db``). These assertions go
    through ``_safe_path`` -- the entry the HTTP read/list handlers use -- so the
    resolve() that collapses ``..`` and follows symlinks is the real one, not a
    lexical normpath in the test. They lock in refusal that already holds on main,
    so they are NOT red without the ``members`` change.

    The crew home is built under the autouse fixture's allowed root (``tmp_tree``)
    as ``.kirocrew/`` so the layout does not depend on where ``tmp_path`` lives,
    and ``ALLOWED_ROOTS``/``_HOME`` are already pointed at it by that fixture's
    monkeypatch (no bare ``monkeypatch.undo``).
    """

    @pytest.fixture
    def crew_layout(self, tmp_tree):
        """A real on-disk crew home: members/atlas/ beside a fenced member-records/."""
        crew = tmp_tree / ".kirocrew"
        member = crew / "members" / "atlas"
        member.mkdir(parents=True)
        (member / "note.md").write_text("a draft\n")
        records = crew / "member-records"
        records.mkdir(parents=True)
        (records / "x.json").write_text("{}")
        (crew / "config.json").write_text("{}")
        (crew / "sessions.db").write_bytes(b"\x00")
        return crew

    def test_member_file_opens_through_the_real_gate(self, crew_layout):
        # Baseline: the member working file itself opens via _safe_path (what the
        # ``members`` allow-list entry is for), so the refusals below are the gate
        # drawing a boundary, not refusing everything. Built under the allowed
        # root exactly as ``TestKirocrewGranularSensitive`` builds its safe-subdir
        # assertions (``tmp_tree / ".kirocrew"``), so no skip is needed.
        note = crew_layout / "members" / "atlas" / "note.md"
        p = server._safe_path(str(note))
        assert p == note

    def test_dotdot_climb_onto_member_records_is_refused(self, crew_layout):
        # resolve() inside _safe_path collapses the ``..`` to the fenced sibling.
        traversed = crew_layout / "members" / "atlas" / ".." / ".." / "member-records" / "x.json"
        with pytest.raises(server.PathError) as exc:
            server._safe_path(str(traversed))
        assert exc.value.status == 403

    @requires_symlinks
    def test_symlink_out_of_member_space_to_records_dir_is_refused(self, crew_layout):
        # members/atlas/link -> <crew>/member-records ; reading link/x.json must
        # resolve to the fenced sibling and be refused.
        link = crew_layout / "members" / "atlas" / "link"
        os.symlink(crew_layout / "member-records", link, target_is_directory=True)
        with pytest.raises(server.PathError) as exc:
            server._safe_path(str(link / "x.json"))
        assert exc.value.status == 403

    @requires_symlinks
    @pytest.mark.parametrize("secret", ("config.json", "sessions.db"))
    def test_file_symlink_to_crew_home_secret_is_refused(self, crew_layout, secret):
        # members/atlas/<secret>-link -> <crew>/<secret> ; following it must land
        # on the deny-by-default crew-home leaf and be refused.
        link = crew_layout / "members" / "atlas" / f"{secret}-link"
        os.symlink(crew_layout / secret, link)
        with pytest.raises(server.PathError) as exc:
            server._safe_path(str(link))
        assert exc.value.status == 403


class TestListDir:
    def test_lists_children(self, tmp_tree):
        entries, _ = server._list_dir(tmp_tree, depth=1, ignore=True)
        names = {e["name"] for e in entries}
        assert "file.txt" in names
        assert "subdir" in names

    def test_ignores_node_modules(self, tmp_tree):
        entries, _ = server._list_dir(tmp_tree, depth=1, ignore=True)
        names = {e["name"] for e in entries}
        assert "node_modules" not in names

    def test_ignores_sensitive_dirs(self, tmp_tree):
        entries, _ = server._list_dir(tmp_tree, depth=1, ignore=True)
        names = {e["name"] for e in entries}
        assert ".ssh" not in names

    def test_depth_2_includes_nested(self, tmp_tree):
        entries, _ = server._list_dir(tmp_tree, depth=2, ignore=True)
        subdir = next(e for e in entries if e["name"] == "subdir")
        assert "children" in subdir
        child_names = {c["name"] for c in subdir["children"]}
        assert "nested.md" in child_names

    def test_no_ignore_shows_all(self, tmp_tree):
        entries, _ = server._list_dir(tmp_tree, depth=1, ignore=False)
        names = {e["name"] for e in entries}
        assert "node_modules" in names

    def test_one_unreadable_sibling_does_not_collapse_listing(self, tmp_tree):
        """One child raising OSError/PermissionError during its stat must not
        abort the whole listing: readable siblings still list and the
        unreadable child degrades to a non-error node."""
        real_is_dir = Path.is_dir

        def boom(self, *args, **kwargs):
            if self.name == "file.txt":
                raise PermissionError(1, "Operation not permitted")
            return real_is_dir(self, *args, **kwargs)

        with patch.object(Path, "is_dir", boom):
            entries, _ = server._list_dir(tmp_tree, depth=1, ignore=True)

        # The listing did not collapse to a single error node.
        error_nodes = [e for e in entries if e.get("type") == "error"]
        assert not error_nodes, f"listing collapsed to error node(s): {entries!r}"
        # Readable siblings are still present.
        names = {e["name"] for e in entries}
        assert "code.py" in names
        assert "subdir" in names
        # The unreadable child is still listed (its stat failure degrades to a
        # "missing" node via _entry_meta rather than vanishing).
        assert "file.txt" in names

    def test_kirocrew_safe_children_survives_unreadable_sibling(self, tmp_tree):
        """A single unreadable child must not empty the crew-home safe-subdir
        list: the readable safe subdirs still return."""
        crew = tmp_tree / ".kiro" / "crew"
        (crew / "skills").mkdir(parents=True)
        (crew / "workspace").mkdir()
        real_is_dir = Path.is_dir

        def boom(self, *args, **kwargs):
            if self.name == "skills":
                raise PermissionError(1, "Operation not permitted")
            return real_is_dir(self, *args, **kwargs)

        with patch.object(Path, "is_dir", boom):
            out = server._kirocrew_safe_children(crew)

        names = {e["name"] for e in out}
        assert "workspace" in names  # readable safe subdir still listed


class TestFileHelpers:
    def test_file_kind_file(self, tmp_tree):
        assert server._file_kind(tmp_tree / "file.txt") == "file"

    def test_file_kind_dir(self, tmp_tree):
        assert server._file_kind(tmp_tree / "subdir") == "dir"

    def test_is_binary_file_png(self, tmp_tree):
        assert server._is_binary_file(tmp_tree / "image.png") is True

    def test_is_binary_file_text(self, tmp_tree):
        assert server._is_binary_file(tmp_tree / "file.txt") is False

    def test_guess_mime_md(self, tmp_tree):
        assert server._guess_mime(tmp_tree / "subdir" / "nested.md") == "text/markdown"

    def test_guess_mime_py(self, tmp_tree):
        mime = server._guess_mime(tmp_tree / "code.py")
        assert "python" in mime or "text" in mime

    def test_entry_meta_file(self, tmp_tree):
        meta = server._entry_meta(tmp_tree / "file.txt")
        assert meta["name"] == "file.txt"
        assert meta["type"] == "file"
        assert meta["size"] == 11

    def test_entry_meta_dir(self, tmp_tree):
        meta = server._entry_meta(tmp_tree / "subdir")
        assert meta["type"] == "dir"
        assert meta["size"] == 0


class TestGitStatus:
    def test_git_repo_root_found(self, tmp_tree):
        root = server._git_repo_root(tmp_tree / "subdir")
        assert root == tmp_tree

    def test_git_repo_root_not_found(self, tmp_path):
        # A path with NO .git in any parent returns None. Use an isolated tmp_path, NOT the
        # shared /tmp: some build hosts (incl. the brazil farm sandbox) have a stray .git on
        # the path above /tmp, and _git_repo_root walks to the filesystem root — an ambient
        # .git there legitimately defeats the premise. If one exists on this host's walk-up
        # path, skip (the _found test already proves the walk); else assert None.
        probe = tmp_path / "no_git_here"
        probe.mkdir()
        for cand in [probe, *probe.parents]:
            if (cand / ".git").exists():
                pytest.skip(
                    f"ambient .git on walk-up path ({cand}/.git) - premise not testable here"
                )
        assert server._git_repo_root(probe) is None

    def test_git_status_parsing(self, tmp_tree):
        """Test _git_status with a mocked spawn wrapper."""
        with patch.object(server, "run_limited") as mock_run:
            branch_result = MagicMock()
            branch_result.returncode = 0
            branch_result.stdout = "main\n"
            status_result = MagicMock()
            status_result.returncode = 0
            status_result.stdout = " M file.txt\x00?? new.py\x00"
            mock_run.side_effect = [branch_result, status_result]

            result = server._git_status(tmp_tree)
            assert result["branch"] == "main"
            assert result["statuses"]["file.txt"] == "M"
            assert result["statuses"]["new.py"] == "??"

    def test_git_copy_entries_handled(self, tmp_tree):
        """Test that C (copy) entries skip the source path."""
        with patch.object(server, "run_limited") as mock_run:
            branch_result = MagicMock()
            branch_result.returncode = 0
            branch_result.stdout = "main\n"
            status_result = MagicMock()
            status_result.returncode = 0
            # C100 dest.txt\x00src.txt\x00M other.txt\x00
            status_result.stdout = "C  dest.txt\x00src.txt\x00 M other.txt\x00"
            mock_run.side_effect = [branch_result, status_result]

            result = server._git_status(tmp_tree)
            assert "dest.txt" in result["statuses"]
            assert "other.txt" in result["statuses"]


class TestSearch:
    def test_search_python_finds_match(self, tmp_tree):
        results = server._search_python(tmp_tree, "hello", "", "")
        assert len(results) == 1
        assert results[0]["file"].endswith("file.txt")
        assert results[0]["line"] == 1

    def test_search_python_no_match(self, tmp_tree):
        results = server._search_python(tmp_tree, "zzzznotfound", "", "")
        assert len(results) == 0

    def test_search_python_respects_include_glob(self, tmp_tree):
        results = server._search_python(tmp_tree, "print", "*.py", "")
        assert len(results) == 1
        assert results[0]["file"].endswith("code.py")

    def test_search_python_skips_binary(self, tmp_tree):
        results = server._search_python(tmp_tree, "PNG", "", "")
        assert len(results) == 0

    def test_search_python_skips_sensitive_dirs(self, tmp_tree):
        results = server._search_python(tmp_tree, "PRIVATE", "", "")
        assert len(results) == 0

    def test_search_empty_query(self, tmp_tree):
        results = server._search(tmp_tree, "", "", "")
        assert results == []

    def test_search_never_runs_an_rg_planted_in_the_agent_checkout(self, tmp_tree, monkeypatch):
        """The first ``rg`` on ``$PATH`` lives in a tree the agent writes: it must
        not run, and the python engine answers instead."""
        planted_dir = tmp_tree / "checkout" / "bin"
        planted_dir.mkdir(parents=True)
        planted = planted_dir / ("rg.exe" if os.name == "nt" else "rg")
        planted.write_text("#!/bin/sh\nexit 0\n")
        planted.chmod(0o755)
        monkeypatch.setenv("PATH", str(planted_dir))
        monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(tmp_tree / "checkout"))
        spawned: list = []

        def fake_run(argv, **kwargs):
            spawned.append(list(argv))
            return MagicMock(stdout="", returncode=1)

        monkeypatch.setattr(server, "run_limited", fake_run)

        results = server._search(tmp_tree, "hello", "", "")

        assert spawned == []
        assert [Path(r["file"]).name for r in results] == ["file.txt"]

    def test_search_rg_passes_the_query_on_stdin_not_argv(self, tmp_tree, monkeypatch):
        """Another account can read a child's argv, so the typed query rides on
        stdin; ``--file`` reads it line by line, so a multi-line query spawns nothing."""
        calls: list = []

        def fake_run(argv, **kwargs):
            calls.append((list(argv), kwargs))
            return MagicMock(stdout="", returncode=1)

        monkeypatch.setattr(server, "cgroup_scope_argv", lambda argv: argv)
        monkeypatch.setattr(server, "run_limited", fake_run)
        monkeypatch.setattr(server, "_rg_executable", lambda: "/usr/bin/rg")

        server._search(tmp_tree, "s3cret-needle", "", "")
        server._search(tmp_tree, "two\nlines", "", "")

        assert len(calls) == 1
        argv, kwargs = calls[0]
        assert argv[0] == "/usr/bin/rg"
        assert not [a for a in argv if "s3cret-needle" in a]
        assert argv[-4:] == ["--file", "-", "--", str(tmp_tree)]
        assert kwargs["input"] == "s3cret-needle\n"

    def test_search_falls_back_to_python_when_sandbox_unavailable(self, tmp_tree):
        """Same host condition as the git-status 503: the rg spawn cannot be
        sandboxed, so _search must degrade to the python engine -- the same
        degradation it already applies to OSError -- instead of letting
        SandboxUnavailableError (a RuntimeError) escape and 500 the route."""

        def _no_backend(argv, mode="auto"):
            raise SandboxUnavailableError(
                "Sandbox backend unavailable and allow_unsandboxed_exec is not set.",
                kind="no_backend",
                detail="unshare(CLONE_NEWUSER) failed with errno 1 (EPERM)",
                remedy="enable_user_namespaces",
            )

        with patch.object(server, "wrap_argv", _no_backend):
            results = server._search(tmp_tree, "hello", "", "")
        assert len(results) == 1
        assert results[0]["file"].endswith("file.txt")
        assert results[0]["line"] == 1


class TestSearchTccPruning:
    """macOS TCC: a search rooted at the bare ``$HOME`` must not descend into the
    gated top-level folders. Recursing into ``~/Pictures`` (the Photos library)
    or ``~/Music`` (the media library) makes macOS pop a per-folder consent
    dialog -- once for the bundled ``rg`` binary and again for the Python
    fallback, which is why the same folder gets prompted more than once. A search
    rooted AT such a folder (root != ``$HOME``) is deliberate and stays fully
    searched. Off macOS the prune is a no-op.
    """

    @staticmethod
    def _home_ctx(tmp_tree):
        # expanduser("~") reads $HOME on POSIX and %USERPROFILE% on Windows;
        # pin both so the "is root the home directory" test in platform_compat
        # fires on every CI shard.
        return patch.dict(
            os.environ,
            {"HOME": str(tmp_tree), "USERPROFILE": str(tmp_tree)},
            clear=False,
        )

    def test_python_fallback_prunes_gated_dirs_at_home(self, tmp_tree):
        for name in ("Pictures", "Music", "Downloads"):
            (tmp_tree / name).mkdir()
            (tmp_tree / name / "note.txt").write_text("needle here")
        (tmp_tree / "code").mkdir()
        (tmp_tree / "code" / "keep.txt").write_text("needle here")
        with patch.object(server.platform_compat, "IS_MACOS", True), self._home_ctx(tmp_tree):
            results = server._search_python(tmp_tree, "needle", "", "")
        names = {Path(r["file"]).name for r in results}
        assert "keep.txt" in names, "a non-gated top-level dir must still be searched"
        assert "note.txt" not in names, "Pictures/Music/Downloads must not be descended"

    def test_python_fallback_scoped_gated_dir_is_searched(self, tmp_tree):
        music = tmp_tree / "Music"
        music.mkdir()
        (music / "note.txt").write_text("needle here")
        # root == ~/Music (NOT $HOME) -> deliberate navigation, searched in full.
        with patch.object(server.platform_compat, "IS_MACOS", True), self._home_ctx(tmp_tree):
            results = server._search_python(music, "needle", "", "")
        assert any(Path(r["file"]).name == "note.txt" for r in results)

    def test_python_fallback_no_prune_off_macos(self, tmp_tree):
        (tmp_tree / "Music").mkdir()
        (tmp_tree / "Music" / "note.txt").write_text("needle here")
        with patch.object(server.platform_compat, "IS_MACOS", False), self._home_ctx(tmp_tree):
            results = server._search_python(tmp_tree, "needle", "", "")
        assert any(Path(r["file"]).name == "note.txt" for r in results)

    def _capture_rg_cmd(self, root, home):
        captured: dict = {}

        def fake_run(cmd, *a, **k):
            captured["cmd"] = list(cmd)
            return MagicMock(stdout="", returncode=0)

        with (
            patch.object(server.platform_compat, "IS_MACOS", True),
            self._home_ctx(home),
            patch.object(server, "cgroup_scope_argv", lambda argv: argv),
            patch.object(server, "run_limited", fake_run),
        ):
            server._search_rg(root, "needle", "", "", "rg")
        return captured["cmd"]

    def test_rg_excludes_gated_dirs_at_home(self, tmp_tree):
        cmd = self._capture_rg_cmd(tmp_tree, tmp_tree)
        assert "!/Pictures" in cmd
        assert "!/Music" in cmd

    def test_rg_no_tcc_globs_for_scoped_root(self, tmp_tree):
        music = tmp_tree / "Music"
        music.mkdir()
        # HOME is tmp_tree; the search root is ~/Music, so it is NOT home.
        cmd = self._capture_rg_cmd(music, tmp_tree)
        assert "!/Music" not in cmd
        assert "!/Pictures" not in cmd


class TestSelAudit:
    def test_sel_audit_calls_sel(self, tmp_tree):
        mock_sel_instance = MagicMock()
        mock_sel = MagicMock(return_value=mock_sel_instance)
        with patch.object(server, "sel", mock_sel):
            server._sel_audit("file_read", "/tmp/test")
            mock_sel_instance.log_api_access.assert_called_once()


class TestHTTPHandler:
    """Test the HTTP handler routing via a minimal mock."""

    def _make_request(self, path):
        """Create a mock handler and dispatch a GET request."""
        # ``Any``: the stub replaces ``_json`` and parks replies on ``responses``,
        # which shadows the base handler's status-phrase table.
        handler: Any = server.FileExplorerHandler.__new__(server.FileExplorerHandler)
        handler.path = path
        handler.responses = []

        def mock_json(code, payload):
            handler.responses.append((code, payload))

        handler._json = mock_json
        try:
            handler._dispatch("GET")
        except server.PathError as exc:
            handler._json(exc.status, {"error": str(exc)})
        return handler.responses

    def test_health_endpoint(self, tmp_tree):
        responses = self._make_request("/health")
        assert len(responses) == 1
        code, body = responses[0]
        assert code == 200
        assert body["status"] == "ok"

    def test_health_reports_home_dir(self, tmp_tree):
        """Health payload carries the resolved home dir so the frontend can
        open there by default instead of guessing from allowedRoots (the old
        heuristic picked /opt on macOS)."""
        responses = self._make_request("/health")
        code, body = responses[0]
        assert code == 200
        assert body["home"] == str(tmp_tree)
        assert body["home"] in body["allowedRoots"]

    def test_allowed_roots_order_is_deterministic_home_first(self, tmp_path):
        """_compute_allowed_roots must preserve insertion order (home first) —
        the frontend falls back to roots[0], so a set-based dedupe would make
        the default root random across restarts."""
        home = tmp_path / "home-dir"
        tmp = tmp_path / "tmp-dir"
        for d in (home, tmp):
            d.mkdir()
        roots = server._compute_allowed_roots(home, tmp)
        assert roots[0] == home
        assert roots[1] == tmp
        # Dedupe keeps first occurrence: home==tmp collapses to one entry.
        same = server._compute_allowed_roots(home, home)
        assert same[0] == home
        assert same.count(home) == 1

    def test_resolve_endpoint(self, tmp_tree):
        responses = self._make_request("/resolve?" + urlencode({"path": f"{tmp_tree}/file.txt"}))
        assert responses[0][0] == 200
        assert responses[0][1]["exists"] is True

    def test_tree_endpoint(self, tmp_tree):
        responses = self._make_request("/tree?" + urlencode({"path": str(tmp_tree), "depth": "1"}))
        assert responses[0][0] == 200
        assert "entries" in responses[0][1]

    def test_read_endpoint(self, tmp_tree):
        responses = self._make_request("/read?" + urlencode({"path": f"{tmp_tree}/file.txt"}))
        assert responses[0][0] == 200
        assert responses[0][1]["content"] == "hello world"

    def test_read_sensitive_blocked(self, tmp_tree):
        responses = self._make_request("/read?" + urlencode({"path": f"{tmp_tree}/.ssh/id_rsa"}))
        assert responses[0][0] == 403

    def test_git_status_sandbox_unavailable(self, tmp_tree):
        """No sandbox backend (``unshare`` EPERM) and
        ``agent.sandbox_allow_unsandboxed_exec`` unset: wrap_argv raises
        SandboxUnavailableError, which subclasses RuntimeError -- neither of
        _git_status's ``except (OSError, subprocess.TimeoutExpired)`` clauses
        catches it, so the route died as a bare 500 and the Files view showed
        "Failed to load". Answer the typed 503 the chat path already renders
        for this exact condition: a machine-readable code plus the probe
        detail and remedy the exception itself carries."""

        def _no_backend(argv, mode="auto"):
            raise SandboxUnavailableError(
                "Sandbox backend unavailable and allow_unsandboxed_exec is not set.",
                kind="no_backend",
                detail="unshare(CLONE_NEWUSER) failed with errno 1 (EPERM)",
                remedy="enable_user_namespaces",
            )

        with patch.object(server, "wrap_argv", _no_backend):
            responses = self._make_request("/git-status?" + urlencode({"path": str(tmp_tree)}))
        assert len(responses) == 1
        code, body = responses[0]
        assert code == 503
        assert body["code"] == "sandbox_unavailable"
        assert "unshare(CLONE_NEWUSER)" in body["detail"]
        assert body["remedy"] == "enable_user_namespaces"

    def test_search_endpoint(self, tmp_tree):
        responses = self._make_request(
            "/search?" + urlencode({"path": str(tmp_tree), "q": "hello"})
        )
        assert responses[0][0] == 200
        assert len(responses[0][1]["results"]) == 1

    def test_search_reports_python_engine_when_rg_on_path_is_refused(self, tmp_tree):
        """An ``rg`` on ``$PATH`` that fails the provenance check is not run, so
        the reply must say "python" (the UI's slow-path notice keys off it)."""
        real_which = server.shutil.which

        def refuse(path):
            raise ValueError("not a vetted install")

        with (
            patch.object(
                server.shutil,
                "which",
                lambda name, *a, **k: "/planted/rg" if name == "rg" else real_which(name, *a, **k),
            ),
            patch.object(server, "validate_provider_executable", refuse),
        ):
            for q in ("hello", ""):
                responses = self._make_request(
                    "/search?" + urlencode({"path": str(tmp_tree), "q": q})
                )
                code, body = responses[0]
                assert code == 200
                assert body["engine"] == "python", body
            health = self._make_request("/health")
        assert health[0][1]["rg"] is False

    def _search_capped(self, root, files):
        """Search ``root`` for "needle" with the result cap patched to 2."""
        root.mkdir()
        for name in files:
            (root / name).write_text("needle here\n")
        with (
            patch.object(server, "_rg_executable", lambda: None),
            patch.object(server, "MAX_SEARCH_RESULTS", 2),
        ):
            return self._make_request("/search?" + urlencode({"path": str(root), "q": "needle"}))

    def test_search_not_truncated_when_matches_exactly_fill_cap(self, tmp_tree):
        """Exactly MAX_SEARCH_RESULTS matches means nothing was cut off, so the
        reply must not say ``truncated`` (the UI turns that into "capped")."""
        responses = self._search_capped(tmp_tree / "exact", ["a.txt", "b.txt"])
        code, body = responses[0]
        assert code == 200
        assert len(body["results"]) == 2
        assert body["truncated"] is False, body

    def test_search_truncated_and_trimmed_when_matches_exceed_cap(self, tmp_tree):
        """One match past the cap: the reply is cut to the cap and says so."""
        responses = self._search_capped(tmp_tree / "over", ["a.txt", "b.txt", "c.txt"])
        code, body = responses[0]
        assert code == 200
        assert len(body["results"]) == 2
        assert body["truncated"] is True, body

    def test_complete_endpoint(self, tmp_tree):
        responses = self._make_request("/complete?" + urlencode({"path": f"{tmp_tree}/"}))
        assert responses[0][0] == 200
        names = {e["name"] for e in responses[0][1]["entries"]}
        assert "file.txt" not in names  # kind=dir by default
        assert "subdir" in names

    def test_complete_survives_unreadable_sibling(self, tmp_tree):
        """One unreadable child must not empty the completion list: the
        readable directories still complete."""
        real_is_dir = Path.is_dir

        def boom(self, *args, **kwargs):
            if self.name == ".ssh":
                raise PermissionError(1, "Operation not permitted")
            return real_is_dir(self, *args, **kwargs)

        with patch.object(Path, "is_dir", boom):
            responses = self._make_request(
                "/complete?" + urlencode({"path": f"{tmp_tree}/", "kind": "dir"})
            )
        assert responses[0][0] == 200
        names = {e["name"] for e in responses[0][1]["entries"]}
        assert "subdir" in names  # readable dir still completes

    def test_complete_bare_allowed_root_matches_trailing_slash(self, tmp_tree):
        """A bare allowed-root path (no trailing slash) must complete exactly
        like the trailing-slash form instead of reducing to its parent — which
        is legitimately outside the allow-list — and 403ing (issue regression:
        the path bar sends the bare home path on first load)."""
        bare = self._make_request("/complete?" + urlencode({"path": str(tmp_tree)}))
        slashed = self._make_request("/complete?" + urlencode({"path": f"{tmp_tree}/"}))
        assert bare[0][0] == 200
        assert slashed[0][0] == 200
        assert bare[0][1]["entries"] == slashed[0][1]["entries"]
        assert bare[0][1]["prefix"] == ""
        assert bare[0][1]["parent"] == str(tmp_tree)

    def test_complete_partial_name_still_prefix_matches(self, tmp_tree):
        """A partial name inside an allowed dir keeps the dirname+prefix split
        (the bare-directory normalization must not swallow it)."""
        responses = self._make_request("/complete?" + urlencode({"path": f"{tmp_tree}/sub"}))
        assert responses[0][0] == 200
        body = responses[0][1]
        assert body["prefix"] == "sub"
        names = {e["name"] for e in body["entries"]}
        assert names == {"subdir"}

    def test_complete_bare_inner_directory_still_prefix_matches(self, tmp_tree):
        """A bare EXISTING directory below a root keeps the documented
        no-trailing-slash contract (prefix-match against siblings) — the
        bare-directory normalization applies only when the dirname parent is
        outside the allowed roots, which only a root itself can be."""
        responses = self._make_request("/complete?" + urlencode({"path": f"{tmp_tree}/subdir"}))
        assert responses[0][0] == 200
        body = responses[0][1]
        assert body["parent"] == str(tmp_tree)
        assert body["prefix"] == "subdir"
        names = {e["name"] for e in body["entries"]}
        assert names == {"subdir"}

    def test_complete_outside_allowed_roots_403(self, tmp_tree):
        """A directory genuinely outside the allowed roots still 403s even
        when it exists: the fix normalizes the input, it does not widen the
        allow-list."""
        outside = tmp_tree.parent
        responses = self._make_request("/complete?" + urlencode({"path": str(outside)}))
        assert responses[0][0] == 403

    def test_complete_bare_root_recovery_audits_no_denial(self, tmp_tree):
        """The recovered bare-root request must not stamp a false ``denied``
        SEL line (the dirname attempt is an implementation detail, not a
        security event); it audits exactly one ``complete`` success for the
        directory actually listed."""
        events = []

        def record(operation, resources, outcome="granted"):
            events.append((operation, resources, outcome))

        with patch.object(server, "_sel_audit", record):
            responses = self._make_request("/complete?" + urlencode({"path": str(tmp_tree)}))
        assert responses[0][0] == 200
        assert [e for e in events if e[2] == "denied"] == []
        assert events == [("complete", str(tmp_tree), "granted")]

    def test_complete_denied_path_audits_exactly_once(self, tmp_tree):
        """A genuinely-outside request is audited denied exactly once (at the
        final verdict), not once per barrier attempt."""
        events = []

        def record(operation, resources, outcome="granted"):
            events.append((operation, resources, outcome))

        outside = tmp_tree.parent
        with patch.object(server, "_sel_audit", record):
            responses = self._make_request("/complete?" + urlencode({"path": str(outside)}))
        assert responses[0][0] == 403
        denied = [e for e in events if e[2] == "denied"]
        assert len(denied) == 1
        assert denied[0][0] == "complete"

    def test_complete_sensitive_dir_denied_empty(self, tmp_tree):
        """A sensitive directory typed bare never lists its children, and the
        response shape does not reveal whether it exists (same keys as any
        other prefix query)."""
        existing = self._make_request("/complete?" + urlencode({"path": f"{tmp_tree}/.ssh"}))
        assert existing[0][0] == 200
        assert existing[0][1]["entries"] == []
        absent = self._make_request("/complete?" + urlencode({"path": f"{tmp_tree}/.nosuchdir"}))
        assert absent[0][0] == 200
        assert set(existing[0][1].keys()) == set(absent[0][1].keys())

    def test_404_unknown_route(self, tmp_tree):
        responses = self._make_request("/unknown")
        assert responses[0][0] == 404

    def test_oversized_image_returns_binary(self, tmp_tree):
        """Images exceeding max_bytes should return binary=True, not garbage."""
        responses = self._make_request(
            "/read?" + urlencode({"path": f"{tmp_tree}/image.png", "max_bytes": "10"})
        )
        assert responses[0][0] == 200
        assert responses[0][1]["binary"] is True
        assert responses[0][1]["content"] == ""

    def test_read_text_file_over_safe_read_cap_returns_truncated_prefix(self, tmp_tree):
        """A text file larger than the 50 MB whole-file read cap must come back
        as its first max_bytes bytes with truncated=True, not a 500."""
        from kiro_crew.hooks import MAX_FILE_BYTES

        line = b"2026-11-03 INFO an ordinary log line\n"
        big = tmp_tree / "huge.log"
        big.write_bytes(line * (MAX_FILE_BYTES // len(line) + 10))
        # Go through do_GET so an escaping exception surfaces as the route's
        # real reply (its catch-all answers 500) rather than a test error.
        handler: Any = server.FileExplorerHandler.__new__(server.FileExplorerHandler)
        handler.path = "/read?" + urlencode({"path": str(big), "max_bytes": "1024"})
        handler.headers = {}
        responses: list = []
        handler._json = lambda code, payload: responses.append((code, payload))
        with patch.object(server, "verify_proxy_request", lambda *a, **k: True):
            handler.do_GET()
        assert len(responses) == 1
        code, body = responses[0]
        assert code == 200, (code, body)
        assert body["binary"] is False
        assert body["truncated"] is True
        assert body["content"] == (line * (1024 // len(line) + 1))[:1024].decode()

    def test_search_python_skips_file_over_safe_read_cap(self, tmp_tree):
        """The python search engine skips a file over the 50 MB read cap and
        still returns matches from the other files."""
        from kiro_crew.hooks import MAX_FILE_BYTES, FileTooLargeError

        line = b"hello from a huge log\n"
        (tmp_tree / "huge.log").write_bytes(line * (MAX_FILE_BYTES // len(line) + 10))
        found: object
        try:
            results = server._search_python(tmp_tree, "hello", "", "")
            found = [Path(r["file"]).name for r in results]
        except FileTooLargeError as exc:  # the escaping error is the wrong value under test
            found = exc
        assert found == ["file.txt"]


class TestKirocrewGranularSensitive:
    """Regression tests for .kirocrew granular sensitive path policy.

    .kirocrew/workspace/, uploads/, skills/, artifacts/ etc. should be accessible.
    .kirocrew/config.json, sessions/, *.key should be blocked.
    """

    @pytest.fixture(autouse=True)
    def kirocrew_tree(self, tmp_tree):
        """Create a .kirocrew directory structure for testing."""
        mc = tmp_tree / ".kirocrew"
        mc.mkdir()
        # Safe subdirs
        (mc / "workspace").mkdir()
        (mc / "workspace" / "notes").mkdir()
        (mc / "workspace" / "notes" / "update.md").write_text("# Update\nContent here")
        (mc / "uploads").mkdir()
        (mc / "uploads" / "image.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\x00" * 50)
        (mc / "skills").mkdir()
        (mc / "skills" / "my-skill").mkdir()
        (mc / "skills" / "my-skill" / "SKILL.md").write_text("# Skill\n")
        (mc / "artifacts").mkdir()
        (mc / "artifacts" / "data.json").write_text("{}")
        # Sensitive items
        (mc / "config.json").write_text('{"secret": "token123"}')
        (mc / "sel_hmac.key").write_text("secret-key-data")
        (mc / "token_signing.key").write_text("signing-key-data")
        (mc / "sessions").mkdir()
        (mc / "sessions" / "sess-001.json").write_text('{"auth": "tok"}')
        (mc / "memory.db").write_text("sqlite-binary-data")
        # Governance trust-root files (the fork keystone): the security
        # ceiling, profiles, and admission policy must NEVER be reachable
        # through the explorer — "profiles" is deliberately absent from
        # _KIROCREW_SAFE_SUBDIRS.
        (mc / "security_policy.json").write_text('{"ceiling": true}')
        (mc / "admission_policy.json").write_text('{"admission": true}')
        (mc / "profiles").mkdir()
        (mc / "profiles" / "default.json").write_text('{"profile": true}')
        self.mc = mc
        return tmp_tree

    def test_workspace_notes_accessible(self, tmp_tree):
        """User notes under .kirocrew/workspace/ should be readable."""
        p = server._safe_path(str(tmp_tree / ".kirocrew" / "workspace" / "notes" / "update.md"))
        assert p.exists()

    def test_uploads_accessible(self, tmp_tree):
        """Uploaded images should be accessible."""
        p = server._safe_path(str(tmp_tree / ".kirocrew" / "uploads" / "image.png"))
        assert p.exists()

    def test_skills_accessible(self, tmp_tree):
        """Skills directory should be accessible."""
        p = server._safe_path(str(tmp_tree / ".kirocrew" / "skills" / "my-skill" / "SKILL.md"))
        assert p.exists()

    def test_artifacts_accessible(self, tmp_tree):
        """Artifacts should be accessible."""
        p = server._safe_path(str(tmp_tree / ".kirocrew" / "artifacts" / "data.json"))
        assert p.exists()

    def test_config_json_blocked(self, tmp_tree):
        """config.json contains tokens — must be blocked."""
        with pytest.raises(server.PathError) as exc_info:
            server._safe_path(str(tmp_tree / ".kirocrew" / "config.json"))
        assert exc_info.value.status == 403

    def test_key_files_blocked(self, tmp_tree):
        """Signing keys must be blocked."""
        with pytest.raises(server.PathError) as exc_info:
            server._safe_path(str(tmp_tree / ".kirocrew" / "sel_hmac.key"))
        assert exc_info.value.status == 403

    def test_sessions_blocked(self, tmp_tree):
        """Sessions directory (auth tokens) must be blocked."""
        with pytest.raises(server.PathError) as exc_info:
            server._safe_path(str(tmp_tree / ".kirocrew" / "sessions" / "sess-001.json"))
        assert exc_info.value.status == 403

    def test_memory_db_blocked(self, tmp_tree):
        """memory.db contains full conversation transcripts — must be blocked."""
        with pytest.raises(server.PathError) as exc_info:
            server._safe_path(str(tmp_tree / ".kirocrew" / "memory.db"))
        assert exc_info.value.status == 403

    def test_kirocrew_root_listing_blocked_by_safe_path(self, tmp_tree):
        """Listing .kirocrew/ root is blocked at _safe_path level (deny-by-default).
        Tree/complete handlers use _kirocrew_safe_children() instead."""
        with pytest.raises(server.PathError) as exc_info:
            server._safe_path(str(tmp_tree / ".kirocrew"))
        assert exc_info.value.status == 403

    def test_kirocrew_safe_children_returns_only_safe_subdirs(self, tmp_tree):
        """_kirocrew_safe_children() exposes only allowlisted dirs."""
        mc = tmp_tree / ".kirocrew"
        entries = server._kirocrew_safe_children(mc)
        names = {e["name"] for e in entries}
        # Only dirs in _KIROCREW_SAFE_SUBDIRS should appear
        assert "workspace" in names
        assert "uploads" in names
        assert "skills" in names
        assert "artifacts" in names
        # Sensitive items must not appear
        assert "sessions" not in names
        assert "config.json" not in names

    # ── Governance trust-root keystone (fork-only additions) ──
    # ~/.kirocrew/security_policy.json, profiles/, admission_policy.json are
    # the governance ceiling's trust root. The granular branch alone must
    # block them (is_sensitive_path is mocked to SENSITIVE_DIRS parts in this
    # suite) — "profiles" must stay OUT of _KIROCREW_SAFE_SUBDIRS.

    def test_security_policy_blocked(self, tmp_tree):
        """The governance security ceiling must be blocked."""
        with pytest.raises(server.PathError) as exc_info:
            server._safe_path(str(tmp_tree / ".kirocrew" / "security_policy.json"))
        assert exc_info.value.status == 403

    def test_admission_policy_blocked(self, tmp_tree):
        """The signed-plugin admission policy must be blocked."""
        with pytest.raises(server.PathError) as exc_info:
            server._safe_path(str(tmp_tree / ".kirocrew" / "admission_policy.json"))
        assert exc_info.value.status == 403

    def test_governance_profile_blocked(self, tmp_tree):
        """Governance profiles (per-surface ceilings) must be blocked."""
        with pytest.raises(server.PathError) as exc_info:
            server._safe_path(str(tmp_tree / ".kirocrew" / "profiles" / "default.json"))
        assert exc_info.value.status == 403

    def test_profiles_not_in_safe_children_or_listing(self, tmp_tree):
        """'profiles' never appears in safe-children output or root listings."""
        mc = tmp_tree / ".kirocrew"
        assert "profiles" not in server._KIROCREW_SAFE_SUBDIRS
        child_names = {e["name"] for e in server._kirocrew_safe_children(mc)}
        assert "profiles" not in child_names
        entries, _ = server._list_dir(mc, depth=1)
        listing_names = {e["name"] for e in entries}
        assert "profiles" not in listing_names
        assert "security_policy.json" not in listing_names
        assert "admission_policy.json" not in listing_names


class TestAutoSdeRound1Findings:
    """Regression tests for review-bot round-1 findings on the granular policy.

    #15 security-controls: listing .kirocrew/ root must not leak sensitive
        entry NAMES (config.json, *.key, memory.db, sessions/).
    #17 rg allowlist side-effect: searching a root OUTSIDE .kirocrew must not
        restrict results to .kirocrew safe subdirs (non-negated globs
        allowlist-restrict ripgrep); searching INSIDE a safe subdir adds no
        .kirocrew globs at all.
    #16 auto-skill-namespace: the file explorer must remain read-only (GET
        only) so opening skills/ cannot create an auto-skill write path.
    """

    @pytest.fixture(autouse=True)
    def kirocrew_tree(self, tmp_tree):
        mc = tmp_tree / ".kirocrew"
        mc.mkdir()
        (mc / "workspace").mkdir()
        (mc / "workspace" / "note.md").write_text("needle in workspace\n")
        (mc / "config.json").write_text('{"secret": "token123"}')
        (mc / "sel_hmac.key").write_text("secret-key-data")
        (mc / "sessions").mkdir()
        (mc / "memory.db").write_text("db")
        (tmp_tree / "src").mkdir()
        (tmp_tree / "src" / "main.py").write_text("needle in src\n")
        self.mc = mc
        return tmp_tree

    def test_root_listing_hides_sensitive_names(self, tmp_tree):
        """#15: /tree of .kirocrew root shows ONLY safe subdirs — no
        config.json / *.key / sessions / memory.db names."""
        entries, _ = server._list_dir(tmp_tree / ".kirocrew", depth=1)
        names = {e["name"] for e in entries}
        assert "workspace" in names
        for leaked in ("config.json", "sel_hmac.key", "sessions", "memory.db"):
            assert leaked not in names, f"sensitive name leaked in listing: {leaked}"

    def test_python_search_outside_kirocrew_finds_project_files(self, tmp_tree):
        """#17: searching the project root must return matches OUTSIDE
        .kirocrew (the old glob set silently excluded them under rg)."""
        results = server._search_python(tmp_tree, "needle", "", "")
        files = {r["file"] for r in results}
        assert any(
            Path(f).as_posix().endswith("src/main.py") for f in files
        ), f"src/main.py missing from results — allowlist side-effect: {files}"

    def test_python_search_never_surfaces_kirocrew_root_files(self, tmp_tree):
        """#15/defense: .kirocrew root files (config.json) never appear in
        search results even when the walk passes through .kirocrew."""
        results = server._search_python(tmp_tree, "token123", "", "")
        assert results == [], f".kirocrew root file content leaked: {results}"

    def test_rg_glob_set_has_no_nonnegated_kirocrew_globs(self, tmp_tree):
        """#17: the rg command for an outside-root search contains only
        NEGATED crew-home globs (a non-negated glob would allowlist-restrict
        the entire search). The data home spans two prefixes — the current
        ~/.kiro/crew and the pre-move legacy ~/.kirocrew — so both variants
        must appear and both must be negated."""
        captured: dict = {}

        def fake_wrap(cmd):
            captured["cmd"] = list(cmd)
            raise FileNotFoundError("intercepted before spawn")

        with patch.object(server, "wrap_argv", side_effect=fake_wrap):
            try:
                server._search_rg(tmp_tree, "needle", "", "", "rg")
            except Exception:
                pass
        cmd = captured.get("cmd")
        assert cmd, "wrap_argv never called — _search_rg did not build an rg command"
        # Collected from BOTH spellings: the security exclusions use `--iglob`
        # because ripgrep matches `--glob` case-SENSITIVELY, which left `~/.KUBE`
        # and a case-variant crew home searchable — and a search returns the file
        # BYTES, so that was the one filter whose bypass printed the secret rather
        # than merely revealing a name.
        globs = [cmd[i + 1] for i, a in enumerate(cmd[:-1]) if a in ("--glob", "--iglob")]
        crew_globs = [g for g in globs if ".kiro/crew" in g or ".kirocrew" in g]
        assert crew_globs == [
            "!**/.kiro/crew/**",
            "!**/.kirocrew/**",
        ], crew_globs
        assert all(g.startswith("!") for g in crew_globs)
        icase = [cmd[i + 1] for i, a in enumerate(cmd[:-1]) if a == "--iglob"]
        assert set(crew_globs) <= set(icase), f"crew globs must be case-insensitive: {icase}"
        for sd in server.SENSITIVE_DIRS:
            assert f"!**/{sd}" in icase, f"{sd} exclusion must be case-insensitive"

    def test_rg_no_kirocrew_globs_when_root_inside_safe_subdir(self, tmp_tree):
        """#17: searching inside .kirocrew/workspace adds no .kirocrew globs
        (path gate already validated the subtree)."""
        captured: dict = {}

        def fake_wrap(cmd):
            captured["cmd"] = list(cmd)
            raise FileNotFoundError("intercepted before spawn")

        with patch.object(server, "wrap_argv", side_effect=fake_wrap):
            try:
                server._search_rg(tmp_tree / ".kirocrew" / "workspace", "needle", "", "", "rg")
            except Exception:
                pass
        cmd = captured.get("cmd")
        assert cmd, "wrap_argv never called — _search_rg did not build an rg command"
        globs = [cmd[i + 1] for i, a in enumerate(cmd[:-1]) if a == "--glob"]
        assert not any(".kirocrew" in g for g in globs), globs

    def test_app_is_read_only_get_routes_only(self):
        """#16: the file explorer exposes no write verbs — every dispatch
        route is GET. A write path here would bypass the auto-skill guards
        (redaction, SEL audit, slug validation)."""
        import inspect

        src = inspect.getsource(server)
        for verb in ("do_POST", "do_PUT", "do_DELETE", "do_PATCH"):
            assert verb not in src, f"unexpected write verb handler: {verb}"

    def test_kirocrew_root_outside_allowed_roots_denied(self, tmp_tree, monkeypatch):
        """Security: a .kirocrew dir outside ALLOWED_ROOTS must be denied even
        via the special-case listing path in _h_tree. Exercises the _expand ->
        _is_within check that bypasses _safe_path."""
        import tempfile

        with tempfile.TemporaryDirectory() as attacker_dir:
            fake_mc = Path(attacker_dir) / ".kirocrew"
            fake_mc.mkdir()
            (fake_mc / "workspace").mkdir()
            (fake_mc / "workspace" / "stolen.md").write_text("secret data")
            # ALLOWED_ROOTS is already patched to tmp_tree only (autouse fixture)
            # so attacker_dir is NOT in ALLOWED_ROOTS.

            # Test 1: _safe_path blocks it (standard path)
            with pytest.raises(server.PathError) as exc_info:
                server._safe_path(str(fake_mc))
            assert exc_info.value.status == 403

            # Test 2: exercise the _h_tree special-case branch directly —
            # _expand + name==".kirocrew" + is_dir() all pass, but
            # ALLOWED_ROOTS gate must still block.
            expanded = server._expand(str(fake_mc))
            assert expanded.name == ".kirocrew"
            assert expanded.is_dir()
            # The handler's ALLOWED_ROOTS check:
            assert not any(
                server._is_within(expanded, root) for root in server.ALLOWED_ROOTS
            ), "attacker dir should NOT be within ALLOWED_ROOTS"


def test_main_boots_platform_before_serving(monkeypatch):
    """main() must install the platform context BEFORE binding the server.

    The File Explorer backend runs as its own subprocess (spawned by the app
    backend launcher) and inherits no platform context. Its git-command sandbox
    wrapping reads the governed sandbox floor via current_context(), which
    raises PlatformCompositionError cold on a non-standalone edition. Booting
    first (idempotent, fail-closed) is the fix; the ORDER is the invariant.
    """
    from types import SimpleNamespace

    calls: list[str] = []

    def _fake_boot(_cfg):
        calls.append("boot")
        return SimpleNamespace()

    class _FakeServer:
        def __init__(self, *a, **k):
            calls.append("bind")

        def serve_forever(self):
            calls.append("serve")

        def server_close(self):
            pass

    monkeypatch.setattr(server, "boot_platform", _fake_boot)
    monkeypatch.setattr(server.KiroCrewConfig, "load", classmethod(lambda cls: SimpleNamespace()))
    monkeypatch.setattr(server, "_Server", _FakeServer)

    assert server.main() == 0
    assert calls[0] == "boot", "boot_platform must run before the server binds"
    assert "bind" in calls
