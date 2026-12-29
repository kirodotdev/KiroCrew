"""Hardened, minimal-environment CLI transport for source monitor probes."""

from __future__ import annotations

import locale
import logging
import os
import subprocess
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from contextlib import suppress
from pathlib import Path
from typing import IO

from kiro_crew import platform_compat
from kiro_crew.agent_sdk import finish_suspended_spawn
from kiro_crew.apps.registry import minimal_env
from kiro_crew.github_runner import (
    GH_PREVALIDATED_ENV,
    PROVIDER_CLI_OVERRIDE_ENV,
    SetupError,
    agent_writable_roots,
    apply_session_bus_address,
    provider_executable_candidates,
    resolve_gh,
    strict_provider_bins,
    validate_provider_executable,
)
from kiro_crew.sandbox import (
    carveout_shadowed_by_foreign_mask,
    popen_limited,
    sandboxed_spawn_argv,
)
from kiro_crew.sel import sel

_PASSTHROUGH = {
    "glab": frozenset({"GLAB_CONFIG_DIR", "GITLAB_HOST", "GITLAB_TOKEN"}),
    "az": frozenset({"AZURE_CONFIG_DIR", "AZURE_DEVOPS_EXT_PAT", "AZURE_EXTENSION_DIR"}),
}
_MONITOR_PROVIDER_CLIS = frozenset({"gh", *_PASSTHROUGH})


def glab_sign_in_dir() -> str:
    """``~/.config/glab-cli``, which every sandbox tier hides and a gateway glab run lifts.

    The gateway runs glab for its own reads with the person's sign-in, as it runs ``az``
    with ``~/.azure`` lifted; only agents lose sight of the token.
    """
    return os.path.join(os.path.expanduser("~"), ".config", "glab-cli")


_NETWORK_ENV = frozenset(
    {
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "no_proxy",
        "REQUESTS_CA_BUNDLE",
        "CURL_CA_BUNDLE",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
    }
)
_AMBIENT_IDENTITY_KEYS = frozenset({"SSH_AUTH_SOCK", "SSH_AGENT_PID", "GIT_SSH", "GIT_SSH_COMMAND"})
_INJECTION_ENV_KEYS = frozenset(
    {
        "CONDA_DEFAULT_ENV",
        "CONDA_PREFIX",
        "NODE_PATH",
        "NVM_DIR",
        "PYTHONHOME",
        "PYTHONPATH",
        "VIRTUAL_ENV",
    }
)
_MAX_STDOUT_BYTES = 1024 * 1024
_MAX_STDERR_BYTES = 64 * 1024
_READ_CHUNK_BYTES = 64 * 1024
_PIPE_JOIN_TIMEOUT_SECS = 2.0
_PROCESS_EXIT_TIMEOUT_SECS = 2.0
logger = logging.getLogger(__name__)


class _OutputTooLarge(ValueError):
    """A provider CLI pipe exceeded its byte bound."""


#: Provider CLIs the setting can relax: the maintainer's recorded decision on
#: monitor CLIs (``docs/decisions/``) names these three; every other monitor CLI
#: keeps the strict rule.
_RELAXABLE_MONITOR_CLIS = frozenset({"gh", "glab", "az"})


def monitors_require_system_cli() -> bool:
    """Whether the pull request monitors run only a system-installed provider CLI.

    The one decision for every monitor's ``gh``, ``glab`` and ``az``
    (:data:`_RELAXABLE_MONITOR_CLIS`). Off, the
    default, a monitor runs the copy the gateway user could run in a terminal,
    under the rule the dashboard's provider surfaces use. On, it runs only a
    root-owned, symlink-free copy unwritable by this account (the strict branch of
    :func:`validate_provider_executable`). ``monitoring.require_system_cli`` turns
    it on, and so does ``KIROCREW_PROVIDER_BIN_STRICT``. A config that cannot be
    read in full answers on, so a saved On is never lost to a read error.
    """
    if strict_provider_bins():
        return True
    try:
        from kiro_crew.config import live
        from kiro_crew.config.loader import KiroCrewConfig

        cfg = live.snapshot() or KiroCrewConfig.load()
        if cfg._base_unreadable or cfg._overlay_unreadable or "monitoring" in cfg.degraded_sections:
            return True
        return bool(cfg.monitoring.require_system_cli)
    except Exception:
        logger.warning("could not read monitoring.require_system_cli; using on", exc_info=True)
        return True


#: Beside ``GH_PREVALIDATED_ENV``: the monitor rule the parent validated that ``gh``
#: under, ``strict`` or ``relaxed`` (:func:`prevalidated_monitor_gh_env`). Private, set
#: only by the MCP gateway daemon for a backend it owns.
GH_PREVALIDATED_RULE_ENV = "_KIROCREW_GH_PREVALIDATED_RULE"


def _rule_name(strict: bool) -> str:
    return "strict" if strict else "relaxed"


def resolve_provider_cli(executable: str) -> str:
    """Resolve the provider CLI a monitor runs, under one rule.

    The rule is :func:`monitors_require_system_cli` for a CLI it may relax, and the
    strict rule for any other. With the rule off, ``gh`` resolves exactly as every
    other ``gh`` caller does (:func:`resolve_gh`) and ``glab`` and ``az`` take
    the same relaxed check through the loop below. A ``gh`` the parent validated under
    the strict rule (:data:`GH_PREVALIDATED_RULE_ENV`) is taken under it as well, by its
    identity pin, while the rule is strict now: inside a sandbox the ownership walk the
    strict rule needs cannot pass for any file.
    """
    if executable not in _MONITOR_PROVIDER_CLIS:
        raise SetupError("unsupported provider CLI", reason="unsupported_provider")
    strict = executable not in _RELAXABLE_MONITOR_CLIS or monitors_require_system_cli()
    # A parent handoff is checked against its identity pin at every read, never from
    # the cache: the file at that path may be replaced while this process lives.
    handoff = executable == "gh" and os.environ.get(GH_PREVALIDATED_ENV) is not None
    if executable == "gh" and not strict:
        return resolve_gh(cache=False) if handoff else resolve_gh()
    if handoff and os.environ.get(GH_PREVALIDATED_RULE_ENV) == _rule_name(True):
        return resolve_gh(cache=False)
    override_name = PROVIDER_CLI_OVERRIDE_ENV[executable]
    override = os.environ.get(override_name)
    candidates = (override,) if override is not None else provider_executable_candidates(executable)
    last_error = ""
    # A set override that fails is an operator choice the trust check refused;
    # otherwise only a rejection other than "does not exist" means a binary was
    # found and refused, matching the dashboard source-link runner.
    untrusted = override is not None
    for candidate in candidates:
        if not candidate:
            last_error = "empty override"
            continue
        try:
            return validate_provider_executable(candidate, require_protected=strict)
        except ValueError as exc:
            last_error = str(exc)
            if last_error != "path does not exist":
                untrusted = True
    detail = f" ({last_error})" if last_error else ""
    raise SetupError(
        f"no usable `{executable}` CLI found{detail}",
        reason="executable_untrusted" if untrusted else "executable_not_found",
    )


def resolve_monitor_gh() -> str:
    """The ``gh`` a GitHub monitor runs: :func:`resolve_provider_cli` for ``gh``."""
    return resolve_provider_cli("gh")


def prevalidated_monitor_gh_env() -> dict[str, str]:
    """The ``gh`` handoff for a sandboxed child that reads as a monitor, or ``{}``.

    Validates the file now, outside the sandbox and with no cached answer, under the
    monitor rule in force (:func:`monitors_require_system_cli`), and pins the identity
    of the file that check passed (``github_runner.GH_PREVALIDATED_ENV``) with the rule
    (:data:`GH_PREVALIDATED_RULE_ENV`). The child takes it only under that rule or a
    looser one. ``{}`` when no ``gh`` passes, so the child's own read answers the setup
    error, or when this process itself holds a handoff, which it did not validate.
    Blocking.
    """
    if os.environ.get(GH_PREVALIDATED_ENV) is not None:
        logger.warning("gh handoff: this process holds one it did not validate; none passed on")
        return {}
    strict = monitors_require_system_cli()
    try:
        resolved = resolve_gh(cache=False) if not strict else _validated_strict_gh()
        st = os.stat(resolved)
    except (SetupError, OSError):
        return {}
    return {
        GH_PREVALIDATED_ENV: f"{resolved}|{st.st_dev}:{st.st_ino}",
        GH_PREVALIDATED_RULE_ENV: _rule_name(strict),
    }


def _validated_strict_gh() -> str:
    """The first ``gh`` the strict rule accepts, read now, or :class:`SetupError`."""
    override = os.environ.get(PROVIDER_CLI_OVERRIDE_ENV["gh"])
    candidates = (override,) if override is not None else provider_executable_candidates("gh")
    for candidate in candidates:
        if not candidate:
            continue
        try:
            return validate_provider_executable(candidate, require_protected=True)
        except ValueError:
            continue
    raise SetupError("no usable `gh` CLI found", reason="executable_untrusted")


def provider_cli_env(
    executable: str,
    *,
    credentials: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Build the exact provider-scoped child environment."""
    if executable not in _PASSTHROUGH:
        raise SetupError("unsupported provider CLI")
    supplied = dict(credentials or {})
    allowed = _PASSTHROUGH[executable] | _NETWORK_ENV
    values = {
        key: supplied[key] if key in supplied else os.environ.get(key, "")
        for key in allowed
        if key in supplied or os.environ.get(key, "")
    }
    env = minimal_env(**values)
    # An explicit empty credential is a scrub sentinel. Keep it through the
    # minimal-env merge so an ambient credential cannot reappear in the child.
    for key, value in supplied.items():
        if key in allowed and not value:
            env.pop(key, None)
    for key in tuple(env):
        if key.upper() in _AMBIENT_IDENTITY_KEYS | _INJECTION_ENV_KEYS:
            del env[key]
    apply_session_bus_address(env)
    system_path = platform_compat.trusted_system_path()
    if system_path is None:
        env.pop("PATH", None)
    else:
        env["PATH"] = system_path
    env["NO_COLOR"] = "1"
    if executable == "glab":
        env["GLAMOUR_STYLE"] = "notty"
    else:
        operator_home = os.environ.get("HOME") or os.path.expanduser("~")
        raw_config_dir = env.get(
            "AZURE_CONFIG_DIR",
            os.path.join(operator_home, ".azure"),
        )
        env["AZURE_CONFIG_DIR"] = _validated_azure_dir(raw_config_dir, "AZURE_CONFIG_DIR")
        raw_extension_dir = env.get(
            "AZURE_EXTENSION_DIR",
            os.path.join(env["AZURE_CONFIG_DIR"], "cliextensions"),
        )
        env["AZURE_EXTENSION_DIR"] = _validated_azure_dir(
            raw_extension_dir,
            "AZURE_EXTENSION_DIR",
        )
        env["AZURE_CORE_ONLY_SHOW_ERRORS"] = "1"
        env["AZURE_EXTENSION_USE_DYNAMIC_INSTALL"] = "no"
    return env


def _validated_azure_dir(raw: str, variable: str) -> str:
    """Confine Azure CLI read exceptions to its protected credential tree."""
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        raise SetupError(f"{variable} must be an absolute path")
    resolved = candidate.resolve(strict=False)
    if os.environ.get("KIROCREW_POD"):
        crew_home = os.environ.get("KIROCREW_HOME")
        if not crew_home:
            raise SetupError(f"{variable} requires KIROCREW_HOME in a pod")
        root = Path(crew_home).expanduser().resolve(strict=False)
        if resolved == root or root not in resolved.parents:
            raise SetupError(f"{variable} must stay beneath KIROCREW_HOME in a pod")
        # Pod startup scrubs provider credentials and deliberately redirects CLI
        # state beneath the disposable, agent-writable pod home.
        return os.fspath(resolved)
    home = os.environ.get("HOME") or os.path.expanduser("~")
    root = (Path(home).expanduser() / ".azure").resolve(strict=False)
    if resolved != root and root not in resolved.parents:
        raise SetupError(f"{variable} must stay beneath HOME/.azure")
    writable_roots = tuple(root.resolve(strict=False) for root in agent_writable_roots())
    if any(resolved == root or root in resolved.parents for root in writable_roots):
        raise SetupError(f"{variable} must stay outside agent-writable roots")
    return os.fspath(resolved)


def run_provider_cli(
    executable: str,
    argv: Sequence[str],
    *,
    timeout: float,
    credentials: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run a validated provider CLI with bounded time, memory, and credentials."""
    try:
        if executable not in _PASSTHROUGH:
            # ``gh`` resolves here for the GitHub monitor but runs through
            # ``github_runner.run_gh``, which owns its environment.
            raise SetupError("unsupported provider CLI", reason="unsupported_provider")
        binary = resolve_provider_cli(executable)
    except SetupError as exc:
        # CLI trust resolution is itself a permission decision. Record the
        # refusal before returning it so a missing or untrusted provider binary
        # cannot bypass the source-probe audit trail.
        _audit_provider_cli(executable, "denied", reason=exc.reason or "executable_untrusted")
        raise
    try:
        _audit_provider_cli(executable, "invoked", critical=True)
    except Exception as exc:
        raise SetupError("provider CLI audit unavailable") from exc
    cleanup_path: str | None = None
    try:
        args = [binary, *argv]
        base_env = provider_cli_env(executable, credentials=credentials)
        visible_dirs: tuple[str, ...] = (
            (base_env["AZURE_CONFIG_DIR"], base_env["AZURE_EXTENSION_DIR"])
            if executable == "az"
            else (glab_sign_in_dir(),) if executable == "glab" else ()
        )
        # In a pod both Azure dirs sit beneath the crew data home, so a data
        # home relocated beneath a foreign mask would lift that mask for this
        # child; each dir is its own carve-out entry, so the equality-exempt
        # guard refuses only a foreign ancestor. Off-pod the dirs stay within
        # HOME/.azure and outside agent-writable roots, and the extension dir
        # is a descendant of the `.azure` mask entry the grant lifts, so the
        # guard is not asked there.
        if os.environ.get("KIROCREW_POD") and any(
            carveout_shadowed_by_foreign_mask(path, mode="standard") for path in visible_dirs
        ):
            raise SetupError(
                "Azure CLI state sits beneath an independently masked directory; "
                "carving it out would unmask that tree"
            )
        spawn_args, spawn_env, cleanup_path = sandboxed_spawn_argv(
            args,
            mode="standard",
            env=base_env,
            strip_python_env=True,
            extra_visible_dirs=visible_dirs,
        )
        for key in credentials or ():
            if key in base_env:
                spawn_env[key] = base_env[key]
            else:
                spawn_env.pop(key, None)
        with popen_limited(
            spawn_args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=spawn_env,
            cwd=os.path.abspath(os.sep),
            start_new_session=platform_compat.IS_POSIX,
            creationflags=(
                platform_compat.CREATE_NEW_PROCESS_GROUP | platform_compat.CREATE_SUSPENDED
            ),
        ) as proc:
            if not finish_suspended_spawn(
                proc,
                proc.pid,
                label=f"{executable} monitor probe",
            ):
                raise SetupError(
                    "failed to resume provider CLI after applying Windows resource limits"
                )
            assert proc.stdout is not None
            assert proc.stderr is not None
            group = _provider_group(proc)
            readers = ThreadPoolExecutor(max_workers=2)
            try:
                stdout_future = readers.submit(
                    _read_limited,
                    proc.stdout,
                    _MAX_STDOUT_BYTES,
                    proc,
                    group,
                )
                stderr_future = readers.submit(
                    _read_limited,
                    proc.stderr,
                    _MAX_STDERR_BYTES,
                    proc,
                    group,
                )
                try:
                    returncode = proc.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    _stop_provider_process(proc, group)
                    raise
                try:
                    stdout = stdout_future.result(timeout=_PIPE_JOIN_TIMEOUT_SECS)
                    stderr = stderr_future.result(timeout=_PIPE_JOIN_TIMEOUT_SECS)
                except FutureTimeoutError as exc:
                    _stop_provider_process(proc, group)
                    raise SetupError("provider CLI pipes did not close") from exc
            finally:
                readers.shutdown(wait=False, cancel_futures=True)
    except subprocess.TimeoutExpired:
        _audit_provider_cli(executable, "failed", reason="timeout")
        raise
    except _OutputTooLarge:
        _audit_provider_cli(executable, "failed", reason="output_too_large")
        raise
    except Exception:
        _audit_provider_cli(executable, "failed", reason="provider_error")
        raise
    finally:
        if cleanup_path:
            with suppress(OSError):
                os.unlink(cleanup_path)
    try:
        decoded = subprocess.CompletedProcess(
            args,
            returncode,
            stdout=_decode_output(executable, stdout),
            stderr=_decode_output(executable, stderr),
        )
    except UnicodeDecodeError as exc:
        _audit_provider_cli(executable, "failed", reason="output_not_utf8")
        raise SetupError("provider CLI returned non-UTF-8 output") from exc
    if decoded.returncode == 0:
        _audit_provider_cli(executable, "completed")
    else:
        _audit_provider_cli(executable, "failed", reason="exit_nonzero")
    return decoded


def _decode_output(executable: str, raw: bytes) -> str:
    """Decode one provider CLI pipe as UTF-8, or Windows ``az`` output as the ANSI code page.

    The Windows installer's ``az`` starts its bundled Python with ``-I``, which
    ignores ``PYTHONUTF8`` and ``PYTHONIOENCODING``, so on a pipe it writes the
    ANSI code page (cp1252 on a Western European install). ``locale.getencoding``
    names that page even when this process runs in UTF-8 mode. Output that is
    valid UTF-8 reads as UTF-8 first. ``glab`` is a Go program that writes UTF-8,
    so it gets no fallback. A monitor parses stdout as JSON, so a byte neither
    decode can read raises ``UnicodeDecodeError`` instead of being replaced.
    """
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        if executable != "az" or not platform_compat.IS_WINDOWS:
            raise
    return raw.decode(locale.getencoding())


def _read_limited(
    stream: IO[bytes],
    maximum: int,
    proc: subprocess.Popen[bytes],
    group: int | None = None,
) -> bytes:
    """Drain one child pipe while terminating the process at the byte ceiling."""
    output = bytearray()
    while True:
        chunk = stream.read(min(_READ_CHUNK_BYTES, maximum + 1 - len(output)))
        if not chunk:
            return bytes(output)
        output.extend(chunk)
        if len(output) > maximum:
            _kill_provider_tree(proc, group)
            raise _OutputTooLarge("provider CLI output exceeds the monitor bound")


def _provider_group(proc: subprocess.Popen[bytes]) -> int | None:
    """The process group the sandbox wrapper leads, or ``None`` off POSIX.

    ``start_new_session`` makes the wrapper a session leader, so its pid is its
    group id from the moment it starts. The kernel refuses a session leader both
    ``setpgid`` and ``setsid``, so the wrapper cannot leave that group and its
    group id needs no read-back. Recording it here, rather than reading it when
    the probe is torn down, keeps the group addressable after the wrapper exits:
    a provider CLI can leave a background child that still holds the output
    pipes, and that child stays in this group.
    """
    return proc.pid if platform_compat.IS_POSIX else None


def _kill_provider_tree(proc: subprocess.Popen[bytes], group: int | None = None) -> None:
    """Terminate the sandbox wrapper and provider descendants without orphaning.

    *group* is signalled even when the wrapper has already exited. Its id
    cannot name another group while any member of this one is alive, and
    ``pgroup_exists`` is checked first, so an emptied group is left alone.
    """
    if group is not None:
        with suppress(OSError, ValueError):
            if platform_compat.pgroup_exists(group):
                platform_compat.kill_process_group(group, platform_compat.SIGKILL)
    if proc.poll() is not None:
        return
    try:
        platform_compat.kill_process_tree(proc.pid, platform_compat.SIGKILL)
    except (OSError, ValueError):
        with suppress(ProcessLookupError):
            proc.kill()


def _stop_provider_process(proc: subprocess.Popen[bytes], group: int | None = None) -> None:
    """Bound process-tree termination and unblock both pipe readers."""
    _kill_provider_tree(proc, group)
    for stream in (proc.stdout, proc.stderr):
        if stream is not None:
            with suppress(OSError, ValueError):
                stream.close()
    try:
        proc.wait(timeout=_PROCESS_EXIT_TIMEOUT_SECS)
    except subprocess.TimeoutExpired:
        with suppress(Exception):
            proc.kill()
        try:
            proc.wait(timeout=_PROCESS_EXIT_TIMEOUT_SECS)
        except subprocess.TimeoutExpired as exc:
            raise SetupError("provider CLI process did not terminate") from exc


def audit_provider_cli_denied(executable: str, *, reason: str = "authorization_refused") -> None:
    """Audit preflight refusals without forwarding targets or credentials."""
    _audit_provider_cli(executable, "denied", reason=reason)


def _audit_provider_cli(
    executable: str,
    outcome: str,
    *,
    reason: str = "",
    critical: bool = False,
) -> None:
    """Record only provider identity, coarse lifecycle, and a fixed reason word.

    ``reason`` comes from a fixed vocabulary (``executable_not_found``,
    ``executable_untrusted``, ``unsupported_provider``, ``authorization_refused``,
    ``host_not_allowlisted``, ``exit_nonzero``, ``timeout``, ...), never a
    target, argv, credential, or process output.
    """
    try:
        sel().log_api_access(
            caller="core:monitor",
            operation=f"monitor.{executable}_probe",
            outcome=outcome,
            source="builtin-app",
            resources=executable,
            error=reason,
            critical=critical,
        )
    except Exception:
        if critical:
            raise
