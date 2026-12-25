"""Download what a partial clone left out, before an update resets onto it.

``git clone --filter=blob:none`` keeps every commit and no file contents, and a
later ``git fetch`` in that clone brings none either: git downloads a file's
contents when a command first needs them. ``kirocrew update`` turns that off for
every call but its own fetch (``GIT_NO_LAZY_FETCH`` in
:func:`kiro_crew.platform.update_governance.git_command_env`), so its reset fails
on the first changed file. Before failing, git reads every downloaded pack looking
for the missing file, which takes many minutes in a clone with a long history,
with the gateway down when the update runs at its start.

So the update asks for the missing objects itself, by id, with the transport and
the environment its own fetch used, after the same checks.
"""

from __future__ import annotations

import subprocess
from collections.abc import Callable, Mapping

from kiro_crew import platform_compat
from kiro_crew.git_tmp_packs import UPDATE_FETCH_TIMEOUT_S, reap_stale_tmp_packs
from kiro_crew.subprocess_utf8 import UTF8_TEXT

#: Longest one local read (the config flag, the object walk) may take.
_READ_TIMEOUT_S = 60

#: Downloads tried before giving up. A blobless clone needs one. A treeless one
#: (``--filter=tree:0``) needs two: the folders first, then the files they name.
_MAX_DOWNLOADS = 2

#: git's exit code for an option it does not know. A git too old for ``fetch
#: --stdin`` also ignores ``GIT_NO_LAZY_FETCH``, so its reset downloads for itself.
_GIT_USAGE_ERROR = 129


def _is_partial_clone(proj: str, env: Mapping[str, str]) -> bool:
    result = subprocess.run(
        ["git", "config", "--type=bool", "--get", "remote.origin.promisor"],
        cwd=proj,
        env=dict(env),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=_READ_TIMEOUT_S,
        **UTF8_TEXT,
    )
    return result.stdout.strip() == "true"


def _missing_objects(proj: str, target: str, env: Mapping[str, str]) -> list[str] | str:
    """Ids of *target*'s files and folders this clone does not hold, or git's error."""
    result = subprocess.run(
        # No names: a tracked file's name can hold a line break followed by a `?`.
        [
            "git",
            "rev-list",
            "--objects",
            "--no-object-names",
            "--no-walk",
            "--missing=print",
            target,
        ],
        cwd=proj,
        env=dict(env),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=_READ_TIMEOUT_S,
        **UTF8_TEXT,
    )
    if result.returncode != 0:
        return result.stderr.strip() or f"git rev-list exited {result.returncode}"
    return [line[1:] for line in result.stdout.splitlines() if line.startswith("?")]


def fetch_missing_objects(
    proj: str,
    target: str,
    *,
    env: Mapping[str, str],
    fetch_env: Mapping[str, str],
    refusal: Callable[[], str],
) -> str:
    """Make every file of commit *target* present in *proj*; ``""`` or why it could not.

    Does nothing on a complete clone. *env* is the isolated environment the local
    reads run with, *fetch_env* the one the update's own fetch of ``origin`` ran
    with. *refusal* judges that remote and the checkout's config, and is asked right
    before every download: a non-empty reason stops it.
    """
    try:
        if not _is_partial_clone(proj, env):
            return ""
        missing = _missing_objects(proj, target, env)
        for _ in range(_MAX_DOWNLOADS):
            if isinstance(missing, str) or not missing:
                break
            refused = refusal()
            if refused:
                return refused
            result = _download(proj, missing, fetch_env)
            if result.returncode == _GIT_USAGE_ERROR:
                return ""
            if result.returncode != 0:
                error = result.stderr.decode("utf-8", "replace").strip()
                return error or f"git fetch exited {result.returncode}"
            missing = _missing_objects(proj, target, env)
    except subprocess.TimeoutExpired as exc:
        return f"git timed out after {exc.timeout:g}s"
    if isinstance(missing, str):
        return missing
    return f"origin did not send {len(missing)} of them" if missing else ""


def _download(
    proj: str, oids: list[str], fetch_env: Mapping[str, str]
) -> subprocess.CompletedProcess[bytes]:
    """Fetch *oids* from origin, the way git's own on-demand download asks for them.

    ``noop`` negotiation: the objects are asked for by id, so there is nothing to
    compare. The filter keeps the server from sending a named folder's files,
    which the clone may already hold. The ids go in as bytes: a text pipe writes
    CRLF on Windows, and git reads the carriage return as part of the id.
    """
    try:
        return platform_compat.run_killing_tree_on_timeout(
            [
                "git",
                "-c",
                "fetch.negotiationAlgorithm=noop",
                "fetch",
                "--quiet",
                "--no-tags",
                "--no-recurse-submodules",
                "--no-auto-gc",
                "--no-write-fetch-head",
                "--filter=blob:none",
                "--upload-pack=git-upload-pack",
                "--stdin",
                "origin",
            ],
            cwd=proj,
            env={**fetch_env, "GIT_NO_LAZY_FETCH": "1"},
            input="".join(f"{oid}\n" for oid in oids).encode("ascii"),
            capture_output=True,
            timeout=UPDATE_FETCH_TIMEOUT_S,
        )
    finally:
        reap_stale_tmp_packs(proj)


__all__ = ["fetch_missing_objects"]
