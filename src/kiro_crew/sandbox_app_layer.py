"""What an app's own agent adds to one spawn's sandbox plan (``acp.launch_app_masks``).

:class:`AppLayer` travels from ``sandbox_wrap.wrap_argv`` to the plan host
(``sandbox_argv._live_plan_host``): single files to hide, and, when the app declares
``agentWritableDirs``, the folders left writable while :func:`readonly_roots` are made
read-only through the layer ``agent.sandbox_readonly_paths`` already uses. Every other
spawn carries :data:`NO_APP_LAYER`, which adds nothing.
"""

from __future__ import annotations

import os
from typing import NamedTuple

from kiro_crew import platform_compat


class AppLayer(NamedTuple):
    """Files to hide, and the only writable folders (``None``: writes are unchanged)."""

    hidden_files: tuple[str, ...] = ()
    write_dirs: tuple[str, ...] | None = None

    def readonly_roots(self) -> tuple[str, ...]:
        """The folders made read-only for this spawn: none without ``write_dirs``.

        The home folder and ``platform_compat.SHARED_TEMP_DIRS`` (``/tmp`` and ``/var/tmp``),
        the places this user can write.
        shortcut: ``/dev/shm`` and ``/run/user/<uid>`` stay writable, since the Linux
        launcher builds its masks there (the plan refuses them); seal them after the
        masks if an app needs that.
        """
        if self.write_dirs is None:
            return ()
        roots = (os.path.expanduser("~"), *platform_compat.SHARED_TEMP_DIRS)
        return tuple(dict.fromkeys(os.path.realpath(r) for r in roots if os.path.isdir(r)))


NO_APP_LAYER = AppLayer()
