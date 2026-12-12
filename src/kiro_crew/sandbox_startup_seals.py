"""The gateway's provisioned-accelerator prefix, sealed read-only to children.

``<data home>/gateway-site`` is where the gateway unpacks hash-verified wheels and
imports from. The gateway's own ``site-packages``, ``pyvenv.cfg`` and entry scripts
stay writable to sandboxed steps (Dev Fleet Pull + Build, console-script repair and
``pip install`` into the venv keep working); what the gateway imports from the
provisioned prefix is protected by the pinned hashes at promote time and by the
manifest check at start-up (:mod:`kiro_crew.provisioning_wheels`).
The resolver names only what exists now, in both spellings. One of the owners
``kiro_crew.sandbox`` is carved into: every name here stays readable and patchable as
``kiro_crew.sandbox.<name>``.
"""

from __future__ import annotations

import functools
import os


@functools.lru_cache(maxsize=1)
def _resolved_gateway_site_targets() -> tuple[str, ...]:
    """The gateway-owned provisioning prefix, sealed read-only for every sandboxed child.

    ``<data home>/gateway-site`` (:func:`kiro_crew.sandbox_site_prefix.gateway_site_prefix`)
    is where the gateway unpacks hash-verified wheels and imports from, so a sandboxed
    child must not be able to write it. Sealed exactly like the ``site-packages``
    directories, on the same read-only floor, at every tier. Both spellings, and only
    when the directory exists (the start-of-process hook creates it, so it is present
    before any spawn). Computed once: the data home does not move under a running
    gateway. Never raises.
    """
    try:
        from kiro_crew.sandbox_site_prefix import gateway_site_prefix

        prefix = os.path.normpath(str(gateway_site_prefix()))
    except Exception:
        return ()
    spellings: list[str] = []
    try:
        # The gateway owns this root; create it so the rule covers it from the first
        # spawn even if the start-up hook could not.
        os.makedirs(prefix, mode=0o700, exist_ok=True)
    except OSError:
        pass
    try:
        if not os.path.isdir(prefix):
            return ()
    except OSError:
        return ()
    spellings.append(prefix)
    try:
        real = os.path.realpath(prefix)
    except (OSError, ValueError):
        real = prefix
    if real != prefix and os.path.isdir(real):
        spellings.append(real)
    return tuple(dict.fromkeys(spellings))
