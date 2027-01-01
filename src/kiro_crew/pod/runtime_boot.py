"""A pod's process entry points: the service boot, ``pod exec``, and refusals.

:func:`boot` is the body the service manager runs as ``kirocrew pod _run <name>``:
it prepares the isolated home and ``exec``s the worktree's own gateway (Windows
supervises it instead). :func:`exec_in_pod` runs an allowlisted verb in the same
environment through the shared :func:`pod_context`. Every terminal refusal is
recorded host-side so a launchd exit 0 stays legible.

Pod-home preparation, the per-pod env file and the platform flags are read from
their owning modules at call time -- :mod:`kiro_crew.pod.runtime` for the core --
because that is the namespace the pod suite patches.
"""

from __future__ import annotations

import contextlib
import os
import subprocess
import sys
from pathlib import Path

from kiro_crew import pinned_fs, pod_host_sign_in
from kiro_crew.inherited_signal_ignores import kept_across_exec
from kiro_crew.owner_only_files import mkdirs_owner_only
from kiro_crew.pod import detached, env_overrides, launchd
from kiro_crew.pod import provision as prov
from kiro_crew.pod import runtime, runtime_attestation, runtime_home, runtime_ports
from kiro_crew.pod import sign_in as pod_sign_in
from kiro_crew.pod import windows as win_backend
from kiro_crew.pod.config import (
    EXIT_PROVISIONING,
    EXIT_REFUSED_UNRECOVERABLE,
    TERMINAL_BOOT_EXIT_CODES,
    PodConfig,
)
from kiro_crew.pod.runtime import PodError


def _refuse(cfg: PodConfig, name: str, code: int, reason: str) -> int:
    """Print a FATAL for *reason*, record it, and return the terminal *code*.

    Every terminal exit goes through here so the record and the exit cannot drift.
    They did drift once: ``_run_internal`` prints "recorded at <path>" whenever it
    translates a terminal code for launchd, but only the OS-home refusal wrote the
    file, so the provisioning (3) and live-port (70) exits named a path that did
    not exist (found in review). Those two are translated to 0 on macOS exactly
    like 78 is, so they have the same legibility problem and need the same record.
    """
    print(f"FATAL: {reason}")
    _record_refusal(cfg, name, reason)
    return code


def terminal_exit_code(cfg: PodConfig, name: str, code: int) -> int:
    """The exit status to hand the SERVICE MANAGER for *code*.

    The record-conditional wrapper around :func:`kiro_crew.pod.launchd.launchd_exit_code`,
    and the ONLY translation callers should use. ``launchd_exit_code`` states the
    platform semantics (launchd restarts on non-zero, so a terminal refusal has to
    exit 0 or it loops every ``ThrottleInterval``); this adds the condition that
    makes exiting 0 honest.

    **Translating unconditionally was a real hole.** Exit 0 tells launchd the boot
    ended cleanly, and the only thing that keeps a refusal legible after that is
    the host-side note. If the note failed to land -- the write refused a planted
    link, the directory was unusable, the disk was full -- then translating anyway
    produces a pod that looks cleanly stopped with NO record anywhere of why, which
    is strictly worse than the restart loop the translation exists to prevent. So a
    terminal code is translated only when :func:`refusal_reason` confirms the record
    is actually readable; otherwise the honest non-zero survives and launchd's
    retry, noisy as it is, at least keeps the failure visible.

    Non-terminal codes and 0 pass through untouched on every platform, so ordinary
    crash recovery is unaffected.
    """
    if code not in TERMINAL_BOOT_EXIT_CODES:
        return code
    if not runtime.IS_MACOS:
        # systemd exempts these codes via RestartPreventExitStatus, so the honest
        # code is also the non-looping one there. Windows Task Scheduler has no
        # restart policy at all -- a task whose action exits non-zero is recorded
        # with that result and stays down -- so the honest code is already
        # terminal, and `windows.unit_state` reads that recorded result as the
        # crash signal. Nothing to translate on either.
        return code
    if refusal_reason(cfg, name) is None:
        print(
            f"kirocrew-pod: keeping exit {code} — the refusal could not be recorded at "
            f"{cfg.refusal_file(name)}, so exiting 0 would hide it entirely"
        )
        return code
    return launchd.launchd_exit_code(code)


def _record_refusal(cfg: PodConfig, name: str, reason: str) -> None:
    """Record a TERMINAL boot refusal for *name* on the HOST side.

    Best-effort by design: the refusal itself is already decided and printed, so a
    failure to write the note must not turn into a second failure mode. What it
    buys is legibility on macOS, where :func:`kiro_crew.pod.launchd.launchd_exit_code`
    has to exit 0 to stop launchd's restart loop and the refusal would otherwise
    be indistinguishable from a clean exit.

    **Refuses to write outside the pod plane, regardless of caller.** The name is
    re-validated here and the resulting path is proven to be a direct child of
    ``cfg.pods_dir`` before anything is published. That is defense in depth, not the
    primary control -- ``boot`` validates before entering its guarded region, so a
    path-shaped name should never arrive -- but the primary control is one caller's
    ordering and this is a property of the function. Without it, any future caller
    that records before validating turns a best-effort note into an arbitrary host
    write: ``pod _run /tmp/important`` would have atomically overwritten
    ``/tmp/important.refused``. Same reasoning as ``cleanup_home``'s independent
    name re-validation, and the same "protected on one path only is not protected"
    rule the pod runtime states elsewhere.
    """
    try:
        runtime.validate_name(name)
    except PodError:
        print(f"kirocrew-pod: refusing to record a refusal for invalid pod name {name!r}")
        return
    target = cfg.refusal_file(name)
    try:
        root = cfg.pods_dir.resolve()
        if target.resolve().parent != root:
            print(f"kirocrew-pod: refusing to write a refusal note outside {root}")
            return
    except OSError:
        # Cannot prove the location, so do not write. A missing note costs
        # legibility; an unproven one costs an arbitrary host file.
        return
    try:
        pinned_fs.write_file_pinned(
            target,
            f"{reason}\n",
            what="pod refusal note",
            mode=0o600,
            refusal=PodError,
        )
    except (OSError, PodError, ValueError):
        pass


def _clear_refusal(cfg: PodConfig, name: str) -> None:
    """Drop a stale refusal note so it only ever describes the LAST boot."""
    try:
        pinned_fs.unlink_pinned(cfg.refusal_file(name), what="pod refusal note")
    except (OSError, ValueError):
        pass


def refusal_reason(cfg: PodConfig, name: str) -> str | None:
    """The recorded terminal-refusal reason for *name*, or None if its last boot
    did not refuse. Unreadable is reported as refused-for-an-unknown-reason rather
    than as clean -- the file existing is itself the signal.

    Read through the PINNED no-follow chokepoint, the same one ``_record_refusal``
    publishes through. A by-name ``read_text`` here followed a link at the final
    component, so a planted ``<name>.refused`` symlink pointed at any host file the
    gateway could read made ``kirocrew pod ls`` print that file's contents under
    the note's own label -- a disclosure primitive on the exact path whose WRITE
    side was already pinned (found in review). A non-regular note is refused with a
    reason instead of being followed: the file existing still reports a refusal, so
    the signal survives while the contents never do.
    """
    target = cfg.refusal_file(name)
    try:
        text = pinned_fs.read_file_pinned(target, what="pod refusal note", refusal=PodError).strip()
    except FileNotFoundError:
        return None
    except PodError:
        return "boot refused (reason file is not a regular file; refusing to read it)"
    except (OSError, ValueError):
        return "boot refused (reason file unreadable)"
    return text or "boot refused (reason not recorded)"


def pod_context(cfg: PodConfig, name: str) -> tuple[Path, dict[str, str]]:
    """Resolve pod *name* to ``(its own kirocrew binary, its isolated env)``.

    The single seam every pod-scoped command goes through, so ``boot`` and
    :func:`exec_in_pod` cannot drift apart. Notably the env comes
    from :func:`build_pod_env`, which means a command run against a pod inherits
    the SAME messaging-credential scrubbing as the pod's own gateway — a
    hand-rolled env here would silently let a throwaway instance act as the live
    Slack / WeCom / Telegram identity. The pod's ``EMBEDDINGS=`` setting travels
    the same way, so a ``pod exec`` against an embedding-light pod does not
    quietly download the model the pod was booted to do without.

    Raises :class:`PodError` when the pod has no pinned checkout (never brought
    up from inside a checkout) or that checkout has no provisioned venv.
    """
    runtime.validate_name(name)
    env_data = runtime.read_env_file(cfg, name)
    checkout_str = env_data.get("CHECKOUT")
    if not checkout_str:
        raise PodError(
            f"pod {name!r} has no pinned checkout — run `kirocrew pod up {name}` "
            f"from inside a kirocrew checkout first"
        )
    checkout = Path(checkout_str).expanduser()
    bin_path = prov.venv_bin(checkout)
    if not (bin_path.exists() and os.access(bin_path, os.X_OK)):
        raise PodError(f"no kirocrew venv at {bin_path} (provision {name} first)")
    env = runtime.build_pod_env(
        cfg,
        cfg.home_dir(name),
        runtime_ports.derive_port(cfg, name),
        checkout,
        skip_model_download=runtime.embeddings_disabled(env_data),
    )
    # Only the pod's gateway (the unit's main process) is lent the host's sign-in;
    # a `pod exec` command is another process the host refuses, so it keeps the
    # pod's own sign-in instead of picking a bundle engine it cannot authenticate.
    env.pop(pod_host_sign_in.SOCKET_ENV, None)
    # build_pod_env starts from the CALLER's shell here, not the service's
    # environment, so the engine pins are the ones the pod's gateway holds.
    env = env_overrides.pod_engine_env(cfg, name, env, installed=True)
    applied, refused = env_overrides.overrides_from_env_data(
        env_data, checkout=checkout, home=cfg.home_dir(name), base_env=env
    )
    if env_overrides.engine_root_unhonoured(env_data, applied):
        raise PodError(env_overrides.engine_root_boot_refusal(name, refused))
    env.update(applied)
    return bin_path, env


# `pod exec` forwards to a real kirocrew, so it inherits the WHOLE CLI, including
# verbs that manage the HOST rather than one instance. This is an ALLOWLIST because
# the set of host-scoped verbs is open-ended: an unlisted verb is refused, so drift
# fails as "unavailable" rather than "operated on the user's live machine".
#
# A verb qualifies only if BOTH hold:
#   (a) every path it writes IMPLICITLY (anywhere the user did not name as a
#       destination) is inside `config_dir()`; and
#   (b) it deletes nothing outside `config_dir()`.
# An explicitly named output (`memory export -o FILE`) is fine.
#
# Deliberately EXCLUDED, with the host-scoped effect of each:
#   setup, update  — rewrite the install and the ~/.local/bin launcher
#   app            — `apps/bridges_mcp.py` edits the HOST `~/.kiro/settings/mcp.json`,
#                    which neither KIROCREW_HOME nor KIRO_HOME covers
#   stop, restart  — `cli_server._stop` goes to systemctl when no --port is passed,
#                    so they hit the LIVE gateway; `restart` also leaves a DETACHED
#                    replacement that `pod down` cannot stop
#   service        — installs/removes the machine-wide systemd unit
#   gateway        — would race a second gateway against the pod's own unit
#   pod            — a nested `pod down` would tear down its own supervisor
#   cloud          — provisions resources in the user's AWS account
#   browse         — writes browser auth state outside KIROCREW_HOME
#   manifest       — emits a Slack app manifest tied to the real identity
#   run            — `task_reporter.save_progress` writes `TASK_PROGRESS.md` next to
#                    the spec file, an implicit write derived from an INPUT path
#   snapshot       — the destination is configurable (`snapshot_dir`) and `--keep N`
#                    deletes older archives, so a pod seeded from the live config
#                    could prune live backups
#   doctor         — `cli_doctor._doctor_mcp_tools` rewrites the agent file under the
#                    real HOME (it auto-adds missing MCP servers)
#   tui, chat      — `cli_chat._tui` takes its port from config or literal 5476, never
#                    `KIROCREW_PORT`, so it lands on the LIVE gateway; `chat --tui`
#                    branches into `_tui`. Other client verbs use
#                    `port_resolution.resolve_client_port`, which honours it.
#   logs           — `cli_server_service._logs_cmd` reads the HOST unit's journal while looking
#                    like the pod's; `kirocrew pod logs NAME` reads the pod's own unit
#   mcp-*          — stdio server entrypoints, not user-facing commands
#
# `agent` and `workspace` act only on `config_dir()` state; `workspace` is safe because
# it asserts every source and destination `is_relative_to(config_dir())`. `restore`
# reads an arbitrary archive but writes only into `config_dir()`.
_POD_SAFE_VERBS = frozenset(
    {
        "agent",
        "artifact",
        "config",
        "consolidate",
        "cron",
        "eval",
        "knowledge",
        "learn",
        "logout",
        "memory",
        "policy",
        "restore",
        "security",
        "spawn",
        "status",
        "token",
        "workspace",
    }
)


# The pod-native equivalent to suggest for the verbs users are most likely to try.
_POD_EQUIVALENT: dict[str, str] = {
    "stop": "kirocrew pod down {name}",
    # The hint wraps the value in backticks, so this closes and reopens them.
    "restart": "kirocrew pod down {name}`, then `kirocrew pod up {name}",
    "gateway": "kirocrew pod up {name}",
    "logs": "kirocrew pod logs {name}",
}


def require_pod_safe_verb(argv: list[str], name: str) -> None:
    """Raise :class:`PodError` unless ``argv[0]`` is a pod-scoped verb.

    The verb must come FIRST. That is a deliberate constraint rather than a
    limitation to work around: allowing global flags ahead of it reintroduces the
    parsing ambiguity that made the previous denylist bypassable (``-v stop``, and
    worse ``--log-level DEBUG stop``, where the flag's value is indistinguishable
    from a verb). Flags AFTER the verb are untouched, so `-- status --json` works.
    """
    verb = argv[0] if argv else ""
    if verb in _POD_SAFE_VERBS:
        return
    if verb == "restart" and not runtime.IS_WINDOWS:
        # `pod restart` keeps the pod's HOME; Windows refuses it, so it keeps down/up.
        hint = f" Use `kirocrew pod restart {name}` instead."
    elif verb in _POD_EQUIVALENT:
        hint = f" Use `{_POD_EQUIVALENT[verb].format(name=name)}` instead."
    elif verb.startswith("-"):
        hint = " The verb must come first; put global flags after it."
    else:
        hint = (
            " Only verbs that act on the pod's own data are allowed: "
            + ", ".join(sorted(_POD_SAFE_VERBS))
            + "."
        )
    raise PodError(f"refusing `{verb or '(nothing)'}` inside `pod exec`:{hint}")


#: The eval arms' sign-in keys (``eval.arms`` ``env_keys``) that the pod env scrub
#: drops by suffix: ``ClaudeCodeArm``'s ``ANTHROPIC_API_KEY``. :func:`exec_in_pod`
#: restores them for the ``eval`` verb only.
_POD_EXEC_EVAL_KEYS: frozenset[str] = frozenset({"ANTHROPIC_API_KEY"})


def exec_in_pod(cfg: PodConfig, name: str, argv: list[str]) -> int:
    """``exec`` *argv* as the pod's own kirocrew, in the pod's isolated env.

    On POSIX this replaces the current process on success, so the child's exit
    status and its stdio (including a TTY, which matters for ``chat`` / ``tui``)
    reach the caller untouched, and an exit code is returned only when the exec
    itself fails. Windows has no exec, so there the command runs as a child with
    inherited stdio and its exit code is returned.
    """
    require_pod_safe_verb(argv, name)
    bin_path, env = pod_context(cfg, name)
    if argv[0] == "eval":
        # `build_pod_env` scrubs these by suffix; an eval arm reads its own sign-in
        # from the shell the operator ran `pod exec NAME eval` in. Any other verb,
        # and the gateway, never get them.
        env.update({k: os.environ[k] for k in _POD_EXEC_EVAL_KEYS if os.environ.get(k)})
    # Run INSIDE the pod's workspace, not the caller's cwd. Agent verbs resolve
    # relative paths against the working directory, so inheriting the invoking
    # shell's cwd (often the live checkout) would let `-- run ./TASK.md` or a file
    # edit land outside the pod even with KIROCREW_WORKSPACE set correctly.
    workspace = Path(env["KIROCREW_WORKSPACE"])
    try:
        mkdirs_owner_only(workspace)
        os.chdir(workspace)
    except OSError as exc:
        print(f"FATAL: could not enter the pod workspace {workspace}: {exc}")
        return 70
    if runtime.IS_WINDOWS:
        # Windows has no exec: CPython's os.execve there spawns and ends the
        # caller, so the command's exit code never reaches it (see boot).
        return _run_in_pod_as_child(bin_path, argv, env)
    try:
        with kept_across_exec():
            os.execve(str(bin_path), [str(bin_path), *argv], env)
    except OSError as exc:  # pragma: no cover - exec failure is environmental
        print(f"FATAL: could not exec {bin_path}: {exc}")
        return 70
    return 0  # unreachable on success


def _run_in_pod_as_child(bin_path: Path, argv: list[str], env: dict[str, str]) -> int:
    """Run the pod's kirocrew as a child sharing this console and return its code.

    The child inherits stdio and the cwd :func:`exec_in_pod` already entered. A
    Ctrl+C reaches the child too, so this keeps waiting instead of exiting first
    and handing the console to a child that is still running.
    """
    try:
        proc = subprocess.Popen([str(bin_path), *argv], env=env)
    except OSError as exc:
        print(f"FATAL: could not run {bin_path}: {exc}")
        return 70
    while True:
        try:
            return proc.wait()
        except KeyboardInterrupt:
            continue


# Boot — the ExecStart body. Re-entered as ``kirocrew pod _run <name>`` by the
# systemd unit. Reads the PINNED checkout (never shells git), then exec()s the
# worktree's own gateway with an isolated HOME; never returns on success.
def target_supports_flag(checkout: Path, flag: str) -> bool:
    """Whether the gateway in *checkout* will accept *flag* on its argv.

    A pod's argv is built by the CONTROL PLANE (the template unit's ``ExecStart``
    resolves ONE kirocrew at ``pod install`` time and every instance re-enters it
    via ``%i``), but the gateway that argv reaches is the TARGET WORKTREE's own
    binary. The two are independent checkouts, so an updated control plane can
    hand a flag to a gateway too old to declare it -- argparse exits 2, and
    ``Restart=on-failure`` + ``RestartSec=5`` turns that into a 5s restart loop.
    Worktrees at different commits are the ordinary case.

    Read from the checkout's own source (installed editable, so the source IS what
    will execute) rather than spawning ``gateway --help`` on every boot. The gateway's
    arguments are in ``cli_gateway_arguments.py``; a checkout from before that file has
    them in ``cli.py``.

    Unreadable source answers False: the flag is DROPPED, not forced, because a
    refusal would itself be the restart loop, while dropping it leaves the seeded
    ``tunnel.enabled=False`` guarantee in place. The caller says so out loud.
    """
    for leaf in ("cli_gateway_arguments.py", "cli.py"):
        try:
            src = (checkout / "src" / "kiro_crew" / leaf).read_text(encoding="utf-8")
            break
        except OSError:
            continue
    else:
        return False
    # Comment lines are skipped so a checkout that only MENTIONS the flag fails the
    # probe. The declaration is a bare quoted literal on its own line inside
    # ``add_argument(...)``; ``test_the_probe_accepts_this_very_repo`` catches a
    # refactor that moves it.
    for line in src.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            continue
        if f'"{flag}"' in stripped or f"'{flag}'" in stripped:
            return True
    return False


def boot(cfg: PodConfig, name: str) -> int:
    """Boot the isolated gateway for pod *name*, converting EVERY refusal into a
    recorded terminal exit. Returns an exit code on failure; on POSIX it ``exec``s
    on success and does not return, while on Windows — which has no ``exec`` — it
    supervises the gateway and returns its exit code once it ends.

    A ``PodError`` that escaped would reach the CLI's generic handler and exit 1, a
    code NOT in :data:`TERMINAL_BOOT_EXIT_CODES`, so systemd and launchd would
    restart into it forever. ``PodError`` is raised from dozens of sites reachable
    from here, so the conversion is structural: the body cannot raise ``PodError``
    past this frame. On Windows the body returns the supervised gateway's own exit
    code, which flows out untranslated.

    **Name validation happens BEFORE the guard.** ``_record_refusal`` derives its
    path from *name*, so recording a NAME failure would write outside the pod plane
    (``pod _run /tmp/important`` -> ``/tmp/important.refused``). That failure exits
    with the error and writes nothing.
    """
    try:
        runtime.validate_name(name)
    except PodError as exc:
        # Outside the guard on purpose: see the docstring. No record is written --
        # there is no pod this could be a refusal FOR.
        print(f"FATAL: {exc}")
        return EXIT_PROVISIONING
    claimed = None
    if runtime.IS_WINDOWS:
        # Claim the scheduled generation BEFORE any provisioning check, so every
        # refusal below is written by a process the run record can name. Without
        # the claim a refused boot left an anonymous `reserved` record that
        # neither `down` nor `up` could retire. An absent or already-claimed
        # reservation refuses here: this process owns no generation to boot, so
        # it records NOTHING -- not the result and not the refusal note. Both are
        # shared per-name sidecars, and the generation they would describe may
        # belong to another producer that is still booting: a second `pod _run`
        # that wrote `.winresult` here would make `unit_state` report a failure
        # and `pod up` abandon the legitimate boot before its gateway launched.
        # A scheduled boot whose own claim fails therefore leaves `pod up` to its
        # health budget; that boot never had an identity, which is the manual
        # procedure's case either way.
        try:
            claimed = win_backend.runs.claim(cfg, name)
        except OSError as exc:
            print(f"FATAL: {exc}")
            return EXIT_REFUSED_UNRECOVERABLE
    # Non-zero until a normal return decides otherwise: an exception that escapes
    # the guards below ends the process with Python's own exit status, and the
    # recorded result has to carry that same failure for `pod up` to stop waiting.
    code = 1
    certify = False
    try:
        try:
            code = _boot_unguarded(cfg, name)
            certify = True
        except win_backend.DrainUnproven as exc:
            # The supervisor could not prove its Job empty, so the producer may
            # not certify that no child survives it; the record stays `preparing`.
            code = _refuse(cfg, name, EXIT_REFUSED_UNRECOVERABLE, str(exc))
        except OSError as exc:
            if not runtime.IS_WINDOWS:
                raise
            code = _refuse(cfg, name, EXIT_REFUSED_UNRECOVERABLE, str(exc))
            certify = True
        except PodError as exc:
            # Already-recorded refusals return through _refuse and never arrive
            # here; this is the escape hatch closing, so record and give it a
            # terminal code.
            code = _refuse(cfg, name, EXIT_REFUSED_UNRECOVERABLE, str(exc))
            certify = True
    finally:
        if claimed is not None:
            # The producer's final writes on EVERY exit, including an escaping
            # exception: its result, then -- only if the boot ended in a way it
            # can vouch for and spawned no gateway -- the completion receipt
            # `stop` needs to retire this generation.
            win_backend.finish_boot(cfg, name, claimed, code, certify=certify)
    return code


#: The pod CLI's unit prefix on an attached host, as ``cloud/host_pod_job_env.py``'s
#: ``POD_UNIT_PREFIX`` sets it (that module runs in the host job, never in a pod's boot).
ATTACHED_UNIT_PREFIX = "kchp-pod"


def _boot_sign_in(cfg: PodConfig, env_data: dict, host_home: str) -> pod_sign_in.PodSignIn:
    """The sign-in this boot applies (``pod_sign_in.resolve``).

    A pod of an attached host's registry (:data:`ATTACHED_UNIT_PREFIX`) whose env file
    records ``api_key`` and finds no key boots signed out (``none``) instead of falling back
    to ``host``, which would keep a key the service manager's environment carries.
    """
    sign_in = pod_sign_in.resolve(env_data, host_home, live_port=cfg.live_port)
    if (
        cfg.unit_prefix == ATTACHED_UNIT_PREFIX
        and sign_in.mode == pod_sign_in.MODE_HOST
        and pod_sign_in.recorded_mode(env_data) == pod_sign_in.MODE_API_KEY
    ):
        return pod_sign_in.PodSignIn(
            pod_sign_in.MODE_NONE,
            note="no Kiro API key is saved for pods on this host, so the pod starts signed out",
        )
    return sign_in


def _boot_unguarded(cfg: PodConfig, name: str) -> int:
    """The boot body. Call :func:`boot`, never this: a ``PodError`` raised here is
    a refusal that must be recorded and given a terminal exit code, and only the
    wrapper does that."""
    runtime.validate_name(name)
    env_data = runtime.read_env_file(cfg, name)
    checkout_str = env_data.get("CHECKOUT")
    if not checkout_str:
        return _refuse(
            cfg,
            name,
            3,
            f"pod {name!r} has no pinned checkout — run "
            f"`kirocrew pod up {name}` from inside a kirocrew checkout first",
        )
    checkout = Path(checkout_str).expanduser()
    home_dir = cfg.home_dir(name)
    bin_path = prov.venv_bin(checkout)

    if not (bin_path.exists() and os.access(bin_path, os.X_OK)):
        return _refuse(cfg, name, 3, f"no kirocrew venv at {bin_path} (provision {name} first)")
    if not (checkout / "src" / "kiro_crew" / "static" / "dist").is_dir():
        return _refuse(cfg, name, 3, f"no built dist for {name} (build the worktree first)")

    port = runtime_ports.derive_port(cfg, name)
    if port == cfg.live_port:
        return _refuse(cfg, name, 70, f"derived port is the live plane :{cfg.live_port} — refusing")

    seed = env_data.get("SEED", "")
    approval = env_data.get("APPROVAL", "")
    if approval and approval not in runtime.APPROVAL_MODES:
        # `pod up` constrains the flag, but this file is hand-editable, so an
        # unknown value can still reach here. Do NOT merely drop it: omitting
        # --approval does not mean "interactive". The gateway leaves
        # ``approval_mode`` unset, and slack/events_queue.py falls through to
        # ``cfg.agent.approval_mode``, which config/loader_builders.py defaults to
        # "auto" -- auto-approve every tool. Dropping would therefore be the
        # LEAST restrictive outcome. Pin interactive explicitly instead.
        print(
            f"kirocrew-pod: ignoring unknown APPROVAL={approval!r} "
            f"(expected one of: {', '.join(runtime.APPROVAL_MODES)}); "
            f"forcing --approval interactive"
        )
        approval = "interactive"

    crons_raw = env_data.get("CRONS", "")
    crons = crons_raw.strip().lower() in runtime.CRONS_TRUE
    if crons_raw and not crons:
        # Same reasoning as APPROVAL above: hand-editable file, so an
        # unrecognised value falls back to the safer setting (scheduler off)
        # instead of guessing, and the pod still boots.
        print(
            f"kirocrew-pod: ignoring unrecognised CRONS={crons_raw!r} "
            f"(expected one of: {', '.join(sorted(runtime.CRONS_TRUE))}); scheduler stays off"
        )

    # A named scenario owns the whole home and must land before the create-only
    # config writer. Directory seeds keep their existing config-only behavior.
    scenario = seed if runtime_home.is_scenario_ref(seed) else ""
    if scenario:
        try:
            fresh = runtime_home.seed_home_from_scenario(cfg, name, scenario)
        except PodError as exc:
            return _refuse(cfg, name, 3, str(exc))
        print(
            f"kirocrew-pod: seeded home from scenario {scenario!r}"
            if fresh
            else f"kirocrew-pod: home already populated — scenario {scenario!r} not re-applied"
        )
    if not scenario:
        # Named scenarios finish config/workspace setup through the pinned home
        # descriptor before their completion marker is published. Directory
        # seeds keep the existing config-only path.
        runtime_home.write_pod_config(home_dir, seed)
    # Independent of the scenario/directory-seed split above: every pod, seeded
    # or blank, gets its own OAuth-grant-cache home (see ``_seed_pod_os_home`` and
    # ``build_pod_env``'s ``KIROCREW_OS_HOME`` docstring). Nothing from the host is
    # copied in -- ``.aws/sso/cache`` is created EMPTY and holds only grants this
    # pod itself mints -- and an old kiro-cli sign-in copy is removed. Re-running
    # boot against an existing home leaves its grants alone.
    #
    # A REFUSAL here is fatal, not skippable. This directory becomes the pod
    # child's ``HOME``; if a component is a planted symlink, booting anyway hands
    # the pod's kiro-cli the real host tree and it writes machine-level grants
    # through the link. Exit ``EXIT_REFUSED_UNRECOVERABLE`` so systemd does not
    # restart into the same refusal every 5s -- see that constant.
    try:
        # ``create_and_open_dir_pinned`` pins the ANCESTOR chain and creates only
        # the final component, so the pod home must already exist. It does on both
        # branches above (``write_pod_config`` creates it; a scenario seed builds
        # it), but pinning that here keeps a refusal meaning "a component was
        # unsafe" rather than "a branch happened not to create the parent" -- and
        # the create itself is pinned, so a link planted AT the pod home cannot
        # redirect it.
        runtime._ensure_pod_dir(home_dir, what="pod home")
        runtime_home._seed_pod_os_home(home_dir / "os-home")
    except PodError as exc:
        return _refuse(
            cfg,
            name,
            EXIT_REFUSED_UNRECOVERABLE,
            f"{exc}. Refusing to boot without a verified pod OS home -- the pod's "
            "kiro-cli would write OAuth grants outside the pod. Inspect "
            f"{home_dir / 'os-home'} for a replaced component, then "
            f"`kirocrew pod down {name}` and bring it up again.",
        )
    # ``build_pod_env`` points the child's ``KIRO_HOME`` at ``<pod home>/kiro``, and
    # kiro-cli 3.x takes its first lock at ``$KIRO_HOME/settings/cli.json.lock``
    # without creating that folder from inside the pod's sandbox, so the folder must
    # exist before the bootstrap probe below spawns the child. Build both levels
    # here, with the same link refusal and owner-only mode as the pod home itself.
    try:
        runtime._ensure_pod_dir(home_dir / "kiro", what="pod kiro home")
        runtime._ensure_pod_dir(home_dir / "kiro" / "settings", what="pod kiro settings")
    except PodError as exc:
        return _refuse(
            cfg,
            name,
            EXIT_REFUSED_UNRECOVERABLE,
            f"{exc}. Refusing to boot without a verified pod kiro home -- the pod's "
            f"kiro-cli would write its settings outside the pod. Inspect {home_dir / 'kiro'} "
            f"for a replaced component, then `kirocrew pod down {name}` and bring it up again.",
        )
    # Past every pre-exec refusal: clear any marker an earlier refused boot left,
    # so the record means "the LAST boot refused" rather than "a boot once did".
    _clear_refusal(cfg, name)

    print(f"kirocrew-pod: name={name} port={port} home={home_dir} checkout={checkout}")
    host_home = env_data.get(pod_host_sign_in.HOST_HOME_KEY, "")
    # Read here, outside every sandbox: the saved pod key is in the host's .env.
    sign_in = _boot_sign_in(cfg, env_data, host_home)
    embedless = runtime.embeddings_disabled(env_data)
    pod_env = runtime.build_pod_env(
        cfg,
        home_dir,
        port,
        checkout,
        skip_model_download=embedless,
        host_home=host_home,
    )
    unsigned_env = dict(pod_env)
    # After the scrub, so the key handed over is the one saved for pods.
    pod_sign_in.apply_to_env(pod_env, sign_in)
    # Applied after the scrub, which is safe because only allowlisted test-seam
    # keys are read; a hand-edited value that fails the check is named and dropped.
    # The probe also sees the data home's .env pins the gateway loads after exec;
    # pod_env itself stays without them so the gateway's own .env load owns them.
    overrides, refused_overrides = env_overrides.overrides_from_env_data(
        env_data,
        checkout=checkout,
        home=home_dir,
        # The probe needs no sign-in: the handed key stays with the gateway alone.
        base_env=env_overrides.service_engine_env(
            {k: v for k, v in pod_env.items() if k != "KIRO_API_KEY"}, home_dir
        ),
    )
    if env_overrides.engine_root_unhonoured(env_data, overrides):
        # A kept fake root that does not resolve (or a probe that timed out) must not
        # boot the real engine.
        return _refuse(
            cfg, name, 3, env_overrides.engine_root_boot_refusal(name, refused_overrides)
        )
    # Past the last refusal before the exec: only a boot that goes on writes what its
    # sign-in needs, so one refused here leaves the pod's settings and record as the
    # last boot applied them. A failed exec below withdraws the record.
    if sign_in.mode == pod_sign_in.MODE_API_KEY:
        try:
            pod_sign_in.write_pod_config_flags(home_dir)
        except (PodError, OSError) as exc:
            # Not a refusal: the pod still boots, signed in as before.
            print(f"kirocrew-pod: sign-in: {exc}; the pod signs in as before")
            sign_in = pod_sign_in.PodSignIn()
            pod_env = dict(unsigned_env)
    if sign_in.mode != pod_sign_in.MODE_API_KEY:
        # Settings an earlier api_key boot turned on go back, so this mode boots as before.
        try:
            pod_sign_in.clear_pod_config_flags(home_dir)
        except (PodError, OSError) as exc:
            print(f"kirocrew-pod: sign-in: {exc}; the key's settings stay on")
    if sign_in.note:
        print(f"kirocrew-pod: sign-in: {sign_in.note}")
    try:
        # What `pod status --json` and `pod ls --json` report as `sign_in`.
        pod_sign_in.record_applied(home_dir, sign_in.mode, sign_in.problem)
    except (PodError, OSError) as exc:
        print(f"kirocrew-pod: sign-in: could not record the mode ({exc})")
        # An earlier boot's record must not speak for this one (the lend reads it).
        with contextlib.suppress(OSError):
            (home_dir / pod_sign_in.RECORD_NAME).unlink()
    try:
        # The one the lend reads: in the host's data home, bound to this process.
        pod_sign_in.record_boot(host_home, name, sign_in.mode)
    except (PodError, OSError) as exc:
        print(f"kirocrew-pod: sign-in: could not record the boot for the lend ({exc})")
        pod_sign_in.withdraw_boot(host_home, name)
    for reason in refused_overrides:
        print(f"kirocrew-pod: ignoring env override: {reason}")
    pod_env.update(overrides)
    for key, val in overrides.items():
        print(f"kirocrew-pod: env override {key}={val}")
    if pod_env.get(runtime.SKIP_MODEL_DOWNLOAD_ENV) == "1":
        # Keyed on the env the pod will RUN with, not on the env file: a switch the
        # service manager's environment already exports is inherited by build_pod_env
        # and boots the same embedding-light pod without EMBEDDINGS=0 ever being
        # written, so a file-keyed announce stayed silent about exactly that pod.
        # The journal is the only place an operator can confirm the mode after the
        # fact, and "no embed model" is not otherwise observable from a healthy pod:
        # search still answers, just through the keyword fallback. Say it once here,
        # naming the source, so a load measurement taken against this pod is
        # attributable. `== "1"` is the embedder's own test (it ignores every other
        # spelling), so this cannot announce a mode the pod will not be in.
        source = (
            "EMBEDDINGS=0 in the pod env file"
            if embedless
            else "inherited from the boot environment"
        )
        print(
            f"kirocrew-pod: embeddings off ({runtime.SKIP_MODEL_DOWNLOAD_ENV}=1, {source}) — the "
            f"model is not downloaded and memory/knowledge search uses the keyword fallback"
        )
    # No harness runs kiro-cli, so the boot spawns no agent child: a KAS pod's
    # engine is checked by its own spawn, which refuses with the reason.
    # Everything this function printed is still sitting in Python's block-buffered
    # stdout (the journal is a pipe, not a tty), and the exec below REPLACES the
    # process image, discarding that buffer. A refusal survives because it returns
    # and exits, which flushes; the success path does not, so the boot banner
    # lines were being lost. Flush before the exec.
    sys.stdout.flush()
    sys.stderr.flush()
    argv = ["gateway"]
    if not crons:
        argv.append("--no-crons")
    # Unconditional for any checkout that understands it, and deliberately not an
    # env key like CRONS above: a pod is a throwaway instance and must have no
    # published surface, so there is nothing for the operator to opt into.
    # ``write_pod_config`` seeds ``tunnel.enabled=False`` too, but that is a value
    # in a file it only writes ONCE (it returns early when config.json exists) and
    # anything composing config later can turn it back on — after which the pod
    # published on every boot and nothing re-asserted the guarantee. This flag is
    # re-asserted at every exec, so the seeded value is now defense in depth rather
    # than the enforcement. Reach a pod on the 127.0.0.1 port ``pod url`` prints,
    # over ``ssh -L`` from another host.
    #
    # Probed rather than assumed because this argv is built by the control plane
    # while the gateway it reaches belongs to the target worktree — see
    # ``target_supports_flag`` for why a miss must drop the flag instead of
    # refusing the boot.
    if target_supports_flag(checkout, "--no-tunnel"):
        argv.append("--no-tunnel")
    else:
        # This checkout's gateway has no ``--no-tunnel`` flag, so it does not get
        # the guarantee: it keeps the pod's seeded ``tunnel.enabled=False`` and
        # nothing more.
        #
        # Config is NOT re-pinned to hand it the guarantee:
        # ``KiroCrewConfig.load()`` deep-merges
        # ``config.local.json`` OVER ``config.json`` with the overlay winning, and
        # ``kirocrew config set`` writes that overlay by default -- so pinning
        # ``config.json`` is not pinning the setting. Nor would it be sufficient if
        # it were: the gateway's enable test is an OR
        # (``cfg.tunnel.enabled or current_context().tunnel.enabled()``) and no
        # config file reaches the provider half at all.
        #
        # Refusing the boot is no answer either: under ``Restart=on-failure`` +
        # ``RestartSec=5``, a non-zero exit outside ``TERMINAL_BOOT_EXIT_CODES``
        # (the only codes ``RestartPreventExitStatus`` exempts) is a 5s restart loop.
        print(
            "kirocrew-pod: --no-tunnel not found in this checkout's source, so the "
            "flag was not passed -- this pod keeps the tunnel behaviour it had "
            "before the flag existed. Update the checkout to get the guarantee. "
            f"Checkout: {checkout}. If that checkout DOES declare the flag, the "
            "probe has drifted -- see target_supports_flag."
        )
    if approval:
        argv += ["--approval", approval]
    if runtime.IS_WINDOWS:
        # Windows has no exec. CPython's os.execve there SPAWNS and terminates the
        # caller, which would break this path twice: the pid would change (so
        # `main_pid` would stop naming the process that bound the port) and the
        # scheduled task's own process would exit while the gateway kept running
        # orphaned, with Task Scheduler reporting the task finished. Supervise the
        # gateway as a child instead and return its exit code, which keeps every
        # caller's contract identical and the wrapper alive as its parent.
        return win_backend.supervise_gateway(
            cfg,
            name,
            bin_path,
            argv,
            pod_env,
            gateway_pid_record=runtime_attestation._pod_pid_record_path(cfg, name, port),
        )
    if os.environ.get(detached.RUN_ID_ENV):
        # Started by the detached backend: the gateway keeps the run id, and its own
        # log rotation bounds what it writes from here on.
        detached.attach_gateway_output(home_dir, pod_env)
    try:
        with kept_across_exec():
            os.execve(str(bin_path), [str(bin_path), *argv], pod_env)
    except OSError as exc:
        import errno

        # No gateway started, so the mode recorded above speaks for no pod: withdraw
        # it before either exit, so the lend and `pod status` read none.
        with contextlib.suppress(OSError, ValueError):
            pinned_fs.unlink_pinned(home_dir / pod_sign_in.RECORD_NAME, what="pod sign-in record")
        pod_sign_in.withdraw_boot(host_home, name)
        # The script passed the exists/X_OK check above, yet the OS cannot run it:
        # the interpreter its shebang names is gone (ENOENT, e.g. a Python upgrade
        # removed it), it is no script (ENOEXEC), or its interpreter is not
        # executable (EACCES). A restart in 5s meets the same venv, so this is the
        # missing-venv refusal. Any other errno (ENOMEM, EAGAIN) is a host state
        # a restart may clear, so it still escapes for the service manager.
        if exc.errno not in (errno.ENOENT, errno.ENOEXEC, errno.EACCES):
            raise
        return _refuse(
            cfg,
            name,
            EXIT_PROVISIONING,
            f"could not exec {bin_path}: {exc.strerror} (errno {exc.errno}). Its venv "
            f"cannot start -- the interpreter it was built with may be gone; remove "
            f"{checkout / '.venv'} so it is rebuilt, then `kirocrew pod up {name}`",
        )
    return 0  # unreachable on success
