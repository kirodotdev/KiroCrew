"""Clearing the memory consent an earlier app under the same name left behind.

A new registration starts with no consent: ``_clear_earlier_memory_consent`` removes
what an earlier, since-removed app of that name was granted, before the install
registers anything.
"""

from __future__ import annotations

import asyncio


async def _clear_earlier_memory_consent(name: str) -> str:
    """Remove memory consent an earlier app under *name* left, off the loop; the refusal.

    Only for a new registration (no install record there): an update keeps its consent,
    and so does a record that is there but does not read, which ``register_external_app``
    refuses before anything changes. A worker may wait for the consent lock, where the
    loop could only try it once; ``register_external_app`` then finds nothing left to clear.
    """

    def clear() -> None:
        from kiro_crew.apps.manager import (
            INSTALLED_META_FILENAME,
            _read_installed,
            _record_absent,
            app_dir,
        )
        from kiro_crew.memory_provider.consent import revoke_app

        record = app_dir(name) / INSTALLED_META_FILENAME
        if _record_absent(record) and _read_installed(name) is None:
            revoke_app(name)

    try:
        await asyncio.to_thread(clear)
    except (OSError, ValueError) as exc:
        return f"could not clear earlier memory consent for {name!r}: {exc}"
    return ""
