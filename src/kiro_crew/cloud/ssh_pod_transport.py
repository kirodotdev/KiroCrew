"""The attach lane's ``PodTransport``: ``ssh`` to a machine the owner already has.

The owner types a destination (an alias of their ssh configuration, ``user@host`` or
``host``, and an optional port). Everything else is their ssh configuration as it is:
keys, agent, user, proxy commands, jump hosts and known hosts. This module stores no key
and writes no ssh configuration. It reuses the ssh code the Instances transport runs
(``instances/validation.py``, ``instances/token_mint.py``,
``instances/ssh_tunnel_manager_child_text.py``) and writes no second ssh runner.

* ``run`` feeds core's script to ``sh -s`` on the host (:func:`run_argv`): no terminal
  whatever the configuration says (``-T``, ``RequestTTY=no``), batch mode, no agent or X11
  forwarding, and no forward the configuration sets. A connect may take a minute through
  a proxy command (``ConnectTimeout``), so the connection is shared for a short time
  through a product-owned control socket (:func:`control_path`).
* ``forward`` is the tunnel manager's loopback-only ``ssh -N -L`` (:func:`forward_argv`),
  its own process, supervised by core.
* Host keys are the owner's known hosts and checking settings as they are: nothing here
  adds an option that weakens them, and nothing refuses a destination because the
  owner's configuration is lax. An unknown key fails (batch mode cannot ask) and is
  reported ``host_key_unknown``; :func:`read_config` says, without connecting, whether the
  owner's configuration checks the key at all.

The destination is data: it passes ``validate_ssh_host``, comes after ``--``, and is one
argv element that no local shell splits.
"""

from __future__ import annotations

import os
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, NamedTuple, Optional

from kiro_crew.cloud import host_pod_scripts
from kiro_crew.platform.interfaces_pods import PodRunResult, PodTransportError
from kiro_crew.platform_compat import kill_popen_tree

#: The command the host runs: a POSIX shell reading core's script from stdin.
REMOTE_COMMAND = "exec sh -s"
#: Seconds a connect may take: a proxy command can take many.
CONNECT_TIMEOUT_SECS = 60
#: Seconds a shared connection stays up after its last use.
CONTROL_PERSIST_SECS = 60
#: A control socket path must stay under this many bytes: 104 (``sun_path`` on macOS, 108
#: on Linux) less the 17 characters ssh adds to the shared connection's temporary name while it binds.
MAX_CONTROL_PATH = 87
#: The data-home leaf the shared connections live in: hidden from every agent sandbox
#: (``sandbox_leaves._CREW_HIDDEN_LEAVES``), never the agent-visible ``run`` folder.
CONTROL_LEAF = "ssh-attach"
#: The length ssh's ``%C`` expands to (a hash of the connection).
_CONTROL_HASH_CHARS = 40
#: Seconds a ``-G`` or ``-O exit`` call may take; neither connects to the host.
LOCAL_CALL_SECS = 15
LOOPBACK = "127.0.0.1"

#: What an ssh exit of 255 meant, by its stderr, in the order they are checked.
HOST_KEY_CHANGED = "host_key_changed"
HOST_KEY_UNKNOWN = "host_key_unknown"
AUTH_FAILED = "auth_failed"
PROXY_TOOL_MISSING = "proxy_tool_missing"
CANNOT_REACH = "cannot_reach"
SSH_MISSING = "ssh_missing"
SSH_FAILED = "ssh_failed"
#: A shared connection that stopped answering: closed and the call made again once.
CONTROL_WEDGED = "control_wedged"

SENTENCES = {
    HOST_KEY_CHANGED: "This host's key is not the one your known hosts file holds for it.",
    HOST_KEY_UNKNOWN: (
        "Your known hosts file has no key for this host: connect once in your own terminal "
        "to confirm it, then check again."
    ),
    AUTH_FAILED: "The host refused your ssh sign-in.",
    PROXY_TOOL_MISSING: "Your ssh configuration's proxy command could not find a program it runs.",
    CANNOT_REACH: "The host could not be reached.",
    SSH_MISSING: "There is no ssh client on this computer.",
    SSH_FAILED: "ssh could not connect to the host.",
    CONTROL_WEDGED: "The shared ssh connection to the host stopped answering.",
}

_CHANGED = re.compile(r"REMOTE HOST IDENTIFICATION HAS CHANGED|Host key for .* has changed")
_UNKNOWN = re.compile(
    r"Host key verification failed|No (?:[A-Z0-9-]+ )?host key is known|"
    r"host key is not known|authenticity of host",
    re.IGNORECASE,
)
_REACH = re.compile(
    r"Could not resolve hostname|Name or service not known|Connection refused|timed out|"
    r"No route to host|Network is unreachable|Connection closed by|Connection reset|"
    r"kex_exchange_identification",
    re.IGNORECASE,
)
_WEDGED = re.compile(r"Control socket connect|mux_client|ControlSocket .* already exists")
#: How a shell, ssh or a proxy names the program a proxy command could not find, in the
#: order tried: zsh's ``command not found: NAME``, bash's ``NAME: command not found``,
#: dash's and ``exec``'s ``NAME: not found``, and a plugin's own ``NAME is not installed``.
_MISSING_NAME = (
    re.compile(r"command not found: ([A-Za-z0-9._+-]{1,64})"),
    re.compile(r"([A-Za-z0-9._+-]{1,64}): (?:command )?not found"),
    re.compile(r"([A-Za-z0-9._+-]{1,64}) is not installed"),
)
#: The ``ssh -G`` values that leave the host key unchecked.
_LAX_CHECKING = ("no", "off", "false", "accept-new")


class DestinationRefused(ValueError):
    """A destination or port that may not reach an ssh argv; nothing was started."""

    def __init__(self, code: str, detail: str) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


def destination(value: Any) -> str:
    """*value* as an ssh destination, or :class:`DestinationRefused` (``invalid_destination``)."""
    from kiro_crew.instances.validation import SshValidationError, validate_ssh_host

    if not isinstance(value, str) or value != value.strip():
        raise DestinationRefused("invalid_destination", "the destination is not one word")
    try:
        return validate_ssh_host(value)
    except SshValidationError as exc:
        raise DestinationRefused("invalid_destination", str(exc)) from None


def port(value: Any) -> int:
    """*value* as a port (``0`` for the configuration's own), or ``invalid_port``."""
    if value is None:
        return 0
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 65535:
        raise DestinationRefused("invalid_port", "the port is a whole number 1 to 65535")
    return value


def _port_args(number: int) -> list[str]:
    return ["-p", str(number)] if number else []


_PIN_HOST = re.compile(r"[A-Za-z0-9._:-]{1,253}")
_PIN_USER = re.compile(r"[A-Za-z0-9._@-]{1,128}")
_PIN_KEY = re.compile(r"[A-Za-z0-9._:\[\]-]{1,260}")


def pin(hostname: Any, user: Any, host_key: Any = "") -> tuple[str, ...]:
    """The account an attachment recorded, as ``(hostname, user[, host_key])``, or
    ``invalid_destination``.

    Every call then names that account itself (:func:`_pin_args`), so an alias the owner's
    configuration later points elsewhere still reaches the attached account only. With
    *host_key*, the name the host's key was looked up under (:attr:`SshConfig.host_key_name`),
    every call checks the key under that name: a changed route or ``HostKeyAlias`` cannot
    make another machine's known key pass for this one's.
    """
    host, name, key = str(hostname or ""), str(user or ""), str(host_key or "")
    if not (_PIN_HOST.fullmatch(host) and _PIN_USER.fullmatch(name)):
        raise DestinationRefused("invalid_destination", "the recorded account cannot be named")
    if key and not _PIN_KEY.fullmatch(key):
        raise DestinationRefused("invalid_destination", "the recorded host key cannot be named")
    return (host, name, key) if key else (host, name)


def _pin_args(pinned: Optional[tuple[str, ...]]) -> list[str]:
    if not pinned:
        return []
    key = ["-o", f"HostKeyAlias={pinned[2]}"] if len(pinned) > 2 else []
    return ["-o", f"HostName={pinned[0]}", "-o", f"User={pinned[1]}", *key]


def _plain_options() -> list[str]:
    """The options every call carries: no prompt, no terminal, nothing forwarded to the host."""
    return [
        "-o",
        "BatchMode=yes",
        "-o",
        "RequestTTY=no",
        "-o",
        f"ConnectTimeout={CONNECT_TIMEOUT_SECS}",
        "-o",
        "ServerAliveInterval=15",
        "-o",
        "ServerAliveCountMax=4",
        "-o",
        "ForwardAgent=no",
        "-o",
        "ForwardX11=no",
        "-o",
        "PermitLocalCommand=no",
    ]


_VERSION = re.compile(r"OpenSSH_(?:for_Windows_)?(\d+)\.(\d+)")
_versions: dict[str, tuple[int, int]] = {}


def client_version() -> tuple[int, int]:
    """The ssh client's OpenSSH ``(major, minor)`` (``ssh -V``), ``(0, 0)`` when unread.

    Read once for each ssh program found on ``PATH``.
    """
    import shutil

    program = shutil.which("ssh") or ""
    if program not in _versions:
        try:
            err = _local_call(["ssh", "-V"])[2]
        except PodTransportError:
            err = ""
        found = _VERSION.search(err)
        _versions[program] = (int(found[1]), int(found[2])) if found else (0, 0)
    return _versions[program]


def _session_options(*, forward: bool) -> list[str]:
    """Pins of the owner's session settings that would end a call or leave it unwatched.

    A ``RemoteCommand`` would refuse the run's own command (OpenSSH 7.6 and later), and
    ``StdinNull``, ``SessionType`` and ``ForkAfterAuthentication`` (8.7 and later) would
    take the script's stdin or detach a forward from core: each only on a client that
    knows it, since an older one refuses an option it does not know (and its configuration
    cannot set it either). A forward keeps ``-N``'s own session type.
    """
    version = client_version()
    pins = ["RemoteCommand=none"] if version >= (7, 6) else []
    if version >= (8, 7):
        pins.append("ForkAfterAuthentication=no")
        if not forward:
            pins += ["StdinNull=no", "SessionType=default"]
    return [word for pin in pins for word in ("-o", pin)]


def control_path() -> Optional[str]:
    """The product-owned control socket template, or ``None`` when it cannot be used.

    ``<data home>/ssh-attach/%C``, in a directory only this user can enter and that every
    agent sandbox masks (:data:`CONTROL_LEAF`): a connect to the socket runs commands on
    the attached machine. Only when the expanded path stays under :data:`MAX_CONTROL_PATH`
    bytes.
    """
    from kiro_crew.config.paths import config_dir

    folder = Path(config_dir()) / CONTROL_LEAF
    if len(str(folder)) + 1 + _CONTROL_HASH_CHARS >= MAX_CONTROL_PATH:
        return None
    if "%" in str(folder):
        # ssh expands ``%`` in a ControlPath: a ``%`` of the folder's own fails every call.
        return None
    try:
        folder.mkdir(parents=True, exist_ok=True)
        os.chmod(folder, 0o700)  # nosemgrep: python.lang.security.audit.insecure-file-permissions.insecure-file-permissions  # noqa: E501  # fmt: skip
    except OSError:
        return None
    return str(folder / "%C")


def run_argv(
    dest: str, number: int, control: Optional[str], pinned: Optional[tuple[str, ...]] = None
) -> list[str]:
    """``ssh`` running :data:`REMOTE_COMMAND` on *dest*, sharing *control* when given."""
    sharing = (
        [
            "-o",
            "ControlMaster=auto",  # wokeignore:rule=master
            "-o",
            f"ControlPath={control}",
            "-o",
            f"ControlPersist={CONTROL_PERSIST_SECS}",
        ]
        if control
        else ["-o", "ControlPath=none", "-o", "ControlMaster=no"]  # wokeignore:rule=master
    )
    return [
        "ssh",
        "-T",
        *_plain_options(),
        "-o",
        "ClearAllForwardings=yes",
        "-o",
        "LogLevel=ERROR",
        *sharing,
        *_session_options(forward=False),
        *_pin_args(pinned),
        *_port_args(number),
        "--",
        dest,
        REMOTE_COMMAND,
    ]


def forward_argv(
    dest: str,
    number: int,
    local_port: int,
    remote_port: int,
    pinned: Optional[tuple[str, ...]] = None,
) -> list[str]:
    """The tunnel manager's loopback ``ssh -N -L``, with this lane's options, to *dest*."""
    from kiro_crew.instances.ssh_tunnel_manager_child_text import _build_ssh_tunnel_argv

    base = _build_ssh_tunnel_argv(dest, local_port, remote_port, compression=False)
    if not base or base[-1] != dest:
        raise DestinationRefused("invalid_destination", "the tunnel argv did not end in it")
    # The listener is named 127.0.0.1 already; the connection to the host takes any
    # address family, as the preflight's does, so an IPv6-only host gets its forward too.
    # ``any`` even when the alias says ``inet6``: ssh binds the listener in that family
    # too, and 127.0.0.1 has no IPv6 form.
    kept = [w for i, w in enumerate(base[:-1]) if "AddressFamily=inet" not in base[i : i + 2]]
    # Ahead of the tunnel manager's own values, since ssh keeps the first it reads: its
    # debug lines say whether it bound this forward's listener (:func:`_drain`), so the
    # forward is ready only once ssh itself owns the port. A listener of the alias's own
    # ``LocalForward`` that is already held stays a warning, as for the tunnel manager.
    return [
        kept[0],
        *_FORWARD_PROOF,
        "-o",
        "AddressFamily=any",
        *kept[1:],
        *_plain_options(),
        *_session_options(forward=True),
        *_pin_args(pinned),
        *_port_args(number),
        "--",
        dest,
    ]


_FORWARD_PROOF = ["-o", "LogLevel=DEBUG1"]
#: The line ssh writes as it binds the listener of a ``-L``, before the bind itself.
_LISTENING = "Local forwarding listening on " + LOOPBACK + " port %d."
#: The line ssh writes when that bind fails.
_BIND_FAILED = "bind [" + LOOPBACK + "]:%d: "
#: The line ssh writes once it has tried every forward's listener.
_SESSION = "Entering interactive session."
#: The non-debug stderr lines a forward keeps for its failure text.
_KEPT_LINES = 40


def exit_argv(
    dest: str, number: int, control: str, pinned: Optional[tuple[str, ...]] = None
) -> list[str]:
    """``ssh -O exit``: end the shared connection to *dest*, if one is up.

    Never a new connection: an alias that always shares would have ssh connect instead of
    sending the request (the option below turns that off), and nothing may prompt.
    """
    return [
        "ssh",
        "-o",
        "ControlMaster=no",  # wokeignore:rule=master
        "-o",
        "BatchMode=yes",
        "-o",
        f"ControlPath={control}",
        "-O",
        "exit",
        *_pin_args(pinned),
        *_port_args(number),
        "--",
        dest,
    ]


def config_argv(dest: str, number: int) -> list[str]:
    """``ssh -G``: what the owner's configuration resolves *dest* to. Connects to nothing."""
    return ["ssh", "-G", *_port_args(number), "--", dest]


def classify(stderr: str) -> str:
    """The code an ssh exit of 255 carries, read from its *stderr*."""
    from kiro_crew.instances.token_mint import PROXY_TOOL_ABSENT, PROXY_TOOL_MISSING_SIGNALS
    from kiro_crew.ssh_auth_refusal import is_ssh_auth_refusal

    text = stderr or ""
    low = text.lower()
    if _CHANGED.search(text):
        return HOST_KEY_CHANGED
    if _UNKNOWN.search(text):
        return HOST_KEY_UNKNOWN
    if _WEDGED.search(text):
        return CONTROL_WEDGED
    if is_ssh_auth_refusal(low):
        return AUTH_FAILED
    if any(signal in low for signal in PROXY_TOOL_MISSING_SIGNALS) or PROXY_TOOL_ABSENT.search(
        text
    ):
        return PROXY_TOOL_MISSING
    if _REACH.search(text):
        return CANNOT_REACH
    return SSH_FAILED


def missing_command(stderr: str) -> str:
    """The program a proxy command could not find, as its *stderr* names it, or ``""``."""
    for pattern in _MISSING_NAME:
        found = pattern.findall(stderr or "")
        names = [n for n in found if n.lower() not in ("sh", "bash", "zsh", "exec", "1")]
        if names:
            return names[-1]
    return ""


def proxy_sentence(name: str) -> str:
    """:data:`PROXY_TOOL_MISSING`'s sentence, naming the program when it is known.

    The ssh client gets the gateway's own ``PATH`` (``token_mint.ssh_spawn_argv_env``, the
    one widening rule every ssh and ``aws`` child shares) with the owner's login ``PATH``
    folders appended (``cloud/owner_login_path.py``), so a helper this still misses is on
    neither.
    """
    if not name:
        return SENTENCES[PROXY_TOOL_MISSING]
    return (
        f"Your ssh configuration's proxy command could not find {name}: it is not on the "
        "PATH this Kiro Crew gives ssh, which includes your login PATH. Give the proxy "
        "command its full path."
    )


def failure(code: str, stderr: str = "") -> PodTransportError:
    """A :class:`PodTransportError` whose text leads with *code* and one sentence.

    For :data:`PROXY_TOOL_MISSING` the sentence names the program *stderr* says is missing,
    and the error carries it as ``missing_command``.
    """
    if code == PROXY_TOOL_MISSING:
        name = missing_command(stderr)
        error = PodTransportError(f"{code}: {proxy_sentence(name)}")
        error.missing_command = name  # type: ignore[attr-defined]
        return error
    return PodTransportError(f"{code}: {SENTENCES.get(code, SENTENCES[SSH_FAILED])}")


def _spawn(
    argv: list[str], *, keep_stdin: bool = False, stderr: Any = None, shared: bool = False
) -> Any:
    from kiro_crew.cloud.owner_login_path import appended
    from kiro_crew.instances.token_mint import popen_one_shot_ssh, ssh_spawn_argv_env

    head, env = ssh_spawn_argv_env(argv)
    # The owner's login PATH folders go after the PATH ssh already gets, never before
    # it, so a ProxyCommand helper installed per user is found and no name that resolves
    # today resolves elsewhere (``cloud/owner_login_path.py``). Only this lane's ssh.
    env = {**env, "PATH": appended(env.get("PATH", ""))}
    # A jump host's ssh does not get this call's BatchMode: no password dialog either.
    env["SSH_ASKPASS_REQUIRE"] = "never"
    try:
        return popen_one_shot_ssh(head, env, keep_stdin=keep_stdin, stderr=stderr, shared=shared)
    except OSError:
        raise failure(SSH_MISSING) from None


def _local_call(argv: list[str]) -> tuple[int, str, str]:
    """Run an ssh call that connects to nothing (``-G``, ``-O``): ``(code, out, err)``."""
    proc = _spawn(argv)
    try:
        out, err = proc.communicate(timeout=LOCAL_CALL_SECS)
    except subprocess.TimeoutExpired:
        kill_popen_tree(proc)
        proc.communicate()
        return -1, "", "timed out"
    return proc.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")


class SshConfig(NamedTuple):
    """What the owner's ssh configuration resolves a destination to (``ssh -G``)."""

    user: str
    hostname: str
    port: int
    host_key_checked: bool
    via_proxy: bool
    #: The name ssh looks the host's key up under: the ``HostKeyAlias``, else the host
    #: name with a port other than 22 (``[host]:port``); ``""`` when it cannot be named.
    host_key_name: str = ""


def read_config(dest: str, number: int = 0) -> SshConfig:
    """The owner's configuration for *dest*, read locally. Raises :class:`PodTransportError`."""
    code, out, err = _local_call(config_argv(dest, number))
    if code != 0:
        raise failure(classify(err), err)
    values: dict[str, str] = {}
    for line in out.splitlines():
        key, _, value = line.strip().partition(" ")
        if key:
            values.setdefault(key.lower(), value.strip())
    checking = values.get("stricthostkeychecking", "ask").lower()
    known = values.get("userknownhostsfile", "")
    lax = checking in _LAX_CHECKING or "/dev/null" in known.split()
    proxy = values.get("proxycommand", "none").lower() not in ("", "none")
    jump = values.get("proxyjump", "none").lower() not in ("", "none")
    try:
        resolved_port = int(values.get("port", "22"))
    except ValueError:
        resolved_port = 22
    host = values.get("hostname", "").lower()
    key = values.get("hostkeyalias", "") or (
        host if resolved_port == 22 else f"[{host}]:{resolved_port}"
    )
    return SshConfig(
        user=values.get("user", ""),
        hostname=values.get("hostname", ""),
        port=resolved_port,
        host_key_checked=not lax,
        via_proxy=proxy or jump,
        host_key_name=key if host and _PIN_KEY.fullmatch(key) else "",
    )


class SshPodForward:
    """One ``ssh -N -L`` child, as ``PodForward``."""

    def __init__(self, proc: Any, local_port: int) -> None:
        self.proc = proc
        self.local_port = local_port

    def alive(self) -> bool:
        return self.proc.poll() is None

    def close(self) -> None:
        if self.proc.poll() is None:
            kill_popen_tree(self.proc)
        try:
            self.proc.wait(timeout=LOCAL_CALL_SECS)
        except (subprocess.TimeoutExpired, ChildProcessError):
            pass


def _drain(
    stream: Any, local_port: int, bound: threading.Event, refused: threading.Event, kept: list[str]
) -> None:
    """Read a forward's stderr to its end: set *bound* once ssh has bound the listener
    on *local_port* (its session starts after it tried that bind), *refused* when that
    bind failed, and keep the last non-debug lines for a failure."""
    wanted, failed, binding = _LISTENING % local_port, _BIND_FAILED % local_port, False
    try:
        for raw in iter(stream.readline, b""):
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            if wanted in line:
                binding = True
            elif binding and failed in line:
                refused.set()
            elif binding and _SESSION in line and not refused.is_set():
                bound.set()
            if not line.startswith("debug"):
                kept.append(line)
                del kept[:-_KEPT_LINES]
    except (OSError, ValueError):
        pass


#: The most of a run's stderr that is kept, in bytes; the rest is read and dropped.
RUN_STDERR_BYTES = 64 * 1024


def _keep(stream: Any, cap: int, kept: bytearray, ended: Optional[threading.Event] = None) -> None:
    """Read *stream* to its end, keeping its first *cap* bytes in *kept*. With *ended*, stop
    at the first byte past *cap*, and set *ended* then or at the end."""
    seen = 0
    try:
        for chunk in iter(lambda: stream.read1(65536), b""):
            kept += chunk[: max(0, cap - seen)]
            seen += len(chunk)
            if ended is not None and seen > cap:
                break
    except (OSError, ValueError):
        pass
    finally:
        if ended is not None:
            ended.set()


def _feed(stream: Any, data: bytes) -> None:
    try:
        stream.write(data)
    except (OSError, ValueError):
        pass  # the run ended first: its answer says how
    finally:
        try:
            stream.close()
        except (OSError, ValueError):
            pass


def _collect(proc: Any, data: bytes, timeout_secs: float) -> tuple[bytes, bytes, bool]:
    """``(stdout, stderr, timed_out)`` of *proc* fed *data*, each read with a bound.

    Core reads only the first :data:`~kiro_crew.cloud.host_pod_transport.OUTPUT_KEPT`
    characters of a run's output, so a run that prints more is ended there, with enough
    kept for core to see that its answer is too long to read.
    """
    from kiro_crew.cloud.host_pod_transport import OUTPUT_KEPT

    # Four bytes for each character: whatever the encoding, the kept bytes hold at least
    # OUTPUT_KEPT characters once the run printed more than that.
    cap = 4 * OUTPUT_KEPT
    out, err, ended = bytearray(), bytearray(), threading.Event()
    workers = [
        threading.Thread(target=_feed, args=(proc.stdin, data), daemon=True),
        threading.Thread(target=_keep, args=(proc.stdout, cap, out, ended), daemon=True),
        threading.Thread(target=_keep, args=(proc.stderr, RUN_STDERR_BYTES, err), daemon=True),
    ]
    for worker in workers:
        worker.start()
    deadline = time.monotonic() + timeout_secs
    try:
        if not ended.wait(timeout_secs):
            raise subprocess.TimeoutExpired(proc.args, timeout_secs)
        if len(out) >= cap:
            kill_popen_tree(proc)
        proc.wait(timeout=max(0.0, deadline - time.monotonic()))
        for worker in workers:
            worker.join(max(0.0, deadline - time.monotonic()))
        if any(worker.is_alive() for worker in workers):
            raise subprocess.TimeoutExpired(proc.args, timeout_secs)
    except subprocess.TimeoutExpired:
        kill_popen_tree(proc)
        proc.wait()
        for worker in workers:
            worker.join()
        return bytes(out), b"", True
    return bytes(out), bytes(err), False


class SshPodTransport:
    """``run`` and ``forward`` over ssh to one destination."""

    #: Prepended to every script: an attached host's job never runs ``sudo``, and its pods
    #: write nothing outside the host pods folder (``host_pod_job_env.confined``).
    SCRIPT_PREFIX = "KCHP_SUDO=no; KCHP_CONFINE=1; export KCHP_SUDO KCHP_CONFINE\n"
    #: The host job's files on an attached host: with the pods' key (``host_pod_job_key``).
    job_files = host_pod_scripts.ATTACHED_JOB_FILES
    #: Seconds a forward has to open (``host_pod_transport.open_forward``): its own connect,
    #: which a proxy may make take :data:`CONNECT_TIMEOUT_SECS`, then the sign-in. Under the
    #: host job's 90 s handout.
    forward_ready_secs = float(CONNECT_TIMEOUT_SECS + 15)

    def __init__(
        self,
        dest: str,
        number: int = 0,
        *,
        share: bool = True,
        pinned: Optional[tuple[str, ...]] = None,
    ) -> None:
        self.destination = destination(dest)
        self.port = port(number)
        self.share = share
        self.pinned = pin(*pinned) if pinned else None

    def _control(self) -> Optional[str]:
        return control_path() if self.share else None

    def run(self, script: str, *, timeout_secs: float) -> PodRunResult:
        control = self._control()
        result = self._run_once(script, timeout_secs, control)
        if result is None and control:
            # A shared connection that stopped answering: end it and go once without one.
            self.close_shared()
            result = self._run_once(script, timeout_secs, None)
        if result is None:
            raise failure(CONTROL_WEDGED)
        return result

    def _run_once(self, script: str, timeout_secs: float, control: Optional[str]) -> Any:
        proc = _spawn(
            run_argv(self.destination, self.port, control, self.pinned),
            keep_stdin=True,
            shared=bool(control),
        )
        data = (self.SCRIPT_PREFIX + script).encode("utf-8")
        out, err, timed_out = _collect(proc, data, max(1.0, timeout_secs))
        if timed_out:
            return PodRunResult(-1, out.decode("utf-8", "replace"), "", timed_out=True)
        stdout = out.decode("utf-8", "replace")
        stderr = err.decode("utf-8", "replace")
        if proc.returncode == 255 and "KCHP-RESULT " not in stdout:
            code = classify(stderr)
            if code == CONTROL_WEDGED:
                return None
            raise failure(code, stderr)
        return PodRunResult(proc.returncode, stdout, stderr)

    def forward(self, remote_port: int, *, local_port: int, ready_secs: float) -> SshPodForward:
        proc = _spawn(
            forward_argv(self.destination, self.port, local_port, remote_port, self.pinned)
        )
        forward = SshPodForward(proc, local_port)
        bound, refused, kept = threading.Event(), threading.Event(), list[str]()
        reader = threading.Thread(
            target=_drain,
            args=(proc.stderr, local_port, bound, refused, kept),
            name="kc-ssh-forward-stderr",
            daemon=True,
        )
        reader.start()
        deadline = time.monotonic() + ready_secs
        try:
            # Ready only on ssh's own word that it holds the listener: a port another
            # process bound first answers too, and with it ssh exits instead.
            while time.monotonic() < deadline:
                if bound.is_set():
                    return forward
                if refused.is_set():
                    raise PodTransportError("the forward's local port is held by another process")
                if proc.poll() is not None:
                    reader.join(timeout=LOCAL_CALL_SECS)
                    text = "\n".join(kept)
                    raise failure(classify(text), text)
                time.sleep(0.1)
            raise PodTransportError("the ssh port forward did not open in time")
        except BaseException:
            forward.close()
            raise

    def close_shared(self) -> None:
        """End the shared connection to the host, if one is up. Never raises."""
        control = control_path()
        if not control:
            return
        try:
            _local_call(exit_argv(self.destination, self.port, control, self.pinned))
        except PodTransportError:
            pass


__all__ = [
    "AUTH_FAILED",
    "CANNOT_REACH",
    "CONNECT_TIMEOUT_SECS",
    "CONTROL_PERSIST_SECS",
    "CONTROL_WEDGED",
    "HOST_KEY_CHANGED",
    "HOST_KEY_UNKNOWN",
    "PROXY_TOOL_MISSING",
    "REMOTE_COMMAND",
    "SENTENCES",
    "SSH_FAILED",
    "SSH_MISSING",
    "DestinationRefused",
    "SshConfig",
    "SshPodForward",
    "SshPodTransport",
    "classify",
    "client_version",
    "config_argv",
    "control_path",
    "destination",
    "exit_argv",
    "failure",
    "forward_argv",
    "missing_command",
    "port",
    "proxy_sentence",
    "read_config",
    "run_argv",
]
