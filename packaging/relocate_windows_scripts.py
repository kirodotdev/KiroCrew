"""Write the Windows bundle's launchers: Scripts\\*.exe and bin\\kirocrew.exe.

pip writes every ``Scripts\\<name>.exe`` as distlib's launcher stub, then a
``#!<interpreter>`` line, then a zip whose ``__main__.py`` is the script.  At
bundle build time ``<interpreter>`` is the BUILD machine's absolute
``python.exe``, so once the bundle is installed anywhere else the launcher
cannot start its interpreter and exits 1 with nothing on stdout or stderr.
``env._interpreter_script_dirs`` puts this folder on every agent's ``PATH``, so
an agent running ``httpx`` or ``pwcpp`` by name lands on such a launcher.

For each launcher whose ``#!`` names an absolute path, this helper writes the
zip's ``__main__.py`` out as ``<name>-script.py`` and rewrites ``<name>.exe``
with the same stub, a ``#!`` naming ``<launcher_dir>\\..\\python.exe`` (the stub
resolves ``<launcher_dir>`` to its own folder; ``Scripts\\`` sits one level
below the bundle root, as ``bin\\`` does) and a zip holding :data:`_BOOTSTRAP`,
which runs ``<name>-script.py`` with the caller's arguments.  The stub hands
its command line to the interpreter unparsed, so no shell reads an argument:
a ``.cmd`` here would make cmd.exe split one at ``&`` or ``|`` and expand
``%NAME%`` before the script ran.  The script runs with the same environment
scrub and flags as ``bin\\kirocrew.cmd``.
Native executables such as ``uv.exe`` carry no launcher zip and are left alone.
A launcher with a frozen ``#!`` but no ``__main__.py`` fails the build rather
than shipping a command that cannot start.

Both bundle writers run it after their own ``kirocrew`` shim:
``packaging/build-desktop.sh`` (``build_backend_windows``) and the Windows
installer job in ``.github/workflows/build.yml``.
"""

from __future__ import annotations

import argparse
import io
import ntpath
import sys
import zipfile
from pathlib import Path

#: The relocated launcher's interpreter line.  ``-I -S``: nothing in the
#: caller's environment or on ``PATH`` reaches the bootstrap; ``-B``: it
#: never writes bytecode into the install.
_SHEBANG = b'#!"<launcher_dir>\\..\\python.exe" -I -S -B\n'

#: The relocated launcher's ``__main__.py``: ``bin\\kirocrew.cmd``'s rule (drop
#: ``PYTHONPATH``/``PYTHONHOME``, keep every other variable, so never ``-E``/``-I``
#: on the script's interpreter), the arguments as a list, Ctrl+C left to the
#: child and its exit code returned (Windows codes are unsigned 32-bit;
#: ``sys.exit`` takes a C long).  ``sys.argv[0]`` is the launcher's own path,
#: which the stub passes.
_BOOTSTRAP = """\
import os, signal, subprocess, sys
os.environ.pop("PYTHONPATH", None)
os.environ.pop("PYTHONHOME", None)
signal.signal(signal.SIGINT, signal.SIG_IGN)
script = os.path.splitext(sys.argv[0])[0] + "-script.py"
code = subprocess.call([sys.executable, "-s", "-P", script] + sys.argv[1:])
sys.exit(code - (1 << 32) if code >= 1 << 31 else code)
"""

#: ``bin\\kirocrew.exe``'s ``__main__.py``: the environment, Ctrl+C and exit
#: code rules of :data:`_BOOTSTRAP`, but it runs ``-m <module>`` itself, so the
#: child's command line is the one ``bin\\kirocrew.cmd`` produces.  The module is
#: ``kiro_crew`` unless ``kirocrew-module.txt`` beside the ``.exe`` holds exactly
#: one short line naming a ``kirocrew_*`` package (a repackaged build's wrapper).
#: Only the launcher's own folder is read, never ``PATH`` or the current folder.
_CLI_BOOTSTRAP = r"""
import os, re, signal, subprocess, sys
os.environ.pop("PYTHONPATH", None)
os.environ.pop("PYTHONHOME", None)
signal.signal(signal.SIGINT, signal.SIG_IGN)
module = "kiro_crew"
try:
    here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(here, "kirocrew-module.txt"), "rb") as handle:
        line = re.fullmatch(rb"(kiro_crew|kirocrew_[a-z0-9_]+)(\r?\n)?", handle.read(80))
    if line and len(line.group(1)) <= 64:
        module = line.group(1).decode("ascii")
except OSError:
    pass
code = subprocess.call([sys.executable, "-s", "-P", "-m", module] + sys.argv[1:])
sys.exit(code - (1 << 32) if code >= 1 << 31 else code)
"""

#: A fixed zip timestamp, so the same build always yields the same bytes.
_ZIP_DATE_TIME = (2020, 1, 1, 0, 0, 0)


def _shebang_offset(launcher: Path) -> tuple[bytes, int] | None:
    """The bytes before *launcher*'s zip and where its last ``#!`` starts in them."""
    try:
        with zipfile.ZipFile(launcher) as zf:
            infos = zf.infolist()
    except zipfile.BadZipFile:
        return None
    if not infos:
        return None
    # zipfile shifts header_offset by the bytes prepended to the archive, so
    # the smallest one is where the zip starts inside the .exe.
    prefix = launcher.read_bytes()[: min(info.header_offset for info in infos)]
    # distlib's stub reads the shebang the same way: the last "#!" before the zip.
    at = prefix.rfind(b"#!")
    return None if at < 0 else (prefix, at)


def frozen_interpreter(launcher: Path) -> str | None:
    """The absolute interpreter a pip launcher's ``#!`` names, else ``None``."""
    found = _shebang_offset(launcher)
    if found is None:
        return None
    prefix, at = found
    line = prefix[at + 2 :].split(b"\n", 1)[0].strip().decode("utf-8", "replace")
    interpreter = line[1:].split('"', 1)[0] if line.startswith('"') else line.split(" ", 1)[0]
    return interpreter if ntpath.isabs(interpreter) else None


def frozen_launchers(scripts: Path) -> list[Path]:
    """Every ``*.exe`` under ``scripts`` whose ``#!`` names an absolute path."""
    return [p for p in sorted(scripts.glob("*.exe")) if frozen_interpreter(p) is not None]


def relocated_launcher(stub: bytes, bootstrap: str = _BOOTSTRAP) -> bytes:
    """A launcher with *stub* that runs *bootstrap* on the bundle's ``python.exe``."""
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as archive:
        archive.writestr(zipfile.ZipInfo("__main__.py", date_time=_ZIP_DATE_TIME), bootstrap)
    return stub + _SHEBANG + stream.getvalue()


def relocate_scripts(root: Path) -> list[str]:
    """Replace each frozen launcher under ``root/Scripts``; return their names."""
    scripts = root / "Scripts"
    if not scripts.is_dir():
        return []
    replaced = []
    for launcher in frozen_launchers(scripts):
        name = launcher.stem
        with zipfile.ZipFile(launcher) as zf:
            if "__main__.py" not in zf.namelist():
                raise SystemExit(
                    f"ERROR: {launcher} names {frozen_interpreter(launcher)} "
                    "but holds no __main__.py to relocate"
                )
            payload = zf.read("__main__.py")
        found = _shebang_offset(launcher)
        assert found is not None  # frozen_launchers kept it for its shebang
        prefix, at = found
        (scripts / f"{name}-script.py").write_bytes(payload)
        launcher.write_bytes(relocated_launcher(prefix[:at]))
        replaced.append(name)
    return replaced


def write_cli_launcher(root: Path) -> None:
    """Write ``root/bin/kirocrew.exe``, the CLI entry no shell parses.

    ``bin\\kirocrew.cmd`` stays beside it, but cmd.exe cuts its command line at
    the first line break and re-reads ``&``, ``|``, ``^`` and ``%NAME%``. The
    stub is the bundled pip's; a bundle without it fails the build.
    """
    stub = root / "Lib" / "site-packages" / "pip" / "_vendor" / "distlib" / "t64.exe"
    launcher = relocated_launcher(stub.read_bytes(), _CLI_BOOTSTRAP)
    (root / "bin").mkdir(exist_ok=True)
    (root / "bin" / "kirocrew.exe").write_bytes(launcher)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", required=True, type=Path, help="Windows backend bundle root")
    args = parser.parse_args(argv)
    replaced = relocate_scripts(args.root)
    print(f"relocated {len(replaced)} Scripts launcher(s): {', '.join(replaced) or 'none'}")
    write_cli_launcher(args.root)
    print("wrote bin\\kirocrew.exe")
    return 0


if __name__ == "__main__":
    sys.exit(main())
