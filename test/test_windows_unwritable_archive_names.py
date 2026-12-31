"""On Windows a restore and an Import refuse a name Windows cannot write as given.

Windows writes ``a:b`` into a stream of the file ``a``, refuses ``?``, drops a trailing dot,
opens ``aux`` as a device and writes ``report.md`` over ``Report.md``. A bundle holding one
of those names is refused whole and the name is reported. Linux and macOS keep every name,
so these tests stand in for Windows through ``platform_compat`` only.
"""

from __future__ import annotations

import json
import zipfile

import pytest
from test_snapshot_named_workspaces import _AsOnWindows, _crafted, _home, _restore

from kiro_crew import portability, snapshot_archive

ROOT = "kirocrew-snapshot-20260101T000000Z"

# Each case lists the workspace files of one bundle; the last one is the name refused.
UNWRITABLE = [
    pytest.param(["notes:v2.md"], id="stream"),
    pytest.param(["what?.md"], id="refused-character"),
    pytest.param(["draft."], id="trailing-dot"),
    pytest.param(["aux.md"], id="device"),
    pytest.param(["Report.md", "report.md"], id="case-pair"),
]

# Names NTFS keeps apart: it matches names one UTF-16 unit at a time, and it shares no
# capital between ``ß`` and ``ss``, the Kelvin sign and ``k``, the dotless ``ı`` and ``i``,
# or the final ``ς`` and ``σ``. Folders matching by case are one folder there, so their
# files do not meet.
WRITABLE = [
    pytest.param(["Maße.md", "Masse.md"], id="sharp-s"),
    pytest.param(["\u212a.md", "k.md"], id="kelvin-sign"),
    pytest.param(["d\u0131\u015f.md", "di\u015f.md"], id="dotless-i"),
    pytest.param(
        ["\u03bb\u03cc\u03b3\u03bf\u03c3.md", "\u03bb\u03cc\u03b3\u03bf\u03c2.md"], id="final-sigma"
    ),
    pytest.param(["Docs/a.md", "docs/b.md"], id="folder-case"),
]


def _listing(root):
    return sorted(str(p.relative_to(root)) for p in root.rglob("*"))


@pytest.mark.parametrize("names", UNWRITABLE)
def test_a_restore_on_windows_refuses_the_bundle_and_names_the_file(
    tmp_path, monkeypatch, capsys, names
):
    home = _home(tmp_path, monkeypatch)
    before = _listing(home / "workspace")
    monkeypatch.setattr(snapshot_archive, "platform_compat", _AsOnWindows())
    bundle = _crafted(
        tmp_path,
        {"version": 4, "components": {"workspace": "unresolved"}},
        {f"workspace/{name}": b"from the archive\n" for name in names},
    )

    assert _restore(bundle, "merge") == 1
    out = capsys.readouterr().out
    assert f"Windows cannot write as given: {ROOT}/workspace/{names[-1]}" in out
    assert "Nothing was restored." in out
    assert _listing(home / "workspace") == before


@pytest.mark.parametrize("names", UNWRITABLE)
def test_an_import_on_windows_refuses_the_archive_and_names_the_file(tmp_path, monkeypatch, names):
    archive = tmp_path / "import.zip"
    prefix = "kirocrew-export-20260101T000000Z"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr(f"{prefix}/MANIFEST.json", json.dumps({"version": 2}))
        for name in names:
            zf.writestr(f"{prefix}/workspace/{name}", "from the archive\n")
    monkeypatch.setattr(portability, "platform_compat", _AsOnWindows())

    ok, error, _ = portability.validate_import_zip(archive)

    assert ok is False
    assert error == (
        "Rejected: Windows cannot write 1 name(s) in this archive as given: "
        f"{prefix}/workspace/{names[-1]}"
    )


@pytest.mark.parametrize("names", WRITABLE)
def test_on_windows_names_ntfs_keeps_apart_are_not_refused(tmp_path, monkeypatch, capsys, names):
    _home(tmp_path, monkeypatch)
    monkeypatch.setattr(snapshot_archive, "platform_compat", _AsOnWindows())
    monkeypatch.setattr(portability, "platform_compat", _AsOnWindows())
    files = {f"workspace/{name}": b"from the archive\n" for name in names}
    bundle = _crafted(tmp_path, {"version": 4, "components": {"workspace": "unresolved"}}, files)
    archive = tmp_path / "import.zip"
    prefix = "kirocrew-export-20260101T000000Z"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr(f"{prefix}/MANIFEST.json", json.dumps({"version": 2}))
        for rel, data in files.items():
            zf.writestr(f"{prefix}/{rel}", data)

    assert _restore(bundle, "merge") == 0
    assert "Windows cannot write" not in capsys.readouterr().out
    assert portability.validate_import_zip(archive)[:2] == (True, "")
