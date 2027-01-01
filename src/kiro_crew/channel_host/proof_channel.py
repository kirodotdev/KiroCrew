"""The private channel one start of a channel server hands its secret over.

Anonymous and made per start: never a path, a port or the environment, so no other
process can open it by a name. The server writes its secret to its end
(``kirocrew_channel_kit.owner.host_secret``); only this process holds the other.

* Linux and macOS: a socket pair. A sandboxed chat on Linux can open another process's
  pipes and files through ``/proc``, but not its sockets.
* Windows: a pipe, since a socket pair there is a loopback connection. It allows one
  client, which is connected before the server starts, and besides the standard handles
  the server inherits only its end (``handle_list``).

What a proof made this way covers on each system is in
``docs/system-specs/modules/channel-host.md``.
"""

from __future__ import annotations

import asyncio
import os
import socket
import subprocess
import sys
from dataclasses import dataclass, field
from typing import Any

from kiro_crew.channel_host.shim import SECRET_BYTES

#: The server's environment name for its end: a descriptor, on Windows a handle.
PROOF_FD_ENV = "CHANNEL_PROOF_FD"
#: The systems whose servers can take part; any other gets no channel, so no secret.
SYSTEMS = frozenset({"linux", "darwin", "win32"})


@dataclass
class ProofChannel:
    #: This process's end: a socket, on Windows an ``asyncio`` ``PipeHandle``.
    mine: Any
    #: The server's end, closed here once the server holds its own copy.
    theirs: Any
    #: What :data:`PROOF_FD_ENV` says to the server.
    name: str
    #: The spawn arguments under which the server inherits its end, and nothing more.
    spawn_args: dict[str, Any] = field(default_factory=dict)

    def close_theirs(self) -> None:
        self.theirs.close()

    def close(self) -> None:
        self.mine.close()

    async def read_secret(self) -> bytes:
        """What the server wrote, up to one byte more than a secret.

        On Linux and macOS read to the end of the stream, so a server that kept its end
        open, which it could hand to what it starts, never gets an answer here. Windows
        has no such end to wait for: a virtual environment's ``python.exe`` starts the
        real one and keeps a copy of the handle for as long as that runs. There the read
        ends with the first ``SECRET_BYTES`` bytes.
        """
        loop = asyncio.get_running_loop()
        got = b""
        if sys.platform == "win32":  # pragma: no cover - exercised on Windows CI
            reader = asyncio.StreamReader()
            transport, _ = await loop.connect_read_pipe(
                lambda: asyncio.StreamReaderProtocol(reader), self.mine
            )
            try:
                while len(got) < SECRET_BYTES:
                    chunk = await reader.read(SECRET_BYTES + 1 - len(got))
                    if not chunk:
                        break
                    got += chunk
                return got
            finally:
                transport.close()
        self.mine.setblocking(False)
        while len(got) <= SECRET_BYTES:
            chunk = await loop.sock_recv(self.mine, SECRET_BYTES + 1 - len(got))
            if not chunk:
                break
            got += chunk
        return got


def proves_live() -> bool:
    """Whether this host can ask a channel server to prove a message live."""
    return sys.platform in SYSTEMS


def open_channel() -> ProofChannel | None:
    """A new channel, or None on a system the proof was not written for."""
    if not proves_live():
        return None
    if sys.platform == "win32":  # pragma: no cover - exercised on Windows CI
        from asyncio import windows_utils

        # The host reads its end on the proactor loop; the server writes its own with a
        # plain blocking call.
        ends = windows_utils.pipe(overlapped=(True, False))
        mine, theirs = (windows_utils.PipeHandle(h) for h in ends)
        try:
            os.set_handle_inheritable(theirs.handle, True)
        except BaseException:
            mine.close()
            theirs.close()
            raise
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.lpAttributeList = {"handle_list": [theirs.handle]}
        return ProofChannel(mine, theirs, str(theirs.handle), {"startupinfo": startupinfo})
    ours, server = socket.socketpair()
    return ProofChannel(ours, server, str(server.fileno()), {"pass_fds": (server.fileno(),)})
