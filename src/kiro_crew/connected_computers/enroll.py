"""Local machine: enroll with a remote gateway over the SSH the user already set up.

Enrollment runs ``kirocrew connected-computer enroll --stdin`` on the remote
gateway's host through the Remote Crew instance's own SSH target, so the SSH
login -- the same one the Remote Crew tunnel rides -- is what proves the owner.
The request goes on the remote command's stdin and the credential comes back on
its stdout: neither is ever in an argv, a log line or an error message. The
subcommand is a fixed literal; nothing the user typed is spliced into the remote
command line (the label and ids travel as JSON on stdin).

The remote gateway's dashboard bearer and the internal secret are never asked
for, sent or used: the result is a connector credential only
(:mod:`.connector_token`).
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from typing import Any, Final

from kiro_crew.connected_computers.enrollment_generation import enrollment_generation
from kiro_crew.connected_computers.protocol import valid_refusal_code

ENROLL_SUBCOMMAND: Final[str] = "connected-computer enroll --stdin"
FORGET_SUBCOMMAND: Final[str] = "connected-computer forget --stdin"
#: Largest remote stdout read for an answer.
_MAX_ANSWER_BYTES: Final[int] = 64 * 1024
#: Per-pipe head/tail retention for ssh stdout and stderr (first and last 256 KiB).
_PIPE_CAP_BYTES: Final[int] = 256 * 1024
_PIPE_CHUNK_BYTES: Final[int] = 64 * 1024

#: ssh's own exit status when it could not connect or authenticate.
_SSH_CONNECT_FAILED: Final[int] = 255


async def _communicate_capped(
    proc: asyncio.subprocess.Process,
    request: bytes,
    *,
    cap: int = _PIPE_CAP_BYTES,
) -> tuple[bytes, bytes]:
    """Send *request* on stdin and drain stdout/stderr concurrently, bounded.

    Keeps at most the first *cap* and last *cap* bytes of each pipe so a remote
    (or banner / ProxyCommand) printing without end cannot grow memory without
    bound while still preserving the trailing JSON answer line for :func:`_answer`.
    """

    async def drain(stream: asyncio.StreamReader | None) -> bytes:
        if stream is None:
            return b""
        head = bytearray()
        tail = bytearray()
        while chunk := await stream.read(_PIPE_CHUNK_BYTES):
            if len(head) < cap:
                room = cap - len(head)
                head += chunk[:room]
                overflow = chunk[room:]
            else:
                overflow = chunk
            if overflow:
                tail += overflow
                if len(tail) > cap:
                    del tail[:-cap]
        return bytes(head) + bytes(tail)

    async def feed() -> None:
        stdin = proc.stdin
        if stdin is None:
            return
        try:
            if request:
                stdin.write(request)
                await stdin.drain()
        except (BrokenPipeError, ConnectionResetError):
            pass  # the remote stopped reading; still drain its output and exit code
        finally:
            stdin.close()

    tasks = [
        asyncio.ensure_future(drain(proc.stdout)),
        asyncio.ensure_future(drain(proc.stderr)),
        asyncio.ensure_future(feed()),
    ]
    try:
        out, err, _ = await asyncio.gather(*tasks)
    except BaseException:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        raise
    await proc.wait()
    return out, err


class EnrollmentFailed(RuntimeError):
    """The remote gateway did not enroll this computer; the message is safe to show.

    ``code`` is the remote's refusal code when it gave one (``revoked``,
    ``removed``, ``superseded``, ...), else "".
    """

    def __init__(self, message: str, code: str = "") -> None:
        super().__init__(message)
        self.code = code

    @property
    def terminal(self) -> bool:
        """The remote, over the owner's SSH, said this computer's access was ended."""
        from kiro_crew.connected_computers.protocol import TERMINAL_REFUSALS

        return self.code in TERMINAL_REFUSALS


class EnrollmentUnavailable(EnrollmentFailed):
    """The remote gateway was not reached or gave no answer: try again later.

    Unlike its base class this is not the remote's refusal: ssh could not start
    or connect (exit 255), or no answer line came back.
    """


@dataclass(frozen=True)
class Enrolled:
    device_id: str
    gateway_id: str
    gateway_label: str
    credential: str
    expires: float
    #: Lets the connector check the gateway before it sends ``credential`` (R6).
    peer_key: str = ""
    #: Remote record generation issued for this enrollment; zero cannot authorize a forget.
    cgen: int = 0


def _answer(stdout: bytes) -> dict[str, Any]:
    """The last JSON object line of the remote stdout (banners may come first)."""
    for line in reversed(stdout[-_MAX_ANSWER_BYTES:].decode("utf-8", "replace").splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                value = json.loads(line)
            except ValueError:
                continue
            if isinstance(value, dict):
                return value
    raise EnrollmentUnavailable("the remote gateway gave no answer; is Kiro Crew up to date there?")


async def run_remote(
    instance: Any, subcommand: str, payload: dict[str, Any], *, timeout: float
) -> dict:
    """Run a fixed ``kirocrew`` subcommand on ``instance``'s host with JSON on stdin."""
    from kiro_crew.instances.token_mint import (
        _build_ssh_argv,
        build_remote_command,
        spawn_one_shot_ssh,
        ssh_spawn_argv_env,
    )
    from kiro_crew.platform_compat import kill_and_reap

    if subcommand not in (ENROLL_SUBCOMMAND, FORGET_SUBCOMMAND):
        raise ValueError("unknown remote subcommand")
    ssh_host = getattr(instance, "ssh_host", "")
    if not ssh_host:
        raise EnrollmentFailed("this Remote Crew connection has no SSH host")
    remote_command = build_remote_command(
        getattr(instance, "remote_bin", ""),
        subcommand,
        marker_port=getattr(instance, "remote_port", None) or None,
    )
    # The shared builder passes ``-n`` (no stdin); this call writes its request there.
    argv = [a for a in _build_ssh_argv(ssh_host, remote_command) if a != "-n"]
    argv, env = await asyncio.to_thread(ssh_spawn_argv_env, argv)
    try:
        # Under the shared ssh group leader, in a session of its own: a host's
        # ProxyCommand and whatever it starts end with this call, on exit,
        # timeout or cancel, instead of piling up under init on every retry.
        proc = await spawn_one_shot_ssh(argv, env, stdin=asyncio.subprocess.PIPE, keep_stdin=True)
    except OSError as exc:
        raise EnrollmentUnavailable(f"could not start ssh: {type(exc).__name__}") from exc
    request = json.dumps(payload).encode("utf-8") + b"\n"
    try:
        out, _err = await asyncio.wait_for(_communicate_capped(proc, request), timeout)
    except asyncio.TimeoutError as exc:
        await kill_and_reap(proc)
        raise EnrollmentUnavailable("the remote gateway did not answer in time") from exc
    except asyncio.CancelledError:
        await kill_and_reap(proc)
        raise
    if proc.returncode == _SSH_CONNECT_FAILED:
        raise EnrollmentUnavailable("could not reach the remote gateway over SSH")
    answer = _answer(out)
    if proc.returncode != 0 or answer.get("ok") is not True:
        reason = str(answer.get("error") or "the remote gateway refused")[:300]
        code = answer.get("code")
        valid = valid_refusal_code(code)
        raise EnrollmentFailed(reason, str(code) if valid else "")
    return answer


async def enroll(instance: Any, *, base: str, fingerprint: str, label: str) -> Enrolled:
    """Enroll this computer after a native consent; :func:`renew` only extends."""
    return await _enroll(
        instance, {"base": base, "fingerprint": fingerprint, "label": label, "renew": False}
    )


async def renew(
    instance: Any, *, base: str, fingerprint: str, label: str, credential: str
) -> Enrolled:
    """Extend an active enrollment by presenting the credential it replaces.

    The remote verifies that credential in full except its expiry, so it renews
    before or after it ran out, while a credential from before a Disconnect, a
    Remove or a re-enrollment never renews (``connected-computer enroll --stdin``).
    """
    if not credential:
        raise EnrollmentFailed("this computer has no credential to renew; share it again")
    return await _enroll(
        instance,
        {
            "base": base,
            "fingerprint": fingerprint,
            "label": label,
            "renew": True,
            "credential": credential,
        },
    )


async def _enroll(instance: Any, request: dict[str, Any]) -> Enrolled:
    answer = await run_remote(instance, ENROLL_SUBCOMMAND, request, timeout=90.0)
    from kiro_crew.connected_computers.protocol import valid_nonce

    try:
        enrolled = Enrolled(
            device_id=str(answer["device_id"]),
            gateway_id=str(answer["gateway_id"]),
            gateway_label=str(answer.get("gateway_label") or ""),
            credential=str(answer["credential"]),
            expires=float(answer["expires"]),
            peer_key=str(answer["peer_key"]),
            cgen=enrollment_generation(answer.get("cgen")),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise EnrollmentFailed("the remote gateway's answer was incomplete") from exc
    if not valid_nonce(enrolled.peer_key):
        # Without it the connector could not tell the gateway from a squatter.
        raise EnrollmentFailed("the remote gateway's answer was incomplete")
    return enrolled


async def forget(
    instance: Any, *, device_id: str, fingerprint: str, cgen: int, gateway_id: str = ""
) -> None:
    """Retire only the enrollment named by this queued or rollback request.

    ``gateway_id`` names the gateway that made it: another gateway answering at
    the same address refuses the request instead of ending its own enrollment.
    """
    payload: dict[str, Any] = {
        "device_id": device_id,
        "fingerprint": fingerprint,
        "cgen": enrollment_generation(cgen),
    }
    if gateway_id:
        payload["gateway_id"] = gateway_id
    await run_remote(instance, FORGET_SUBCOMMAND, payload, timeout=60.0)
