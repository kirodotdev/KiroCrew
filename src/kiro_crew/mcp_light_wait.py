"""The wait of a relayed MCP server for its first request, in a process that holds nothing.

A server whose gateway relayed its tool list boots on the client's first request
(``mcp_entry.slim_server``). By the time the list is out it has imported what the relay
needed (the package, ``asyncio``, ``ssl``, ``hashlib``, the configuration paths), and a
process never gives that memory back: a session's servers that are never called each sat
at about 28 MB. So on Linux the server ``exec``s its own command line again once the list
is out (``mcp_listing_relay.wait_lightly``), with :data:`ENV` naming what it had done.
The same pid, pipes and command line; the package's ``__init__`` sees :data:`ENV` before
it imports anything and waits here (:func:`run_from_package`), holding only ``os``,
``sys`` and, once a frame arrives, ``json`` (about 11 MB).

Here it answers a ``ping`` and carries a notification, as
``mcp_listing_relay.wait_for_a_request`` does, and only reads a frame it is sure of: a
whole, plain frame in stdin's buffer. Anything else -- a request, a frame it cannot
read, a part of a frame -- stays unread in stdin's buffer. Then it returns: the package
import goes on, the entry the server was started with runs as it always does, and the
relay finds its attempt already made (:data:`resumed`,
``mcp_listing_relay.resume_after_light_wait``).

Standard library only, and only ``os`` and ``sys`` at import: it runs before the rest
of the package's ``__init__``.
"""

import os
import sys

#: The environment variable that carries the waiting state across the ``exec``. Read
#: and removed by :func:`run_from_package`, so no child of the server inherits it.
ENV = "KIROCREW_MCP_LIGHT_WAIT"
#: Equal to ``mcp_listing_relay.MAX_CARRIED_BEFORE_BOOT`` (``test_mcp_light_wait``).
MAX_CARRIED_BEFORE_BOOT = 64
#: The longest plain frame read here. A ping or a notification is far shorter; a
#: longer frame is left for the server.
MAX_FRAME_BYTES = 4096
_HEADER = b"Content-Length: "
_ENVELOPE_KEYS = frozenset(("jsonrpc", "id", "method", "params"))

#: ``(state, carried)`` once the wait has ended on a request, for the relay.
resumed = None


def one_frame(held, framing):
    """``(length, message)`` of the whole plain frame *held* starts with, or ``None``.

    *framing* is the one the client's first frame set (``"bare"`` or
    ``"content-length"``). ``None`` for anything ``mcp_shared_wire._read_message``
    would read in any other way: no whole frame yet, a header on a bare stream, a body
    that is not a JSON object.
    """
    if framing == "bare":
        end = held.find(b"\n", 0, MAX_FRAME_BYTES)
        if end < 0 or not held[:end].lstrip().startswith(b"{"):
            return None
        start, stop = 0, end + 1
    elif framing == "content-length":
        if not held.startswith(_HEADER):
            return None
        split = held.find(b"\r\n\r\n", 0, 64)
        digits = held[len(_HEADER) : split]
        if split < 0 or not digits.isdigit() or int(digits) > MAX_FRAME_BYTES:
            return None
        start = split + 4
        stop = start + int(digits)
        if len(held) < stop:
            return None
    else:
        return None
    import json

    try:
        message = json.loads(held[start:stop].decode("utf-8"))
    except (ValueError, RecursionError):
        return None
    return (stop, message) if isinstance(message, dict) else None


def kind(message):
    """``"ping"``, ``"notification"``, or ``None`` for a frame the server must read.

    Stricter than ``wire_envelopes.validate_jsonrpc_request``: what it is not sure of
    is left for the server, whose loop reads it as it always has.
    """
    if not _ENVELOPE_KEYS.issuperset(message) or message.get("jsonrpc") != "2.0":
        return None
    method, params = message.get("method"), message.get("params", {})
    if not isinstance(method, str) or not isinstance(params, dict):
        return None
    if "id" not in message:
        return "notification"
    req_id = message["id"]
    if method == "ping" and (isinstance(req_id, str) or type(req_id) is int):
        return "ping"
    return None


def answer_ping(req_id, framing, fd=1):
    """Write the answer ``mcp_shared_wire.respond(req_id, {})`` writes."""
    import json

    body = json.dumps({"jsonrpc": "2.0", "id": req_id, "result": {}}).encode("utf-8")
    if framing == "content-length":
        frame = b"Content-Length: %d\r\n\r\n" % len(body) + body
    else:
        frame = body + b"\n"
    view = memoryview(frame)
    while view:
        view = view[os.write(fd, view) :]


def wait(buffer, framing, fd=1):
    """Read *buffer* until the server is needed: the notifications carried, or ``None``.

    ``None`` is the end of the stream with no request (nothing to boot). A list is the
    notifications read, oldest first; the frame that ended the wait, if any, is still
    unread in *buffer*.
    """
    carried: list = []
    while len(carried) < MAX_CARRIED_BEFORE_BOOT:
        try:
            held = buffer.peek(MAX_FRAME_BYTES)  # waits when the buffer is empty
        except (OSError, ValueError):
            return carried  # the server's loop meets this stdin as it always has
        if not held:
            return None
        # shortcut: a frame cut by the end of stdin's buffer (a pipe's is 4 KB) cannot be
        # peeked whole, so a burst of notifications past it boots the server early,
        # which is safe; read past the buffer only if that ever costs a real chat.
        frame = one_frame(held, framing)
        what = kind(frame[1]) if frame else None
        if what is None:
            return carried
        buffer.read(frame[0])  # all of it is in the buffer: no read of the pipe
        if what == "ping":
            try:
                answer_ping(frame[1]["id"], framing, fd)
            except OSError:
                return carried  # a closed stdout: the server's loop meets it, as before
        else:
            carried.append(frame[1])
    return carried


def run_from_package():
    """Wait here, for the package's ``__init__``, when :data:`ENV` says to.

    Returns once the server is needed, with :data:`resumed` set; ends the process at the
    end of the stream with no request, as the server's own wait would; returns at once,
    changing nothing, when :data:`ENV` is unset or unreadable.
    """
    global resumed
    raw = os.environ.pop(ENV, None)
    if not raw:
        return
    import json

    try:
        state = json.loads(raw)
        framing = state["framing"]
        # Only the process that set it: a value inherited or set by hand waits for nothing.
        if state["pid"] != os.getpid():
            return
    except (ValueError, TypeError, KeyError):
        return
    carried = wait(sys.stdin.buffer, framing)
    if carried is None:
        raise SystemExit(0)  # the client left before asking for anything
    resumed = (state, carried)
