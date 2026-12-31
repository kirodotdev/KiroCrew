"""The ``-OO`` chat servers load bytecode only from the cache inside the sealed package.

The cache is ``<package>/.pycache-opt2/<version>-py<XY>``: it takes the rights that
editing the installed ``kiro_crew`` sources takes, which every sandbox mode withholds
for a packaged install (``test_sandbox_install_root_seal``). An unsealed or unwritable
package gets no cache, and the servers keep their plain launch.
"""

from __future__ import annotations

import errno
import functools
import json
import multiprocessing
import os
import py_compile
import subprocess
import sys
import threading
from importlib.machinery import SourcelessFileLoader
from pathlib import Path

import pytest

from conftest import requires_symlinks
from kiro_crew import __version__, opt2_fill, opt2_pycache, sandbox_seatbelt
from kiro_crew.sandbox_plan import (
    BACKEND_NAMESPACE,
    BACKEND_SEATBELT,
    PlanHost,
    SandboxRequest,
    plan_confinement,
)
from kiro_crew.testing.wait import default_timeout, wait_until

#: Its tests start interpreters (fills, server imports): one worker runs them all.
pytestmark = pytest.mark.xdist_group(name="opt2_pycache")
_POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="the -OO launch is POSIX-only")
_TAG = f"py{sys.version_info[0]}{sys.version_info[1]}"


def _module(src: Path) -> None:
    src.mkdir(parents=True, exist_ok=True)
    (src / "m.py").write_text('"""Doc."""\nX = "real"\n', encoding="utf-8")


def _plant(pyc: Path, tmp_path: Path) -> None:
    """An unchecked-hash ``.opt-2.pyc`` whose code says ``PLANTED``: loaded for any source."""
    fake = tmp_path / "planted_src" / "m.py"
    fake.parent.mkdir(parents=True, exist_ok=True)
    fake.write_text('X = "PLANTED"\n', encoding="utf-8")
    pyc.parent.mkdir(parents=True, exist_ok=True)
    py_compile.compile(
        str(fake),
        cfile=str(pyc),
        optimize=2,
        invalidation_mode=py_compile.PycInvalidationMode.UNCHECKED_HASH,
        doraise=True,
    )


def _mirror(prefix: Path, src: Path) -> Path:
    """Where a ``pycache_prefix`` of *prefix* keeps ``src/m.py``'s opt-2 bytecode."""
    return prefix / Path(str(src).lstrip(os.sep)) / f"m.{sys.implementation.cache_tag}.opt-2.pyc"


def _server_import(src: Path, prefix: Path | None, env_prefix: Path | None = None) -> str:
    """``m.X`` as a server's flags load it: ``-OO -X pycache_prefix=<prefix>``."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
    if env_prefix is not None:
        env["PYTHONPYCACHEPREFIX"] = str(env_prefix)
    flags = ["-X", f"pycache_prefix={prefix}"] if prefix is not None else []
    out = subprocess.run(
        [sys.executable, "-s", "-OO", *flags, "-c", "import m; print(m.X)"],
        cwd=src,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    return out.stdout.strip()


@pytest.fixture
def packaged(tmp_path, monkeypatch) -> Path:
    """A writable packaged install: ``<tmp>/site-packages/kiro_crew``."""
    package = tmp_path / "lib" / "site-packages" / "kiro_crew"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    monkeypatch.setattr(opt2_pycache, "_package_dir", lambda: str(package))
    monkeypatch.setattr(opt2_pycache, "_ready", opt2_pycache._UNDECIDED)
    # A test's fill must give up well inside the suite's own per-test timeout.
    monkeypatch.setattr(opt2_pycache, "_FILL_TIMEOUT_SECS", default_timeout())
    # The real recorder imports every chat server (seconds); its own tests are below
    # and in test_helper_codegen.py.
    monkeypatch.setattr(opt2_pycache, "_record_codegen", lambda *_args: None)
    return package


_REAL_RECORD_CODEGEN = opt2_pycache._record_codegen


def _fake_recorder(tmp_path: Path, monkeypatch, body: str) -> None:
    """Make the fill run *body* as its codegen recorder (``-m``), the real call around it."""
    folder = tmp_path / "recorder"
    folder.mkdir()
    (folder / "fake_codegen_record.py").write_text(body, encoding="utf-8")
    monkeypatch.setenv("PYTHONPATH", str(folder))
    monkeypatch.setattr(opt2_pycache, "_CODEGEN_MODULE", "fake_codegen_record")
    monkeypatch.setattr(opt2_pycache, "_record_codegen", _REAL_RECORD_CODEGEN)


@_POSIX_ONLY
def test_the_fill_records_the_servers_codegen_with_their_flags(packaged, tmp_path, monkeypatch):
    src = tmp_path / "src"
    _module(src)
    mode_file = tmp_path / "staging-mode"
    record_mode = (
        "import os\n"
        f"open({str(mode_file)!r}, 'w').write("
        "oct(os.stat(os.environ['PYTHONPYCACHEPREFIX']).st_mode & 0o777))\n"
    )
    _script(tmp_path, monkeypatch, record_mode + _compile_src(src))
    _fake_recorder(
        tmp_path,
        monkeypatch,
        "import json, sys\n"
        "columns = next(compile('0', '', 'eval').co_positions())[2] is not None\n"
        "json.dump({'optimize': sys.flags.optimize, 'columns': columns,"
        " 'prefix': sys.pycache_prefix, 'writes': not sys.dont_write_bytecode},"
        " open(sys.argv[1], 'w'))\n",
    )
    umask = os.umask(0o002)  # a group-shared umask: the fill still seals its directory
    try:
        opt2_pycache.refresh(sys.executable)
    finally:
        os.umask(umask)
    target = opt2_pycache.cache_dir()
    assert (target / ".complete").is_file()
    # Private while the compiler writes and the recorder imports, then readable by the servers.
    assert mode_file.read_text(encoding="utf-8") == oct(0o700)
    assert target.stat().st_mode & 0o777 == 0o755  # nobody else may swap helper-codegen.bin
    flags = json.loads((target / "helper-codegen.bin").read_text(encoding="utf-8"))
    # The servers' own flags, over the bytecode this fill just compiled.
    assert flags["optimize"] == 2 and flags["columns"] is False
    assert flags["writes"] is False  # only the fill's own compile adds bytecode
    assert Path(flags["prefix"]).parent == target.parent
    assert Path(flags["prefix"]).name.startswith(".fill-")


@_POSIX_ONLY
def test_a_failed_recording_still_completes_the_cache(packaged, tmp_path, monkeypatch, caplog):
    src = tmp_path / "src"
    _module(src)
    _script(tmp_path, monkeypatch, _compile_src(src))
    _fake_recorder(tmp_path, monkeypatch, "raise SystemExit(3)\n")
    opt2_pycache.refresh(sys.executable)
    target = opt2_pycache.cache_dir()
    assert (target / ".complete").is_file()
    assert _server_import(src, target) == "real"
    assert not (target / "helper-codegen.bin").exists()
    assert "codegen not recorded (3)" in caplog.text
    assert sorted(p.name for p in target.parent.iterdir()) == [target.name]  # no log left


@_POSIX_ONLY
def test_a_recording_the_gateways_exit_ended_completes_nothing(packaged, tmp_path, monkeypatch):
    """The next start fills again, and records the codegen this one did not."""
    src = tmp_path / "src"
    _module(src)
    _script(tmp_path, monkeypatch, _compile_src(src))
    monkeypatch.setattr(opt2_pycache._compile, "stopping", False)

    def stopped(*_args) -> None:
        opt2_pycache._compile.stopping = True

    monkeypatch.setattr(opt2_pycache, "_record_codegen", stopped)
    opt2_pycache.refresh(sys.executable)
    target = opt2_pycache.cache_dir()
    assert not target.exists()
    assert list(target.parent.iterdir()) == []


@_POSIX_ONLY
def test_a_packaged_install_gets_a_versioned_cache_inside_its_package(packaged):
    assert opt2_pycache.cache_dir() == packaged / ".pycache-opt2" / f"{__version__}-{_TAG}"


@_POSIX_ONLY
def test_the_cache_is_inside_what_every_sandbox_seals(packaged):
    """Linux bind and Seatbelt deny cover the package directory, so the cache too."""
    cache = str(opt2_pycache.cache_dir())
    host = PlanHost(home="/srv/u", cwd="/work", install_root_targets=(str(packaged),), uid=1, gid=1)
    for backend in (BACKEND_NAMESPACE, BACKEND_SEATBELT):
        for tier in ("standard", "cc", "strict"):
            plan = plan_confinement(SandboxRequest(tier=tier, backend=backend), host)
            sealed = [p for p in plan.readonly if cache.startswith(p + os.sep)]
            assert sealed == [str(packaged)], (backend, tier)
    profile = sandbox_seatbelt.render_seatbelt_profile(
        plan_confinement(SandboxRequest(tier="standard", backend=BACKEND_SEATBELT), host)
    )
    assert f'(deny file-write* (subpath "{packaged}"))' in profile


def test_an_unsealed_install_gets_no_cache(tmp_path, monkeypatch):
    # An editable or source checkout: the agent may write the tree, so no prefix there.
    source = tmp_path / "src" / "kiro_crew"
    source.mkdir(parents=True)
    monkeypatch.setattr(opt2_pycache, "_package_dir", lambda: str(source))
    assert opt2_pycache.cache_dir() is None


@_POSIX_ONLY
def test_an_install_the_gateway_cannot_write_gets_no_cache(packaged):
    packaged.chmod(0o555)
    try:
        if os.access(packaged, os.W_OK):
            pytest.skip("running as root: every directory is writable")
        assert opt2_pycache.cache_dir() is None
    finally:
        packaged.chmod(0o755)


@_POSIX_ONLY
def test_a_planted_pyc_outside_the_prefix_is_never_loaded(tmp_path):
    src = tmp_path / "src"
    _module(src)
    # Beside the source, as an agent could write into a writable site-packages.
    _plant(src / "__pycache__" / f"m.{sys.implementation.cache_tag}.opt-2.pyc", tmp_path)
    assert _server_import(src, None) == "PLANTED"  # the control: -OO alone loads it
    # Under an env prefix: ``-X`` wins over ``PYTHONPYCACHEPREFIX``.
    _plant(_mirror(tmp_path / "agent-prefix", src), tmp_path)
    prefix = tmp_path / "sealed"
    prefix.mkdir()
    prefix.chmod(0o555)  # read-only, as inside the sandbox
    try:
        assert _server_import(src, prefix, env_prefix=tmp_path / "agent-prefix") == "real"
        if not os.access(prefix, os.W_OK):  # root writes through the mode bits
            assert not any(prefix.iterdir()), "a read-only prefix gains nothing"
    finally:
        prefix.chmod(0o755)


def _script(tmp_path: Path, monkeypatch, body: str) -> None:
    """Make the fill run *body* as its compile script."""
    script = tmp_path / f"fill_{abs(hash(body))}.py"
    script.write_text(body, encoding="utf-8")
    monkeypatch.setattr(opt2_pycache, "_FILL_SCRIPT", script)


def _compile_src(src: Path) -> str:
    return f"import compileall\ncompileall.compile_dir({str(src)!r}, quiet=2, optimize=2)\n"


def _alive(pid: int) -> bool:
    try:
        state = Path(f"/proc/{pid}/stat").read_text().split(")")[-1].split()[0]
    except OSError:
        return False
    return state != "Z"


@_POSIX_ONLY
def test_refresh_fills_once_and_drops_other_versions(packaged, tmp_path, monkeypatch):
    src = tmp_path / "src"
    _module(src)
    _script(tmp_path, monkeypatch, _compile_src(src))
    target = opt2_pycache.cache_dir()
    (target.parent / f"0.0.1-{_TAG}").mkdir(parents=True)  # another version's cache
    (target.parent / ".fill-1").mkdir()  # a fill that never finished
    opt2_pycache.refresh(sys.executable)

    assert sorted(p.name for p in target.parent.iterdir()) == [target.name]
    assert (target / ".complete").is_file()
    assert _mirror(target, src).is_file()
    assert _server_import(src, target) == "real"
    filled = os.lstat(target).st_ino

    # The next start finds it complete and compiles nothing.
    _script(tmp_path, monkeypatch, "raise SystemExit('no fill expected')\n")
    opt2_pycache.refresh(sys.executable)
    assert os.lstat(target).st_ino == filled

    # A changed package tree refills.
    (packaged / "new.py").write_text("", encoding="utf-8")
    _script(tmp_path, monkeypatch, _compile_src(src))
    opt2_pycache.refresh(sys.executable)
    assert os.lstat(target).st_ino != filled
    assert sorted(p.name for p in target.parent.iterdir()) == [target.name]


@_POSIX_ONLY
def test_the_cache_is_compiled_without_column_ranges(packaged, tmp_path, monkeypatch):
    """The servers run ``-X no_debug_ranges`` and the fill compiles the same way; a cache
    recorded before the mode was part of its record is filled again."""
    src = tmp_path / "src"
    src.mkdir()
    (src / "m.py").write_text("def f(a):\n    return a.x + a.y\n", encoding="utf-8")
    _script(tmp_path, monkeypatch, _compile_src(src))
    target = opt2_pycache.cache_dir()
    opt2_pycache.refresh(sys.executable)
    code = SourcelessFileLoader("m", str(_mirror(target, src))).get_code("m")
    f = next(c for c in code.co_consts if hasattr(c, "co_positions"))
    assert {column for _, _, column, _ in f.co_positions()} == {None}

    complete = target / ".complete"
    mode = f"|{opt2_pycache.NO_DEBUG_RANGES}"
    recorded = json.loads(complete.read_text(encoding="utf-8"))["fingerprint"]
    assert recorded.endswith(mode)
    complete.write_text(json.dumps({"fingerprint": recorded.removesuffix(mode)}), encoding="utf-8")
    filled = os.lstat(target).st_ino
    opt2_pycache.refresh(sys.executable)
    assert os.lstat(target).st_ino != filled


@_POSIX_ONLY
def test_the_servers_use_the_cache_only_once_it_is_complete(packaged, tmp_path, monkeypatch):
    target = opt2_pycache.cache_dir()
    target.mkdir(parents=True)  # filling, or a fill that died before its record
    assert opt2_pycache.ready_cache_dir() is None
    (target / ".complete").write_text("{}", encoding="utf-8")
    assert opt2_pycache.ready_cache_dir() is None  # decided once per process
    monkeypatch.setattr(opt2_pycache, "_ready", opt2_pycache._UNDECIDED)
    assert opt2_pycache.ready_cache_dir() == target


@_POSIX_ONLY
def test_the_daemon_takes_the_gateways_launch_decision(packaged, monkeypatch):
    """gatewayd checks each chat server's spawn against the argv it builds itself,
    so it must build the one the gateway wrote, even when the cache completed in
    between (``hand_launch_decision`` / ``adopt_launch_decision``)."""
    target = opt2_pycache.cache_dir()
    env: dict[str, str] = {}
    opt2_pycache.hand_launch_decision(env)  # the gateway decided before the fill
    assert env[opt2_pycache.LAUNCH_ENV] == ""
    target.mkdir(parents=True)
    (target / ".complete").write_text("{}", encoding="utf-8")  # the fill completes
    monkeypatch.setattr(opt2_pycache, "_ready", opt2_pycache._UNDECIDED)  # the daemon
    opt2_pycache.adopt_launch_decision(env[opt2_pycache.LAUNCH_ENV])
    assert opt2_pycache.ready_cache_dir() is None
    # The next gateway run hands the cache, and the daemon follows it.
    opt2_pycache.adopt_launch_decision(str(target))
    assert opt2_pycache.ready_cache_dir() == target
    assert opt2_pycache.launch_decision() == str(target)
    # A value naming anything but this install's cache switches it off.
    opt2_pycache.adopt_launch_decision("/elsewhere/.pycache-opt2/x")
    assert opt2_pycache.ready_cache_dir() is None


@_POSIX_ONLY
def test_an_interrupted_fill_is_not_recorded(packaged, tmp_path, monkeypatch):
    """A fill killed by a signal (Ctrl-C, a service stop) leaves no cache, so the
    next start fills again instead of trusting a partial one."""
    _script(tmp_path, monkeypatch, "import signal\nsignal.raise_signal(signal.SIGTERM)\n")
    target = opt2_pycache.cache_dir()
    opt2_pycache.refresh(sys.executable)
    assert not target.exists()
    assert list(target.parent.iterdir()) == []


@pytest.mark.parametrize("stopping", [True, False])
def test_only_a_fill_that_fails_by_itself_is_news(packaged, monkeypatch, caplog, stopping):
    """A stop or a restart while the fill runs ends it on purpose."""

    def ended(*_args, **_kwargs) -> int:
        opt2_pycache._compile.stopping = stopping
        return -9

    monkeypatch.setattr(opt2_pycache._compile, "run", ended)
    opt2_pycache.refresh(sys.executable)
    assert ("fill ended with exit -9" in caplog.text) is not stopping


def _sleeping_worker_script(pidfile: Path, then: str) -> str:
    """A compile that starts one long-lived worker, records its pid, then runs *then*."""
    return (
        "import os, subprocess, sys\n"
        "w = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(600)'])\n"
        f"open({str(pidfile)!r} + '.tmp', 'w').write(str(w.pid))\n"
        f"os.replace({str(pidfile)!r} + '.tmp', {str(pidfile)!r})\n"
        f"{then}\n"
    )


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc")
def test_a_killed_compiler_leaves_no_workers_behind(packaged, tmp_path, monkeypatch):
    """The compile's parent dies while a worker it started still runs: the whole
    process group is killed, and the fill returns instead of waiting on the worker."""
    pidfile = tmp_path / "worker.pid"
    # SIGTERM ends the parent without a core file.
    then = "import signal; signal.raise_signal(signal.SIGTERM)"
    _script(tmp_path, monkeypatch, _sleeping_worker_script(pidfile, then))
    opt2_pycache.refresh(sys.executable)
    worker = int(pidfile.read_text())
    wait_until(lambda: not _alive(worker), describe=lambda: f"worker {worker} still alive")
    assert not opt2_pycache.cache_dir().exists()


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc")
def test_a_stop_kills_the_whole_compile(packaged, tmp_path, monkeypatch):
    """The gateway's exit path calls ``stop_fill`` from another thread."""
    pidfile = tmp_path / "worker.pid"
    _script(tmp_path, monkeypatch, _sleeping_worker_script(pidfile, "import time; time.sleep(600)"))
    done = threading.Event()

    def _fill() -> None:
        opt2_pycache.refresh(sys.executable)
        done.set()

    thread = threading.Thread(target=_fill, daemon=True)
    thread.start()
    try:
        worker = int(
            wait_until(
                pidfile.read_text,
                ignoring=(FileNotFoundError,),
                describe=lambda: "the compile never started its worker",
            )
        )
        opt2_pycache.stop_fill()
        wait_until(done.is_set, describe=lambda: "the fill did not return after stop_fill")
        wait_until(lambda: not _alive(worker), describe=lambda: f"worker {worker} still alive")
        assert not opt2_pycache.cache_dir().exists()
    finally:
        # Whatever failed above, the compile this test started ends with it.
        wait_until(
            lambda: (opt2_pycache.stop_fill(), not thread.is_alive())[1],
            describe=lambda: "the test's fill thread is still running",
        )
        thread.join()


@_POSIX_ONLY
def test_no_fill_starts_after_a_stop(packaged, tmp_path, monkeypatch):
    """A stop that lands before the compile is spawned closes the process to fills,
    so the spawn cannot slip past it (the restart and exit paths)."""
    marker = tmp_path / "ran"
    _script(tmp_path, monkeypatch, f"open({str(marker)!r}, 'w').close()\n")
    opt2_pycache.stop_fill()
    opt2_pycache.refresh(sys.executable)
    assert not marker.exists()
    assert not opt2_pycache.cache_dir().exists()


@_POSIX_ONLY
def test_a_timed_out_fill_is_killed_and_not_recorded(packaged, tmp_path, monkeypatch):
    _script(tmp_path, monkeypatch, "import time\ntime.sleep(600)\n")
    monkeypatch.setattr(opt2_pycache, "_FILL_TIMEOUT_SECS", 0)  # times out at once
    opt2_pycache.refresh(sys.executable)
    assert opt2_pycache._compile.running is None
    assert not opt2_pycache.cache_dir().exists()


@_POSIX_ONLY
@requires_symlinks
def test_the_compile_never_reads_through_a_link(tmp_path, monkeypatch):
    """``site-packages`` is agent-writable and the cache agent-readable, so a link
    planted there must not carry another file's text into the cache."""
    root = tmp_path / "site-packages"
    (root / "pkg").mkdir(parents=True)
    (root / "pkg" / "ok.py").write_text("X = 1\n", encoding="utf-8")
    hidden = tmp_path / "hidden"
    hidden.mkdir()
    canary = "CANARY-opt2-not-a-secret"
    (hidden / "secret.json").write_text(f'{{"key": "{canary}", "on": true}}\n', encoding="utf-8")
    (hidden / "mod.py").write_text(f'X = "{canary}"\n', encoding="utf-8")
    (root / "leak.py").symlink_to(hidden / "secret.json")  # a linked file
    (root / "linked_dir").symlink_to(hidden, target_is_directory=True)  # a linked dir
    prefix = tmp_path / "prefix"
    monkeypatch.setattr(sys, "pycache_prefix", str(prefix))

    sources = opt2_fill._sources(str(root))
    assert sorted(Path(p).name for p in sources) == ["ok.py"]
    real_root = os.path.realpath(root)
    # A path through a linked directory is refused at open time too.
    assert "outside" in opt2_fill._compile((str(root / "linked_dir" / "mod.py"), real_root))
    assert opt2_fill._compile((str(root / "leak.py"), real_root)) is not None
    for path in sources:
        assert opt2_fill._compile((path, real_root)) is None
    written = [p.read_bytes() for p in prefix.rglob("*.pyc")]
    assert len(written) == 1
    assert not any(canary.encode() in data for data in written)


def test_the_compile_refuses_to_run_without_a_prefix(monkeypatch):
    monkeypatch.setattr(sys, "pycache_prefix", None)
    assert opt2_fill.main([]) == 2


@_POSIX_ONLY
@requires_symlinks
def test_the_compile_script_end_to_end(tmp_path, monkeypatch, capsys):
    """``main`` over one root: real files compiled, a broken one left uncached, a
    link skipped and named."""
    root = tmp_path / "root"
    root.mkdir()
    (root / "ok.py").write_text("X = 1\n", encoding="utf-8")
    (root / "broken.py").write_text("def (\n", encoding="utf-8")
    (tmp_path / "outside.py").write_text("Y = 2\n", encoding="utf-8")
    (root / "linked.py").symlink_to(tmp_path / "outside.py")
    prefix = tmp_path / "prefix"
    monkeypatch.setattr(sys, "pycache_prefix", str(prefix))
    # As the fill hands it over: in the env, which spawn-started workers read.
    monkeypatch.setenv("PYTHONPYCACHEPREFIX", str(prefix))
    # The fill is a process of its own; here ``main`` runs in the test worker, where
    # Linux's default from Python 3.14 (``forkserver``) would keep a server process and
    # its temp directory until the worker exits.
    pool = functools.partial(
        opt2_fill.concurrent.futures.ProcessPoolExecutor,
        mp_context=multiprocessing.get_context("spawn"),
    )
    monkeypatch.setattr(opt2_fill.concurrent.futures, "ProcessPoolExecutor", pool)
    monkeypatch.setattr(opt2_fill.sysconfig, "get_path", lambda name: None)  # no stdlib
    monkeypatch.setattr(opt2_fill.os, "nice", lambda inc: 0)  # leave the test's priority
    assert opt2_fill.main([str(root)]) == 0
    # Only opt-2 files are the compile's; this process's own imports add plain ones.
    written = sorted(p.name for p in prefix.rglob("*.opt-2.pyc"))
    assert written == [f"ok.{sys.implementation.cache_tag}.opt-2.pyc"]
    assert "skipped link" in capsys.readouterr().err


def test_fill_without_a_pool(tmp_path, monkeypatch, capsys):
    """The pool's locks are files in ``/dev/shm``. Where none can be made, ``main``
    compiles in its own process and says so."""
    # Short names: the cache path holds the source's whole path again, and Windows
    # may cap a path at 260 characters.
    root = tmp_path / "r"
    _module(root)
    prefix = tmp_path / "p"
    monkeypatch.setattr(sys, "pycache_prefix", str(prefix))

    def no_locks(**_kwargs):
        raise OSError(errno.EROFS, "Read-only file system")

    monkeypatch.setattr(opt2_fill.concurrent.futures, "ProcessPoolExecutor", no_locks)
    monkeypatch.setattr(opt2_fill.sysconfig, "get_path", lambda name: None)  # no stdlib
    if hasattr(os, "nice"):
        monkeypatch.setattr(opt2_fill.os, "nice", lambda inc: 0)  # leave the test's priority
    assert opt2_fill.main([str(root)]) == 0
    written = [p.name for p in prefix.rglob("m.*.opt-2.pyc")]
    assert written == [f"m.{sys.implementation.cache_tag}.opt-2.pyc"]
    assert "Read-only file system" in capsys.readouterr().err


def test_a_source_that_breaks_the_compiler_is_skipped_not_fatal(tmp_path, monkeypatch):
    """A pathological source (RecursionError/MemoryError in ``compile``) leaves only
    that file uncached; it must never end the whole fill."""
    root = tmp_path / "root"
    root.mkdir()
    deep = root / "deep.py"
    deep.write_text("x = " + "-" * 200_000 + "1\n", encoding="utf-8")
    monkeypatch.setattr(sys, "pycache_prefix", str(tmp_path / "prefix"))
    reason = opt2_fill._compile((str(deep), os.path.realpath(root)))
    assert reason is not None and "deep.py" in reason


@_POSIX_ONLY
def test_the_compile_skips_what_it_cannot_open_or_is_not_a_file(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    fifo = root / "pipe.py"
    os.mkfifo(fifo)
    real_root = os.path.realpath(root)
    assert "not a regular file" in opt2_fill._compile((str(fifo), real_root))
    assert opt2_fill._compile((str(root / "gone.py"), real_root)) is not None


@_POSIX_ONLY
@requires_symlinks
def test_refresh_refuses_a_linked_cache_root(packaged, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    (elsewhere / "keep").mkdir(parents=True)
    (packaged / ".pycache-opt2").symlink_to(elsewhere, target_is_directory=True)
    opt2_pycache.refresh(sys.executable)
    assert (elsewhere / "keep").is_dir()


def test_windows_ends_the_compile_by_its_process_tree(tmp_path, monkeypatch):
    """Windows has no process groups: a stop and a timeout must still end the child."""
    from kiro_crew import background_compile, platform_compat

    killed: list[int] = []

    def _end_tree(proc: "subprocess.Popen[bytes]") -> None:
        killed.append(proc.pid)
        proc.kill()

    monkeypatch.setattr(platform_compat, "IS_POSIX", False)
    monkeypatch.setattr(platform_compat, "kill_popen_tree", _end_tree)
    child = background_compile.BackgroundCompile("test")
    returned = child.run(
        [sys.executable, "-c", "import time; time.sleep(600)"],
        env=dict(os.environ),
        cwd=str(tmp_path),
        log=tmp_path / "log",
        timeout=0,
    )
    assert returned is None and len(killed) == 1


@pytest.mark.skipif(os.name != "posix", reason="process groups")
@pytest.mark.parametrize("own_group", [True, False])
def test_a_build_leads_a_group_unless_its_caller_is_the_one_that_is_killed(tmp_path, own_group):
    """A cancelled update kills the group of its preparation, which builds an image."""
    from kiro_crew import background_compile

    log = tmp_path / "log"
    returned = background_compile.BackgroundCompile("test").run(
        [sys.executable, "-c", "import os, sys; print(os.getpgrp(), file=sys.stderr)"],
        env=dict(os.environ),
        cwd=str(tmp_path),
        log=log,
        timeout=default_timeout(),
        own_group=own_group,
    )
    assert returned == 0
    assert (int(log.read_text()) == os.getpgrp()) is not own_group


def test_a_build_in_its_callers_group_is_killed_alone(tmp_path, monkeypatch):
    from kiro_crew import background_compile

    monkeypatch.setattr(background_compile, "_kill_group", lambda _proc: pytest.fail("a group"))
    returned = background_compile.BackgroundCompile("test").run(
        [sys.executable, "-c", "import time; time.sleep(600)"],
        env=dict(os.environ),
        cwd=str(tmp_path),
        log=tmp_path / "log",
        timeout=0,
        own_group=False,
    )
    assert returned is None
