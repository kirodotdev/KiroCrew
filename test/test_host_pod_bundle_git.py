"""How ``cloud/host_pod_bundle.py`` runs git: what each call may reach and how it ends.

What is pinned, each against a real ``git`` in ``tmp_path``:

* a call stopped for its output cap or its deadline kills every process it started, so a
  sandbox launcher that forks git cannot leave the read waiting on a live child;
* only the fill's fetch may start a transport, so an older git that ignores
  ``GIT_NO_LAZY_FETCH`` still runs no remote's ``uploadpack`` from a read;
* the fill's fetch downloads no ``fetch.bundleURI`` feed the checkout configures;
* a git too old to read ``GIT_NO_LAZY_FETCH`` still finds the versions a thin pack lacks;
* a probe reply cut by its output cap, a probe out of time, or one that exits early for
  any reason but that older git's refusal, never counts a version absent that it did not
  check, and the note names and sizes the versions found absent apart from the rest;
* a fill that times out is a note, and the bundle goes whole;
* a listing over its cap is refused, never read as complete;
* a long stderr never stalls a call, and its newest 8 KiB come back;
* a process git leaves holding stderr never holds the call past its deadline.
"""

from __future__ import annotations

import os
import random
import shlex
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest
from host_pod_git_helpers import git as _git
from host_pod_git_helpers import git_env

from kiro_crew.cloud import host_pod_bundle as hb
from kiro_crew.testing.wait import default_timeout

PUBLIC_URL = "https://github.com/kirodotdev/KiroCrew.git"
#: Stands in for a sandbox launcher that forks the command and waits for it.
_LAUNCHER = "import subprocess, sys; sys.exit(subprocess.call(sys.argv[1:]))"

posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups and sh")
#: The cases that start ``sys.executable`` run on one worker, one after the other, so their
#: cold interpreter starts never land on several workers at once (D8).
interpreter_child = pytest.mark.xdist_group("host_pod_bundle_git_interpreter")


@pytest.fixture()
def unsandboxed(monkeypatch: pytest.MonkeyPatch) -> None:
    import kiro_crew.sandbox as sandbox

    monkeypatch.setattr(
        sandbox, "sandboxed_spawn_argv", lambda argv, mode, env=None: (argv, dict(env or {}), None)
    )


@pytest.fixture()
def older_git(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every git the bundle runs reads no ``GIT_NO_LAZY_FETCH``, as a git before 2.45 does."""
    import kiro_crew.sandbox_rlimit as rlimit

    real = rlimit.popen_limited

    def _older_git(argv: Any, **kwargs: Any) -> Any:
        kwargs["env"] = {k: v for k, v in kwargs["env"].items() if k != "GIT_NO_LAZY_FETCH"}
        return real(argv, **kwargs)

    monkeypatch.setattr(rlimit, "popen_limited", _older_git)


@pytest.fixture()
def bare(tmp_path: Path, unsandboxed: None) -> tuple[Path, Path, str, str]:
    """A partial clone holding no blob, its upstream ``public`` and two commits.

    ``base`` is upstream ``main``; ``head`` changes ``f.txt`` on top of it, and the
    checkout lacks ``f.txt`` at ``base``, the version a thin pack deltas against.
    """
    seed = tmp_path / "seed"
    seed.mkdir()
    _git(seed, "init", "-q", "-b", "main")
    text = "".join(f"line {i}\n" for i in range(3000))
    (seed / "f.txt").write_text(text, encoding="utf-8")
    _git(seed, "add", "f.txt")
    _git(seed, "commit", "-q", "-m", "A")
    _git(seed, "checkout", "-q", "-b", "pr")
    (seed / "f.txt").write_text(text.replace("line 5\n", "line five\n"), encoding="utf-8")
    _git(seed, "commit", "-q", "-am", "P1")
    public = tmp_path / "public.git"
    _git(tmp_path, "clone", "-q", "--bare", str(seed), str(public))
    _git(public, "config", "uploadpack.allowfilter", "true")
    _git(public, "config", "uploadpack.allowanysha1inwant", "true")
    work = tmp_path / "work"
    _git(
        tmp_path,
        "clone",
        "-q",
        "--filter=blob:none",
        "--no-checkout",
        f"file://{public}",
        str(work),
    )
    _git(work, "fetch", "-q", "origin", "pr:refs/remotes/origin/pr", lazy=False)
    head = _git(work, "rev-parse", "origin/pr", lazy=False)
    _git(work, "update-ref", "refs/heads/feat", head, lazy=False)
    _git(work, "symbolic-ref", "HEAD", "refs/heads/feat", lazy=False)
    base = _git(work, "rev-parse", "origin/main", lazy=False)
    return work, public, base, head


@posix_only
@interpreter_child
def test_an_overflowing_read_kills_the_git_a_launcher_forked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import kiro_crew.sandbox as sandbox

    monkeypatch.setattr(
        sandbox,
        "sandboxed_spawn_argv",
        lambda argv, mode, env=None: (
            [sys.executable, "-c", _LAUNCHER, *argv],
            dict(env or {}),
            None,
        ),
    )
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    # Incompressible, so the read overflows its cap; seeded, so a red replays.
    (tmp_path / "big").write_bytes(random.Random(5011).randbytes(4 << 20))
    oid = _git(repo, "hash-object", "-w", str(tmp_path / "big"))
    seen: dict[str, Any] = {}

    def _read() -> None:
        seen["out"] = hb._git(str(repo), "cat-file", "blob", oid, limit=1024)[1]

    reader = threading.Thread(target=_read, daemon=True)
    reader.start()
    reader.join(default_timeout())
    assert not reader.is_alive(), "the read waited on the git its launcher forked"
    assert len(seen["out"]) == 1025


#: Writes more than a pipe holds to stderr before its stdout, then a last stderr line.
_CHATTY = (
    "import sys; e = sys.stderr.buffer; e.write(b'x' * (256 << 10)); e.flush(); "
    "sys.stdout.buffer.write(b'ok'); sys.stdout.buffer.flush(); e.write(b'END'); e.flush()"
)


@interpreter_child
def test_a_call_that_writes_a_long_stderr_first_answers_with_its_newest_stderr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import kiro_crew.sandbox as sandbox

    monkeypatch.setattr(
        sandbox,
        "sandboxed_spawn_argv",
        lambda argv, mode, env=None: ([sys.executable, "-c", _CHATTY], dict(env or {}), None),
    )
    deadline = hb.time.monotonic() + default_timeout()
    code, out, err = hb._git(str(tmp_path), "x", deadline=deadline)  # flake-ok: kc-testing bound
    assert (code, out) == (0, b"ok")
    assert err.endswith(b"END") and len(err) == hb._ERR_TAIL


@posix_only
def test_a_process_git_leaves_holding_stderr_does_not_hold_the_call_past_its_deadline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A shared ssh connection git started can keep stderr open after git exits; the call returns
    within its deadline instead of waiting for it."""
    import kiro_crew.sandbox as sandbox

    pid_file = tmp_path / "holder.pid"
    # The holder leads a session of its own, as a detached shared ssh connection does, and keeps the
    # inherited stderr open; its stdout is elsewhere, so git's stdout ends at its exit.
    script = f'setsid sleep 60 >/dev/null </dev/null & echo $! > "{pid_file}"; echo ok'
    monkeypatch.setattr(
        sandbox,
        "sandboxed_spawn_argv",
        lambda argv, mode, env=None: (["sh", "-c", script], dict(env or {}), None),
    )
    if not any(os.access(os.path.join(d, "setsid"), os.X_OK) for d in ("/usr/bin", "/bin")):
        pytest.skip("no setsid on this machine")
    seen: dict[str, Any] = {}

    def _call() -> None:
        deadline = hb.time.monotonic() + 3
        seen["answer"] = hb._git(str(tmp_path), "x", deadline=deadline)  # flake-ok: a 3 s bound
        seen["took"] = hb.time.monotonic() - (deadline - 3)

    caller = threading.Thread(target=_call, daemon=True)
    try:
        caller.start()
        caller.join(default_timeout())
        assert not caller.is_alive(), "the call waited on the process holding its stderr"
        assert seen["answer"][:2] == (0, b"ok\n") and seen["took"] < 20
    finally:
        try:
            os.kill(int(pid_file.read_text(encoding="ascii").strip()), 9)
        except (OSError, ValueError):
            pass


@posix_only
def test_a_read_starts_no_transport_even_where_git_ignores_no_lazy_fetch(
    bare, older_git: None, tmp_path: Path
) -> None:
    work, _public, base, head = bare
    marker = tmp_path / "uploadpack-ran"
    script = tmp_path / "uploadpack.sh"
    script.write_text(
        f'#!/bin/sh\ntouch {shlex.quote(str(marker))}\nexec git-upload-pack "$@"\n',
        encoding="utf-8",
    )
    script.chmod(0o755)
    _git(work, "config", "remote.origin.uploadpack", shlex.quote(str(script)), lazy=False)
    blob = _git(work, "rev-parse", f"{base}:f.txt", lazy=False)
    hb.missing_bases(str(work), [base], head, hb.time.monotonic() + hb.BUILD_SECS)
    hb._git(str(work), "cat-file", "-p", blob)
    assert not marker.exists()


def test_a_git_that_ignores_no_lazy_fetch_still_finds_the_absent_versions(
    bare, older_git: None
) -> None:
    """Such a git (macOS ships one) stops at the first absent version instead of naming it."""
    work, _public, base, head = bare
    blob = _git(work, "rev-parse", f"{base}:f.txt", lazy=False)
    missing = hb.missing_bases(str(work), [base], head, hb.time.monotonic() + hb.BUILD_SECS)
    assert [(m.oid, m.path) for m in missing] == [(blob, "f.txt")]


def test_a_git_that_ignores_no_lazy_fetch_sees_a_filled_version_past_an_absent_one(
    bare, older_git: None
) -> None:
    """After a fill, the version sent can still be absent; the filled one is still found."""
    work, _public, base, head = bare
    _git(work, "cat-file", "-p", f"{base}:f.txt")
    current = _git(work, "rev-parse", f"{head}:f.txt", lazy=False)
    assert hb._git(str(work), "cat-file", "-e", current)[0] != 0
    assert hb.missing_bases(str(work), [base], head, hb.time.monotonic() + hb.BUILD_SECS) == []


def test_a_git_that_ignores_no_lazy_fetch_still_reads_the_size_a_fill_is_bounded_by(
    bare, older_git: None
) -> None:
    work, _public, base, head = bare
    _git(work, "cat-file", "-p", f"{head}:f.txt")
    size = int(_git(work, "cat-file", "-s", f"{head}:f.txt", lazy=False))
    missing = hb.missing_bases(str(work), [base], head, hb.time.monotonic() + hb.BUILD_SECS)
    assert [(m.path, m.current_size) for m in missing] == [("f.txt", size)]


def test_a_probe_out_of_time_leaves_its_versions_absent_and_unfilled(
    bare, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A size the probe had no time to read cannot bound a fill, so none is fetched."""
    work, public, base, head = bare
    blob = _git(work, "rev-parse", f"{base}:f.txt", lazy=False)
    monkeypatch.setattr(hb, "_PROBE_SECS", 0)
    missing = hb.missing_bases(str(work), [base], head, hb.time.monotonic() + hb.BUILD_SECS)
    assert [(m.oid, m.size_read) for m in missing] == [(blob, False)]
    assert hb.fill_missing(str(work), missing, f"file://{public}").startswith("not fetched:")
    assert hb._git(str(work), "cat-file", "-e", blob)[0] != 0


def test_a_probe_reply_cut_by_its_cap_resumes_at_the_version_it_did_not_answer(
    bare, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The cut line is no answer, and the version it named is present, not absent."""
    work, _public, base, head = bare
    _git(work, "cat-file", "-p", f"{base}:f.txt")
    _git(work, "cat-file", "-p", f"{head}:f.txt")
    real = hb._git

    def _small_cap(checkout: str, *args: str, **kwargs: Any) -> Any:
        if args[0] == "cat-file":
            # One whole reply line (40 hex, a space, 5 digits, a newline) fits; two do not.
            kwargs["limit"] = 50
            monkeypatch.setattr(hb, "_LISTING_BYTES", 50)
        return real(checkout, *args, **kwargs)

    monkeypatch.setattr(hb, "_git", _small_cap)
    assert hb.missing_bases(str(work), [base], head, hb.time.monotonic() + hb.BUILD_SECS) == []


_ONE, _TWO = "1" * 40, "2" * 40


def _probe_replying(monkeypatch: pytest.MonkeyPatch, reply: tuple[int, bytes, bytes]) -> list:
    """Make every probe call answer *reply*; the list returned collects each call's stdin."""
    asked: list = []

    def _git(checkout: str, *args: str, **kwargs: Any) -> Any:
        asked.append(kwargs["stdin"])
        assert len(asked) == 1, "the probe asked again after a reply that settles nothing"
        return reply

    monkeypatch.setattr(hb, "_git", _git)
    return asked


def test_a_probe_reply_cut_before_its_first_whole_line_asks_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(hb, "_LISTING_BYTES", 10)
    _probe_replying(monkeypatch, (0, b"x" * 11, b""))
    sizes, unchecked = hb._present_sizes("/x", [_ONE, _TWO], hb.time.monotonic() + 60)
    assert (sizes, unchecked) == ({}, {_ONE, _TWO})


def test_a_probe_that_exits_early_for_another_reason_counts_nothing_absent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Only a refusal naming the unanswered version settles it as absent."""
    _probe_replying(monkeypatch, (128, f"{_ONE} 5\n".encode(), b"fatal: out of memory"))
    sizes, unchecked = hb._present_sizes("/x", [_ONE, _TWO], hb.time.monotonic() + 60)
    assert (sizes, unchecked) == ({_ONE: 5}, {_TWO})


def test_the_note_sizes_and_names_only_the_versions_found_absent() -> None:
    absent = hb.MissingBase(_ONE, "found.txt", 1 << 20)
    unchecked = hb.MissingBase(_TWO, "unchecked.txt", 50 << 20, checked=False)
    note = hb._whole_note([absent, unchecked], "cmd", 1)
    assert "about 1.0 MiB (51.0 MiB counting the 1 that could not be checked)" in note
    assert "found.txt" in note and "unchecked.txt" not in note
    assert "against (such as found.txt), and 1 more could not be checked." in note


@pytest.fixture()
def two_files(tmp_path: Path, unsandboxed: None) -> tuple[Path, Path, str, str]:
    """A partial clone whose ``head`` changes ``f.txt`` and ``g.txt`` on top of ``base``."""
    seed = tmp_path / "seed"
    seed.mkdir()
    _git(seed, "init", "-q", "-b", "main")
    for name in ("f.txt", "g.txt"):
        (seed / name).write_text("".join(f"{name} {i}\n" for i in range(3000)), encoding="utf-8")
    _git(seed, "add", "f.txt", "g.txt")
    _git(seed, "commit", "-q", "-m", "A")
    for name in ("f.txt", "g.txt"):
        (seed / name).write_text(f"{name} changed\n", encoding="utf-8")
    _git(seed, "commit", "-q", "-am", "P1")
    public = tmp_path / "public.git"
    _git(tmp_path, "clone", "-q", "--bare", str(seed), str(public))
    _git(public, "config", "uploadpack.allowfilter", "true")
    _git(public, "config", "uploadpack.allowanysha1inwant", "true")
    work = tmp_path / "work"
    _git(
        tmp_path,
        "clone",
        "-q",
        "--filter=blob:none",
        "--no-checkout",
        f"file://{public}",
        str(work),
    )
    head = _git(work, "rev-parse", "origin/main", lazy=False)
    base = _git(work, "rev-parse", "origin/main^", lazy=False)
    return work, public, base, head


@posix_only
def test_a_probe_out_of_time_counts_no_version_it_did_not_check_as_absent(
    two_files, older_git: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """On a git before 2.45 the probe stops at an absent version; one past it is unchecked.

    ``g.txt`` at ``base`` is present, but the probe's time ends before it is asked for, so
    it is not counted as absent; its sent version's size was read, so a fill still may.
    """
    work, public, base, head = two_files
    for spec in (f"{head}:f.txt", f"{head}:g.txt", f"{base}:g.txt"):
        _git(work, "cat-file", "-p", spec)
    f_base = _git(work, "rev-parse", f"{base}:f.txt", lazy=False)
    g_base = _git(work, "rev-parse", f"{base}:g.txt", lazy=False)
    real_git, real_time = hb._git, hb.time
    jump = [0.0]

    def _git_then_out_of_time(checkout: str, *args: str, **kwargs: Any) -> Any:
        try:
            return real_git(checkout, *args, **kwargs)
        finally:
            if args[0] == "cat-file":
                jump[0] = hb._PROBE_SECS + 1.0

    monkeypatch.setattr(hb, "_git", _git_then_out_of_time)
    monkeypatch.setattr(
        hb,
        "time",
        type("_Clock", (), {"monotonic": staticmethod(lambda: real_time.monotonic() + jump[0])}),
    )
    missing = hb.missing_bases(str(work), [base], head, real_time.monotonic() + hb.BUILD_SECS)
    monkeypatch.setattr(hb, "time", real_time)
    monkeypatch.setattr(hb, "_git", real_git)
    note = hb._whole_note(missing, "cmd", 1)
    assert "lacks 1 earlier file version(s)" in note and "1 more could not be checked" in note
    unchecked_note = hb._whole_note([missing[1]], "cmd", 1)
    assert "makes the next one thin" not in unchecked_note
    assert "the next bundle checks them again" in unchecked_note
    assert "fetch_bases=True" not in unchecked_note
    assert [(m.oid, m.checked, m.size_read) for m in missing] == [
        (f_base, True, True),
        (g_base, False, True),
    ]
    monkeypatch.setattr(hb.hpu, "allowed", lambda url: url.startswith("file://"))
    monkeypatch.setattr(hb, "repo_exec_config_reason", lambda *_a, **_k: "")
    assert hb.fill_missing(str(work), missing, f"file://{public}") == ""
    assert _git(work, "cat-file", "-t", f_base, lazy=False) == "blob"


def test_a_version_whose_sent_version_is_absent_too_is_not_filled(bare) -> None:
    """With the version sent absent as well, no size bounds the fill, so none is fetched."""
    work, public, base, head = bare
    blob = _git(work, "rev-parse", f"{base}:f.txt", lazy=False)
    missing = hb.missing_bases(str(work), [base], head, hb.time.monotonic() + hb.BUILD_SECS)
    assert [(m.oid, m.size_read) for m in missing] == [(blob, False)]
    assert hb.fill_missing(str(work), missing, f"file://{public}").startswith("not fetched:")
    assert hb._git(str(work), "cat-file", "-e", blob)[0] != 0


def test_a_fill_no_size_bounds_is_not_offered_again_in_the_note(
    bare, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The note names only the command when fetch_bases would refuse the same fill."""
    work, _public, _base, head = bare
    _git(work, "remote", "set-url", "origin", PUBLIC_URL, lazy=False)
    monkeypatch.setattr(hb, "repo_exec_config_reason", lambda *_a, **_k: "")
    bundle = hb.build(str(work), head, fetch_bases=True)
    assert "fetch_bases=True" not in bundle.note and "run this in that same clone" in bundle.note
    assert bundle.pack == "whole" and "not fetched: no size was read" in bundle.note


@posix_only
def test_an_object_only_fill_downloads_no_configured_bundle_feed(
    bare, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work, public, base, _head = bare
    other = tmp_path / "other"
    other.mkdir()
    _git(other, "init", "-q", "-b", "x")
    (other / "z.txt").write_text("unrelated\n", encoding="utf-8")
    _git(other, "add", "z.txt")
    _git(other, "commit", "-q", "-m", "Z")
    unrelated = _git(other, "rev-parse", "x")
    feed = tmp_path / "feed.bundle"
    _git(other, "bundle", "create", "-q", str(feed), "x")
    _git(work, "config", "fetch.bundleURI", str(feed), lazy=False)
    monkeypatch.setattr(hb.hpu, "allowed", lambda url: url.startswith("file://"))
    blob = _git(work, "rev-parse", f"{base}:f.txt", lazy=False)
    assert hb.fill_missing(str(work), [hb.MissingBase(blob, "f.txt", 1)], f"file://{public}") == ""
    assert _git(work, "cat-file", "-t", blob, lazy=False) == "blob"
    assert _git(work, "for-each-ref", "refs/bundles/", lazy=False) == ""
    probe = subprocess.run(
        ["git", "cat-file", "-e", unrelated],
        cwd=work,
        env={**os.environ, "GIT_NO_LAZY_FETCH": "1"},
        capture_output=True,
        timeout=default_timeout(),
    )
    assert probe.returncode != 0


@posix_only
def test_a_fill_that_times_out_leaves_the_bundle_whole_with_a_note(
    bare, monkeypatch: pytest.MonkeyPatch
) -> None:
    work, _public, _base, head = bare
    _git(work, "cat-file", "-p", f"{head}:f.txt")
    _git(work, "remote", "set-url", "origin", PUBLIC_URL, lazy=False)
    real = hb._git

    def _git_stub(checkout: str, *args: str, **kwargs: Any) -> Any:
        if "fetch" in args:
            raise hb.BundleRefused("git_failed", "git did not finish within 180 seconds")
        return real(checkout, *args, **kwargs)

    monkeypatch.setattr(hb, "_git", _git_stub)
    bundle = hb.build(str(work), head, fetch_bases=True)
    assert bundle.mode == "bundle" and bundle.pack == "whole"
    assert "not fetched: git did not finish within 180 seconds" in bundle.note


def test_a_call_past_its_deadline_names_the_budget_it_was_given(bare) -> None:
    work, _public, _base, _head = bare
    past = hb.time.monotonic() - 1
    with pytest.raises(hb.BundleRefused) as caught:
        hb._git(str(work), "status", deadline=past)  # flake-ok: a deadline already past, no wait
    assert caught.value.detail == f"git did not finish within {hb.BUILD_SECS} seconds"
    with pytest.raises(hb.BundleRefused) as caught:
        hb._git(str(work), "status", budget=hb.FILL_SECS, deadline=past)  # flake-ok: past, no wait
    assert caught.value.detail == f"git did not finish within {hb.FILL_SECS} seconds"


def test_a_listing_over_its_cap_is_refused_whatever_gits_exit_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(hb, "_git", lambda *a, **k: (0, b"a" * ((1 << 20) + 1), b""))
    with pytest.raises(hb.BundleRefused) as caught:
        hb._text("/nowhere", "rev-list", "--objects")
    assert caught.value.code == "git_failed" and "over the listing cap" in caught.value.detail
    monkeypatch.setattr(hb, "_git", lambda *a, **k: (0, b"a" * 100, b""))
    assert hb._text("/nowhere", "rev-list", limit=100) == "a" * 100


def _recording_threading(intervals: list, start: Any = None) -> Any:
    """``threading`` as ``host_pod_bundle`` binds it, its ``Timer`` recorded (and *start* run)."""
    from types import SimpleNamespace

    class _Timer(threading.Timer):
        def __init__(self, interval: float, function: Any) -> None:
            intervals.append(interval)
            super().__init__(interval, function)

        def start(self) -> None:
            if start is not None:
                start()
            super().start()

    return SimpleNamespace(Timer=_Timer, Thread=threading.Thread, Event=threading.Event)


def test_the_setup_before_git_starts_is_taken_from_its_deadline(
    tmp_path: Path, unsandboxed: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The env and the sandbox take five seconds of a thirty-second deadline; the timer gets 25."""
    real_time, real_env = hb.time, hb.git_command_env
    jump = [0.0]

    def _slow_env() -> Any:
        jump[0] = 5.0
        return real_env()

    intervals: list = []
    monkeypatch.setattr(hb, "git_command_env", _slow_env)
    monkeypatch.setattr(hb, "threading", _recording_threading(intervals))
    monkeypatch.setattr(
        hb,
        "time",
        type("_Clock", (), {"monotonic": staticmethod(lambda: real_time.monotonic() + jump[0])}),
    )
    deadline = real_time.monotonic() + 30  # flake-ok: a fake clock jump is what is measured
    answer = hb._git(str(tmp_path), "--version", deadline=deadline)  # flake-ok: no wait on it
    assert answer[0] == 0
    assert len(intervals) == 1 and intervals[0] <= 25.0


#: A git that would run a minute; the test kills it, so nothing waits that long.
_SLEEPER = "import time; time.sleep(60)"  # flake-ok: killed by the test, never awaited


def test_a_timer_that_cannot_start_leaves_no_git_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import kiro_crew.sandbox as sandbox
    import kiro_crew.sandbox_rlimit as rlimit

    monkeypatch.setattr(
        sandbox,
        "sandboxed_spawn_argv",
        lambda argv, mode, env=None: ([sys.executable, "-c", _SLEEPER], dict(env or {}), None),
    )
    started: list = []
    real = rlimit.popen_limited
    monkeypatch.setattr(
        rlimit, "popen_limited", lambda argv, **kw: started.append(real(argv, **kw)) or started[-1]
    )

    def _no_thread() -> None:
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(hb, "threading", _recording_threading([], _no_thread))
    try:
        with pytest.raises(hb.BundleRefused) as caught:
            hb._git(str(tmp_path), "x")
        assert caught.value.code == "git_failed" and "can't start new thread" in caught.value.detail
        assert started[0].poll() is not None, "the git it started is still running"
    finally:
        for proc in started:
            hb.platform_compat.kill_popen_tree(proc)
            proc.wait(default_timeout())


@posix_only
def test_a_checkout_whose_folder_name_ends_in_a_space_is_its_own_top_level(
    tmp_path: Path, unsandboxed: None
) -> None:
    work = tmp_path / "work "
    work.mkdir()
    _git(work, "init", "-q", "-b", "main")
    _git(work, "commit", "-q", "--allow-empty", "-m", "a")
    assert hb.check_checkout(str(work), _git(work, "rev-parse", "HEAD")) == "main"


def test_a_range_of_many_commits_with_few_boundaries_is_not_refused_for_its_length(
    tmp_path: Path, unsandboxed: None
) -> None:
    """``rev-list --boundary`` names each commit too; only its boundary lines count to the cap."""
    work = tmp_path / "work"
    work.mkdir()
    _git(work, "init", "-q", "-b", "main")
    _git(work, "commit", "-q", "--allow-empty", "-m", "base")
    _git(work, "remote", "add", "origin", PUBLIC_URL)
    _git(work, "update-ref", "refs/remotes/origin/main", "HEAD")
    # Enough commits that their ids alone (41 bytes a line) are over the 1 MiB listing cap.
    count = (1 << 20) // 41 + 100
    stream = "".join(
        f"commit refs/heads/main\ncommitter t <t@example.test> {n} +0000\ndata 0\n"
        + ("from refs/heads/main^0\n" if n == 0 else "")
        + "\n"
        for n in range(count)
    )
    subprocess.run(
        ["git", "fast-import", "--quiet"],
        cwd=work,
        input=stream.encode("ascii"),
        env=git_env(),
        check=True,
        timeout=default_timeout(),
    )
    head = _git(work, "rev-parse", "main")
    bundle = hb.build(str(work), head)
    assert bundle.mode == "bundle" and bundle.data.startswith(b"# v2 git bundle\n-")
