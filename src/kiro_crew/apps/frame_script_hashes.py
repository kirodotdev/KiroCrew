"""The script hashes an app frame's ``srcdoc`` fallback needs in the dashboard's ``script-src``.

Behind an authenticating reverse proxy the dashboard sets the minted frame document as
the iframe's ``srcdoc`` (``apps/app_frame.py``). A srcdoc document inherits the
dashboard page's policy as well as carrying its own, and two inline scripts run in it:

- the frame document's nonce'd module, one fixed text per registered point
  (:func:`kiro_crew.apps.app_frame.frame_module_text`);
- the app's module, when its own import is refused and the runtime fetches it through
  the dashboard and runs it inline: the bytes the UI route serves plus a fixed suffix
  (:func:`kiro_crew.apps.app_frame.inline_module_text`).

The page's ``script-src`` has no ``'unsafe-inline'``, so it names both by hash. This
module publishes the ``'sha256-…'`` sources of both, for every enabled app's frame
entries, as the string the dashboard's ``script-src`` appends
(:func:`frame_script_src_extra`).

The scan runs wherever the frame origins are republished
(:func:`kiro_crew.apps.frame_sources.refresh_frame_sources` calls it): on update, enable,
disable and uninstall (an install leaves the app disabled), and on every hook-reconciler
tick, so an entry edited in place (a dev-mode app) is picked up on the next tick. The
reconciler's first scan runs when its task starts; until then nothing is published and a
fallback frame does not run. An app's
module is read through the UI route's own checks
(:func:`kiro_crew.apps.routes_static.served_ui_bytes`), so the bytes hashed are the bytes
the relay would fetch.

A hash admits nothing new: each covers an app's own UI module that ``script-src 'self'``
already lets the dashboard import by URL, plus a constant.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import threading

logger = logging.getLogger(__name__)


def script_hash(text: str) -> str:
    """The CSP ``'sha256-…'`` source of an inline script whose text is *text*."""
    digest = hashlib.sha256(text.encode("utf-8")).digest()
    return f"'sha256-{base64.b64encode(digest).decode('ascii')}'"


def served_text(data: bytes) -> str:
    """The text the frame runtime reads from *data* with ``Response.text()``.

    UTF-8 with a leading byte order mark dropped. shortcut: a malformed sequence is
    replaced as Python's decoder does, which can differ from a browser's count of
    U+FFFD; such a module's hash would not match. Upgrade if an app ships one.
    """
    return data.decode("utf-8", errors="replace").removeprefix("\ufeff")


def bootstrap_hashes() -> list[str]:
    """One hash per registered point: the frame document's own module."""
    # Deferred: app_frame imports aiohttp and the app manager.
    from kiro_crew.apps import app_frame  # noqa: PLC0415

    return sorted(
        {script_hash(app_frame.frame_module_text(p.script)) for p in app_frame._POINTS.values()}
    )


def app_module_hash(data: bytes) -> str:
    """The hash of the inline module the runtime makes from an app module's served *data*."""
    from kiro_crew.apps import app_frame  # noqa: PLC0415

    return script_hash(app_frame.inline_module_text(served_text(data)))


def _app_hashes(name: str) -> set[str]:
    """The hashes of *name*'s frame entries that a frame would be served for."""
    from kiro_crew.apps import app_frame  # noqa: PLC0415
    from kiro_crew.apps.manager import _read_installed, get_app_manifest  # noqa: PLC0415
    from kiro_crew.apps.routes import served_ui_bytes  # noqa: PLC0415

    # A disabled app is skipped before anything reads its manifest, as the frame
    # origin scan does; the resolver below makes the full check for the rest.
    unchecked = _read_installed(name, check_consent=False)
    if unchecked is None or not unchecked.enabled:
        return set()
    manifest = get_app_manifest(name)
    if manifest is None:
        return set()
    found: set[str] = set()
    for point in app_frame.registered_frame_points():
        for contribution in getattr(manifest.contributes, point, None) or ():
            point_id = getattr(contribution, "id", None)
            if not isinstance(point_id, str):
                continue
            # The mint's own resolver: enabled, declared, granted.
            entry = app_frame._point_entry(name, point, point_id)
            if entry is None:
                continue
            data = served_ui_bytes(entry[2], entry[0])
            if data is not None:
                found.add(app_module_hash(data))
    return found


def _scan() -> list[str]:
    from kiro_crew.apps.manager import _is_sidecar_entry, apps_dir  # noqa: PLC0415

    hashes: set[str] = set()
    root = apps_dir()
    if root.is_dir():
        for entry in root.iterdir():
            if _is_sidecar_entry(entry.name) or not entry.is_dir():
                continue
            try:
                hashes |= _app_hashes(entry.name)
            except Exception:  # noqa: BLE001 - one damaged app must not drop the others
                logger.warning("App %s: frame script hash scan failed", entry.name, exc_info=True)
    # The frame document's own module runs only in a frame an app's entry draws. With no
    # such entry the policy names no hash, as the staged start's page does before a scan.
    if hashes:
        hashes |= set(bootstrap_hashes())
    return sorted(hashes)


#: Serializes scan and publication, so an older scan never publishes over a newer one.
_lock = threading.Lock()
_published = ""


def frame_script_src_extra() -> str:
    """The published hashes as a ``script-src`` suffix (each preceded by a space)."""
    return _published


def refresh_frame_script_hashes() -> str:
    """Rescan and publish the hashes. Blocking disk I/O.

    A scan that fails as a whole publishes none (fail closed: a fallback frame then fails
    to run rather than the policy admitting a stale script) and logs it.
    """
    global _published
    with _lock:
        try:
            _published = "".join(f" {h}" for h in _scan())
        except Exception:  # noqa: BLE001 - fail closed
            _published = ""
            logger.warning("frame script hash scan failed", exc_info=True)
        return _published


__all__ = [
    "app_module_hash",
    "bootstrap_hashes",
    "frame_script_src_extra",
    "refresh_frame_script_hashes",
    "script_hash",
    "served_text",
]
