"""``register_hook`` replaces ``hooks.json`` only with a file it wrote whole.

``write(2)`` may report fewer bytes than it was given, with no error, when a disk
or a quota fills mid-buffer. ``hooks.json`` is shared with ``ScriptHookStore``,
whose script hooks sit under its ``hooks`` key, so a cut file there loads no
script hook on the next start and makes every later ``register_hook`` answer
"hooks.json is corrupted". The tool writes through ``webhooks.write_json_atomic``:
every byte lands or the call raises, the previous file stays, and the agent is
told the registration was not saved.

The faults are faked at ``os.write`` and ``os.replace``; no real disk is filled.
"""

from __future__ import annotations

import errno
import json
import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from kiro_crew.mcp_tools import control

_HOOK_ID = "deploy-done"
_NOT_SAVED = "Error: the hook registration was not saved, hooks.json is unchanged: "
_SEED = {
    "hooks": [
        {"id": f"guard-{n}", "event": "preToolUse", "command": f"check-{n} --strict"}
        for n in range(6)
    ],
    "review:pr-1": {"session_key": "hook:review:pr-1", "context_summary": "s" * 400},
}


@pytest.fixture(autouse=True)
def sel():
    with patch.object(control.mcp_core, "sel", return_value=MagicMock()) as sel_factory:
        yield sel_factory.return_value


def _hooks_path() -> Path:
    return control.mcp_core.config_dir() / "hooks.json"


def _seed() -> bytes:
    path = _hooks_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(json.dumps(_SEED, indent=2).encode("utf-8"))
    return path.read_bytes()


def _register(summary: str = "x" * 200) -> str:
    with patch.object(control.mcp_core, "_resolve_session_key_strict", return_value=""):
        return control.register_hook(
            "register_hook", {"hook_id": _HOOK_ID, "context_summary": summary}
        )


def _temps() -> list[str]:
    return sorted(p.name for p in _hooks_path().parent.iterdir() if ".tmp" in p.name)


class _CutWrites:
    """``os.write`` that cuts the staged ``hooks.json`` payload short.

    The payload is the first write that carries the new hook id. *first* is how
    much of it lands (``"half"`` or ``"none"``); *then* is what every later write
    on that descriptor does: ``"enospc"`` raises as a full disk does, ``"zero"``
    reports no progress, ``"half"`` keeps landing half of what it is given, as a
    disk with room left does.
    """

    def __init__(self, first: str, then: str) -> None:
        self.first, self.then = first, then
        self.fd: int | None = None
        self.calls: list[tuple[int, int]] = []
        self._real = os.write

    def __call__(self, fd: int, data) -> int:  # type: ignore[no-untyped-def]
        raw = bytes(data)
        if self.fd is None and _HOOK_ID.encode() in raw:
            self.fd = fd
            return self._land(fd, raw, self.first)
        if fd == self.fd:
            return self._land(fd, raw, self.then)
        return self._real(fd, data)

    def _land(self, fd: int, raw: bytes, how: str) -> int:
        if how == "enospc":
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
        count = 0 if how in ("none", "zero") else max(1, len(raw) // 2)
        written = self._real(fd, raw[:count]) if count else 0
        self.calls.append((len(raw), written))
        return written


@pytest.mark.parametrize(
    ("first", "then"),
    [("half", "enospc"), ("half", "zero"), ("none", "zero")],
    ids=["half-then-disk-full", "half-then-no-progress", "nothing-written"],
)
def test_a_write_that_comes_back_short_keeps_the_previous_file(
    sel: MagicMock, first: str, then: str
) -> None:
    before = _seed()
    cut = _CutWrites(first, then)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(os, "write", cut)
        result = _register()

    assert cut.calls, "premise: the staged payload went through os.write"
    assert result.startswith(_NOT_SAVED)
    assert "Hook registered" not in result
    assert _hooks_path().read_bytes() == before
    assert _temps() == []
    sel.log_tool_invocation.assert_not_called()


def test_a_short_first_write_creates_no_hooks_file() -> None:
    path = _hooks_path()
    assert not path.exists(), "premise: a fresh data home has no hooks.json"
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(os, "write", _CutWrites("half", "enospc"))
        result = _register()

    assert result.startswith(_NOT_SAVED)
    assert not path.exists()
    assert _temps() == []


def test_a_failed_update_keeps_the_hook_registered_with_its_previous_context() -> None:
    _seed()
    assert _register("first context").splitlines()[0] == f"Hook registered: {_HOOK_ID}"
    before = _hooks_path().read_bytes()
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(os, "write", _CutWrites("half", "enospc"))
        result = _register("second context")

    assert result.startswith(_NOT_SAVED)
    assert "not registered" not in result
    assert _hooks_path().read_bytes() == before
    assert json.loads(before)[_HOOK_ID]["context_summary"] == "first context"


def test_short_counts_with_room_left_still_write_the_whole_file(sel: MagicMock) -> None:
    _seed()
    cut = _CutWrites("half", "half")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(os, "write", cut)
        result = _register()

    assert result.splitlines()[0] == f"Hook registered: {_HOOK_ID}"
    raw = _hooks_path().read_bytes()
    saved = json.loads(raw)
    assert raw == json.dumps(saved, indent=2).encode("utf-8")
    assert saved["hooks"] == _SEED["hooks"]
    assert saved["review:pr-1"] == _SEED["review:pr-1"]
    assert saved[_HOOK_ID]["session_key"] == f"hook:{_HOOK_ID}"
    assert len(cut.calls) > 1, "premise: the payload took more than one write"
    assert _temps() == []
    sel.log_tool_invocation.assert_called_once()


def test_a_rename_that_fails_is_an_error_answer_and_keeps_the_previous_file(
    sel: MagicMock,
) -> None:
    before = _seed()
    real_replace = os.replace

    def _refused(src, dst, *args, **kwargs):  # type: ignore[no-untyped-def]
        if os.path.basename(str(dst)) == "hooks.json":
            raise PermissionError(errno.EACCES, "simulated refusal replacing hooks.json")
        return real_replace(src, dst, *args, **kwargs)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(os, "replace", _refused)
        result = _register()

    assert result.startswith(_NOT_SAVED)
    assert _hooks_path().read_bytes() == before
    assert _temps() == []
    sel.log_tool_invocation.assert_not_called()


def test_a_good_write_is_the_same_file_as_before_the_fix() -> None:
    _seed()
    result = _register()

    assert result.splitlines()[0] == f"Hook registered: {_HOOK_ID}"
    path = _hooks_path()
    raw = path.read_bytes()
    saved = json.loads(raw)
    assert list(saved) == ["hooks", "review:pr-1", _HOOK_ID]
    assert raw == json.dumps(saved, indent=2).encode("utf-8")
    assert sorted(saved[_HOOK_ID]) == sorted(
        ["session_key", "execution_context", "context_summary", "registered_at", "compat_flags"]
    )
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600
    assert _temps() == []
