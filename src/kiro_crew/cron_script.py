"""Code-based cron scripts — deterministic Python as cron callbacks.

Scripts under ``<config_dir>/crons/`` are LLM-writeable by design. The sandbox +
path-restriction prevents filesystem escape, but the LLM can register
self-written scripts. Mitigations: SEL audit trail on every invocation,
is_sensitive_path() blocks credential files, auto-pause after 5 consecutive
failures, concurrent execution guard prevents double-fire.

Usage:
    # <config_dir>/crons/my_monitor.py
    from kiro_crew.cron_script import Skip, Done

    def run(ctx):
        data = ctx.call_tool("kirocrew-core", "local_knowledge_search", {"query": "..."})
        if not ready(data):
            raise Skip()  # silent, retry next tick
        ctx.notify("Done: " + summary)
        raise Done()  # remove cron job
"""

from __future__ import annotations

import base64
import errno
import importlib as _importlib
import json
import locale
import os
import secrets
import shutil
import subprocess
import sys
import sys as _sys
import tempfile
import threading
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from kiro_crew import _facade_mirror, platform_compat
from kiro_crew.config.loader import config_dir
from kiro_crew.cron_script_child_env import (
    _SCRATCH_OWNER_ERROR,
    _allocate_cron_scratch,
    _child_internal_secret,
    _clean_cron_env,
    _default_temp_dir,
    _discard_unused_cron_scratch,
    _publish_script_session_token,
    _record_cron_scratch_owner,
    _resolve_dial_port,
    _secret_file_dir,
)
from kiro_crew.cron_script_grants import (
    GRANT_REAPPROVAL_ERRORS,
    _filter_grant_env,
    _overlay_job_env,
    _read_script_body,
    _scrub_grant_values,
    _secret_env_precheck,
)
from kiro_crew.cron_script_paths import resolve_script_path
from kiro_crew.cron_script_procs import (
    _CONFIG_SAVE_REFUSED,
    _abandon_spawn,
    _begin_spawn,
    _drain_after_kill,
    _finish_spawn,
    _kill_proc_group,
    _log_run_timings,
    _once_more_after_a_config_save,
    _output_of_an_exited_child,
    _run_sandboxed_once_more_after_a_config_save,
    _spawn_cancelled,
    _unregister_proc,
)
from kiro_crew.cron_script_redaction import (
    _MAX_BAD_OUTPUT_HEAD,
    _MAX_SCRIPT_STDERR_TAIL,
    _output_tail,
    _redacted_head,
    _safe_tail_redaction_window,
    _script_exit_error,
)
from kiro_crew.cron_script_verified import CHANGED_ERROR, verified_body
from kiro_crew.github_runner import prevalidated_gh_env
from kiro_crew.mcp_gateway.backend_tmp import tmp_env
from kiro_crew.sandbox import (
    CRON_SCRIPT_CHILD_ENV,
    SandboxUnavailableError,
    cgroup_scope_argv,
    launch_refused_pipe,
    popen_limited,
    published_config_files,
    refused_by_config_save,
    wrap_argv,
)
from kiro_crew.sandbox_wrap import held_unsealed_note
from kiro_crew.security import redact

#: The most of a script's timeout a local MCP call leaves unused, and the share of
#: the timeout that most may not pass. After a call is given up on, its server is
#: stopped with no grace and the script's own ``except`` runs; both, and the child's
#: start-up before its clock is read, must fit before the parent kills the run.
_LOCAL_CALL_RESERVE_SECS = 10.0
_LOCAL_CALL_RESERVE_SHARE = 0.25


def _local_call_window(timeout: float) -> float:
    """Seconds from the child's start in which a local MCP server must answer a call."""
    return timeout - min(_LOCAL_CALL_RESERVE_SECS, timeout * _LOCAL_CALL_RESERVE_SHARE)


def _new_envelope_tag() -> str:
    """A fresh per-run marker for the launcher's status line (see ``_envelope_line``)."""
    return f"__kirocrew_cron_status_{secrets.token_hex(16)}__:"


def _script_text(raw: bytes | str | None) -> str:
    """One pipe of a script run as text, each line read whole in one encoding.

    A granted run is read in text mode and arrives as ``str``. An ungranted
    launcher inherits the ``PYTHONUTF8=1`` that ``ensure_utf8_console`` publishes
    and writes UTF-8, but a program the script starts, such as the az CLI, can
    write to the same pipe in the locale's encoding, the ANSI code page on
    Windows. So each line reads as UTF-8, else in that encoding
    (``locale.getencoding``, which a text pipe reads with outside UTF-8 mode),
    else as UTF-8 with U+FFFD in place of what UTF-8 cannot read. A line holding
    both writers' bytes is not split but takes the first of those reads that
    succeeds: reading its UTF-8 runs as UTF-8 would also misread a plain ANSI
    line that holds one byte UTF-8 rejects, since GBK writes many Chinese
    characters (系统) and cp1252 writes "ß“" as byte pairs that are valid
    UTF-8. An ANSI line that happens to be valid UTF-8 still reads as UTF-8. The
    launcher writes its status line on a line of its own in ASCII JSON, so that
    line always reads as UTF-8. Newlines are translated as a text-mode pipe
    translates them.
    """
    if not isinstance(raw, bytes):
        return raw or ""
    fallback = locale.getencoding()
    lines = []
    for line in raw.splitlines(keepends=True):
        try:
            lines.append(line.decode("utf-8"))
        except UnicodeDecodeError:
            try:
                lines.append(line.decode(fallback))
            except UnicodeDecodeError:
                lines.append(line.decode("utf-8", "replace"))
    return "".join(lines).replace("\r\n", "\n").replace("\r", "\n")


def _envelope_line(stdout: str, tag: str) -> str:
    """The JSON of the launcher's status line in ``stdout``; LookupError when there is none.

    The script body writes to the same stdout as the launcher, so a status is
    read only from a line carrying this run's ``tag``. A body that prints a
    status-shaped line of its own and then ends the process (``sys.exit``,
    ``os._exit``) leaves no tagged line, and the run is a failure rather than
    whatever its last printed line said.
    """
    for line in reversed(stdout.splitlines()):
        if line.startswith(tag):
            return line[len(tag) :]
    raise LookupError("no launcher status line")


def _script_output(stdout: str, stderr: str, tag: str, grants: dict[str, str]) -> str:
    """The end of what the script printed, without the launcher's status line.

    Granted values are scrubbed over the whole capture before it is split into
    lines (a value may hold a line separator), then each stream keeps its
    redacted tail (``_output_tail``); stderr follows under its own label.
    """
    lines = _scrub_grant_values(stdout, grants).splitlines()
    out = _output_tail("\n".join(line for line in lines if not line.startswith(tag)))
    err = _output_tail(_scrub_grant_values(stderr, grants))
    return "\n\n".join(s for s in (out, f"stderr:\n{err}" if err else "") if s)


def _cancel_recorded(job_id: str | None, run_cancelled: Callable[[], bool] | None) -> bool:
    """A cancel recorded against this run, from either record.

    The spawn registry holds one recorded while the job was spawning or registered
    (:func:`_spawn_cancelled`). The run's claim holds one ``cancel()`` flagged before
    its kill call (``_RunClaim.cancelled``, read through *run_cancelled*), whatever
    the registries said at that moment: a cancel that landed in the checks ahead of
    the slot, before the worker took its hand-off claim, or between the two attempts
    of the config-save rerun. A runner outside a run's callback has no claim to read.
    """
    return _spawn_cancelled(job_id) or (run_cancelled is not None and run_cancelled())


_SHARED_KEY = "KIRO_API_KEY"


def _script_stdin(
    key_line: str | None, payload: str | None, body: bytes | None
) -> str | bytes | None:
    """What a script launcher reads on stdin: the shared-key line, then a grant payload
    (text mode) or the checked body (bytes), in the order the launcher reads them."""
    if payload is not None:
        return (key_line + "\n" if key_line else "") + payload + "\n"
    if key_line:
        return (key_line + "\n").encode() + (body or b"")
    return body


def _sharing_kiro_sign_in() -> bool:
    """Whether the owner turned ``cron.share_kiro_sign_in`` on, read fresh at launch.

    Read from the endorsed ``config.json`` and ``config.local.json`` themselves, not the
    live snapshot, so a job that starts just after the owner turns it off does not get the
    key from a config poll that has not caught up. Either file unreadable, or a value that
    is not ``true``, is off: the key is handed over only on a complete read that says so.
    """
    from kiro_crew.config.loader import config_local_path, config_path, read_config_for_update
    from kiro_crew.config.loader_document import ConfigReadError

    value: object = False
    try:
        for doc in (
            read_config_for_update(config_path()),
            read_config_for_update(config_local_path()),
        ):
            cron = doc.get("cron", {})
            if not isinstance(cron, dict):
                return False  # a section this read cannot interpret: off
            if "share_kiro_sign_in" in cron:
                value = cron["share_kiro_sign_in"]
    except ConfigReadError:
        return False
    return value is True


def _shared_kiro_api_key(env: dict[str, str]) -> str:
    """The data home's stored ``KIRO_API_KEY`` to hand a cron child, or ``""``.

    A container's entrypoint moves ``KIRO_API_KEY`` out of the gateway's environment into
    the data home's ``.env``, so a script or command job's ``kiro-cli`` is not signed in.
    The key is the owner's model credential and the job may be code an agent wrote, so it
    is handed over only when the owner turned ``cron.share_kiro_sign_in`` on
    (:func:`_sharing_kiro_sign_in`). A key already in *env*, the gateway's own, is
    inherited as before and is not read again here. A ``secret://`` value is resolved
    from the vault; one that does not resolve hands over nothing.
    """
    if env.get(_SHARED_KEY) or not _sharing_kiro_sign_in():
        return ""
    from kiro_crew.config.loader_credentials import (
        read_env_file_credential,
        resolve_env_credential,
    )

    return resolve_env_credential(_SHARED_KEY, read_env_file_credential(_SHARED_KEY))


@_once_more_after_a_config_save
def run_script_sandboxed(
    script_path: str,
    job_id: str,
    job_message: str = "",
    timeout: int = 30,
    secret_env: dict[str, str] | None = None,
    secret_env_pin: str = "",
    delivery: str = "",
    internal_secret_provider: Callable[[], str] | None = None,
    job_env: dict[str, str] | None = None,
    expected_sha256: str = "",
    run_cancelled: Callable[[], bool] | None = None,
) -> dict:
    """Run a cron script in a sandboxed subprocess via wrap_argv().

    ``run_cancelled`` answers whether ``cancel()`` took this run (the flag on its
    claim); it is read right before the spawn, beside the spawn registry's record.

    ``expected_sha256`` names the bytes the job was approved for: they are read
    once, checked and sent to the child over stdin (``cron_script_verified``).

    Returns: {"status": "ok"|"skip"|"done"|"error", "message": "...", "error": "..."}. A
    launch error on this gateway's own interpreter, which an update removed, is re-raised
    marked ``install_removed``.

    ``internal_secret_provider`` returns the gateway's LIVE in-memory internal
    secret — the one the auth middleware actually compares against. The
    in-process cron scheduler passes it so the child's ``notify()`` credential
    is the running gateway's own value rather than one re-derived from the
    environment or a per-port file. Env/file derivation
    (``_resolve_internal_secret``) is the fallback for a runner constructed
    OUTSIDE a gateway process (tests, ``kirocrew cron preview``) or a gateway
    started with no dashboard (``--no-dashboard`` / API-only), where there is
    no live secret to hand over. A stale ``KIROCREW_INTERNAL_SECRET`` in an
    operator shell or a stale per-port ``.secret`` file otherwise wins the
    derivation and every ``notify()`` 403s.

    ``secret_env``/``secret_env_pin`` carry an operator grant of vault secrets
    (see the grant block near ``_CRON_ENV_DENY``). When a grant is present the
    script body is read ONCE here, pin-verified, and the child executes those
    verified bytes from a private temp copy — the on-disk script (agent-
    writeable by design) is never re-read by the launcher, so a body swapped
    in after the check cannot run with the secrets. The temp copy's own dir —
    not the live ``crons/`` dir — is what goes on ``sys.path``, so a granted
    script cannot ``import helper`` from the agent-writeable dir either: a
    sibling module the operator did not approve fails the import instead of
    running with the secrets. A script that needs siblings must inline them
    (one approved body) or read them as data.
    """

    # A PERSISTED spec (see resolve_script_path): an app cron's stored path
    # points into its bundle, which no authoring path may name.
    try:
        file_path_str, func_name = resolve_script_path(script_path, allow_bundle_roots=True)
    except (OSError, RuntimeError):
        # Only a page's refresh script names a digest.
        from kiro_crew.dashboard.page_refresh import script_intact

        if not expected_sha256 or script_intact(script_path):
            # Unpinned, or the file still holds its bytes (a stalled filesystem, say):
            # the resolver's own error, never a changed-script alert.
            raise
        # A digest-pinned script gone since its gates passed, or swapped for a link the
        # resolver refuses or that loops (RuntimeError on Python 3.12), ran nothing: the
        # same integrity refusal as a changed one, never a failure the job is counted for.
        from kiro_crew.dashboard.page_refresh import _file_state

        gone = _file_state(script_path)[0] == "missing"
        return {
            "status": "error",
            "error": CHANGED_ERROR,
            "integrity_refused": True,
            "missing": gone,
        }

    import_dir_str = os.path.dirname(file_path_str)
    resolved_secret_env: dict[str, str] = {}
    script_body: bytes | None = None
    pinned_dir: str | None = None
    # Validated BEFORE the first temp file of this run: the pinned dir, the
    # launcher and the secret file (on Windows its folder) below use ``dir=None``,
    # the process-wide default -- a value cached at gateway start that can name a
    # directory reclaimed since. See ``_default_temp_dir``.
    _default_temp_dir()
    if secret_env:
        try:
            script_body = _read_script_body(file_path_str)
        except ValueError as exc:
            if expected_sha256:
                from kiro_crew.hooks import FileTooLargeError as _TooLarge

                # A page-pinned body it cannot read: the integrity refusal, not a failure.
                return {
                    "status": "error",
                    "error": CHANGED_ERROR,
                    "integrity_refused": True,
                    # Over the read cap is a change; any other read failure is gone.
                    "missing": not isinstance(exc.__cause__, _TooLarge),
                }
            return {"status": "error", "error": f"Script unreadable: {exc}"}
        if expected_sha256 and verified_body(file_path_str, expected_sha256, script_body)[1]:
            # The page's digest before the grant's pin: changed bytes are a refusal the
            # owner is told of, never a stale grant to re-approve.
            return {"status": "error", "error": CHANGED_ERROR, "integrity_refused": True}
        resolved_secret_env, secret_err = _secret_env_precheck(
            secret_env,
            secret_env_pin,
            script=script_path,
            script_body=script_body,
            message=job_message,
            job_id=job_id,
            delivery=delivery,
        )
        if secret_err:
            failure: dict[str, Any] = {"status": "error", "error": f"Error: {secret_err}"}
            if secret_err in GRANT_REAPPROVAL_ERRORS:
                # Healed only by re-approving the grant over the current code;
                # the scheduler resurfaces a pending request for exactly that.
                failure["grant_stale"] = True
            return failure
        # Granted scripts get an EMPTY private dir as sys.path[0] (sibling
        # imports from the agent-writeable live crons/ dir fail instead of
        # running with the secrets). The verified body itself travels over
        # STDIN — never re-read from any pathname a same-UID writer could
        # swap after verification.
        pinned_dir = tempfile.mkdtemp(prefix="kirocrew_cron_pin_")
        import_dir_str = pinned_dir

    checked_body, verify_err = verified_body(file_path_str, expected_sha256, script_body)
    if verify_err:
        if pinned_dir:
            shutil.rmtree(pinned_dir, ignore_errors=True)
        # Nothing ran: an integrity REFUSAL, the one the gates make before launch, so
        # the runner settles it as a denial and never counts it.
        gone = verify_err != CHANGED_ERROR  # the read failed: no bytes were compared
        return {"status": "error", "error": verify_err, "integrity_refused": True, "missing": gone}
    # The bytes the child gets: the granted path sends the verified ``script_body``
    # (``verified_body`` then returns no buffer of its own), the plain one ``checked_body``.
    sent = script_body if script_body is not None else checked_body
    if expected_sha256 and sent is not None:
        # Policy on write, and again at run time, on the very bytes the child gets: a
        # body stored under an older policy is refused here too, after the gates.
        from kiro_crew.artifact_store.dashboard_refresh import script_policy_refusal
        from kiro_crew.dashboard.page_refresh import POLICY_SCRIPT_ERROR

        try:
            refused = script_policy_refusal(sent.decode("utf-8-sig"))
        except UnicodeDecodeError:
            refused = "it is not valid UTF-8"
        if refused:
            if pinned_dir:
                shutil.rmtree(pinned_dir, ignore_errors=True)
            return {
                "status": "error",
                "error": POLICY_SCRIPT_ERROR.format(why=refused),
                "integrity_refused": True,
                "policy_refused": True,
            }
    # The checked bytes travel over stdin and nothing is imported from a folder: the
    # live crons/ one is agent-writable, and any copy would be reopened by path.
    body_stdin: bytes | None = (
        base64.b64encode(checked_body) + b"\n" if checked_body is not None else None
    )
    # The owner-shared model credential travels over stdin, as a grant's secrets do,
    # so it is never in the launcher's startup environment (/proc/<pid>/environ).
    # A grant that names KIRO_API_KEY wins, so its value is the one the run scrubs, and
    # the owner's key is not sent at all. A job env block cannot name it: the credential
    # filter in ``_overlay_job_env`` drops it.
    own_key = _SHARED_KEY in resolved_secret_env
    shared_key = "" if own_key else _shared_kiro_api_key(dict(os.environ))
    key_line = json.dumps({"kiro_api_key": shared_key}) if shared_key else None
    # Every exact value this run must scrub from what it reports.
    scrub_env = {**resolved_secret_env, **({_SHARED_KEY: shared_key} if shared_key else {})}
    stdin_payload: str | None = None
    if resolved_secret_env:

        stdin_payload = json.dumps(
            {
                "body_b64": base64.b64encode(script_body or b"").decode(),
                "secrets": _filter_grant_env(resolved_secret_env),
            }
        )
    # A granted child starts with ``python -I`` (isolated: PYTHONPATH and
    # user-site are never consulted), so an agent-planted ``sitecustomize.py``
    # cannot run before this launcher and intercept the secrets update below.
    # Isolation also means ``kiro_crew`` may no longer be importable via an
    # inherited PYTHONPATH (dev checkouts), so the TRUSTED package parent —
    # computed here in the gateway from kiro_crew's own location, never from
    # the environment — is seeded explicitly. The child runs sys.executable,
    # which requires-python pins to 3.12+, where ``-I`` implies safe_path (no
    # script-dir prepend). As defense in depth the granted launcher still lives
    # in the private pinned dir (never the shared temp dir, where an agent can
    # park a json.py indefinitely) AND the prelude strips that directory by
    # VALUE — a positional strip would drop a stdlib entry, since nothing was
    # prepended. Both spellings are stripped because CPython
    # realpaths the script dir when computing sys.path[0].
    _kiro_pkg_parent = str(Path(__file__).resolve().parent.parent)
    # Marks the ONE stdout line the launcher writes with the run's status. The
    # script body shares that stdout, so an unmarked line it prints -- its own
    # JSON summary, say ``{"status": "done"}`` -- is never read as the status,
    # even when the body ends the process before the launcher reports.
    envelope_tag = _new_envelope_tag()
    # The cc/strict sandbox scrubs policy markers after the parent builds the
    # environment. Restore only the gateway-derived cache settings in the
    # launcher, before platform boot; never pass the policy source or headers.
    from kiro_crew.agent import policy_cache_only_env

    policy_env = policy_cache_only_env()
    if stdin_payload is not None:
        assert pinned_dir is not None
        _launcher_dirs = (pinned_dir, os.path.realpath(pinned_dir))
        prelude = (
            "import sys\n"
            f"sys.path[:] = [p for p in sys.path if p not in ('', *{_launcher_dirs!r})]\n"
            f"sys.path.insert(0, {_kiro_pkg_parent!r})\n"
            "import base64, json, os, types\n"
        )
    else:
        prelude = (
            # Import sys first (builtin, unshadowable) and strip the launcher's
            # own /tmp dir from sys.path[0] before importing json/os/types/
            # kiro_crew — otherwise a stray sibling like /tmp/struct.py or
            # /tmp/os.py shadows the stdlib and crashes the cron launcher on
            # startup. The user-script dir is re-added explicitly below.
            "import sys\n"
            "sys.path[:] = [p for p in sys.path if p not in ('', sys.path[0])]\n"
            "import base64, json, os, types\n"
        )
    # A run of checked bytes imports from no folder: see ``body_stdin`` above.
    import_path_line = f"sys.path.insert(0, {import_dir_str!r})\n" if body_stdin is None else ""
    launcher = prelude + (
        # The child's own clock, read before anything slow: a local MCP call must be
        # answered within ``_local_call_window`` of here, inside the parent's kill.
        "import time\n"
        "_kc_started = time.monotonic()\n"
        # The owner-shared KIRO_API_KEY, when sent, is the first stdin line.
        # Read from the byte buffer, which the text and body reads below go on from.
        f"_kc_key = json.loads(sys.stdin.buffer.readline()) if {bool(key_line)!r} else None\n"
        "if _kc_key:\n"
        # Assigned, not setdefault: an empty inherited value (a Compose file with no key)
        # would keep the key out. A grant naming it is applied after this and wins.
        f"    os.environ[{_SHARED_KEY!r}] = _kc_key['kiro_api_key']\n"
        # A granted run receives {body_b64, secrets} over STDIN, before any
        # other work: the verified bytes are executed directly (no pathname to
        # swap between verification and exec), and the secrets enter
        # os.environ AFTER this process's execve — the kernel's
        # /proc/<pid>/environ snapshot is the STARTUP environment, so a
        # same-UID reader of that file never sees them. Ungranted runs get no
        # payload and exec the live file as before.
        f"_payload = json.loads(sys.stdin.readline()) if {bool(stdin_payload)!r} else None\n"
        "if _payload:\n"
        "    os.environ.update(_payload['secrets'])\n"
        f"os.environ.update({policy_env!r})\n"
        "from kiro_crew.config.loader import KiroCrewConfig\n"
        "from kiro_crew.platform.bootstrap import boot_platform\n"
        # Seconds after ``_kc_started`` at each step, sent with the status (see
        # ``_log_run_timings``).
        "_kc_marks = {'imports': time.monotonic() - _kc_started}\n"
        "boot_platform(KiroCrewConfig.load())\n"
        "_kc_marks['boot'] = time.monotonic() - _kc_started\n"
        # Before the script body, so a dead filesystem can never be reported as
        # a successful no-op run.
        "from kiro_crew.cron_script import child_persistence_preflight\n"
        "child_persistence_preflight()\n"
        "from kiro_crew.cron_script import ScriptContext, Skip, Done, Report\n"
        # Before the script's own directory joins sys.path, which could shadow it.
        "import inspect\n"
        # Record the granted key NAMES so _clean_cron_env strips them from
        # every descendant env (ctx.call_tool's MCP server subprocess): the
        # grant authorizes THIS approved body, not the binaries it calls.
        "if _payload:\n"
        "    import kiro_crew.cron_script as _kcs\n"
        "    _kcs._GRANTED_ENV_KEYS.update(_payload['secrets'])\n"
        # The shared key is for this script and the kiro-cli it runs, not its MCP servers.
        "if _kc_key:\n"
        "    import kiro_crew.cron_script as _kcs\n"
        f"    _kcs._GRANTED_ENV_KEYS.add({_SHARED_KEY!r})\n"
        f"{import_path_line}"
        f"mod = types.ModuleType('_cron_script')\n"
        f"mod.__file__ = {file_path_str!r}\n"
        # Registered before exec: dataclasses, typing.get_type_hints and pickle
        # resolve a class's names through sys.modules[cls.__module__], which a
        # postponed-annotations script needs at class-definition time.
        "sys.modules['_cron_script'] = mod\n"
        # The compile filename stays the original so tracebacks point at the
        # file the operator knows.
        "if _payload:\n"
        f"    _src = base64.b64decode(_payload['body_b64'])\n"
        f"elif {body_stdin is not None!r}:\n"
        "    _src = base64.b64decode(sys.stdin.buffer.readline())\n"
        "else:\n"
        f"    with open({file_path_str!r}, 'rb') as f:\n"
        "        _src = f.read()\n"
        # The stream and writer the status envelope goes out on, bound before
        # the script body runs so a body that rebinds ``sys.stdout`` cannot
        # swallow it. The envelope line opens with a newline (a body that left
        # a partial line cannot fuse with it) and carries ``envelope_tag``.
        "_kc_out = sys.stdout\n"
        "def _kc_emit(_env):\n"
        f"    _kc_out.write('\\n' + {envelope_tag!r} + json.dumps(_env) + '\\n')\n"
        "    _kc_out.flush()\n"
        f"exec(compile(_src, {file_path_str!r}, 'exec'), mod.__dict__)\n"
        f"fn = getattr(mod, {func_name!r}, None)\n"
        "if fn is None:\n"
        "    _kc_emit({'status': 'error', 'error': 'Function not found'})\n"
        "    sys.exit(0)\n"
        # Called unawaited, an async def only builds a coroutine: nothing in it
        # would run, and the run would still read as ok.
        "if inspect.iscoroutinefunction(fn):\n"
        "    _kc_emit({'status': 'error', 'error': 'Function is async def; use a plain def'})\n"
        "    sys.exit(0)\n"
        f"job = types.SimpleNamespace(id={job_id!r}, message={job_message!r})\n"
        "ctx = ScriptContext(\n"
        f"    job=job, _mcp_answer_by=_kc_started + {_local_call_window(timeout)!r}\n"
        ")\n"
        "_kc_marks['ready'] = time.monotonic() - _kc_started\n"
        "try:\n"
        "    fn(ctx)\n"
        "    _envelope = {'status': 'ok'}\n"
        "except Skip:\n"
        "    _envelope = {'status': 'skip'}\n"
        "except Done as d:\n"
        "    _envelope = {'status': 'done', 'message': d.message}\n"
        "except Report as r:\n"
        "    _envelope = {'status': 'report', 'message': r.message}\n"
        "except Exception as e:\n"
        # The type names the failure when the text is empty (a bare ``assert``)
        # or reads as a value (``KeyError`` prints only the missing key).
        "    _msg = str(e)\n"
        "    _envelope = {'status': 'error', 'error': (\n"
        "        type(e).__name__ + ': ' + _msg if _msg else type(e).__name__\n"
        "    )}\n"
        "finally:\n"
        "    ctx.close()\n"
        "_kc_marks['body'] = time.monotonic() - _kc_started\n"
        # Probe again before any non-error envelope: a sandbox torn down WHILE
        # the body ran passed the preamble probe, and its run persisted nothing.
        "if _envelope['status'] != 'error':\n"
        "    child_persistence_preflight()\n"
        "_envelope['timings'] = _kc_marks\n"
        "_kc_emit(_envelope)\n"
    )

    # A granted launcher is born inside the private pinned dir, as defense in
    # depth beside ``-I``'s safe_path: the shared temp dir is somewhere an agent
    # can leave a json.py waiting.
    # Ungranted runs keep the shared temp dir (their prelude strips it).
    fd, launcher_path = tempfile.mkstemp(
        suffix=".py", prefix="kirocrew_cron_", dir=pinned_dir if stdin_payload else None
    )
    sandbox_cleanup: str | None = None
    # Resolve the dial port ONCE: the credential written below and the
    # _KIROCREW_DIAL_PORT the child dials must come from the same resolution, or a
    # --port auto bind between two resolutions would pair a credential with the
    # wrong port and 403 the callback.
    dial_port = _resolve_dial_port()
    # Prefer the gateway's LIVE in-memory secret (the value the auth middleware
    # compares against) when the in-process scheduler supplied a provider;
    # otherwise derive it from env/file. Deriving is correct only OUTSIDE a
    # gateway process (tests, cron preview) or when no dashboard started —
    # inside a live gateway a stale KIROCREW_INTERNAL_SECRET or a stale per-port
    # .secret file would win the derivation and 403 every notify().
    internal_secret = _child_internal_secret(internal_secret_provider, dial_port)
    secret_dir = _secret_file_dir()  # secret file for ScriptContext (scrubbed from env)
    secret_fd, secret_path = tempfile.mkstemp(prefix="kirocrew_secret_", dir=secret_dir)
    from kiro_crew.session_token_sig import retract_session_token

    script_session_token = ""
    # Per-run temp dir; ``cron_scratch_used`` turns True once a child
    # exists, after which the sweep -- not this function -- reclaims it.
    cron_scratch: Path | None = None
    cron_scratch_used = False
    # What a timed-out child printed before it was killed.
    timed_out_output: dict[str, str] = {}
    # The read end of the launcher's stopped-before-exec pipe (``launch_refused_pipe``).
    refused_mark: int | None = None
    try:
        try:
            # Tighten the DACL BEFORE writing the secret bytes so the file is
            # never on disk under the parent-inherited %TEMP% DACL on Windows.
            # On POSIX mkstemp already births the file 0600 so ordering is a
            # no-op; on Windows mkstemp cannot set an owner-only DACL, so the
            # interval between create and lockdown is a real window
            # if we wrote first. Matches the fail-loud convention of the other
            # internal-secret writers (token_secret, refresh_tokens, snapshot,
            # server._write_secret_file, token_auth) — chmod_safe swallows
            # OSError and would hide a lockdown failure. Both calls stay inside
            # the outer try so a lockdown failure still hits the finally that
            # unlinks the secret + launcher (otherwise the fd leaks and temp
            # files persist).
            platform_compat.restrict_to_owner(secret_path)
            os.write(secret_fd, internal_secret.encode())
        finally:
            os.close(secret_fd)
        try:
            os.write(fd, launcher.encode())
        finally:
            os.close(fd)

        # Granted children run ISOLATED (-I): PYTHONPATH and user-site are
        # ignored, so agent-planted startup hooks (sitecustomize/usercustomize)
        # cannot execute before the launcher and capture the secrets it loads.
        # The launcher prelude seeds the trusted kiro_crew package parent
        # explicitly, so imports survive isolation on dev checkouts too.
        argv = (
            [sys.executable, "-I", launcher_path]
            if stdin_payload is not None
            else [sys.executable, launcher_path]
        )
        # A granted child must never see the LIVE crons dir OR the script's
        # own parent directory: the launcher's empty-sys.path isolation stops
        # accidental sibling imports, but the verified script itself could
        # re-add either directory and import a sibling the agent rewrites
        # after approval — the pin covers the script's own bytes, not code it
        # chooses to load. The verified bytes travel over STDIN, so the child
        # never needs to read the script file; hiding both trees at the
        # sandbox layer closes the mutable-sibling route regardless of what
        # the script does to sys.path. Granted runs additionally use the
        # STRICT sandbox profile (credential stores and every crew-internal
        # dir hidden), keeping the child's reachable surface as small as the
        # sandbox can make it. Ungranted scripts keep their normal view.
        if stdin_payload is not None:
            hidden = tuple(
                dict.fromkeys(
                    (
                        str(config_dir() / "crons"),
                        str(Path(file_path_str).resolve().parent),
                    )
                )
            )
        else:
            hidden = ()
        # Same tier as ``run_command_sandboxed`` below: a script body is
        # agent-written, so it is the HIGHER-capability cron surface, and it
        # ran the WIDER profile — ``standard`` leaves ~/.aws/credentials, the
        # SSO cache, ~/.kube, ~/.netrc, ~/.git-credentials, ~/.npmrc and
        # ~/.pypirc open to the child, while a fixed command has always run
        # ``cc``. The static body vet cannot be the fence (its own docstring
        # says so and names the sandbox as the runtime control), so the two
        # cron spawn paths are aligned on ``cc`` here. ``cc`` hides ``~/.aws``
        # on both Linux and macOS and keeps only ``~/.aws/config`` readable,
        # so ``credential_process`` auth still resolves. A vault secret_env
        # grant runs ``strict`` and injects each approved secret as an env
        # string, so it restores no credential FILE these tiers hide (an SSO
        # cookie jar, say). Nor does ``ctx.call_tool``: the MCP server it
        # starts runs inside this same sandbox.
        sandbox_mode = "strict" if stdin_payload is not None else "cc"
        # ``seal_hidden_dirs=hidden``: a granted script has no business WRITING into
        # the crons dir or its own parent -- they are hidden so it cannot read a mutable
        # sibling, and on Linux a hidden dir's stand-in is a writable empty tmpfs, so a
        # write there would silently vanish on teardown. These masks carry no
        # writable window and the strict tier re-exposes no file into them (expose_files
        # is cc-only), so sealing their stand-in read-only is safe: a stray write now
        # fails loudly with EROFS instead of being lost. The seal is opt-in per mask, so
        # nothing else this spawn hides is affected.
        # The scratch ROOT is masked for every sandboxed process, so this run's
        # own directory is carved back out as a private read-write window.
        cron_scratch = _allocate_cron_scratch(job_id)
        seen = published_config_files()
        with held_unsealed_note() as at_launch:
            sandboxed_argv, sandbox_cleanup = wrap_argv(
                argv,
                mode=sandbox_mode,
                extra_hidden_dirs=hidden,
                seal_hidden_dirs=True,
                extra_private_dirs=(str(cron_scratch),) if cron_scratch is not None else (),
            )
        if stdin_payload is not None and sandboxed_argv == argv:
            # On a host with no OS sandbox backend, the unsandboxed-exec
            # opt-in makes wrap_argv hand back the argv UNMODIFIED — the
            # crons-dir hiding above silently vanishes with it, and a granted
            # script could import an agent-rewritable sibling with the
            # secrets in reach. A grant's isolation guarantees are part of
            # what the operator approved, so refuse rather than degrade.
            return {
                "status": "error",
                "error": "Error: secret-bearing cron runs require an OS sandbox "
                "backend; this host runs scripts unsandboxed "
                "(sandbox_allow_unsandboxed_exec), where a grant's isolation "
                "cannot be enforced. Revoke the grant to run this script "
                "without secrets.",
            }

        # Build clean env: secrets (Slack tokens, owner id, internal secret)
        # are never inherited; the internal secret is passed via the 0600 file.
        clean_env = _clean_cron_env()
        _overlay_job_env(clean_env, job_env, granted=stdin_payload is not None, job_id=job_id)
        if cron_scratch is not None:
            # The whole temp triple, not only the keys the gateway carried, so
            # a child under a unit with no TMPDIR stops defaulting to /tmp.
            clean_env.update(tmp_env(cron_scratch))
        # Operator-granted vault secrets are NOT placed in the child's execve
        # environment: /proc/<pid>/environ is the startup-env snapshot and is
        # readable by any same-UID process, so they travel in the stdin
        # payload instead and enter os.environ only after the child starts
        # (see the launcher). The name-deny filter still applies.
        clean_env["_KIROCREW_SECRET_FILE"] = secret_path
        # The child must dial the gateway the credential above was minted for:
        # same dial_port, resolved once above, not a second resolution here.
        clean_env["_KIROCREW_DIAL_PORT"] = str(dial_port)
        # Marks the script child for ``refuse_unaudited_on_dead_fs``: an ENOSYS SEL
        # write is fatal for THIS child, not "proceeding unaudited", and for it only.
        clean_env[CRON_SCRIPT_CHILD_ENV] = "1"
        # Give the child the SAME identity the gateway hands every agent
        # subprocess (acp/client.py injects KIROCREW_SESSION_KEY for agent crons
        # too): the strict resolver behind every state-mutating MCP tool
        # (mcp_core._resolve_session_key_strict) accepts exactly three sources --
        # the gateway-injected caller block, this env var, or KIROCREW_HOST_PID
        # plus its signed sidecar. A script cron had NONE of them: nothing routes
        # its direct MCP spawns through gatewayd, nobody publishes a sidecar for
        # its launcher pid, and this env was never set -- so on Linux the sandbox
        # launcher's KIROCREW_HOST_PID pointed at an unsigned pid and every write
        # was refused with "the signed pid mapping did not verify", while on
        # macOS/Windows there was no channel at all. Read-only calls were
        # unaffected, so the refusal surfaced only as a script that silently did
        # nothing. `cron:<job id>` is the key ScriptContext already presents to
        # the gateway over HTTP (X-Session-Key / caller_session) and the key
        # agent-cron sessions run under, so ownership and audit see one
        # principal per job regardless of which surface the job uses.
        clean_env["KIROCREW_SESSION_KEY"] = f"cron:{job_id}"
        # The key states an identity; the token PROVES it. Session-scoped gateway
        # routes accept a declared key only behind an attestation, and this is the
        # only one a script cron can carry, so its MCP children reach those routes
        # as this job instead of as a caller that merely holds the internal secret.
        script_session_token = _publish_script_session_token(clean_env, job_id)
        # Pre-resolve gh OUTSIDE the sandbox and pin its identity for the
        # child: the sandbox's single-uid user namespace maps every root-owned
        # path component to the overflow uid, so the child's own ownership
        # walk refuses ANY gh on the host. Empty when the host has no usable
        # gh -- scripts that never call gh are unaffected either way.
        clean_env.update(prevalidated_gh_env())

        sandboxed_argv = cgroup_scope_argv(sandboxed_argv)  # cgroup DoS ceiling
        # The spawn-in-flight window makes popen_limited's interpreter-ENOENT
        # backoff cancellable: without it a cancel arriving mid-backoff is
        # recorded nowhere, and the retry runs the cancelled job anyway.
        #
        # A refusal means this job is already spawning or running. Return WITHOUT
        # touching any spawn or cancellation state: that state belongs to the
        # other run, and clearing it here is exactly how a rerun eats the
        # cancel aimed at a run still in its backoff.
        #
        # Status is "skipped", NOT "error": an overlapping wake is not a job
        # defect and must not count a strike toward auto-pause. This second
        # overlap guard covers a worker that outlives its deadline after the
        # scheduler's guard clears, and gives _CANCELLED_PROC_JOBS one owner:
        # every cancel takes a job id alone, so two concurrent runs of one job
        # would make "cancel this job" ambiguous.
        if not _begin_spawn(job_id):
            return {
                "status": "skipped",
                "error": "Another run of this job is already starting or running",
            }
        if _cancel_recorded(job_id, run_cancelled):
            # Cancelled before the slot: report it WITHOUT spawning, and consume the
            # slot and any registry flag, as the command runner does after its probe.
            _abandon_spawn(job_id)
            return {"status": "cancelled", "error": "Cancelled by user"}
        spawned_at = time.monotonic()
        refused_fds: tuple[int, ...] = ()
        try:
            # Inside the try, so a pipe that cannot be made (EMFILE) releases the claim.
            refused_mark, refused_fds = launch_refused_pipe(clean_env, sandbox_cleanup)
            proc = popen_limited(
                sandboxed_argv,
                stdin=(
                    subprocess.PIPE
                    if stdin_payload is not None or body_stdin is not None or key_line
                    else None
                ),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=clean_env,
                pass_fds=refused_fds,
                start_new_session=True,
                # Windows ignores start_new_session, so the child would share the gateway's
                # console group and die on a Ctrl+C typed there. Its own group leaves the run's
                # end to the cron stop path. Suspended until it is in its tree Job; 0 on POSIX.
                creationflags=platform_compat.CREATE_NEW_PROCESS_GROUP
                | platform_compat.CREATE_SUSPENDED,
                abort_retry=lambda: _spawn_cancelled(job_id),
                unsealed=at_launch,
                # A granted child runs under -I, which ignores PYTHONUTF8. Text
                # mode reads it in the locale's encoding outside UTF-8 mode and
                # as UTF-8 in it. Windows has no OS sandbox backend to hold a
                # grant. An ungranted run is read as bytes, for _script_text.
                text=stdin_payload is not None,  # subprocess-encoding: locale
            )
        except Exception as exc:
            # No child exists, so a cancel recorded against this spawn can never
            # be signalled -- clear it here rather than let it leak into the next
            # run of this job. Covers abort_retry's deliberate re-raise and a
            # genuinely broken install alike.
            if _abandon_spawn(job_id):
                return {"status": "cancelled", "error": "Cancelled by user"}
            # Deferred for the import budget named in ``_probe_one_form``.
            from kiro_crew.agent_sdk.drivers.acp_vocab import is_own_install_removed

            # Classified on this pool thread, as the stat must not run on the gateway's
            # event loop; ``_cron_run_script`` reads only the mark.
            if is_own_install_removed(exc):
                setattr(exc, "install_removed", True)
            raise
        finally:
            for fd in refused_fds:
                os.close(fd)
        platform_compat.start_in_tree_job(proc)
        cron_scratch_used = True
        if _finish_spawn(job_id, proc):
            # The cancel raced the successful spawn, so the child is live and was
            # never registered: this is the only place that can still stop it.
            # Reporting "cancelled" without this kill would claim the work was
            # stopped while it ran on and mutated state.
            _kill_proc_group(proc)
            _drain_after_kill(proc, job_id)
            at_launch.finished()
            # Reaped before its owner was recorded: the marker still names this
            # gateway, so the sweep would keep the dir. Nothing uses it now.
            cron_scratch_used = False
            return {"status": "cancelled", "error": "Cancelled by user"}
        try:
            if not _record_cron_scratch_owner(cron_scratch, proc):
                _kill_proc_group(proc)
                _drain_after_kill(proc, job_id)
                # The sweep skips a gateway-named or linked marker; the child is
                # reaped, so remove the dir here (rmtree never follows a link).
                cron_scratch_used = False
                return {"status": "error", "error": _SCRATCH_OWNER_ERROR}
            try:
                raw_stdout, raw_stderr = proc.communicate(
                    input=_script_stdin(key_line, stdin_payload, body_stdin), timeout=timeout
                )
            except subprocess.TimeoutExpired as timed_out:
                exited = _output_of_an_exited_child(proc, timed_out, job_id)
                if exited is None:
                    # Popen.communicate does not kill the child on timeout
                    # (unlike subprocess.run) — clean up before re-raising.
                    _kill_proc_group(proc)
                    streams = _drain_after_kill(proc, job_id)
                    if isinstance(streams, tuple):
                        printed = _script_output(
                            _script_text(streams[0]),
                            _script_text(streams[1]),
                            envelope_tag,
                            scrub_env,
                        )
                        timed_out_output = {"output": printed} if printed else {}
                    raise
                raw_stdout, raw_stderr = exited
            exited_at = time.monotonic()
            stdout, stderr = _script_text(raw_stdout), _script_text(raw_stderr)
        finally:
            at_launch.finished()
            cancelled = _unregister_proc(job_id, proc)
        if cancelled:
            return {"status": "cancelled", "error": "Cancelled by user"}
        # Kept on every outcome below, so the run's history shows what it printed.
        printed = _script_output(stdout or "", stderr or "", envelope_tag, scrub_env)
        output = {"output": printed} if printed else {}

        # Any non-zero exit is a failure, even with stdout: the launcher's own
        # code exits 0 after its envelope, so a non-zero exit means the run
        # failed, and a status-shaped stdout line cannot outvote it.
        if proc.returncode != 0:
            # Report the stderr TAIL, not the head: a process that dies hard
            # writes its traceback last, after any startup warnings.
            #
            # ``rstrip`` first so a trailing newline does not spend part of the
            # budget, and so an all-whitespace stderr still falls through to the
            # exit-code fallback rather than reporting blank text.
            #
            # Redact BEFORE bounding: slicing first would cut a credential that
            # straddles the 500-char boundary in half, and ``redact`` cannot
            # recognise the surviving fragment, so it would reach logs and the
            # persisted ``last_error`` unmasked. The two passes get DIFFERENT
            # inputs, matching what each costs and needs. The grant scrub runs
            # over the WHOLE capture: it is exact-substring replacement of
            # values the parent already holds -- O(len) scans, no base64
            # materialisation -- and a vault value has no shape, so a value
            # straddling any window edge would stop matching ``value in text``
            # and its fragment would leak with nothing downstream able to
            # recognise it. Pattern ``redact`` is the memory amplifier, so ITS
            # input is a TAIL window reaching ``_REDACT_STRADDLE_MARGIN`` back
            # past the kept region (see ``_REDACT_STRADDLE_MARGIN``).
            scrubbed = _scrub_grant_values(stderr.rstrip(), scrub_env)
            tail = redact(
                _safe_tail_redaction_window(scrubbed, _MAX_SCRIPT_STDERR_TAIL), escaped_quotes=True
            )
            failure = {
                "status": "error",
                "error": _script_exit_error(proc.returncode, tail),
                "exit_code": proc.returncode,
                **output,
            }
            if refused_by_config_save(stderr, seen, refused_mark):
                failure[_CONFIG_SAVE_REFUSED] = True
            return failure

        try:
            parsed = json.loads(_envelope_line(stdout, envelope_tag))
            # The launcher's status JSON carries str(e) from the script's own
            # exception — the one child-diagnostic path that does NOT flow
            # through the stderr redaction above. Scrub granted values from
            # every diagnostic string field before the result reaches gateway
            # logs and the persisted last_error. ``status`` is exempt: the
            # launcher emits it from a closed vocabulary (ok/skip/done/report/
            # error) and the caller only compares it against those literals,
            # so it can neither carry a secret nor be rendered — while a vault
            # value that happens to equal one of those tokens would otherwise
            # rewrite a successful run into an unrecognised (failed) status.
            if scrub_env and isinstance(parsed, dict):
                for k, v in parsed.items():
                    if k != "status" and isinstance(v, str):
                        parsed[k] = _scrub_grant_values(v, scrub_env)
            if isinstance(parsed, dict):
                # A started script cannot ask for the rerun, nor claim the launcher's
                # integrity refusal (which the runner alerts on and never counts).
                parsed.pop(_CONFIG_SAVE_REFUSED, None)
                parsed.pop("integrity_refused", None)
                parsed.pop("policy_refused", None)
                parsed.pop("missing", None)
                _log_run_timings(job_id, exited_at - spawned_at, parsed.pop("timings", None))
                parsed.update(output)
            return parsed
        except (json.JSONDecodeError, LookupError):
            # Redact BEFORE truncating: slicing first could cut a credential at
            # the boundary, leaving its unredacted head in the diagnostic. Same
            # split as the stderr tail above: the grant scrub reads the WHOLE
            # capture (shapeless values, cheap exact replacement), pattern
            # ``redact`` reads a HEAD window overshooting the kept region by
            # ``_REDACT_STRADDLE_MARGIN``.
            scrubbed_out = _scrub_grant_values(stdout, scrub_env)
            return {
                "status": "error",
                "error": f"Bad output: {_redacted_head(scrubbed_out, _MAX_BAD_OUTPUT_HEAD)}",
                **output,
            }
    except subprocess.TimeoutExpired:
        return {
            "status": "error",
            "error": f"Script timed out after {timeout}s",
            **timed_out_output,
        }
    except SandboxUnavailableError as exc:
        # Same reasoning as run_command_sandboxed: a host with no sandbox backend
        # must surface a failed job carrying the remedy, not an escaping
        # exception the scheduler cannot attribute to this job.
        return {"status": "error", "error": f"{_SANDBOX_UNAVAILABLE_PREFIX}{exc}"}
    finally:
        if refused_mark is not None:
            os.close(refused_mark)
        retract_session_token(script_session_token)
        Path(launcher_path).unlink(missing_ok=True)
        Path(secret_path).unlink(missing_ok=True)
        for private_dir in filter(None, (secret_dir, pinned_dir)):
            shutil.rmtree(private_dir, ignore_errors=True)
        if not cron_scratch_used:
            _discard_unused_cron_scratch(cron_scratch)
        if sandbox_cleanup:
            Path(sandbox_cleanup).unlink(missing_ok=True)


_MAX_COMMAND_OUTPUT = 65536  # 64KB cap

# How much of a failed command's stderr its run keeps, in characters, taken from
# the END. Room for a long traceback in full, inside the history trace's 50KB cap
# while the text takes one byte a character.
_MAX_COMMAND_STDERR = 32 * 1024

# How much of a failed command's stdout its run keeps, in characters, taken from
# the START. The trace keeps its head and stdout comes first, so with the stderr
# above this fits the 50KB cap, and the stderr end is not cut away behind stdout,
# while the text takes one byte a character.
_MAX_FAILED_COMMAND_STDOUT = 16 * 1024

# A failed run's stdout cut moves back to a line break only when that loses at
# most this many chars; past it the cut lands mid-line, so one over-long line
# does not empty the kept text.
_LINE_CUT_SLACK = 1024

# Leads a cron failure caused by the fail-closed sandbox rather than by the job
# itself. The distinction matters to the reader: the job is fine, the host cannot
# isolate it, and the remedy is a config opt-in — which the wrapped message
# carries verbatim.
_SANDBOX_UNAVAILABLE_PREFIX = "Error: Cron could not run in an OS sandbox: "


def _resolve_command_shell() -> str | None:
    """Return an absolute path to a POSIX shell for ``sh -c`` command crons.

    Command crons are authored as POSIX shell one-liners (and vetted by
    ``mcp_cron._vet_shell_command`` under POSIX quoting), so cmd.exe is NOT a
    substitute — a missing shell must fail loudly rather than silently changing
    the command language. Returns ``None`` when no POSIX-strict shell can be
    found, which makes the caller refuse the job with a legible error.

    Windows always returns ``None``, and that is unchanged and deliberate:
    cmd.exe is not POSIX at all, and the Windows shell layout (Git-for-Windows's
    ``sh.exe``, its PATH, its trusted-path story) has none of the fixed
    system-shell guarantees the POSIX branch below relies on. ``script`` crons,
    whose body is scanned in full, remain the supported path there.

    On POSIX the candidate is probed rather than assumed, because a trusted
    ``sh`` may be bash: ``/bin/sh -> bash`` is the default on AL2023, RHEL and
    Fedora, and macOS's ``/bin/sh`` is bash-in-POSIX-mode. Such a shell is
    accepted when invoked so it refuses brace expansion — see
    ``_shell_is_posix_strict`` for the two forms and the order they are tried in.
    """

    # On Windows there is no shipped shell whose language matches what
    # mcp_cron._vet_shell_command was written against: cmd.exe is not POSIX at
    # all, and Git-for-Windows's sh.exe IS bash. Refuse rather than route the
    # vetted string through a shell that widens its language.
    if platform_compat.IS_WINDOWS:
        return None
    # POSIX: NEVER consult PATH (shutil.which("sh")). PATH may contain an
    # agent-writable directory that precedes /bin — an agent can plant
    # ``~/.local/bin/sh`` that fingerprints the probe input, passes the strict
    # test, then does something different when called with the real cron. Even
    # inside `cc`-mode isolation the agent-planted binary runs, and `cc` leaves
    # ``.ssh`` reachable, so this is a private-key-exposure vector. Instead,
    # walk a small fixed list of trusted system shell paths. Some hosts perform
    # brace expansion under the `sh` name (Linux `/bin/sh -> bash` is the default
    # on AL2023 / RHEL / Fedora; macOS /bin/sh is bash-in-POSIX-mode), so PROBE
    # the candidate: dash / ash / a real POSIX sh preserve the literal as
    # invoked, and a bash-as-sh preserves it once brace expansion is switched
    # off. The probe tries the plain form FIRST, so a genuinely POSIX-strict
    # shell resolves exactly as it always has and its argv is unchanged.
    for candidate in ("/bin/sh", "/usr/bin/sh"):
        if os.path.isfile(candidate) and _shell_is_posix_strict(candidate):
            return candidate
    return None


# Per-shell-path memoization for the POSIX-strict probe: ``True`` for a shell
# that passed, kept for the life of the gateway process, or the ``_now()`` at
# which its last probe failed. The probe itself spawns a child, so a passing
# candidate is fingerprinted at most once per process and a subsequent command
# cron with the same resolved shell does no extra work. A failure is believed
# only for ``_POSIX_STRICT_RETRY_SECS``: the probe fails for reasons that pass
# on their own (its timeout on a busy host, a fork refused with EAGAIN, a sandbox
# launch that fails once, an interpreter ENOENT outliving run_limited's retry
# budget), and a failure kept for the process life refused every later command
# cron until a restart, each refusal counting toward the job's auto-pause limit.
_POSIX_STRICT_CACHE: dict[str, bool | float] = {}
# How long a failed probe is believed before the shell is probed again. Each
# round costs up to two sandboxed children per shell, so a host whose probe
# always fails pays one round per shell per interval, not one per cron run.
_POSIX_STRICT_RETRY_SECS = 300.0
_now = time.monotonic
# Shells that need `+B` to stop brace-expanding, recorded BY THE PROBE so the
# executor runs the form the probe proved. Separate from the verdict cache above
# because "is this shell usable" and "how must it be invoked" are two answers,
# and collapsing them is what let the probe and the executor drift apart.
_BRACE_OFF_SHELLS: dict[str, bool] = {}
# Per shell with a believed failed probe: did every form fail to launch on this gateway's
# own interpreter, which an update removed (``is_own_install_removed``).
_FAILED_ON_REMOVED_INSTALL: dict[str, bool] = {}
# bash's command-line spelling of `set +B` (brace expansion off). dash/ash reject
# it, which is exactly why it is never tried first: an unknown-option refusal
# would look like a failing shell.
_BRACE_OFF_FLAG = "+B"
# Serializes the check-probe-record sequence in ``_shell_is_posix_strict``. Up to
# ``_MAX_CRON_WORKERS`` command crons resolve the shell concurrently, and the two
# maps above are only coherent if one probe of a shell owns them from the cache
# miss to the record. Unserialized, a second probe that started on the same cold
# cache and then failed transiently would pop the brace-off record a first probe
# had just proved, and the first caller's executor would read the plain form and
# run with brace expansion ON. A cache hit is the steady state, so the lock is
# contended only on each shell's first probe and, while a shell keeps failing,
# on one re-probe round per ``_POSIX_STRICT_RETRY_SECS``; a round can hold it
# for two children's timeouts and ENOENT backoffs, which concurrent command
# crons wait out.
_SHELL_PROBE_LOCK = threading.Lock()
# The failure stamps (``_POSIX_STRICT_CACHE`` values) the calling thread's last shell
# resolution was refused on, one per refused candidate, and whether each failed on the
# removed install. Thread-local because each command cron resolves its shell on its own
# pool thread; ``run_command_sandboxed`` resets it before resolving and reads it after.
_SHELL_PROBE_STATE = threading.local()
# Per job id, the failure stamps that job was last charged a failure for. A probe
# failure is shared by every command cron, so each job counts it once, on its
# first refusal from it, whichever job's run happened to probe: a job firing
# faster than the retry interval reaches the re-probe unpaused, and one that only
# ever meets another job's fresh failure still counts each one. A refusal that
# shares any stamp with the charged ones is the same round: with both candidate
# shells failing, a run can re-probe one while the other's stamp is still
# believed, and that is not a second failure for the job. Under
# ``_SHELL_PROBE_LOCK``.
_SHELL_REFUSAL_CHARGED: dict[str, tuple[float, ...]] = {}


def _reset_shell_probe_state() -> None:
    _SHELL_PROBE_STATE.refused_at = _SHELL_PROBE_STATE.refused_install_gone = ()
    _SHELL_PROBE_STATE.refused_disk_full = False


def _shell_refusal_already_charged(job_id: str | None) -> bool:
    """Whether *job_id* was already charged for the failure the last refusal came from."""

    stamps = getattr(_SHELL_PROBE_STATE, "refused_at", ())
    if not stamps or job_id is None:
        return False
    with _SHELL_PROBE_LOCK:
        if set(stamps) & set(_SHELL_REFUSAL_CHARGED.get(job_id, ())):
            return True
        _SHELL_REFUSAL_CHARGED[job_id] = stamps
        return False


def _argv_for_form(shell: str, command: str, brace_off: bool) -> list[str]:
    """Build the argv for one invocation form. The only place the form is spelled."""

    if brace_off:
        return [shell, _BRACE_OFF_FLAG, "-c", command]
    return [shell, "-c", command]


def _command_argv(shell: str, command: str) -> list[str]:
    """Build the argv that runs *command* under *shell*, in the PROVEN form.

    The single builder both ``_shell_is_posix_strict`` and
    ``run_command_sandboxed`` go through. Before this existed each wrote its own
    ``[shell, "-c", ...]`` literal, so a resolver that accepted a new invocation
    form would have left the probe proving a form the executor never used — the
    probe would still pass while the command ran under brace expansion.

    A shell absent from ``_BRACE_OFF_SHELLS`` gets the plain form, which is both
    the historical behaviour and the right default for a caller that resolved a
    shell without probing it (tests monkeypatch ``_resolve_command_shell``).
    """

    return _argv_for_form(shell, command, _BRACE_OFF_SHELLS.get(shell, False))


def _shell_is_posix_strict(shell: str) -> bool:
    """Return True iff *shell* can be invoked so it refuses brace expansion.

    Runs ``echo x.{a,a}`` under *shell* in an OS sandbox (strict tier, cron env)
    and requires the OUTPUT to be the literal ``x.{a,a}``. Two forms are tried,
    in this order, and the one that passes is recorded for the executor:

    1. ``<shell> -c ...`` — dash / ash / a real POSIX sh preserve the literal.
       Tried first so a POSIX-strict shell keeps its exact current argv.
    2. ``<shell> +B -c ...`` — bash's brace expansion switched off at the
       command line. A trusted-path bash-as-``sh`` (the Linux default) then
       satisfies the same property, instead of the whole feature being refused
       on the most common Linux configuration.

    Requiring the literal is what protects the vet gate
    (``mcp_cron._vet_shell_command``), which tokenizes the stored string once:
    a runtime re-expansion would widen what a deny-list can see. The gate also
    refuses brace-expansion SYNTAX at storage time, so a command cannot switch
    expansion back on and have anything left to expand — that refusal is what
    makes accepting form 2 safe, and removing either half re-opens the hole.

    The probe is SANDBOX-ROUTED as a defense-in-depth belt on the fixed
    trusted-path lookup in ``_resolve_command_shell``. If a future change ever
    widens that resolver to consult PATH again, the sandbox wrap here still
    denies an agent-planted shim the un-isolated execution it would need.

    A pass is cached for the life of the process. A failure is cached for
    ``_POSIX_STRICT_RETRY_SECS`` and then probed again, under the same lock, so
    a failure that passes on its own does not refuse command crons until a
    gateway restart. A full disk says nothing about the shell, so that failure is
    not cached; its stamp is the start of the current interval, so a job counts it
    once per interval, like a cached one. A sandbox backend ``detect_backend``
    cached as ``none`` is not a failure that passes: unless
    ``agent.sandbox_allow_unsandboxed_exec`` lets the probe run unconfined,
    ``wrap_argv`` refuses every re-probe on it until a restart, which is why
    ``_no_command_shell_message`` says so.
    """

    with _SHELL_PROBE_LOCK:
        cached = _POSIX_STRICT_CACHE.get(shell)
        if cached is True:
            return True
        if cached is not None and _now() - cached < _POSIX_STRICT_RETRY_SECS:
            _note_refusal(cached, _FAILED_ON_REMOVED_INSTALL.get(shell, False))
            return False
        # Whether every form failed to launch on this gateway's removed interpreter:
        # each probe records its own failure's cause, so a refusal with another cause
        # (a sandbox that refuses the wrap, a timeout, a wrong answer) is not tagged.
        install_gone = True
        _SHELL_PROBE_STATE.probe_disk_full = False
        for brace_off in (False, True):
            _SHELL_PROBE_STATE.probe_install_gone = False
            passed = _probe_one_form(shell, brace_off)
            install_gone = install_gone and _SHELL_PROBE_STATE.probe_install_gone
            if passed:
                # Record the form only once it has PASSED, and record nothing on the
                # way there: the executor reads this map, so a form written while
                # still being tested would be visible to a concurrent command cron.
                _BRACE_OFF_SHELLS[shell] = brace_off
                _POSIX_STRICT_CACHE[shell] = True
                return True
        # No form worked: leave no brace-off record behind for a shell this resolver
        # refuses, so a later caller cannot inherit the last form tried.
        _BRACE_OFF_SHELLS.pop(shell, None)
        if _SHELL_PROBE_STATE.probe_disk_full:
            _SHELL_PROBE_STATE.refused_disk_full = True
            _note_refusal(_now() // _POSIX_STRICT_RETRY_SECS * _POSIX_STRICT_RETRY_SECS, False)
            return False
        _FAILED_ON_REMOVED_INSTALL[shell] = install_gone
        _POSIX_STRICT_CACHE[shell] = failed_at = _now()
        _note_refusal(failed_at, install_gone)
        return False


def _note_refusal(failed_at: float, removed: bool) -> None:
    state = _SHELL_PROBE_STATE
    state.refused_at = getattr(state, "refused_at", ()) + (failed_at,)
    state.refused_install_gone = getattr(state, "refused_install_gone", ()) + (removed,)


def _probe_one_form(shell: str, brace_off: bool) -> bool:
    """Run the brace-expansion probe once, in the requested invocation form.

    The child runs as a cron run does, so one whose launch a config save refused under
    its pin runs once more: a failed probe is believed for ``_POSIX_STRICT_RETRY_SECS``
    and refuses every command cron meanwhile.
    """

    try:
        proc = _run_sandboxed_once_more_after_a_config_save(
            _argv_for_form(shell, "echo x.{a,a}", brace_off), "strict", _clean_cron_env(), 5
        )
    except OSError as exc:
        # Deferred for mcp-core's import budget (``test_mcp_helper_after_first_calls_budget``
        # lists no ``kiro_crew.acp`` module); a gateway already loaded it, so it reads no file.
        from kiro_crew.agent_sdk.drivers.acp_vocab import is_own_install_removed

        # Read by ``_shell_is_posix_strict``: this failure's cause, for the refusal's tag.
        _SHELL_PROBE_STATE.probe_install_gone = is_own_install_removed(exc)
        if exc.errno in (errno.ENOSPC, errno.EDQUOT):
            _SHELL_PROBE_STATE.probe_disk_full = True
        return False
    except (subprocess.SubprocessError, SandboxUnavailableError):
        return False
    return proc.returncode == 0 and proc.stdout.strip() == "x.{a,a}"


def _trim_blank_edges(text: str) -> str:
    """*text* without its leading and trailing blank lines; inner lines are kept."""
    lines = text.rstrip().splitlines()
    start = 0
    while start < len(lines) and not lines[start].strip():
        start += 1
    return "\n".join(lines[start:])


def _command_stderr_tail(text: str) -> str:
    """The end of a failed command's redacted stderr, at most ``_MAX_COMMAND_STDERR`` chars.

    A cut lands on a line break and a note leads the kept end, naming how many
    lines it left out. A last line longer than the whole limit keeps its end,
    under a note that says the start was cut.
    """
    text = _trim_blank_edges(text)
    if len(text) <= _MAX_COMMAND_STDERR:
        return text
    tail = text[-_MAX_COMMAND_STDERR:]
    if text[-len(tail) - 1] != "\n" and "\n" in tail:
        tail = tail[tail.find("\n") + 1 :]
    dropped = text[: len(text) - len(tail)]
    if not dropped.endswith("\n"):
        return f"[start cut: the error output exceeded {_MAX_COMMAND_STDERR // 1024}KB]\n{tail}"
    count = dropped.count("\n")
    return f"[first {count} line{'' if count == 1 else 's'} omitted]\n{tail}"


# A one-line failure reason leads with "Error: ". A result an older build
# stored leads with "❌ " instead, so a reader strips either.
_ERROR_LEADS = ("Error: ", "❌ ")  # emoji-ok: matches stored older results


def _strip_error_lead(text: str) -> str:
    """``text`` without its leading failure marker, in either form."""
    for lead in _ERROR_LEADS:
        if text.startswith(lead):
            return text[len(lead) :]
    return text


_DISK_FULL_MESSAGE = (
    "Error: The command did not start because the disk is full. Free some space. The next "
    "run then works without a restart."
)


def _no_command_shell_message() -> str:
    """The refusal a command cron gets when ``_resolve_command_shell`` finds nothing.

    Worded per platform because the two refusals have different causes and
    different remedies. On Windows it is by design and permanent. On POSIX it is
    this host: neither trusted ``sh`` passed the probe, and naming Windows there
    would send a macOS or Linux operator looking for a cause that does not apply
    to their machine.
    """

    if platform_compat.IS_WINDOWS:
        return (
            "Error: No POSIX shell available to run this command cron. Command "
            "crons execute with `sh -c` under POSIX-sh semantics (what the "
            "storage-time vet gate assumes); Windows ships no such shell "
            "(Git for Windows's sh.exe is bash and would widen the language "
            "past the vet). Use a script cron or an LLM `message` cron on "
            "this platform, or run the gateway under POSIX."
        )
    return (
        "Error: No usable POSIX shell to run this command cron. Command crons run "
        "only under /bin/sh or /usr/bin/sh (never $PATH), and the one used must "
        "pass a sandboxed probe proving it leaves `echo x.{a,a}` unexpanded when "
        "invoked as `sh -c` or `sh +B -c` (brace expansion would widen the "
        "command past what the storage-time vet gate checked). Neither passed on "
        "this host: the shell is missing, expands braces even with `+B`, or the "
        "OS sandbox refused to start the probe. Use a script cron or an LLM "
        "`message` cron until that is fixed. A failed probe is believed for "
        f"{int(_POSIX_STRICT_RETRY_SECS // 60)} minutes and then run again by the "
        "next command cron, so a fixed shell or a probe that failed once (a "
        "timeout on a busy host, a refused fork) needs no gateway restart. A "
        "sandbox backend that failed its own check is different: that result is "
        "kept until the gateway restarts, so once the sandbox works, restart Kiro "
        "Crew (`kirocrew restart`, or quit and reopen the app)."
    )


@_once_more_after_a_config_save
def run_command_sandboxed(
    command: str,
    timeout: int = 300,
    job_id: str | None = None,
    secret_env: dict[str, str] | None = None,
    secret_env_pin: str = "",
    job_env: dict[str, str] | None = None,
    run_cancelled: Callable[[], bool] | None = None,
) -> dict:
    """Run a shell command in a sandboxed subprocess via wrap_argv().

    ``run_cancelled`` is as in :func:`run_script_sandboxed`.

    Returns: {"status": "ok"|"error"|"cancelled", "output": "...", "exit_code": N}, plus
    ``install_removed`` (True when the launch, or every probe behind a no-shell refusal,
    failed on this gateway's own interpreter, which an update removed).

    ``secret_env``/``secret_env_pin`` exist only as a fail-closed guard:
    secret grants apply to SCRIPT jobs exclusively (a pin over the command
    TEXT cannot cover the bytes of a helper file the command invokes), and
    every product surface refuses to store one for a command job — so a
    non-empty grant here means the store was edited outside the product, and
    the run refuses rather than executing with or without the secrets.
    """
    if secret_env:
        return {
            "status": "error",
            "output": "Error: secret grants apply only to script jobs; this "
            "command job carries a grant the product could not have written — "
            "remove it from the cron store.",
            "exit_code": -1,
        }
    # Claimed BEFORE the shell probe: on a cold _POSIX_STRICT_CACHE the probe
    # can sit in run_limited's interpreter-ENOENT backoff for seconds, and a
    # cancel in that window must be recorded (in _SPAWNING_JOBS) so the
    # pre-spawn check below skips the launch instead of running the command.
    #
    # The secret-grant refusal above stays AHEAD of the claim: it fails closed
    # without doing any work, so it must not take a slot it would only release.
    #
    # A refusal returns WITHOUT touching spawn or cancellation state -- that state
    # belongs to the run already in flight -- and reports "skipped" rather than
    # "error" so an overlapping wake costs no auto-pause strike. See the script
    # path for the full rationale.
    if not _begin_spawn(job_id):
        return {
            "status": "skipped",
            "output": "Another run of this job is already starting or running",
            "exit_code": -1,
        }
    # True while the claim is still ours to release. _finish_spawn and
    # _abandon_spawn each end the spawn and clear it; the finally below covers
    # every other exit, or a leaked claim would make _begin_spawn refuse every
    # later wake of this job for the life of the process.
    spawn_claimed = True
    # mode="cc" (not "standard"): the command string is fully model-supplied via
    # cron_add and executes outside the kiro-cli ACP permission/hook flow, so this
    # is a low-trust exec path. "cc" hides the credential dirs/files (.aws, .kube,
    # .netrc, .git-credentials, .npmrc, .pypirc, .kirocrew/.env) and scrubs the
    # agent-denied env keys, while deliberately leaving ~/.ssh reachable so a
    # legitimate command cron can still do git/scp/rsync over SSH. "strict" would
    # additionally hide ~/.ssh but break those workflows; the residual .ssh
    # exposure is covered by the storage-time deny-list (mcp_cron._vet_shell_command,
    # which blocks any .ssh reference) — the primary control. This sandbox is
    # defense-in-depth and is bypassed when the OS backend falls back to "none"
    # (e.g. macOS >= 26 — see _clean_cron_env).
    #
    # wrap_argv is INSIDE the try: on a host with no OS sandbox backend (every
    # Windows host) it fail-closes by raising, and outside the try that escaped
    # this function entirely — the scheduler's caller saw a bare exception
    # instead of a job it could mark failed, so the remedy never reached the user.
    sandbox_cleanup: str | None = None
    # Per-run temp dir, as in run_script_sandboxed.
    cron_scratch: Path | None = None
    cron_scratch_used = False
    # The read end of the launcher's stopped-before-exec pipe, as in run_script_sandboxed.
    refused_mark: int | None = None
    try:
        # Inside the claim (see above) AND inside the try: the probe can raise on
        # a host with no OS sandbox backend, and that has to reach the handlers
        # below as a job the scheduler can mark failed.
        # A BOM or CRLF script would run under the shell as other bytes than saved.
        # Inside the claim, so a cancel during a slow read is still seen below.
        if not platform_compat.IS_WINDOWS:
            from kiro_crew.script_line_endings import line_ending_refusal

            if line_endings := line_ending_refusal(command):
                return {"status": "error", "output": line_endings, "exit_code": -1}
        _reset_shell_probe_state()
        shell = _resolve_command_shell()
        if shell is None:
            text = (
                _DISK_FULL_MESSAGE
                if _SHELL_PROBE_STATE.refused_disk_full
                else _no_command_shell_message()
            )
            refused = {"status": "error", "output": text, "exit_code": -1}
            if (found := getattr(_SHELL_PROBE_STATE, "refused_install_gone", ())) and all(found):
                refused["install_removed"] = True
            if _shell_refusal_already_charged(job_id):
                # This job already counted the probe failure this refusal came
                # from: the gateway leaves it out of the auto-pause count, so a
                # job firing more often than the retry interval reaches the
                # re-probe instead of pausing before it.
                refused["shell_refusal_cached"] = True
            return refused
        argv = _command_argv(shell, command)
        cron_scratch = _allocate_cron_scratch(job_id)
        seen = published_config_files()
        with held_unsealed_note() as at_launch:
            sandboxed_argv, sandbox_cleanup = wrap_argv(
                argv,
                mode="cc",
                extra_private_dirs=(str(cron_scratch),) if cron_scratch is not None else (),
            )
        sandboxed_argv = cgroup_scope_argv(sandboxed_argv)  # cgroup DoS ceiling
        clean_env = _clean_cron_env()
        # A command has no launcher to read stdin first, so the shared key is in its
        # environment; its value is scrubbed from what the run reports below.
        shared_key = _shared_kiro_api_key(clean_env)
        if shared_key:
            clean_env[_SHARED_KEY] = shared_key
        _overlay_job_env(clean_env, job_env, granted=False, job_id=job_id)
        if cron_scratch is not None:
            # The whole temp triple, not only the keys the gateway carried, so
            # a child under a unit with no TMPDIR stops defaulting to /tmp.
            clean_env.update(tmp_env(cron_scratch))
        if _cancel_recorded(job_id, run_cancelled):
            # Cancelled before the spawn, in the probe's backoff (the registry) or
            # anywhere earlier (the run's claim). Report it WITHOUT spawning:
            # a spawn-then-kill would still run the command until the signal
            # lands. No child exists, so consume the flag here so it cannot
            # leak into this job's next run.
            spawn_claimed = False
            _abandon_spawn(job_id)
            return {
                "status": "cancelled",
                "output": "Cancelled by user",
                "exit_code": -1,
            }
        refused_mark, refused_fds = launch_refused_pipe(clean_env, sandbox_cleanup)
        try:
            proc = popen_limited(
                sandboxed_argv,
                stdin=None,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=clean_env,
                pass_fds=refused_fds,
                start_new_session=True,
                abort_retry=lambda: _spawn_cancelled(job_id),
                unsealed=at_launch,
                # Locale decoding, on purpose: an arbitrary command writes in
                # the host's encoding, and forcing UTF-8 with errors="replace"
                # would turn every other byte into U+FFFD before delivery.
                text=True,  # subprocess-encoding: locale
            )
        except Exception:
            # See the script path: no child exists, so clear any recorded cancel
            # rather than let it leak into this job's next run.
            spawn_claimed = False
            if _abandon_spawn(job_id):
                return {
                    "status": "cancelled",
                    "output": "Cancelled by user",
                    "exit_code": -1,
                }
            raise
        finally:
            for fd in refused_fds:
                os.close(fd)
        spawn_claimed = False
        cron_scratch_used = True
        if _finish_spawn(job_id, proc):
            # Cancel raced the successful spawn; the child is live and
            # unregistered, so kill it rather than report a stop that never
            # happened.
            _kill_proc_group(proc)
            _drain_after_kill(proc, job_id)
            at_launch.finished()
            cron_scratch_used = False  # owner never recorded; see the script path
            # As in the post-communicate cancellation below, a cancelled command
            # cron reports the child's returncode (the signal), not -1.
            return {
                "status": "cancelled",
                "output": "Cancelled by user",
                "exit_code": proc.returncode,
            }
        cancelled = False
        try:
            if not _record_cron_scratch_owner(cron_scratch, proc):
                _kill_proc_group(proc)
                _drain_after_kill(proc, job_id)
                cron_scratch_used = False  # see the script path
                return {"status": "error", "output": _SCRATCH_OWNER_ERROR, "exit_code": -1}
            try:
                output, stderr_out = proc.communicate(timeout=timeout)
            except subprocess.TimeoutExpired as timed_out:
                exited = _output_of_an_exited_child(proc, timed_out, job_id)
                if exited is None:
                    _kill_proc_group(proc)
                    _drain_after_kill(proc, job_id)
                    return {
                        "status": "error",
                        "output": f"Error: Command timed out after {timeout}s",
                        "exit_code": -1,
                        "timed_out": True,
                    }
                output, stderr_out = exited
            if shared_key:
                # Before any cut, so a severed value cannot slip past.
                output = _scrub_grant_values(output, {_SHARED_KEY: shared_key})
                stderr_out = _scrub_grant_values(stderr_out, {_SHARED_KEY: shared_key})
        finally:
            at_launch.finished()
            if job_id:
                cancelled = _unregister_proc(job_id, proc)
        if cancelled:
            return {
                "status": "cancelled",
                "output": "Cancelled by user",
                "exit_code": proc.returncode,
            }
        if len(output) > _MAX_COMMAND_OUTPUT:
            # Redacted over a window past the cut first, so a value the cut severs is masked whole.
            output = (
                _redacted_head(output, _MAX_COMMAND_OUTPUT)
                + "\n\n[truncated — output exceeded 64KB]"
            )
        if proc.returncode != 0:
            # Redacted before the cut below, for the reason given for stderr.
            stdout_text = _trim_blank_edges(redact(output, escaped_quotes=True))
            if len(stdout_text) > _MAX_FAILED_COMMAND_STDOUT:
                head = stdout_text[:_MAX_FAILED_COMMAND_STDOUT]
                if head.rfind("\n") >= len(head) - _LINE_CUT_SLACK:
                    head = head[: head.rfind("\n")]
                stdout_text = (
                    head + f"\n[truncated — output exceeded {_MAX_FAILED_COMMAND_STDOUT // 1024}KB]"
                )
            # A command that dies hard leaves its diagnosis last: report the
            # stderr tail, not the head, so a chatty startup warning can't
            # displace the terminal error. Redact the complete stderr BEFORE
            # truncating: slicing first could cut off a credential's
            # detectable prefix (e.g. the scheme of a token-bearing URL),
            # letting the raw secret tail through redaction.
            stderr_text = (
                _command_stderr_tail(redact(stderr_out.rstrip(), escaped_quotes=True))
                if stderr_out
                else ""
            )
            # An empty stream is left out, so a stderr-only failure does not
            # read as a run of empty lines.
            sections = [f"Warning: Exit code {proc.returncode}", stdout_text]
            if stderr_text:
                sections.append(f"stderr:\n{stderr_text}")
            # The streams also travel apart, for the failure alert's layout.
            failed = {
                "status": "error",
                "output": "\n\n".join(s for s in sections if s),
                "exit_code": proc.returncode,
                "stdout": stdout_text,
                "stderr": stderr_text,
            }
            if refused_by_config_save(stderr_out, seen, refused_mark):
                failed[_CONFIG_SAVE_REFUSED] = True
            return failed
        return {"status": "ok", "output": output, "exit_code": 0}
    except SandboxUnavailableError as exc:
        return {
            "status": "error",
            "output": f"{_SANDBOX_UNAVAILABLE_PREFIX}{exc}",
            "exit_code": -1,
        }
    except Exception as exc:
        # Deferred for the import budget named in ``_probe_one_form``.
        from kiro_crew.agent_sdk.drivers.acp_vocab import is_own_install_removed

        crashed = {"status": "error", "output": f"Error: Command failed: {exc}", "exit_code": -1}
        return {**crashed, "install_removed": is_own_install_removed(exc)}
    finally:
        if refused_mark is not None:
            os.close(refused_mark)
        if spawn_claimed:
            # Left this function without ever reaching _finish_spawn or
            # _abandon_spawn -- an early return or a raised error. Release the
            # claim, or _begin_spawn refuses every future wake of this job.
            _abandon_spawn(job_id)
        if not cron_scratch_used:
            _discard_unused_cron_scratch(cron_scratch)
        if sandbox_cleanup:
            Path(sandbox_cleanup).unlink(missing_ok=True)


# The rest of the module lives in the owners below, lowest layer first. A name an owner
# binds is read from it, and a patch through this module reaches every module holding
# the name (:mod:`kiro_crew._facade_mirror`). Owners never import this module. New
# script-cron code goes to the owner of its job, or to a new ``cron_script_<role>.py``.
_OWNERS = (
    "kiro_crew.cron_script_child_env",
    "kiro_crew.cron_script_redaction",
    "kiro_crew.cron_script_paths",
    "kiro_crew.cron_script_grants",
    "kiro_crew.cron_script_verified",
    "kiro_crew.cron_script_procs",
    "kiro_crew.cron_script_mcp",
    "kiro_crew.cron_script_context",
)
for _owner in _OWNERS:
    _importlib.import_module(_owner)
#: Name the facade serves but does not bind -> the owner that answers a read of it.
_EXPORTS: dict[str, str] = {}
_EXPORTS.update(_facade_mirror.install(_sys.modules[__name__], _OWNERS, excluded=()).served)
_sys.modules[__name__].__class__ = _facade_mirror.MirroredModule
__all__ = sorted(n for n in set(globals()) | set(_EXPORTS) if not n.startswith("_"))
if TYPE_CHECKING:  # the names an owner serves, for type checkers and IDEs
    from kiro_crew import agent_scratch  # noqa: F401
    from kiro_crew import mcp_structured_text as _structured_text  # noqa: F401
    from kiro_crew.agent_discovery import _read_agent_spec  # noqa: F401
    from kiro_crew.atomic_write import replace_with_retry  # noqa: F401
    from kiro_crew.config.loader import CONFIG_DIR_NAME, read_local_secret  # noqa: F401
    from kiro_crew.config.paths import data_home, kiro_agents_dir  # noqa: F401
    from kiro_crew.config.sections_agent_env import _agent_env_denied  # noqa: F401
    from kiro_crew.cron_script_child_env import (  # noqa: F401
        _CRON_ENV_DENY,
        _GRANTED_ENV_KEYS,
        CHILD_PERSISTENCE_EXIT_CODE,
        CHILD_PERSISTENCE_PREFIX,
        _resolve_internal_secret,
        child_persistence_preflight,
    )
    from kiro_crew.cron_script_context import (  # noqa: F401
        _ACCOUNT_RESOURCE_RE,
        _BOT_CRON_SESSION_HINT,
        _CFN_PHYSICAL_NAME_RE,
        _CHATS_POLL_SECS,
        _CHATS_WAIT_SECS,
        _COULD_CARRY_DATA_OUT,
        _READS_AS_CREDENTIAL,
        _READS_AS_CREDENTIAL_BESIDE_ITS_NAME,
        _REFUSAL_CODE,
        _RESOURCE_NAME_RE,
        _RETURNED_KEPT_CHARS,
        Done,
        DoneError,
        Report,
        ReportError,
        ScriptContext,
        Skip,
        SkipError,
        _account_resource_apart,
        _changed_by_scan,
        _delivered_text,
        _keep_returned,
        _redact_deep,
        _redact_pair,
        _refusal_code,
        _refusal_reason,
        _refused_argument,
        _scan_reason,
        _scanned_tool_args,
        empty_dashboard_read,
        logger,
        require_bool_muted,
    )
    from kiro_crew.cron_script_grants import (  # noqa: F401
        _GRANT_EPOCHS_LOCK,
        _MAX_GRANTED_SCRIPT_BYTES,
        _MOUNTINFO_PATH,
        _SECRET_ENV_DENIED_EXACT,
        _SECRET_ENV_DENIED_PREFIXES,
        _SECRET_ENV_MAX_ENTRIES,
        _SECRET_ENV_NAME_RE,
        _SECRET_ENV_VAULT_NAME_RE,
        GRANT_PIN_MISSING_ERROR,
        GRANT_PIN_STALE_ERROR,
        GrantEpochsMasked,
        _grant_epoch,
        _grant_epochs_guard,
        _grant_epochs_path,
        _grant_pin_key,
        _pin_digest,
        _pin_payload,
        _read_grant_epochs,
        _resolve_secret_env,
        _vault_is_masked,
        _write_grant_epochs,
        bump_grant_epoch,
        commit_grant_epoch,
        compute_secret_env_pin,
        delivery_fingerprint,
        grant_epoch_ids,
        peek_grant_epoch,
        validate_secret_env_grant,
    )
    from kiro_crew.cron_script_mcp import (  # noqa: F401
        _HEADER_NAME_CHARS,
        _REMOTE_ANSWER_SECS,
        _STDERR_TAIL_READ_SPAN,
        _STOP_GRACE_SECS,
        KeptMcpServers,
        McpToolClient,
        McpToolError,
        _AnswerLines,
        _crew_agent_spec,
        _expanded,
        _joined_text,
        _placeholder_source,
        _refuse_uncallable_remote,
        _refuse_unlaunchable,
        _remote_headers,
        _RemoteMcpServer,
        _resolve_mcp_server,
        _ScriptToolCall,
        _switched_off_tools,
        _tool_gate_refusal,
        _tool_is_switched_off,
    )
    from kiro_crew.cron_script_paths import (  # noqa: F401
        _bundle_relative_spec,
        _case_alias_under,
        _data_home_spec,
        _samefile,
        _split_script_spec,
        _trusted_script_bundle_roots,
    )
    from kiro_crew.cron_script_procs import (  # noqa: F401
        _CANCELLED_PROC_JOBS,
        _CHILD_STOP_GRACE_SECS,
        _CHILD_STOP_POLL_SECS,
        _HELD_PIPES,
        _KILL_ESCALATION_GRACE_SECS,
        _MAX_TAIL_READ,
        _P,
        _PROCS_LOCK,
        _RUN_MARKS,
        _RUNNING_PROCS,
        _SPAWNING_JOBS,
        MAX_HELD_READS,
        _close_pipes,
        _drop_until_closed,
        _read_so_far,
        _read_what_it_holds,
        _resolve_safe_pgid,
        end_children,
        kill_running_process,
    )
    from kiro_crew.cron_script_redaction import (  # noqa: F401
        _MAX_SCRIPT_OUTPUT_TAIL,
        _PEM_BEGIN_LITERAL,
        _PEM_KEY_MARKER_RE,
        _PEM_SCAN_CARRY,
        _PEM_SCAN_CHUNK,
        _PEM_SEVERED_LABEL_RE,
        _REDACT_STRADDLE_MARGIN,
        _SCRIPT_EXIT_NEXT_STEP,
        _mask_from_open_block,
        _may_end_inside_begin_marker,
        _pem_open_label,
        _pem_state_before,
    )
    from kiro_crew.cron_session_rows import muted_apps_from_config, session_state_rows  # noqa: F401
    from kiro_crew.env import sanitize_spec_env  # noqa: F401
    from kiro_crew.hooks import FileTooLargeError, safe_read_file_bytes_nolink  # noqa: F401
    from kiro_crew.json_line import parse_json_object_line  # noqa: F401
    from kiro_crew.loopback_http import loopback_url_host  # noqa: F401
    from kiro_crew.loopback_http import loopback_urlopen  # noqa: F401
    from kiro_crew.mcp_gateway.claim import STUB_SESSION_TOKEN_ENV  # noqa: F401
    from kiro_crew.platform_compat import strip_extended_length_prefix  # noqa: F401
    from kiro_crew.port_resolution import resolve_serving_port  # noqa: F401
    from kiro_crew.sandbox import (  # noqa: F401
        _AGENT_DENIED_ENV_KEYS,
        CANONICAL_TEMP_KEYS,
        refuse_unaudited_on_dead_fs,
        run_limited,
    )
    from kiro_crew.secrets import SecretVault  # noqa: F401
    from kiro_crew.security import (  # noqa: F401
        _REDACTED_CREDENTIAL_TAG,
        _STREAM_HOLDBACK_JWT_MAX,
        REDACTED_CREDENTIAL_TAG,
        canonical_path_refusal,
        is_unverifiable_path_refusal,
        refuses,
        scan_exfiltration_urls,
    )
    from kiro_crew.security.blocked_links import blocked_links  # noqa: F401
    from kiro_crew.security.redaction import (  # noqa: F401
        _ARN_ACCOUNT_ID_12_DIGITS_RE,
        _BOT_ID_LENGTHS,
        _CDK_NAME_MAX_LEN,
        _CDK_WORDS,
        redact_credentials_with_records,
    )
    from kiro_crew.security.redaction_structured.compat import _TAG_HEAD  # noqa: F401
    from kiro_crew.sel import sel  # noqa: F401
    from kiro_crew.subprocess_utf8 import UTF8_TEXT  # noqa: F401
