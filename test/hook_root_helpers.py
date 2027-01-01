"""Hook tests plant their scripts under a directory the hook-path class admits.

``kiro_hooks._validate_hook_command`` refuses a hook path that holds ``(``, ``)``, ``~`` or other
shell syntax, and on POSIX a space, by design: the command comes from an LLM-writable config and a
shell runs it. pytest's ``tmp_path`` and the suite's isolated kiro home both live under
``$TMPDIR``, so under a ``TMPDIR`` holding one of those characters no hook planted there can
load. A test that expects the hook loaded then fails, and one that expects it refused passes
without reaching the branch it is about.

A test module that plants a hook imports both fixtures below::

    from hook_root_helpers import admitted_tmp_path_fixture, hook_plant_root_fixture  # noqa: F401

``hook_plant_root`` (autouse) makes one directory per test under the run's short root
(:func:`tmpdir_helpers.short_tmp_base`, which the rootdir conftest creates under ``/tmp`` on
POSIX whatever ``TMPDIR`` says), points ``kiro_crew.agent._DEFAULT_KIRO_HOOKS_DIR``, the
folder autoimport and the rescan endpoint scan, at ``<root>/.kiro/hooks``, and removes the
directory after the test. The module's ``tmp_path`` is that same directory, so the scripts a
test plants, the ``kiro_hooks_dir`` it configures and the folder the product scans all lie
under one admitted root, whatever ``TMPDIR`` the run uses.

The fixtures that pin ``Path.home()`` to ``tmp_path`` stay as they are written, so the home
they pin is this directory too. They need exactly that: the product scans a custom
``kiro_hooks_dir`` only when it resolves under ``Path.home()``, so the home has to hold the
plants.

When the directory made there is refused anyway (a Windows temp folder under a profile folder
whose name holds a ``(``, or a short root whose account segment holds a non-ASCII letter),
the test fails and names the refused character. It is never skipped: a hook test that skips
under an unusual temp root stops running without anyone seeing it.
``test/test_hook_root_plant_sites.py`` holds every module that plants a hook to the import.

Each fixture is imported by its function name and requested by its fixture name, like
``webhooks_api_helpers.wired_fixture``, so a test's ``tmp_path`` parameter does not shadow an
imported name. Shared through a helpers module, the repo's convention, since a test module
is not importable from another one.
"""

from __future__ import annotations

import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from tmpdir_helpers import SHORT_TMP_PREFIX, short_tmp_base

from kiro_crew import agent
from kiro_crew.agent_materialization import kiro_hooks


@contextmanager
def admitted_hook_root() -> Iterator[Path]:
    """A new directory under the run's short root that the hook-path class admits.

    Yielded resolved, because the class judges the resolved path of a hook as well as its
    spelling, and removed on exit. Fails the calling test, naming the first refused
    character and the folder it was made under, when the class refuses it anyway.
    """
    with tempfile.TemporaryDirectory(
        prefix=SHORT_TMP_PREFIX + "hook-", dir=short_tmp_base()
    ) as made:
        root = Path(made).resolve()
        if not kiro_hooks._SAFE_PATH_RE.match(str(root)):
            pytest.fail(
                "no hook plant root the hook-path class admits can be made here: it refuses "
                f"{kiro_hooks._first_refused_char(str(root))} in {root}, made under "
                f"{Path(made).parent}",
                pytrace=False,
            )
        yield root


@pytest.fixture(autouse=True, name="hook_plant_root")
def hook_plant_root_fixture(_floor_monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    """This test's admitted root, with the default hooks folder the product scans inside it."""
    with admitted_hook_root() as root:
        _floor_monkeypatch.setattr(agent, "_DEFAULT_KIRO_HOOKS_DIR", root / ".kiro" / "hooks")
        yield root


@pytest.fixture(name="tmp_path")
def admitted_tmp_path_fixture(hook_plant_root: Path) -> Path:
    """The importing module's ``tmp_path``: this test's admitted hook plant root."""
    return hook_plant_root


@pytest.fixture(autouse=True, name="no_git_bash")
def no_git_bash_fixture(_floor_monkeypatch: pytest.MonkeyPatch) -> None:
    """Write each ``.sh`` hook as on a Windows machine without Git for Windows' bash.

    On Windows the merge hands a ``.sh`` script to Git for Windows' bash when one is in its
    install folder, so the command it writes depends on the machine. A module that pins
    what the merge keeps, not that command, imports this fixture so its spec holds the same
    command on every host; ``test_kiro_hooks_shell_command.py`` pins the command itself.
    It changes nothing on macOS or Linux.
    """
    _floor_monkeypatch.setattr(kiro_hooks, "_windows_bash_prefix", lambda: None)


def spec_hook_lines(hooks: dict) -> dict:
    """A spec's object-form *hooks* with each command as cmd.exe runs it.

    On Windows the merge ends each user hook's command with PowerShell's exit line
    (``kiro_hooks._WINDOWS_EXIT_CODE_LINE``); a module that pins which hooks the merge
    keeps reads them without it. ``test_kiro_hooks_shell_command.py`` pins the line itself.
    It changes nothing on macOS or Linux.
    """
    return {
        event: (
            [
                (
                    {**entry, "command": kiro_hooks._spec_hook_line(entry["command"])}
                    if isinstance(entry, dict) and isinstance(entry.get("command"), str)
                    else entry
                )
                for entry in entries
            ]
            if isinstance(entries, list)
            else entries
        )
        for event, entries in hooks.items()
    }
