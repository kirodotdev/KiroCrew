"""The release lane signs the nested Ask app under Contents/Applications.

The Ask app is a regular .app nested in the desktop app so Spotlight indexes
it. `generate-manifest.py` signs it as one bundle entry under its own
identifier (the containing app's id plus `.ask`) with the empty Ask app
entitlements, and its layout tripwire still refuses anything else under
Contents/Applications.
"""

from __future__ import annotations

import importlib.util
import json
import os
import pathlib
import plistlib
import struct
import subprocess
import sys

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
SIGNING = REPO_ROOT / "packaging" / "signing"
GENERATOR = SIGNING / "generate-manifest.py"

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the signing lane runs on macOS")

APP_ID = "dev.kiro.crew.example"
ASK_ENTITLEMENTS = {"entitlements_path": "SIGNING_METADATA/AskApp.entitlements"}
MACHO = struct.pack(">I", 0xFEEDFACF) + struct.pack(">I", 0x0100000C) + b"\x00" * 64


@pytest.fixture(scope="module")
def generator():
    spec = importlib.util.spec_from_file_location("generate_manifest_ask_app", GENERATOR)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _plist(path: pathlib.Path, ident: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(plistlib.dumps({"CFBundleIdentifier": ident}))


def _app(tmp_path: pathlib.Path, *, ask_id: "str | None" = APP_ID + ".ask") -> pathlib.Path:
    app = tmp_path / "KiroCrew.app"
    _plist(app / "Contents" / "Info.plist", APP_ID)
    main = app / "Contents" / "MacOS" / "KiroCrew"  # brand-ok: productName
    main.parent.mkdir(parents=True)
    main.write_bytes(MACHO)
    ask = app / "Contents" / "Applications" / "Ask Kiro Crew.app"
    if ask_id is not None:
        _plist(ask / "Contents" / "Info.plist", ask_id)
    exe = ask / "Contents" / "MacOS" / "Ask"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(MACHO)
    return app


def test_the_ask_app_is_one_bundle_entry_under_its_own_id(generator, tmp_path):
    app = _app(tmp_path)

    entries = generator.collect_shell_entries(str(app))

    assert entries == {
        "Contents/Applications/Ask Kiro Crew.app": {
            "full_identifier": APP_ID + ".ask",
            "signing_args": ASK_ENTITLEMENTS,
        }
    }
    # Its executable is signed by that bundle entry, not listed on its own.
    assert (
        "Contents/Applications/Ask Kiro Crew.app/Contents/MacOS/Ask"
        not in generator.collect_entries(str(app), APP_ID)
    )


def test_a_nested_app_with_no_identifier_fails_the_sign(generator, tmp_path):
    app = _app(tmp_path, ask_id=None)

    with pytest.raises(RuntimeError, match="Contents/Applications/Ask Kiro Crew.app"):
        generator.collect_shell_entries(str(app))


def test_the_nested_app_executable_is_an_understood_layout(generator, tmp_path):
    app = _app(tmp_path)

    assert generator.validate_layout(generator.collect_all_machos(str(app))) == []


@pytest.mark.parametrize(
    "rel",
    [
        "Contents/Applications/loose-tool",
        "Contents/Applications/Ask Kiro Crew.app/Contents/Resources/helper",
        "Contents/Applications/Ask Kiro Crew.app/Contents/Frameworks/Inner.app/Contents/MacOS/Inner",
        "Contents/Applications/Tools/Other.app/Contents/MacOS/Other",
    ],
)
def test_anything_else_under_contents_applications_is_refused(generator, rel):
    errors = generator.validate_layout([rel])

    assert len(errors) == 1
    assert rel in errors[0]
    assert "Contents/Applications" in errors[0]


def test_the_manifest_lists_the_ask_app_with_its_empty_entitlements(tmp_path):
    app = _app(tmp_path)
    env = dict(
        os.environ,
        SIGNER_ACCESS_ROLE_ARN="arn:example:role",
        SIGNING_BUCKET="example-bucket",
        INPUT_KEY="in.tar.gz",
        OUTPUT_KEY="out.zip",
    )

    result = subprocess.run(
        [sys.executable, str(GENERATOR), str(SIGNING / "manifest-template.json"), str(app)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    requirements = json.loads(result.stdout)["manifest"]["app"]["embedded_requirements"]
    assert requirements["Contents/Applications/Ask Kiro Crew.app"] == {
        "full_identifier": APP_ID + ".ask",
        "signing_args": ASK_ENTITLEMENTS,
    }


def test_sign_sh_ships_the_entitlements_file_the_entry_names():
    """The entry names SIGNING_METADATA/AskApp.entitlements, so the package must carry it."""
    script = (SIGNING / "sign.sh").read_text(encoding="utf-8")

    copy = (
        'cp "$SCRIPT_DIR/AskApp.entitlements" "$PACKAGE_DIR/SIGNING_METADATA/AskApp.entitlements"'
    )
    assert copy in [line.strip() for line in script.splitlines()]
    assert (SIGNING / "AskApp.entitlements").is_file()
