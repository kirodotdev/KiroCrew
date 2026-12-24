"""Stage a download host for run.sh: test-signed releases of this checkout.

    make.py <checkout> <build-cli-bundle.sh output directory> <out>

Each release is the published wheel in that directory with this checkout's Python
files and a throwaway key in place of the pinned one, beside the real bundle. OLD is
a release from before --bundle.
"""

import base64
import csv
import hashlib
import importlib.util
import io
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

tree, real, out = (Path(a).resolve() for a in sys.argv[1:4])
out.mkdir(parents=True)
(out / "cdn").mkdir()
BASE = "https://download.crew.kiro.dev"
OLD = "8.0.0.dev1"
VERSIONS = (OLD, "9.0.0.dev1", "9.0.0.dev2")
UPDATER = "kiro_crew/platform/wheel_engine_bundle.py"


def run(*argv):
    return subprocess.run(argv, check=True, capture_output=True, cwd=out).stdout


run("openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:3072", "-out", "k.key")
run("openssl", "pkey", "-in", "k.key", "-pubout", "-out", "k.pem")
run(
    "openssl",
    "req",
    "-x509",
    "-newkey",
    "rsa:2048",
    "-nodes",
    "-days",
    "3",
    "-keyout",
    "tls.key",
    "-out",
    "tls.pem",
    "-subj",
    "/CN=download.crew.kiro.dev",
    "-addext",
    "subjectAltName=DNS:download.crew.kiro.dev",
)
spec = importlib.util.spec_from_file_location(
    "m", tree / "packaging/signing/cli-bundle-manifest.py"
)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
pub = out / "k.pem"
key_id, key_b64 = mod._signer.public_key_id(pub), base64.b64encode(pub.read_bytes()).decode()


def rekey(text):
    text = re.sub(r'(KEY_ID(?:: str)? ?= ?")sha256:[0-9a-f]{64}"', rf'\g<1>{key_id}"', text)
    text = re.sub(
        r'^CLI_MANIFEST_PUBLIC_KEY_B64="[^"]*"',
        f'CLI_MANIFEST_PUBLIC_KEY_B64="{key_b64}"',
        text,
        flags=re.M,
    )
    return re.sub(r'(PUBLIC_KEY_B64 = )\((?:\s*"[^"]*")+\s*\)', rf'\1("{key_b64}")', text)


(out / "cdn/cli.sh").write_text(rekey((tree / "cli.sh").read_text()))
assert key_b64 in (out / "cdn/cli.sh").read_text() and key_id in (out / "cdn/cli.sh").read_text()
wheel = next(real.glob("kirocrew-0*.whl"))
bundle = next(real.glob("kirocrew-bundle-*.tar.gz"))
tag = re.search(r"none-(.*)\.whl", wheel.name).group(1)
old = wheel.name.split("-")[1]


def sign(payload, path):
    (out / "p").write_bytes(payload)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(
        mod.envelope(payload, run("openssl", "dgst", "-sha256", "-sign", "k.key", "p"), pub)
    )


for version in VERSIONS:
    folder = out / "cdn/cli/nightly" / version
    folder.mkdir(parents=True)
    new = folder / wheel.name.replace(old, version)
    rows = []
    with (
        zipfile.ZipFile(wheel) as src,
        zipfile.ZipFile(new, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as dst,
    ):
        for info in src.infolist():
            data, name = src.read(info), info.filename
            if version == OLD and name == UPDATER:
                continue
            ours = tree / "src" / name
            if name.endswith(".py") and "_build_info" not in name and ours.is_file():
                data = ours.read_bytes()
            if name.endswith((".py", "METADATA")):
                text = data.decode()
                if name.startswith("kiro_crew/platform/"):
                    text = rekey(text)
                if name == "kiro_crew/__init__.py":
                    text = re.sub(r'__version__ = "[^"]*"', f'__version__ = "{version}"', text)
                if name.endswith("METADATA"):
                    text = re.sub(r"^Version: .*", f"Version: {version}", text, count=1, flags=re.M)
                data = text.encode()
            name = name.replace(f"kirocrew-{old}.dist-info", f"kirocrew-{version}.dist-info")
            if name.endswith("/RECORD"):
                record = name
                continue
            item = zipfile.ZipInfo(name)
            item.external_attr = info.external_attr
            dst.writestr(item, data, zipfile.ZIP_DEFLATED, 1)
            rows.append(
                (
                    name,
                    "sha256="
                    + base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode(),
                    len(data),
                )
            )
        have = {r[0] for r in rows} | ({UPDATER} if version == OLD else set())
        for path in (tree / "src/kiro_crew").rglob("*.py"):
            name = path.relative_to(tree / "src").as_posix()
            if name not in have:
                data = path.read_bytes()
                dst.writestr(name, data)
                rows.append(
                    (
                        name,
                        "sha256="
                        + base64.urlsafe_b64encode(hashlib.sha256(data).digest())
                        .rstrip(b"=")
                        .decode(),
                        len(data),
                    )
                )
        text = io.StringIO()
        csv.writer(text, lineterminator="\n").writerows(rows + [(record, "", "")])
        dst.writestr(record, text.getvalue())
    packed = folder / f"kirocrew-bundle-{version}-{tag}.tar.gz"
    shutil.copy(bundle, packed)
    payload = {
        "algorithm": mod._signer.ALGORITHM,
        "channel": "nightly",
        "key_id": key_id,
        "pub_date": "2026-12-24T00:00:00Z",
        "python_requires": ">=3.12",
        "schema": mod._signer.SCHEMA,
        "sha256": mod._sha256(new),
        "version": version,
        "wheel_url": f"{BASE}/cli/nightly/{version}/{new.name}",
    }
    sign(mod._signer.canonical_json(payload), folder / f"cli-manifest-{tag}.json")
    body = mod.build_payload(
        payload, new, packed, bundle_sha256=mod._sha256(packed), tag=tag, artifact_base=BASE
    )
    sign(body, folder / f"cli-bundle-manifest-{tag}.json")
    other = next(t for t in mod.BUNDLE_TAGS if t != tag)
    sign(body.replace(tag.encode(), other.encode()), folder / "wrong-cpu.json")
print(tag, key_id)
