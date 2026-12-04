"""The backend SDK's prefix read and executable check (seam level 46).

An app that previews a person's files read a file's first bytes, and checked the
``rg`` it found before searching with it, through two private gateway names. What is
pinned: both public names are published at level 46 and forward to the gateway's own
owner at call time with nothing added; the prefix read answers what the whole-file
read answers (a hardlinked file refused whatever its length, a link judged by its real
target, a non-regular file, a sensitive path and a descriptor outside its root refused)
and cuts a longer file instead of raising; the executable check only refuses, offers no
option of the private check and searches no ``PATH``; and the private hardlink-admitting
reads stay unoffered.
"""

from __future__ import annotations

import inspect
import os
from pathlib import Path

import pytest

from kiro_crew import constants, github_runner, hooks, platform_compat, provider_check_settings
from kiro_crew.apps import backend_sdk as sdk
from kiro_crew.testing.links import make_dir_link

_REAL_AGENT_WRITABLE_ROOTS = github_runner.agent_writable_roots

_LEVEL = 46

_NAMES = {"read_prefix_nofollow": "files", "vetted_executable": "tools"}


def _sensitive_file() -> Path:
    from kiro_crew.config.paths import data_home

    # The data home is pinned per test, so this `.env` is the test's own.
    secret = Path(data_home()) / ".env"
    secret.parent.mkdir(parents=True, exist_ok=True)
    secret.write_text("TOKEN=x\n", encoding="utf-8")
    return secret


def _executable(directory: Path, name: str = "probe-tool") -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    tool = directory / (name + ".exe" if platform_compat.IS_WINDOWS else name)
    tool.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    tool.chmod(0o755)
    return tool


@pytest.fixture(autouse=True)
def _gateway_process(_floor_monkeypatch, tmp_path) -> None:
    # Every test starts as the gateway's own process with the relaxed default and a
    # workspace root that exists; a test that is a child Kiro Crew started, or sets the
    # strict mode or another root, says so itself.
    workspace = tmp_path / "gateway-workspace"
    workspace.mkdir()
    _floor_monkeypatch.setenv("KIROCREW_WORKSPACE", str(workspace))
    _floor_monkeypatch.delenv(constants.KIROCREW_SPAWNED_ENV, raising=False)
    _floor_monkeypatch.delenv(github_runner.STRICT_PROVIDER_BIN_ENV, raising=False)
    _floor_monkeypatch.delenv("KIROCREW_PROJECT_DIR", raising=False)


class _NonRootOs:
    """``os`` as ``github_runner`` sees it, with a fixed unprivileged identity.

    The check refuses a root gateway before it asks about ownership, so a test that
    models ownership pins who is asking too, the same under any account. Only the
    module's own name is rebound; the standard library module is left alone.
    """

    def __init__(self, real) -> None:
        self._real = real

    def __getattr__(self, name):
        return getattr(self._real, name)

    @staticmethod
    def geteuid() -> int:
        return 4242

    @staticmethod
    def getuid() -> int:
        return 4242


def _model_ownership(monkeypatch) -> None:
    """A host where the relaxed rule admits every file and the strict rule none."""

    def check(path, *, label, strict, **_kwargs) -> None:
        if strict:
            raise ValueError(f"{label} is not owned by the system")

    monkeypatch.setattr(github_runner, "os", _NonRootOs(os))
    monkeypatch.setattr(github_runner, "check_provider_path_component", check)
    monkeypatch.setattr(github_runner, "check_provider_path_component_windows", check)
    monkeypatch.setattr(github_runner, "agent_writable_roots", lambda: ())


def _pin_default_workspace(monkeypatch, tmp_path) -> Path:
    """Where ``workspace_root()`` falls back to, kept under the test's own folder."""
    from kiro_crew.config import loader

    base = tmp_path / "default-base"
    # Through the facade: it mirrors the change onto every module that holds the name.
    monkeypatch.setattr(loader, "_default_workspace_base", lambda: base)
    return base


def _private_check_or_none(path: str) -> str | None:
    try:
        return github_runner.validate_provider_executable(path)
    except ValueError:
        return None


# ── the names and their level ───────────────────────────────────────────────


def test_both_names_are_published_at_level_forty_six() -> None:
    for name, submodule in _NAMES.items():
        assert sdk._LAZY_EXPORTS[name] == submodule, name
        assert sdk._EXPORT_LEVELS[name] == _LEVEL <= sdk.SDK_LEVEL, name
        assert name in sdk.__all__ and name in dir(sdk), name
        assert callable(getattr(sdk, name)), name


@pytest.mark.parametrize("private", ["safe_read_prefix", "safe_read_file_bytes"])
def test_the_hardlink_admitting_reads_stay_unoffered(private) -> None:
    assert private not in sdk.__all__
    with pytest.raises(AttributeError):
        getattr(sdk, private)


# ── the prefix read ─────────────────────────────────────────────────────────


def test_the_prefix_read_answers_the_first_bytes_of_a_plain_file(tmp_path) -> None:
    target = tmp_path / "notes.txt"
    target.write_bytes(b"0123456789")
    assert sdk.read_prefix_nofollow(str(target), 4) == b"0123"
    assert sdk.read_prefix_nofollow(str(target), 64) == b"0123456789"
    assert sdk.read_prefix_nofollow(str(target), 0) == b""


def test_a_longer_file_is_cut_where_the_whole_file_read_raises(tmp_path) -> None:
    target = tmp_path / "big.log"
    target.write_bytes(b"0123456789")
    with pytest.raises(hooks.FileTooLargeError):
        sdk.read_bytes_nofollow(str(target), max_bytes=4)
    assert sdk.read_prefix_nofollow(str(target), 4) == b"0123"
    # A caller that reads cap + 1 bytes learns that the file was cut.
    assert len(sdk.read_prefix_nofollow(str(target), 5)) == 5


def test_a_hardlinked_file_is_refused_whatever_its_length(tmp_path) -> None:
    target = tmp_path / "a.txt"
    target.write_bytes(b"0123456789")
    hard = tmp_path / "hard.txt"
    os.link(target, hard)
    for n in (0, 4, 64):
        assert sdk.read_prefix_nofollow(str(hard), n) is None, n
        assert sdk.read_prefix_nofollow(str(target), n) is None, n


@pytest.mark.skipif(platform_compat.IS_WINDOWS, reason="a file symlink needs a privilege there")
def test_a_file_link_is_judged_by_its_real_target(tmp_path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    target = root / "a.txt"
    target.write_bytes(b"0123456789")
    (root / "soft.txt").symlink_to(target)
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"0123456789")
    (root / "escape.txt").symlink_to(outside)
    (root / "secret").symlink_to(_sensitive_file())
    assert sdk.read_prefix_nofollow(str(root / "soft.txt"), 4, within_root=str(root)) == b"0123"
    assert sdk.read_prefix_nofollow(str(root / "escape.txt"), 4, within_root=str(root)) is None
    assert sdk.read_prefix_nofollow(str(root / "secret"), 4) is None


def test_a_short_file_reads_as_the_whole_file_read_answers(tmp_path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    plain = root / "plain.txt"
    plain.write_bytes(b"0123456789")
    linked = root / "linked.txt"
    linked.write_bytes(b"0123456789")
    os.link(linked, root / "hard.txt")
    folder = root / "folder"
    folder.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "f.txt").write_bytes(b"outside")
    make_dir_link(root / "inner", outside)
    secret = _sensitive_file()
    candidates = [
        plain,
        linked,
        root / "hard.txt",
        folder,
        root / "missing.txt",
        root / "inner" / "f.txt",
        secret,
    ]
    for candidate in candidates:
        for within_root in (None, str(root)):
            raw = str(candidate)
            whole = sdk.read_bytes_nofollow(raw, within_root=within_root)
            assert sdk.read_prefix_nofollow(raw, 64, within_root=within_root) == whole, raw


def test_a_directory_is_refused(tmp_path) -> None:
    folder = tmp_path / "folder"
    folder.mkdir()
    assert sdk.read_prefix_nofollow(str(folder), 4) is None


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="a named pipe is a POSIX file type")
def test_a_named_pipe_is_refused_without_blocking(tmp_path) -> None:
    pipe = tmp_path / "pipe"
    os.mkfifo(pipe)
    assert sdk.read_prefix_nofollow(str(pipe), 4) is None


def test_a_sensitive_file_is_refused_directly_and_through_a_link(tmp_path) -> None:
    secret = _sensitive_file()
    assert sdk.read_prefix_nofollow(str(secret), 4) is None
    link = tmp_path / "innocent"
    make_dir_link(link, secret.parent)
    assert sdk.read_prefix_nofollow(str(link / secret.name), 4) is None


def test_a_file_reached_through_a_link_out_of_its_root_is_refused(tmp_path) -> None:
    root = tmp_path / "root"
    root.mkdir()
    (root / "inside.txt").write_bytes(b"inside")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "f.txt").write_bytes(b"outside")
    make_dir_link(root / "inner", outside)
    assert sdk.read_prefix_nofollow(str(root / "inside.txt"), 3, within_root=str(root)) == b"ins"
    assert sdk.read_prefix_nofollow(str(root / "inner" / "f.txt"), 3, within_root=str(root)) is None
    assert sdk.read_prefix_nofollow(str(outside / "f.txt"), 3, within_root=str(root)) is None


@pytest.mark.parametrize(
    "n, error", [(-1, ValueError), (1.5, TypeError), ("8", TypeError), (True, TypeError)]
)
def test_a_bad_count_is_refused_before_anything_is_opened(monkeypatch, n, error) -> None:
    opened: list[str] = []
    monkeypatch.setattr(
        "kiro_crew.hooks.safe_read_file_bytes_nolink", lambda path, *a, **kw: opened.append(path)
    )
    with pytest.raises(error):
        sdk.read_prefix_nofollow("/x", n)
    assert opened == []


def test_the_prefix_read_delegates_at_call_time_with_truncation_and_nothing_else(
    monkeypatch,
) -> None:
    calls: list[tuple[tuple, dict]] = []

    def recorder(*args, **kwargs):
        calls.append((args, kwargs))
        return b"x"

    monkeypatch.setattr("kiro_crew.hooks.safe_read_file_bytes_nolink", recorder)
    assert (
        sdk.read_prefix_nofollow("/x", 5, within_root="/r", within_root_is_canonical=True) == b"x"
    )
    assert sdk.read_prefix_nofollow("/y", 0) == b"x"
    assert calls == [
        (("/x", "/r"), {"max_bytes": 5, "allow_truncate": True, "within_root_is_canonical": True}),
        (("/y", None), {"max_bytes": 0, "allow_truncate": True, "within_root_is_canonical": False}),
    ]


def test_the_prefix_read_offers_no_knob_of_the_private_read() -> None:
    parameters = list(inspect.signature(sdk.read_prefix_nofollow).parameters)
    assert parameters == ["path", "n", "within_root", "within_root_is_canonical"]


# ── the executable check ────────────────────────────────────────────────────


def test_the_check_delegates_at_call_time_with_the_path_alone(monkeypatch) -> None:
    calls: list[tuple[tuple, dict]] = []

    def recorder(*args, **kwargs):
        calls.append((args, kwargs))
        return "/vetted/probe-tool"

    monkeypatch.setattr("kiro_crew.github_runner.validate_provider_executable", recorder)
    assert sdk.vetted_executable("/found/probe-tool") == "/vetted/probe-tool"
    assert calls == [(("/found/probe-tool",), {})]


@pytest.mark.parametrize(
    "spawned, strict, protected",
    [
        (False, None, False),
        (False, "1", False),
        (True, "0", False),
        (True, "1", False),
        (True, None, True),
        (True, "  ", True),
    ],
)
def test_a_child_not_told_the_strict_mode_is_checked_strictly(
    monkeypatch, spawned, strict, protected
) -> None:
    calls: list[tuple[tuple, dict]] = []

    def recorder(*args, **kwargs):
        calls.append((args, kwargs))
        return "/vetted/probe-tool"

    monkeypatch.setattr("kiro_crew.github_runner.validate_provider_executable", recorder)
    if spawned:
        monkeypatch.setenv(constants.KIROCREW_SPAWNED_ENV, constants.KIROCREW_SPAWNED_VALUE)
    if strict is not None:
        monkeypatch.setenv(github_runner.STRICT_PROVIDER_BIN_ENV, strict)
    assert sdk.vetted_executable("/found/probe-tool") == "/vetted/probe-tool"
    expected = {"require_protected": True} if protected else {}
    assert calls == [(("/found/probe-tool",), expected)]


def test_a_spawned_backend_without_the_mode_refuses_what_relaxed_mode_admits(
    monkeypatch, tmp_path
) -> None:
    _model_ownership(monkeypatch)
    tool = _executable(tmp_path / "tools")
    admitted = sdk.vetted_executable(str(tool))
    assert admitted is not None and admitted == _private_check_or_none(str(tool))
    monkeypatch.setenv(constants.KIROCREW_SPAWNED_ENV, constants.KIROCREW_SPAWNED_VALUE)
    assert sdk.vetted_executable(str(tool)) is None
    monkeypatch.setenv(github_runner.STRICT_PROVIDER_BIN_ENV, "1")
    assert sdk.vetted_executable(str(tool)) is None
    monkeypatch.setenv(github_runner.STRICT_PROVIDER_BIN_ENV, "0")
    assert sdk.vetted_executable(str(tool)) == admitted


def test_the_gateway_tells_a_child_its_resolved_mode_and_roots(monkeypatch, tmp_path) -> None:
    from kiro_crew.config.loader import workspace_root

    monkeypatch.setenv("KIROCREW_WORKSPACE", str(tmp_path / "ws"))
    resolved_workspace = str(workspace_root())
    assert provider_check_settings.provider_check_env() == {
        github_runner.STRICT_PROVIDER_BIN_ENV: "0",
        "KIROCREW_WORKSPACE": resolved_workspace,
    }
    monkeypatch.setenv(github_runner.STRICT_PROVIDER_BIN_ENV, "yes")
    monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(tmp_path / "checkout"))
    assert provider_check_settings.provider_check_env() == {
        github_runner.STRICT_PROVIDER_BIN_ENV: "1",
        "KIROCREW_PROJECT_DIR": str(tmp_path / "checkout"),
        "KIROCREW_WORKSPACE": resolved_workspace,
    }


def test_every_root_the_gateway_tells_a_child_is_fully_qualified(monkeypatch, tmp_path) -> None:
    _pin_default_workspace(monkeypatch, tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("KIROCREW_PROJECT_DIR", ".")
    monkeypatch.setenv("KIROCREW_WORKSPACE", "relative-workspace")
    settings = provider_check_settings.provider_check_env()
    assert set(settings) == {
        github_runner.STRICT_PROVIDER_BIN_ENV,
        "KIROCREW_PROJECT_DIR",
        "KIROCREW_WORKSPACE",
    }
    for name, value in settings.items():
        if name != github_runner.STRICT_PROVIDER_BIN_ENV:
            assert provider_check_settings.is_fully_qualified(value), (name, value)


def test_a_relative_project_root_is_read_as_the_gateway_reads_it(monkeypatch, tmp_path) -> None:
    checkout = tmp_path / "checkout"
    elsewhere = tmp_path / "elsewhere"
    checkout.mkdir()
    elsewhere.mkdir()
    monkeypatch.chdir(checkout)
    monkeypatch.setenv("KIROCREW_PROJECT_DIR", ".")
    gateway_roots = github_runner.agent_writable_roots()
    assert platform_compat.strip_extended_length_prefix(checkout.resolve()) in gateway_roots
    forwarded = provider_check_settings.provider_check_env()["KIROCREW_PROJECT_DIR"]
    # The child starts in another working directory, with the forwarded spelling.
    monkeypatch.chdir(elsewhere)
    monkeypatch.setenv("KIROCREW_PROJECT_DIR", forwarded)
    assert github_runner.agent_writable_roots() == gateway_roots


def test_a_child_refuses_a_tool_in_a_checkout_named_relatively(monkeypatch, tmp_path) -> None:
    _model_ownership(monkeypatch)
    monkeypatch.setattr(github_runner, "agent_writable_roots", _REAL_AGENT_WRITABLE_ROOTS)
    checkout = tmp_path / "checkout"
    elsewhere = tmp_path / "elsewhere"
    planted = _executable(checkout / "bin")
    elsewhere.mkdir()
    monkeypatch.chdir(checkout)
    monkeypatch.setenv("KIROCREW_PROJECT_DIR", ".")
    assert sdk.vetted_executable(str(planted)) is None
    settings = provider_check_settings.provider_check_env()
    monkeypatch.chdir(elsewhere)
    monkeypatch.setenv(constants.KIROCREW_SPAWNED_ENV, constants.KIROCREW_SPAWNED_VALUE)
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    assert sdk.vetted_executable(str(planted)) is None


def test_a_relative_workspace_root_is_sent_as_the_gateway_resolved_it(
    monkeypatch, tmp_path
) -> None:
    from kiro_crew.config.loader import workspace_root

    _pin_default_workspace(monkeypatch, tmp_path)
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    monkeypatch.chdir(first)
    monkeypatch.setenv("KIROCREW_WORKSPACE", "relative-workspace")
    gateway_root = workspace_root()
    forwarded = provider_check_settings.provider_check_env()["KIROCREW_WORKSPACE"]
    assert forwarded == str(gateway_root)
    monkeypatch.chdir(second)
    monkeypatch.setenv("KIROCREW_WORKSPACE", forwarded)
    assert workspace_root(create=False) == gateway_root


def test_a_saved_workspace_that_cannot_be_made_is_sent_as_the_fallback_in_use(
    monkeypatch, tmp_path
) -> None:
    from kiro_crew.config import loader_locations
    from kiro_crew.config.loader import workspace_root

    base = _pin_default_workspace(monkeypatch, tmp_path)
    blocker = tmp_path / "blocker"
    blocker.write_text("a file, so no folder can be made under it\n", encoding="utf-8")
    monkeypatch.delenv("KIROCREW_WORKSPACE", raising=False)
    saved = loader_locations._workspace_dir_file()
    saved.parent.mkdir(parents=True, exist_ok=True)
    saved.write_text(str(blocker / "workspace"), encoding="utf-8")
    in_use = workspace_root()
    assert in_use == Path(os.path.realpath(base / loader_locations._WORKSPACE_DIR_NAME))
    forwarded = provider_check_settings.provider_check_env()["KIROCREW_WORKSPACE"]
    assert forwarded == str(in_use)
    assert not forwarded.startswith(str(blocker))


@pytest.mark.parametrize("spelled", [os.path.join("a", "b"), os.path.join("..", "c"), "."])
def test_a_relative_path_is_qualified_on_this_directory_unnormalized(
    monkeypatch, tmp_path, spelled
) -> None:
    monkeypatch.chdir(tmp_path)
    qualified = provider_check_settings.qualify_path(spelled)
    assert qualified == os.path.join(os.getcwd(), spelled)
    assert provider_check_settings.is_fully_qualified(qualified)
    assert not provider_check_settings.is_fully_qualified(spelled)
    assert provider_check_settings.qualify_path(str(tmp_path)) == str(tmp_path)


def test_a_fully_qualified_path_is_kept_without_reading_the_working_directory(
    monkeypatch, tmp_path
) -> None:
    def removed_directory():
        raise FileNotFoundError("the working directory was removed")

    monkeypatch.setattr(provider_check_settings.os, "getcwd", removed_directory)
    assert provider_check_settings.qualify_path(str(tmp_path)) == str(tmp_path)


@pytest.mark.skipif(
    not platform_compat.IS_WINDOWS, reason="drives and UNC shares are Windows forms"
)
def test_a_windows_drive_less_path_takes_this_drive_and_a_share_is_kept(
    monkeypatch, tmp_path
) -> None:
    monkeypatch.chdir(tmp_path)
    drive = os.path.splitdrive(os.getcwd())[0]
    assert not provider_check_settings.is_fully_qualified("\\checkout")
    assert provider_check_settings.qualify_path("\\checkout") == drive + "\\checkout"
    share = "\\\\server\\share\\checkout"
    assert provider_check_settings.is_fully_qualified(share)
    assert provider_check_settings.qualify_path(share) == share
    assert not provider_check_settings.is_fully_qualified(drive + "checkout")
    assert provider_check_settings.qualify_path(drive + "checkout") == os.path.join(
        os.getcwd(), "checkout"
    )


@pytest.mark.parametrize(
    "workspace, project, strict",
    [
        ("<absolute>", None, False),
        ("<absolute>", "<absolute>", False),
        (None, None, True),
        ("relative-workspace", None, True),
        ("<absolute>", ".", True),
        # Drive-less on Windows, a relative name elsewhere: neither names one place.
        ("<absolute>", "\\checkout", True),
        # A root the child cannot use is as good as untold.
        ("<missing>", None, True),
    ],
)
def test_a_child_sent_a_root_that_is_not_fully_qualified_checks_strictly(
    monkeypatch, tmp_path, workspace, project, strict
) -> None:
    calls: list[tuple[tuple, dict]] = []

    def recorder(*args, **kwargs):
        calls.append((args, kwargs))
        return "/vetted/probe-tool"

    (tmp_path / "root").mkdir()

    def spelled(value: str) -> str:
        if value == "<missing>":
            return str(tmp_path / "missing")
        return str(tmp_path / "root") if value == "<absolute>" else value

    monkeypatch.setattr("kiro_crew.github_runner.validate_provider_executable", recorder)
    monkeypatch.setenv(constants.KIROCREW_SPAWNED_ENV, constants.KIROCREW_SPAWNED_VALUE)
    monkeypatch.setenv(github_runner.STRICT_PROVIDER_BIN_ENV, "0")
    if workspace is None:
        monkeypatch.delenv("KIROCREW_WORKSPACE", raising=False)
    else:
        monkeypatch.setenv("KIROCREW_WORKSPACE", spelled(workspace))
    if project is not None:
        monkeypatch.setenv("KIROCREW_PROJECT_DIR", spelled(project))
    assert sdk.vetted_executable("/found/probe-tool") == "/vetted/probe-tool"
    assert calls == [(("/found/probe-tool",), {"require_protected": True} if strict else {})]


@pytest.mark.skipif(not platform_compat.IS_WINDOWS, reason="a UNC share is a Windows form")
def test_a_child_sent_a_share_as_its_project_root_is_told(monkeypatch, tmp_path) -> None:
    calls: list[dict] = []
    monkeypatch.setattr(
        "kiro_crew.github_runner.validate_provider_executable",
        lambda path, **kwargs: calls.append(kwargs) or path,
    )
    monkeypatch.setenv(constants.KIROCREW_SPAWNED_ENV, constants.KIROCREW_SPAWNED_VALUE)
    monkeypatch.setenv(github_runner.STRICT_PROVIDER_BIN_ENV, "0")
    (tmp_path / "ws").mkdir()
    monkeypatch.setenv("KIROCREW_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("KIROCREW_PROJECT_DIR", "\\\\server\\share\\checkout")
    assert sdk.vetted_executable("C:\\found\\probe-tool.exe") is not None
    assert calls == [{}]


@pytest.mark.parametrize("raised", [ValueError("refused"), OSError("gone"), RuntimeError("loop")])
def test_every_refusal_of_the_check_is_none(monkeypatch, raised) -> None:
    def refuse(path):
        raise raised

    monkeypatch.setattr("kiro_crew.github_runner.validate_provider_executable", refuse)
    assert sdk.vetted_executable("/found/probe-tool") is None


def test_an_empty_answer_of_the_check_is_none(monkeypatch) -> None:
    monkeypatch.setattr("kiro_crew.github_runner.validate_provider_executable", lambda path: "")
    assert sdk.vetted_executable("/found/probe-tool") is None


@pytest.mark.parametrize("value", [None, b"/usr/bin/rg", 3, ["/usr/bin/rg"]])
def test_a_path_that_is_not_a_str_is_refused_before_the_check(monkeypatch, value) -> None:
    asked: list[object] = []
    monkeypatch.setattr(
        "kiro_crew.github_runner.validate_provider_executable", lambda path: asked.append(path)
    )
    assert sdk.vetted_executable(value) is None
    assert asked == []


def test_the_check_offers_no_option_of_the_private_check() -> None:
    assert list(inspect.signature(sdk.vetted_executable).parameters) == ["path"]


def test_a_bare_name_on_path_is_refused_because_nothing_is_looked_up(monkeypatch, tmp_path) -> None:
    tool = _executable(tmp_path / "bin")
    monkeypatch.setenv("PATH", str(tool.parent))
    assert sdk.vetted_executable(tool.name) is None


def test_a_missing_file_and_a_directory_are_refused(tmp_path) -> None:
    folder = tmp_path / "folder"
    folder.mkdir()
    assert sdk.vetted_executable(str(tmp_path / "missing")) is None
    assert sdk.vetted_executable(str(folder)) is None


@pytest.mark.skipif(platform_compat.IS_WINDOWS, reason="Windows has no execute bit")
def test_a_file_without_the_execute_bit_is_refused(tmp_path) -> None:
    plain = tmp_path / "plain"
    plain.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    plain.chmod(0o644)
    assert sdk.vetted_executable(str(plain)) is None


def test_an_executable_in_the_tree_the_agent_writes_is_refused(monkeypatch, tmp_path) -> None:
    monkeypatch.delenv(github_runner.STRICT_PROVIDER_BIN_ENV, raising=False)
    monkeypatch.setenv("KIROCREW_PROJECT_DIR", str(tmp_path / "checkout"))
    planted = _executable(tmp_path / "checkout" / "bin")
    assert sdk.vetted_executable(str(planted)) is None


def test_the_check_answers_exactly_what_the_private_check_answers(monkeypatch, tmp_path) -> None:
    monkeypatch.delenv(github_runner.STRICT_PROVIDER_BIN_ENV, raising=False)
    tool = _executable(tmp_path / "tools")
    folder = tmp_path / "folder"
    folder.mkdir()
    candidates = [str(tool), tool.name, str(tmp_path / "missing"), str(folder)]
    for candidate in candidates:
        assert sdk.vetted_executable(candidate) == _private_check_or_none(candidate), candidate
