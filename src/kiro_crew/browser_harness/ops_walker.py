"""The page-side walker the ``browser`` ops evaluate, as JavaScript source.

``browser_harness.ops`` imports these names and stays their import path: its own
functions read ``WALKER_SOURCE`` from its module globals, so a patch on ``ops``
reaches every call it builds.
"""

from __future__ import annotations

from pathlib import Path

WALKER_PATH = Path(__file__).with_name("snapshot_walker.js")

#: What a space on either side of means nothing in JavaScript, outside a string.
_TIGHT = "=== !== == != && || ? < > <= >= + *".split()


def _tight(line: str) -> str:
    """*line* without those spaces, unless it may hold a regular expression, a comment, an
    escape or a string in another quote: then as it is."""
    if any(mark in line for mark in "/'`\\"):
        return line
    parts = line.split('"')  # every other part is a string
    for i in range(0, len(parts), 2):
        for sign in _TIGHT:
            parts[i] = parts[i].replace(f" {sign} ", sign)
        parts[i] = parts[i].replace(", ", ",").replace(") {", "){").replace("; ", ";")
        for word in ("if", "for", "function"):
            parts[i] = parts[i].replace(f"{word} (", f"{word}(")
    return '"'.join(parts)


def load_script(path: Path) -> str:
    """The script at *path* as one JavaScript expression, without comment lines and idle
    white space.

    Every page call resends it as ONE line to the Harness daemon, which reads at most
    64 KiB per line (``test_browser_walker_ipc_line.py`` pins the margin).
    """
    lines = (line.strip() for line in path.read_text(encoding="utf-8").splitlines())
    source, last = "", "{"
    for line in lines:
        if line and not line.startswith("//"):
            # A line end beside one of these adds no semicolon; one after a comment stays.
            joined = "//" not in last and (last[-1] in "{;,(&|?:=" or line[0] in "})?:&|.")
            source += ("" if joined else "\n") + _tight(line)
            last = line
    return source


# Read once per process: the file ships in the package and never changes at runtime.
WALKER_SOURCE: str = load_script(WALKER_PATH)
