"""The Windows drive folders WSL appends to a Linux ``PATH``, and their removal.

WSL's ``appendWindowsPath`` puts the Windows ``PATH`` after the distro's, as
``/mnt/<drive>/...`` folders on a drvfs mount. drvfs marks every extensionless
file executable, so a Windows ``npx`` or ``npm`` wrapper, or the Windows VS Code
``code`` launcher, passes ``shutil.which`` and wins wherever no Linux copy comes
first. The gateway's PATH builders (:func:`kiro_crew.env.augmented_path`,
:func:`kiro_crew.env.node_augmented_path`, the MCP spec entries behind
:func:`kiro_crew.env.mcp_search_path`, and
:func:`kiro_crew.service.common.service_path`) drop them on a WSL host, so a
name resolves to a Linux program or to nothing. A full ``/mnt/c/...`` command
path still runs; only resolution by bare name changes.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

# shortcut: matches WSL's default automount root ``/mnt``; a distro whose
# ``/etc/wsl.conf`` sets another ``[automount] root`` keeps its drive entries.
_DRIVE_FOLDER = re.compile(r"/mnt/[A-Za-z](?:/|$)")


def without_windows_drives(entries: Iterable[str]) -> list[str]:
    """*entries* minus every ``/mnt/<drive>`` folder when this host is WSL.

    Off WSL the entries come back unchanged, in order, empty ones included.
    """
    # On use: sandbox_probe's import chain reaches modules that import env.
    from kiro_crew import sandbox_probe

    kept = list(entries)
    if not sandbox_probe.is_wsl():
        return kept
    return [e for e in kept if not _DRIVE_FOLDER.match(e)]
