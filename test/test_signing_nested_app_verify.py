"""The release lane verifies the nested Ask app on its own.

`codesign --verify --deep --strict` on the desktop app does not treat
Contents/Applications as a place for nested code, so it passes an app whose
nested Ask app is unsigned or carries entitlements.
`packaging/signing/verify-nested-apps.sh` checks each nested app, and
`sign.sh` fails the job on it as it does on the outer app's verify. The local
lane's twin is `website/electron/scripts/mac-sign.js`.
"""

from __future__ import annotations

import os
import pathlib
import plistlib
import shutil
import subprocess
import sys

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
SIGNING = REPO_ROOT / "packaging" / "signing"
HELPER = SIGNING / "verify-nested-apps.sh"
SIGN_SH = SIGNING / "sign.sh"

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="the signing lane runs bash on macOS"
)

# Records its arguments; `--verify` fails for an app named in FAKE_UNSIGNED,
# and `-d --entitlements` prints the file FAKE_DIR/entitlements/<app name>.
FAKE_CODESIGN = r"""#!/usr/bin/env bash
printf 'codesign %s\n' "$*" >> "$FAKE_DIR/calls"
target="${!#}"
name="$(basename "$target")"
case " $* " in
  *" --verify "*)
    case ",${FAKE_UNSIGNED:-}," in *",$name,"*) echo "$target: code object is not signed at all" >&2; exit 1 ;; esac
    exit 0 ;;
  *" --entitlements "*)
    [ -f "$FAKE_DIR/entitlements/$name" ] && cat "$FAKE_DIR/entitlements/$name"
    exit 0 ;;
esac
exit 0
"""

# `plutil -convert json -o - -` for an XML plist on stdin; fails on anything else.
FAKE_PLUTIL = r"""#!/usr/bin/env bash
printf 'plutil %s\n' "$*" >> "$FAKE_DIR/calls"
exec __PYTHON__ -c 'import json, plistlib, sys; sys.stdout.write(json.dumps(plistlib.loads(sys.stdin.buffer.read()), separators=(",", ":")))'
"""

FAKE_SPCTL = r"""#!/usr/bin/env bash
printf 'spctl %s\n' "$*" >> "$FAKE_DIR/calls"
exit "${FAKE_SPCTL_RC:-0}"
"""

EMPTY = plistlib.dumps({})
JIT = plistlib.dumps({"com.apple.security.cs.allow-jit": True})


def _app(tmp_path: pathlib.Path, *nested: str) -> pathlib.Path:
    app = tmp_path / "Kiro Crew.app"  # brand-ok: productName
    (app / "Contents" / "MacOS").mkdir(parents=True)
    for name in nested:
        (app / "Contents" / "Applications" / name / "Contents").mkdir(parents=True)
    return app


def _run(tmp_path: pathlib.Path, script: str, app: pathlib.Path, *, entitlements=None, **env: str):
    fake = tmp_path / "fake"
    bin_dir = fake / "bin"
    bin_dir.mkdir(parents=True)
    for name, body in {
        "codesign": FAKE_CODESIGN,
        "plutil": FAKE_PLUTIL.replace("__PYTHON__", sys.executable),
        "spctl": FAKE_SPCTL,
    }.items():
        (bin_dir / name).write_text(body, encoding="utf-8")
        (bin_dir / name).chmod(0o755)
    (fake / "entitlements").mkdir()
    for name, data in (entitlements or {}).items():
        (fake / "entitlements" / name).write_bytes(data)
    (fake / "calls").write_text("", encoding="utf-8")
    done = subprocess.run(
        ["bash", "-c", f'set -euo pipefail\n. "$HELPER"\n{script} "$APP"'],
        cwd=tmp_path,
        capture_output=True,
        encoding="utf-8",
        timeout=60,  # flake-ok: bounds a hung child process, not a test boundary
        env={
            **os.environ,
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "HELPER": str(HELPER),
            "APP": str(app),
            "FAKE_DIR": str(fake),
            **env,
        },
    )
    calls = (fake / "calls").read_text(encoding="utf-8").splitlines()
    return done, calls


def test_each_nested_app_is_verified_strictly_and_read_for_entitlements(tmp_path):
    app = _app(tmp_path, "Ask Kiro Crew.app", "Other.app")
    (app / "Contents" / "Applications" / "notes.txt").write_text("not an app", encoding="utf-8")

    done, calls = _run(
        tmp_path, "verify_nested_apps", app, entitlements={"Ask Kiro Crew.app": EMPTY}
    )

    assert done.returncode == 0, done.stderr
    nested = app / "Contents" / "Applications"
    assert calls == [
        f"codesign --verify --strict -vv {nested / 'Ask Kiro Crew.app'}",
        f"codesign -d --entitlements - --xml {nested / 'Ask Kiro Crew.app'}",
        "plutil -convert json -o - -",
        f"codesign --verify --strict -vv {nested / 'Other.app'}",
        f"codesign -d --entitlements - --xml {nested / 'Other.app'}",
    ]


def test_an_app_with_no_nested_app_passes_without_a_check(tmp_path):
    app = _app(tmp_path)

    done, calls = _run(tmp_path, "verify_nested_apps", app)

    assert done.returncode == 0, done.stderr
    assert calls == []


def test_an_unsigned_nested_app_is_refused(tmp_path):
    app = _app(tmp_path, "Ask Kiro Crew.app")

    done, _ = _run(tmp_path, "verify_nested_apps", app, FAKE_UNSIGNED="Ask Kiro Crew.app")

    assert done.returncode != 0
    assert "fails codesign --verify --strict" in done.stderr
    assert "Ask Kiro Crew.app" in done.stderr


def test_a_nested_app_with_entitlements_is_refused(tmp_path):
    app = _app(tmp_path, "Ask Kiro Crew.app")

    done, _ = _run(tmp_path, "verify_nested_apps", app, entitlements={"Ask Kiro Crew.app": JIT})

    assert done.returncode != 0
    assert "carries entitlements" in done.stderr
    assert "allow-jit" in done.stderr


def test_entitlements_that_cannot_be_parsed_are_refused(tmp_path):
    app = _app(tmp_path, "Ask Kiro Crew.app")

    done, _ = _run(
        tmp_path, "verify_nested_apps", app, entitlements={"Ask Kiro Crew.app": b"[Dict]\n"}
    )

    assert done.returncode != 0
    assert "cannot parse" in done.stderr


def test_a_nested_assessment_failure_only_warns(tmp_path):
    app = _app(tmp_path, "Ask Kiro Crew.app")

    done, calls = _run(tmp_path, "assess_nested_apps", app, FAKE_SPCTL_RC="3")

    assert done.returncode == 0, done.stderr
    assert calls == [
        f"spctl --assess --type execute -vv {app / 'Contents' / 'Applications' / 'Ask Kiro Crew.app'}"
    ]
    assert "WARNING" in done.stderr


def test_sign_sh_fails_the_job_on_a_nested_app_as_on_the_outer_one():
    script = SIGN_SH.read_text(encoding="utf-8")
    assert 'source "$SCRIPT_DIR/verify-nested-apps.sh"' in script
    outer = script.index('codesign --verify --deep --strict "$VERIFY_APP"')
    nested = script.index('verify_nested_apps "$VERIFY_APP"', outer)
    assert script.index("exit 6", nested) < script.index(
        'spctl --assess --type execute "$VERIFY_APP"', nested
    )
    assert script.index('assess_nested_apps "$VERIFY_APP"') > nested


# The real tools, on a Mac: an ad hoc signature stands in for Developer ID.
HAS_CODESIGN = sys.platform == "darwin" and all(shutil.which(t) for t in ("codesign", "plutil"))


def _bundle(path: pathlib.Path, ident: str) -> pathlib.Path:
    (path / "Contents" / "MacOS").mkdir(parents=True)
    shutil.copy("/usr/bin/true", path / "Contents" / "MacOS" / "Ask")
    (path / "Contents" / "Info.plist").write_bytes(
        plistlib.dumps(
            {
                "CFBundleIdentifier": ident,
                "CFBundleExecutable": "Ask",
                "CFBundlePackageType": "APPL",
            }
        )
    )
    return path


def _codesign(tmp_path: pathlib.Path, *args: str) -> None:
    subprocess.run(
        ["codesign", *args],
        cwd=tmp_path,
        check=True,
        capture_output=True,
        timeout=60,  # flake-ok: bounds a hung child process, not a test boundary
    )


def _real(tmp_path: pathlib.Path, app: pathlib.Path):
    return subprocess.run(
        ["bash", "-c", '. "$HELPER"\nverify_nested_apps "$APP"'],
        cwd=tmp_path,
        capture_output=True,
        encoding="utf-8",
        timeout=60,  # flake-ok: bounds a hung child process, not a test boundary
        env={**os.environ, "HELPER": str(HELPER), "APP": str(app)},
    )


@pytest.mark.skipif(not HAS_CODESIGN, reason="needs macOS codesign")
@pytest.mark.parametrize(
    ("entitlements", "signed", "passes"),
    [(EMPTY, True, True), (None, True, True), (JIT, True, False), (None, False, False)],
    ids=["empty-dict", "none", "jit", "unsigned"],
)
def test_the_real_codesign_answers_as_the_check_expects(tmp_path, entitlements, signed, passes):
    app = _app(tmp_path)
    ask = _bundle(
        app / "Contents" / "Applications" / "Ask Kiro Crew.app", "dev.kiro.crew.example.ask"
    )
    exe = ask / "Contents" / "MacOS" / "Ask"
    _codesign(tmp_path, "--remove-signature", str(exe))
    if signed:
        args = ["--force", "-s", "-"]
        if entitlements is not None:
            plist = tmp_path / "ask.entitlements"
            plist.write_bytes(entitlements)
            args += ["--entitlements", str(plist)]
        _codesign(tmp_path, *args, str(ask))

    done = _real(tmp_path, app)

    assert (done.returncode == 0) is passes, done.stderr
