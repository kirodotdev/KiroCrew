"""The hooks checks keep their answer when the path resolver is slow or busy.

Two checks read the resolver while they judge the user's hooks folder:

* The file-edit gate fences ``agent.kiro_hooks_dir`` with rows walked from the setting
  (``security.paths._configured_kiro_hooks_dir_rows``), each walk bounded by
  ``kiro_hooks_dir.READ_BUDGET_SECS``. The rows do not depend on the path being judged,
  so a call naming many paths reads them once inside its ``bounded_judgment``, a stalled
  or unreadable answer included, instead of once per path.
* The setting's verdict (``kiro_hooks_dir.configured_dir_accepted``) judges the walk's
  canonical answer inline off the event loop, so a busy resolver pool cannot read the
  person's folder as a rejected setting, which the seal would leave writable. An answer
  that cannot be verified refuses instead.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

from kiro_crew import sandbox
from kiro_crew.hooks import TOOL_DENY, HookManager, HooksConfig
from kiro_crew.security import paths as security_paths
from kiro_crew.security.paths_resolver import bounded_judgment

_POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="POSIX paths only")


@pytest.fixture
def home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A throwaway ``$HOME`` with no kiro-cli home override."""
    home = (tmp_path / "home").resolve()
    (home / "notes").mkdir(parents=True)
    (home / ".kiro" / "hooks").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("KIRO_HOME", raising=False)
    return home


@pytest.fixture
def reads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Each walk of the configured rows, which answer the folder ``my-hooks``."""
    walked: list[str] = []

    def rows() -> list[str]:
        walked.append("walked")
        return ["my-hooks"]

    monkeypatch.setattr(security_paths, "_configured_kiro_hooks_dir_rows_unbounded", rows)
    return walked


def _unverifiable(path_str: str, base_dir: str | None = None) -> str:
    """The pool gate's answer while it misses its budget: a refusal, not a match."""
    from kiro_crew.security.paths import UNVERIFIABLE_PATH_PREFIX

    return f"{UNVERIFIABLE_PATH_PREFIX} (symlink resolution did not complete in time)"


def _set_configured_hooks_dir(value: str) -> None:
    from kiro_crew.config import config_path

    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"agent": {"kiro_hooks_dir": value}}), encoding="utf-8")


def test_a_judgment_reads_the_rows_once_and_each_call_outside_one_reads_them(
    home: Path, reads: list[str]
) -> None:
    targets = [str(home / "notes" / name) for name in ("a.txt", "b.txt", "c.txt")]
    for target in targets:
        assert security_paths.sensitive_write_path_refusal(target) is None
    assert len(reads) == 3  # outside a judgment: one read per path
    with bounded_judgment():
        for target in targets:
            assert security_paths.sensitive_write_path_refusal(target) is None
        with bounded_judgment():  # a nested block shares the open judgment's read
            assert security_paths.sensitive_write_path_refusal(targets[0]) is None
    assert len(reads) == 4
    with bounded_judgment():  # the next judgment reads them again
        assert security_paths.sensitive_write_path_refusal(targets[0]) is None
    assert len(reads) == 5


@pytest.mark.parametrize("failure_kind", ["stalled", "unreadable"])
def test_a_failed_read_refuses_every_path_of_its_judgment_without_reading_again(
    home: Path, monkeypatch: pytest.MonkeyPatch, failure_kind: str
) -> None:
    from kiro_crew import kiro_hooks_dir
    from kiro_crew.security.paths import UNVERIFIABLE_PATH_PREFIX

    failure: Exception = (
        kiro_hooks_dir.HooksDirStalled()
        if failure_kind == "stalled"
        else kiro_hooks_dir.HooksDirUnreadable("/home/x/my-hooks")
    )
    waits: list[str] = []

    def failing(read: object) -> object:
        waits.append("waited")
        raise failure

    monkeypatch.setattr(kiro_hooks_dir, "read_bounded", failing)
    targets = [str(home / "notes" / name) for name in ("a.txt", "b.txt", "c.txt")]
    with bounded_judgment():
        for target in targets:
            refusal = security_paths.sensitive_write_path_refusal(target)
            assert refusal is not None and refusal.startswith(UNVERIFIABLE_PATH_PREFIX), target
    assert len(waits) == 1
    with bounded_judgment():  # the next judgment asks again
        assert security_paths.sensitive_write_path_refusal(targets[0]) is not None
    assert len(waits) == 2


@_POSIX_ONLY
def test_an_edit_naming_many_paths_reads_the_rows_once_and_judges_every_path(
    home: Path, reads: list[str]
) -> None:
    """The last path is in the configured folder, so the refusal shows every path was judged."""
    edits = [{"path": str(home / "notes" / f"{n}.txt")} for n in range(5)]
    edits.append({"path": str(home / "my-hooks" / "guard.json")})
    decision = HookManager(HooksConfig.from_dict({})).on_tool_call(
        "Editing", session_key="cli_chat", tool_kind="edit", raw_params={"operations": edits}
    )
    assert decision.action == TOOL_DENY
    assert str(home / "my-hooks" / "guard.json") in decision.reason
    assert len(reads) == 1


@_POSIX_ONLY
def test_a_busy_resolver_pool_never_leaves_the_configured_folder_unsealed(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import kiro_hooks_dir

    configured = home / "dotfiles" / "hooks"
    configured.mkdir(parents=True)
    _set_configured_hooks_dir(str(configured))
    assert str(configured) in sandbox._materialize_kiro_hooks_dirs(create=False).targets
    # The pool's bounded gate refuses every path as unverifiable, as it does when its
    # children miss their budget; the verdict for the walk's answer must not follow it.
    monkeypatch.setattr(security_paths, "sensitive_path_refusal", _unverifiable)
    assert str(configured) in sandbox._materialize_kiro_hooks_dirs(create=False).targets
    assert kiro_hooks_dir.configured_dir_accepted(str(configured)) is True


def test_an_unverifiable_verdict_on_the_event_loop_refuses_instead_of_rejecting(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kiro_crew import kiro_hooks_dir

    configured = home / "dotfiles" / "hooks"
    configured.mkdir(parents=True)
    monkeypatch.setattr(security_paths, "sensitive_path_refusal", _unverifiable)

    async def verdict() -> bool:
        return kiro_hooks_dir.configured_dir_accepted(str(configured))

    with pytest.raises(kiro_hooks_dir.HooksDirUnreadable):
        asyncio.run(verdict())
    # A sensitive folder is still a rejected setting, not a refusal.
    (home / ".ssh").mkdir()
    assert kiro_hooks_dir.configured_dir_accepted(str(home / ".ssh")) is False
