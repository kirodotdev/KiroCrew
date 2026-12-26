"""The Connections tool-alias ownership record is readable in the sandbox, never writable.

The record names the ``toolAliases`` pairs the next spec rebuild may delete, so a
sandboxed shell that could write it could forge a claim on an alias the user wrote and
have Crew's own rebuild remove it. The file-edit tools were already refused; these
tests pin the kernel half: one READONLY sandbox disposition, and a pre-created ``{}``
so the Linux seal has a name to bind on an install that never wrote the record.
"""

from __future__ import annotations

import os
import sys

import pytest
from test_sandbox_launcher_program import RecordingLibc, launch, refusal

from kiro_crew import sandbox, sandbox_launcher_program, sandbox_plan, security
from kiro_crew.connections import alias_record

_LEAF = "connections-tool-aliases.json"
_MODES = ("standard", "cc", "strict")
_CREW_PREFIXES = (".kiro/crew", ".kirocrew")
_LINUX_ONLY = pytest.mark.skipif(
    not sys.platform.startswith("linux"), reason="the namespace launcher is Linux-only"
)
_POSIX_ONLY = pytest.mark.skipif(sys.platform == "win32", reason="POSIX launcher only")

_MS_BIND = 4096
_MS_REMOUNT = 32
_MS_RDONLY = 1


@pytest.fixture(autouse=True)
def _no_host_ssh_probe(_floor_monkeypatch):
    """A namespace plan asks the host's ``ssh -V``; the answer does not move any seal."""
    _floor_monkeypatch.setattr(sandbox, "_ssh_supports_accept_new", lambda: True)


def _crew_path(prefix: str, leaf: str) -> str:
    return os.path.join(os.path.expanduser("~"), f"{prefix}/{leaf}")


def test_the_leaf_name_is_the_one_the_record_module_writes() -> None:
    # The sandbox spells the leaf as a literal; this keeps the two from drifting.
    assert alias_record._RECORD_FILENAME == _LEAF


def test_the_leaf_is_read_only_not_hidden_and_pre_created() -> None:
    assert _LEAF in sandbox._CREW_READONLY_LEAVES
    assert _LEAF not in sandbox._CREW_HIDDEN_LEAVES
    assert _LEAF not in sandbox._CREW_SANDBOX_VISIBLE_LEAVES
    # Absent, the seal is skipped and a shell could create the record with a forged claim.
    assert _LEAF in sandbox._CREW_PRECREATE_READONLY_FILE_LEAVES


def test_a_foreign_child_may_read_it() -> None:
    # Tool names and a fingerprint, off the read-gate floor: nothing to withhold.
    assert _LEAF in sandbox._CREW_CHILD_READABLE_LEAVES
    assert _LEAF not in sandbox._CREW_CHILD_WITHHELD_LEAVES


@_POSIX_ONLY
@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize("prefix", _CREW_PREFIXES)
def test_linux_seals_it_read_only_and_does_not_mask_it(mode: str, prefix: str) -> None:
    plan = sandbox._spawn_plan(sandbox_plan.BACKEND_NAMESPACE, mode)
    target = _crew_path(prefix, _LEAF)
    assert target in set(plan.readonly), f"the alias record is writable in the {mode} sandbox"
    assert target not in set(plan.sensitive_dirs)


@pytest.mark.parametrize("mode", _MODES)
@pytest.mark.parametrize("prefix", _CREW_PREFIXES)
def test_macos_denies_writes_but_not_reads(mode: str, prefix: str) -> None:
    profile = sandbox._build_seatbelt_profile(mode)
    target = _crew_path(prefix, _LEAF)
    assert f'(deny file-write* (literal "{target}"))' in profile
    assert f'(deny file-read* (subpath "{target}"))' not in profile


@pytest.mark.parametrize("prefix", _CREW_PREFIXES)
def test_the_agent_file_tools_may_read_it_but_not_write_it(prefix: str) -> None:
    target = os.path.join("~", prefix, _LEAF)
    assert security.is_sensitive_write_path(target)
    assert not security.is_sensitive_path(target)


@_LINUX_ONLY
@pytest.mark.parametrize("mode", _MODES)
def test_an_in_sandbox_write_is_refused_by_a_read_only_bind(
    mode: str, tmp_path, monkeypatch
) -> None:
    """Drive the launcher's seal stage: the record is bound over itself, then remounted RO."""
    monkeypatch.setenv("HOME", str(tmp_path))
    record = tmp_path / ".kiro" / "crew" / _LEAF
    record.parent.mkdir(parents=True)
    record.write_text("{}\n", encoding="utf-8")
    plan = sandbox._spawn_plan(sandbox_plan.BACKEND_NAMESPACE, mode)
    assert str(record) in plan.readonly
    libc = RecordingLibc()
    run = launch(tmp_path, sandbox_plan.namespace_payload(plan), libc=libc)

    assert refusal(sandbox_launcher_program.seal_readonly, run) is None
    on_leaf = [c for c in libc.calls if c.target_path == os.path.realpath(record)]
    assert len(on_leaf) == 2, "the alias record was not bound and sealed"
    bind, seal = on_leaf
    assert bind.flags == _MS_BIND
    sealing = _MS_REMOUNT | _MS_BIND | _MS_RDONLY
    assert seal.flags & sealing == sealing


class TestThePrecreatedRecordClaimsNothing:
    """The spawn pre-creates ``{}``; the rebuild must read it as an absent record."""

    def test_the_spawn_creates_an_empty_record_before_sealing(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        sandbox._materialize_sealable_ceilings()
        assert (tmp_path / _LEAF).read_text(encoding="utf-8").strip() == "{}"

    def test_an_existing_record_is_never_overwritten(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setenv("KIROCREW_HOME", str(tmp_path))
        (tmp_path / _LEAF).write_text('{"version": 1}', encoding="utf-8")
        sandbox._materialize_sealable_ceilings()
        assert (tmp_path / _LEAF).read_text(encoding="utf-8") == '{"version": 1}'

    def test_an_empty_record_reads_as_an_absent_one(self, tmp_path, monkeypatch) -> None:
        monkeypatch.setattr(alias_record, "config_dir", lambda: tmp_path)
        fingerprint = alias_record.spec_fingerprint({"@slug/tool": "alias"})
        absent = alias_record.load_claimed(fingerprint)
        (tmp_path / _LEAF).write_text("{}\n", encoding="utf-8")
        assert alias_record.load_claimed(fingerprint) == absent == frozenset()
