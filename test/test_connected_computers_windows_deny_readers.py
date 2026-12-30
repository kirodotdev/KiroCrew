"""A Windows connected computer's command meets the Windows deny readers on any gateway.

The rm floor picks its Windows reader from the gateway's own system, so on a
Linux or macOS gateway ``del /s /q C:\\*`` bound for a Windows computer read as
nothing. The deny-rules tier now reads such a call the Windows way too
(``guest_platform.windows_reading``), keyed on the guest root the
permission-event builder tagged, and refuses when either reading refuses.
"""

from __future__ import annotations

import pytest

from kiro_crew import platform_compat
from kiro_crew.platform.guest_paths import GuestPathParams, guest_windows_call
from kiro_crew.security import guest_platform, is_denied

# Whole-disk wipes a Windows computer runs through cmd.exe.
_CMD_ROOT_WIPES = (
    r"del /s /q C:\*",
    r"erase /s /q C:\*",
    r"rd /s /q C:\ ",
    r"rmdir /s /q C:\ ",
)


# A protected-branch publish through a Windows path to git.exe: cmd.exe runs it as git.
_WINDOWS_GIT_PUBLISH = r"C:\Git\cmd\git.exe push origin main"


# The same wipe and publish with cmd's ``^`` escapes, which cmd.exe drops before it runs them.
_CMD_ESCAPED = (
    r"d^el /s /q C:\*",
    r"del /s /q C:^\*",
    "git pu" + r"sh origin ma^in",
)


@pytest.mark.parametrize(
    ("text", "read"),
    [
        (r"d^el /s /q C:\*", r"del /s /q C:\*"),
        (r"del /s /q C:^\*", r"del /s /q C:\*"),
        ("a^^b", "a^b"),
        ('echo "a^b" c^d', 'echo "a^b" cd'),
        ("x^", "x"),
        ("plain", "plain"),
    ],
)
def test_cmd_escapes_are_applied_as_cmd_reads_them(text: str, read: str) -> None:
    assert guest_platform.cmd_escapes_applied(text) == read


@pytest.fixture
def posix_gateway(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(platform_compat, "IS_WINDOWS", False)


@pytest.mark.parametrize("cmd", _CMD_ROOT_WIPES)
def test_a_posix_gateway_reads_a_windows_guest_wipe_the_windows_way(
    posix_gateway: None, cmd: str
) -> None:
    assert is_denied(cmd.rstrip()) is None  # the gateway's own reading: not a root here
    with guest_platform.windows_reading():
        assert is_denied(cmd.rstrip()) is not None, cmd


def test_the_git_publish_floor_reads_a_windows_guest_publish_the_windows_way(
    posix_gateway: None,
) -> None:
    with guest_platform.windows_reading():
        assert is_denied(_WINDOWS_GIT_PUBLISH) is not None


def test_the_windows_reading_ends_with_its_block(posix_gateway: None) -> None:
    with guest_platform.windows_reading():
        assert guest_platform.reads_windows()
    assert not guest_platform.reads_windows()
    with guest_platform.windows_reading(False):
        assert not guest_platform.reads_windows()


def test_an_inactive_block_inside_an_active_one_keeps_the_windows_reading(
    posix_gateway: None,
) -> None:
    with guest_platform.windows_reading():
        with guest_platform.windows_reading(False):
            assert guest_platform.reads_windows()


def test_only_a_tagged_windows_guest_call_turns_the_reading_on() -> None:
    assert guest_windows_call(GuestPathParams({"command": "dir"}, root="C:\\work"))
    assert guest_windows_call(GuestPathParams({"command": "dir"}, root="\\\\server\\share\\work"))
    assert not guest_windows_call(GuestPathParams({"command": "ls"}, root="/home/u/work"))
    # Untagged arguments are model input: a root key in them never counts.
    assert not guest_windows_call({"command": "dir", "root": "C:\\work"})
    assert not guest_windows_call(None)


def test_the_deny_tier_refuses_a_windows_guest_wipe_on_a_posix_gateway(posix_gateway: None) -> None:
    from types import SimpleNamespace

    # The facade binds the tier's names; tiers run on its globals.
    from kiro_crew import hooks

    class _Authority:
        def is_denied(self, target, auto_deny_tools, **kwargs):  # noqa: ANN001
            shells = {k: kwargs[k] for k in ("posix_shell", "posix_shell_only") if k in kwargs}
            return is_denied(target, **shells)

        def effective_patterns(self):  # noqa: ANN201
            return []

    def facts(root: str, command: str = "del /s /q C:\\*") -> SimpleNamespace:
        call = SimpleNamespace(
            raw_params=GuestPathParams({"command": command}, root=root), title="x"
        )
        return SimpleNamespace(
            authority=_Authority(),
            denied_regexes=None,
            denied_notes=None,
            deny_waivers=None,
            deny_targets=[command],
            config=SimpleNamespace(auto_deny_tools=[]),
            call=call,
            judged_title="x",
        )

    refused = hooks._tier_deny_rules(facts("C:\\work"), None)  # type: ignore[arg-type]
    assert refused is not None
    assert hooks._tier_deny_rules(facts("/home/u/work"), None) is None  # type: ignore[arg-type]
    assert hooks._tier_deny_rules(facts("C:\\work", _WINDOWS_GIT_PUBLISH), None) is not None  # type: ignore[arg-type]
    # The POSIX reading still runs for a Windows guest: what it refuses stays refused.
    assert hooks._tier_deny_rules(facts("C:\\work", "rm -rf /"), None) is not None  # type: ignore[arg-type]
    # cmd drops each ``^`` before it runs the line, so an escaped spelling is the same command.
    for escaped in _CMD_ESCAPED:
        assert hooks._tier_deny_rules(facts("C:\\work", escaped), None) is not None, escaped  # type: ignore[arg-type]
