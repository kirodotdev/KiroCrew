"""The Windows desktop build keeps botocore's service descriptions in one archive.

``packaging/pack_botocore_data.py`` packs the folder and has ``botocore.loaders`` read the
archive too. Whatever a program asks of botocore has to get the answer the files gave.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from kiro_crew.testing.wait import default_timeout

botocore = pytest.importorskip("botocore")

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "pack_botocore_data", ROOT / "packaging" / "pack_botocore_data.py"
)
assert SPEC is not None and SPEC.loader is not None
PACKER = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(PACKER)

SERVICES = ("sts", "polly", "s3")

# The children of this module start on one worker, one after another (D8).
pytestmark = pytest.mark.xdist_group(name="pack_botocore_data_children")


@pytest.fixture
def package(tmp_path: Path) -> Path:
    """The installed botocore with three of its services."""
    source, target = Path(botocore.__file__).parent, tmp_path / "site" / "botocore"

    def left_out(folder: str, names: list[str]) -> list[str]:
        if Path(folder) != source / "data":
            return [n for n in names if n == "__pycache__"]
        return [n for n in names if (source / "data" / n).is_dir() and n not in SERVICES]

    shutil.copytree(source, target, ignore=left_out)
    return target


def _ask(package: Path, program: str, *path: Path):
    """What *program* prints as JSON with this botocore, and nothing of the computer's own
    AWS setup: botocore reads ``AWS_*`` and a person's ``~/.aws``, models included."""
    home = package.parent.parent / "home"
    home.mkdir(exist_ok=True)
    env = {name: value for name, value in os.environ.items() if not name.startswith("AWS_")}
    start = f"import sys, json; sys.path[:0] = {[str(p) for p in (package.parent, *path)]!r}\n"
    done = subprocess.run(
        [sys.executable, "-B", "-c", start + program],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=default_timeout(),
        cwd=home,
        env={**env, "HOME": str(home), "USERPROFILE": str(home)},
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


LOOK = """
import hashlib, os
import botocore, botocore.loaders, botocore.session
loader = botocore.loaders.Loader()
kinds = "service-2", "paginators-1", "waiters-2", "examples-1", "endpoint-rule-set-1"
session = botocore.session.Session()
client = session.create_client("polly", region_name="eu-west-1", aws_access_key_id="x", aws_secret_access_key="y")
model = loader.load_service_model("s3", "service-2")
json.dump({
    "from": os.path.dirname(botocore.__file__),
    "services": {k: loader.list_available_services(k) for k in kinds},
    "versions": [loader.list_api_versions(s, "service-2") for s in ("s3", "sts")],
    "latest": loader.determine_latest_version("polly", "service-2"),
    "model": hashlib.sha256(json.dumps(model, sort_keys=True).encode()).hexdigest(),
    "partitions": len(loader.load_data("partitions")["partitions"]),
    "regions": session.get_available_regions("sts"),
    "operations": client.meta.service_model.operation_names,
    "endpoint": client.meta.endpoint_url,
    "paginator": client.can_paginate("describe_voices"),
    "waiters": session.create_client("s3", region_name="us-east-1", aws_access_key_id="x", aws_secret_access_key="y").waiter_names,
}, sys.stdout)
"""


def test_a_program_gets_the_answers_the_files_gave(package: Path) -> None:
    before = _ask(package, LOOK)
    assert before["from"] == str(package) and before["services"]["service-2"] == sorted(SERVICES)
    files = PACKER.pack(package)
    assert files > 10 and not (package / "data").exists()
    assert _ask(package, LOOK) == before


def test_a_file_on_the_disk_comes_first(package: Path, tmp_path: Path) -> None:
    # A newer model laid beside the archive, and a person's own folder of models.
    PACKER.pack(package)
    beside = package / "data" / "sts" / "2099-01-01"
    beside.mkdir(parents=True)
    (beside / "service-2.json").write_text('{"metadata": {"laid": "over"}}', encoding="utf-8")
    own = tmp_path / "models" / "mine" / "2020-01-01"
    own.mkdir(parents=True)
    (own / "service-2.json").write_text('{"metadata": {"serviceId": "mine"}}', encoding="utf-8")
    look = f"""
from botocore.loaders import Loader
loader = Loader(extra_search_paths=[{str(tmp_path / "models")!r}])
json.dump([
    loader.load_service_model("sts", "service-2")["metadata"],
    len(loader.list_api_versions("sts", "service-2")),
    loader.load_service_model("mine", "service-2")["metadata"],
    "mine" in loader.list_available_services("service-2"),
], sys.stdout)
"""
    assert _ask(package, look) == [{"laid": "over"}, 2, {"serviceId": "mine"}, True]


def test_a_service_that_does_not_exist_is_refused_as_before(package: Path) -> None:
    look = """
from botocore.loaders import Loader
out = []
for call in (lambda: Loader().load_service_model("nope", "service-2"), lambda: Loader().load_data("nope")):
    try: call()
    except Exception as exc: out.append(type(exc).__name__)
json.dump(out, sys.stdout)
"""
    before = _ask(package, look)
    PACKER.pack(package)
    assert _ask(package, look) == before == ["UnknownServiceError", "DataNotFoundError"]


def test_the_build_stops_when_botocore_reads_its_files_another_way(package: Path) -> None:
    loaders = package / "loaders.py"
    source = loaders.read_text(encoding="utf-8")
    loaders.write_text(source.replace("os.listdir(", "os.scandir(", 1), encoding="utf-8")
    with pytest.raises(SystemExit, match="scandir"):
        PACKER.pack(package)
    assert (package / "data" / "endpoints.json").exists(), "nothing was changed"


def test_the_installer_misses_nothing_that_the_packing_adds(package: Path) -> None:
    before = {path.name for path in package.iterdir()}
    PACKER.pack(package)
    script = (ROOT / "website/electron/scripts/payload-files.js").read_text(encoding="utf-8")
    for name in {path.name for path in package.iterdir()} - before:
        assert f"  'botocore/{name}',\n" in script


def test_the_build_looks_without_the_computer_s_own_aws_setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".aws").mkdir()
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(tmp_path))
    monkeypatch.setenv("AWS_PROFILE", "gone")
    monkeypatch.setattr(
        PACKER,
        "_LOOK",
        "import json, os, sys\njson.dump([\n"
        "    [name for name in os.environ if name.startswith('AWS_')],\n"
        "    os.listdir(os.path.expanduser('~')),\n"
        "], sys.stdout)",
    )
    assert PACKER._look(sys.executable) == [[], []]


def test_a_packed_botocore_is_not_packed_again(package: Path) -> None:
    # The folder is gone, and an empty archive would replace the full one.
    PACKER.pack(package)
    before = {path: path.read_bytes() for path in package.rglob("*") if path.is_file()}
    with pytest.raises(SystemExit, match="is packed already"):
        PACKER.pack(package)
    assert before == {path: path.read_bytes() for path in package.rglob("*") if path.is_file()}


@pytest.mark.parametrize("newer_has", ["another archive", "files"])
def test_a_name_that_leads_to_a_newer_version_gives_its_descriptions(
    package: Path, tmp_path: Path, newer_has: str
) -> None:
    """A managed install may lead the name a running gateway knows its folder by to a newer
    version, whose archive has other files at other places."""
    newer = tmp_path / "newer" / "botocore"
    shutil.copytree(package, newer)
    shutil.rmtree(newer / "data" / "polly")  # before the others in the archive
    fresh = newer / "data" / "fresh" / "2020-01-01"
    fresh.mkdir(parents=True)
    (fresh / "service-2.json").write_text('{"metadata": {"serviceId": "fresh"}}', encoding="utf-8")
    PACKER.pack(package)
    if newer_has == "another archive":
        PACKER.pack(newer)
    link = tmp_path / "current"
    try:
        link.symlink_to(package.parent, target_is_directory=True)
    except OSError:  # Windows, without the right to make one
        pytest.skip("this account can make no folder link")
    look = f"""
import os
from botocore.loaders import Loader
def looked():
    loader = Loader()
    names = [loader.load_service_model(s, "service-2")["metadata"]["serviceId"] for s in ("s3", "sts")]
    return names + loader.list_available_services("service-2")
before = looked()
(os.rmdir if os.name == "nt" else os.unlink)({str(link)!r})
os.symlink({str(newer.parent)!r}, {str(link)!r}, target_is_directory=True)
fresh = Loader().load_service_model("fresh", "service-2")["metadata"]["serviceId"]
json.dump([before, looked(), fresh], sys.stdout)
"""
    assert _ask(link / "botocore", look) == [
        ["S3", "STS", "polly", "s3", "sts"],
        ["S3", "STS", "fresh", "s3", "sts"],
        "fresh",
    ]
