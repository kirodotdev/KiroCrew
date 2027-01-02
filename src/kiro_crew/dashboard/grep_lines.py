"""A case-insensitive regex line filter with a wall-clock bound the loop survives.

``spawn_status``'s ``grep`` is a model-written regex run over a whole transcript.
CPython's ``re`` engine holds the GIL for an entire ``search``, so a catastrophic
backtrack in a worker thread (``asyncio.to_thread``) stalls the event loop as surely
as one on the loop, and nothing can cancel it. The match therefore runs in a
short-lived child process that is killed at the bound, as
``validation_parts.json_schema_args._bounded_pattern_search`` does for a schema
``pattern``: the calling thread only waits on the pipe, which releases the GIL.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

#: Wall-clock bound on one filter, child start included.
GREP_TIMEOUT_SECS = 5.0

#: All the child keeps of the gateway's environment: what an interpreter may need to
#: start, and to read its input as it does today. ``PATH`` and ``SYSTEMROOT`` are how
#: Windows finds its libraries; the loader paths are how a build with a shared
#: libpython is found; the locale names set the child's text encoding. Everything
#: else the gateway carries is withheld: the child reads stdin, writes stdout and
#: imports ``json``, ``re`` and ``sys``.
_CHILD_ENV_KEEP = (
    "PATH",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "SYSTEMROOT",
    "LD_LIBRARY_PATH",
    "DYLD_LIBRARY_PATH",
    "DYLD_FALLBACK_LIBRARY_PATH",
)

GREP_TIMEOUT_ERROR = "grep timed out; try a simpler pattern"

#: Reads ``{"p": pattern, "l": lines}`` and writes the indexes of the matching lines.
_CHILD_SRC = (
    "import json,re,sys\n"
    "d=json.loads(sys.stdin.buffer.read())\n"
    "p=re.compile(d['p'],re.IGNORECASE)\n"
    "sys.stdout.write(json.dumps([i for i,s in enumerate(d['l']) if p.search(s)]))\n"
)


def grep_line_indexes(pattern: str, lines: list[str]) -> tuple[list[int], str]:
    """Indexes of *lines* that *pattern* matches, case-insensitively, and an error.

    The error is ``""`` on success. On timeout or a child that fails it is the text
    to show the caller, and the index list is empty. The caller compiles *pattern*
    first, so an invalid regex keeps its own message.

    The child starts ``-I -S``: ``-I`` alone still imports ``site``, which runs every
    ``.pth`` line and ``sitecustomize`` in site-packages. Its environment is
    :data:`_CHILD_ENV_KEEP` and nothing else.
    """
    if not lines:
        return [], ""
    try:
        proc = subprocess.run(  # noqa: S603 -- fixed argv, own interpreter
            [sys.executable, "-I", "-S", "-c", _CHILD_SRC],
            input=json.dumps({"p": pattern, "l": lines}).encode("utf-8"),
            capture_output=True,
            timeout=GREP_TIMEOUT_SECS,
            env={name: os.environ[name] for name in _CHILD_ENV_KEEP if name in os.environ},
        )
    except subprocess.TimeoutExpired:
        return [], GREP_TIMEOUT_ERROR
    except (OSError, subprocess.SubprocessError) as exc:
        return [], f"grep could not run: {exc}"
    if proc.returncode != 0:
        return [], f"grep could not run: exit {proc.returncode}"
    try:
        hits = json.loads(proc.stdout)
    except ValueError:
        return [], "grep could not run: unreadable result"
    return [i for i in hits if isinstance(i, int) and 0 <= i < len(lines)], ""
