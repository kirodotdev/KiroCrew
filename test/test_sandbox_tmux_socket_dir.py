"""Sandboxed commands get a tmux socket directory of their own (Linux namespace backend).

``/tmp`` is shared with the host, so a sandboxed ``tmux`` would otherwise use the user's
own socket directory and the server ``$TMUX`` names. The gateway makes
``/tmp/kirocrew-<uid>`` (mode 0700) before each namespace spawn and the launcher's
``scrub_env`` points ``TMUX_TMPDIR`` at it and drops ``TMUX`` / ``TMUX_PANE``. These tests
drive the directory helper (with a base directory of their own: the suite's guard keeps
every other test off the host's real one), the plan and payload, and the environment
scrub. ``test_sandbox_tmux_real_sandbox.py`` runs real tmux under the real sandbox.
"""

from __future__ import annotations

import logging
import os
import stat
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from kiro_crew import sandbox, sandbox_argv, sandbox_plan
from kiro_crew.sandbox_plan import BACKEND_NAMESPACE, BACKEND_SEATBELT, SandboxRequest

try:
    from kiro_crew import sandbox_tmux
except ImportError:  # prove.py runs these tests against the base, which has no helper
    sandbox_tmux = None

pytestmark = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="the namespace sandbox is Linux-only"
)

#: The real helper; the suite's guard replaces the module attribute for every test.
_REAL_DIR = getattr(sandbox_tmux, "_tmux_socket_dir", None)
_TMUX_KEYS = ("TMUX", "TMUX_PANE", "TMUX_TMPDIR")


@pytest.fixture
def warned(monkeypatch: pytest.MonkeyPatch) -> None:
    """Start each test before this process has warned."""
    if sandbox_tmux is not None:
        monkeypatch.setattr(sandbox_tmux, "_tmux_socket_dir_warned", False)


def _warnings(caplog: pytest.LogCaptureFixture, base: Path) -> list[str]:
    # Only the helper's own warnings about a path under this test's base.
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == "kiro_crew.sandbox"
        and r.levelno == logging.WARNING
        and f"{base}{os.sep}" in r.getMessage()
    ]


def test_a_missing_directory_is_made_private_to_this_uid(tmp_path: Path, warned: None) -> None:
    uid = os.getuid()
    made = _REAL_DIR(uid, base=str(tmp_path))
    assert made == str(tmp_path / f"kirocrew-{uid}")
    st = os.lstat(made)
    assert stat.S_ISDIR(st.st_mode) and st.st_uid == uid
    assert stat.S_IMODE(st.st_mode) & 0o077 == 0
    # Every spawn asks again, and an existing private directory is taken as it is.
    (Path(made) / f"tmux-{uid}").mkdir(mode=0o700)
    assert _REAL_DIR(uid, base=str(tmp_path)) == made
    assert (Path(made) / f"tmux-{uid}").is_dir()


def _file(path: Path) -> None:
    path.write_text("", encoding="utf-8")


def _link(path: Path) -> None:
    target = path.parent / "elsewhere"
    target.mkdir(mode=0o700)
    path.symlink_to(target)


def _wide(path: Path) -> None:
    path.mkdir()
    path.chmod(0o755)


@pytest.mark.parametrize("make", [_file, _link, _wide], ids=["file", "link", "group-other"])
def test_an_unusable_path_is_left_as_it_is_and_warned_about_once(
    tmp_path: Path, warned: None, caplog: pytest.LogCaptureFixture, make
) -> None:
    uid = os.getuid()
    path = tmp_path / f"kirocrew-{uid}"
    make(path)
    before = os.lstat(path)
    with caplog.at_level(logging.WARNING):
        assert _REAL_DIR(uid, base=str(tmp_path)) == ""
        assert _REAL_DIR(uid, base=str(tmp_path)) == ""
    after = os.lstat(path)
    assert (after.st_mode, after.st_ino, after.st_uid) == (
        before.st_mode,
        before.st_ino,
        before.st_uid,
    )
    messages = _warnings(caplog, tmp_path)
    assert len(messages) == 1 and str(path) in messages[0]


def test_a_directory_another_uid_owns_is_not_used(
    tmp_path: Path, warned: None, caplog: pytest.LogCaptureFixture
) -> None:
    # This process made it, so for any other uid it is someone else's directory.
    other = os.getuid() + 1
    (tmp_path / f"kirocrew-{other}").mkdir(mode=0o700)
    with caplog.at_level(logging.WARNING):
        assert _REAL_DIR(other, base=str(tmp_path)) == ""
    assert "another user owns it" in _warnings(caplog, tmp_path)[0]


def test_a_base_it_cannot_write_in_is_warned_about(
    tmp_path: Path, warned: None, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.WARNING):
        assert _REAL_DIR(os.getuid(), base=str(tmp_path / "missing")) == ""
    assert len(_warnings(caplog, tmp_path)) == 1


def test_the_namespace_plan_reads_the_directory_for_this_uid(monkeypatch) -> None:
    calls: list[int] = []
    _count_directory_calls(monkeypatch, calls)
    request = SandboxRequest(tier="standard", backend=BACKEND_NAMESPACE)
    host = sandbox_argv._live_plan_host(request)
    assert calls == [os.getuid()] and getattr(host, "tmux_tmpdir", None) == "/x/k"
    payload = sandbox_plan.namespace_payload(sandbox_plan.plan_confinement(request, host))
    assert payload.get("tmux_tmpdir") == "/x/k"


def test_without_a_directory_the_payload_has_no_key() -> None:
    request = SandboxRequest(tier="strict", backend=BACKEND_NAMESPACE)
    host = sandbox_argv._live_plan_host(request)
    payload = sandbox_plan.namespace_payload(sandbox_plan.plan_confinement(request, host))
    assert getattr(host, "tmux_tmpdir", None) == "" and "tmux_tmpdir" not in payload


def test_the_seatbelt_plan_host_makes_no_directory(monkeypatch) -> None:
    calls: list[int] = []
    _count_directory_calls(monkeypatch, calls)
    host = sandbox_argv._live_plan_host(SandboxRequest(tier="strict", backend=BACKEND_SEATBELT))
    assert calls == [] and getattr(host, "tmux_tmpdir", None) == ""


@pytest.mark.parametrize("given", [{}, {"TMUX_TMPDIR": "/home/u/tmux"}])
@pytest.mark.parametrize("keep_session_bus", [0, 1])
def test_the_child_gets_the_planned_directory_and_no_inherited_server(
    tmp_path: Path, given: dict[str, str], keep_session_bus: int
) -> None:
    from test_sandbox_launcher_program import launch, payload

    environ = {"TMUX": "/tmp/tmux-7/default,123,0", "TMUX_PANE": "%3", "PATH": "/usr/bin", **given}
    extra = {"keep_session_bus": 1} if keep_session_bus else {}
    run = launch(tmp_path, payload(tmux_tmpdir="/tmp/kirocrew-7", **extra), environ=environ)
    program().scrub_env(run)
    assert "TMUX" not in run.environ and "TMUX_PANE" not in run.environ
    assert run.environ["TMUX_TMPDIR"] == "/tmp/kirocrew-7"
    assert run.environ["PATH"] == "/usr/bin"


@pytest.mark.parametrize("given", [{}, {"TMUX_TMPDIR": "/home/u/tmux"}])
def test_without_a_directory_only_the_inherited_server_is_dropped(
    tmp_path: Path, given: dict[str, str]
) -> None:
    from test_sandbox_launcher_program import launch, payload

    environ = {"TMUX": "/tmp/tmux-7/default,123,0", "TMUX_PANE": "%3", **given}
    run = launch(tmp_path, payload(), environ=environ)
    program().scrub_env(run)
    assert "TMUX" not in run.environ and "TMUX_PANE" not in run.environ
    assert run.environ.get("TMUX_TMPDIR") == given.get("TMUX_TMPDIR")


def test_sandbox_off_hands_the_command_back_unchanged(monkeypatch) -> None:
    calls: list[int] = []
    _count_directory_calls(monkeypatch, calls)
    wrapped, cleanup = sandbox.wrap_argv(["/bin/true"], "off")
    assert (wrapped, cleanup) == (["/bin/true"], None)
    assert calls == []


@pytest.mark.parametrize("tier", ["standard", "cc", "strict"])
def test_the_env_u_scrub_shared_with_delegation_names_no_tmux_key(monkeypatch, tier) -> None:
    """The Seatbelt ``env -u`` set, shared with the kiro-cli delegation and the
    first-party carve-out, is unchanged: it never names a tmux variable."""
    for key in _TMUX_KEYS:
        monkeypatch.setenv(key, "x")
    keys = sandbox_argv._sandbox_env_scrub_keys(tier, strip_python_env=True)
    assert not set(keys) & set(_TMUX_KEYS)


def test_the_unsandboxed_fail_open_path_hands_the_command_back_unchanged(monkeypatch) -> None:
    calls: list[int] = []
    _count_directory_calls(monkeypatch, calls)
    monkeypatch.setattr(sandbox, "_governance_sandbox_floor", lambda: None)
    monkeypatch.setattr(sandbox, "_inside_kirocrew_sandbox", lambda: False)
    monkeypatch.setattr(sandbox, "detect_backend", lambda **_: "none")
    monkeypatch.setattr(sandbox, "_allow_unsandboxed_exec", lambda: True)
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: MagicMock())
    assert sandbox.wrap_argv(["/bin/true"], "standard") == (["/bin/true"], None)
    assert calls == []


def test_the_kiro_cli_delegation_unsets_no_tmux_key(monkeypatch) -> None:
    calls: list[int] = []
    _count_directory_calls(monkeypatch, calls)
    for key in _TMUX_KEYS:
        monkeypatch.setenv(key, "x")
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr("kiro_crew.sel.sel", lambda: MagicMock())
    monkeypatch.setattr(sandbox, "_kiro_delegation_warned", True)
    delegated = sandbox._delegate_to_kiro_internal_sandbox(["kiro-cli", "acp"], "standard")
    assert delegated is not None and delegated[0][-2:] == ["kiro-cli", "acp"]
    assert not set(delegated[0]) & set(_TMUX_KEYS)
    assert calls == []


def _count_directory_calls(monkeypatch: pytest.MonkeyPatch, calls: list[int]) -> None:
    """Stand in for the directory helper, recording each uid it is asked for."""
    if sandbox_tmux is not None:
        monkeypatch.setattr(
            sandbox_tmux, "_tmux_socket_dir", lambda uid, base="/tmp": calls.append(uid) or "/x/k"
        )


def program():  # noqa: ANN201
    from kiro_crew import sandbox_launcher_program

    return sandbox_launcher_program
