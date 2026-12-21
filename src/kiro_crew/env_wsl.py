"""The Windows drive folders WSL appends to a Linux ``PATH``, and their removal.

WSL's ``appendWindowsPath`` puts the Windows ``PATH`` after the distro's, as
``/mnt/<drive>/...`` folders on a drvfs mount. drvfs marks every extensionless
file executable, so a Windows ``npx`` or ``npm`` wrapper, or the Windows VS Code
``code`` launcher, passes ``shutil.which`` and wins wherever no Linux copy comes
first. On a WSL host the Node tool resolver
(:func:`kiro_crew.env.node_augmented_path`) and the part of an MCP server's
search and start PATH taken from the gateway's own PATH
(:func:`kiro_crew.env.gateway_spec_path`, :func:`kiro_crew.env.mcp_search_path`,
:func:`kiro_crew.env.mcp_runtime_path`) drop them, so ``npx`` resolves to a
Linux program or to nothing. The agent shell's PATH
(:func:`kiro_crew.env.augmented_path`), the service unit's PATH, a spec's own
``env.PATH`` entries and contributed MCP dirs keep them, so a Windows tool such
as ``code`` or ``powershell.exe`` still runs by name there.
"""

from __future__ import annotations

import os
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


def without_windows_drives_path(path: str) -> str:
    """:func:`without_windows_drives` over one ``os.pathsep``-joined *path*."""
    return os.pathsep.join(without_windows_drives(path.split(os.pathsep)))
