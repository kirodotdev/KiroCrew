"""The fixed scripts ``ctx.hosts.pod*`` runs on a host through its lane's ``run``.

Every script is the same few lines: check the host has the tools the job needs
(``base64``, ``gunzip``, ``git``; else ``no_tools``), find a Python 3.7 or later
(``cloud/host_python.find_python``: ``python3``, the interpreter of the host's own
``kirocrew``, then ``python3.X``; else ``no_python``), write the host job
(``cloud/host_pod_job.py``, gzip and Base64, named by its own SHA-256 so a host keeps one
copy per version) and run ``<python> job.py <verb> <args>``. The verb comes from
:data:`VERBS`, and every argument is checked here against a fixed pattern and then
``shlex.quote``\\ d, so no text from an app reaches the host's shell as anything but one
argument.

A lane may keep a script where others can read it (the built-in lane does, in the
account's command history), so a script may carry no secret. It carries none: the job's
source, a pod name, a commit id, a port, a size, a SHA-256 (of a bundle, or of the
one-time secret that ``handout`` checks), the upstream URL and branch, an API path or a line
count. No verb prints a secret or the pod's own text either: the lane may keep the output
the same way, so the pod's token and the answer of a read that holds the pod's text
(``answer``) cross a port forward only.
:func:`script` refuses a value that does not match its pattern.
"""

from __future__ import annotations

import base64
import gzip
import hashlib
import json
import re
import shlex
from pathlib import Path

from kiro_crew.cloud import ec2, host_pod_upstream, host_python

#: The verbs a script may run, with the patterns of their arguments, in order.
NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,39}\Z")
COMMIT = re.compile(r"[0-9a-f]{40}\Z")
MODE = re.compile(r"(?:bundle|github)\Z")
NUMBER = re.compile(r"[0-9]{1,9}\Z")
SHA = re.compile(r"(?:[0-9a-f]{64}|-)\Z")
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
#: The commits sent before that a bundle is cut against, or ``-`` for none.
CLAIMS = re.compile(r"(?:-|[0-9a-f]{40}(?:,[0-9a-f]{40}){0,7})\Z")
#: The upstream a host fetches from, and its default branch (``host_pod_upstream``).
REPO = host_pod_upstream.UPSTREAM_RE
BRANCH = host_pod_upstream.BRANCH_RE
METHOD = re.compile(r"(?:GET|HEAD)\Z")
API_PATH = re.compile(r"/api[A-Za-z0-9/_.~%?&=+,:-]{0,1000}\Z")
#: An ``answer``'s read; its arguments cross the forward, never the script.
ASKED = re.compile(r"(?:status|logs|api)\Z")

VERBS: dict[str, tuple[re.Pattern[str], ...]] = {
    "start": (NAME, COMMIT, MODE, NUMBER, NUMBER, SHA, REPO, CLAIMS, BRANCH, CLAIMS),
    "status": (NAME,),
    "restart": (NAME,),
    "down": (NAME,),
    "logs": (NAME, NUMBER),
    "api": (NAME, METHOD, API_PATH),
    "url": (NAME,),
    "handout": (NAME, NUMBER, DIGEST),
    # A read whose answer may hold the pod's text: it crosses a forward (``answer``).
    "answer": (NAME, NUMBER, DIGEST, ASKED),
}

#: The line the job prints its answer on.
RESULT_MARK = "KCHP-RESULT "
#: The tools a script checks for before it writes the job, and the code it answers without.
TOOLS = ("base64", "gunzip", "git")
NO_TOOLS = "no_tools"
NO_TOOLS_EXIT = 69
#: The oldest Python the job runs on (it uses ``from __future__ import annotations``).
JOB_PYTHON = (3, 7)
#: The repository a host clones for a checkout of the public repository.
REPO_URL = ec2.PUBLIC_REPO_URL


class ScriptRefused(ValueError):
    """A verb or an argument that is not one; nothing was built."""


def _job() -> tuple[str, str]:
    """``(sha12, base64 of the gzipped job source)``, read from the package."""
    source = Path(__file__).with_name("host_pod_job.py").read_bytes()
    digest = hashlib.sha256(source).hexdigest()[:12]
    packed = base64.b64encode(gzip.compress(source, mtime=0)).decode("ascii")
    return digest, packed


def script(verb: str, *args: str) -> str:
    """The Run Command script that runs *verb* with *args* on the host."""
    patterns = VERBS.get(verb)
    if patterns is None:
        raise ScriptRefused(f"unknown verb {verb!r}")
    if len(args) != len(patterns):
        raise ScriptRefused(f"{verb} takes {len(patterns)} arguments")
    for value, pattern in zip(args, patterns):
        if not isinstance(value, str) or not pattern.match(value):
            raise ScriptRefused(f"an argument of {verb} is not one")
    digest, packed = _job()
    quoted = " ".join(shlex.quote(a) for a in (verb, *args))
    no_python = RESULT_MARK + json.dumps(
        {"ok": False, "code": host_python.NO_PYTHON, "detail": "no Python 3.7 or later"}
    )
    # The line ends in printf's own escape, so no newline sits inside the quoted format.
    no_tools = RESULT_MARK + '{"ok": false, "code": "%s", "detail": "missing:%%s"}\\n' % NO_TOOLS
    return (
        "set -u\n"
        'export PATH="$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin"\n'
        "kchp_miss=\n"
        f"for kchp_t in {' '.join(TOOLS)}; do\n"
        '  command -v "$kchp_t" >/dev/null 2>&1 || kchp_miss="$kchp_miss $kchp_t"\n'
        "done\n"
        'if [ -n "$kchp_miss" ]; then\n'
        f'  printf {shlex.quote(no_tools)} "$kchp_miss"\n'
        f"  exit {NO_TOOLS_EXIT}\n"
        "fi\n"
        + host_python.find_python(host_python.default_launchers(), minimum=JOB_PYTHON)
        + 'if [ -z "$KCHO_PY" ]; then\n'
        f"  echo {shlex.quote(no_python)}\n"
        f"  exit {host_python.NO_PYTHON_EXIT}\n"
        "fi\n"
        'D="$HOME/kirocrew-host-pods"\n'
        'mkdir -p "$D"\n'
        f'J="$D/job-{digest}.py"\n'
        # A temp file of this script's own (``$$``): two scripts that start together on
        # one host both write the job, and each renames its own copy into place.
        f'if [ ! -f "$J" ]; then echo {packed} | base64 -d | gunzip > "$J.$$" '
        '&& mv -f "$J.$$" "$J" || { rm -f "$J.$$"; [ -f "$J" ] || exit 3; }; fi\n'
        f'exec "$KCHO_PY" "$J" {quoted}\n'
    )


__all__ = [
    "JOB_PYTHON",
    "NO_TOOLS",
    "REPO_URL",
    "RESULT_MARK",
    "TOOLS",
    "VERBS",
    "ScriptRefused",
    "script",
]
