"""The session channel: clients reach the agent a runner hosts for a lease.

A chat placed on a Kiro Crew Server runner pool runs its agent on the runner,
so it keeps going while the person's computer is asleep or offline. The runner's
**session host** (``kirocrew_server.sandboxes.session_host``) runs one harness per
session over ACP in the lease's folder and proxies that ACP to whichever clients
are attached. Clients come and go; the harness does not.

Two WebSockets, spliced by the server (``kirocrew_server.pools.session_channel``):

* the runner's **host leg**, :data:`HOST_PATH`, runner token as bearer, opened
  when the runner starts a ``workspace`` lease and redialled while it holds it;
* each client's **client leg**, :data:`CLIENT_PATH`, the lease owner's member
  token as bearer. Several may be open at once.

Every frame is one JSON text message. The server stamps each client frame with
``"client"`` (an id it minted for that socket) and ``"member"`` (the signed-in
member's id) before passing it to the host, and hands each host frame to every
client, or to the one named in ``"to"``.

A lease holds several **sessions** (a chat and its subagents; a shared folder's
many conversations). Every ``acp`` frame names one in ``"session"``, a key the
client chooses (at most :data:`MAX_SESSION_KEY_CHARS` of ``[A-Za-z0-9._-]``); the
host runs one harness process per session, so two sessions of one lease may run
different harnesses.

Client to host:

* ``{"type": "hello", "since": <seq>}``: the first frame. ``since`` replays the
  numbered frames after it that are the client's to read.
* ``{"type": "acp", "session": <key>, "harness": "<backend id>", "msg": <JSON-RPC>}``.
  ``harness`` is read when the session's harness is not running yet. A
  ``session/new`` may carry ``"join": true`` (:data:`FIELD_JOIN`): when the
  session already holds a conversation, the host answers with its id instead of
  starting another, so a shared folder's members all talk in one conversation. A
  ``session/prompt`` request also carries ``"mode"``: the sender's approval mode
  for that turn, which answers a harness's permission ask while no client of the
  sender is attached.

A shared folder's client also names itself in ``"name"`` (:data:`FIELD_NAME`) on its
``hello`` and ``acp`` frames, the same on every connection it makes. The host gives a
turn's frames to the chat that sent its prompt, wherever that is connected now, and
not to the others in the conversation (``kirocrew_server.sandboxes.session_readers``).
A client that gives no name reads what any client of its member asked for.

The server adds ``"env"`` (:data:`FIELD_ENV`) to the ``acp`` frames that start
harness work (:data:`ENV_METHODS`: ``initialize``, which may start the harness,
``session/new``, ``session/load``, ``session/resume``, ``session/prompt``) and to no other: the sender's
harness sign-in, as that harness's environment. For a harness that
can work so (``kirocrew_server.sign_in_relay``) the credential itself stays on the
server: each value is a key that only names it, ``"relayed": true``
(:data:`FIELD_RELAYED`) says so, and the harness's model requests travel to the server
(:data:`MODEL_PATH`) to be signed in there. The host starts a session's harness with it and restarts the
harness (``session/load``) before a prompt whose ``env`` differs from the one it
runs on, so each turn runs on its sender's sign-in. The host keeps it in memory
only. A client never sends ``env``; the server drops one it finds.

The same frames carry ``"secrets"`` (:data:`FIELD_SECRETS`): the secrets the sender
keeps on the server for their chats, each ``{"id", "kind", "fields"}``
(``kirocrew_server.secret_kinds``). The host puts them in place before it starts the
harness and takes back what an earlier frame had that this one has not. The list
is empty on a lease someone else can run agents on too, and a client's own
``secrets`` is dropped as its ``env`` is.

Host to client:

* ``{"type": "acp", "session": <key>, "msg": ..., "seq": <n>}``: a harness
  notification or request, numbered and kept in the lease folder's history. What
  the agent says in a turn of a shared folder's chat goes ``"to"`` the chat that
  asked; what it says of itself (its commands, mode, settings) to all. Or
  (with ``"to"`` and no ``seq``) the answer to that client's own request. A
  harness request (a permission ask) goes ``"to"`` the client whose prompt is
  running, else to every client of its sender, else the turn's ``mode`` answers.
* ``{"type": "state", "sessions": {<key>: {"harness", "running"}}, "clients": <n>,
  "crew_running": <bool>}``: ``crew_running`` (:data:`FIELD_CREW_RUNNING`) once the
  chat's own Kiro Crew (below) serves on the runner, and ``"crew_busy": true``
  (:data:`FIELD_CREW_BUSY`) while a session or a loop started there is at work. Sent
  on every change, and again every half minute while a turn or that work goes on, which
  is what keeps the lease from counting as idle.
* ``{"type": "error", "code": ..., "message": ...}``.

**Tool servers** (``mcp`` frames, :data:`TYPE_MCP`). The agent's MCP servers
(Kiro Crew's own: sessions, subagents, the board, memory, artifacts; and the
person's connectors) are programs on the person's computer, so they run there,
under the chat's own sandbox, and their stdio is carried over the channel. A
client's ``session/new`` and ``session/load`` name each such server as a
placeholder entry (:data:`TUNNEL_COMMAND`, its one argument the server's id);
the host swaps each for a bridge the harness starts on the runner, and the
bridge's lines travel as ``mcp`` frames:

* host to client: ``{"type": "mcp", "session", "channel", "op": "open",
  "server": <id>, "name": <name>}``, then ``"op": "data", "line": <JSON-RPC
  text>``, and ``"op": "close"``. A channel opens on the client whose turn is
  running (else the sender's other clients, else the client that last spoke
  for the session), so a tool call acts as the person whose turn it is.
* client to host: ``"op": "data"`` and ``"op": "close"`` for a channel the host
  opened to that client; any other channel's frame is dropped.

A chat may ask for **its own Kiro Crew on the runner** (:data:`FIELD_CREW` on its
``initialize``, ``session/new``, ``session/load`` and ``session/prompt`` frames:
the chat's title, its approval mode, how long its YOLO still has, its governance files; a
Kiro or DeepSeek chat's prompt adds its agent's own rules, :data:`CREW_RULES`). The host then runs
one small gateway in the lease (:mod:`.lease_gateway`) and gives the harness that
gateway's own tool servers in place of the ``kirocrew-*`` placeholders, so they
work with no client attached. A chat whose board and sessions are on the person's
computer says ``"tools": "computer"`` (:data:`FIELD_TOOLS`) on its start frames
instead, and the host gives its harness that computer's tools, opening the
conversation again when it held others. The person's connectors stay on their computer, and
one more server, :data:`CLIENT_TOOLS_SERVER`, calls a tool there on request.

``crew`` frames (:data:`TYPE_CREW`) reach that gateway from a client:

* client to host: ``{"type": "crew", "channel", "op": "open"}`` opens one byte
  stream to the gateway's port, ``"op": "data", "data": <base64>`` carries bytes,
  ``"op": "close"`` ends it, and ``"op": "token"`` asks for a sign-in to it.
  ``"op": "about"`` (:data:`CREW_ABOUT`) with an ``id``, a ``session`` and its ``crew`` says
  what the chat is now with no prompt, so turning Trust or YOLO on or off counts at once.
* host to client: ``data`` and ``close`` for a channel that client opened, and
  ``"op": "token"`` with ``token``, or ``error`` when the gateway is not up. ``"op":
  "about"`` with the same ``id`` once what it said holds.

The server passes ``crew`` frames on a chat's own lease, not a shared folder's, and says so with
``"crew": true`` on every ``state`` frame it forwards.

Server to host: ``{"type": "left", "client": <id>}`` (:data:`TYPE_LEFT`) when a
client leg closes, so the host stops routing to it and fails the tool calls
it held.

Server to client, before any host frame: ``{"type": "error", "code":
`` :data:`CODE_HOST_ABSENT` ``}`` when the runner's host leg is not connected.

Server to client, when the member may not open the lease (a shared folder
or chat they were removed from): ``{"type": "error", "code":
`` :data:`CODE_NOT_SHARED` ``}``, sent when the share ends and again for each
frame they send after. The leg stays open and carries no host frame until they
may open the lease again.
"""

from __future__ import annotations

from typing import Final

HOST_PATH: Final[str] = "/runner/v1/leases/{lease_id}/host"
CLIENT_PATH: Final[str] = "/api/v1/leases/{lease_id}/session"
#: Where a runner's session host sends a harness's model requests, for the server to
#: sign in and pass to the harness's provider: ``.../model/<mount>/<path>``
#: (``kirocrew_server.sign_in_relay``).
MODEL_PATH: Final[str] = "/runner/v1/leases/{lease_id}/model/"
#: The headers such a request carries besides the harness's own: the runner's token,
#: and the key the server sent in ``env``.
MODEL_RUNNER_HEADER: Final[str] = "X-KiroCrew-Runner"
MODEL_GRANT_HEADER: Final[str] = "X-KiroCrew-Sign-In"
#: On the host leg's request: this host can run a harness whose sign-in stays on the
#: server. One that does not say so gets none, and its harness is refused.
RELAYS_HEADER: Final[str] = "X-KiroCrew-Relays-Sign-Ins"

TYPE_HELLO: Final[str] = "hello"
TYPE_ACP: Final[str] = "acp"
TYPE_STATE: Final[str] = "state"
TYPE_ERROR: Final[str] = "error"
TYPE_MCP: Final[str] = "mcp"
TYPE_LEFT: Final[str] = "left"
TYPE_CREW: Final[str] = "crew"

#: ``mcp`` frame operations.
MCP_OPEN: Final[str] = "open"
MCP_DATA: Final[str] = "data"
MCP_CLOSE: Final[str] = "close"
#: ``crew`` frame operations: the three above, and asking for a sign-in.
CREW_OPEN: Final[str] = MCP_OPEN
CREW_DATA: Final[str] = MCP_DATA
CREW_CLOSE: Final[str] = MCP_CLOSE
CREW_TOKEN: Final[str] = "token"
CREW_ABOUT: Final[str] = "about"
#: The tool server that calls a tool on the client's computer, for a chat whose
#: own Kiro Crew runs on the runner.
CLIENT_TOOLS_SERVER: Final[str] = "computer-tools"
#: The server a bridge names to carry a whole ACP client instead of a tool server:
#: the lease's own gateway, attaching to a conversation the host holds.
ATTACH_SERVER: Final[str] = "@agent"
#: The ``command`` of a client's placeholder ``mcpServers`` entry: a server the
#: client runs on its own computer, which the host replaces with a bridge to it.
TUNNEL_COMMAND: Final[str] = "kirocrew-session-mcp"
#: The JSON-RPC method the gateway's pipe client and its relay carry ``mcp``
#: frames under, on the loopback pipe between them (never on the channel).
PIPE_MCP_METHOD: Final[str] = "_kirocrew/mcp"

#: The field the server adds to an ``acp`` frame: the sender's harness environment.
FIELD_ENV: Final[str] = "env"
#: True beside an ``env`` whose sign-in stays on the server: each value is then a key
#: that names it (:data:`MODEL_GRANT_HEADER`), and no credential.
FIELD_RELAYED: Final[str] = "relayed"
#: The field the server adds beside ``env``: the secrets the sender's chat starts with.
FIELD_SECRETS: Final[str] = "secrets"
#: A ``session/new`` field: join the session's conversation when it already has one.
FIELD_JOIN: Final[str] = "join"
#: The name a shared folder's client gives itself on every connection it makes.
FIELD_NAME: Final[str] = "name"
MAX_NAME_CHARS: Final[int] = 64
#: What a chat that wants its own Kiro Crew on the runner says about itself.
FIELD_CREW: Final[str] = "crew"
#: Inside it, on a prompt of a Kiro or DeepSeek chat: what its agent may do beyond what the
#: harness itself enforces, ``{"agent", "agents"}`` (:mod:`kiro_crew.dashboard.runner_chat_rules`).
#: ``None`` when the runner could not decide an ask as the computer would.
CREW_RULES: Final[str] = "rules"
#: Inside it: the seconds the chat's YOLO still has, from now, :data:`YOLO_NO_END` for one
#: without an end, 0 for none. Its ``mode`` is what the chat holds beneath it.
CREW_YOLO: Final[str] = "yolo"
YOLO_NO_END: Final[int] = -1
#: The field the server adds beside ``env``: true when a session can start on a copy of the
#: lease's sandbox (``fork_from``), which only a cloud sandbox offers.
FIELD_COPIES: Final[str] = "copies"
#: What a chat whose Kiro Crew tools stay on its computer says on its start frames.
FIELD_TOOLS: Final[str] = "tools"
TOOLS_COMPUTER: Final[str] = "computer"
#: The ``state`` field that says that Kiro Crew serves.
FIELD_CREW_RUNNING: Final[str] = "crew_running"
#: The ``state`` field that says it has work of its own going.
FIELD_CREW_BUSY: Final[str] = "crew_busy"
#: The ACP methods whose frames the server adds the sender's ``env`` to.
ENV_METHODS: Final[tuple[str, ...]] = (
    "initialize",
    "session/new",
    "session/load",
    "session/resume",
    "session/prompt",
)
#: The longest session key a frame may name.
MAX_SESSION_KEY_CHARS: Final[int] = 128

#: Approval modes a prompt may carry; anything else is ``ask``.
MODE_ASK: Final[str] = "ask"
MODE_TRUST: Final[str] = "trust"
MODES: Final[tuple[str, ...]] = (MODE_ASK, MODE_TRUST)

#: The largest frame either leg carries.
MAX_FRAME_BYTES: Final[int] = 4 << 20
#: What the server may add to a client's frame (its stamps, ``env`` and ``secrets``)
#: on its way to the host.
MAX_ADDED_BYTES: Final[int] = 2 << 20
#: Where in a lease's folder a chat's ``runner_run`` leaves the files it sends and finds
#: the ones that came back (:mod:`.lease_borrow`, :mod:`.chat_files`).
BORROW_DIR: Final[str] = ".kirocrew-host/borrow"
#: The largest archive a chat on a runner sends: a little under what a lease transfer
#: carries (``pool_client.MAX_ARCHIVE_BYTES``), since it travels inside another.
MAX_BORROW_BYTES: Final[int] = 39 << 20
#: The ``runner_run`` argument that names those files: ``{"id": <32 hex>, "sent": bool}``.
CHAT_FILES: Final[str] = "chat_files"
#: True in the answer once what came back is in the chat's lease.
CHAT_FILES_BACK: Final[str] = "chat_files_back"
#: How many clients one lease may have attached at once.
MAX_CLIENTS_PER_LEASE: Final[int] = 16

CODE_HOST_ABSENT: Final[str] = "host_not_connected"
CODE_BAD_FRAME: Final[str] = "invalid_frame"
CODE_HARNESS: Final[str] = "harness_unavailable"
CODE_TOO_MANY: Final[str] = "too_many_clients"
CODE_NOT_RUNNING: Final[str] = "lease_not_running"
CODE_NOT_SHARED: Final[str] = "not_shared"
#: What the person reads for :data:`CODE_NOT_SHARED`.
NOT_SHARED_MESSAGE: Final[str] = "This chat is no longer shared with you."


def borrow_sent(files_id: str) -> str:
    """The archive a call sends, relative to the lease's folder."""
    return f"{BORROW_DIR}/{files_id}.sent.tgz"


def borrow_back(files_id: str) -> str:
    """The archive a call gets back, relative to the lease's folder."""
    return f"{BORROW_DIR}/{files_id}.back.tgz"


__all__ = [
    "ATTACH_SERVER",
    "BORROW_DIR",
    "CHAT_FILES",
    "CHAT_FILES_BACK",
    "CLIENT_TOOLS_SERVER",
    "CREW_ABOUT",
    "CREW_CLOSE",
    "CREW_DATA",
    "CREW_OPEN",
    "CREW_RULES",
    "CREW_TOKEN",
    "CREW_YOLO",
    "CLIENT_PATH",
    "CODE_BAD_FRAME",
    "CODE_HARNESS",
    "CODE_HOST_ABSENT",
    "CODE_NOT_RUNNING",
    "CODE_NOT_SHARED",
    "CODE_TOO_MANY",
    "HOST_PATH",
    "MAX_CLIENTS_PER_LEASE",
    "ENV_METHODS",
    "FIELD_COPIES",
    "FIELD_CREW",
    "FIELD_CREW_BUSY",
    "FIELD_CREW_RUNNING",
    "FIELD_ENV",
    "FIELD_JOIN",
    "FIELD_NAME",
    "FIELD_RELAYED",
    "FIELD_SECRETS",
    "FIELD_TOOLS",
    "MAX_ADDED_BYTES",
    "MAX_BORROW_BYTES",
    "MAX_FRAME_BYTES",
    "MAX_NAME_CHARS",
    "MAX_SESSION_KEY_CHARS",
    "MODEL_GRANT_HEADER",
    "MODEL_PATH",
    "MODEL_RUNNER_HEADER",
    "RELAYS_HEADER",
    "MODES",
    "MODE_ASK",
    "MODE_TRUST",
    "MCP_CLOSE",
    "MCP_DATA",
    "MCP_OPEN",
    "NOT_SHARED_MESSAGE",
    "PIPE_MCP_METHOD",
    "TOOLS_COMPUTER",
    "TUNNEL_COMMAND",
    "TYPE_ACP",
    "TYPE_CREW",
    "TYPE_ERROR",
    "TYPE_HELLO",
    "TYPE_LEFT",
    "TYPE_MCP",
    "TYPE_STATE",
    "borrow_back",
    "borrow_sent",
    "YOLO_NO_END",
]
