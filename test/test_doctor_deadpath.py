"""Tests for the doctor dead-path check (kiro_crew.doctor_deadpath).

Covers the four scenarios the check must get right, on fabricated spec dirs
under ``tmp_path`` (never the real agents dir):

* a MANAGED spec with a dead path is repaired via the rebuild path and
  re-verified;
* a FOREIGN spec with a dead path is report-only and never rewritten;
* a colon-joined PATH-like env value is NOT treated as a single path
  (no false positive);
* malformed / unreadable spec JSON is tolerated (fail-open per file), never
  crashing the whole check.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from conftest import host_abs
from kiro_crew import doctor_deadpath as dp
from kiro_crew.agent_files import AGENT_FILENAME, WORKER_AGENT_FILENAME


@pytest.fixture
def agents_dir(monkeypatch, tmp_path: Path) -> Path:
    """Point the check at a fabricated agents dir under tmp_path."""
    d = tmp_path / "agents"
    d.mkdir()
    monkeypatch.setattr(dp, "KIRO_AGENTS_DIR", d)
    return d


def _write_spec(agents_dir: Path, name: str, servers: dict) -> Path:
    path = agents_dir / name
    path.write_text(json.dumps({"name": name[:-5], "mcpServers": servers}), encoding="utf-8")
    return path


# ── the absolute-single-path heuristic ────────────────────────────────────────


class TestLooksLikeSinglePath:
    def test_absolute_path_is_one(self) -> None:
        # Spelled for the host (see conftest.host_abs): the shape test is
        # ``os.path.isabs``, which from Python 3.13 rejects a bare ``/opt/...``
        # on Windows (no drive).
        assert dp._looks_like_single_absolute_path(host_abs("opt", "tool", "bin", "x")) is True

    def test_relative_is_not(self) -> None:
        assert dp._looks_like_single_absolute_path("tool/bin/x") is False

    def test_bare_token_is_not(self) -> None:
        assert dp._looks_like_single_absolute_path("kirocrew") is False

    def test_posix_path_list_is_not_a_single_path(self) -> None:
        # The explicit false-positive to avoid: a colon-joined PATH.
        assert dp._looks_like_single_absolute_path("/usr/local/bin:/usr/bin:/bin") is False

    def test_windows_path_list_is_not_a_single_path(self) -> None:
        assert dp._looks_like_single_absolute_path(r"C:\a;C:\b") is False

    def test_comma_joined_path_list_is_not_a_single_path(self) -> None:
        # The separator multi-value CLI flags conventionally take. Every
        # component here is absent, but the value is a LIST — stat-ing it whole
        # would report a dead path no matter how healthy the components are.
        assert dp._looks_like_single_absolute_path("/opt/a,/opt/b,/opt/c") is False

    def test_comma_joined_list_of_live_dirs_is_not_flagged(self, tmp_path: Path) -> None:
        # The regression this guards: a list whose every component EXISTS still
        # cannot pass a whole-string stat, so without the comma screen it is
        # reported dead permanently and no edit to the value can clear it.
        a = tmp_path / "a"
        b = tmp_path / "b"
        a.mkdir()
        b.mkdir()
        joined = "{},{}".format(a, b)
        assert a.exists() and b.exists()
        assert dp._path_is_dead(joined) is True  # the whole string never stats
        assert dp._looks_like_single_absolute_path(joined) is False

    def test_windows_drive_path_not_mistaken_for_posix_list(self) -> None:
        # The colon-list rejection is scoped to the POSIX list-separator shape
        # (a colon flanked by ``/``). A lone drive-letter colon has no adjacent
        # ``/`` so the colon scan must not reject it. (On a POSIX runner the
        # value is not ``os.path.isabs`` and so returns False at the abs guard;
        # this asserts the colon scan itself does not add a rejection.)
        assert dp._colon_scan_rejects(r"C:\Users\me\tool.exe") is False
        assert dp._colon_scan_rejects("/usr/bin:/bin") is True

    def test_forward_slash_drive_path_not_mistaken_for_posix_list(self) -> None:
        # ``C:/Users/x`` carries a ``/`` right after the drive colon, which the
        # flanked-colon shape would otherwise read as a list separator. The
        # drive-letter exemption (colon at index 1 after a letter, followed by
        # a separator) keeps it a single path; every other flanked colon still
        # rejects.
        assert dp._colon_scan_rejects("C:/Users/me/tool.exe") is False
        assert dp._colon_scan_rejects("/opt/a:/opt/b") is True

    def test_credential_shaped_env_key_value_is_redacted(self, agents_dir: Path) -> None:
        # A secret VALUE can pass the single-absolute-path shape test (a
        # slash-prefixed token), and doctor output routinely gets pasted into
        # bug reports -- so an env entry under a credential-shaped KEY must
        # never surface its value. The locator (env[KEY]) still names the
        # entry, so the report stays actionable. The value has to pass the
        # single-absolute-path shape test to be examined at all, so it is spelled
        # absolutely for the host rather than as a bare slash-prefixed token.
        secret = host_abs("s3cr3t-b64-blob-that-does-not-exist")
        _write_spec(
            agents_dir,
            "foreign.json",
            {"srv": {"command": str(agents_dir / "gone"), "env": {"API_TOKEN": secret}}},
        )

        report = dp.check_dead_paths(repair=lambda: None)

        result = next(r for r in report.results if r.spec == "foreign.json")
        env_hits = [d for d in result.dead if d.where == "env[API_TOKEN]"]
        assert env_hits, "credential-keyed dead entry must still be reported"
        assert secret not in env_hits[0].path
        assert env_hits[0].path == dp._REDACTED_VALUE
        # A non-credential key keeps its real value (actionability).
        plain_hits = [d for d in result.dead if d.where == "command"]
        assert plain_hits and str(agents_dir / "gone") == plain_hits[0].path

    def test_empty_is_not(self) -> None:
        assert dp._looks_like_single_absolute_path("") is False


# ── managed-repair ─────────────────────────────────────────────────────────────


class TestDefaultRepairDirGuard:
    """The DEFAULT repair (rebuild_agent_config) writes wherever the AMBIENT
    environment resolves, not the scanned directory. When a caller redirects
    the scan but keeps the default repair, the pass must degrade to
    report-only rather than judge one directory and rewrite another."""

    def test_redirected_scan_with_default_repair_is_report_only(
        self, agents_dir: Path, tmp_path: Path, monkeypatch
    ) -> None:
        calls: list[bool] = []
        monkeypatch.setattr(
            "kiro_crew.agent.rebuild_agent_config", lambda *a, **k: calls.append(True)
        )
        other = tmp_path / "elsewhere"
        other.mkdir()
        _write_spec(other, AGENT_FILENAME, {"srv": {"command": str(other / "gone")}})

        report = dp.check_dead_paths(agents_dir=other)

        assert calls == []  # the ambient rebuild never ran
        assert any(r.managed and r.dead for r in report.results)  # still reported

    def test_ambient_dir_with_default_repair_still_repairs(
        self, agents_dir: Path, monkeypatch
    ) -> None:
        calls: list[bool] = []
        monkeypatch.setattr(
            "kiro_crew.agent.rebuild_agent_config", lambda *a, **k: calls.append(True)
        )
        _write_spec(agents_dir, AGENT_FILENAME, {"srv": {"command": str(agents_dir / "gone")}})

        dp.check_dead_paths(agents_dir=agents_dir)

        assert calls == [True]  # same directory: the default repair runs


class TestManagedRepair:
    def test_managed_spec_dead_path_is_repaired_and_reverified(self, agents_dir: Path) -> None:
        dead = str(agents_dir / "gone" / "python")  # does not exist
        live = str(agents_dir)  # exists
        spec = _write_spec(
            agents_dir, AGENT_FILENAME, {"kirocrew-core": {"command": dead, "args": []}}
        )

        def fake_repair() -> None:
            # Simulate rebuild rewriting the managed spec to a live command.
            spec.write_text(
                json.dumps({"mcpServers": {"kirocrew-core": {"command": live}}}),
                encoding="utf-8",
            )

        report = dp.check_dead_paths(repair=fake_repair)

        managed = report.managed_dead
        # After a clean repair the spec does not count as dead...
        assert managed == [] or all(r.repaired for r in managed)
        result = next(r for r in report.results if r.spec == AGENT_FILENAME)
        assert result.managed is True
        assert result.repaired is True
        assert report.has_findings is False

    def test_managed_spec_repair_that_does_not_take_is_a_finding(self, agents_dir: Path) -> None:
        dead = str(agents_dir / "gone" / "python")
        _write_spec(agents_dir, AGENT_FILENAME, {"kirocrew-core": {"command": dead}})

        def noop_repair() -> None:
            pass  # repair fails to clear the dead path

        report = dp.check_dead_paths(repair=noop_repair)

        result = next(r for r in report.results if r.spec == AGENT_FILENAME)
        assert result.repaired is False
        assert report.repair_failed == [result]
        assert report.has_findings is True

    def test_repair_is_only_invoked_when_a_managed_spec_is_dead(self, agents_dir: Path) -> None:
        live = str(agents_dir)
        _write_spec(agents_dir, AGENT_FILENAME, {"kirocrew-core": {"command": live}})
        calls = {"n": 0}

        def counting_repair() -> None:
            calls["n"] += 1

        dp.check_dead_paths(repair=counting_repair)
        assert calls["n"] == 0


# ── foreign-report-only ──────────────────────────────────────────────────────


class TestForeignReportOnly:
    def test_foreign_spec_dead_path_reported_not_repaired(self, agents_dir: Path) -> None:
        dead = str(agents_dir / "reaped-venv" / "bin" / "server")
        spec = _write_spec(agents_dir, "some-other-tool.json", {"their-server": {"command": dead}})
        before = spec.read_text(encoding="utf-8")

        def boom_repair() -> None:  # must never be called for a foreign-only dir
            raise AssertionError("repair must not run for a foreign spec")

        report = dp.check_dead_paths(repair=boom_repair)

        foreign = report.foreign_dead
        assert len(foreign) == 1
        assert foreign[0].spec == "some-other-tool.json"
        assert foreign[0].dead[0].server == "their-server"
        assert foreign[0].dead[0].path == dead
        # The foreign spec is left byte-for-byte untouched.
        assert spec.read_text(encoding="utf-8") == before
        assert report.has_findings is True


# ── PATH-like value ignored ──────────────────────────────────────────────────


class TestPathListIgnored:
    def test_colon_joined_env_value_is_not_flagged(self, agents_dir: Path) -> None:
        # A PATH env value listing several dirs must not be treated as one path
        # even though each component may be absent.
        _write_spec(
            agents_dir,
            AGENT_FILENAME,
            {
                "kirocrew-core": {
                    "command": str(agents_dir),  # live command
                    "env": {"PATH": "/nonexistent/a:/nonexistent/b:/bin"},
                }
            },
        )

        report = dp.check_dead_paths(repair=lambda: None)

        result = next(r for r in report.results if r.spec == AGENT_FILENAME)
        assert result.dead == []
        assert report.has_findings is False

    def test_comma_joined_arg_value_is_not_flagged(self, agents_dir: Path) -> None:
        # A multi-value CLI flag takes its directories as one comma-joined
        # argument. Each component here is live, so the arg resolves fine; only
        # a whole-string stat would call it dead.
        live_a = agents_dir / "dir-a"
        live_b = agents_dir / "dir-b"
        live_a.mkdir()
        live_b.mkdir()
        _write_spec(
            agents_dir,
            AGENT_FILENAME,
            {
                "kirocrew-core": {
                    "command": str(agents_dir),  # live command
                    "args": ["--search-dirs", "{},{}".format(live_a, live_b)],
                }
            },
        )

        report = dp.check_dead_paths(repair=lambda: None)

        result = next(r for r in report.results if r.spec == AGENT_FILENAME)
        assert result.dead == []
        assert report.has_findings is False

    def test_single_absolute_env_value_that_is_dead_is_flagged(self, agents_dir: Path) -> None:
        dead_home = str(agents_dir / "dead-data-home")
        _write_spec(
            agents_dir,
            "foreign.json",
            {
                "srv": {
                    "command": str(agents_dir),
                    "env": {"KIROCREW_HOME": dead_home},
                }
            },
        )

        report = dp.check_dead_paths(repair=lambda: None)

        foreign = report.foreign_dead
        assert len(foreign) == 1
        assert foreign[0].dead[0].where == "env[KIROCREW_HOME]"
        assert foreign[0].dead[0].path == dead_home


# ── env files the live data home has not written yet ─────────────────────────


class TestNotYetWrittenEnvFile:
    """A server's env can name a file it writes only after its first sign-in.

    Under the live data home that missing file is the install's own state, and
    the rebuild writes the same value back, so flagging it keeps doctor red on a
    healthy install. Its folder may be missing too.
    """

    def _home(self) -> Path:
        from kiro_crew.config.paths import peek_data_home

        home = peek_data_home()
        home.mkdir(parents=True, exist_ok=True)
        return home

    def _flagged(self, agents_dir: Path, env: dict) -> list[str]:
        _write_spec(agents_dir, "foreign.json", {"srv": {"command": str(agents_dir), "env": env}})
        report = dp.check_dead_paths(repair=lambda: None)
        return [d.where for r in report.foreign_dead for d in r.dead]

    def test_env_file_under_live_data_home_is_not_flagged(self, agents_dir: Path) -> None:
        creds = self._home() / "deadpath-not-yet-signed-in" / "credentials.json"
        assert not creds.parent.exists()
        _write_spec(
            agents_dir,
            AGENT_FILENAME,
            {
                "kiro-files": {
                    "command": str(agents_dir),
                    "env": {"KIRO_FILES_CREDENTIALS_FILE": str(creds)},
                }
            },
        )

        report = dp.check_dead_paths(repair=lambda: None)

        result = next(r for r in report.results if r.spec == AGENT_FILENAME)
        assert result.dead == []
        assert report.managed_dead == []

    def test_env_value_under_another_data_home_is_still_flagged(
        self, agents_dir: Path, tmp_path: Path
    ) -> None:
        self._home()
        gone = tmp_path / "old-home" / "kiro-files" / "credentials.json"
        _write_spec(
            agents_dir,
            "foreign.json",
            {"srv": {"command": str(agents_dir), "env": {"CREDS": str(gone)}}},
        )

        report = dp.check_dead_paths(repair=lambda: None)

        assert [d.where for r in report.foreign_dead for d in r.dead] == ["env[CREDS]"]

    def test_env_value_when_data_home_is_missing_is_still_flagged(
        self, agents_dir: Path, monkeypatch
    ) -> None:
        home = self._home()
        missing = home / "gone-home"
        monkeypatch.setattr(dp, "peek_data_home", lambda: missing)
        _write_spec(
            agents_dir,
            "foreign.json",
            {"srv": {"command": str(agents_dir), "env": {"CREDS": str(missing / "c.json")}}},
        )

        report = dp.check_dead_paths(repair=lambda: None)

        assert [d.where for r in report.foreign_dead for d in r.dead] == ["env[CREDS]"]

    def test_command_and_args_under_live_data_home_are_still_flagged(
        self, agents_dir: Path
    ) -> None:
        # A gone app script or launcher under the data home is a real dead path.
        home = self._home()
        script = home / "apps" / "gone" / "server.py"
        launcher = home / "venvs" / "gone" / "bin" / "python"
        _write_spec(
            agents_dir,
            "foreign.json",
            {"srv": {"command": str(launcher), "args": [str(script)]}},
        )

        report = dp.check_dead_paths(repair=lambda: None)

        assert sorted(d.where for r in report.foreign_dead for d in r.dead) == [
            "args[0]",
            "command",
        ]

    def test_gone_folder_under_live_data_home_is_still_flagged(self, agents_dir: Path) -> None:
        # A removed venv or app folder has no file suffix: still a dead path.
        home = self._home()
        (home / "deadpath-venvs").mkdir(exist_ok=True)
        env = {"VIRTUAL_ENV": str(home / "deadpath-venvs" / "removed")}
        assert self._flagged(agents_dir, env) == ["env[VIRTUAL_ENV]"]

    def test_file_in_a_reaped_tree_under_live_data_home_is_still_flagged(
        self, agents_dir: Path
    ) -> None:
        # More than the file and its folder are gone: a reaped checkout.
        home = self._home()
        (home / "deadpath-scratch").mkdir(exist_ok=True)
        gone = home / "deadpath-scratch" / "session" / "repo" / "config.json"
        assert self._flagged(agents_dir, {"CFG": str(gone)}) == ["env[CFG]"]

    def test_value_leaving_the_data_home_through_dotdot_is_still_flagged(
        self, agents_dir: Path
    ) -> None:
        home = self._home()
        escaped = str(home) + os.sep + ".." + os.sep + "deadpath-elsewhere" + os.sep + "c.json"
        assert self._flagged(agents_dir, {"CREDS": escaped}) == ["env[CREDS]"]

    def test_env_file_under_a_symlinked_data_home_is_not_flagged(
        self, agents_dir: Path, tmp_path: Path, monkeypatch
    ) -> None:
        real = tmp_path / "real-home"
        real.mkdir()
        link = tmp_path / "link-home"
        try:
            link.symlink_to(real, target_is_directory=True)
        except (OSError, NotImplementedError):
            pytest.skip("symlinks are not available here")
        monkeypatch.setattr(dp, "peek_data_home", lambda: link)
        creds = real / "kiro-files" / "credentials.json"
        assert self._flagged(agents_dir, {"CREDS": str(creds)}) == []


# ── identifier operands of non-path flags ────────────────────────────────────


class TestIdentifierOperandIgnored:
    """A slash-prefixed identifier is not a path, and only position says so.

    ``--scope /spaces/nsp_x`` names a remote namespace. The operand is absolute,
    single, and absent from every filesystem by design, so it is byte-for-byte the
    shape of a genuinely removed directory. Nothing about the VALUE can separate the
    two; the discriminator is which flag it follows.
    """

    def test_scope_operand_is_not_flagged(self, agents_dir: Path) -> None:
        _write_spec(
            agents_dir,
            "foreign.json",
            {
                "policy-scope-server": {
                    "command": str(agents_dir),  # live command
                    "args": ["mcp", "start", "--scope", "/spaces/ns_abc123"],
                }
            },
        )

        report = dp.check_dead_paths(repair=lambda: None)

        assert report.foreign_dead == []
        assert report.has_findings is False

    def test_identifier_operand_is_never_stat_ed(self, agents_dir: Path, monkeypatch) -> None:
        """The operand must not reach the filesystem probe at all.

        This is the assertion the REPORT cannot make. Deciding the skip after
        ``_path_is_dead`` produces an identical ``foreign_dead`` while still stat-ing
        an opaque remote identifier, so a report-only test passes either way and the
        module docstring's "must not be stat-ed" goes unenforced. Spying on the probe
        is what separates the two orderings.
        """
        probed: list[str] = []
        real = dp._path_is_dead

        def spy(path: str) -> bool:
            probed.append(path)
            return real(path)

        monkeypatch.setattr(dp, "_path_is_dead", spy)
        _write_spec(
            agents_dir,
            "foreign.json",
            {
                "policy-scope-server": {
                    "command": str(agents_dir),
                    "args": ["mcp", "start", "--scope", "/spaces/ns_abc123"],
                }
            },
        )

        report = dp.check_dead_paths(repair=lambda: None)

        assert report.foreign_dead == []
        assert "/spaces/ns_abc123" not in probed, (
            "the identifier operand was stat-ed; the screen must be read BEFORE "
            f"_path_is_dead, not after it. probed={probed}"
        )

    @pytest.mark.parametrize("flag", ["--scope", "--namespace", "--space"])
    def test_every_identifier_flag_operand_is_not_flagged(
        self, agents_dir: Path, flag: str
    ) -> None:
        _write_spec(
            agents_dir,
            "foreign.json",
            {"srv": {"command": str(agents_dir), "args": ["run", flag, "/spaces/nsp_zz"]}},
        )

        report = dp.check_dead_paths(repair=lambda: None)

        assert report.foreign_dead == []

    def test_attached_operand_spelling_is_not_flagged(self, agents_dir: Path) -> None:
        # ``--scope=/spaces/nsp_x`` is not absolute as a whole string, so it never
        # reached the stat anyway. Pinned so the two spellings cannot diverge if the
        # arg walk is ever changed to split on ``=``.
        _write_spec(
            agents_dir,
            "foreign.json",
            {"srv": {"command": str(agents_dir), "args": ["--scope=/spaces/nsp_zz"]}},
        )

        report = dp.check_dead_paths(repair=lambda: None)

        assert report.foreign_dead == []

    def test_dead_path_after_an_ordinary_flag_is_still_flagged(self, agents_dir: Path) -> None:
        # The load-bearing half: skipping identifier operands must not blind the
        # check to a real dead path that merely happens to follow some flag.
        dead = str(agents_dir / "gone")
        _write_spec(
            agents_dir,
            "foreign.json",
            {"srv": {"command": str(agents_dir), "args": ["--config", dead]}},
        )

        report = dp.check_dead_paths(repair=lambda: None)

        foreign = report.foreign_dead
        assert len(foreign) == 1
        assert foreign[0].dead[0].where == "args[1]"
        assert foreign[0].dead[0].path == dead

    def test_dead_path_two_positions_after_an_identifier_flag_is_flagged(
        self, agents_dir: Path
    ) -> None:
        # Only the IMMEDIATELY following arg is the flag's operand. A later path
        # argument is unrelated and must keep being checked.
        dead = str(agents_dir / "gone")
        _write_spec(
            agents_dir,
            "foreign.json",
            {
                "srv": {
                    "command": str(agents_dir),
                    "args": ["--scope", "/spaces/nsp_zz", dead],
                }
            },
        )

        report = dp.check_dead_paths(repair=lambda: None)

        foreign = report.foreign_dead
        assert len(foreign) == 1
        assert [d.path for d in foreign[0].dead] == [dead]

    def test_identifier_flag_as_the_last_arg_does_not_index_past_the_end(
        self, agents_dir: Path
    ) -> None:
        # A trailing flag with no operand must not raise, and the flag itself is
        # relative so it was never a path candidate.
        _write_spec(
            agents_dir,
            "foreign.json",
            {"srv": {"command": str(agents_dir), "args": ["run", "--scope"]}},
        )

        report = dp.check_dead_paths(repair=lambda: None)

        assert report.foreign_dead == []

    def test_absolute_first_arg_is_still_checked(self, agents_dir: Path) -> None:
        # index 0 has no preceding arg; the guard must not swallow it.
        dead = str(agents_dir / "gone")
        _write_spec(
            agents_dir,
            "foreign.json",
            {"srv": {"command": str(agents_dir), "args": [dead]}},
        )

        report = dp.check_dead_paths(repair=lambda: None)

        assert [d.path for d in report.foreign_dead[0].dead] == [dead]

    def test_non_string_preceding_arg_does_not_crash_the_walk(self, agents_dir: Path) -> None:
        # Spec JSON is foreign input: a non-string arg is possible and must not
        # make the positional lookup explode.
        dead = str(agents_dir / "gone")
        _write_spec(
            agents_dir,
            "foreign.json",
            {"srv": {"command": str(agents_dir), "args": [7, dead]}},
        )

        report = dp.check_dead_paths(repair=lambda: None)

        assert [d.path for d in report.foreign_dead[0].dead] == [dead]


# ── WSL launcher args ignored ────────────────────────────────────────────────


class TestWslLauncherArgsIgnored:
    """``wsl.exe -d <distro> -- /home/...`` names paths inside the Linux distro.

    They are absent from the Windows filesystem by design, so a host stat would report
    every server launched this way as dead.
    """

    @pytest.mark.parametrize("command", ["wsl.EXE", "wsl", r"C:\Windows\System32\wsl.exe"])
    def test_wsl_launcher_args_are_never_stat_ed(
        self, agents_dir: Path, monkeypatch, command: str
    ) -> None:
        # Absolute on this host and absent, so any other command would report it.
        inside_distro = str(agents_dir / "tools" / "bin" / "notes-mcp")
        probed: list[str] = []
        real = dp._path_is_dead

        def spy(path: str) -> bool:
            probed.append(path)
            return real(path)

        monkeypatch.setattr(dp, "_path_is_dead", spy)
        _write_spec(
            agents_dir,
            "foreign.json",
            {"notes-mcp": {"command": command, "args": ["-d", "Ubuntu", "--", inside_distro]}},
        )

        report = dp.check_dead_paths(repair=lambda: None)

        assert inside_distro not in probed
        # The absolute spelling's own command is a host path and may be checked.
        assert [d.where for r in report.foreign_dead for d in r.dead if d.where != "command"] == []

    @pytest.mark.parametrize("command", ["node", "wslg.exe"])
    def test_same_args_under_another_command_are_still_flagged(
        self, agents_dir: Path, command: str
    ) -> None:
        dead = str(agents_dir / "tools" / "bin" / "notes-mcp")
        _write_spec(
            agents_dir,
            "foreign.json",
            {"srv": {"command": command, "args": ["-d", "Ubuntu", "--", dead]}},
        )

        report = dp.check_dead_paths(repair=lambda: None)

        assert [(d.where, d.path) for d in report.foreign_dead[0].dead] == [("args[3]", dead)]

    def test_dead_launcher_and_env_value_are_still_flagged(self, agents_dir: Path) -> None:
        launcher = str(agents_dir / "System32" / "wsl.exe")
        dead_env = str(agents_dir / "gone-config")
        _write_spec(
            agents_dir,
            "foreign.json",
            {
                "srv": {
                    "command": launcher,
                    "args": ["-d", "Ubuntu", "--", str(agents_dir / "inside-distro")],
                    "env": {"MCP_CONFIG": dead_env},
                }
            },
        )

        report = dp.check_dead_paths(repair=lambda: None)

        assert {(d.where, d.path) for d in report.foreign_dead[0].dead} == {
            ("command", launcher),
            ("env[MCP_CONFIG]", dead_env),
        }


# ── malformed JSON tolerated ─────────────────────────────────────────────────


class TestMalformedTolerated:
    def test_malformed_json_is_reported_not_fatal(self, agents_dir: Path) -> None:
        (agents_dir / "broken.json").write_text("{ not json", encoding="utf-8")
        # A healthy foreign spec alongside proves the walk continues past the
        # broken one.
        _write_spec(agents_dir, "ok.json", {"srv": {"command": str(agents_dir)}})

        report = dp.check_dead_paths(repair=lambda: None)

        unreadable = report.unreadable
        assert [r.spec for r in unreadable] == ["broken.json"]
        assert unreadable[0].unreadable and "malformed JSON" in unreadable[0].unreadable
        assert report.has_findings is True
        # The healthy spec was still walked.
        assert any(r.spec == "ok.json" for r in report.results)

    def test_non_object_json_is_reported(self, agents_dir: Path) -> None:
        (agents_dir / "list.json").write_text("[1, 2, 3]", encoding="utf-8")

        report = dp.check_dead_paths(repair=lambda: None)

        result = next(r for r in report.results if r.spec == "list.json")
        assert result.unreadable == "top-level JSON is not an object"

    def test_non_utf8_spec_is_reported_not_fatal(self, agents_dir: Path) -> None:
        # A binary / non-UTF-8 file decodes with a UnicodeDecodeError (NOT an
        # OSError); it must be a per-file unreadable result, and the walk must
        # continue to the healthy spec beside it.
        (agents_dir / "binary.json").write_bytes(b"\xff\xfe\x00\x01 not utf-8")
        _write_spec(agents_dir, "ok.json", {"srv": {"command": str(agents_dir)}})

        report = dp.check_dead_paths(repair=lambda: None)

        result = next(r for r in report.results if r.spec == "binary.json")
        assert result.unreadable and "UTF-8" in result.unreadable
        assert any(r.spec == "ok.json" for r in report.results)

    def test_missing_agents_dir_returns_empty(self, monkeypatch, tmp_path: Path) -> None:
        monkeypatch.setattr(dp, "KIRO_AGENTS_DIR", tmp_path / "nope")
        report = dp.check_dead_paths(repair=lambda: None)
        assert report.results == []
        assert report.has_findings is False


# ── doctor renderer wiring ───────────────────────────────────────────────────


class TestDoctorRenderer:
    def test_foreign_dead_path_appends_issue_and_prints(
        self, agents_dir: Path, capsys, monkeypatch
    ) -> None:
        dead = str(agents_dir / "gone" / "server")
        _write_spec(agents_dir, "foreign.json", {"srv": {"command": dead}})
        # Never repair (there are no managed specs anyway).
        monkeypatch.setattr(dp, "_default_repair", lambda: None)

        issues: list[str] = []
        dp.doctor_dead_paths(issues)

        out = capsys.readouterr().out
        assert "Agent Spec Paths" in out
        assert "foreign.json" in out
        assert dead in out
        assert any("foreign" in i for i in issues)

    def test_clean_dir_prints_ok_and_no_issue(self, agents_dir: Path, capsys) -> None:
        _write_spec(agents_dir, "foreign.json", {"srv": {"command": str(agents_dir)}})
        issues: list[str] = []
        dp.doctor_dead_paths(issues)
        out = capsys.readouterr().out
        assert "all agent spec paths resolve" in out
        assert issues == []

    def test_terminal_escape_bytes_are_neutralized(self, agents_dir: Path, capsys) -> None:
        # A foreign spec is untrusted content: an ESC/OSC sequence in a dead
        # path must not reach the terminal verbatim.
        dead = str(agents_dir / "gone") + "\x1b]0;pwned\x07\x1b[31m"
        _write_spec(agents_dir, "evil.json", {"srv": {"command": dead}})

        issues: list[str] = []
        dp.doctor_dead_paths(issues)

        out = capsys.readouterr().out
        assert "\x1b" not in out  # no raw ESC reaches the terminal
        assert "\x07" not in out  # no raw BEL either
        assert "\\x1b" in out  # rendered as a visible, inert token
        assert any("evil.json" in i for i in issues)

    def test_newline_in_server_field_is_rendered_visibly(self, agents_dir: Path, capsys) -> None:
        dead = str(agents_dir / "gone")
        _write_spec(agents_dir, "evil.json", {"srv\nforged": {"command": dead}})

        issues: list[str] = []
        dp.doctor_dead_paths(issues)

        out = capsys.readouterr().out
        assert "srv\\x0aforged.command" in out
        assert "srv\nforged.command" not in out
        assert any("evil.json" in issue for issue in issues)

    @pytest.mark.skipif(
        sys.platform == "win32",
        reason="NTFS refuses control bytes in filenames at creation (EINVAL), "
        "so the hostile-FILENAME shape this pins is POSIX-only; the sanitizer "
        "itself is platform-neutral and covered by the tests above.",
    )
    def test_issue_entries_are_sanitized_too(self, agents_dir: Path, capsys) -> None:
        # The FILENAME itself can carry control bytes, and every issues entry
        # is later joined into doctor's final "Fix these issues" summary line,
        # which prints -- so the issues channel must be as inert as the direct
        # prints. Covers all three append sites: foreign-dead, unreadable, and
        # managed-not-cleared.
        evil_name = "ev\x1bil.json"
        _write_spec(agents_dir, evil_name, {"srv": {"command": str(agents_dir / "gone")}})
        (agents_dir / "bro\x07ken.json").write_text("{not json", encoding="utf-8")

        issues: list[str] = []
        dp.doctor_dead_paths(issues)
        capsys.readouterr()

        assert issues, "expected findings"
        joined = " | ".join(issues)
        assert "\x1b" not in joined and "\x07" not in joined
        assert "\\x1b" in joined  # visible token survives for diagnosability

    def test_sanitizer_keeps_ordinary_text(self) -> None:
        assert dp._sanitize_for_terminal("/opt/tool/bin/x") == "/opt/tool/bin/x"
        assert dp._sanitize_for_terminal("a\tb") == "a\tb"  # tab is kept
        assert dp._sanitize_for_terminal("a\nb\rc") == "a\\x0ab\\x0dc"
        assert dp._sanitize_for_terminal("x\x1by") == "x\\x1by"


class TestUserFileSource:
    """A dead path the user's own MCP file sets is named against that file.

    The rebuild copies a user file's ``args``/``env`` as written, so such a path
    survives every rebuild. Doctor must say which file to edit and how, not
    that the rebuild failed.
    """

    @pytest.fixture
    def user_files(self, agents_dir: Path, tmp_path: Path, monkeypatch) -> tuple[Path, Path]:
        from kiro_crew import agent as agent_mod

        # The default repair is the real rebuild; it writes back what the user
        # files say, which for these tests is the spec as written.
        monkeypatch.setattr("kiro_crew.agent.rebuild_agent_config", lambda *a, **k: None)
        kiro_global = tmp_path / "settings" / "mcp.json"
        kiro_global.parent.mkdir()
        monkeypatch.setattr(agent_mod, "_KIRO_MCP_JSON", kiro_global)
        return agent_mod._user_dir() / "mcp.json", kiro_global

    @staticmethod
    def _write_servers(path: Path, servers: dict) -> None:
        path.write_text(json.dumps({"mcpServers": servers}), encoding="utf-8")

    def test_each_dead_path_is_named_once_under_the_file_that_sets_it(
        self, agents_dir: Path, user_files: tuple[Path, Path], capsys
    ) -> None:
        store, kiro_global = user_files
        notes_dead = str(agents_dir / "rotated" / "notes_server.py")
        draw_dead = str(agents_dir / "rotated" / "draw-data")
        notes = {"command": "python3", "args": [notes_dead]}
        draw = {"command": "python3", "env": {"DRAW_DATA_DIR": draw_dead}}
        self._write_servers(kiro_global, {"notes-tool": notes})
        self._write_servers(store, {"draw-tool": draw})
        for name in (AGENT_FILENAME, WORKER_AGENT_FILENAME):
            _write_spec(agents_dir, name, {"notes-tool": notes, "draw-tool": draw})

        issues: list[str] = []
        dp.doctor_dead_paths(issues)

        out = capsys.readouterr().out
        assert "rebuild did not clear" not in out
        global_row = f"{dp._home_relative(kiro_global)}: ❌ sets a path that no longer exists"
        store_row = f"{dp._home_relative(store)}: ❌ sets a path that no longer exists"
        assert global_row in out and store_row in out
        # One row per path, under its own file, although both specs carry it.
        assert out.count(notes_dead) == 1 and out.count(draw_dead) == 1
        assert out.index(global_row) < out.index(notes_dead)
        assert out.index(store_row) < out.index(draw_dead)
        assert "notes-tool.args[0]" in out and "draw-tool.env[DRAW_DATA_DIR]" in out
        assert "then run `kirocrew setup --agent-only`." in out
        assert "`kirocrew setup --agent-only --clean`" in out
        assert sorted(issues) == sorted(
            f"missing MCP server path in {dp._home_relative(p)}" for p in (store, kiro_global)
        )

    def test_the_store_wins_when_both_files_set_the_same_path(
        self, agents_dir: Path, user_files: tuple[Path, Path]
    ) -> None:
        store, kiro_global = user_files
        dead = str(agents_dir / "rotated" / "server.py")
        entry = {"command": "python3", "args": [dead]}
        self._write_servers(kiro_global, {"srv": entry})
        self._write_servers(store, {"srv": entry})
        _write_spec(agents_dir, AGENT_FILENAME, {"srv": entry})

        report = dp.check_dead_paths()

        assert [d.source for r in report.repair_failed for d in r.dead] == [store]

    def test_home_reference_in_the_file_matches_the_expanded_spec_value(
        self, agents_dir: Path, user_files: tuple[Path, Path], tmp_path: Path, monkeypatch
    ) -> None:
        _, kiro_global = user_files
        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setenv("HOME", str(home))
        self._write_servers(kiro_global, {"srv": {"command": "x", "args": ["${HOME}/gone.py"]}})
        _write_spec(
            agents_dir, AGENT_FILENAME, {"srv": {"command": "x", "args": [f"{home}/gone.py"]}}
        )

        report = dp.check_dead_paths()

        assert [d.source for r in report.repair_failed for d in r.dead] == [kiro_global]

    def test_slash_named_server_is_matched_by_the_alias_the_spec_uses(
        self, agents_dir: Path, user_files: tuple[Path, Path]
    ) -> None:
        store, _ = user_files
        dead = str(agents_dir / "rotated" / "server.js")
        self._write_servers(store, {"npm:@acme/notes": {"command": "node", "args": [dead]}})
        _write_spec(agents_dir, AGENT_FILENAME, {"acme-notes": {"command": "node", "args": [dead]}})

        report = dp.check_dead_paths()

        assert [d.source for r in report.repair_failed for d in r.dead] == [store]

    def test_a_path_no_user_file_sets_keeps_the_rebuild_row(
        self, agents_dir: Path, user_files: tuple[Path, Path], capsys
    ) -> None:
        store, _ = user_files
        stale = str(agents_dir / "rotated" / "old.py")
        # The file already holds a corrected value; the spec still holds the
        # dead one, so the file is not where this path comes from.
        self._write_servers(store, {"srv": {"command": "python3", "args": [str(agents_dir)]}})
        _write_spec(agents_dir, AGENT_FILENAME, {"srv": {"command": "python3", "args": [stale]}})

        issues: list[str] = []
        dp.doctor_dead_paths(issues)

        out = capsys.readouterr().out
        assert f"{AGENT_FILENAME}: ❌ managed spec has dead paths the rebuild did not clear" in out
        assert stale in out
        assert dp._home_relative(store) not in out
        assert issues == [f"agent spec dead paths: {AGENT_FILENAME}"]


class TestExplicitAgentsDir:
    """The scan and repair must operate on the caller's resolved dir.

    Regression guard: doctor has its OWN agent-dir override, so if the check
    re-resolved the live home instead of honoring the dir doctor passes, a dead
    managed path could trigger a rebuild against specs doctor never meant to
    touch.
    """

    def test_check_scans_the_passed_dir_not_the_module_default(
        self, monkeypatch, tmp_path: Path
    ) -> None:
        # Module default points at an EMPTY dir; the explicit arg points at the
        # dir that actually holds a dead-path spec.
        empty = tmp_path / "module-default"
        empty.mkdir()
        monkeypatch.setattr(dp, "KIRO_AGENTS_DIR", empty)
        target = tmp_path / "doctor-dir"
        target.mkdir()
        dead = str(target / "gone" / "server")
        (target / "foreign.json").write_text(
            json.dumps({"mcpServers": {"srv": {"command": dead}}}), encoding="utf-8"
        )

        # Passing the module default would find nothing; the explicit dir finds
        # the dead path.
        assert dp.check_dead_paths(agents_dir=empty, repair=lambda: None).results == []
        report = dp.check_dead_paths(agents_dir=target, repair=lambda: None)
        assert [r.spec for r in report.foreign_dead] == ["foreign.json"]

    def test_doctor_forwards_agents_dir(self, monkeypatch, tmp_path: Path, capsys) -> None:
        # If doctor_dead_paths ignored its agents_dir and used the module
        # default (empty), it would report "no agent specs"; forwarding the arg
        # makes it see the dead path in the passed dir.
        empty = tmp_path / "module-default"
        empty.mkdir()
        monkeypatch.setattr(dp, "KIRO_AGENTS_DIR", empty)
        target = tmp_path / "doctor-dir"
        target.mkdir()
        dead = str(target / "gone" / "server")
        (target / "foreign.json").write_text(
            json.dumps({"mcpServers": {"srv": {"command": dead}}}), encoding="utf-8"
        )

        issues: list[str] = []
        dp.doctor_dead_paths(issues, agents_dir=target)

        out = capsys.readouterr().out
        assert "foreign.json" in out
        assert dead in out
        assert any("foreign" in i for i in issues)


# ── derived read-only side-chat specs ───────────────────────────────────────


def _write_derived(agents_dir: Path, base: str, servers: dict, *, marker: bool = True) -> Path:
    """``<base>--readonly.json`` as ``side_readonly_spec`` writes it, or a look-alike."""
    from kiro_crew.dashboard.side_readonly_spec import OWNER_MARKER, readonly_agent_name

    name = readonly_agent_name(base)
    description = (
        f"{OWNER_MARKER} of {base!r}; generated on every side turn, do not edit."
        if marker
        else "my own read-only helper"
    )
    path = agents_dir / f"{name}.json"
    path.write_text(
        json.dumps({"name": name, "description": description, "mcpServers": servers}),
        encoding="utf-8",
    )
    return path


class TestDerivedReadonlySpec:
    """A spec the side chat derived is Kiro Crew's, told by its owner marker.

    Publication rewrites it only on a side turn, so after an update whose
    install path moved it keeps the old install's commands until someone opens
    a side chat. Doctor removes it (the next side turn writes it again) rather
    than calling it another tool's spec; a look-alike without the marker is
    still foreign and never touched, and a dead path the base itself carries
    is the base's finding, not staleness.
    """

    @pytest.fixture(autouse=True)
    def _derived_registry(self, _floor_monkeypatch, agents_dir: Path) -> None:
        """The publisher resolves the base through its own registry hook; aim it at the fixture dir."""
        from kiro_crew import agent as agent_mod
        from kiro_crew.dashboard import side_readonly_spec as srs

        _floor_monkeypatch.setattr(agent_mod, "KIRO_AGENTS_DIR", agents_dir)
        _floor_monkeypatch.setattr(srs, "_refresh_materialized_snapshot", lambda: None)

    def test_marked_spec_with_dead_paths_is_removed_not_reported_foreign(
        self, agents_dir: Path
    ) -> None:
        dead = str(agents_dir / "previous-install" / "bin" / "kirocrew")
        _write_spec(agents_dir, AGENT_FILENAME, {"kirocrew-core": {"command": str(agents_dir)}})
        derived = _write_derived(agents_dir, "kirocrew", {"kirocrew-core": {"command": dead}})

        def rebuild() -> None:  # the base is healthy, so the rebuild never runs
            raise AssertionError("rebuild must not run for a stale derived spec")

        report = dp.check_dead_paths(repair=rebuild)

        result = next(r for r in report.results if r.spec == derived.name)
        assert result.derived is True
        assert result.managed is False
        assert result.outcome == "removed"
        assert not derived.exists()
        assert report.foreign_dead == []
        assert report.derived_dead == [result]
        assert report.has_findings is False

    def test_a_look_alike_without_the_marker_stays_foreign_and_untouched(
        self, agents_dir: Path
    ) -> None:
        dead = str(agents_dir / "gone" / "server")
        mine = _write_derived(agents_dir, "mine", {"srv": {"command": dead}}, marker=False)
        before = mine.read_bytes()

        report = dp.check_dead_paths(repair=lambda: None)

        result = next(r for r in report.results if r.spec == mine.name)
        assert result.derived is False
        assert report.foreign_dead == [result]
        assert mine.read_bytes() == before
        assert report.has_findings is True

    def test_marked_spec_whose_paths_resolve_is_left_alone(self, agents_dir: Path) -> None:
        derived = _write_derived(
            agents_dir, "kirocrew", {"kirocrew-core": {"command": str(agents_dir)}}
        )
        before = derived.read_bytes()

        report = dp.check_dead_paths(repair=lambda: None)

        result = next(r for r in report.results if r.spec == derived.name)
        assert result.derived is True
        assert result.dead == []
        assert result.outcome is None
        assert derived.read_bytes() == before

    def test_report_only_pass_keeps_the_stale_spec(self, agents_dir: Path) -> None:
        dead = str(agents_dir / "previous-install" / "bin" / "kirocrew")
        derived = _write_derived(agents_dir, "kirocrew", {"kirocrew-core": {"command": dead}})

        report = dp.check_dead_paths(repair=dp._report_only, remove_derived=False)

        result = next(r for r in report.results if r.spec == derived.name)
        assert result.derived is True
        assert result.dead[0].path == dead
        assert result.outcome is None
        assert derived.exists()

    def test_a_dead_path_the_base_carries_too_is_the_bases_finding(self, agents_dir: Path) -> None:
        """The next side turn would derive the same path back, so the copy is not stale."""
        dead = str(agents_dir / "rotated" / "notes_server.py")
        servers = {"notes-tool": {"command": str(agents_dir), "args": [dead]}}
        _write_spec(agents_dir, AGENT_FILENAME, servers)
        derived = _write_derived(agents_dir, "kirocrew", servers)

        report = dp.check_dead_paths(repair=lambda: None)  # the rebuild writes it back

        result = next(r for r in report.results if r.spec == derived.name)
        assert result.outcome == "kept"
        assert derived.exists()
        base = next(r for r in report.results if r.spec == AGENT_FILENAME)
        assert base.repaired is False
        assert report.repair_failed == [base]

    def test_derived_copy_is_judged_after_the_base_is_rebuilt(self, agents_dir: Path) -> None:
        """A path the rebuild just cleared from the base is stale in the derived copy."""
        dead = str(agents_dir / "previous-install" / "bin" / "kirocrew")
        base = _write_spec(agents_dir, AGENT_FILENAME, {"kirocrew-core": {"command": dead}})
        derived = _write_derived(agents_dir, "kirocrew", {"kirocrew-core": {"command": dead}})

        def rebuild() -> None:
            base.write_text(
                json.dumps({"mcpServers": {"kirocrew-core": {"command": str(agents_dir)}}}),
                encoding="utf-8",
            )

        report = dp.check_dead_paths(repair=rebuild)

        assert next(r for r in report.results if r.spec == AGENT_FILENAME).repaired is True
        assert next(r for r in report.results if r.spec == derived.name).outcome == "removed"
        assert not derived.exists()
        assert report.has_findings is False

    def test_doctor_prints_the_removal_and_raises_no_issue(
        self, agents_dir: Path, capsys, monkeypatch
    ) -> None:
        dead = str(agents_dir / "previous-install" / "bin" / "kirocrew")
        _write_spec(agents_dir, AGENT_FILENAME, {"kirocrew-core": {"command": str(agents_dir)}})
        derived = _write_derived(agents_dir, "kirocrew", {"kirocrew-core": {"command": dead}})
        monkeypatch.setattr(dp, "_default_repair", lambda: None)

        issues: list[str] = []
        dp.doctor_dead_paths(issues)

        out = capsys.readouterr().out
        assert f"{derived.name}: ✅" in out
        assert "side chat" in out
        assert "foreign" not in out
        assert issues == []
        assert not derived.exists()

    def test_doctor_reports_a_marked_spec_it_could_not_remove(
        self, agents_dir: Path, capsys, monkeypatch
    ) -> None:
        dead = str(agents_dir / "previous-install" / "bin" / "kirocrew")
        _write_spec(agents_dir, AGENT_FILENAME, {"kirocrew-core": {"command": str(agents_dir)}})
        derived = _write_derived(agents_dir, "kirocrew", {"kirocrew-core": {"command": dead}})
        # The marker is present but the file's declared name is not its stem, so
        # the owner-shape check that guards the unlink refuses it.
        data = json.loads(derived.read_text(encoding="utf-8"))
        data["name"] = "something-else"
        derived.write_text(json.dumps(data), encoding="utf-8")
        monkeypatch.setattr(dp, "_default_repair", lambda: None)

        issues: list[str] = []
        dp.doctor_dead_paths(issues)

        out = capsys.readouterr().out
        assert f"{derived.name}: ❌" in out
        assert dead in out
        assert issues == [f"stale derived agent spec: {derived.name}"]
        assert derived.exists()

    def test_a_project_bases_dead_path_is_reported_on_the_copy(
        self, agents_dir: Path, tmp_path: Path, capsys, monkeypatch
    ) -> None:
        """The base lives in a checkout outside the scan, so nothing else names its dead path."""
        from kiro_crew.dashboard import side_readonly_spec as srs

        project = tmp_path / "proj"
        (project / ".kiro" / "agents").mkdir(parents=True)
        dead = str(tmp_path / "removed" / "bin" / "helper-server")
        base = {"name": "helper", "prompt": "hi", "mcpServers": {"helper": {"command": dead}}}
        (project / ".kiro" / "agents" / "helper.json").write_text(
            json.dumps(base), encoding="utf-8"
        )
        derived = agents_dir / f"{srs.publish_readonly_spec('helper', str(project)).name}.json"
        monkeypatch.setattr(dp, "_default_repair", lambda: None)

        issues: list[str] = []
        dp.doctor_dead_paths(issues)

        out = capsys.readouterr().out
        assert f"{derived.name}: ❌" in out
        assert "project agent" in out
        assert dead in out
        assert issues == [f"stale derived agent spec: {derived.name}"]
        assert derived.exists()

    def test_a_copy_rewritten_healthy_before_the_removal_is_no_finding(
        self, agents_dir: Path, capsys, monkeypatch
    ) -> None:
        dead = str(agents_dir / "previous-install" / "bin" / "kirocrew")
        _write_spec(agents_dir, AGENT_FILENAME, {"kirocrew-core": {"command": str(agents_dir)}})
        derived = _write_derived(agents_dir, "kirocrew", {"kirocrew-core": {"command": dead}})
        healthy = _write_derived(
            agents_dir, "kirocrew", {"kirocrew-core": {"command": str(agents_dir)}}
        )
        assert healthy == derived
        monkeypatch.setattr(dp, "_default_repair", lambda: None)

        issues: list[str] = []
        dp.doctor_dead_paths(issues)
        assert issues == []
        assert "all agent spec paths resolve" in capsys.readouterr().out

        # Judged stale, then rewritten healthy between the walk and the removal.
        derived.write_text(
            json.dumps(
                {
                    "name": derived.stem,
                    "description": json.loads(derived.read_text(encoding="utf-8"))["description"],
                    "mcpServers": {"kirocrew-core": {"command": dead}},
                }
            ),
            encoding="utf-8",
        )
        real_remove = dp._remove_stale_derived

        def rewrite_then_remove(path: Path) -> str:
            _write_derived(agents_dir, "kirocrew", {"kirocrew-core": {"command": str(agents_dir)}})
            return real_remove(path)

        monkeypatch.setattr(dp, "_remove_stale_derived", rewrite_then_remove)
        issues = []
        dp.doctor_dead_paths(issues)
        out = capsys.readouterr().out
        assert f"{derived.name}: ✅ derived spec rewritten" in out
        assert issues == []
        assert derived.exists()

    def test_a_repaired_managed_row_does_not_vouch_for_a_project_copy(
        self, agents_dir: Path, tmp_path: Path, capsys, monkeypatch
    ) -> None:
        """The managed spec is rebuilt clean; the project copy's base still names the dead path."""
        from kiro_crew.dashboard import side_readonly_spec as srs

        dead = str(agents_dir / "previous-install" / "bin" / "kirocrew")
        managed = _write_spec(agents_dir, AGENT_FILENAME, {"kirocrew-core": {"command": dead}})
        project = tmp_path / "proj"
        (project / ".kiro" / "agents").mkdir(parents=True)
        base = {
            "name": "helper",
            "prompt": "hi",
            "mcpServers": {"kirocrew-core": {"command": dead}},
        }
        (project / ".kiro" / "agents" / "helper.json").write_text(
            json.dumps(base), encoding="utf-8"
        )
        derived = agents_dir / f"{srs.publish_readonly_spec('helper', str(project)).name}.json"

        def rebuild() -> None:
            managed.write_text(
                json.dumps({"mcpServers": {"kirocrew-core": {"command": str(agents_dir)}}}),
                encoding="utf-8",
            )

        monkeypatch.setattr(dp, "_default_repair", rebuild)
        issues: list[str] = []
        dp.doctor_dead_paths(issues)

        out = capsys.readouterr().out
        assert f"{AGENT_FILENAME}: ✅" in out
        assert f"{derived.name}: ❌" in out
        assert issues == [f"stale derived agent spec: {derived.name}"]
