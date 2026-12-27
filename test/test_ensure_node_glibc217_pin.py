"""The glibc-217 Node install must trust a sha256 recorded in the repo.

``_install_glibc217_node`` downloads the tarball and ``SHASUMS256.txt`` from the
same unofficial-builds host. Checking one against the other catches corruption
but not a substituted pair, so ``ensure-node.sh`` records the tarball's sha256
and refuses anything else. These tests run the real function with ``curl``
replaced by a stub that serves local files (no network) and check that a
consistent tampered pair is refused, that a tarball matching the pin installs,
that both downloads are https-only, and that every asset the function can
select has a recorded pin.
"""

from __future__ import annotations

import hashlib
import io
import os
import re
import subprocess
import tarfile
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from kiro_crew.testing.wait import FALLBACK_TIMEOUT_SECS

REPO_ROOT = Path(__file__).resolve().parents[1]
ENSURE_NODE = REPO_ROOT / "ensure-node.sh"
TARBALL = "node-v{ver}-linux-x64-glibc-217"

pytestmark = pytest.mark.skipif(os.name == "nt", reason="POSIX shell script")

# Serves the tarball or the manifest by URL and logs each argv line.
_CURL_STUB = """#!/bin/sh
printf '%s\\n' "$*" >> "{log}"
out=""; url=""
while [ $# -gt 0 ]; do
    case "$1" in
        -o) out="$2"; shift 2 ;;
        http*) url="$1"; shift ;;
        *) shift ;;
    esac
done
case "$url" in
    */SHASUMS256.txt) cp "{manifest}" "$out" ;;
    *.tar.gz) cp "{tarball}" "$out" ;;
    *) exit 22 ;;
esac
"""

_UNAME_STUB = """#!/bin/sh
[ "$1" = "-m" ] && {{ echo x86_64; exit 0; }}
exec "{real}" "$@"
"""


def _script_text() -> str:
    return ENSURE_NODE.read_text(encoding="utf-8")


def _functions_prefix() -> str:
    """The script's settings and functions, without its top-level run."""
    text = _script_text()
    head, sep, _ = text.partition("\nPLATFORM=$(_get_platform)\n")
    assert sep, "ensure-node.sh layout changed: no PLATFORM=$(_get_platform) line"
    return head + "\n"


def _version() -> str:
    m = re.search(r"^GLIBC217_VERSION=(\S+)$", _script_text(), re.MULTILINE)
    assert m, "GLIBC217_VERSION not found"
    return m.group(1)


def _make_tarball(path: Path, top: str, label: str) -> str:
    """A node tarball whose bin/node answers -v and prints *label*; returns sha256."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        files = {
            "bin/node": f'#!/bin/sh\n[ "$1" = "-v" ] && {{ echo v24.19.0; exit 0; }}\necho {label}\n',
            "bin/npm": "#!/bin/sh\nexit 0\n",
        }
        for name, body in files.items():
            data = body.encode("utf-8")
            info = tarfile.TarInfo(f"{top}/{name}")
            info.size = len(data)
            info.mode = 0o755
            tar.addfile(info, io.BytesIO(data))
    path.write_bytes(buf.getvalue())
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _run_install(
    tmp_path: Path, *, listed: str | None = None, pin_served: bool = False
) -> tuple[subprocess.CompletedProcess[str], Path, Path]:
    """Run _install_glibc217_node against stubbed downloads.

    *listed* is the manifest's hash for the tarball (default: the tarball's own
    hash, a consistent pair). *pin_served* sets the script's pin, after it is
    sourced, to the hash of the tarball the stub serves (default: keep the real
    pin). The pin is taken from that one file, never from a second build, whose
    gzip header would carry another timestamp.
    """
    top = TARBALL.format(ver=_version())
    tarball = tmp_path / "served.tar.gz"
    actual = _make_tarball(tarball, top, "TAMPERED-NODE-RAN")
    manifest = tmp_path / "SHASUMS256.txt"
    manifest.write_text(f"{listed or actual}  {top}.tar.gz\n", encoding="utf-8")

    stubs = tmp_path / "stubs"
    stubs.mkdir()
    log = tmp_path / "curl.log"
    curl = stubs / "curl"
    curl.write_text(
        _CURL_STUB.format(log=log, manifest=manifest, tarball=tarball), encoding="utf-8"
    )
    curl.chmod(0o755)
    real_uname = next(p for p in ("/usr/bin/uname", "/bin/uname") if Path(p).exists())
    uname = stubs / "uname"
    uname.write_text(_UNAME_STUB.format(real=real_uname), encoding="utf-8")
    uname.chmod(0o755)

    prefix = tmp_path / "ensure-node-functions.sh"
    prefix.write_text(_functions_prefix(), encoding="utf-8")
    home = tmp_path / "crew"
    driver = f'. "{prefix}"\n'
    if pin_served:
        driver += f'GLIBC217_SHA256_LINUX_X64="{actual}"\n'
    driver += "_install_glibc217_node\n"
    env = {
        "PATH": f"{stubs}:{os.environ.get('PATH', '/usr/bin:/bin')}",
        "HOME": str(tmp_path),
        "KIROCREW_HOME": str(home),
        "TMPDIR": str(tmp_path),
    }
    proc = subprocess.run(
        ["bash", "-c", driver],
        check=False,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    return proc, home / "node-glibc217", log


def test_consistent_tampered_pair_is_refused(tmp_path: Path) -> None:
    proc, dest, _ = _run_install(tmp_path)
    assert proc.returncode != 0, proc.stdout + proc.stderr
    assert "Checksum verification failed" in proc.stdout
    assert not (dest / "bin" / "node").exists()
    assert not list(dest.parent.glob("node-glibc217.incoming.*"))


def test_tarball_matching_the_pin_installs(tmp_path: Path) -> None:
    proc, dest, _ = _run_install(tmp_path, pin_served=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    out = subprocess.run(
        [str(dest / "bin" / "node")],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=FALLBACK_TIMEOUT_SECS,
    )
    assert out.stdout.strip() == "TAMPERED-NODE-RAN"
    assert (dest / "bin" / "npm").exists()


def test_manifest_that_disagrees_with_the_pin_is_refused(tmp_path: Path) -> None:
    proc, dest, _ = _run_install(tmp_path, pin_served=True, listed="0" * 64)
    assert proc.returncode != 0, proc.stdout + proc.stderr
    assert not (dest / "bin" / "node").exists()


def test_tarball_that_differs_from_the_pin_is_refused_when_the_manifest_lists_the_pin(
    tmp_path: Path,
) -> None:
    # The manifest agrees with the recorded pin, but the served bytes are other
    # ones: only the tarball-against-pin comparison can refuse this.
    m = re.search(r'^GLIBC217_SHA256_LINUX_X64="([0-9a-f]{64})"$', _script_text(), re.MULTILINE)
    assert m, "no sha256 pin recorded for the linux-x64 glibc-217 tarball"
    proc, dest, _ = _run_install(tmp_path, listed=m.group(1))
    assert proc.returncode != 0, proc.stdout + proc.stderr
    assert "Checksum verification failed" in proc.stdout
    assert not (dest / "bin" / "node").exists()


def test_both_downloads_are_https_only(tmp_path: Path) -> None:
    proc, _, log = _run_install(tmp_path, pin_served=True)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    calls = log.read_text(encoding="utf-8").splitlines()
    assert len(calls) == 2, calls
    for argv in calls:
        assert "--proto =https" in argv, argv
        assert "--proto-redir =https" in argv, argv
        url = urlsplit(next(t for t in argv.split() if t.startswith("http")))
        assert (url.scheme, url.hostname) == ("https", "unofficial-builds.nodejs.org"), argv


def test_every_selectable_glibc217_asset_has_a_pin() -> None:
    text = _script_text()
    body = text.split("_install_glibc217_node() {", 1)[1].split("\n}\n", 1)[0]
    # The function selects exactly one asset: x86_64 only, linux-x64-glibc-217.
    assert '[ "$arch" != "x86_64" ]' in body
    assets = set(re.findall(r'tarball="(node-v\$\{ver\}-linux-[a-z0-9]+-glibc-217)"', body))
    assert assets == {"node-v${ver}-linux-x64-glibc-217"}
    m = re.search(r'^GLIBC217_SHA256_LINUX_X64="([0-9a-f]{64})"$', text, re.MULTILINE)
    assert m, "no sha256 pin recorded for the linux-x64 glibc-217 tarball"
    assert 'pin="$GLIBC217_SHA256_LINUX_X64"' in body
