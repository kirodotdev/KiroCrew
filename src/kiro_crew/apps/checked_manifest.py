"""The ``app.json`` an install or an update checked is the one it puts in place.

Nothing locks an app's source folder while it is copied, so a process still
writing there (a child an install script left running, an editor) can change
``app.json`` between the read every check is made on and the copy the app then
runs from. Each copying install path reads the bytes once with
:func:`read_bytes`, validates them (``manager_tree._validate_manifest``) and
decides on the manifest parsed from them, and asks :func:`copied_refusal` of
its copy before anything names it: ``install_app`` (the App Store, a change
card, a local folder, the CLI, a marketplace zip, a plugin import) and
``update_app``. A caller that checked the whole tree (a plugin import) also
sends its digest, and :func:`copied_tree_changed` compares the copy's. A
self-managed registration copies nothing:
``register_external_app`` writes the manifest it was handed and checked, so a
later change in the app's checkout never reaches the record.
"""

from __future__ import annotations

from pathlib import Path

from kiro_crew.atomic_write import read_bytes_with_retry

#: The past tense and the retry verb each copying path's refusal names.
_WORDS = {"install": ("installed", "Install"), "update": ("updated", "Update")}


def read_bytes(manifest_path: Path) -> bytes | None:
    """The bytes at *manifest_path*, or ``None`` when no file is there."""
    if not manifest_path.is_file():
        return None
    try:
        return read_bytes_with_retry(manifest_path)
    except FileNotFoundError:
        return None


def copied_refusal(copied_manifest: Path, checked: bytes, action: str) -> str | None:
    """The refusal for a copy whose manifest at *copied_manifest* is not *checked*.

    ``None`` when the copy holds the bytes the checks read. *action* is
    ``"install"`` or ``"update"``, the step the refusal says did nothing.
    """
    if read_bytes_with_retry(copied_manifest) == checked:
        return None
    done, again = _WORDS[action]
    return (
        f"{copied_manifest.name} changed while the app was being copied; "
        f"nothing was {done}. {again} it again"
    )


class TreeChanged(ValueError):
    """An install's copy is not the tree its caller checked (``expected_tree``)."""

    def __init__(self) -> None:
        super().__init__("the app's files changed after they were checked; nothing was installed")


def copied_tree_changed(copied_root: Path, expected_tree: str) -> bool:
    """Whether the copy at *copied_root* is not the tree whose digest is *expected_tree*.

    The digest is ``plugin_import_checks.install_digest``: a plugin import's caller
    takes it on the converted folder, which any process can write until the copy. A
    copy that cannot be read whole (an entry changed while it was read) is not that
    tree either.
    """
    from kiro_crew.apps.plugin_import_checks import install_digest

    try:
        return install_digest(copied_root) != expected_tree
    except OSError:
        return True
