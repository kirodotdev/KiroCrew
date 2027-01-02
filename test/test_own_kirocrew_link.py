"""An agent's ``kirocrew`` resolves to the install the gateway runs.

An older install's launcher in ``~/.local/bin`` must not win the PATH lookup: an
old CLI's config save strips every crewmate's member identity. The gateway links
its own ``kirocrew`` into a crew-home directory that holds nothing else, and
:func:`kiro_crew.env.augmented_path` lists that directory ahead of
``~/.local/bin``. The interpreter's directory stays last, so ``python`` and
``pip`` keep resolving where they did.
"""

from __future__ import annotations

import functools
import json
import os
import shutil
import stat
import subprocess
import sys
import zipfile
from collections.abc import Callable
from concurrent.futures import Future
from pathlib import Path

import pytest

import kiro_crew.agent as agent_mod
import kiro_crew.env as env_mod
import kiro_crew.env_own_kirocrew as own_mod
from kiro_crew import sandbox_leaves, sandbox_precreate, security
from kiro_crew.env import augmented_path
from kiro_crew.env_own_kirocrew import OWN_KIROCREW_DIR
from kiro_crew.testing.wait import default_timeout

# The launcher tests start real interpreters; one worker runs them one at a time.
pytestmark = pytest.mark.xdist_group(name="own_kirocrew_link_children")

_POSIX_ONLY = pytest.mark.skipif(
    os.name == "nt", reason="the POSIX entry is a symlink; Windows writes a .exe or .cmd"
)


def _executable(path: Path, body: str = "#!/bin/sh\nexit 0\n") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)
    return path


@pytest.fixture
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    """A home with a stale ``~/.local/bin/kirocrew``, a crew home, and this install."""
    home = tmp_path / "home"
    crew_home = tmp_path / "crew"
    crew_home.mkdir()
    stale = _executable(home / ".local" / "bin" / "kirocrew")
    this_install = _executable(tmp_path / "install" / "bin" / "kirocrew")
    base = tmp_path / "base"
    base_python = _executable(base / "python")
    monkeypatch.setenv("HOME", str(home))
    # mise's data dir comes from these before HOME, so an inherited one would put the
    # real home's mise shims on the lookup path.
    for name in ("MISE_DATA_DIR", "MISE_CONFIG_DIR", "MISE_STATE_DIR", "XDG_DATA_HOME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(own_mod, "peek_data_home", lambda: crew_home)
    monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: crew_home)
    monkeypatch.setattr(agent_mod, "_resolve_kirocrew_bin", lambda: str(this_install))
    promoted = _executable(tmp_path / "install-next" / "bin" / "kirocrew")
    monkeypatch.setattr(agent_mod, "_through_stable_link", lambda _p: str(promoted))
    return {
        "promoted": promoted,
        "home": home,
        "crew_home": crew_home,
        "stale": stale,
        "this_install": this_install,
        "base": base,
        "base_python": base_python,
    }


def _which(name: str, base: Path) -> str | None:
    return shutil.which(name, path=augmented_path(str(base)))


@_POSIX_ONLY
class TestAnAgentReachesThisInstall:
    def test_a_stale_launcher_in_local_bin_loses_the_lookup(self, host) -> None:
        assert agent_mod.refresh_own_kirocrew_link() is not None

        found = _which("kirocrew", host["base"])

        assert found is not None
        assert os.path.realpath(found) == os.path.realpath(host["this_install"])

    def test_the_link_names_the_running_tree_not_the_promoted_stable_link(self, host) -> None:
        """An update promotes the stable link before the gateway restarts."""
        agent_mod.refresh_own_kirocrew_link()

        link = host["crew_home"] / OWN_KIROCREW_DIR / "kirocrew"
        assert os.readlink(link) == str(host["this_install"])
        assert os.readlink(link) != str(host["promoted"])

    def test_the_link_directory_holds_only_kirocrew(self, host) -> None:
        agent_mod.refresh_own_kirocrew_link()

        directory = host["crew_home"] / OWN_KIROCREW_DIR
        assert sorted(os.listdir(directory)) == ["kirocrew"]
        assert stat.S_IMODE(directory.stat().st_mode) == 0o700

    def test_python_resolves_exactly_as_without_the_link(self, host, monkeypatch) -> None:
        agent_mod.refresh_own_kirocrew_link()
        with_link = _which("python", host["base"])
        monkeypatch.setattr(env_mod, "_own_kirocrew_dirs", lambda: [])
        without_link = _which("python", host["base"])

        assert with_link == without_link
        assert with_link == str(host["base_python"])

    def test_the_link_dir_leads_local_bin_and_the_interpreter_dir_stays_last(self, host) -> None:
        dirs = augmented_path(str(host["base"])).split(os.pathsep)

        own = dirs.index(str(host["crew_home"] / OWN_KIROCREW_DIR))
        assert own < dirs.index(str(host["home"] / ".local" / "bin"))
        tail = env_mod._interpreter_script_dirs()
        assert dirs[-len(tail) :] == tail

    def test_before_the_gateway_links_it_the_lookup_is_unchanged(self, host) -> None:
        """An empty or absent directory is a PATH entry nothing resolves through."""
        found = _which("kirocrew", host["base"])

        assert found is not None
        assert os.path.realpath(found) == os.path.realpath(host["stale"])

    def test_a_symlinked_link_directory_is_not_listed_or_written(self, host, tmp_path) -> None:
        """A link at the directory NAME would put a tree it chose ahead of ~/.local/bin."""
        planted = tmp_path / "planted"
        _executable(planted / "kirocrew")
        (host["crew_home"] / OWN_KIROCREW_DIR).symlink_to(planted)

        assert agent_mod.refresh_own_kirocrew_link() is None
        found = _which("kirocrew", host["base"])

        assert found is not None
        assert os.path.realpath(found) == os.path.realpath(host["stale"])
        assert sorted(os.listdir(planted)) == ["kirocrew"]

    def test_a_pinned_home_gets_no_link_directory(self, host) -> None:
        """A caller resolving another account's tools must not get this crew's link."""
        dirs = augmented_path(str(host["base"]), home=str(host["home"])).split(os.pathsep)

        assert str(host["crew_home"] / OWN_KIROCREW_DIR) not in dirs


@_POSIX_ONLY
class TestTheGatewayRefreshesTheLink:
    def test_a_second_refresh_changes_nothing(self, host) -> None:
        assert agent_mod.refresh_own_kirocrew_link() is not None
        assert agent_mod.refresh_own_kirocrew_link() is None

    def test_a_link_to_another_install_is_repointed(self, host) -> None:
        directory = host["crew_home"] / OWN_KIROCREW_DIR
        directory.mkdir()
        (directory / "kirocrew").symlink_to(host["stale"])

        assert agent_mod.refresh_own_kirocrew_link() is not None

        assert os.readlink(directory / "kirocrew") == str(host["this_install"])
        assert sorted(os.listdir(directory)) == ["kirocrew"]

    def test_a_bare_name_writes_no_link(self, host, monkeypatch) -> None:
        monkeypatch.setattr(agent_mod, "_resolve_kirocrew_bin", lambda: "kirocrew")

        assert agent_mod.refresh_own_kirocrew_link() is None
        assert not (host["crew_home"] / OWN_KIROCREW_DIR / "kirocrew").exists()

    def test_an_unwritable_crew_home_is_logged_not_raised(self, host, monkeypatch) -> None:
        def _refuse(*_a, **_k):
            raise PermissionError("read-only")

        monkeypatch.setattr(agent_mod, "mkdirs_owner_only", _refuse)

        assert agent_mod.refresh_own_kirocrew_link() is None


@_POSIX_ONLY
@pytest.mark.parametrize(
    "path",
    [
        "~/.kiro/crew/kirocrew-bin/kirocrew",
        "~/.kirocrew/kirocrew-bin/kirocrew",
        "~/.kiro/crew/kirocrew-bin/kirocrew.cmd",
    ],
)
def test_the_file_tool_gate_refuses_a_write_to_the_link(path: str) -> None:
    assert security.is_sensitive_write_path(path) is True
    assert security.is_sensitive_path(path) is False


@_POSIX_ONLY
def test_the_link_directory_is_sealed_read_only_in_the_sandbox() -> None:
    """Writable, it would let an agent choose the ``kirocrew`` every lookup runs."""
    assert OWN_KIROCREW_DIR in sandbox_leaves._CREW_READONLY_LEAVES
    assert OWN_KIROCREW_DIR in sandbox_leaves._CREW_CHILD_READABLE_LEAVES
    assert OWN_KIROCREW_DIR in sandbox_precreate._CREW_PRECREATE_READONLY_DIR_LEAVES
    assert OWN_KIROCREW_DIR in sandbox_precreate._CREW_NOFOLLOW_READONLY_DIR_LEAVES


class TestTheLinkDirectoryIsListedOnlyWhenItCanBeNamed:
    """``own_kirocrew_dirs`` lists nothing it cannot name safely."""

    def test_windows_lists_the_directory_too(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(own_mod.platform_compat, "IS_WINDOWS", True)
        monkeypatch.setattr(own_mod, "peek_data_home", lambda: tmp_path)
        (tmp_path / OWN_KIROCREW_DIR).mkdir()

        assert own_mod.own_kirocrew_dirs(lambda value: value) == [str(tmp_path / OWN_KIROCREW_DIR)]

    def test_a_junction_at_the_directory_name_is_not_listed(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``islink`` is False for a Windows junction; the listing must still refuse it."""
        monkeypatch.setattr(own_mod, "peek_data_home", lambda: tmp_path)
        (tmp_path / OWN_KIROCREW_DIR).mkdir()
        named = str(tmp_path / OWN_KIROCREW_DIR)
        monkeypatch.setattr(
            own_mod.platform_compat, "is_link_or_junction", lambda value: value == named
        )

        assert own_mod.own_kirocrew_dirs(lambda value: value) == []

    def test_an_unresolvable_crew_home_lists_nothing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def _boom() -> Path:
            raise RuntimeError("no crew home")

        monkeypatch.setattr(own_mod, "peek_data_home", _boom)
        assert own_mod.own_kirocrew_dirs(lambda value: value) == []


class TestTheWindowsForwarderBody:
    """``windows_forwarder``: the one line ``kirocrew.cmd`` holds."""

    def test_it_runs_the_quoted_target_with_every_argument(self) -> None:
        body = own_mod.windows_forwarder(r"C:\Program Files\Kiro Crew\Scripts\kirocrew.cmd")

        assert body == b'@"C:\\Program Files\\Kiro Crew\\Scripts\\kirocrew.cmd" %*\r\n'

    def test_a_percent_in_the_path_is_not_expanded(self) -> None:
        body = own_mod.windows_forwarder(r"C:\100%PATH%\kirocrew.exe")

        assert body == b'@"C:\\100%%PATH%%\\kirocrew.exe" %*\r\n'

    def test_metacharacters_stay_inside_the_quotes(self) -> None:
        body = own_mod.windows_forwarder(r"C:\a&b^c\kirocrew.exe")

        assert body == b'@"C:\\a&b^c\\kirocrew.exe" %*\r\n'

    @pytest.mark.parametrize(
        "bad",
        [
            'C:\\a"b\\kirocrew.exe',
            "C:\\a\r\nb\\kirocrew.exe",
            "C:\\a\0b",
            "C:\\Kiro!Crew\\kirocrew.exe",
            "C:\\Users\\Jos\u00e9\\kirocrew.exe",
        ],
        ids=["quote", "line-break", "nul", "delayed-expansion", "non-ascii"],
    )
    def test_a_target_every_console_cannot_read_alike_gets_no_body(self, bad: str) -> None:
        """``!`` is eaten under ``cmd /V:ON``; a non-ASCII byte depends on ``chcp``."""
        assert own_mod.windows_forwarder(bad) is None


class TestReadingAForwarderBack:
    """``forwarder_target``: which install a forwarder runs, for readers ``realpath`` misses."""

    @pytest.mark.parametrize(
        "target", [r"C:\install\Scripts\kirocrew.cmd", r"C:\100%PATH%\kirocrew.exe"]
    )
    def test_it_reads_back_the_target_it_was_written_for(self, tmp_path, target: str) -> None:
        forwarder = tmp_path / "kirocrew.cmd"
        body = own_mod.windows_forwarder(target)
        assert body is not None
        forwarder.write_bytes(body)

        assert own_mod.forwarder_target(str(forwarder)) == target

    @pytest.mark.parametrize(
        ("name", "body"),
        [
            ("kirocrew.exe", b'@"C:\\x\\kirocrew.exe" %*\r\n'),
            ("kirocrew.cmd", b"@echo off\r\nC:\\x\\kirocrew.exe %*\r\n"),
            ("kirocrew.cmd", b'@"C:\\x\\kirocrew.exe" %*\r\n@"C:\\y\\kirocrew.exe" %*\r\n'),
            ("kirocrew.cmd", b'@"C:\\Jos\xe9\\kirocrew.exe" %*\r\n'),
        ],
        ids=["not-a-cmd", "other-shape", "two-lines", "not-ascii"],
    )
    def test_anything_else_reads_as_no_forwarder(self, tmp_path, name: str, body: bytes) -> None:
        path = tmp_path / name
        path.write_bytes(body)

        assert own_mod.forwarder_target(str(path)) is None

    def test_a_missing_file_reads_as_no_forwarder(self, tmp_path) -> None:
        assert own_mod.forwarder_target(str(tmp_path / "kirocrew.cmd")) is None


@pytest.fixture
def forwarder_dir(tmp_path: Path) -> Path:
    return tmp_path / "crew" / OWN_KIROCREW_DIR


@pytest.fixture
def no_exe_stub(monkeypatch: pytest.MonkeyPatch) -> None:
    """The ``.cmd`` fallback: no console launcher stub in this interpreter's prefix."""
    monkeypatch.setattr(own_mod, "windows_exe_stub", lambda: None)


# Bound at import, before the suite's per-test guard turns the stub off.
_REAL_WINDOWS_EXE_STUB = own_mod.windows_exe_stub


@pytest.fixture
def real_exe_stub(monkeypatch: pytest.MonkeyPatch) -> None:
    """This interpreter's own launcher stub, for the tests that run the real ``.exe``."""
    monkeypatch.setattr(own_mod, "windows_exe_stub", _REAL_WINDOWS_EXE_STUB)


class _Jobs:
    """A stand-in ``subprocess_executor()`` that records each job; *inline* runs it at once."""

    def __init__(self, inline: bool) -> None:
        self.inline = inline
        self.jobs: list[Callable[[], object]] = []

    def submit(self, fn, *args, **kwargs) -> Future:
        job = functools.partial(fn, *args, **kwargs)
        self.jobs.append(job)
        future: Future = Future()
        if self.inline:
            future.set_result(job())
        return future


def _use_jobs(monkeypatch: pytest.MonkeyPatch, inline: bool) -> _Jobs:
    jobs = _Jobs(inline)
    monkeypatch.setattr("kiro_crew.executors.subprocess_executor", lambda: jobs)
    return jobs


@pytest.fixture
def inline_jobs(monkeypatch: pytest.MonkeyPatch) -> _Jobs:
    """The background ``.exe`` job runs to completion inside the refresh."""
    return _use_jobs(monkeypatch, inline=True)


class TestTheSuiteNeverRunsTheLauncherInTheBackground:
    """A test that reaches the refresh queues no ``kirocrew.exe`` check unless it asks to."""

    def test_a_prefix_with_the_launcher_stub_queues_no_job(
        self, forwarder_dir, monkeypatch, tmp_path
    ) -> None:
        # The layout every Windows interpreter has: pip's console launcher stub.
        distlib = tmp_path / "prefix" / "Lib" / "site-packages" / "pip" / "_vendor" / "distlib"
        distlib.mkdir(parents=True)
        for name in ("t64.exe", "t64-arm.exe"):
            (distlib / name).write_bytes(b"STUB")
        monkeypatch.setattr(sys, "prefix", str(tmp_path / "prefix"))
        jobs = _use_jobs(monkeypatch, inline=False)

        agent_mod._refresh_windows_forwarder(forwarder_dir, r"C:\install\Scripts\kirocrew.cmd")

        assert jobs.jobs == []
        assert own_mod.windows_exe_stub() is None


@pytest.mark.usefixtures("no_exe_stub")
class TestTheGatewayWritesTheWindowsForwarder:
    """``_refresh_windows_forwarder``, driven directly so it runs on every OS."""

    def test_it_writes_one_forwarder_naming_the_running_launcher(self, forwarder_dir) -> None:
        target = r"C:\install\Scripts\kirocrew.cmd"

        written = agent_mod._refresh_windows_forwarder(forwarder_dir, target)

        assert written == str(forwarder_dir / "kirocrew.cmd")
        assert sorted(os.listdir(forwarder_dir)) == ["kirocrew.cmd"]
        assert (forwarder_dir / "kirocrew.cmd").read_bytes() == own_mod.windows_forwarder(target)

    def test_a_second_refresh_changes_nothing(self, forwarder_dir) -> None:
        target = r"C:\install\Scripts\kirocrew.cmd"
        agent_mod._refresh_windows_forwarder(forwarder_dir, target)

        assert agent_mod._refresh_windows_forwarder(forwarder_dir, target) is None

    def test_a_forwarder_to_another_install_is_rewritten(self, forwarder_dir) -> None:
        agent_mod._refresh_windows_forwarder(forwarder_dir, r"C:\old\kirocrew.exe")
        target = r"C:\new\Scripts\kirocrew.cmd"

        assert agent_mod._refresh_windows_forwarder(forwarder_dir, target)

        assert (forwarder_dir / "kirocrew.cmd").read_bytes() == own_mod.windows_forwarder(target)

    @pytest.mark.parametrize(
        "unusable",
        [None, "C:\\Users\\Jos\u00e9\\kirocrew.exe", "C:\\Kiro!Crew\\kirocrew.exe", "INSIDE"],
        ids=["unresolved", "non-ascii-without-short-name", "delayed-expansion", "itself"],
    )
    def test_an_unwritable_forwarder_removes_the_stale_one(
        self, forwarder_dir, monkeypatch, unusable: str | None
    ) -> None:
        """A stale forwarder would still win the lookup and run another install."""
        monkeypatch.setattr(agent_mod.platform_compat, "short_path_name", lambda _p: "")
        agent_mod._refresh_windows_forwarder(forwarder_dir, r"C:\old\kirocrew.exe")
        if unusable == "INSIDE":
            unusable = str(forwarder_dir / "kirocrew.cmd")

        assert agent_mod._refresh_windows_forwarder(forwarder_dir, unusable) is None
        assert not (forwarder_dir / "kirocrew.cmd").exists()

    def test_a_non_ascii_target_is_written_by_its_short_name(
        self, forwarder_dir, monkeypatch
    ) -> None:
        """``C:\\Users\\José`` must not lose the fix; its 8.3 name is ASCII."""
        target = "C:\\Users\\Jos\u00e9\\AppData\\Local\\kirocrew.cmd"
        short = r"C:\Users\JOS~1\AppData\Local\kirocrew.cmd"
        monkeypatch.setattr(agent_mod.platform_compat, "short_path_name", {target: short}.get)

        assert agent_mod._refresh_windows_forwarder(forwarder_dir, target)

        assert (forwarder_dir / "kirocrew.cmd").read_bytes() == own_mod.windows_forwarder(short)

    def test_a_short_name_that_is_still_not_ascii_writes_nothing(
        self, forwarder_dir, monkeypatch
    ) -> None:
        """A volume with 8.3 names off hands back the long spelling unchanged."""
        target = "C:\\Users\\Jos\u00e9\\kirocrew.cmd"
        monkeypatch.setattr(agent_mod.platform_compat, "short_path_name", lambda p: p)

        assert agent_mod._refresh_windows_forwarder(forwarder_dir, target) is None
        assert not (forwarder_dir / "kirocrew.cmd").exists()

    def test_the_gateway_start_routes_windows_to_the_forwarder(self, host, monkeypatch) -> None:
        calls: list[tuple[Path, str | None]] = []
        monkeypatch.setattr(agent_mod.platform_compat, "IS_WINDOWS", True)
        monkeypatch.setattr(
            agent_mod, "_refresh_windows_forwarder", lambda d, t: calls.append((d, t)) or None
        )

        agent_mod.refresh_own_kirocrew_link()
        monkeypatch.setattr(agent_mod, "_resolve_kirocrew_bin", lambda: "kirocrew")
        agent_mod.refresh_own_kirocrew_link()

        directory = host["crew_home"] / OWN_KIROCREW_DIR
        assert calls == [(directory, str(host["this_install"])), (directory, None)]
        assert not (directory / "kirocrew").exists()


class TestTheWindowsExeEntry:
    """``kirocrew.exe``: the entry whose arguments no cmd.exe parses."""

    def test_the_bytes_are_stub_shebang_and_a_fixed_zip(self, tmp_path) -> None:
        interpreter = "C:\\Program Files\\Jos\u00e9\\python.exe"
        payload = own_mod.windows_exe(b"STUB", interpreter, [interpreter, "-m", "kiro_crew"])
        exe = tmp_path / "kirocrew.exe"
        exe.write_bytes(payload)

        assert payload.startswith(b'STUB#!"' + interpreter.encode() + b'" -I -S\n')
        assert own_mod.windows_exe(b"STUB", interpreter, [interpreter, "-m", "kiro_crew"]) == (
            payload
        )
        with zipfile.ZipFile(exe) as archive:
            assert [i.date_time for i in archive.infolist()] == [(2020, 1, 1, 0, 0, 0)]
        assert own_mod.exe_interpreter(str(exe)) == interpreter

    def test_the_bootstrap_passes_argv_and_env_and_returns_the_exit_code(self, tmp_path) -> None:
        """The packaged launcher's rule: only PYTHONPATH/PYTHONHOME are dropped."""
        report = (
            "import json, os, sys; print(json.dumps([sys.argv[1:], os.environ.get('PYTHONPATH'),"
            " os.environ.get('PYTHONHOME'), os.environ.get('PYTHONUTF8')])); sys.exit(int(sys.argv[1]))"
        )
        exe = tmp_path / "kirocrew.exe"
        exe.write_bytes(
            own_mod.windows_exe(b"STUB", sys.executable, [sys.executable, "-c", report])
        )
        env = dict(os.environ, PYTHONPATH=str(tmp_path), PYTHONHOME=str(tmp_path), PYTHONUTF8="1")

        result = subprocess.run(
            [sys.executable, "-I", "-S", str(exe), "3", "a&ver", "x^y", '"%OS%"', "a b"],
            env=env,
            capture_output=True,
            encoding="utf-8",
            timeout=default_timeout(),
            check=False,
        )

        assert result.returncode == 3, result.stderr
        assert json.loads(result.stdout) == [
            ["3", "a&ver", "x^y", '"%OS%"', "a b"],
            None,
            None,
            "1",
        ]

    def test_a_cmd_beside_the_launcher_runs_in_its_place(self, tmp_path) -> None:
        """An install that knows only the ``.cmd`` wrote it later, so it names that install."""
        exe = tmp_path / "kirocrew.exe"
        own_child = [sys.executable, "-c", "raise SystemExit(99)"]
        exe.write_bytes(own_mod.windows_exe(b"STUB", sys.executable, own_child))
        beside = tmp_path / "kirocrew.cmd"
        if os.name == "nt":
            beside.write_bytes(b"@echo off\r\necho %*\r\nexit /b 7\r\n")
        else:
            beside.write_bytes(b'#!/bin/sh\necho "$@"\nexit 7\n')
            beside.chmod(0o755)

        result = subprocess.run(
            [sys.executable, "-I", "-S", str(exe), "one", "two"],
            capture_output=True,
            encoding="utf-8",
            timeout=default_timeout(),
            check=False,
        )

        assert result.returncode == 7, result.stderr
        assert result.stdout == "one two\n"

    def test_the_exe_and_the_cmd_never_coexist(
        self, forwarder_dir, monkeypatch, inline_jobs
    ) -> None:
        """PATHEXT puts ``.exe`` first, so a stale one would beat a new ``.cmd``."""
        target = r"C:\install\Scripts\kirocrew.cmd"
        monkeypatch.setattr(own_mod, "windows_exe_stub", lambda: None)
        agent_mod._refresh_windows_forwarder(forwarder_dir, target)
        monkeypatch.setattr(own_mod, "windows_exe_stub", lambda: b"STUB")
        monkeypatch.setattr(own_mod, "_prints_this_version", lambda _p: True)

        # The .cmd is already today's, so nothing is rewritten now.
        assert agent_mod._refresh_windows_forwarder(forwarder_dir, target) is None

        exe = str(forwarder_dir / "kirocrew.exe")
        assert sorted(os.listdir(forwarder_dir)) == ["kirocrew.exe"]
        assert own_mod.exe_interpreter(exe) == sys.executable
        assert len(inline_jobs.jobs) == 1
        assert agent_mod._refresh_windows_forwarder(forwarder_dir, target) is None
        assert sorted(os.listdir(forwarder_dir)) == ["kirocrew.exe"]
        assert len(inline_jobs.jobs) == 1

        # A new launcher that fails its --version run: today's .cmd, alone.
        monkeypatch.setattr(own_mod, "windows_exe_stub", lambda: b"OTHER")
        monkeypatch.setattr(own_mod, "_prints_this_version", lambda _p: False)

        written = agent_mod._refresh_windows_forwarder(forwarder_dir, target)

        assert written == str(forwarder_dir / "kirocrew.cmd")
        assert sorted(os.listdir(forwarder_dir)) == ["kirocrew.cmd"]
        assert (forwarder_dir / "kirocrew.cmd").read_bytes() == own_mod.windows_forwarder(target)

    @pytest.mark.parametrize(
        "unquotable",
        ["C:\\Users\\Jos\u00e9\\kirocrew.exe", "C:\\Kiro!Crew\\kirocrew.exe"],
        ids=["non-ascii-without-short-name", "delayed-expansion"],
    )
    def test_a_target_the_cmd_cannot_carry_still_gets_the_exe(
        self, forwarder_dir, monkeypatch, inline_jobs, unquotable: str
    ) -> None:
        """The ``.exe`` runs this interpreter, not *target*, so it needs no ``.cmd``."""
        monkeypatch.setattr(agent_mod.platform_compat, "short_path_name", lambda _p: "")
        monkeypatch.setattr(own_mod, "windows_exe_stub", lambda: b"STUB")
        monkeypatch.setattr(own_mod, "_prints_this_version", lambda _p: True)

        assert agent_mod._refresh_windows_forwarder(forwarder_dir, unquotable) is None

        assert sorted(os.listdir(forwarder_dir)) == ["kirocrew.exe"]
        assert own_mod.exe_interpreter(str(forwarder_dir / "kirocrew.exe")) == sys.executable
        assert len(inline_jobs.jobs) == 1

    def test_the_probe_runs_off_the_boot_path(self, forwarder_dir, monkeypatch) -> None:
        """The ``--version`` run is a subprocess; the gateway's start must not wait on it."""
        target = r"C:\install\Scripts\kirocrew.cmd"
        held = _use_jobs(monkeypatch, inline=False)
        monkeypatch.setattr(own_mod, "windows_exe_stub", lambda: b"STUB")

        def _not_on_the_boot_path(_launcher: Path) -> bool:
            pytest.fail("the refresh ran the --version probe itself")

        monkeypatch.setattr(own_mod, "_prints_this_version", _not_on_the_boot_path)

        written = agent_mod._refresh_windows_forwarder(forwarder_dir, target)

        assert written == str(forwarder_dir / "kirocrew.cmd")
        assert sorted(os.listdir(forwarder_dir)) == ["kirocrew.cmd"]
        assert len(held.jobs) == 1

        monkeypatch.setattr(own_mod, "_prints_this_version", lambda _p: True)
        held.jobs[0]()

        assert sorted(os.listdir(forwarder_dir)) == ["kirocrew.exe"]

    def test_a_pool_that_cannot_start_leaves_the_cmd(self, forwarder_dir, monkeypatch) -> None:
        """The refresh never raises: with no worker for the check, the ``.cmd`` serves."""
        target = r"C:\install\Scripts\kirocrew.cmd"
        monkeypatch.setattr(own_mod, "windows_exe_stub", lambda: b"STUB")

        def _refused() -> object:
            raise RuntimeError("can't start new thread")

        monkeypatch.setattr("kiro_crew.executors.subprocess_executor", _refused)

        written = agent_mod._refresh_windows_forwarder(forwarder_dir, target)

        assert written == str(forwarder_dir / "kirocrew.cmd")
        assert sorted(os.listdir(forwarder_dir)) == ["kirocrew.cmd"]

    def test_a_launcher_that_cannot_start_leaves_the_cmd(self, forwarder_dir) -> None:
        """Its ``--version`` run fails to start (blocked, say), so the ``.cmd`` stays the entry."""
        forwarder_dir.mkdir(parents=True)
        (forwarder_dir / "kirocrew.cmd").write_bytes(b"@echo today\r\n")

        own_mod.replace_windows_exe(forwarder_dir / "kirocrew.exe", b"not a launcher")

        assert sorted(os.listdir(forwarder_dir)) == ["kirocrew.cmd", "kirocrew.exe.refused"]

    def test_a_refused_launcher_is_not_started_again_until_it_or_the_version_changes(
        self, forwarder_dir, monkeypatch, inline_jobs
    ) -> None:
        """Windows refuses the same bytes again, and each refused start is one more block notice."""
        target = r"C:\install\Scripts\kirocrew.cmd"
        starts: list[Path] = []

        def _refused(launcher: Path) -> bool:
            starts.append(launcher)
            raise PermissionError(1, "blocked by an application control policy")

        monkeypatch.setattr(own_mod, "_prints_this_version", _refused)
        monkeypatch.setattr(own_mod, "windows_exe_stub", lambda: b"STUB")
        for _ in range(3):
            agent_mod._refresh_windows_forwarder(forwarder_dir, target)

        assert len(starts) == 1
        assert sorted(os.listdir(forwarder_dir)) == ["kirocrew.cmd", "kirocrew.exe.refused"]

        monkeypatch.setattr(own_mod, "windows_exe_stub", lambda: b"OTHER")
        agent_mod._refresh_windows_forwarder(forwarder_dir, target)
        monkeypatch.setattr("kiro_crew.version_line", lambda: "kirocrew 99.0.0")
        agent_mod._refresh_windows_forwarder(forwarder_dir, target)
        agent_mod._refresh_windows_forwarder(forwarder_dir, target)

        assert len(starts) == 3
        assert sorted(os.listdir(forwarder_dir)) == ["kirocrew.cmd", "kirocrew.exe.refused"]

    @pytest.mark.parametrize("winerror", [32, 33])
    def test_a_held_staged_file_is_not_recorded_as_refused(
        self, forwarder_dir, monkeypatch, winerror
    ) -> None:
        """A scanner holding the new file is transient, so the next start tries again."""
        starts: list[Path] = []

        def _held(launcher: Path) -> bool:
            starts.append(launcher)
            exc = PermissionError(13, "held by another process")
            exc.winerror = winerror
            raise exc

        forwarder_dir.mkdir(parents=True)
        (forwarder_dir / "kirocrew.cmd").write_bytes(b"@echo today\r\n")
        monkeypatch.setattr(own_mod, "_prints_this_version", _held)
        for _ in range(2):
            own_mod.replace_windows_exe(forwarder_dir / "kirocrew.exe", b"STUB")

        assert len(starts) == 2
        assert sorted(os.listdir(forwarder_dir)) == ["kirocrew.cmd"]

    def test_the_stub_is_read_from_this_prefix_never_from_sys_path(
        self, tmp_path, monkeypatch, real_exe_stub
    ) -> None:
        planted = tmp_path / "pip" / "_vendor" / "distlib"
        planted.mkdir(parents=True)
        (planted / "t64.exe").write_bytes(b"PLANTED")
        (planted / "t64-arm.exe").write_bytes(b"PLANTED")
        monkeypatch.syspath_prepend(str(tmp_path))
        monkeypatch.chdir(tmp_path)

        assert own_mod.windows_exe_stub() != b"PLANTED"

    def test_a_venv_without_pip_reads_the_stub_from_the_shared_pip_its_pth_names(
        self, tmp_path, monkeypatch, real_exe_stub
    ) -> None:
        shared = tmp_path / "shared" / "Lib" / "site-packages"
        distlib = shared / "pip" / "_vendor" / "distlib"
        distlib.mkdir(parents=True)
        (distlib / "t64.exe").write_bytes(b"SHARED")
        (distlib / "t64-arm.exe").write_bytes(b"SHARED")
        site_packages = tmp_path / "venv" / "Lib" / "site-packages"
        site_packages.mkdir(parents=True)
        (site_packages / "pipx_shared.pth").write_text(
            f"# shared libraries\nimport os\n{shared}\n", encoding="utf-8"
        )
        monkeypatch.setattr(sys, "prefix", str(tmp_path / "venv"))

        assert own_mod.windows_exe_stub() == b"SHARED"

    @staticmethod
    def _plant_stub(root: Path, data: bytes) -> None:
        distlib = root / "pip" / "_vendor" / "distlib"
        distlib.mkdir(parents=True)
        (distlib / "t64.exe").write_bytes(data)
        (distlib / "t64-arm.exe").write_bytes(data)

    def _venv(self, tmp_path, monkeypatch, pth_name: str, pth_text: str) -> Path:
        site_packages = tmp_path / "venv" / "Lib" / "site-packages"
        site_packages.mkdir(parents=True)
        (site_packages / pth_name).write_text(pth_text, encoding="utf-8")
        monkeypatch.setattr(sys, "prefix", str(tmp_path / "venv"))
        return site_packages

    def test_the_prefix_stub_wins_over_the_shared_pip(
        self, tmp_path, monkeypatch, real_exe_stub
    ) -> None:
        shared = tmp_path / "shared"
        self._plant_stub(shared, b"SHARED")
        site_packages = self._venv(tmp_path, monkeypatch, "pipx_shared.pth", f"{shared}\n")
        self._plant_stub(site_packages, b"PREFIX")

        assert own_mod.windows_exe_stub() == b"PREFIX"

    def test_a_relative_pipx_shared_line_is_not_read_from_the_working_directory(
        self, tmp_path, monkeypatch, real_exe_stub
    ) -> None:
        work = tmp_path / "work"
        self._plant_stub(work / "shared", b"PLANTED")
        self._venv(tmp_path, monkeypatch, "pipx_shared.pth", "shared\n")
        monkeypatch.chdir(work)

        assert own_mod.windows_exe_stub() is None

    def test_a_pth_file_other_than_pipx_shared_is_not_read(
        self, tmp_path, monkeypatch, real_exe_stub
    ) -> None:
        other = tmp_path / "editable-src"
        self._plant_stub(other, b"OTHER")
        self._venv(tmp_path, monkeypatch, "__editable__.thing.pth", f"{other}\n")

        assert own_mod.windows_exe_stub() is None

    def test_a_pipx_shared_line_with_a_nul_gives_no_stub_rather_than_an_error(
        self, tmp_path, monkeypatch, real_exe_stub
    ) -> None:
        self._venv(tmp_path, monkeypatch, "pipx_shared.pth", f"{tmp_path}/a\0b\n")

        assert own_mod.windows_exe_stub() is None

    def test_a_pipx_shared_file_that_is_not_utf8_gives_no_stub_rather_than_an_error(
        self, tmp_path, monkeypatch, real_exe_stub
    ) -> None:
        site_packages = self._venv(tmp_path, monkeypatch, "pipx_shared.pth", "")
        (site_packages / "pipx_shared.pth").write_bytes(b"\xff\xfe\n")

        assert own_mod.windows_exe_stub() is None


@pytest.mark.usefixtures("real_exe_stub")
@pytest.mark.skipif(os.name != "nt", reason="needs pip's Windows launcher stub")
class TestOnWindowsTheExePassesArgumentsUnparsed:
    @pytest.fixture
    def exe_dir(self, tmp_path: Path) -> Path:
        distlib = Path(sys.prefix, "Lib", "site-packages", "pip", "_vendor", "distlib")
        if not any((distlib / name).is_file() for name in ("t64.exe", "t64-arm.exe")):
            pytest.skip("this interpreter has no pip launcher stub")
        return tmp_path / "crew" / OWN_KIROCREW_DIR

    def test_cmd_metacharacters_reach_the_cli_intact(self, exe_dir, inline_jobs) -> None:
        written = agent_mod._refresh_windows_forwarder(exe_dir, agent_mod._resolve_kirocrew_bin())
        assert written == str(exe_dir / "kirocrew.cmd")
        assert sorted(os.listdir(exe_dir)) == ["kirocrew.exe"]
        entry = str(exe_dir / "kirocrew.exe")

        result = subprocess.run(
            [entry, "a&ver"],
            capture_output=True,
            encoding="utf-8",
            timeout=default_timeout(),
            check=False,
        )

        assert "invalid choice: 'a&ver'" in result.stderr
        assert "Microsoft Windows" not in result.stdout
        assert result.returncode == 2

    def test_a_running_exe_is_set_aside_and_removed_on_a_later_start(
        self, exe_dir, inline_jobs
    ) -> None:
        exe_dir.mkdir(parents=True)
        busy = exe_dir / "kirocrew.exe"
        stub = own_mod.windows_exe_stub()
        assert stub is not None
        reader = [sys.executable, "-c", "import sys; sys.stdin.read()"]
        busy.write_bytes(own_mod.windows_exe(stub, sys.executable, reader))
        running = subprocess.Popen([str(busy)], stdin=subprocess.PIPE)
        try:
            assert agent_mod._refresh_windows_forwarder(exe_dir, r"C:\x\kirocrew.cmd")

            names = sorted(os.listdir(exe_dir))
            assert names[-1] == "kirocrew.exe" and len(names) == 2
            assert names[0].endswith(".deleteme")
        finally:
            running.communicate(b"", timeout=default_timeout())

        assert agent_mod._refresh_windows_forwarder(exe_dir, r"C:\x\kirocrew.cmd") is None
        assert sorted(os.listdir(exe_dir)) == ["kirocrew.exe"]

    def test_the_exit_code_of_a_ctrl_c_passes_through(self, tmp_path) -> None:
        stub = own_mod.windows_exe_stub()
        assert stub is not None
        exe = tmp_path / "kirocrew.exe"
        child = [sys.executable, "-c", "import sys; sys.exit(-1073741510)"]
        exe.write_bytes(own_mod.windows_exe(stub, sys.executable, child))

        assert (
            subprocess.run([str(exe)], timeout=default_timeout(), check=False).returncode
            == 0xC000013A
        )


@pytest.mark.usefixtures("no_exe_stub")
@pytest.mark.skipif(os.name != "nt", reason="needs cmd.exe and PATHEXT lookup")
class TestOnWindowsTheForwarderWinsTheLookup:
    @pytest.fixture
    def win_host(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
        home = tmp_path / "home"
        crew_home = tmp_path / "crew"
        crew_home.mkdir()
        stale = home / ".local" / "bin" / "kirocrew.exe"
        stale.parent.mkdir(parents=True)
        stale.write_bytes(b"")
        inherited = tmp_path / "inherited"
        inherited.mkdir()
        (inherited / "kirocrew.exe").write_bytes(b"")
        this_install = tmp_path / "install" / "Scripts" / "kirocrew.cmd"
        this_install.parent.mkdir(parents=True)
        this_install.write_bytes(b"@echo off\r\necho [%~1] [%~2]\r\nexit /b 7\r\n")
        monkeypatch.setenv("USERPROFILE", str(home))
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setattr(own_mod, "peek_data_home", lambda: crew_home)
        monkeypatch.setattr("kiro_crew.config.paths.data_home", lambda: crew_home)
        monkeypatch.setattr(agent_mod, "_resolve_kirocrew_bin", lambda: str(this_install))
        return {
            "crew_home": crew_home,
            "inherited": inherited,
            "this_install": this_install,
            "tmp": tmp_path,
        }

    def test_an_earlier_kirocrew_exe_loses_to_this_install(self, win_host) -> None:
        assert agent_mod.refresh_own_kirocrew_link() is not None

        found = shutil.which("kirocrew", path=augmented_path(str(win_host["inherited"])))

        forwarder = win_host["crew_home"] / OWN_KIROCREW_DIR / "kirocrew.cmd"
        assert found is not None
        assert os.path.normcase(found) == os.path.normcase(str(forwarder))

    def test_the_forwarder_passes_arguments_and_the_exit_code(self, win_host) -> None:
        from installer_test_helpers import run_bounded

        forwarder = agent_mod.refresh_own_kirocrew_link()
        assert forwarder is not None

        result = run_bounded([forwarder, "a b", "c"], dict(os.environ), cwd=str(win_host["tmp"]))

        assert result.returncode == 7
        assert result.stdout.strip() == "[a b] [c]"

    def test_python_resolves_exactly_as_without_the_forwarder(self, win_host, monkeypatch) -> None:
        agent_mod.refresh_own_kirocrew_link()
        base = str(win_host["inherited"])
        with_forwarder = shutil.which("python", path=augmented_path(base))
        monkeypatch.setattr(env_mod, "_own_kirocrew_dirs", lambda: [])

        assert shutil.which("python", path=augmented_path(base)) == with_forwarder
