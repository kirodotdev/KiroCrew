"""The desktop backend's notices file for its bundled Python environment.

``packaging/python_notices.py`` runs inside each bundle after the prune
(``packaging/build-desktop.sh``) and writes ``THIRD-PARTY-NOTICES.txt`` at the
bundle root. These tests pin what it lists, that a distribution with no license
text fails the build, that every native library of the runtime it names has a
kept license text, as the runtime's own entry has for the code from other
projects it lists, and that both bundle writers run it after the prune.
"""

from __future__ import annotations

import importlib.util
import platform
import sys
from importlib.metadata import distributions
from pathlib import Path

ROOT = Path(__file__).parent.parent
SCRIPT = ROOT / "packaging" / "build-desktop.sh"
NOTICES = ROOT / "packaging" / "python_notices.py"
KEPT = ROOT / "packaging" / "python-licenses"


def _load_notices():
    assert NOTICES.is_file(), f"{NOTICES} is missing"
    spec = importlib.util.spec_from_file_location("python_notices", NOTICES)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _install(
    site: Path, name: str, version: str, files: dict[str, str], declared: tuple[str, ...] = ()
) -> None:
    """A distribution as pip leaves it: METADATA, RECORD, and the files RECORD lists."""
    info = f"{name}-{version}.dist-info"
    headers = ["Metadata-Version: 2.4", f"Name: {name}", f"Version: {version}"]
    headers += [f"License-File: {entry}" for entry in declared]
    files = {f"{info}/METADATA": "\n".join(headers) + "\n", **files}
    for relative, text in files.items():
        path = site / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    record = [f"{relative},," for relative in files] + [f"{info}/RECORD,,"]
    (site / info / "RECORD").write_text("\n".join(record) + "\n", encoding="utf-8")


def _bundle(tmp_path: Path, monkeypatch):
    """A bundle tree with one distribution per license layout, and the generator pointed at it."""
    notices = _load_notices()
    bundle = tmp_path / "kirocrew-backend"
    site = bundle / "lib" / "python3.12" / "site-packages"
    runtime_license = bundle / "lib" / "python3.12" / "LICENSE.txt"
    runtime_license.parent.mkdir(parents=True)
    runtime_license.write_text("PSF\n", encoding="utf-8")
    _install(
        site,
        "Alpha_Pkg",
        "1.0",
        {
            "Alpha_Pkg-1.0.dist-info/licenses/LICENSE": "alpha license\n",
            "Alpha_Pkg-1.0.dist-info/top_level.txt": "alpha_pkg\n",
            "alpha_pkg/__init__.py": "",
        },
        declared=("LICENSE",),
    )
    _install(site, "beta", "2.0", {"beta-2.0.dist-info/LICENSE.txt": "beta license\n"})
    _install(site, "gamma", "3.0", {"gamma-3.0.dist-info/LICENSES/MIT.txt": "gamma license\n"})
    _install(site, "delta", "4.0", {"delta-4.0.dist-info/license_files/COPYING": "delta license\n"})
    _install(site, "epsilon", "5.0", {"epsilon-5.0.dist-info/mit.txt": "epsilon\n"}, ("mit.txt",))
    _install(site, "rjieba", "0.2.1", {"rjieba/__init__.py": ""})
    kept = tmp_path / "python-licenses"
    (kept / "rjieba-0.2.1").mkdir(parents=True)
    (kept / "rjieba-0.2.1" / "LICENSE").write_text("The MIT License (MIT)\n", encoding="utf-8")
    (kept / "runtime" / "cpython").mkdir(parents=True)
    (kept / "runtime" / "cpython" / "LICENSE.txt").write_text(
        "incorporated code license\n", encoding="utf-8"
    )
    monkeypatch.setattr(notices, "distributions", lambda: distributions(path=[str(site)]))
    monkeypatch.setattr(notices, "_runtime_license", lambda: runtime_license)
    monkeypatch.setattr(notices, "_RUNTIME_LIBRARIES", {sys.platform: {}}, raising=False)
    argv = ["--output", str(bundle / "THIRD-PARTY-NOTICES.txt"), "--extra-licenses", str(kept)]
    return notices, site, argv


def test_lists_the_runtime_and_every_distribution_with_its_license_files(
    tmp_path: Path, monkeypatch
) -> None:
    notices, _, argv = _bundle(tmp_path, monkeypatch)

    assert notices.main(argv) == 0

    output = tmp_path / "kirocrew-backend" / "THIRD-PARTY-NOTICES.txt"
    body = output.read_text(encoding="utf-8").split("license text itself.\n", 1)[1]
    assert body == (
        f"\nPython {platform.python_version()}\n"
        "  lib/python3.12/LICENSE.txt\n"
        "  It also includes code from other projects; their license texts follow.\n\n"
        "incorporated code license\n"
        "\nAlpha_Pkg 1.0\n"
        "  lib/python3.12/site-packages/Alpha_Pkg-1.0.dist-info/licenses/LICENSE\n"
        "\nbeta 2.0\n"
        "  lib/python3.12/site-packages/beta-2.0.dist-info/LICENSE.txt\n"
        "\ndelta 4.0\n"
        "  lib/python3.12/site-packages/delta-4.0.dist-info/license_files/COPYING\n"
        "\nepsilon 5.0\n"
        "  lib/python3.12/site-packages/epsilon-5.0.dist-info/mit.txt\n"
        "\ngamma 3.0\n"
        "  lib/python3.12/site-packages/gamma-3.0.dist-info/LICENSES/MIT.txt\n"
        "\nrjieba 0.2.1\n"
        "  Its wheel ships no license file; the license text of its source distribution"
        " follows.\n\n"
        "The MIT License (MIT)\n"
    )


def test_a_distribution_with_no_license_text_fails_and_writes_nothing(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    notices, site, argv = _bundle(tmp_path, monkeypatch)
    _install(site, "omega", "9.0", {"omega.py": ""})

    assert notices.main(argv) == 1

    err = capsys.readouterr().err
    assert "omega 9.0: add its source distribution's license file under" in err
    assert "python-licenses/omega-9.0/" in err
    assert not (tmp_path / "kirocrew-backend" / "THIRD-PARTY-NOTICES.txt").exists()


def test_lists_each_native_library_a_shipped_runtime_module_links_with_its_kept_text(
    tmp_path: Path, monkeypatch
) -> None:
    notices, _, argv = _bundle(tmp_path, monkeypatch)
    kept = tmp_path / "python-licenses" / "runtime"
    (kept / "openssl").mkdir(parents=True)
    (kept / "openssl" / "LICENSE.txt").write_text("Apache License 2.0\n", encoding="utf-8")
    (kept / "pruned").mkdir()
    (kept / "pruned" / "LICENSE").write_text("pruned license\n", encoding="utf-8")
    table = {
        "_ssl": ("OpenSSL", "openssl"),
        "_hashlib": ("OpenSSL", "openssl"),
        "_kirocrew_pruned_module": ("Pruned", "pruned"),
    }
    monkeypatch.setattr(notices, "_RUNTIME_LIBRARIES", {sys.platform: table}, raising=False)

    assert notices.main(argv) == 0

    output = tmp_path / "kirocrew-backend" / "THIRD-PARTY-NOTICES.txt"
    body = output.read_text(encoding="utf-8").split("license text itself.\n", 1)[1]
    assert "Pruned" not in body
    assert body.startswith(
        f"\nPython {platform.python_version()}\n"
        "  lib/python3.12/LICENSE.txt\n"
        "  It also includes code from other projects; their license texts follow.\n\n"
        "incorporated code license\n"
        "\nOpenSSL, linked into the Python runtime (_hashlib, _ssl)\n"
        "  The runtime ships no license file for it; its license text follows.\n\n"
        "Apache License 2.0\n"
        "\nAlpha_Pkg 1.0\n"
    )


def test_every_native_library_the_table_names_has_a_kept_license_text() -> None:
    notices = _load_notices()
    folders = {
        folder for table in notices._RUNTIME_LIBRARIES.values() for _, folder in table.values()
    }
    assert folders, "the table names no native library"
    for folder in sorted(folders | {"cpython"}):
        kept = KEPT / "runtime" / folder
        texts = [p for p in kept.iterdir() if p.is_file()] if kept.is_dir() else []
        assert texts, f"no kept license text under {kept.relative_to(ROOT)}"


def test_both_bundle_writers_write_the_notices_after_the_prune() -> None:
    for file, function, python in (
        (SCRIPT, "build_backend", '"$out/bin/python3.12"'),
        (SCRIPT.with_name("desktop-bytecode.sh"), "finish_windows_backend", '"$out/python.exe"'),
    ):
        script = file.read_text(encoding="utf-8")
        start = script.index(f"\n{function}() {{")
        body = script[start : script.index("\n}\n", start)]
        call = (
            f'{python} -B -I "$ROOT/packaging/python_notices.py" \\\n'
            '    --extra-licenses "$ROOT/packaging/python-licenses"'
            ' --output "$out/THIRD-PARTY-NOTICES.txt"'
        )
        assert call in body, f"{function} must write the Python notices"
        assert body.index("Pruning bundle") < body.index(call)
