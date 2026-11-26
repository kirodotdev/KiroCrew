"""The page-side walker the ``browser`` ops evaluate, as JavaScript source.

``browser_harness.ops`` imports these names and stays their import path: its own
functions read ``WALKER_SOURCE`` and ``WALKER_HTML_SOURCE`` from its module
globals, so a patch on ``ops`` reaches every call it builds.
"""

from __future__ import annotations

from pathlib import Path

WALKER_PATH = Path(__file__).with_name("snapshot_walker.js")
#: The ``read`` op's html half, spliced into the walker at :data:`WALKER_INCLUDE`
#: only for an html read (:data:`WALKER_HTML_SOURCE`).
WALKER_HTML_PATH = Path(__file__).with_name("snapshot_walker_html.js")
WALKER_INCLUDE = "// @include snapshot_walker_html.js"


def _load_walker(html: bool = False) -> str:
    """The walker as one JavaScript expression, without its comment lines or indents.

    With *html*, :data:`WALKER_HTML_PATH` is spliced in at :data:`WALKER_INCLUDE`
    first, so its functions share the walker's closure. Every page call resends the
    result as ONE line to the Harness daemon, which reads at most 64 KiB per line
    (``test_browser_walker_ipc_line.py`` pins the margin), so only an html read
    carries that half.
    """
    walker = WALKER_PATH.read_text(encoding="utf-8")
    if html:
        walker = walker.replace(WALKER_INCLUDE, WALKER_HTML_PATH.read_text(encoding="utf-8"), 1)
    lines = (line.strip() for line in walker.splitlines())
    return "\n".join(line for line in lines if line and not line.startswith("//"))


# Read once per process: the file ships in the package and never changes at runtime.
WALKER_SOURCE: str = _load_walker()
#: The walker with the html half, for ``read`` with ``format`` ``html`` alone.
WALKER_HTML_SOURCE: str = _load_walker(html=True)
