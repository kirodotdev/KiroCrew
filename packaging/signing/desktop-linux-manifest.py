#!/usr/bin/env python3
"""Sign the Linux desktop update manifest that the app checks before installing.

electron-updater checks a Linux download only against the sha512 in the feed,
and the feed and the bytes share one CDN, so the release lane signs a small
manifest per (version, arch, format) with the CLI manifest's own KMS key and
embeds it in the feed. The app (``website/electron/runtime/update/linux-manifest.js``)
pins the same public key and refuses an update whose bytes the manifest does
not vouch for.

The signing plumbing is ``cli-manifest.py``'s, loaded by path the way the
feature-videos publisher loads it: one key, one algorithm, one KMS flow. The
schema differs, and every verifier checks its own schema first, so a signed
document of one kind is never accepted as another.

The signature covers the exact payload bytes, and the feed carries those bytes
base64-encoded, so the app never re-serializes JSON to check it.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import importlib.util
import json
import re
import sys
import tempfile
from pathlib import Path
from types import ModuleType

_CLI_MANIFEST_SIGNER = Path(__file__).resolve().parent / "cli-manifest.py"


def _load_cli_manifest_signer() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "kirocrew_cli_manifest_signer", _CLI_MANIFEST_SIGNER
    )
    if spec is None or spec.loader is None:  # pragma: no cover - present in every checkout
        raise RuntimeError(f"cannot load {_CLI_MANIFEST_SIGNER}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_signer = _load_cli_manifest_signer()
ManifestError = _signer.ManifestError
ALGORITHM: str = _signer.ALGORITHM

SCHEMA = "kirocrew-desktop-linux-update-v1"
#: The feed key the app reads (``FEED_FIELD`` in linux-manifest.js).
FEED_FIELD = "kirocrewSignedManifest"
ARCHES = ("x64", "arm64")
FORMATS = ("appimage", "deb", "rpm")
_VERSION_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]{0,127}\Z")
_FILE_NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
# base64 of a raw sha512 digest, as electron-updater's feed carries it.
_SHA512_B64_RE = re.compile(r"[A-Za-z0-9+/]{86}==\Z")


def build_payload(
    *,
    version: str,
    arch: str,
    fmt: str,
    file_name: str,
    sha512: str,
    size: int,
    public_key: Path,
) -> bytes:
    """The canonical signed bytes for one Linux artifact."""
    if _VERSION_RE.fullmatch(version) is None:
        raise ManifestError("invalid desktop manifest version")
    if arch not in ARCHES:
        raise ManifestError("unsupported desktop manifest arch")
    if fmt not in FORMATS:
        raise ManifestError("unsupported desktop manifest format")
    if _FILE_NAME_RE.fullmatch(file_name) is None:
        raise ManifestError("invalid desktop manifest file name")
    if _SHA512_B64_RE.fullmatch(sha512) is None:
        raise ManifestError("desktop manifest sha512 must be base64 of a raw digest")
    if size <= 0:
        raise ManifestError("desktop manifest size must be positive")
    payload = {
        "algorithm": ALGORITHM,
        "arch": arch,
        "file_name": file_name,
        "format": fmt,
        "key_id": _signer.public_key_id(public_key),
        "schema": SCHEMA,
        "sha512": sha512,
        "size": size,
        "version": version,
    }
    return (json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n").encode("ascii")


def feed_fragment(payload: bytes, signature: bytes, public_key: Path) -> str:
    """The feed lines carrying *payload*, after OpenSSL verifies *signature* over it."""
    if not signature or len(signature) > _signer.MAX_SIGNATURE_BYTES:
        raise ManifestError("desktop manifest signature has an invalid size")
    with tempfile.TemporaryDirectory(prefix="kirocrew-desktop-manifest-") as temporary:
        payload_path = Path(temporary) / "payload.json"
        signature_path = Path(temporary) / "signature.bin"
        payload_path.write_bytes(payload)
        signature_path.write_bytes(signature)
        _signer.run_openssl(
            [
                "dgst",
                "-sha256",
                "-verify",
                str(Path(public_key).absolute()),
                "-signature",
                str(signature_path),
                str(payload_path),
            ]
        )
    return (
        f"{FEED_FIELD}:\n"
        f"  payload: '{base64.b64encode(payload).decode('ascii')}'\n"
        f"  signature: '{base64.b64encode(signature).decode('ascii')}'\n"
    )


def _payload_command(args: argparse.Namespace) -> None:
    args.output.write_bytes(
        build_payload(
            version=args.version,
            arch=args.arch,
            fmt=args.format,
            file_name=args.file_name,
            sha512=args.sha512,
            size=args.size,
            public_key=args.public_key,
        )
    )


def _assemble_command(args: argparse.Namespace) -> None:
    args.output.write_text(
        feed_fragment(args.payload.read_bytes(), args.signature.read_bytes(), args.public_key),
        encoding="ascii",
    )


def _kms_sign_command(args: argparse.Namespace) -> None:
    payload = args.payload.read_bytes()
    digest = hashlib.sha256(payload).digest()
    signature = _signer.kms_sign_digest(
        args.key_arn, _signer.public_key_der(args.public_key), digest
    )
    args.output.write_text(feed_fragment(payload, signature, args.public_key), encoding="ascii")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    payload = sub.add_parser("payload", help="write the canonical signed payload")
    payload.add_argument("--version", required=True)
    payload.add_argument("--arch", choices=ARCHES, required=True)
    payload.add_argument("--format", choices=FORMATS, required=True)
    payload.add_argument("--file-name", required=True)
    payload.add_argument("--sha512", required=True)
    payload.add_argument("--size", type=int, required=True)
    payload.add_argument("--public-key", type=Path, required=True)
    payload.add_argument("--output", type=Path, required=True)
    payload.set_defaults(handler=_payload_command)

    for name, helptext in (
        ("kms-sign", "sign the payload with the KMS release key and write the feed lines"),
        ("assemble", "verify a detached signature and write the feed lines"),
    ):
        cmd = sub.add_parser(name, help=helptext)
        cmd.add_argument("--payload", type=Path, required=True)
        cmd.add_argument("--public-key", type=Path, required=True)
        cmd.add_argument("--output", type=Path, required=True)
        if name == "kms-sign":
            cmd.add_argument("--key-arn", required=True)
            cmd.set_defaults(handler=_kms_sign_command)
        else:
            cmd.add_argument("--signature", type=Path, required=True)
            cmd.set_defaults(handler=_assemble_command)
    return parser


def main() -> int:
    args = _parser().parse_args()
    try:
        args.handler(args)
    except (ManifestError, OSError) as exc:
        print(f"desktop-linux-manifest: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
