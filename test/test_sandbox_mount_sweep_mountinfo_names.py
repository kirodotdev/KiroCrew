"""The pin scan names a bind source exactly as ``os.listdir`` names its folder.

The sweep holds a staged folder back when the pin scan returns the folder's name, so
the scan must turn a mountinfo root field back into that name. The kernel prints a
space, tab, newline or backslash in a mountinfo path as a three-digit octal escape (a
space is ``\\040``), ends a line only at a newline, puts one space between fields, and
prints every other byte of a path as it is, UTF-8 or not. Each case writes the line the
kernel prints for a folder whose name holds one such byte, then checks that the scan
pins the folder and that the sweep keeps it while reclaiming an unbound one beside it.
"""

from __future__ import annotations

import functools
import os
import sys
from pathlib import Path

import pytest

from kiro_crew.sandbox import _cleanup_stale_sandbox_mount_sources

_DEAD_PID = 4_194_305  # above Linux PID_MAX_LIMIT (2**22) -- never a live process
_PREFIX = f"kirocrew_sb_{_DEAD_PID}_"

_LINUX_NAMES_ONLY = pytest.mark.skipif(
    not sys.platform.startswith("linux"),
    reason="only a Linux filesystem keeps a name that is not UTF-8",
)

#: (the folder's name after the prefix, the bytes mountinfo prints for that part).
_NAMES = [
    # The four bytes the kernel escapes in a mountinfo path.
    pytest.param("a b", rb"a\040b", id="space"),
    pytest.param("a\tb", rb"a\011b", id="tab"),
    pytest.param("a\nb", rb"a\012b", id="newline"),
    pytest.param("a\\b", rb"a\134b", id="backslash"),
    # Bytes printed as they are, which a split at every line boundary or at every
    # whitespace character would cut the name at.
    pytest.param("a\rb", b"a\rb", id="carriage-return"),
    pytest.param("a\x0bb", b"a\x0bb", id="vertical-tab"),
    pytest.param("a\x0cb", b"a\x0cb", id="form-feed"),
    pytest.param("a\x85b", "a\x85b".encode(), id="next-line"),
    pytest.param("a\xa0b", "a\xa0b".encode(), id="no-break-space"),
    pytest.param("a\u2028b", "a\u2028b".encode(), id="line-separator"),
    # A byte that is not UTF-8, which os.listdir reads as a surrogate escape.
    pytest.param("a\udcffb", b"a\xffb", id="not-utf-8", marks=_LINUX_NAMES_ONLY),
]


def _proc_binding(tmp_path: Path, printed: bytes) -> Path:
    """A fake ``/proc`` whose one sandboxed task binds the source printed *printed*."""
    proc = tmp_path / "proc"
    (proc / "1").mkdir(parents=True)
    (proc / "1" / "mountinfo").write_bytes(b"22 1 8:1 / / rw - ext4 /dev/sda1 rw\n")
    (proc / "4242").mkdir()
    (proc / "4242" / "mountinfo").write_bytes(
        b"36 35 0:22 /" + _PREFIX.encode() + printed + b" /home/u/.aws rw,nosuid - tmpfs tmpfs rw\n"
    )
    return proc


@pytest.mark.parametrize(("name", "printed"), _NAMES)
def test_the_scan_pins_a_source_under_its_name_on_disk(
    tmp_path: Path, sandbox_sweep_original, name: str, printed: bytes
) -> None:
    scan = sandbox_sweep_original("_mount_pinned_source_names")

    pinned, complete = scan(proc_root=str(_proc_binding(tmp_path, printed)))

    assert pinned == {_PREFIX + name}
    assert complete is True


@pytest.mark.skipif(os.name == "nt", reason="a Windows name cannot hold most of these bytes")
@pytest.mark.parametrize(("name", "printed"), _NAMES)
def test_the_sweep_keeps_a_bound_folder_whatever_its_name_holds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    sandbox_sweep_original,
    name: str,
    printed: bytes,
) -> None:
    root = tmp_path / "stand-ins"
    root.mkdir()
    bound = root / (_PREFIX + name)
    bound.mkdir()
    unbound = root / (_PREFIX + "unbound")
    unbound.mkdir()
    monkeypatch.setattr(
        "kiro_crew.sandbox._mount_pinned_source_names",
        functools.partial(
            sandbox_sweep_original("_mount_pinned_source_names"),
            str(_proc_binding(tmp_path, printed)),
        ),
    )

    removed = _cleanup_stale_sandbox_mount_sources(roots=[str(root)])

    assert sorted(os.listdir(root)) == [bound.name]
    assert removed == 1
