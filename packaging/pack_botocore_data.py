"""Put botocore's service descriptions into one archive, in a Windows backend tree.

    <tree's python> -B -I packaging/pack_botocore_data.py --root <tree>

``botocore/data`` is two thousand small files, a fifth of what is left of the app once its
Python modules are packed (``pack_python_modules.py``), and every single file costs an
install and an update time. They stay available: any program the app runs may use any AWS
service. ``botocore_packed_data.py`` goes into the package as ``botocore._packed_data``, and
two lines at the end of ``botocore/loaders.py``, the one module that opens these files, have
it look there too.

Run before ``precompile_windows.py``, which makes that module's bytecode. The build fails
when botocore no longer reads its files the way those two lines expect: the script asks the
packed botocore for every service it had before.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
_ADDED = """

# Added by the Kiro Crew Windows build: the files of the data folder lie in one archive.
from botocore._packed_data import files_or_archive as _files_or_archive

os, _JSON_OPEN_METHODS = _files_or_archive(_JSON_OPEN_METHODS)
"""
#: What the added lines stand in for. Another call of ``os`` or ``open`` would miss them.
_USED = {"isdir", "isfile", "exists", "listdir", "join", "expanduser", "expandvars", "pathsep"}

#: Every description of every service, as a program reads them: one digest over all.
_LOOK = """
import hashlib, json, sys
from botocore.loaders import Loader
from botocore.session import Session
loader, digest, counts = Loader(), hashlib.sha256(), {}
for kind in ("service-2", "paginators-1", "waiters-2", "examples-1", "endpoint-rule-set-1"):
    services = loader.list_available_services(kind)
    counts[kind] = len(services)
    for service in services:
        for version in loader.list_api_versions(service, kind):
            model = loader.load_service_model(service, kind, version)
            digest.update(json.dumps([service, version, model], sort_keys=True).encode())
for name in ("endpoints", "partitions", "_retry", "sdk-default-configuration"):
    digest.update(json.dumps(loader.load_data(name), sort_keys=True).encode())
counts["regions"] = len(Session().get_available_regions("s3"))
json.dump([counts, digest.hexdigest()], sys.stdout)
"""


def _look(python: str) -> object:
    """What :data:`_LOOK` prints, whatever AWS setup the computer has: botocore reads
    ``AWS_*`` and the ``~/.aws`` of whoever builds, and a stale profile would stop it."""
    env = {name: value for name, value in os.environ.items() if not name.startswith("AWS_")}
    with tempfile.TemporaryDirectory() as home:
        done = subprocess.run(
            [python, "-B", "-I", "-c", _LOOK],
            stdout=subprocess.PIPE,
            env={**env, "HOME": home, "USERPROFILE": home},
            check=True,
            timeout=900,
        )
    return json.loads(done.stdout)


def pack(package: Path) -> int:
    """Pack the ``data`` folder of the botocore in *package*; return how many files it had."""
    data, loaders = package / "data", package / "loaders.py"
    if (package / "data.zip").exists():
        # An empty archive would replace the full one.
        raise SystemExit(f"ERROR: {package} is packed already: build the tree again first")
    source = loaders.read_text(encoding="utf-8")
    calls = set(re.findall(r"\bos\.(?:path\.)?(\w+)", source)) - {"path"}
    if calls - _USED or re.findall(r"(?<![\w.])open\(", source):
        raise SystemExit(f"ERROR: botocore/loaders.py reads its files another way: {calls - _USED}")
    files = sorted(path for path in data.rglob("*") if path.is_file())
    with zipfile.ZipFile(package / "data.zip", "w", zipfile.ZIP_STORED) as archive:
        for path in files:
            entry = zipfile.ZipInfo(path.relative_to(data).as_posix(), (1980, 1, 1, 0, 0, 0))
            entry.create_system = 0
            archive.writestr(entry, path.read_bytes())
    shutil.copyfile(HERE / "botocore_packed_data.py", package / "_packed_data.py")
    loaders.write_text(source + _ADDED, encoding="utf-8", newline="\n")
    shutil.rmtree(data)
    return len(files)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, required=True, help="the backend tree")
    root = parser.parse_args(argv).root.resolve(strict=True)
    package = root / "Lib" / "site-packages" / "botocore"
    if not package.is_dir():
        print("botocore is not in this tree")
        return 0
    before = _look(sys.executable)
    count = pack(package)
    if _look(sys.executable) != before:
        raise SystemExit("ERROR: the packed botocore does not know the services it had")
    print(f"packed {count} service descriptions of botocore: {before[0]}")  # type: ignore[index]
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
