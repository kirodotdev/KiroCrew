"""What an app's own agent adds to one spawn's sandbox plan (``acp.launch_app_masks``).

:class:`AppLayer` travels from ``sandbox_wrap.wrap_argv`` to the plan host
(``sandbox_argv._live_plan_host``): single files and sockets to hide, and, when the app
declares ``agentWritableDirs``, the folders left writable while :func:`readonly_roots`
are made read-only through the layer ``agent.sandbox_readonly_paths`` already uses.
Every other spawn carries :data:`NO_APP_LAYER`, which adds nothing.
"""

from __future__ import annotations

import os
from typing import Callable, Iterable, NamedTuple

from kiro_crew import platform_compat


class AppLayer(NamedTuple):
    """Files and sockets to hide, and the only writable folders (``None``: unchanged)."""

    hidden_files: tuple[str, ...] = ()
    write_dirs: tuple[str, ...] | None = None
    hidden_sockets: tuple[str, ...] = ()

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

    def socket_patterns(self) -> tuple[str, ...]:
        """Seatbelt connect denies for :attr:`hidden_sockets`, in both spellings."""
        from kiro_crew.sandbox_plan import ere_literal

        spellings = (s for p in self.hidden_sockets for s in (p, os.path.realpath(p)))
        return tuple(f"^{ere_literal(s)}$" for s in dict.fromkeys(spellings))


NO_APP_LAYER = AppLayer()


def joint_write_layer(
    layer: AppLayer,
    exceptions: tuple[str, ...],
    *,
    held: Callable[[str, Iterable[str]], bool],
    operator_roots: tuple[str, ...],
    app_roots: tuple[str, ...],
    windows: tuple[str, ...] = (),
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    """``(operator exceptions, app write folders, scratch windows)`` both policies allow.

    The operator's read-only layer and the app's ``agentWritableDirs`` are two policies,
    and a folder is writable only where both allow it: an operator exception under the
    app's read-only roots stays only inside a folder the app lists, and a folder the app
    lists stays only outside every operator read-only entry (*operator_roots*) or inside
    one of its exceptions. A listed folder never re-opens the app's code (*app_roots*).
    The session's scratch *windows* under the app's read-only roots that the operator
    allows are returned in both spellings, for the Seatbelt plan, whose home-wide write
    deny would otherwise cover them. *held* is the plan host's containment test.
    """
    if layer.write_dirs is None:
        return exceptions, (), ()
    roots = layer.readonly_roots()
    operator_open = tuple(e for e in exceptions if os.path.isabs(e))

    def operator_allows(path: str) -> bool:
        return not held(path, operator_roots) or held(path, operator_open)

    kept = tuple(
        e
        for e in exceptions
        if not os.path.isabs(e) or not held(e, roots) or held(e, layer.write_dirs)
    )
    writes = tuple(w for w in layer.write_dirs if not held(w, app_roots) and operator_allows(w))
    opened = (
        spelling
        for w in windows
        if os.path.isabs(w) and held(w, roots) and operator_allows(w)
        for spelling in (os.path.normpath(w), os.path.realpath(w))
    )
    return kept, writes, tuple(dict.fromkeys(opened))
