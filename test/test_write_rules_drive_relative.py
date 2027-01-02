r"""A drive-relative Windows write target (``C:x``) is judged as unknown, not as under *cwd*.

Win32 resolves ``C:allowed\x.txt`` against drive C's own current directory, which
need not be the session directory. So the allowlist does not cover it and the
spec deny check answers unknown for it, while relative, absolute, ``\\?\`` alias
and UNC targets keep their verdicts. The Windows reading is simulated on any OS:
the gate modules see ``ntpath`` as ``os.path``, the matchers read the Windows way,
and symlink resolution is the lexical form, so no file is read.
"""

from __future__ import annotations

import functools
import ntpath
import types

import pytest

from kiro_crew import hooks
from kiro_crew.hook_runtime import gate_spec_tiers
from kiro_crew.platform import allowed_paths as ap
from kiro_crew.platform import spec_denied_gate
from kiro_crew.security import paths as security_paths
from kiro_crew.security import paths_resolver

CWD = r"C:\work"


def _lexical_forms(path: str, **_kwargs: object) -> set[str]:
    return {ntpath.normpath(path)}


@pytest.fixture
def windows(monkeypatch: pytest.MonkeyPatch) -> None:
    """The write gates read paths the Windows way, without touching the filesystem."""
    nt_os = types.SimpleNamespace(path=ntpath, name="nt", sep="\\")
    # The gate's tiers run with ``kiro_crew.hooks`` as their globals.
    for module in (hooks, gate_spec_tiers, spec_denied_gate, paths_resolver):
        monkeypatch.setattr(module, "os", nt_os)
    monkeypatch.setattr(paths_resolver, "_ON_WINDOWS", True)
    monkeypatch.setattr(security_paths, "_resolved_forms_bounded", _lexical_forms)
    for name in ("to_glob_path", "is_absolute", "anchor", "matches", "covered", "deny_covered"):
        monkeypatch.setattr(ap, name, functools.partial(getattr(ap, name), windows=True))


def _entry(raw: str) -> str:
    entry = ap.anchor(ap.parse(raw, windows=True), "", "", windows=True)
    assert entry is not None
    return entry


ALLOWED = [_entry(CWD + r"\allowed\**")]
DENIED = [_entry(CWD + r"\secret.txt")]


def _uncovered(target: str) -> str | None:
    return gate_spec_tiers._write_target_uncovered(target, ALLOWED, CWD)


def _denied(target: str) -> bool | None:
    return spec_denied_gate._path_denied(target, DENIED, CWD)


@pytest.mark.parametrize("target", [r"C:allowed\x.txt", r"c:allowed\x.txt", "C:"])
def test_a_drive_relative_target_is_not_covered(windows: None, target: str) -> None:
    assert _uncovered(target) is not None


@pytest.mark.parametrize("target", [r"C:allowed\x.txt", r"C:other.txt", r"D:secret.txt"])
def test_a_drive_relative_target_is_unknown_to_the_deny_check(windows: None, target: str) -> None:
    assert _denied(target) is None


def test_a_drive_relative_target_a_deny_names_under_cwd_stays_denied(windows: None) -> None:
    """When drive C's current directory is *cwd*, ``C:secret.txt`` is the denied file."""
    assert _denied(r"C:secret.txt") is True


@pytest.mark.parametrize(
    "target",
    [
        r"allowed\x.txt",
        r"allowed dir\..\allowed\x.txt",
        CWD + r"\allowed\x.txt",
        "\\\\?\\" + CWD + r"\allowed\x.txt",
    ],
)
def test_relative_absolute_and_alias_targets_stay_covered(windows: None, target: str) -> None:
    assert _uncovered(target) is None


def test_a_relative_target_with_a_space_stays_covered(windows: None) -> None:
    entries = [_entry(CWD + r"\allowed dir\**")]
    assert gate_spec_tiers._write_target_uncovered(r"allowed dir\x.txt", entries, CWD) is None


def test_a_target_outside_the_allowlist_stays_uncovered(windows: None) -> None:
    assert _uncovered(r"C:\elsewhere\x.txt") is not None


@pytest.mark.parametrize(
    "target", [CWD + r"\secret.txt", "secret.txt", "\\\\?\\" + CWD + r"\secret.txt"]
)
def test_a_denied_file_stays_denied(windows: None, target: str) -> None:
    assert _denied(target) is True


def test_an_absolute_file_no_deny_names_stays_clear(windows: None) -> None:
    assert _denied(CWD + r"\other.txt") is False


def test_a_unc_target_keeps_its_verdict(windows: None) -> None:
    target = r"\\host\share\allowed\x.txt"
    assert _uncovered(target) is not None
    assert _denied(target) is False


@pytest.mark.skipif(ap.ON_WINDOWS, reason="a POSIX reading")
def test_posix_paths_keep_their_verdicts(tmp_path) -> None:
    """Off Windows ``C:allowed`` is an ordinary relative name under the session directory."""
    cwd = str(tmp_path)
    entries = [ap.anchor(ap.parse(cwd + "/C:allowed/**"), "", "")]
    assert gate_spec_tiers._write_target_uncovered("C:allowed/x.txt", entries, cwd) is None
    deny = [ap.anchor(ap.parse(cwd + "/C:secret.txt"), "", "")]
    assert spec_denied_gate._path_denied("C:secret.txt", deny, cwd) is True
    assert spec_denied_gate._path_denied("C:other.txt", deny, cwd) is False
