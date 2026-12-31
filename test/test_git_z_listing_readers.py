"""Each reader of a ``git ... -z`` name list reads every name git lists, whole.

``-z`` prints a name verbatim, so a name can hold a newline, a carriage return or a
byte that is not UTF-8. A reader that captures that output in text mode reads it
with universal newlines: a CR, or a CRLF, inside a name becomes an LF, and the name
read matches no file. A reader that strips the output drops a space a name
starts with.

The table below runs each reader against a fake ``git`` that answers with one ``-z``
listing's exact bytes, read the way ``subprocess`` reads a child's output under the
reader's own settings, so it runs on every platform. One real interpreter child, started
once for the module, checks that reading against ``subprocess`` itself. On Windows a
file name holds no control character and git prints UTF-8, so the names there are the
ones NTFS can hold. On POSIX the listing is also checked against what a real git prints
for a repository holding those names.
"""

from __future__ import annotations

import importlib.util
import locale
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from git_maintenance_helpers import git_maintenance_off_entries
from skill_script_helpers import load_skill_script

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS, default_timeout

#: One worker runs the module, so its one interpreter child never starts beside another.
pytestmark = pytest.mark.xdist_group("git_z_listing_readers")

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "src" / "kiro_crew" / "builtin_skills" / "kirocrew-dev" / "kirocrew-prepare-pr"
SCRIPTS = SCRIPTS / "scripts"
DECISIONS = "docs/decisions/"

#: Names as git lists them. The first one starts the listing with a space.
_ANY_OS = (b" lead space.md", DECISIONS.encode() + b"plain.md", b"docs/sub dir/caf\xc3\xa9.md")
_POSIX_ONLY = (
    DECISIONS.encode() + b"new\nline.md",
    DECISIONS.encode() + b"carriage\rreturn.md",
    DECISIONS.encode() + b"crlf\r\nname.md",
    DECISIONS.encode() + b"latin\xe9.md",
)
NAMES = _ANY_OS if sys.platform == "win32" else _ANY_OS + _POSIX_ONLY

#: ``subprocess.run`` as the module found it, before any test replaced it.
_REAL_RUN = subprocess.run


def _listing(argv: list[str]) -> bytes:
    """What git prints for *argv*, one record per name in NAMES."""
    if "status" in argv:
        return b"".join(b"?? " + name + b"\0" for name in NAMES)
    if "ls-tree" in argv:
        return b"".join(b"100644 blob " + b"0" * 40 + b"\t" + name + b"\0" for name in NAMES)
    if "--name-status" in argv:
        return b"".join(b"M\0" + name + b"\0" for name in NAMES)
    return b"".join(name + b"\0" for name in NAMES)


def _as_read(out: bytes, kwargs: dict[str, Any]) -> bytes | str:
    """*out* as ``subprocess`` hands a child's output back under *kwargs*: decoded and
    with universal newlines in text mode, as ``Popen._translate_newlines`` does."""
    text = kwargs.get("text") or kwargs.get("universal_newlines")
    if not (text or kwargs.get("encoding") or kwargs.get("errors")):
        return out
    encoding = kwargs.get("encoding") or ("utf-8" if sys.flags.utf8_mode else locale.getencoding())
    read = out.decode(encoding, kwargs.get("errors") or "strict")
    return read.replace("\r\n", "\n").replace("\r", "\n")


@pytest.fixture
def fake_git(monkeypatch: pytest.MonkeyPatch) -> None:
    """``subprocess.run`` answering a ``-z`` git call with ``_listing``, any other git
    call with nothing, read under the caller's own settings, so text mode translates
    them as it would git's. No child starts."""
    real_run = subprocess.run

    def run(argv: Any, *args: Any, **kwargs: Any) -> subprocess.CompletedProcess:
        words = [str(word) for word in argv]
        if Path(words[0]).stem.lower() != "git":
            return real_run(argv, *args, **kwargs)
        out = _listing(words) if "-z" in words else b""
        piped = kwargs.get("capture_output") or kwargs.get("stdout") == subprocess.PIPE
        return subprocess.CompletedProcess(
            argv, 0, _as_read(out, kwargs) if piped else None, _as_read(b"", kwargs)
        )

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.delenv("GITHUB_EVENT_NAME", raising=False)


def _is_utf8(name: bytes) -> bool:
    try:
        name.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def _names(errors: str) -> list[str]:
    return [name.decode("utf-8", errors) for name in NAMES]


def _script(rel: str) -> ModuleType:
    """The script at *rel*, registered in ``sys.modules`` for the test, because a
    dataclass resolves its own module there."""
    name = "z_listing_" + Path(rel).stem
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        del sys.modules[name]
    return module


def _skill(name: str) -> ModuleType:
    """The prepare-pr script *name*, loaded under the real ``subprocess.run``.

    ``_bounded_run`` keeps the ``subprocess.run`` it was imported under and, on Windows,
    starts ``Popen`` itself unless ``subprocess.run`` has since been replaced. Loaded
    under the fake, it would take the fake for the real one and run a real git."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(subprocess, "run", _REAL_RUN)
        return load_skill_script("z_listing_skill_" + name, SCRIPTS / (name + ".py"))


def _decisions_children(tmp_path: Path) -> list[str]:
    return _script("scripts/check_decisions_history.py")._committable_children(tmp_path)


def _expected_decisions_children() -> list[str]:
    names = _names("surrogateescape")
    return sorted({n[len(DECISIONS) :].split("/", 1)[0] for n in names if n.startswith(DECISIONS)})


def _green_age(tmp_path: Path) -> list[str]:
    mod = _skill("green_age")
    return mod._nul_paths(mod.run(["git", "diff", "--name-only", "-z", "a", "b"])[1])


def _pr_status(tmp_path: Path) -> list[str]:
    out = _skill("pr_status").run(["git", "diff", "--name-only", "-z", "a", "b"])[1]
    return _skill("green_age")._nul_paths(out)


def _diff_signals(tmp_path: Path) -> list[str]:
    mod = _skill("diff_signals")
    listing = mod.parse_git(["git", "diff", "--name-status", "-z", "a...b"])[1]
    return [path for _status, paths in mod.name_status_records(listing) for path in paths]


#: ``(reader, call, expected)``: *call* runs the reader under ``fake_git`` and returns
#: the names it read, in the order it keeps them.
READERS: list[tuple[str, Callable[[Path], Any], Callable[[], Any]]] = [
    (
        "check_decisions_history",
        _decisions_children,
        _expected_decisions_children,
    ),
    (
        "leaf_test_scope",
        lambda _: sorted(_script("scripts/leaf_test_scope.py").changed_with_status("b")),
        lambda: sorted(_names("replace")),
    ),
    (
        "run_scoped_tests",
        lambda _: _script("scripts/run_scoped_tests.py").changed_files("b"),
        lambda: sorted(_names("replace")),
    ),
    (
        "ratchet_scope.changed_paths_at",
        lambda _: _script("scripts/ratchet_scope.py").changed_paths_at("b"),
        lambda: _names("replace"),
    ),
    (
        "ratchet_scope.change_files",
        lambda p: _script("scripts/ratchet_scope.py").change_files("b", cwd=p),
        lambda: [(n, n) for n in _names("replace")] + [(None, n) for n in _names("replace")],
    ),
    (
        "ratchet_scope._git",
        lambda _: sorted(_script("scripts/ratchet_scope.py")._git("diff", "-z")[1].split("\0")),
        lambda: sorted(["", *_names("replace")]),
    ),
    (
        "check_focus_cue",
        lambda _: _script("scripts/check_focus_cue.py").git(["ls-files", "-z"]).split("\0"),
        lambda: [*_names("replace"), ""],
    ),
    ("green_age", _green_age, lambda: _names("replace")),
    ("pr_status", _pr_status, lambda: _names("replace")),
    (
        "regen_shared._git_paths",
        lambda p: _skill("regen_shared")._git_paths(str(p), "diff", "--name-only"),
        lambda: _names("replace"),
    ),
    (
        "regen_shared.untracked_or_modified",
        lambda p: sorted(_skill("regen_shared").untracked_or_modified(str(p))),
        lambda: sorted(_names("replace")),
    ),
    ("diff_signals", _diff_signals, lambda: _names("replace")),
    (
        "check_feature_map",
        lambda _: _script("scripts/check_feature_map.py").name_status("b"),
        lambda: (_names("replace"), [], _names("replace")),
    ),
    (
        "prove",
        lambda p: _skill("prove").changed_paths(p, "a", "b")[0],
        lambda: _names("surrogateescape"),
    ),
    (
        "pre_push_gate",
        lambda p: _skill("pre_push_gate").git_paths(["ls-files", "-z"], top=str(p)),
        lambda: [os.fsdecode(name) for name in NAMES],
    ),
]


@pytest.mark.usefixtures("fake_git")
@pytest.mark.parametrize(("reader", "call", "expected"), READERS, ids=[r[0] for r in READERS])
def test_reader_reads_every_name_of_a_z_listing(
    tmp_path: Path, reader: str, call: Callable[[Path], Any], expected: Callable[[], Any]
) -> None:
    assert call(tmp_path) == expected(), reader


@pytest.mark.skipif(sys.platform == "win32", reason="NTFS holds no control character or raw byte")
def test_the_listing_is_what_git_prints(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """``_listing`` is the bytes a real ``git ls-files -z`` prints for NAMES.

    APFS refuses a name that is not UTF-8, so on macOS that one name is left out.
    """
    if sys.platform == "darwin":
        on_disk = tuple(n for n in NAMES if _is_utf8(n))
        monkeypatch.setattr(sys.modules[__name__], "NAMES", on_disk)
    for name in NAMES:
        path = tmp_path / os.fsdecode(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(git_maintenance_off_entries(env))
    run = {"cwd": tmp_path, "capture_output": True, "check": True, "env": env}
    subprocess.run(["git", "init", "-q"], timeout=FALLBACK_TIMEOUT_SECS, **run)
    subprocess.run(["git", "add", "-A"], timeout=FALLBACK_TIMEOUT_SECS, **run)
    listed = subprocess.run(["git", "ls-files", "-z"], timeout=FALLBACK_TIMEOUT_SECS, **run)
    assert sorted(listed.stdout.split(b"\0")) == sorted(_listing(["ls-files", "-z"]).split(b"\0"))


#: Prints the bytes it is handed as hex, unchanged.
_ECHO = "import sys; sys.stdout.buffer.write(bytes.fromhex(sys.argv[1]))"


def test_the_fake_reads_a_listing_as_subprocess_does() -> None:
    """``_as_read`` gives what a real text-mode ``subprocess.run`` gives for a child that
    prints the listing, CRs and bytes that are not UTF-8 included. This is the one
    interpreter child the module starts."""
    listing = _listing(["ls-files", "-z"])
    settings = {"encoding": "utf-8", "errors": "surrogateescape"}
    child = subprocess.run(
        [sys.executable, "-c", _ECHO, listing.hex()],
        capture_output=True,
        check=True,
        timeout=default_timeout(),
        **settings,
    )
    assert child.stdout == _as_read(listing, settings)
    assert _as_read(listing, {}) == listing
