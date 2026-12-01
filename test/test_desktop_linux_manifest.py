"""The Linux desktop update manifest signer and its publish-lane wiring.

The app (``website/electron/runtime/update/linux-manifest.js``) installs a
Linux update only when its bytes match a manifest the release key signed. These
pin the publisher half: the payload the app reads, a signature OpenSSL checks
before the feed lines are written, and the lane signing every feed it writes.
"""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SIGNER = ROOT / "packaging" / "signing" / "desktop-linux-manifest.py"
APP_CHECK = ROOT / "website" / "electron" / "runtime" / "update" / "linux-manifest.js"
WORKFLOW = ROOT / ".github" / "workflows" / "publish-linux.yml"

pytestmark = pytest.mark.skipif(shutil.which("openssl") is None, reason="needs openssl")


def _load():
    spec = importlib.util.spec_from_file_location("desktop_linux_manifest_under_test", SIGNER)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


mod = _load()


def _keypair(directory: Path, name: str) -> tuple[Path, Path]:
    private = directory / f"{name}.key"
    public = directory / f"{name}.pem"
    subprocess.run(
        [
            "openssl",
            "genpkey",
            "-algorithm",
            "RSA",
            "-pkeyopt",
            "rsa_keygen_bits:3072",
            "-out",
            str(private),
        ],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["openssl", "pkey", "-in", str(private), "-pubout", "-out", str(public)],
        check=True,
        capture_output=True,
    )
    return private, public


def _sign(private: Path, payload: bytes, directory: Path) -> bytes:
    payload_path = directory / "payload.json"
    payload_path.write_bytes(payload)
    return subprocess.run(
        ["openssl", "dgst", "-sha256", "-sign", str(private), str(payload_path)],
        check=True,
        capture_output=True,
    ).stdout


def _payload(public: Path, **over) -> bytes:
    args = {
        "version": "1.1.0",
        "arch": "x64",
        "fmt": "deb",
        "file_name": "KiroCrew-x86_64.deb",
        "sha512": base64.b64encode(hashlib.sha512(b"bytes").digest()).decode(),
        "size": 5,
        "public_key": public,
    }
    args.update(over)
    return mod.build_payload(**args)


def test_feed_lines_carry_the_exact_signed_payload(tmp_path: Path) -> None:
    private, public = _keypair(tmp_path, "release")
    payload = _payload(public)
    fields = json.loads(payload)
    assert fields["schema"] == mod.SCHEMA
    assert fields["key_id"] == mod._signer.public_key_id(public)
    assert set(fields) == {
        "algorithm",
        "arch",
        "file_name",
        "format",
        "key_id",
        "schema",
        "sha512",
        "size",
        "version",
    }
    fragment = mod.feed_fragment(payload, _sign(private, payload, tmp_path), public)
    match = re.fullmatch(
        rf"{mod.FEED_FIELD}:\n  payload: '([A-Za-z0-9+/=]+)'\n  signature: '([A-Za-z0-9+/=]+)'\n",
        fragment,
    )
    assert match, fragment
    assert base64.b64decode(match.group(1)) == payload


def test_a_signature_by_another_key_is_never_written_to_the_feed(tmp_path: Path) -> None:
    _, public = _keypair(tmp_path, "release")
    other_private, _ = _keypair(tmp_path, "other")
    payload = _payload(public)
    with pytest.raises(mod.ManifestError):
        mod.feed_fragment(payload, _sign(other_private, payload, tmp_path), public)


@pytest.mark.parametrize(
    "over",
    [
        {"arch": "ia32"},
        {"fmt": "snap"},
        {"sha512": "ab" * 64},
        {"size": 0},
        {"file_name": "../KiroCrew.deb"},
        {"version": "1.1.0\nx"},
    ],
)
def test_a_payload_the_app_could_not_match_is_refused(over: dict) -> None:
    with pytest.raises(mod.ManifestError):
        _payload(ROOT / "packaging" / "signing" / "cli-manifest-public.pem", **over)


def test_the_app_reads_the_schema_and_field_this_signer_writes() -> None:
    text = APP_CHECK.read_text(encoding="utf-8")
    assert f'const SCHEMA = "{mod.SCHEMA}";' in text
    assert f'const FEED_FIELD = "{mod.FEED_FIELD}";' in text
    assert f'const ALGORITHM = "{mod.ALGORITHM}";' in text


def test_the_lane_signs_every_feed_it_writes_and_refuses_to_publish_without_the_key() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    feed_step = text.split("- name: Write update feed", 1)[1].split("\n      - name:", 1)[0]
    sign = feed_step.index("desktop-linux-manifest.py kms-sign")
    append = feed_step.index('cat "$RUNNER_TEMP/desktop-manifest-feed.yml" >> /tmp/"${FEED_FILE}"')
    upload = feed_step.index('aws s3 cp /tmp/"${FEED_FILE}"')
    assert sign < append < upload
    assert "KEY_ARN: ${{ vars.CLI_MANIFEST_SIGNING_KEY_ARN }}" in feed_step
    assert "if: env.HAS_SIGNING_SECRETS && !env.HAS_MANIFEST_KEY" in text
