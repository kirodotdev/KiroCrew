"""The single ``aws`` CLI chokepoint for the cloud launcher.

Every AWS interaction in :mod:`kiro_crew.cloud` goes through :func:`run_aws`.
Nothing else in the package shells out to ``aws`` directly. This mirrors
``deploy_web/engine.py`` and gives the module the same testability: unit tests
monkeypatch this one function.

Credentials are resolved by the ``aws`` CLI's own provider chain — KiroCrew
passes only ``--profile <name>`` (and never a raw key). The argv is always a
fixed list (a batch-file head gets the ``cmd.exe`` line
:func:`kiro_crew.deploy.engine.aws_spawn_command` quotes), and the invocation is
routed through the OS-level sandbox
(:func:`kiro_crew.sandbox.wrap_argv`, ``mode="standard"``) exactly like the
deploy-web subprocess, because the ``aws`` CLI must read ``~/.aws`` to resolve
credentials.
"""

from __future__ import annotations

import contextlib
import contextvars
import json
import logging
import os
import re
import signal
import subprocess
import time
from typing import Any, Iterator, Optional

from kiro_crew import sandbox as _sandbox
from kiro_crew import sandbox_launch_mark
from kiro_crew.constants import KIROCREW_RUNTIME_AGENT_ENV
from kiro_crew.deploy.engine import aws_spawn_command, aws_spawn_env, resolve_aws_bin
from kiro_crew.platform_compat import (
    IS_LINUX,
    IS_POSIX,
    get_process_start_id,
    kill_popen_tree,
    pinned_descendants,
    read_proc_stat,
    signal_pid_pinned,
    terminate_pids_pinned,
)
from kiro_crew.sandbox import (
    cgroup_scope_argv,
    launch_refused_pipe,
    popen_limited,
    published_config_files,
    refused_by_config_save,
    scrub_agent_denied_env,
    without_python_env,
    wrap_argv,
)
from kiro_crew.subprocess_utf8 import UTF8_TEXT

logger = logging.getLogger(__name__)

# Default subprocess timeout for a single aws call (seconds). Long operations
# (cloudformation deploy waits) pass a larger explicit timeout.
DEFAULT_TIMEOUT = 60

# Substrings that identify an authorization failure in aws CLI stderr.
_AUTH_DENIED_MARKERS = (
    "AccessDenied",
    "not authorized",
    "UnauthorizedOperation",
    "is not authorized to perform",
)

#: What the aws CLI writes before a service error's code, which follows in
#: parentheses: ``An error occurred (NoSuchEntity) when calling the GetPolicy
#: operation: ...``.
_SERVICE_ERROR_PREFIX = "An error occurred ("


class CloudActionDenied(Exception):
    """A cloud mutation was attempted from an agent/automation context.

    Cloud provisioning/teardown is a **human/installer action**. The shell-level
    ``deniedCommands`` block the ``aws`` CLI verbs and the ``kirocrew cloud``
    wrappers, but an agent could still import ``kiro_crew.cloud`` and call a
    mutating function (``ec2.destroy()`` / ``deploy()``) directly from a Python
    snippet — bypassing the shell denylist. :func:`assert_human_action` and the
    :func:`assert_chokepoint_allowed` guard add in-layer defense-in-depth for
    that path. These are **best-effort friction, not a hard boundary**: see
    :func:`assert_chokepoint_allowed` for the honest containment model (in the
    default ``standard`` sandbox the agent can reach ``~/.aws`` regardless, so
    the real ceiling is the least-privilege scope of the operator's own
    credentials; run the agent in ``strict``/``cc`` sandbox to wall it off).
    """


#: Environment markers Kiro Crew sets on the processes it spawns for agents.
#: ANY one of them present means "not a human at a bare terminal". A single
#: variable is not enough: ``KIROCREW_SESSION_KEY`` is set only on a
#: per-session ACP child, so a worker on the shared runtime carries none of it
#: while still carrying the others. The human paths (a host terminal, the
#: dashboard Terminal panel, the gateway process serving ``/api/cloud/*``)
#: carry none of these.
#:
#: ``KIROCREW_SPAWNED`` is deliberately NOT here. It marks every tree Kiro Crew
#: spawns, app backends included, and a gateway that an app backend restarts
#: (Dev Fleet's foreground restart) inherits it, so reading it would refuse the
#: owner's own dashboard cloud actions. The agent trees it marks carry one of
#: the markers below or the confinement signal as well.
_AGENT_ENV_MARKERS: tuple[str, ...] = (
    "KIROCREW_SESSION_KEY",  # per-session ACP child (client_spawn_env)
    KIROCREW_RUNTIME_AGENT_ENV,  # agent runtime child (runtime_spawn_launch)
    "KIROCREW_HOST_PID",  # set by the sandbox launcher on the child it launches
)


def _in_agent_session() -> bool:
    """True inside any process Kiro Crew spawned for an agent, worker or sub-agent.

    Deny-direction only: each signal can only make the answer "agent".

    * any of :data:`_AGENT_ENV_MARKERS`, non-empty;
    * :func:`kiro_crew.sandbox_launch_mark.launched_in_sandbox`, which remembers the
      ``KIROCREW_SANDBOX_ACTIVE`` marker that ``cli.main`` drops before any
      ``kirocrew cloud`` subcommand runs;
    * :func:`kiro_crew.sandbox.agent_confinement_evidence`, the one confinement
      probe (the ``kirocrew-agents.slice`` cgroup on Linux, which an environment
      scrub cannot remove; the Seatbelt verdict on macOS).

    A ``False`` still does not prove a human (see :func:`assert_human_action`).
    """
    if any(os.environ.get(name) for name in _AGENT_ENV_MARKERS):
        return True
    return _agent_confinement()


def _agent_confinement() -> bool:
    """The non-environment half of :func:`_in_agent_session`: sandbox launch or confinement."""
    if sandbox_launch_mark.launched_in_sandbox():
        return True
    return _sandbox.agent_confinement_evidence() is not None


def warn_if_started_from_agent_session() -> bool:
    """Log one WARNING when the gateway carries an agent session's markers.

    A gateway restarted from an agent's shell keeps that session's environment and
    sandbox, and nothing else says why AWS features then fail. Warns only: starting
    a gateway is an ordinary command. Returns whether it warned.
    """
    if not _in_agent_session():
        return False
    logger.warning(
        "This gateway was started from inside an agent session and inherits that "
        "session's environment and any sandbox around it, so AWS credentials may not "
        "resolve (dictation fails with 'Unable to locate credentials') and dashboard "
        "cloud actions are refused. Restart the gateway from a normal terminal."
    )
    return True


def assert_human_action(action: str) -> None:
    """Refuse a destructive/sensitive cloud mutation from an agent session.

    The gateway is the allowed caller: for the owner's own click, and for an app's host
    under the owner's standing ``hosts`` grant (``apps/hosts_sdk.py``), whose unattended
    deletes name the stack id the launch recorded.

    Kiro Crew marks every process it spawns for an agent (see
    :func:`_in_agent_session`: the spawn markers, the sandbox marker it remembers,
    and the agents cgroup). A human running ``kirocrew cloud …`` in their own
    terminal has none of them, so we fail closed whenever ANY is present. This reaches
    the path the shell ``deniedCommands`` can't (a raw ``ec2.destroy()`` call
    never spawns the denied wrapper string).

    Honest scope: this is **best-effort friction, not a containment boundary**.
    The environment markers are ordinary env vars the agent's own code can
    ``del os.environ[...]`` before calling in-process (the cgroup signal survives
    that on Linux, but not every host has it), and in the default
    ``standard`` sandbox ``~/.aws`` is readable so the agent could bypass this
    module entirely (raw ``aws``/boto3). The actual ceiling on what an escaped
    agent can do to the account is the least-privilege scope of the operator's
    credentials (see :mod:`kiro_crew.cloud.iam`); to truly wall the agent off
    from cloud creds, run it under the ``strict``/``cc`` sandbox (which hides
    ``~/.aws``). We keep this guard because it deterministically stops the
    honest/accidental in-process call and costs nothing.
    """
    if _in_agent_session():
        raise CloudActionDenied(
            f"cloud mutation '{action}' is a human/installer action and is refused "
            "from an agent session — run `kirocrew cloud …` yourself in a terminal."
        )


# EXACT (service, operation) pairs an agent MAY run through the chokepoint —
# only the read-only calls that `cloud list`/`status`/`doctor` actually need.
# An *exact* allowlist (not a `get-*`/`list-*` prefix) is deliberate: prefix
# matching would wave through secret reads like `secretsmanager get-secret-value`,
# `ssm get-parameter --with-decryption`, and `ssm get-command-invocation` (which
# returns a prior human `send-command`'s output — potentially a dashboard token).
_AGENT_READ_ALLOWLIST: frozenset = frozenset(
    {
        ("sts", "get-caller-identity"),
        ("ec2", "describe-instances"),
        ("ec2", "describe-instance-status"),
        ("ec2", "describe-vpcs"),
        ("ec2", "describe-subnets"),
        ("ec2", "describe-route-tables"),
        ("ec2", "describe-instance-type-offerings"),
        ("ec2", "describe-security-groups"),
        ("cloudformation", "describe-stacks"),
        ("cloudformation", "describe-stack-events"),
        ("cloudformation", "describe-stack-resources"),
        ("cloudformation", "list-stacks"),
        ("ssm", "describe-instance-information"),
        ("resourcegroupstaggingapi", "get-resources"),
    }
)


def assert_chokepoint_allowed(args: list[str]) -> None:
    """Chokepoint guard: refuse non-allowlisted ``aws`` calls from an agent session.

    Defense-in-depth (NOT the primary boundary — see below). Sits in
    :func:`run_aws` itself, so beyond the per-op :func:`assert_human_action`
    guards it also covers the token paths (``ssm send-command`` in
    ``connect.mint_token``, ``ssm start-session`` in the tunnel/login flows) and
    any future caller that imports ``run_aws`` directly. Only the exact read-only
    ``(service, operation)`` pairs in :data:`_AGENT_READ_ALLOWLIST` pass under an
    agent session — so secret-bearing reads (``secretsmanager get-secret-value``,
    ``ssm get-parameter --with-decryption``, ``ssm get-command-invocation``) are
    denied, not just mutations.

    Honest containment model (no single hard boundary in the default posture):
    (1) cloud verbs are not MCP/LLM tools, so the model isn't handed them;
    (2) the shell ``deniedCommands`` block the CLI + wrapper strings from the
    ``execute_bash``/``shell`` tools; (3) this env-keyed chokepoint stops the
    in-process ``import kiro_crew.cloud`` path. All three are bypassable by a
    determined, code-executing agent (obfuscated shell string; deleting the
    agent env markers; raw ``aws``/boto3 when ``~/.aws`` is
    readable — which it IS in the default ``standard`` sandbox). The load-bearing
    control is therefore the **least-privilege IAM scope** of the operator's own
    credentials (:mod:`kiro_crew.cloud.iam` — tag/ARN-scoped, no IAM writes), plus
    the option to run the agent under the ``strict``/``cc`` sandbox that hides
    ``~/.aws`` entirely. These layers raise the bar and stop honest/accidental
    misuse; they are not a claim that a hostile in-process agent is fully
    contained.
    """
    if _in_agent_session() and (tuple(args[:2]) not in _AGENT_READ_ALLOWLIST):
        op = " ".join(args[:2]) if args else "(empty)"
        raise CloudActionDenied(
            f"cloud AWS action '{op}' is refused from an agent session (only "
            "specific read-only status/discovery calls are allowed) — run "
            "`kirocrew cloud …` yourself in a terminal."
        )


AWS_CLI_INSTALL_URL = (
    "https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html"
)


class AWSError(Exception):
    """An ``aws`` CLI call failed.

    Carries the failing ``action`` label and, when the failure is an
    authorization error, the ``missing_action`` the user must be granted so the
    caller can render a precise remediation hint (mirrors deploy-web).

    ``summary`` is the plain sentence alone (the remedy, no AWS text, so no
    account id or role ARN) and ``detail`` AWS's own text, whole, for a surface
    that shows the sentence and folds the text under it. Both are "" when the
    failure has no plain cause; the message is then all there is.
    ``denials`` holds the text of each refusal by itself: ``stderr`` alone unless given.
    """

    def __init__(
        self,
        message: str,
        *,
        action: str = "",
        missing_action: Optional[str] = None,
        returncode: int = 1,
        stderr: str = "",
        summary: str = "",
        detail: str = "",
        denials: Optional[list[str]] = None,
    ) -> None:
        super().__init__(message)
        self.action = action
        self.missing_action = missing_action
        self.returncode = returncode
        self.stderr = stderr
        self.summary = summary
        self.detail = detail
        self.denials = [stderr] if denials is None else denials


def _build_argv(args: list[str], profile: str, region: str) -> list[str]:
    """Build an ``aws`` argv with optional ``--profile`` / ``--region``.

    Never appends a raw credential — only the profile *name* and region, both of
    which the caller has already charset-validated (see ``cloud.iam`` /
    ``cloud.ec2``).

    The CLI is resolved absolutely through the deploy engine's shared resolver
    so a GUI-launched gateway's minimal PATH still finds it.
    """
    cmd = [resolve_aws_bin(), *args]
    if profile:
        cmd += ["--profile", profile]
    if region:
        cmd += ["--region", region]
    return cmd


# Bound on the drain after a timed-out CLI is killed. On POSIX a process it started can
# outlive it (:func:`end_timed_out_aws` ends those it sees), and one that inherited the
# piped stdout/stderr keeps their write ends open, so a drain with no bound lasts until
# that process exits.
_POST_KILL_DRAIN_SECS = 5


def _drain_killed_call(proc: "subprocess.Popen[str]") -> str:
    """Collect a killed CLI's stdout, waiting at most :data:`_POST_KILL_DRAIN_SECS`.

    Returns "" when the bound expires. On POSIX a process the CLI started still
    holds the pipes then, and it is not signalled here: it runs until it exits. Reaching
    every one would need the CLI in a group of its own, and neither form is safe here. A new
    session has no controlling terminal, so a prompt on ``/dev/tty`` cannot open it.
    A new group in the terminal's session is a background group, which the terminal
    stops when it reads (``SIGTTIN``), so the prompt would wait out the timeout
    instead. On Windows the caller ends the CLI's whole tree first (``taskkill /T``
    walks it by parent pid, so no group is needed), so a ``credential_process``
    helper ends with the CLI; the bound still returns the call when a process that
    left the tree before the kill holds a pipe. Under the Linux sandbox launcher the
    caller ends the tree by pid first (:func:`end_timed_out_aws`).

    On POSIX our read ends are closed when the bound expires, so the descriptors do
    not stay open for that process. On Windows ``communicate`` leaves a reader thread
    on each pipe after a timeout, and each closes its pipe when its read ends; a pipe
    another thread is reading is not closed from here.
    """
    try:
        out, _ = proc.communicate(timeout=_POST_KILL_DRAIN_SECS)
    except subprocess.TimeoutExpired:
        if IS_POSIX:
            for pipe in (proc.stdout, proc.stderr):
                if pipe is not None:
                    try:
                        pipe.close()
                    except OSError:
                        pass
        return ""
    return out or ""


def run_aws(
    args: list[str],
    profile: str = "",
    region: str = "",
    *,
    timeout: int = DEFAULT_TIMEOUT,
    proc_sink: Optional[Any] = None,
    visible_dirs: tuple[str, ...] = (),
) -> tuple[int, str, str]:
    """Run a single ``aws`` CLI command. Returns ``(returncode, stdout, stderr)``.

    This is the one subprocess chokepoint the whole ``cloud`` package uses and
    the single function unit tests monkeypatch. It never raises on a non-zero
    exit — callers decide whether to raise (see :func:`checked`).

    ``proc_sink``, if given, is called with the live ``Popen`` right after each
    spawn. A caller running this on a background thread (e.g. the wizard's deploy
    worker) can capture the handle and terminate the child from the main thread
    on Ctrl+C — otherwise a long ``cloudformation deploy`` (up to 1800s) would be
    orphaned when the interrupt hits the main thread rather than this one.

    NB: the sandbox scrubs the AWS key variables from the child env
    (deliberate credential-isolation floor, applied in all modes), so
    **env-var-only credentials are not supported** — auth must come from a
    profile / ``~/.aws`` (``aws configure`` or ``aws configure sso``).
    :func:`env_credentials_hint` detects that setup for a clear error message.

    Chokepoint guard: refuses non-read-only calls from an agent session (see
    :func:`assert_chokepoint_allowed`), so importing this function from a Python
    snippet can't run mutations or mint tokens behind the shell denylist.

    ``visible_dirs`` names gateway-owned directories under a sandbox-masked root
    that this one child must still read (a staged secret or payload file). They
    are passed to the sandbox as ``extra_visible_dirs``, which lifts the mask for
    this child only.

    On Linux a call whose launch another process's config save refused under the
    sandbox pin (``kirocrew config set`` in a terminal) runs once more, with its own
    pass and pin. Nothing ran in the refused one. A second refusal, or a launch a
    signal ended, is the answer.
    """
    assert_chokepoint_allowed(args)
    argv = _build_argv(args, profile, region)
    result, refused = _run_aws_once(args, argv, timeout, proc_sink, visible_dirs)
    if refused:
        logger.info(
            "aws call's launch was refused by a config save under its sandbox pin; "
            "running it once more"
        )
        result, _ = _run_aws_once(args, argv, timeout, proc_sink, visible_dirs)
    return result


def end_timed_out_aws(proc: "subprocess.Popen[str]") -> None:
    """End a timed-out call on POSIX: on Linux what runs under *proc* first, then *proc*.

    The Linux sandbox launcher forks the CLI and only waits for it, so killing *proc*
    alone leaves the CLI running. The launcher goes last because it collects the CLI:
    once it is gone, a container whose first process collects no orphans keeps the CLI
    as a zombie, which the grace of ``terminate_pids_pinned`` would wait out.
    """
    try:
        if IS_LINUX:
            with contextlib.suppress(Exception):  # a failed read must not reach the caller
                start_id = get_process_start_id(proc.pid) or ""
                tree = pinned_descendants(proc.pid)
                # No child yet: stopped, the launcher cannot fork the CLI behind the next look.
                if (
                    not tree
                    and proc.poll() is None
                    and signal_pid_pinned(proc.pid, start_id, signal.SIGSTOP)
                ):
                    for _ in range(20):  # about 100 ms: a slow read delays the stop
                        stat = read_proc_stat(proc.pid)
                        if stat is None or stat.state in ("T", "Z"):  # stands, or has exited
                            break
                        time.sleep(0.005)
                    tree = pinned_descendants(proc.pid)
                    if tree:  # it has to run to collect the CLI
                        signal_pid_pinned(proc.pid, start_id, signal.SIGCONT)
                # A ``proc_sink`` holder polls too. Uncollected now, the pid was ours at each look.
                if tree and proc.poll() is None:
                    # A helper that stays a zombie costs the whole 3 s grace. Accepted: it only
                    # delays an answer that is late already, and nothing is left running.
                    terminate_pids_pinned(list(reversed(tree)))
    finally:
        proc.kill()


def _run_aws_once(
    args: list[str],
    argv: list[str],
    timeout: int,
    proc_sink: Optional[Any],
    visible_dirs: tuple[str, ...],
) -> tuple[tuple[int, str, str], bool]:
    """One sandboxed run of *argv* for :func:`run_aws`, and whether to run it again.

    The flag is ``sandbox.refused_by_config_save``'s answer for a launch that exited
    above 0: one a signal ended is never run again.
    """
    seen = published_config_files()
    # Passed only when set, so every existing call is unchanged.
    if visible_dirs:
        sandboxed, cleanup = wrap_argv(argv, mode="standard", extra_visible_dirs=visible_dirs)
    else:
        sandboxed, cleanup = wrap_argv(argv, mode="standard")
    sandboxed = cgroup_scope_argv(sandboxed)  # cgroup DoS ceiling
    # The standard tier's launcher keeps the gateway-owned credentials: drop them here.
    env = scrub_agent_denied_env(without_python_env(aws_spawn_env(argv[0])))
    proc: Optional[subprocess.Popen[str]] = None
    mark: int | None = None
    try:
        mark, fds = launch_refused_pipe(env, cleanup)
        try:
            proc = popen_limited(  # noqa: S603 — fixed argv, sandbox-wrapped (aws_spawn_command)
                aws_spawn_command(sandboxed),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                # The CLI writes UTF-8 because it inherits the PYTHONUTF8=1 that
                # ensure_utf8_console publishes, which aws-cli v1 and v2 honour.
                # A locale decode would read that as the Windows ANSI code page.
                **UTF8_TEXT,
                # The CLI runs ``credential_process`` by name on its OWN PATH,
                # which a GUI-launched gateway leaves minimal. The sandbox's
                # scrub of the AWS key variables still applies: the wrapped argv
                # runs it inside the child, on whatever env it is handed.
                # aws-cli v1 is Python: the gateway's PYTHONPATH/PYTHONHOME
                # would make it import the gateway's packages instead.
                env=env,
                pass_fds=fds,
            )
            if proc_sink is not None:
                try:
                    proc_sink(proc)
                except Exception:  # pragma: no cover - a sink must never break the call
                    logger.debug("proc_sink raised; ignoring", exc_info=True)
        except FileNotFoundError:
            # `aws` (or the sandbox wrapper) is not installed — return the
            # conventional 127 instead of a raw traceback so the first
            # `cloud launch` on a bare install gets an actionable message.
            missing = f"aws CLI not found — install it first ({AWS_CLI_INSTALL_URL}), then retry"
            if not IS_POSIX:
                # Only the default install folder is searched beyond the PATH this
                # process started with.
                missing += (
                    " (if you installed it to a folder other than the default, "
                    "restart Kiro Crew first)"
                )
            return (127, "", missing), False
        finally:
            for fd in fds:
                os.close(fd)
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            if IS_POSIX and not cleanup:
                proc.kill()  # no launcher: this is the CLI itself
            elif IS_POSIX:
                end_timed_out_aws(proc)
            else:
                kill_popen_tree(proc)
            out = _drain_killed_call(proc)
            return (124, out, f"aws call timed out after {timeout}s: {' '.join(args[:2])}"), False
        refused = proc.returncode > 0 and refused_by_config_save(err or "", seen, mark)
        return (proc.returncode or 0, out or "", err or ""), refused
    except KeyboardInterrupt:
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        raise
    finally:
        if mark is not None:
            os.close(mark)
        if cleanup:
            try:
                os.unlink(cleanup)
            except OSError:
                pass


def env_credentials_hint() -> str:
    """A hint when the user relies on env-var creds the sandbox scrubs.

    The sandbox strips the AWS key variables from every child env
    (its credential-isolation floor — never weakened per-callsite), so
    env-var-only auth cannot work through the launcher. Detect that setup and
    say so explicitly instead of a generic "could not resolve credentials".
    """
    if os.environ.get("AWS_SECRET_ACCESS_KEY") or os.environ.get("AWS_SESSION_TOKEN"):
        return (
            "Detected AWS credentials in environment variables — the launcher's "
            "sandbox does not pass those through. Use a profile instead: "
            "`aws configure sso` (or `aws configure`), then rerun with "
            "--profile <name>."
        )
    return ""


def configured_region(profile: str) -> str:
    """The Region the AWS config file sets for *profile*, or "" when it sets none.

    ``aws configure get`` reads only the config file, so this is the profile's own
    setting, never ``AWS_REGION``. An agent session may not run it and gets "".
    """
    try:
        rc, out, _err = run_aws(["configure", "get", "region"], profile)
    except CloudActionDenied:
        return ""
    return out.strip() if rc == 0 else ""


def is_access_denied(stderr: str) -> bool:
    """True if the stderr text is an authorization (not client-side) error."""
    return any(marker in stderr for marker in _AUTH_DENIED_MARKERS)


def service_error_code(stderr: str) -> str:
    """The AWS error code the aws CLI reports in *stderr*, or ``""`` when it names none.

    Read from the CLI's own ``An error occurred (<Code>)`` prefix, never from the
    rest of the text: the message after it quotes ARNs and role names a caller
    chose, and one of those may spell any code. The first such prefix is the
    CLI's, because neither an ARN nor a role or session name can hold a space or
    a parenthesis.
    """
    _before, found, rest = stderr.partition(_SERVICE_ERROR_PREFIX)
    if not found:
        return ""
    code, closed, _after = rest.partition(")")
    return code if closed else ""


#: The service's words for a refusal by a Deny statement, not by a missing Allow.
_EXPLICIT_DENY_MARK = "with an explicit deny"
#: The longest part of the service's sentence a remedy quotes.
_DENY_QUOTE_CHARS = 120


def is_explicit_deny(stderr: str) -> bool:
    """True when *stderr* is a refusal by a Deny statement, which no grant lifts."""
    return is_access_denied(stderr) and _EXPLICIT_DENY_MARK in stderr


#: The service's words for a refusal by a limit above the identity's own policies.
_POLICY_CEILING_RE = re.compile(
    r"because no (?:(?:service control|resource control|session|resource-based|VPC endpoint) policy"
    r"|permissions boundary) allows"
)


def is_policy_ceiling(stderr: str) -> bool:
    """True when *stderr* is a refusal that a policy on the user or role cannot lift."""
    return is_access_denied(stderr) and _POLICY_CEILING_RE.search(stderr) is not None


def grant_remedy(missing: str, stderr: str, *, see_policy: bool = True) -> str:
    """What the owner does about the denied action *missing*, as a clause ending in "retry".

    A missing Allow: grant it. A Deny statement: say so, in the service's own words, since
    the owner may hold the grant already and adding it again changes nothing.
    """
    if is_explicit_deny(stderr):
        tail = stderr[stderr.find(_EXPLICIT_DENY_MARK) :].splitlines()[0]
        quoted = tail[:_DENY_QUOTE_CHARS].rstrip(" .")
        return (
            f'a Deny statement refused `{missing}` (the service: "{quoted}"); a grant does '
            "not lift it, so find that statement in the policies of this AWS profile's "
            "principal and retry"
        )
    see = f" (see `{policy_command()}`)" if see_policy else ""
    return f"grant `{missing}`{see} and retry"


#: The command that prints the policy a denied call needs: the launch lane's own, set
#: for the length of a launch or a teardown (:func:`lane_policy`), else the EC2 lane's.
_POLICY_COMMAND: contextvars.ContextVar[str] = contextvars.ContextVar(
    "kirocrew_policy_command", default="kirocrew cloud iam-policy"
)


def policy_command() -> str:
    """The command a missing-permission remedy names, for the lane this call runs for."""
    return _POLICY_COMMAND.get()


@contextlib.contextmanager
def lane_policy(command: str) -> Iterator[None]:
    """Name *command* in every missing-permission remedy made inside the block."""
    token = _POLICY_COMMAND.set(command)
    try:
        yield
    finally:
        _POLICY_COMMAND.reset(token)


def map_missing_action(stderr: str) -> Optional[str]:
    """Extract the exact ``service:Action`` the user was denied, if present.

    AWS AccessDenied messages typically read
    ``... is not authorized to perform: ec2:RunInstances on resource ...``.
    Returns that ``ec2:RunInstances`` token, else ``None``.
    """
    if not is_access_denied(stderr):
        return None
    marker = "to perform: "
    idx = stderr.find(marker)
    if idx == -1:
        return None
    tail = stderr[idx + len(marker) :]
    token = tail.split()[0] if tail.split() else ""
    # An action looks like "service:Action"; guard against stray punctuation.
    token = token.strip().rstrip(".,")
    return token or None


def checked(
    args: list[str],
    profile: str = "",
    region: str = "",
    *,
    action: str,
    timeout: int = DEFAULT_TIMEOUT,
    visible_dirs: tuple[str, ...] = (),
) -> str:
    """Run an ``aws`` call, raising :class:`AWSError` on failure.

    ``action`` is a human label for the operation (e.g. ``"ec2:RunInstances"``);
    on an authorization failure the precise denied action is attached as
    ``missing_action`` so the UI can tell the user exactly what to grant.
    """
    run_extra = {"visible_dirs": visible_dirs} if visible_dirs else {}
    rc, out, err = run_aws(args, profile, region, timeout=timeout, **run_extra)
    if rc != 0:
        missing = map_missing_action(err)
        # The remedy leads the message and stands alone as ``summary``: the
        # dashboard shows that, and folds the raw denial (role and resource ARNs).
        cause = err.strip()[:400]
        summary = ""
        if missing:
            summary = f"{action} failed: {grant_remedy(missing, err)}"
        elif is_access_denied(err):
            summary = (
                f"{action} failed: add the missing permission "
                f"(see `{policy_command()}`) and retry"
            )
        raise AWSError(
            f"{summary} — {cause}" if summary else f"{action} failed: {cause}",
            action=action,
            missing_action=missing,
            returncode=rc,
            stderr=err,
            summary=summary,
            detail=err.strip() if summary else "",
        )
    return out


def checked_json(
    args: list[str],
    profile: str = "",
    region: str = "",
    *,
    action: str,
    timeout: int = DEFAULT_TIMEOUT,
    visible_dirs: tuple[str, ...] = (),
) -> Any:
    """Run a ``--output json`` ``aws`` call and parse the result.

    Raises :class:`AWSError` on a non-zero exit or unparseable output.
    """
    if "--output" not in args:
        args = [*args, "--output", "json"]
    check_extra = {"visible_dirs": visible_dirs} if visible_dirs else {}
    out = checked(args, profile, region, action=action, timeout=timeout, **check_extra)
    try:
        return json.loads(out or "null")
    except json.JSONDecodeError as exc:
        raise AWSError(f"{action}: could not parse aws JSON output: {exc}", action=action) from exc
