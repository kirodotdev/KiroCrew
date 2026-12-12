"""Name the desktop app's staged KAS engine for a backend the app did not start.

The desktop build stages the pinned KAS engine beside the backend tree, under
``backend-dist/kas`` (``packaging/build-desktop.sh``, ``stage_kas_bundle``), and the
Electron shell names that root in :data:`constants.BUNDLED_KAS_DIR_ENV` for the
gateway it spawns (``website/electron/gateway-env.js``, ``bundledKasEnvironment``).
The same backend also starts with no shell around it: a headless Windows host runs
its gateway through the bundled ``kirocrew.cmd`` (``docs/guides/windows-install.md``,
"Running the gateway without the desktop app"), and every ``kirocrew`` command on
macOS goes through the bundle's own launcher. Without a name for the root there,
``kirocrew kas status`` and ``kirocrew doctor`` report the engine missing, and a
gateway on the bundle route downloads a second copy of it into the data home at its
first KAS session.

:func:`export_staged_kas_root` runs in the ``python -m kiro_crew`` prelude, which
every desktop launcher goes through, and names the root the way the shell does when
nothing has. The reader (``acp.kas_bundle``), the sandbox seal (``sandbox_tiers``)
and every child process then see one value, whoever started the backend.

Standard library and two constants only: this runs before the CLI is imported.
"""

from __future__ import annotations

import os
import sys
from collections.abc import MutableMapping
from pathlib import Path

from kiro_crew.constants import BUNDLED_KAS_DIR_ENV
from kiro_crew.platform_compat import BUNDLED_BACKEND_DIST_DIRNAME

#: The staged root's name under ``backend-dist`` (``BUNDLED_KAS_SUBDIR`` in
#: ``gateway-env.js``).
STAGED_KAS_DIRNAME = "kas"

#: The provenance file the build writes into the staged root, and the first thing
#: the shell reads there (``BUNDLED_KAS_VERSION_FILE`` in ``gateway-env.js``). A
#: build that staged no engine (``BUNDLE_KAS=0``) has none.
STAGED_KAS_VERSION_FILE = "BUNDLED-VERSION"


def staged_kas_root(executable: str | None = None) -> Path | None:
    """The engine root staged beside the bundled interpreter *executable*, or ``None``.

    *executable* defaults to :data:`sys.executable`. ``None`` when it is unknown
    (blank, so never the working directory), when it does not run from under a
    ``backend-dist`` directory (a source checkout, a pip or platform wheel install),
    or when the build staged no engine there. The path keeps the spelling the
    interpreter was started with, as the shell's export does; the seal adds the
    resolved form itself. Never raises.
    """
    exe_text = executable or sys.executable
    if not exe_text:
        return None
    exe = Path(os.path.abspath(exe_text))
    for parent in exe.parents:
        if parent.name != BUNDLED_BACKEND_DIST_DIRNAME:
            continue
        root = parent / STAGED_KAS_DIRNAME
        try:
            staged = (root / STAGED_KAS_VERSION_FILE).is_file()
        except OSError:
            staged = False
        return root if staged else None
    return None


def export_staged_kas_root(
    environ: MutableMapping[str, str] | None = None, executable: str | None = None
) -> None:
    """Name the staged engine root in :data:`BUNDLED_KAS_DIR_ENV` when nothing has.

    A value already set wins: the shell's export, a pod's, an operator's own. A
    whitespace-only value counts as unset, as ``acp.kas_bundle.bundled_kas_root``
    reads it. *environ* defaults to :data:`os.environ`. Never raises.
    """
    env = os.environ if environ is None else environ
    if env.get(BUNDLED_KAS_DIR_ENV, "").strip():
        return
    root = staged_kas_root(executable)
    if root is not None:
        env[BUNDLED_KAS_DIR_ENV] = str(root)
