"""The fixed scripts ``ctx.hosts.pod*`` runs on a host through its lane's ``run``.

Every script is the same few lines: check the host has the tools the job needs
(``base64``, ``gunzip``; else ``no_tools``; the job finds ``git``), find a Python 3.7 or later
(``cloud/host_python.find_python``: ``python3``, the interpreter of the host's own
``kirocrew``, then ``python3.X``; else ``no_python``), write the host job
(``cloud/host_pod_job.py`` and the sibling it imports, :data:`JOB_FILES`, gzip and Base64,
into a folder named by their SHA-256 so a host keeps one copy per version) and run
``<python> host_pod_job.py <verb> <args>``. The verb comes from
:data:`VERBS`, and every argument is checked here against a fixed pattern and then
``shlex.quote``\\ d, so no text from an app reaches the host's shell as anything but one
argument.

A lane may keep a script where others can read it (the built-in lane does, in the
account's command history), so a script carries no secret anything the lane keeps can
read: the job's source, a pod name, a commit id, a port, a size, a SHA-256 (of a bundle, of the
one-time secret that ``handout`` checks, or of an upstream's URL), the public repository's URL,
a branch, an API path or a line count. Any other upstream's URL, which may itself grant access
(a secret gist), crosses the bundle's forward, named in the script by its SHA-256 alone
(:func:`upstream_ref`). No verb prints a secret or the pod's own text either: the lane may keep the output
the same way, so the pod's token and the answer of a read that holds the pod's text
(``answer``) cross a port forward only. One verb reads a line on its standard input:
``key`` takes the pods' Kiro API key sealed to a receive key whose private half only the
host holds and deletes as it opens it (``host_pod_job_key``), so the lane keeps a pack
nothing it holds can open, single-use and bound to one wait.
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
#: ``start``'s upstream: the public repository's URL, or the SHA-256 of another's
#: (:func:`upstream_ref`), whose URL then comes first on the receiver's stream.
UPSTREAM = re.compile(r"(?:sha256:[0-9a-f]{64}\Z)|(?:" + REPO.pattern + ")")
METHOD = re.compile(r"(?:GET|HEAD)\Z")
#: ``start``'s last argument: the up waits for the pods' key (``host_pod_job_key``), or not.
KEY_FLAG = re.compile(r"(?:key|-)\Z")
#: The run id of a host job's ``key_wait`` (``host_pod_job_key.RUN_RE``).
RUN_ID = re.compile(r"[0-9a-f]{32}\Z")
#: The sealed pack a ``key`` verb reads on standard input: one base64url word.
PACK = re.compile(r"[A-Za-z0-9_-]{1,16384}\Z")
API_PATH = re.compile(r"/api[A-Za-z0-9/_.~%?&=+,:-]{0,1000}\Z")
#: An ``answer``'s read; its arguments cross the forward, never the script.
ASKED = re.compile(r"(?:status|logs|api)\Z")
#: The host record a script names (``launch_job`` ids).
OWNER = re.compile(r"[A-Za-z0-9_-]{1,64}\Z")
#: ``start``'s refusal on an attached host whose host pods folder is gone (:func:`script`).
FOLDER_GONE = "host_folder_gone"

VERBS: dict[str, tuple[re.Pattern[str], ...]] = {
    "start": (NAME, COMMIT, MODE, NUMBER, NUMBER, SHA, UPSTREAM, CLAIMS, BRANCH, CLAIMS, KEY_FLAG),
    "status": (NAME,),
    "restart": (NAME,),
    "down": (NAME,),
    "logs": (NAME, NUMBER),
    "api": (NAME, METHOD, API_PATH),
    "url": (NAME,),
    "handout": (NAME, NUMBER, DIGEST),
    # A read whose answer may hold the pod's text: it crosses a forward (``answer``).
    "answer": (NAME, NUMBER, DIGEST, ASKED),
    "probe": (REPO,),
    "key": (NAME, RUN_ID),
    "key_remove": (),
    # What a delivery polls: the wait's public facts, never the pod's text.
    "key_status": (NAME,),
}
#: The verbs that read one line of standard input (:data:`PACK`), and only they.
STDIN_VERBS = ("key",)
#: The heredoc's end line; :data:`PACK` cannot hold it.
_STDIN_END = "KCHP_PACK_END"

#: The line the job prints its answer on.
RESULT_MARK = "KCHP-RESULT "
#: The tools a script checks for before it writes the job, and the code it answers without.
#: What the script itself needs before the job runs. ``git`` is the job's to find, on the
#: login ``PATH`` too (``host_pod_job.git_bin``), so a Git only the login profile adds counts.
TOOLS = ("base64", "gunzip")
NO_TOOLS = "no_tools"
NO_TOOLS_EXIT = 69
#: The oldest Python the job runs on (it uses ``from __future__ import annotations``).
JOB_PYTHON = (3, 7)
#: The repository a host clones for a checkout of the public repository.
REPO_URL = ec2.PUBLIC_REPO_URL


#: The user unit files a pod on an attached host may have outside the host pods folder (a
#: unit only where lingering allows one), under the prefix the job gives that pod CLI
#: (``host_pod_job_env.POD_UNIT_PREFIX``): the template, and in each pod's drop-in folder
#: the one drop-in the pod CLI writes (``pod.unit``'s ``50-kirocrew-pod.conf``).
UNIT_FILES = ("kchp-pod@.service", "kchp-pod@*.service.d/50-kirocrew-pod.conf")

_CLEAN_FAILED = '{ echo \'KCHP-RESULT {"ok": false, "code": "clean_failed"}\'; exit 1; }'
#: The fixed script that cleans an attached host on the owner's detach: it deletes the
#: pod unit files of :data:`UNIT_FILES` (a drop-in folder only once it is empty, so the
#: owner's own overrides stay), then the host pods folder, and nothing else. It refuses
#: when the folder's path is a symlink or anything else but a folder, and when a pod's
#: record is still in ``pods/`` (a pod an earlier detach could not stop, which the gateway
#: does not list), and answers ``clean_failed`` when a removal fails, so a unit file it
#: could not remove keeps the folder. Where the attachment's check ran before it
#: (``attach_engine.owner_check``), it asks once more right before it takes the folder:
#: a clean whose answer was given up runs on, and the next attachment may have claimed it.
CLEAN_SCRIPT = (
    "set -u\n"
    'D="$HOME/kirocrew-host-pods"\n'
    'if [ -L "$D" ] || { [ -e "$D" ] && [ ! -d "$D" ]; }; then\n'
    '  echo \'KCHP-RESULT {"ok": false, "code": "clean_refused"}\'; exit 1\n'
    "fi\n"
    'if [ -n "$(ls -A -- "$D/pods" 2>/dev/null)" ]; then\n'
    '  echo \'KCHP-RESULT {"ok": false, "code": "pods_left"}\'; exit 1\n'
    "fi\n"
    'U="$HOME/.config/systemd/user"\n'
    'if [ -d "$U" ] && [ ! -L "$U" ]; then\n'
    f'  rm -f -- "$U"/kchp-pod@.service || {_CLEAN_FAILED}\n'
    '  for F in "$U"/kchp-pod@*.service.d/50-kirocrew-pod.conf; do\n'
    '    [ -e "$F" ] || continue\n'
    '    [ -L "$(dirname "$F")" ] && continue\n'
    f'    rm -f -- "$F" || {_CLEAN_FAILED}\n'
    '    rmdir -- "$(dirname "$F")" 2>/dev/null\n'
    "  done\n"
    "  command -v systemctl >/dev/null 2>&1 && systemctl --user daemon-reload >/dev/null 2>&1\n"
    "fi\n"
    # Moved aside in one step first: a check that claims the folder while this deletes it
    # makes a new one (``attach_engine.owner_check``), which stays. Every folder moved aside
    # goes, one an earlier clean was cut short over included.
    'G="$D.gone-$$"\n'
    'if [ -n "${kchp_me:-}" ] && [ -e "$D" ]; then\n'
    '  if [ "$(cat "$D/attachment" 2>/dev/null)" != "$kchp_me" ]; then\n'
    '    echo \'KCHP-RESULT {"ok": false, "code": "clean_refused"}\'; exit 1\n'
    "  fi\n"
    "fi\n"
    f'[ ! -e "$D" ] || mv -- "$D" "$G" || {_CLEAN_FAILED}\n'
    f'rm -rf -- "$D".gone-* || {_CLEAN_FAILED}\n'
    "echo 'KCHP-RESULT {\"ok\": true}'\n"
)


def upstream_ref(url: str) -> str:
    """What ``start`` names upstream *url* by: :data:`REPO_URL` itself, else its SHA-256."""
    if url == REPO_URL:
        return url
    return "sha256:" + hashlib.sha256(url.encode("ascii")).hexdigest()


class ScriptRefused(ValueError):
    """A verb or an argument that is not one; nothing was built."""


#: The files the host job is, in the order a script writes them: the job last, so a folder
#: that has it has them all.
JOB_FILES = (
    "host_pod_job_env.py",
    "host_pod_job_probe.py",
    "host_pod_job_stop.py",
    "host_pod_job_token.py",
    "host_pod_job_up.py",
    "host_pod_job.py",
)
#: What the job needs for the pods' key on an attached host (``host_pod_job_key``): only
#: the attach lane's scripts carry them (``SshPodTransport.job_files``), so a launched
#: host's Run Command stays as long as it was.
KEY_FILES = ("host_pod_job_key.py", "api_key_seal.py", "host_pod_key.py")
ATTACHED_JOB_FILES = JOB_FILES[:-1] + KEY_FILES + JOB_FILES[-1:]
#: The verbs only a job with :data:`KEY_FILES` has.
KEY_VERBS = ("key", "key_remove", "key_status")


def job_digest(files: tuple[str, ...] = JOB_FILES) -> str:
    """The first 12 hex digits of the SHA-256 over *files*: the folder's name."""
    hasher = hashlib.sha256()
    for name in files:
        hasher.update(name.encode("ascii") + b"\0" + Path(__file__).with_name(name).read_bytes())
    return hasher.hexdigest()[:12]


def _job(files: tuple[str, ...] = JOB_FILES) -> tuple[str, list[tuple[str, str]]]:
    """``(sha12, [(file name, base64 of its gzipped source)])``, read from the package."""
    packed = [
        (
            name,
            base64.b64encode(
                gzip.compress(Path(__file__).with_name(name).read_bytes(), mtime=0)
            ).decode("ascii"),
        )
        for name in files
    ]
    return job_digest(files), packed


#: With no Python on the fixed ``PATH``: the login ``PATH`` (``host_pod_job_env``), read
#: from the user's login shell (``$SHELL``, else its passwd entry, else ``/bin/sh``) with no
#: terminal within 10 seconds, is added after it and the search runs again.
_LOGIN_PYTHON = (
    'if [ -z "$KCHO_PY" ]; then\n'
    '  kchp_sh="${SHELL:-}"\n'
    '  [ -n "$kchp_sh" ] || kchp_sh="$(getent passwd "$(id -un)" 2>/dev/null | cut -d: -f7)"\n'
    '  case "$kchp_sh" in /*) [ -x "$kchp_sh" ] || kchp_sh=/bin/sh;; *) kchp_sh=/bin/sh;; esac\n'
    '  kchp_out="$( ( "$kchp_sh" -l -c \'printf "KCHP-PATH:%s\\n" "$PATH"\' </dev/null'
    " 2>/dev/null & kchp_p=$!; ( sleep 10; kill -9 $kchp_p ) >/dev/null 2>&1 &"
    ' kchp_k=$!; wait $kchp_p; kill $kchp_k ) 2>/dev/null )"\n'
    "  kchp_lp=\n"
    "  while IFS= read -r kchp_ln; do\n"
    '    case "$kchp_ln" in KCHP-PATH:*) kchp_lp="${kchp_ln#KCHP-PATH:}";; esac\n'
    "  done <<KCHP_LOGIN\n"
    "$kchp_out\n"
    "KCHP_LOGIN\n"
    '  PATH="$PATH:$kchp_lp"\n'
)


def script(
    verb: str,
    *args: str,
    stdin: str = "",
    files: tuple[str, ...] = JOB_FILES,
    owner: str = "",
    sent: int = 0,
) -> str:
    """The Run Command script that runs *verb* with *args* on the host.

    *stdin* is the one line a verb of :data:`STDIN_VERBS` reads (and must have): it is
    written into the script as a quoted heredoc, the job's standard input, never an
    argument. *files* is :data:`JOB_FILES`, or :data:`ATTACHED_JOB_FILES` for the attach
    lane, the only one whose job has :data:`KEY_VERBS`. *owner* names the host record the
    script runs for and *sent* is when the gateway built it, in milliseconds of its clock
    (``host_pod_job.check_owner`` and ``fence``); either may be left out. On an attached
    host a ``start`` refuses ``host_folder_gone`` when the host pods folder, which that
    record's preflight made, is gone: a clean of a detach took it, and this script was
    late.
    """
    if files not in (JOB_FILES, ATTACHED_JOB_FILES):
        raise ScriptRefused("the job's files are not one of core's sets")
    if verb in KEY_VERBS and files != ATTACHED_JOB_FILES:
        raise ScriptRefused(f"{verb} runs on an attached host only")
    patterns = VERBS.get(verb)
    if patterns is None:
        raise ScriptRefused(f"unknown verb {verb!r}")
    if len(args) != len(patterns):
        raise ScriptRefused(f"{verb} takes {len(patterns)} arguments")
    for value, pattern in zip(args, patterns):
        if not isinstance(value, str) or not pattern.match(value):
            raise ScriptRefused(f"an argument of {verb} is not one")
    if (verb in STDIN_VERBS) != bool(stdin) or (stdin and not PACK.match(stdin)):
        raise ScriptRefused(f"the standard input of {verb} is not one")
    if (owner and not OWNER.match(owner)) or not isinstance(sent, int) or sent < 0:
        raise ScriptRefused("the record or the time a script names is not one")
    named = "".join(
        f"export {key}={value}\n"
        for key, value in (("KCHP_OWNER", owner), ("KCHP_SENT", str(sent) if sent else ""))
        if value
    )
    gone = ""
    if verb == "start" and files == ATTACHED_JOB_FILES:
        refused = RESULT_MARK + json.dumps({"ok": False, "code": FOLDER_GONE, "detail": ""})
        gone = f'if [ ! -d "$D" ]; then echo {shlex.quote(refused)}; exit 1; fi\n'
    feed = f" <<'{_STDIN_END}'\n{stdin}\n{_STDIN_END}" if stdin else ""
    digest, packed = _job(files)
    writes = [f' && echo {data} | $B64D | gunzip > "$T/{name}"' for name, data in packed]
    moves = [f' && mv -f "$T/{name}" "$K/{name}"' for name, _data in packed]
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
        + named
        + 'D="$HOME/kirocrew-host-pods"\n'
        + gone
        + host_python.find_python(host_python.default_launchers(), minimum=JOB_PYTHON)
        + _LOGIN_PYTHON
        + host_python.find_python(host_python.default_launchers(), minimum=JOB_PYTHON)
        + "fi\n"
        + 'if [ -z "$KCHO_PY" ]; then\n'
        f"  echo {shlex.quote(no_python)}\n"
        f"  exit {host_python.NO_PYTHON_EXIT}\n"
        "fi\n"
        'mkdir -p "$D"\n'
        f'K="$D/job-{digest}"\n'
        'J="$K/host_pod_job.py"\n'
        # ``base64 -d`` on Linux and macOS 13 or later, ``-D`` on an older macOS.
        'B64D="base64 -d"; echo | base64 -d >/dev/null 2>&1 || B64D="base64 -D"\n'
        # A temp folder of this script's own (``$$``): two scripts that start together on
        # one host both write the job, and each renames its own copies into place, the
        # job last, so a folder holding the job holds its sibling too.
        'if [ ! -f "$J" ]; then\n'
        '  T="$D/.job-$$"\n'
        '  mkdir -p "$T" "$K"' + "".join(writes) + "".join(moves) + "\n"
        '  rm -rf "$T" 2>/dev/null\n'
        '  [ -f "$J" ] || exit 3\n'
        "fi\n"
        f'exec "$KCHO_PY" "$J" {quoted}{feed}\n'
    )


__all__ = [
    "ATTACHED_JOB_FILES",
    "JOB_FILES",
    "KEY_FILES",
    "KEY_VERBS",
    "JOB_PYTHON",
    "NO_TOOLS",
    "REPO_URL",
    "RESULT_MARK",
    "TOOLS",
    "STDIN_VERBS",
    "UNIT_FILES",
    "VERBS",
    "ScriptRefused",
    "job_digest",
    "script",
    "upstream_ref",
]
