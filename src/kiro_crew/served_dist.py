"""Where the dashboard bundle the gateway serves lives on disk.

Every install keeps it inside the package, at ``kiro_crew/static/dist``, except
the universal macOS app. That app carries two complete backends (arm64 and
x64), and the bundle is the same bytes for both, so ``packaging/build-desktop.sh``
stages it once, as plain files, at ``Resources/backend-dist/dashboard-dist`` and
leaves ``static/dist`` out of both backends. It saves one copy of the bundle in
the update zip, which must stay under 1 GiB (``docs/build/desktop-app.md``).

The shared copy is used only when the package is the desktop bundle's own (its
path runs through ``backend-dist``) and has no ``static/dist`` of its own, so a
source checkout, a wheel and every single-arch app resolve exactly as before.
The Electron shell names the shared copy in :data:`BUNDLED_DASHBOARD_DIST_ENV`; a backend started from a
terminal (the ``~/.local/bin/kirocrew`` shim) finds the same directory beside
its own backend tree.
"""

from __future__ import annotations

import os
from pathlib import Path

#: Exported by the Electron shell when a universal build staged the shared copy
#: (``website/electron/gateway-env.js``, ``bundledDashboardDistEnvironment``).
#: ``sandbox`` seals the directory it names (``sandbox_tiers``).
BUNDLED_DASHBOARD_DIST_ENV = "KIROCREW_BUNDLED_DASHBOARD_DIST_DIR"

#: The packaging layer's directory name for the shared bundle (build-desktop.sh,
#: ``stage_dashboard_dist``) and for the bundled-runtime root, which must match
#: ``platform_compat_runtime.BUNDLED_BACKEND_DIST_DIRNAME`` (a test pins both).
SHARED_DIST_DIRNAME = "dashboard-dist"
BACKEND_DIST_DIRNAME = "backend-dist"

_PACKAGE_DIR = Path(__file__).resolve().parent


def shared_dist_dir(package_dir: Path = _PACKAGE_DIR) -> Path | None:
    """The universal macOS app's shared dashboard bundle, or ``None`` on any other install."""
    # lexists: a source checkout's dev link counts even while its target is unbuilt.
    if os.path.lexists(package_dir / "static" / "dist"):
        return None
    parts = package_dir.parts
    if BACKEND_DIST_DIRNAME not in parts:
        return None
    root = Path(*parts[: len(parts) - parts[::-1].index(BACKEND_DIST_DIRNAME)])
    candidates = [root / SHARED_DIST_DIRNAME]
    named = os.environ.get(BUNDLED_DASHBOARD_DIST_ENV, "").strip()
    if named and os.path.isabs(named):
        candidates.insert(0, Path(named))
    for candidate in candidates:
        if (candidate / "index.html").is_file():
            return candidate
    return None


def dist_dir(package_dir: Path = _PACKAGE_DIR) -> Path:
    """The dashboard bundle directory the gateway serves (it may not exist yet)."""
    return shared_dist_dir(package_dir) or package_dir / "static" / "dist"
