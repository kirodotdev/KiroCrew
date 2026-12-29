"""The ``read`` op's html format: its page-side reader and what ``ops._read`` says of it.

The reader (``snapshot_walker_html.js``) is sent ONCE a document: :data:`INSTALL`
defines it in the walker's isolated world, and the walker's ``read`` takes it from
there for an html read. Every walker call resends the whole walker as one line to the
Harness daemon, which reads at most 64 KiB per line, so the walker has no room to
carry the reader as well (``test_browser_walker_ipc_line.py`` pins both lines).
"""

from __future__ import annotations

from pathlib import Path

from kiro_crew.browser_harness.ops_walker import load_script

HTML_PATH = Path(__file__).with_name("snapshot_walker_html.js")
#: Installs the reader in the document's walker world; read once per process.
INSTALL: str = load_script(HTML_PATH)
#: The walker's refusal for an html read in a document the reader is not installed in.
ABSENT = "html_absent"


def note(ref: object, skipped: int) -> str:
    """What an html read leaves out: the tree it serializes and *skipped* frames."""
    # The reader serializes one tree, no shadow root inside it, so no deep-root
    # count applies. A ref may lie in a same-origin frame or an open shadow root,
    # whose tree that is.
    if ref is None:
        scope = "html is the light DOM of the top document only: shadow roots and frame"
    else:
        scope = (
            "html is the markup under ref of the tree holding it, a same-origin frame's "
            "document or an open shadow root when ref is in one: nested shadow roots and other frame"
        )
    return (
        f"{scope} documents are not in it ({skipped} frame(s) left out); each text "
        "is left out and shown as \u2026: format text gives the words, and reads open "
        "shadow roots and same-origin frames"
    )
