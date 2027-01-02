"""An app's record and manifest, each parsed once per pass over the installed apps.

A gateway start asks about every app again and again: who it is, whether it is on, what
it declares. Inside such a pass (``spec_rebuild_memo.one_rebuild``) an ask looks at the
file again and parses it only when it is not the file parsed before
(``build_reuse.reuse_file``), so a record another process writes meanwhile is read.
Outside such a pass every ask reads. The owner's disable is not kept here: it is a file
of its own in the protected store, and each reader of a record looks for it.
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kiro_crew.build_reuse import APP_MANIFEST, APP_RECORD, file_identity, reuse_file

if TYPE_CHECKING:
    from kiro_crew.apps.manifest import AppManifest


def record_json(path: Path) -> Any:
    """The decoded ``installed.json`` at *path*, for a reader that changes nothing in it."""
    return reuse_file(
        APP_RECORD,
        path,
        lambda: json.loads(path.read_text(encoding="utf-8")),
        weight=lambda _: 1024,
    )


def manifest_at(path: Path) -> AppManifest:
    """The manifest at *path*, for a reader that changes nothing in it."""
    # Deferred: each MCP helper loads this module, and most parse no manifest.
    from kiro_crew.apps.manifest import AppManifest  # noqa: PLC0415

    return reuse_file(
        APP_MANIFEST, path, lambda: AppManifest.from_json_file(path), weight=lambda _: 4096
    )


def may_declare(app_name: str, key: str) -> bool:
    """Whether *app_name*'s ``app.json`` may hold *key*, a name of ASCII letters.

    For a scan that looks for the few apps with one declaration: parsing a manifest whole
    is most of what such a scan costs. False only when the file's bytes hold neither the
    name nor a JSON escape that could spell it; a file that cannot be read may hold it.
    Only a ``\\u00XX`` escape can spell an ASCII character, so a file that escapes only
    other text (a dash, an accented letter) is not parsed for it.
    """
    # The owner, not the facade: a helper's config-key scan asks this of every app.
    from kiro_crew.apps.manager_records import APP_MANIFEST_FILENAME, app_dir
    from kiro_crew.atomic_write import read_bytes_with_retry

    try:
        raw = read_bytes_with_retry(app_dir(app_name) / APP_MANIFEST_FILENAME)
    except (OSError, ValueError):
        return True
    return key.encode("ascii") in raw or b"\\u00" in raw


def installed_apps_state() -> dict[str, tuple[object, ...]]:
    """Per installed app, a value that stays equal only while its record, manifest and
    disable do.

    Three looks per app and no read, for a pass that has to know whether what it derived
    from them still holds. A file reached through a link, whose own identity says nothing
    about the content, equals nothing.
    """
    from kiro_crew.apps.manager import (
        APP_MANIFEST_FILENAME,
        INSTALLED_META_FILENAME,
        _recorded_app_names,
        apps_dir,
    )
    from kiro_crew.apps.protected_app_state import APP_DISABLED_KIND
    from kiro_crew.member_records import named_records_dir

    root = apps_dir()
    disabled = named_records_dir(APP_DISABLED_KIND)

    def look(path: str) -> object:
        identity = file_identity(path)
        return object() if identity is not None and stat.S_ISLNK(identity[-1]) else identity

    return {
        name: (
            look(os.path.join(root, name, INSTALLED_META_FILENAME)),
            look(os.path.join(root, name, APP_MANIFEST_FILENAME)),
            look(os.path.join(disabled, name)),
        )
        for name in _recorded_app_names(root)
    }
