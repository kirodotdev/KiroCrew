"""Updating an install that takes everything from the signed CLI bundle.

``cli.sh --bundle`` records ``python-mode = bundle``. Such an install contacts only
the download host: its version pointer is ``latest-cli-bundle-<tag>.json``, whose
signed payload names the platform wheel and one archive with every dependency wheel
(``packaging/build-cli-bundle.sh``), and pip installs from that archive with no
index. Nothing here falls back to another host.

shortcut: the update keeps the Python the install has, and the bundle's wheels are
for the 3.12 series; when the pinned series moves, an update must unpack the new
Python too. Until then pip refuses the build and the old version keeps running.
"""

from __future__ import annotations

import os
import re
import shutil
import tarfile
from pathlib import Path

from kiro_crew import extras as _extras
from kiro_crew.extras import dist_name
from kiro_crew.platform.wheel_engine_contract import (
    _SHA256_RE,
    _WHEEL_FETCH_TIMEOUT_SECS,
    ApplyCancel,
    WheelUpdateError,
)
from kiro_crew.platform.wheel_engine_extras import MEMORY_INDEX_EXTRA
from kiro_crew.platform.wheel_engine_transfer import _download_to_file
from kiro_crew.platform_compat import trusted_system_bin

BUNDLE_SCHEMA = "kirocrew-cli-bundle-manifest-v1"
#: The signed fields a bundle manifest has beside the CLI manifest's.
BUNDLE_FIELDS = frozenset({"bundle_sha256", "bundle_size", "bundle_url", "wheel_size"})
_SIZE_RE = re.compile(r"[1-9][0-9]{0,8}\Z")
_WHEEL_NAME_RE = re.compile(r"wheels/([A-Za-z0-9][A-Za-z0-9_.+-]*\.whl)\Z")
#: What a bundle update needs beside the running tree: the new venv, with the engine.
_MIN_FREE_BYTES = 1300 * 1024 * 1024


def check_fields(payload: dict[str, str], *, artifact_base: str, tag: str) -> None:
    """Refuse a manifest whose bundle fields are malformed or name another archive."""
    version = payload["version"]
    name = f"kirocrew-bundle-{version}-{tag}.tar.gz"
    if payload["bundle_url"] != f"{artifact_base}/cli/{payload['channel']}/{version}/{name}":
        raise WheelUpdateError("manifest bundle_url is not the canonical artifact URL")
    if not _SHA256_RE.fullmatch(payload["bundle_sha256"]):
        raise WheelUpdateError("manifest bundle_sha256 fails validation")
    if not _SIZE_RE.fullmatch(payload["bundle_size"]):
        raise WheelUpdateError("manifest bundle_size fails validation")


def _unpack(archive: Path, dest: Path) -> tuple[Path, Path]:
    """Copy the dependency wheels and their lock out of *archive*: ``(wheels, lock)``.

    Only regular files with those exact names are written, each under a name checked
    here, so no other member (a link, a device, a path that leaves *dest*) is ever
    created.
    """
    wheels, lock = dest / "wheels", dest / "requirements.txt"
    wheels.mkdir(parents=True)
    try:
        with tarfile.open(archive, "r:gz") as tar:
            for member in tar:
                match = _WHEEL_NAME_RE.match(member.name)
                if member.name != "requirements.txt" and match is None:
                    continue
                source = tar.extractfile(member) if member.isreg() else None
                if source is None:
                    raise WheelUpdateError(f"the bundle's {member.name} is not a regular file")
                target = lock if match is None else wheels / match.group(1)
                with source, target.open("xb") as out:
                    shutil.copyfileobj(source, out)
    except (OSError, EOFError, tarfile.TarError) as exc:
        raise WheelUpdateError(f"could not unpack the bundle: {exc}") from exc
    if not lock.is_file():
        raise WheelUpdateError("the bundle has no requirements.txt")
    return wheels, lock


def _refuse_other_extras(extras: tuple[str, ...], lock: Path) -> None:
    held = {dist_name(line) for line in lock.read_text(encoding="utf-8").splitlines() if line}
    for extra in extras:
        lacking = sorted({dist_name(r) for r in _extras.requirements_for_extra(extra)} - held)
        if lacking:
            raise WheelUpdateError(
                f"this install has the optional extra {extra}, and the bundle does not hold "
                f"{', '.join(lacking)}. Uninstall {', '.join(lacking)} from the running install "
                "to update without it"
            )


def pip_env_prefix() -> list[str]:
    env = trusted_system_bin("env")
    if env is None:
        raise WheelUpdateError("bundle update requires env in a trusted system directory")
    return [env, f"PIP_CONFIG_FILE={os.devnull}"]


def pip_arguments(
    payload: dict[str, str],
    wheel_path: Path,
    workdir: Path,
    distribution: str,
    extras: tuple[str, ...],
    *,
    venv_parent: Path,
    cancel: ApplyCancel | None = None,
) -> list[str]:
    """Download and unpack the signed bundle; return what ``pip install`` takes.

    ``--isolated`` ignores user settings. The caller also sets ``PIP_CONFIG_FILE``
    to the null device so system and venv configuration cannot add remote links.
    """
    archive = workdir / "bundle.tar.gz"
    size = int(payload["bundle_size"])
    # The staging directory holds the archive and, beside it, the wheels it carries.
    for where, needed in ((venv_parent, _MIN_FREE_BYTES), (workdir, 2 * size)):
        free = shutil.disk_usage(where).free
        if free < needed:
            raise WheelUpdateError(
                f"not enough free disk space in {where} for a bundle update "
                f"({free >> 20} MiB free, {needed >> 20} MiB required)"
            )
    _download_to_file(
        payload["bundle_url"],
        archive,
        size,
        _WHEEL_FETCH_TIMEOUT_SECS,
        payload["bundle_sha256"],
        cancel=cancel,
    )
    if archive.stat().st_size != size:
        raise WheelUpdateError("bundle size does not match the signed manifest")
    wheels, lock = _unpack(archive, workdir / "bundle")
    archive.unlink()
    _refuse_other_extras(extras, lock)
    with lock.open("a", encoding="utf-8") as out:
        out.write(
            f"{distribution}[{MEMORY_INDEX_EXTRA}]=={payload['version']}"
            f" --hash=sha256:{payload['sha256']}\n"
        )
    return [
        "--isolated",
        "install",
        "--quiet",
        "--no-index",
        "--find-links",
        str(wheels),
        "--find-links",
        str(wheel_path.parent),
        "--only-binary=:all:",
        "--require-hashes",
        "-r",
        str(lock),
    ]
