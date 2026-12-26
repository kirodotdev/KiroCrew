"""Whether this process runs on the interpreter the desktop app carries.

One of the owners ``kiro_crew.platform_compat`` is split into: every name here stays
readable and patchable as ``kiro_crew.platform_compat.<name>``. It imports nothing the
interpreter has not loaded already, because ``kiro_crew.boot_image`` asks it before the
image can serve any module.
"""

from __future__ import annotations

import os
import sys

#: Directory name the desktop build stages the bundled python-build-standalone
#: runtime under (``Resources/backend-dist/`` inside the app bundle). The packaging
#: layer decides it: electron-builder's ``extraResources`` mapping in
#: ``website/electron/package.json`` and the staging steps in
#: ``packaging/build-desktop.sh``. ``test/test_platform_compat_pinned_tools.py`` pins
#: them together, so a packaging rename breaks a test instead of a runtime guarantee.
BUNDLED_BACKEND_DIST_DIRNAME: str = "backend-dist"


def is_bundled_interpreter() -> bool:
    """Return True when this process runs on the desktop app's bundled interpreter.

    Contract: the desktop build ships a python-build-standalone runtime inside
    the application bundle, always under a ``backend-dist`` path component
    (see :data:`BUNDLED_BACKEND_DIST_DIRNAME`). On macOS that bundle is
    code-signed, so a write into the interpreter's tree, such as ``pip install``
    into its site-packages, invalidates the signature and breaks later launches
    and updates, and every app update discards the write anyway. Callers use this
    predicate to refuse such writes loudly.

    This is the ONE place the packaging layout's directory name is interpreted
    at runtime; never re-inline the sentinel at a call site.
    """
    return BUNDLED_BACKEND_DIST_DIRNAME in os.path.realpath(sys.executable).split(os.sep)
