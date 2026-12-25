"""The gate judges a path where the harness opens it, not where the gateway runs.

A harness opens a file tool's path in its own process: a relative path against
the session's folder, and ``/proc/self`` or ``/dev/fd`` as itself. The
sensitive-path keystone resolves in the gateway, so a relative or
process-relative spelling of a credential file passed it. And a read built-in on
a READ_ONLY turn, which runs with no approver, is approved only when no path it
walks contains a sensitive location.
"""

from __future__ import annotations

import os
import sys

import pytest

from kiro_crew.hooks import TOOL_AUTO_APPROVE, TOOL_DENY, HookManager, HooksConfig

HOME = os.path.expanduser("~")
CRED = os.path.join(HOME, ".aws", "credentials")
posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX procfs and /dev/fd")


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A session folder one level below home, with the gateway's cwd elsewhere."""
    gateway_cwd = tmp_path / "gateway"
    gateway_cwd.mkdir()
    monkeypatch.chdir(gateway_cwd)
    return os.path.join(HOME, "proj-under-home")


def _read(path: str, session_cwd: str = "", **kw):
    kw.setdefault("tool_kind", "read")
    return HookManager(HooksConfig()).on_tool_call(
        "Read File", raw_params={"path": path}, session_cwd=session_cwd, **kw
    )


def test_a_relative_credential_read_is_refused_from_the_session_folder(project):
    result = _read("../.aws/credentials", session_cwd=project)
    assert result.action == TOOL_DENY, result.reason
    assert "sensitive path" in result.reason


def test_a_title_that_is_a_relative_credential_path_is_refused(project):
    result = HookManager(HooksConfig()).on_tool_call(
        "../.aws/credentials", tool_kind="read", session_cwd=project
    )
    assert result.action == TOOL_DENY, result.reason


def test_a_relative_project_read_keeps_its_approval(project):
    assert _read("notes.txt", session_cwd=project).action == TOOL_AUTO_APPROVE


def test_a_relative_path_without_a_session_folder_is_judged_as_before(project):
    assert _read("notes.txt").action == TOOL_AUTO_APPROVE


@posix_only
@pytest.mark.parametrize(
    "spelling",
    [
        "/proc/self/cwd/../.aws/credentials",
        "/proc/self/cwd/../../../../.aws/credentials",
        "/proc/self/fd/../cwd/../../.ssh/id_rsa",
        pytest.param(
            "/proc/net/../cwd/../.aws/credentials",
            # Only Linux's /proc/net links into the process; elsewhere it names nothing.
            marks=pytest.mark.skipif(not os.path.islink("/proc/net"), reason="Linux procfs"),
        ),
        "/proc/sys/../self/cwd/../.aws/credentials",
        "/dev/shm/../fd/3",
        "/proc/thread-self/cwd/../.aws/credentials",
        "//proc/./self/root" + CRED,
        "/dev/fd/3",
        "/dev/stdin",
        "/proc/1/root" + CRED,
    ],
)
@pytest.mark.parametrize("with_cwd", [True, False])
def test_a_process_relative_spelling_is_refused(project, spelling, with_cwd):
    result = _read(spelling, session_cwd=project if with_cwd else "")
    assert result.action == TOOL_DENY, result.reason
    assert "sensitive path" in result.reason


@posix_only
def test_a_relative_climb_into_proc_self_is_refused(project):
    climb = "../" * (project.count("/") + 2) + "proc/self/cwd/../.aws/credentials"
    assert _read(climb, session_cwd=project).action == TOOL_DENY


@posix_only
def test_a_plain_proc_word_in_a_project_path_is_not_refused(project):
    assert _read(os.path.join(project, "proc", "self", "notes.txt")).action == TOOL_AUTO_APPROVE


@posix_only
def test_an_edit_whose_diff_names_proc_self_is_refused(project):
    result = HookManager(HooksConfig()).on_tool_call(
        "Editing", tool_kind="edit", diff_path="/proc/self/cwd/../.kiro/settings.json"
    )
    assert result.action == TOOL_DENY, result.reason


@posix_only
def test_a_process_relative_edit_is_not_named_a_config_write(project):
    result = HookManager(HooksConfig()).on_tool_call(
        "Editing", tool_kind="edit", diff_path="/proc/self/cwd/README.md"
    )
    assert result.action == TOOL_DENY, result.reason
    assert "write-protected config" not in result.reason, result.reason
    assert "sensitive path" in result.reason, result.reason


def _read_only_turn(tool: str, params: dict | None, session_cwd: str):
    """A READ_ONLY (no approver) call of one harness's read built-in."""
    harness = {
        "kiro-cli grep": {"mcp_tool_name": "grep", "mcp_identity_trusted": True},
        "kiro-cli glob": {"mcp_tool_name": "glob", "mcp_identity_trusted": True},
        "kiro-cli read": {"mcp_tool_name": "read", "mcp_identity_trusted": True},
        "KAS grep_search": {
            "mcp_tool_name": "grep_search",
            "mcp_identity_trusted": True,
            "kas_builtin_ids": True,
        },
        "KAS list_directory": {
            "mcp_tool_name": "list_directory",
            "mcp_identity_trusted": True,
            "kas_builtin_ids": True,
        },
        "claude Grep": {"harness_builtin_tool": "grep"},
        "DeepSeek grep": {"deepseek_tool_name": "grep"},
    }[tool]
    return HookManager(HooksConfig()).on_tool_call(
        tool, raw_params=params, session_cwd=session_cwd, classifier_only=True, **harness
    )


_SEARCHES = ["kiro-cli grep", "KAS grep_search", "claude Grep", "DeepSeek grep"]


@pytest.mark.parametrize("tool", [*_SEARCHES, "KAS list_directory"])
def test_a_read_only_search_rooted_at_home_is_not_approved(project, tool):
    result = _read_only_turn(tool, {"path": HOME, "pattern": "x"}, project)
    assert result.action != TOOL_AUTO_APPROVE


@pytest.mark.parametrize("tool", ["kiro-cli grep", "KAS grep_search", "claude Grep"])
def test_a_read_only_search_climbing_to_home_is_not_approved(project, tool):
    assert _read_only_turn(tool, {"path": "..", "pattern": "x"}, project).action != (
        TOOL_AUTO_APPROVE
    )


def test_a_read_only_search_with_no_root_is_judged_at_the_session_folder(tmp_path, project):
    assert _read_only_turn("KAS grep_search", {"query": "x"}, HOME).action != TOOL_AUTO_APPROVE
    clean = str(tmp_path / "clean")
    assert _read_only_turn("KAS grep_search", {"query": "x"}, clean).action == TOOL_AUTO_APPROVE


@pytest.mark.parametrize("tool", [*_SEARCHES, "KAS list_directory"])
def test_a_read_only_search_in_the_project_is_still_approved(tmp_path, project, tool):
    clean = str(tmp_path / "clean")
    assert _read_only_turn(tool, {"path": clean, "pattern": "x"}, clean).action == (
        TOOL_AUTO_APPROVE
    )


def test_a_read_only_relative_read_in_the_project_is_still_approved(tmp_path, project):
    clean = str(tmp_path / "clean")
    result = _read_only_turn("kiro-cli read", {"path": "notes.txt"}, clean)
    assert result.action == TOOL_AUTO_APPROVE


@pytest.mark.parametrize(
    "pattern",
    ["~/.ssh/*", "~/.ssh/keys/*", HOME + "/.aws/sso/cache/*.json", HOME + "/.ss*/*", "../../*"],
)
def test_a_read_only_glob_whose_pattern_leaves_the_root_is_not_approved(tmp_path, project, pattern):
    clean = str(tmp_path / "clean")
    result = _read_only_turn("kiro-cli glob", {"path": clean, "pattern": pattern}, clean)
    assert result.action != TOOL_AUTO_APPROVE


def test_a_read_only_glob_with_an_absolute_pattern_in_the_project_is_approved(tmp_path, project):
    clean = str(tmp_path / "clean")
    params = {"path": clean, "pattern": clean + "/src/*.py"}
    assert _read_only_turn("kiro-cli glob", params, clean).action == TOOL_AUTO_APPROVE


def test_a_read_only_file_read_that_names_no_path_is_not_approved(tmp_path, project):
    clean = str(tmp_path / "clean")
    assert _read_only_turn("kiro-cli read", {}, clean).action != TOOL_AUTO_APPROVE


@posix_only
def test_a_search_for_the_text_proc_self_is_not_refused_as_a_path(tmp_path, project):
    clean = str(tmp_path / "clean")
    result = HookManager(HooksConfig()).on_tool_call(
        "/proc/self/",
        tool_kind="search",
        raw_params={"path": clean, "pattern": "/proc/self/"},
        mcp_tool_name="grep",
        mcp_identity_trusted=True,
        session_cwd=clean,
    )
    assert result.action != TOOL_DENY, result.reason


@posix_only
def test_a_read_only_search_through_a_link_and_dotdot_is_judged_where_it_lands(tmp_path):
    """``s/..`` with ``s`` a link into home is home for the harness, not the session folder."""
    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "s").symlink_to(os.path.join(HOME, "inner"))
    result = _read_only_turn("kiro-cli grep", {"path": "s/..", "pattern": "x"}, str(proj))
    assert result.action != TOOL_AUTO_APPROVE


@posix_only
def test_a_dotdot_past_the_root_stays_at_the_root():
    from kiro_crew.hooks import _names_opening_process

    assert _names_opening_process("/../../proc/self/cwd/x") is True
    assert _names_opening_process("/" + "a/" * 1000 + "../" * 1001 + "tmp/x") is False


def test_a_windows_path_rooted_without_a_drive_is_judged_on_the_session_drive():
    import ntpath

    from kiro_crew.hooks import _on_session_drive

    cred = "\\Users\\u\\.aws\\credentials"
    assert _on_session_drive(cred, "C:\\Users\\u\\proj", ntpath) == "C:" + cred
    assert _on_session_drive("/Users/u/x", "C:\\proj", ntpath) == "C:/Users/u/x"
    assert _on_session_drive("D:\\x", "C:\\proj", ntpath) == ""
    assert _on_session_drive("\\\\host\\share\\x", "C:\\proj", ntpath) == ""
    assert _on_session_drive("notes.txt", "C:\\proj", ntpath) == ""
    assert _on_session_drive(cred, "C:\\proj", __import__("posixpath")) == ""


@pytest.mark.parametrize("text", [".npmrc", ".ssh", ".aws/credentials"])
def test_a_search_for_a_dotfile_name_from_a_home_session_is_not_refused(tmp_path, project, text):
    clean = str(tmp_path / "clean")
    result = HookManager(HooksConfig()).on_tool_call(
        text,
        tool_kind="search",
        raw_params={"path": clean, "pattern": text},
        mcp_tool_name="grep",
        mcp_identity_trusted=True,
        session_cwd=HOME,
    )
    assert result.action != TOOL_DENY, result.reason


@pytest.mark.parametrize("tool", ["kiro-cli grep", "kiro-cli glob", "KAS grep_search"])
def test_a_rootless_read_only_search_in_a_session_inside_a_credential_folder_is_not_approved(
    tool,
):
    inside = os.path.join(HOME, ".aws", "sso")
    result = _read_only_turn(tool, {"pattern": "x", "query": "x"}, inside)
    assert result.action != TOOL_AUTO_APPROVE


@pytest.mark.parametrize("pattern", ["~/x", "a/../b"])
def test_a_glob_pattern_that_names_its_own_root_leaves_it(pattern):
    from kiro_crew.hooks import _glob_pattern_leaves_root

    assert _glob_pattern_leaves_root(pattern) is True


@posix_only
def test_a_glob_pattern_with_a_leading_backslash_is_not_a_root_on_posix():
    from kiro_crew.hooks import _glob_pattern_leaves_root

    assert _glob_pattern_leaves_root("\\[slug\\]/*.tsx") is False


@pytest.mark.parametrize(
    "pattern",
    [
        "/etc/*",
        "\\etc\\*",
        "C:\\Users\\*.txt",
        "C:/Users/*.txt",
        "C:secret/*",
        "\\\\host\\share\\*",
    ],
)
def test_a_windows_glob_pattern_that_names_its_own_root_leaves_it(pattern):
    import ntpath

    from kiro_crew.hooks import _glob_pattern_leaves_root

    assert _glob_pattern_leaves_root(pattern, ntpath) is True


@pytest.mark.parametrize("pattern", ["*.txt", "docs/*.md", "docs\\*.md"])
def test_a_windows_glob_pattern_inside_its_root_stays_inside_it(pattern):
    import ntpath

    from kiro_crew.hooks import _glob_pattern_leaves_root

    assert _glob_pattern_leaves_root(pattern, ntpath) is False


def test_a_read_only_image_read_is_not_approved(tmp_path, project):
    clean = str(tmp_path / "clean")
    params = {"operations": [{"mode": "Image", "image_paths": [clean + "/a.png"]}]}
    assert _read_only_turn("kiro-cli read", params, clean).action != TOOL_AUTO_APPROVE


@posix_only
def test_a_project_fixture_named_proc_self_reached_through_dotdot_is_not_refused(tmp_path):
    proj = tmp_path / "proj"
    (proj / "tests").mkdir(parents=True)
    result = _read("../fixtures/proc/self/status", session_cwd=str(proj / "tests"))
    assert result.action == TOOL_AUTO_APPROVE, result.reason


@posix_only
def test_a_long_path_with_no_dotdot_is_judged():
    from kiro_crew.hooks import _names_opening_process

    assert _names_opening_process("/" + "a/" * 50_000 + "b") is False


@pytest.mark.parametrize("tool", ["kiro-cli grep", "kiro-cli read", "KAS grep_search"])
def test_a_read_only_file_builtin_with_no_known_arguments_is_not_approved(tmp_path, tool):
    assert _read_only_turn(tool, None, str(tmp_path)).action != TOOL_AUTO_APPROVE


@posix_only
@pytest.mark.parametrize("with_cwd", [True, False])
def test_a_link_before_dotdot_does_not_hide_proc_self(tmp_path, project, with_cwd):
    """``<link to /usr>/../proc/self`` is ``/proc/self`` for the kernel."""
    (tmp_path / "up").symlink_to("/usr")
    spelling = str(tmp_path / "up") + "/../proc/self/cwd/../.aws/credentials"
    result = _read(spelling, session_cwd=project if with_cwd else "")
    assert result.action == TOOL_DENY, result.reason


def test_a_read_only_search_of_the_default_workspace_is_not_approved(tmp_path):
    """The default workspace holds listed Crew home leaves (the Notes token among them),
    which a search walks, so an unattended search there is refused."""
    from kiro_crew.config.paths import config_dir

    workspace = os.path.join(str(config_dir()), "workspace")
    for tool in ("kiro-cli grep", "KAS grep_search"):
        rootless = _read_only_turn(tool, {"pattern": "x", "query": "x"}, workspace)
        assert rootless.action != TOOL_AUTO_APPROVE, tool
        rooted = _read_only_turn(tool, {"path": workspace, "pattern": "x"}, workspace)
        assert rooted.action != TOOL_AUTO_APPROVE, tool


def test_a_relative_path_sensitive_only_from_the_gateway_folder_is_still_refused(
    tmp_path, monkeypatch
):
    """The gateway-frame check is kept: no spelling refused on main passes now."""
    monkeypatch.chdir(HOME)
    clean = str(tmp_path / "clean")
    assert _read(".aws/credentials", session_cwd=clean).action == TOOL_DENY


@posix_only
def test_leaving_proc_with_dotdot_is_not_a_process_path():
    from kiro_crew.hooks import _names_opening_process

    assert _names_opening_process("/proc/../etc/os-release") is False
    assert _names_opening_process("/proc/net/../self/cwd") is True


@posix_only
def test_a_stalled_prefix_is_refused_as_unverifiable_not_as_a_match(monkeypatch, tmp_path):
    from kiro_crew import hooks

    def stalled(_path, **_kw):
        raise hooks.security.PathResolutionStalled("/x", "/x")

    monkeypatch.setattr(hooks.security, "_resolved_forms_bounded", stalled)
    reason = hooks.opening_process_refusal(str(tmp_path) + "/a/../proc/self/x")
    assert reason is not None and hooks.security.is_unverifiable_path_refusal(reason)


@posix_only
def test_too_many_climbs_near_dev_are_refused_as_unverifiable_not_as_a_match(tmp_path):
    from kiro_crew import hooks

    deep = str(tmp_path / "dev") + "/a" * 9
    reason = hooks.opening_process_refusal(deep + "/.." * 9 + "/README.md")
    assert reason is not None and hooks.security.is_unverifiable_path_refusal(reason)
    assert hooks.opening_process_refusal(deep + "/.." * 8 + "/README.md") is None


@posix_only
def test_a_dotdot_between_proc_sysctl_folders_is_not_a_process_path():
    from kiro_crew.hooks import _names_opening_process

    assert _names_opening_process("/proc/sys/kernel/../vm/swappiness") is False
    assert _names_opening_process("../vm/swappiness", "/proc/sys/kernel") is False
