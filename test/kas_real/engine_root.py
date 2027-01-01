"""The real pinned KAS engine, launched through a test-only wrapper.

Two steps, both test-side only (nothing under ``src/`` changes):

1. ``install(root)`` lays the PINNED engine into an engines root, the way
   ``kirocrew kas install`` does: the published manifest must hash to the pin, and
   every artifact to the manifest. CLI: ``python engine_root.py install <root>``.
2. ``wrapper_root(...)`` writes a second engine root whose ``install.json`` names a
   ``node`` that is a shell script. It runs the real Node with the loopback guard
   (``loopback_only.cjs``) loaded, passes Crew's own argv through unchanged, and
   adds ``--endpoint`` and ``--control-plane-endpoint`` pointing at the loopback
   fake. A gateway reaches it through ``KIROCREW_BUNDLED_KAS_DIR`` with an empty
   data home, the seam ``kiro_crew.testing.fake_kas_engine`` already uses.

The wrapper lives in ``test/``, which no package ships, and refuses to be written
for any address that is not ``127.0.0.1``.
"""

from __future__ import annotations

import json
import shlex
import stat
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
GUARD = HERE / "loopback_only.cjs"
#: The CI job installs the engine in a step of its own and names the root here.
ENGINE_ROOT_ENV = "KIROCREW_KAS_REAL_ENGINE_ROOT"
#: The only addresses a wrapper may point the engine at.
LOOPBACK_PREFIX = "http://127.0.0.1:"
WRAPPER_NAME = "node-wrap"
ENGINE_LINK = "engine"


#: Install tries, and the pause between them. The job runs on every backend pull
#: request, so one CDN hiccup on a cache miss must not red someone else's PR.
INSTALL_TRIES = 3
INSTALL_PAUSE_SECS = 10.0
#: How the installer words a failed fetch (the manifest, then an artifact). Any
#: other refusal -- a hash or size mismatch above all -- is not retried.
DOWNLOAD_FAILURES = ("could not download the KAS engine", "HTTPS download failed")
#: A size refusal shares the download prefix; it is a refusal, not a hiccup.
NOT_RETRIED = ("body longer than",)


def install(root: Path):
    """Install this release's pinned engine under *root*; return the installed record."""
    from kiro_crew.acp import kas_bundle
    from kiro_crew.config.sections_agent_fields import KAS_BUNDLE_DEFAULT_URL

    root.mkdir(parents=True, exist_ok=True)
    return kas_bundle.install_pinned(KAS_BUNDLE_DEFAULT_URL, root=root)


def install_with_retries(root: Path, *, install_once=install, pause=time.sleep):
    """``install(root)``, tried again only when the download itself failed.

    shortcut: matches the installer's message text; switch to an error type if the
    installer ever grows one for a failed fetch.
    """
    from kiro_crew.acp.kas_bundle import KasBundleError

    for attempt in range(1, INSTALL_TRIES + 1):
        try:
            return install_once(root)
        except KasBundleError as exc:
            why = str(exc)
            hiccup = why.startswith(DOWNLOAD_FAILURES) and not any(n in why for n in NOT_RETRIED)
            if attempt == INSTALL_TRIES or not hiccup:
                raise
            print(f"install try {attempt} failed, retrying: {exc}", file=sys.stderr)
            pause(INSTALL_PAUSE_SECS)
    raise AssertionError("unreachable")


def installed(root: Path):
    """The pinned engine already under *root*, or ``None``."""
    from kiro_crew.acp import kas_bundle

    return kas_bundle.installed_bundle(root=root, version=kas_bundle.host_pin_version())


def _require_loopback(url: str) -> None:
    rest = url[len(LOOPBACK_PREFIX) :] if url.startswith(LOOPBACK_PREFIX) else ""
    if not rest or not rest.split("/", 1)[0].isdigit():
        raise ValueError(f"a test engine may only be pointed at {LOOPBACK_PREFIX}<port>: {url!r}")


def wrapper_script(
    node_bin: Path, service_url: str, net_log: Path, extra_ca: Path | None = None
) -> str:
    """The ``node`` the wrapper root names, as POSIX shell text.

    *extra_ca* is a certificate the engine trusts on top of its own (a scenario's
    loopback TLS listener).
    """
    _require_loopback(service_url)
    guard = shlex.quote(str(GUARD))
    trust = (
        f"NODE_EXTRA_CA_CERTS={shlex.quote(str(extra_ca))}; export NODE_EXTRA_CA_CERTS\n"
        if extra_ca is not None
        else ""
    )
    return (
        "#!/bin/sh\n"
        # Crew hands the engine its own cloud-config address; anything but loopback
        # means the run is not the one this test set up.
        'for arg in "$@"; do\n'
        '  case "$arg" in\n'
        f'    --cloud-config-endpoint=*) case "$arg" in --cloud-config-endpoint={LOOPBACK_PREFIX}*) ;; '
        '*) echo "kas-e2e: cloud config address is not loopback" >&2; exit 97;; esac;;\n'
        "  esac\n"
        "done\n"
        f"KAS_E2E_NET_LOG={shlex.quote(str(net_log))}; export KAS_E2E_NET_LOG\n"
        f'NODE_OPTIONS="--require {guard}${{NODE_OPTIONS:+ $NODE_OPTIONS}}"; export NODE_OPTIONS\n'
        f"{trust}"
        f'exec {shlex.quote(str(node_bin))} --require {guard} "$@" '
        f"--endpoint={shlex.quote(service_url)} "
        f"--control-plane-endpoint={shlex.quote(service_url)}\n"
    )


def wrapper_root(
    engine, dest: Path, service_url: str, net_log: Path, extra_ca: Path | None = None
) -> Path:
    """Write the wrapper engine root for *engine* (an installed record) under *dest*."""
    version_dir = dest / engine.version
    version_dir.mkdir(parents=True, exist_ok=True)
    link = version_dir / ENGINE_LINK
    if not link.exists():
        link.symlink_to(engine.root, target_is_directory=True)
    script = version_dir / WRAPPER_NAME
    script.write_text(
        wrapper_script(engine.node_bin, service_url, net_log, extra_ca), encoding="utf-8"
    )
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    record = {
        "acp_server": f"{ENGINE_LINK}/{engine.acp_server.relative_to(engine.root).as_posix()}",
        "node_bin": WRAPPER_NAME,
        "node_version": engine.node_version,
    }
    (version_dir / "install.json").write_text(json.dumps(record), encoding="utf-8")
    return dest


def main(argv: list[str]) -> int:
    if len(argv) != 3 or argv[1] != "install":
        print(f"usage: {argv[0]} install <engines root>", file=sys.stderr)
        return 2
    engine = install_with_retries(Path(argv[2]).resolve())
    print(f"installed {engine.version} at {engine.root}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
