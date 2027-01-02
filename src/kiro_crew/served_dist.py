"""Where the dashboard bundle the gateway serves lives on disk.

Every install keeps it inside the package, at ``kiro_crew/static/dist``, except
the universal macOS app. That app carries two complete backends (arm64 and
x64), and the bundle is the same bytes for both, so ``packaging/build-desktop.sh``
stages it once, as plain files, at ``Resources/backend-dist/dashboard-dist`` and
leaves ``static/dist`` out of both backends. It saves one copy of the bundle in
the update zip, which must stay under 1 GiB (``docs/build/desktop-app.md``).

The choice is lexical and never touches the disk, because it runs while the
gateway imports, before it serves anything: a package inside one of the universal
app's two backend trees (``backend-dist/kirocrew-backend-arm64`` or ``-x64``, the
names only a universal build uses) serves ``backend-dist/dashboard-dist``. Every
other install, a source checkout, a wheel and a single-arch app's one
``backend-dist/kirocrew-backend``, serves its package's ``static/dist`` as before.
A backend the desktop shell starts and one started from a terminal (the
``~/.local/bin/kirocrew`` shim) resolve the same copy.
"""

from __future__ import annotations

from pathlib import Path

#: The packaging layer's names (``packaging/build-desktop.sh``): the shared bundle,
#: the bundled-runtime root, which must match
#: ``platform_compat_bundle.BUNDLED_BACKEND_DIST_DIRNAME``, and the two backend
#: trees only a universal build stages. Tests pin every name here to the script.
SHARED_DIST_DIRNAME = "dashboard-dist"
BACKEND_DIST_DIRNAME = "backend-dist"
UNIVERSAL_BACKEND_DIRNAMES = frozenset({"kirocrew-backend-arm64", "kirocrew-backend-x64"})
#: The one backend tree of a single-arch build, under the same root.
SINGLE_ARCH_BACKEND_DIRNAME = "kirocrew-backend"

_PACKAGE_DIR = Path(__file__).resolve().parent


def shared_dist_dir(package_dir: Path = _PACKAGE_DIR) -> Path | None:
    """The universal macOS app's shared dashboard bundle, or ``None`` on any other install."""
    parts = package_dir.parts
    for i in range(len(parts) - 1):
        if parts[i] == BACKEND_DIST_DIRNAME and parts[i + 1] in UNIVERSAL_BACKEND_DIRNAMES:
            return Path(*parts[: i + 1]) / SHARED_DIST_DIRNAME
    return None


def dist_dir(package_dir: Path = _PACKAGE_DIR) -> Path:
    """The dashboard bundle directory the gateway serves (it may not exist yet)."""
    return shared_dist_dir(package_dir) or package_dir / "static" / "dist"
