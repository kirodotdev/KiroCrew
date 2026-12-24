"""The CLI bundle: its signed manifest, its install gate and its publish lane.

The bundle is published beside a nightly that is already out. These pin that the
lane cannot reach the normal release, that nothing is signed unless its bytes
are the ones the network-off install gate passed, and that the bundle's manifest
and the wheel's are never accepted as each other.
"""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest
import yaml

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"
BUILD = WORKFLOWS / "build-cli-bundle.yml"
PUBLISH = WORKFLOWS / "publish-cli-bundle.yml"
PACKAGING = ROOT / "packaging"
SIGNER = PACKAGING / "signing" / "cli-bundle-manifest.py"

BASE = "https://download.crew.kiro.dev"
VERSION = "1.2.3.dev20260101000000"
TAG = "manylinux_2_28_x86_64"
TAGS = ("manylinux_2_28_x86_64", "manylinux_2_28_aarch64")

#: One worker for the module, so the 3072-bit test key is generated once.
pytestmark = pytest.mark.xdist_group(name="cli_bundle")

posix_tools = pytest.mark.skipif(
    os.name == "nt" or any(shutil.which(t) is None for t in ("bash", "openssl", "awk", "tar")),
    reason="needs a POSIX shell with openssl, awk and tar",
)


def _load_signer() -> ModuleType:
    spec = importlib.util.spec_from_file_location("cli_bundle_manifest_under_test", SIGNER)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


mod = _load_signer()


def _yaml(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _step(path: Path, job: str, name: str) -> dict:
    return next(s for s in _yaml(path)["jobs"][job]["steps"] if s.get("name") == name)


def _openssl(*args: str, cwd: Path) -> bytes:
    return subprocess.run(
        ["openssl", *args], check=True, capture_output=True, timeout=FALLBACK_TIMEOUT_SECS, cwd=cwd
    ).stdout


@pytest.fixture(scope="module")
def key(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    directory = tmp_path_factory.mktemp("bundle-key")
    private, public = directory / "k.key", directory / "k.pem"
    _openssl(
        *("genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:3072"),
        *("-out", str(private)),
        cwd=directory,
    )
    _openssl("pkey", "-in", str(private), "-pubout", "-out", str(public), cwd=directory)
    return private, public


def _sign(private: Path, payload: bytes, scratch: Path) -> bytes:
    path = scratch / "to-sign.json"
    path.write_bytes(payload)
    return _openssl("dgst", "-sha256", "-sign", str(private), str(path), cwd=scratch)


def _release(directory: Path, key: tuple[Path, Path], tag: str = TAG) -> dict[str, Path]:
    """A published platform wheel, its signed manifest and a bundle for it."""
    private, public = key
    wheel = directory / f"kirocrew-{VERSION}-py3-none-{tag}.whl"
    wheel.write_bytes(b"wheel " + tag.encode())
    bundle = directory / f"kirocrew-bundle-{VERSION}-{tag}.tar.gz"
    bundle.write_bytes(b"bundle " + tag.encode())
    payload = mod._signer.canonical_json(
        {
            "algorithm": mod._signer.ALGORITHM,
            "channel": "nightly",
            "key_id": mod._signer.public_key_id(public),
            "pub_date": "2026-01-01T00:00:00Z",
            "python_requires": ">=3.12",
            "schema": mod._signer.SCHEMA,
            "sha256": hashlib.sha256(wheel.read_bytes()).hexdigest(),
            "version": VERSION,
            "wheel_url": f"{BASE}/cli/nightly/{VERSION}/{wheel.name}",
        }
    )
    manifest = directory / f"cli-manifest-{tag}.json"
    manifest.write_bytes(mod.envelope(payload, _sign(private, payload, directory), public))
    return {"wheel": wheel, "bundle": bundle, "manifest": manifest}


def _verify(files: dict[str, Path], public: Path, **over: str) -> dict[str, str]:
    args = {"channel": "nightly", "version": VERSION, "tag": TAG, "artifact_base": BASE, **over}
    return mod.verify_wheel(files["manifest"], files["wheel"], public_key=public, **args)


def _payload(files: dict[str, Path], public: Path, sha: str | None = None) -> bytes:
    return mod.build_payload(
        _verify(files, public),
        files["wheel"],
        files["bundle"],
        bundle_sha256=sha or hashlib.sha256(files["bundle"].read_bytes()).hexdigest(),
        tag=TAG,
        artifact_base=BASE,
    )


# ── The manifest ─────────────────────────────────────────────────────────────


@posix_tools
def test_one_signed_manifest_names_the_wheel_and_the_bundle(tmp_path: Path, key) -> None:
    private, public = key
    files = _release(tmp_path, key)
    payload = _payload(files, public)
    manifest = json.loads(mod.envelope(payload, _sign(private, payload, tmp_path), public))
    assert manifest["schema"] == mod.SCHEMA != mod._signer.SCHEMA
    assert manifest["sha256"] == hashlib.sha256(files["wheel"].read_bytes()).hexdigest()
    assert manifest["bundle_url"] == f"{BASE}/cli/nightly/{VERSION}/{files['bundle'].name}"
    assert manifest["bundle_sha256"] == hashlib.sha256(files["bundle"].read_bytes()).hexdigest()
    assert manifest["bundle_size"] == str(files["bundle"].stat().st_size)
    assert manifest["wheel_size"] == str(files["wheel"].stat().st_size)
    # feed_trust's verifier takes a flat map of strings.
    assert all(isinstance(value, str) for value in manifest.values())


@posix_tools
def test_a_bundle_the_gate_did_not_pass_is_never_signed(tmp_path: Path, key) -> None:
    files = _release(tmp_path, key)
    gated = hashlib.sha256(files["bundle"].read_bytes()).hexdigest()
    files["bundle"].write_bytes(files["bundle"].read_bytes() + b"x")
    with pytest.raises(mod.ManifestError, match="install gate"):
        _payload(files, key[1], sha=gated)


@posix_tools
def test_a_wheel_that_is_not_the_signed_one_is_refused(tmp_path: Path, key) -> None:
    files = _release(tmp_path, key)
    for over in ({"tag": TAGS[1]}, {"version": "9.9.9"}, {"channel": "stable"}):
        with pytest.raises(mod.ManifestError):
            _verify(files, key[1], **over)
    files["wheel"].write_bytes(b"other bytes")
    with pytest.raises(mod.ManifestError, match="sha256"):
        _verify(files, key[1])


@posix_tools
def test_an_edited_or_unsigned_wheel_manifest_is_refused(tmp_path: Path, key) -> None:
    files = _release(tmp_path, key)
    good = json.loads(files["manifest"].read_text(encoding="utf-8"))
    unsigned = {k: v for k, v in good.items() if k != "signature"}
    for bad in ({**good, "pub_date": "2026-01-02T00:00:00Z"}, unsigned):
        files["manifest"].write_text(json.dumps(bad), encoding="utf-8")
        with pytest.raises(mod.ManifestError):
            _verify(files, key[1])


@posix_tools
def test_a_signature_by_another_key_is_never_written(tmp_path: Path, key) -> None:
    payload = _payload(_release(tmp_path, key), key[1])
    other = tmp_path / "other.key"
    _openssl(
        *("genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:3072"),
        *("-out", str(other)),
        cwd=tmp_path,
    )
    with pytest.raises(mod.ManifestError):
        mod.envelope(payload, _sign(other, payload, tmp_path), key[1])


@posix_tools
@pytest.mark.parametrize("change", ["wheel schema", "not canonical"])
def test_only_a_bundle_manifest_is_ever_sent_to_the_key(
    tmp_path: Path, key, monkeypatch, change: str
) -> None:
    good = _payload(_release(tmp_path, key), key[1])
    assert b'"schema":"' + mod.SCHEMA.encode() in good
    bad = good + b"\n" if change == "not canonical" else None
    asked: list[bytes] = []

    def kms(_arn: str, _der: bytes, digest: bytes) -> bytes:
        asked.append(digest)
        return _sign(key[0], (tmp_path / "p.json").read_bytes(), tmp_path)

    monkeypatch.setattr(mod._signer, "kms_sign_digest", kms)
    args = ["kms-sign", "--payload", str(tmp_path / "p.json"), "--key-arn", "arn"]
    args += ["--public-key", str(key[1]), "--output", str(tmp_path / "signed.json")]
    monkeypatch.setattr(sys, "argv", ["cli-bundle-manifest", *args])

    (tmp_path / "p.json").write_bytes(
        bad or good.replace(mod.SCHEMA.encode(), mod._signer.SCHEMA.encode())
    )
    assert mod.main() == 1
    assert asked == [] and not (tmp_path / "signed.json").exists()

    (tmp_path / "p.json").write_bytes(good)
    assert mod.main() == 0
    assert asked == [hashlib.sha256(good).digest()]


@posix_tools
def test_the_two_manifest_kinds_are_never_accepted_as_each_other(tmp_path: Path, key) -> None:
    from kiro_crew.platform import wheel_engine

    private, public = key
    files = _release(tmp_path, key)
    payload = _payload(files, public)
    raw = mod.envelope(payload, _sign(private, payload, tmp_path), public)
    files["manifest"].write_bytes(raw)
    with pytest.raises(mod.ManifestError):
        _verify(files, public)
    with pytest.raises(wheel_engine.WheelUpdateError):
        wheel_engine.parse_and_validate_manifest(
            raw, channel="nightly", artifact_base=BASE, platform_tag=TAG
        )


# ── The install gate ─────────────────────────────────────────────────────────


def _archive_check() -> str:
    text = (PACKAGING / "verify-cli-bundle.sh").read_text(encoding="utf-8")
    match = re.search(r"^awk '\n(.*?)^' /tmp/listing", text, re.S | re.M)
    assert match, "the gate's archive check moved"
    return match.group(1)


@posix_tools
@pytest.mark.parametrize(
    ("entry", "safe"),
    [
        ("-rw-r--r-- 0/0 5 1970-01-01 00:00 wheels/a-1.0-py3-none-any.whl", True),
        ("lrwxrwxrwx 0/0 0 1970-01-01 00:00 python/bin/python3 -> python3.12", True),
        ("drwxr-xr-x 0/0 0 1970-01-01 00:00 python/bin/", True),
        ("-rw-r--r-- 0/0 5 1970-01-01 00:00 /etc/passwd", False),
        ("-rw-r--r-- 0/0 5 1970-01-01 00:00 wheels/../../x", False),
        ("-rw-r--r-- 0/0 5 1970-01-01 00:00 other/x", False),
        ("-rw-r--r-- 0/0 5 1970-01-01 00:00 python/a b", False),
        ("lrwxrwxrwx 0/0 0 1970-01-01 00:00 python/x -> ../../etc/passwd", False),
        ("lrwxrwxrwx 0/0 0 1970-01-01 00:00 python/x -> /etc/passwd", False),
        ("lrwxrwxrwx 0/0 0 1970-01-01 00:00 python/x -> ..", False),
        ("hrw-r--r-- 0/0 0 1970-01-01 00:00 python/x link to python/y", False),
        ("crw-r--r-- 0/0 1,3 1970-01-01 00:00 python/null", False),
    ],
)
def test_the_gate_refuses_an_archive_that_is_not_safe_to_unpack(entry: str, safe: bool) -> None:
    result = subprocess.run(
        ["awk", _archive_check()],
        input=entry + "\n",
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert (result.returncode == 0) is safe, result.stdout + result.stderr


def test_the_gate_runs_with_no_network_on_the_platform_wheels_own_images() -> None:
    gate = (PACKAGING / "verify-cli-bundle.sh").read_text(encoding="utf-8")
    assert "docker run --rm --network none" in gate
    ours = re.findall(
        r"quay\.io/\S+@sha256:[0-9a-f]{64}",
        (PACKAGING / "cli-bundle-image.sh").read_text(encoding="utf-8"),
    )
    legs = _yaml(WORKFLOWS / "build-platform-wheels.yml")["jobs"]["build-platform-wheels"][
        "strategy"
    ]["matrix"]["include"]
    theirs = {leg["tag"]: leg["build_image"] for leg in legs if "build_image" in leg}
    assert ours == [theirs[tag] for tag in TAGS]


# ── The lane ─────────────────────────────────────────────────────────────────


def test_no_release_workflow_can_reach_the_bundle_lane() -> None:
    """A red bundle cannot fail, delay or change a release it is not part of."""
    for path in WORKFLOWS.glob("*.yml"):
        if path in (BUILD, PUBLISH):
            continue
        for name, job in (_yaml(path).get("jobs") or {}).items():
            assert "cli-bundle" not in str(job.get("uses", "")), f"{path.name}:{name}"
    lane = _yaml(PUBLISH)
    assert lane["concurrency"]["group"] == "publish-cli-bundle"
    assert set(lane[True]) == {"schedule", "workflow_dispatch"}


def test_only_the_publish_job_can_sign_or_upload() -> None:
    build, lane = _yaml(BUILD), _yaml(PUBLISH)
    assert build["permissions"] == lane["permissions"] == {"contents": "read"}
    text = BUILD.read_text(encoding="utf-8")
    assert "secrets." not in text and "vars." not in text
    for job in [*build["jobs"].values(), lane["jobs"]["resolve"], lane["jobs"]["build"]]:
        assert not {"permissions", "environment", "secrets"} & set(job)
    publish = lane["jobs"]["publish"]
    assert publish["environment"] == "prod"
    assert publish["runs-on"] == "ubuntu-latest", "release publishers wait on the runner group"
    assert publish["permissions"] == {
        "contents": "read",
        "id-token": "write",
        "attestations": "write",
    }
    assert set(publish["needs"]) == {"resolve", "build"}
    names = [step.get("name") for step in publish["steps"]]
    check = names.index("Check every bundle and write the payloads to sign")
    assert (
        check < names.index("Configure AWS credentials") < names.index("Sign the bundle manifests")
    )


def test_dependency_code_never_runs_on_the_tree_that_ships() -> None:
    """Only pip's download, which runs no dependency code, may write to the stage."""
    script = (PACKAGING / "build-cli-bundle.sh").read_text(encoding="utf-8")
    mounts = re.findall(r'^in_image (\w+) "\$(\w+)" (.*)$', script, re.M)
    assert [m[2] for m in mounts if m[1] == "STAGE"] == [mounts[0][2]]
    assert "-m pip --isolated download" in mounts[0][2]
    assert {(network, tree) for network, tree, _ in mounts[1:]} == {("none", "COPY")}


@posix_tools
@pytest.mark.parametrize("kind", ["file", "link", "missing"])
def test_the_build_reads_only_a_plain_notices_file(tmp_path: Path, kind: str) -> None:
    script = (PACKAGING / "build-cli-bundle.sh").read_text(encoding="utf-8")
    line = next(ln for ln in script.splitlines() if "notices output is not a plain file" in ln)
    secret = tmp_path / "secret"
    secret.write_text("host file", encoding="utf-8")
    notices = tmp_path / "notices.txt"
    if kind == "file":
        notices.write_text("text", encoding="utf-8")
    elif kind == "link":
        notices.symlink_to(secret)
    result = subprocess.run(
        ["bash", "-e", "-c", "die() { exit 1; }\n" + line],
        cwd=tmp_path,
        env={"PATH": os.environ["PATH"], "COPY": str(tmp_path)},
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert (result.returncode == 0) is (kind == "file")


def test_both_cpu_types_are_gated_before_a_sha256_is_reported() -> None:
    job = _yaml(BUILD)["jobs"]["build"]
    assert {leg["arch"] for leg in job["strategy"]["matrix"]["include"]} == {"x86_64", "aarch64"}
    names = [step.get("name") for step in job["steps"]]
    gate = names.index("Gate - install from the bundle with the network off")
    assert gate < names.index("Record the sha256 of the gated bundle")
    assert all("continue-on-error" not in step for step in job["steps"])


_AWS = r"""#!/usr/bin/env bash
set -euo pipefail
echo "aws $*" >> "$CALLS"
if [ "$1 $2" = "s3api put-object" ]; then
  while [ $# -gt 0 ]; do case "$1" in --key) K="$2" ;; --body) B="$2" ;; esac; shift; done
  if [ -e "$CDN/$K" ]; then echo "PreconditionFailed" >&2; exit 254; fi
elif [ "$1 $2" = "s3 cp" ]; then
  B="$3"; K="${4#s3://bucket/}"
else
  exit 9
fi
[ "${FAIL_ON:-none}" = none ] || case "$K" in *"$FAIL_ON"*) echo "AccessDenied" >&2; exit 1 ;; esac
mkdir -p "$(dirname "$CDN/$K")"; cp "$B" "$CDN/$K"
"""

_CURL = r"""#!/usr/bin/env bash
set -euo pipefail
OUT=; CODE=0
for A in "$@"; do URL="$A"; done
while [ $# -gt 0 ]; do case "$1" in -o) OUT="$2" ;; -w) CODE=1 ;; esac; shift; done
KEY="${URL#https://download.crew.kiro.dev/}"
if [ -f "$CDN/$KEY" ]; then cp "$CDN/$KEY" "$OUT"; H=200; else : > "$OUT"; H=403; fi
if [ "$CODE" = 1 ]; then printf '%s' "$H"; elif [ "$H" != 200 ]; then exit 22; fi
"""


class _Lane:
    """The publish job's own ``run:`` blocks against a directory standing in for the CDN."""

    def __init__(self, tmp_path: Path, key: tuple[Path, Path]) -> None:
        self.key = key
        self.cdn, self.work = tmp_path / "cdn", tmp_path / "work"
        tools = tmp_path / "tools"
        tools.mkdir()
        for name, body in (("aws", _AWS), ("curl", _CURL)):
            (tools / name).write_text(body, encoding="utf-8")
            (tools / name).chmod(0o755)
        released = self.cdn / "cli" / "nightly" / VERSION
        released.mkdir(parents=True)
        (self.work / "bundle-dist").mkdir(parents=True)
        for folder in ("packaging", "scripts"):
            (self.work / folder).mkdir()
        shutil.copytree(PACKAGING / "signing", self.work / "packaging" / "signing")
        shutil.copy(key[1], self.work / "packaging" / "signing" / "cli-manifest-public.pem")
        shutil.copy(ROOT / "scripts" / "check_feed_advance.py", self.work / "scripts")
        self.env = {
            "PATH": f"{tools}{os.pathsep}{os.environ['PATH']}",
            "HOME": str(tmp_path),
            "CDN": str(self.cdn),
            "CDN_BASE": BASE,
            "CALLS": str(tmp_path / "calls"),
            "BUCKET": "bucket",
            "VERSION": VERSION,
            "PUBLIC_KEY": "packaging/signing/cli-manifest-public.pem",
            "GITHUB_STEP_SUMMARY": str(tmp_path / "summary"),
        }
        (tmp_path / "calls").touch()
        for tag, name in zip(TAGS, ("SHA256_X86_64", "SHA256_AARCH64")):
            files = _release(released, key, tag)
            shutil.move(files["bundle"], self.work / "bundle-dist")
            bundle = self.work / "bundle-dist" / files["bundle"].name
            self.env[name] = hashlib.sha256(bundle.read_bytes()).hexdigest()

    def run(self, step: str, **env: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", "-e", "-c", _step(PUBLISH, "publish", step)["run"]],
            cwd=self.work,
            env={**self.env, **env},
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=FALLBACK_TIMEOUT_SECS,
        )

    def check(self) -> subprocess.CompletedProcess[str]:
        return self.run("Check every bundle and write the payloads to sign")

    def sign(self) -> None:
        for tag in TAGS:
            payload = (self.work / f"payload-{tag}.json").read_bytes()
            signature = _sign(self.key[0], payload, self.work)
            (self.work / f"cli-bundle-manifest-{tag}.json").write_bytes(
                mod.envelope(payload, signature, self.key[1])
            )

    def upload(self, **env: str) -> subprocess.CompletedProcess[str]:
        return self.run("Publish the bundles, then their manifests, then the pointers", **env)

    def files(self) -> dict[str, bytes]:
        return {
            p.relative_to(self.cdn).as_posix(): p.read_bytes()
            for p in self.cdn.rglob("*")
            if p.is_file()
        }


@posix_tools
def test_the_lane_adds_only_bundle_files_and_a_rerun_changes_nothing(tmp_path: Path, key) -> None:
    lane = _Lane(tmp_path, key)
    before = lane.files()
    checked = lane.check()
    assert checked.returncode == 0, checked.stderr
    lane.sign()
    uploaded = lane.upload()
    assert uploaded.returncode == 0, uploaded.stdout + uploaded.stderr
    after = lane.files()
    assert {k: after[k] for k in before} == before
    added = set(after) - set(before)
    assert added == {
        *(f"cli/nightly/{VERSION}/kirocrew-bundle-{VERSION}-{tag}.tar.gz" for tag in TAGS),
        *(f"cli/nightly/{VERSION}/cli-bundle-manifest-{tag}.json" for tag in TAGS),
        *(f"feed/nightly/latest-cli-bundle-{tag}.json" for tag in TAGS),
    }
    pointer = json.loads(after[f"feed/nightly/latest-cli-bundle-{TAG}.json"])
    signature = base64.b64decode(pointer.pop("signature"))
    mod._check_signature(mod._signer.canonical_json(pointer), signature, key[1])
    assert lane.upload().returncode == 0
    assert lane.files() == after


@posix_tools
def test_a_bundle_changed_after_its_gate_stops_the_lane_before_signing(tmp_path: Path, key) -> None:
    lane = _Lane(tmp_path, key)
    bundle = lane.work / "bundle-dist" / f"kirocrew-bundle-{VERSION}-{TAGS[1]}.tar.gz"
    bundle.write_bytes(bundle.read_bytes() + b"x")
    result = lane.check()
    assert result.returncode != 0
    assert "install gate" in result.stderr
    assert not (lane.work / f"payload-{TAGS[1]}.json").exists()


@posix_tools
@pytest.mark.parametrize("fail_on", ["kirocrew-bundle-", "cli-bundle-manifest-"])
def test_a_failed_upload_moves_no_pointer(tmp_path: Path, key, fail_on: str) -> None:
    lane = _Lane(tmp_path, key)
    assert lane.check().returncode == 0
    lane.sign()
    before = lane.files()
    assert lane.upload(FAIL_ON=fail_on).returncode != 0
    after = lane.files()
    assert {k: after[k] for k in before} == before
    assert not [k for k in after if k.startswith("feed/")]


@posix_tools
def test_an_older_bundle_never_moves_a_newer_pointer(tmp_path: Path, key) -> None:
    lane = _Lane(tmp_path, key)
    assert lane.check().returncode == 0
    lane.sign()
    newer = json.dumps({"version": "1.2.3.dev20260202000000"}).encode()
    feed = lane.cdn / "feed" / "nightly"
    feed.mkdir(parents=True)
    for tag in TAGS:
        (feed / f"latest-cli-bundle-{tag}.json").write_bytes(newer)
    assert lane.upload().returncode == 0
    assert all((feed / f"latest-cli-bundle-{tag}.json").read_bytes() == newer for tag in TAGS)
