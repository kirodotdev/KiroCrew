"""The script hashes an app frame's ``srcdoc`` fallback needs in the dashboard's ``script-src``.

Behind an authenticating reverse proxy the dashboard sets the minted frame document as
the iframe's ``srcdoc`` (``apps/app_frame.py``). A srcdoc document inherits the
dashboard page's policy as well as carrying its own, and two inline scripts run in it:

- the frame document's nonce'd module, one fixed text per registered point
  (:func:`kiro_crew.apps.app_frame.frame_module_text`);
- the app's module, when its own import is refused and the runtime fetches it through
  the dashboard and runs it inline: the bytes the UI route serves plus a fixed suffix
  (:func:`kiro_crew.apps.app_frame.inline_module_text`).

The page's ``script-src`` allows both today only through ``'unsafe-inline'``. These
functions compute the ``'sha256-…'`` source of each, so the policy can name them once
``'unsafe-inline'`` is gone.

shortcut: computed, not yet published. A hash or nonce in a ``script-src`` makes browsers
ignore ``'unsafe-inline'`` there, so adding these to today's policy would block every other
inline script that policy still allows. The change that removes ``'unsafe-inline'`` from
the dashboard's ``script-src`` publishes them, beside the policy that reads them.

A hash admits nothing new: each covers an app's own UI module that ``script-src 'self'``
already lets the dashboard import by URL, plus a constant.
"""

from __future__ import annotations

import base64
import hashlib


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


__all__ = [
    "app_module_hash",
    "bootstrap_hashes",
    "script_hash",
    "served_text",
]
