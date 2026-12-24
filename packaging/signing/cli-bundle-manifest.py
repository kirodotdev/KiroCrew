#!/usr/bin/env python3
"""Build the signed manifest of a CLI bundle (a Python and every dependency wheel).

A bundle belongs to one published platform wheel, so its manifest is that
wheel's own signed manifest plus the bundle's URL, sha256 and size: one signed
file names both downloads and they cannot be mixed across releases. It is a
separate file because released clients refuse any field they do not know in
``latest-cli*.json``, and it has its own schema, so neither kind of file is ever
accepted as the other. Every value is a string, as in the CLI manifest.

The signing plumbing is ``cli-manifest.py``'s, loaded by path the way
``desktop-linux-manifest.py`` loads it: one key, one algorithm, one KMS flow.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import importlib.util
import json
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

SCHEMA = "kirocrew-cli-bundle-manifest-v1"
#: The platform wheels a bundle is built for.
BUNDLE_TAGS = ("manylinux_2_28_x86_64", "manylinux_2_28_aarch64")


def bundle_filename(version: str, tag: str) -> str:
    return f"kirocrew-bundle-{version}-{tag}.tar.gz"


def _check_signature(payload: bytes, signature: bytes, public_key: Path) -> None:
    if not signature or len(signature) > _signer.MAX_SIGNATURE_BYTES:
        raise ManifestError("CLI bundle manifest signature has an invalid size")
    with tempfile.TemporaryDirectory(prefix="kirocrew-bundle-manifest-") as temporary:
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


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_wheel(
    manifest_path: Path,
    wheel: Path,
    *,
    channel: str,
    version: str,
    tag: str,
    artifact_base: str,
    public_key: Path,
) -> dict[str, str]:
    """The signed payload of the platform wheel *wheel*, or :class:`ManifestError`.

    Checks the signature against *public_key*, that the manifest names this
    channel, version and tag on *artifact_base*, and *wheel*'s own sha256.
    """
    if tag not in BUNDLE_TAGS:
        raise ManifestError(f"no CLI bundle is built for {tag!r}")
    manifest = _signer._load_json(manifest_path)
    try:
        signature = base64.b64decode(manifest.pop("signature"), validate=True)
    except (KeyError, TypeError, ValueError) as exc:
        raise ManifestError("wheel manifest has no valid signature field") from exc
    payload: dict[str, str] = _signer._validate_signed_payload(manifest)
    if payload["key_id"] != _signer.public_key_id(public_key):
        raise ManifestError("wheel manifest does not name the pinned public key")
    _check_signature(_signer.canonical_json(payload), signature, public_key)
    name = _signer.wheel_filename(channel, version, tag)
    if payload["wheel_url"] != f"{artifact_base}/cli/{channel}/{version}/{name}":
        raise ManifestError("wheel manifest does not name the requested wheel")
    if _sha256(wheel) != payload["sha256"]:
        raise ManifestError("wheel sha256 does not match its signed manifest")
    return payload


def build_payload(
    wheel_payload: dict[str, str],
    wheel: Path,
    bundle: Path,
    *,
    bundle_sha256: str,
    tag: str,
    artifact_base: str,
) -> bytes:
    """The canonical bytes to sign for *bundle*.

    *bundle_sha256* is the digest the build job reported after its install gate;
    a file with any other digest is refused here, before anything is signed.
    """
    if _sha256(bundle) != bundle_sha256:
        raise ManifestError("bundle sha256 is not the one the install gate passed")
    version, channel = wheel_payload["version"], wheel_payload["channel"]
    name = bundle_filename(version, tag)
    if bundle.name != name:
        raise ManifestError(f"bundle file must be named {name}")
    payload = {
        **wheel_payload,
        "schema": SCHEMA,
        "wheel_size": str(wheel.stat().st_size),
        "bundle_url": f"{artifact_base}/cli/{channel}/{version}/{name}",
        "bundle_sha256": bundle_sha256,
        "bundle_size": str(bundle.stat().st_size),
    }
    return _signer.canonical_json(payload)


def envelope(payload: bytes, signature: bytes, public_key: Path) -> bytes:
    """The manifest file for *payload*, after OpenSSL verifies *signature* over it."""
    _check_signature(payload, signature, public_key)
    manifest = json.loads(payload)
    manifest["signature"] = base64.b64encode(signature).decode("ascii")
    return (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode("ascii")


def _verified(args: argparse.Namespace) -> dict[str, str]:
    return verify_wheel(
        args.wheel_manifest,
        args.wheel,
        channel=args.channel,
        version=args.version,
        tag=args.tag,
        artifact_base=args.artifact_base,
        public_key=args.public_key,
    )


def _verify_wheel_command(args: argparse.Namespace) -> None:
    payload = _verified(args)
    print(f"verified: {args.wheel.name} signed by {payload['key_id']}")


def _payload_command(args: argparse.Namespace) -> None:
    args.output.write_bytes(
        build_payload(
            _verified(args),
            args.wheel,
            args.bundle,
            bundle_sha256=args.bundle_sha256,
            tag=args.tag,
            artifact_base=args.artifact_base,
        )
    )


def _kms_sign_command(args: argparse.Namespace) -> None:
    payload = args.payload.read_bytes()
    manifest = _signer._load_json(args.payload)
    if manifest.get("schema") != SCHEMA or _signer.canonical_json(manifest) != payload:
        raise ManifestError("the payload to sign is not a canonical CLI bundle manifest")
    signature = _signer.kms_sign_digest(
        args.key_arn, _signer.public_key_der(args.public_key), hashlib.sha256(payload).digest()
    )
    args.output.write_bytes(envelope(payload, signature, args.public_key))


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    verify = sub.add_parser("verify-wheel", help="check a published wheel and its signed manifest")
    verify.set_defaults(handler=_verify_wheel_command)
    payload = sub.add_parser("payload", help="write the canonical payload to sign")
    payload.add_argument("--bundle", type=Path, required=True)
    payload.add_argument("--bundle-sha256", required=True)
    payload.add_argument("--output", type=Path, required=True)
    payload.set_defaults(handler=_payload_command)
    for cmd in (verify, payload):
        cmd.add_argument("--wheel-manifest", type=Path, required=True)
        cmd.add_argument("--wheel", type=Path, required=True)
        cmd.add_argument("--channel", choices=_signer.CHANNELS, required=True)
        cmd.add_argument("--version", required=True)
        cmd.add_argument("--tag", choices=BUNDLE_TAGS, required=True)
        cmd.add_argument("--artifact-base", required=True)
        cmd.add_argument("--public-key", type=Path, required=True)

    sign = sub.add_parser("kms-sign", help="sign the payload with the KMS release key")
    sign.add_argument("--payload", type=Path, required=True)
    sign.add_argument("--key-arn", required=True)
    sign.add_argument("--public-key", type=Path, required=True)
    sign.add_argument("--output", type=Path, required=True)
    sign.set_defaults(handler=_kms_sign_command)
    return parser


def main() -> int:
    args = _parser().parse_args()
    try:
        args.handler(args)
    except (ManifestError, OSError) as exc:
        print(f"cli-bundle-manifest: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
