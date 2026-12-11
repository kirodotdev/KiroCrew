"""The ``'sha256-…'`` sources the dashboard's ``script-src`` needs for a page it serves.

The shell (``index.html``) and the app windows are build files with inline scripts:
the boot-failure watcher, the pre-paint settings and the import map, among others.
The dashboard's ``script-src`` has no ``'unsafe-inline'``, so it names each of these
scripts by hash, computed from the exact text served. A build that rewrites a file
(an edition's branding) is covered the same way. A nonce would not fit: the shell's
body must not vary per request (see ``handlers.core.index``).

A handler that serves such a page stores the hashes on its response under
:data:`INLINE_SCRIPT_HASHES`, and ``_apply_security_headers`` appends them to the
policy's ``script-src``.
"""

from __future__ import annotations

import functools
import re

from kiro_crew.apps.frame_script_hashes import script_hash

#: Where a handler stores the hashes of the page it returns. A plain string:
#: ``web.ResponseKey`` is newer than the aiohttp 3.9 the package allows.
INLINE_SCRIPT_HASHES = "kirocrew_inline_script_hashes"

# shortcut: a pattern, not an HTML tokenizer. It reads the build's own files, whose
# script elements are plain. A script it misreads gets no hash and is blocked, never
# admitted. Use a tokenizer if a served page ever puts "<!--" inside a script.
_INLINE_SCRIPT = re.compile(
    r"<script\b(?![^>]*\bsrc\s*=)[^>]*>(.*?)</script[\s/>]", re.IGNORECASE | re.DOTALL
)


@functools.lru_cache(maxsize=16)
def inline_script_hashes(html: str) -> tuple[str, ...]:
    """The source of each inline script in *html*, in document order, each once.

    A script with a ``src`` runs from its URL, which ``'self'`` governs, so it has none.
    """
    found: dict[str, None] = {}
    for match in _INLINE_SCRIPT.finditer(html):
        # The browser hashes the text its HTML parser produced: CRLF and CR read as
        # LF, and NUL in script text as U+FFFD.
        text = match.group(1).replace("\r\n", "\n").replace("\r", "\n").replace("\0", "\ufffd")
        found[script_hash(text)] = None
    return tuple(found)


__all__ = ["INLINE_SCRIPT_HASHES", "inline_script_hashes"]
