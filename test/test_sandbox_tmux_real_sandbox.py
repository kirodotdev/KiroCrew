"""Under a real kernel, a sandboxed tmux keeps to a socket directory of its own.

The test stands in for the user with a tmux socket directory in a short temp dir
(``TMUX_TMPDIR``) and a server there, and hands the sandboxed command a ``TMUX`` naming
it, as a gateway started inside tmux would. The tmux directory the sandbox gets is made
by the real helper, under a base the test owns, never the host's ``/tmp``. Each step
runs as its own sandboxed command, at the standard and the strict tier, also after a
sandboxed command changed the sandbox's directory. Every server is
started and stopped by an explicit ``-S`` path this test made, so no developer's tmux
server is ever reached. Every pane ends by itself after twice ``default_timeout()``,
at least the test's own timeout when the runner sets one, so a server whose worker was
killed before teardown exits too.

Needs unprivileged user and mount namespaces and ``tmux``; elsewhere these tests skip.
"""

from __future__ import annotations

import contextlib
import math
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest
from tmpdir_helpers import SHORT_TMP_PREFIX, short_tmp_base

from kiro_crew import sandbox
from kiro_crew.testing.wait import default_timeout, wait_until

pytestmark = [
    pytest.mark.skipif(not sys.platform.startswith("linux"), reason="namespace sandbox only"),
    pytest.mark.skipif(shutil.which("tmux") is None, reason="needs tmux"),
    pytest.mark.xdist_group("tmux_real_sandbox"),
]

try:
    from kiro_crew import sandbox_tmux
except ImportError:  # prove.py runs these tests against the base, which has no helper
    sandbox_tmux = None

_REAL_DIR = getattr(sandbox_tmux, "_tmux_socket_dir", None)
#: sun_path's 108 bytes, less the terminating NUL.
_SUN_PATH_MAX = 107


def _longest_socket(root: str, *, beside: bool) -> int:
    """Bytes of ``<root>/kirocrew-<uid>[-XXXXXXXX]/tmux-<uid>/agent``, the longest socket bound.

    *beside*: in the directory ``mkdtemp`` makes beside the path, which only the link
    case uses.
    """
    uid = os.getuid()
    own = f"kirocrew-{uid}" + ("-XXXXXXXX" if beside else "")
    return len(os.fsencode(os.path.join(root, own, f"tmux-{uid}", "agent")))


def _new_session(socket: str, session: str) -> tuple[str, ...]:
    """tmux args that start a detached server whose only pane ends by itself.

    The pane sleeps for twice ``default_timeout()``. When the runner sets a timeout,
    this sleep is at least that timeout, and it starts after the runner's timer, so the
    runner stops the test before the pane ends. ``-f /dev/null`` replaces the user's
    tmux.conf, so unless a system-wide tmux config changes ``exit-empty`` or
    ``remain-on-exit``, the server exits once its pane has ended, even when a killed
    worker never ran ``stop_all()``.
    """
    secs = math.ceil(2 * default_timeout())
    return ("-f", os.devnull, "-L", socket, "new-session", "-d", "-s", session, f"sleep {secs}")


class _Host:
    """The user's socket directory, the sandbox's, and the user's own server."""

    def __init__(self, root: Path) -> None:
        uid = os.getuid()
        self.root = root
        self.tmux = shutil.which("tmux") or "tmux"
        self.user_dir = root / "user"
        self.user_dir.mkdir(mode=0o700)
        self.user_socks = self.user_dir / f"tmux-{uid}"
        self.agent_socks = root / f"kirocrew-{uid}" / f"tmux-{uid}"
        self.user_env = {
            **{k: v for k, v in os.environ.items() if not k.startswith("TMUX")},
            "TMUX_TMPDIR": str(self.user_dir),
        }

    def user(self, *args: str) -> subprocess.CompletedProcess[str]:
        """A tmux call from the user's own terminal."""
        return subprocess.run(
            [self.tmux, *args],
            env=self.user_env,
            cwd=self.root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=default_timeout(),
        )

    def sandboxed(self, tier: str, *args: str) -> subprocess.CompletedProcess[str]:
        """One sandboxed tmux call, handed the user's TMUX the way a pane hands it on."""
        return self.confined(tier, [self.tmux, *args])

    def confined(self, tier: str, command: list[str]) -> subprocess.CompletedProcess[str]:
        """One sandboxed command, handed the user's TMUX the way a pane hands it on."""
        argv, cleanup = sandbox.wrap_argv(command, tier)
        env = {
            **self.user_env,
            "TMUX": f"{self.user_socks}/mine,1,0",
            "TMUX_PANE": "%0",
        }
        env.pop("KIROCREW_SANDBOX_ACTIVE", None)
        try:
            return subprocess.run(
                argv,
                env=env,
                cwd=self.root,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=default_timeout(),
            )
        finally:
            if cleanup:
                with contextlib.suppress(OSError):
                    os.unlink(cleanup)

    def stop_all(self) -> None:
        uid = os.getuid()
        spares = self.root.glob(f"kirocrew-{uid}-*/tmux-{uid}")
        for socks in (self.user_socks, self.agent_socks, *spares):
            # The own path may be a link to the user's directory, which is already listed.
            if socks.is_dir() and not socks.is_symlink() and not socks.parent.is_symlink():
                for name in os.listdir(socks):
                    self.user("-S", str(socks / name), "kill-server")


@pytest.fixture
def host(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[_Host]:
    if not sandbox.userns_available():
        pytest.skip("this host cannot build the namespace sandbox")
    # In the run's short root, which the controller removes even after a worker dies.
    with tempfile.TemporaryDirectory(prefix=SHORT_TMP_PREFIX, dir=short_tmp_base()) as d:
        if _longest_socket(d, beside=False) > _SUN_PATH_MAX:
            pytest.skip(f"a tmux socket under {d} would not fit in sun_path")
        root = Path(d)
        if sandbox_tmux is not None:
            monkeypatch.setattr(
                sandbox_tmux, "_tmux_socket_dir", lambda uid, base="/tmp": _REAL_DIR(uid, base=d)
            )
        home = (tmp_path / "home").resolve()
        (home / ".kiro" / "crew").mkdir(parents=True)
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("KIROCREW_HOME", str(home / ".kiro" / "crew"))
        monkeypatch.setenv("KIROCREW_ASSUME_GATEWAY_RUNNING", "0")
        sandbox.reset_backend()
        pinned = _Host(root)
        try:
            assert pinned.user(*_new_session("mine", "u")).returncode == 0
            yield pinned
        finally:
            pinned.stop_all()
            sandbox.reset_backend()


@pytest.mark.parametrize("tier", ["standard", "strict"])
def test_a_sandboxed_tmux_reaches_none_of_the_users_servers(host: _Host, tier: str) -> None:
    # Neither the server TMUX names nor one in the user's socket directory answers.
    assert host.sandboxed(tier, "ls").returncode != 0
    assert host.sandboxed(tier, "-L", "mine", "ls").returncode != 0
    assert host.user("-L", "mine", "has-session", "-t", "u").returncode == 0  # still up
    # A server started here lands in the sandbox's own directory ...
    assert host.sandboxed(tier, *_new_session("agent", "w")).returncode == 0
    assert (host.agent_socks / "agent").exists()
    assert not (host.user_socks / "agent").exists()
    # ... so the user's own `tmux -L agent` does not join it.
    assert host.user("-L", "agent", "ls").returncode != 0


@pytest.mark.parametrize(
    "change", ["chmod 755 {own}", "rm -rf {own} && ln -s {user} {own}"], ids=["chmod", "link"]
)
@pytest.mark.parametrize("tier", ["standard", "strict"])
def test_a_sandboxed_command_cannot_take_the_directory_from_the_next_one(
    host: _Host, tier: str, change: str
) -> None:
    if "ln -s" in change and _longest_socket(str(host.root), beside=True) > _SUN_PATH_MAX:
        pytest.skip(f"a tmux socket beside the path under {host.root} would not fit in sun_path")
    own = host.agent_socks.parent
    shell = change.format(own=own, user=host.user_dir)
    assert host.confined(tier, ["/bin/sh", "-c", shell]).returncode == 0
    # The next sandboxed command still reaches none of the user's servers ...
    assert host.sandboxed(tier, "-L", "mine", "ls").returncode != 0
    assert host.user("-L", "mine", "has-session", "-t", "u").returncode == 0  # still up
    # ... and a server it starts is still its own.
    assert host.sandboxed(tier, *_new_session("agent", "w")).returncode == 0
    uid = os.getuid()
    landed = [
        p
        for p in [own, *host.root.glob(f"kirocrew-{uid}-*")]
        if not p.is_symlink() and (p / f"tmux-{uid}" / "agent").exists()
    ]
    assert len(landed) == 1
    assert own.is_symlink() == ("ln -s" in change)
    assert not (host.user_socks / "agent").exists()


@pytest.mark.parametrize("tier", ["standard", "strict"])
def test_the_agents_own_tmux_works_across_sandboxed_commands(host: _Host, tier: str) -> None:
    for name in ("one", "two"):
        assert host.sandboxed(tier, *_new_session(name, "w")).returncode == 0
    for name in ("one", "two"):
        sent = host.sandboxed(tier, "-L", name, "send-keys", "-t", "w", "hi-" + name, "Enter")
        assert sent.returncode == 0
        assert "hi-" + name in _captured(host, tier, name)
        listed = host.sandboxed(tier, "-L", name, "ls")
        assert listed.returncode == 0 and listed.stdout.startswith("w:")
        assert host.sandboxed(tier, "-L", name, "kill-session", "-t", "w").returncode == 0
        # The server exits once its last session has gone, which takes it a moment.
        wait_until(
            lambda: host.sandboxed(tier, "-L", name, "ls").returncode != 0,
            interval=0.2,
            describe=lambda: f"server {name} still answering",
        )


def _captured(host: _Host, tier: str, name: str) -> str:
    """The pane's text once it shows the keys sent, polled: tmux echoes them asynchronously."""

    def shown() -> str:
        capture = host.sandboxed(tier, "-L", name, "capture-pane", "-p", "-t", "w")
        assert capture.returncode == 0, capture.stderr
        return capture.stdout if "hi-" + name in capture.stdout else ""

    return wait_until(shown, interval=0.2, describe=lambda: f"pane of {name}")
