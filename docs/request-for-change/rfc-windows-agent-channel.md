---
title: A Windows agent channel so masked harnesses reach Kiro Crew's gateway tools
summary: "Phase 0 only, which ships nothing to users: a Windows test helper (`test/windows_integrity_child.py`, `test/windows_integrity_probe.py`), the tests in `test/test_windows_integrity_child.py`, and host measurements in its section 11. Phases 1 to 3 are not built. Answers causes 2 and 3 of [#54245](https://github.com/kirodotdev/KiroCrew/issues/54245) and open question 2 of [rfc-windows-harness-mask.md](rfc-windows-harness-mask.md). Acceptance requested from a maintainer. Verified at `32a3fba805`: `start_agent_site` returns `None` on Windows, so `with_ipc_pickups` issues no pickup to a masked harness's Kiro Crew servers, and `_owner_only_sddl` gives gatewayd's pipe no mandatory label, so a Low-integrity stub cannot open it for writing."
status: draft
author: neilieva
created: 2026-12-20
last-audited: 2026-12-23
audited-at: b9a4850f95
doc-pr: 56244
implementation-prs: []
tracking-issues: [54245]
supersedes: []
superseded-by: []
---

# RFC: A Windows agent channel so masked harnesses reach Kiro Crew's gateway tools

- Status: draft (no acceptance recorded). Phase 0 is built: a Windows test helper,
  tests that pin today's behaviour, and the measurements in section 11. It ships
  nothing to users. Phases 1 to 3 are not built. Claims about main were checked at
  `32a3fba805`. The phase 0 results, and the citations added with them, were
  checked on `b9a4850f95` with this document's phase 0 tests added. Citations name
  a file and a symbol in it. Paths are under `src/kiro_crew/` unless they start with `docs/`
  or `test/`. Anything marked **unverified** was not measured on a Windows host for
  this document. Section 11 lists what phase 0 measured.
- Author: neilieva
- Answers causes 2 and 3 of [#54245](https://github.com/kirodotdev/KiroCrew/issues/54245).
  Cause 1 (the unbounded temp-name retry) was fixed by
  [#55394](https://github.com/kirodotdev/KiroCrew/pull/55394), merged 2026-12-18.
  This is the design that open question 2 of
  [rfc-windows-harness-mask.md](rfc-windows-harness-mask.md) asks for. It builds on
  [rfc-sandbox-ipc-capability.md](rfc-sandbox-ipc-capability.md).

## 1. Summary

On native Windows, a harness that runs under the integrity mask (Codex, OpenCode,
GitHub Copilot CLI) lists Kiro Crew's own MCP tools, and every call that needs the
gateway is refused. Computer Use is one of them. Two channels are missing:

- A Kiro Crew server the harness starts **directly** has no credential. On Linux and
  macOS it redeems a one-time pickup on the agent socket. On Windows the agent socket
  is never bound, so no pickup is issued (cause 2).
- A broker stub the harness starts for an **attested control-plane** server cannot
  open gatewayd's pipe for writing. The pipe's security descriptor carries no
  integrity label, so Windows refuses a Low-integrity process's write open (cause 3).
  A read-only open still succeeds (section 11).

This document proposes three pieces:

- The **agent pipe**, a named pipe served by the dashboard that a Low process can
  open. It carries the agent socket's existing pickup and capability protocol.
- The **confined gateway pipe**, served by gatewayd beside the existing owner-only
  pipe. It accepts only stub traffic, treats every connection as confined, and serves
  only the attested control plane.
- **Process hardening**: the masked harness, every Kiro Crew server it starts
  directly with a pickup, and every broker stub below Medium get a process security
  descriptor that other processes of the user cannot read, write, inject into or
  create children under. Without it, any Low process of the user could
  lift a pickup or a session token out of a masked session (section 8).

The existing owner-only pipe and the dashboard's TCP path do not change. Both new
pipes check the caller's process, owner SID, integrity level and token type. The
agent pipe also checks the caller's start time against its capability, and the
confined pipe honours a token only for a caller its peer walk places under that
token's runtime. Each client checks the server's pid and level before it writes a
byte.

## 2. Motivation

### 2.1 What main does

| Step | Where |
|---|---|
| An enforced harness's Kiro Crew servers get a pickup only when the gateway serves an agent socket | `with_ipc_pickups` returns the array unchanged when `agent_socket_bound()` is false (`acp/ipc_pickup.py`) |
| Only the servers in `PICKUP_SERVERS` that launch directly, and Connection bridges, get one | `PICKUP_SERVERS` and the loop in `with_ipc_pickups` (`acp/ipc_pickup.py`) |
| The agent socket is never bound on Windows | `start_agent_site` returns `None` when `platform_compat.IS_WINDOWS` (`dashboard/agent_ipc.py`) |
| The call site runs on every platform. Only the dashboard's own unix site skips Windows | `_start_unix_site` calls `start_agent_site` unconditionally (`dashboard/server_runtime/listener.py`). The Windows skip is in `_start_dashboard_unix_site` in the same file. Both gateway entry points call `_start_unix_site`: `start_dashboard` (`dashboard/server.py`) and `start_api_server` (`dashboard/server_runtime/api_entrypoint.py`) |
| A request is placed on the agent socket by the kernel-reported listening name of an `AF_UNIX` connection | `request_on_agent_socket` reads `sockname` (`dashboard/agent_ipc.py`) |
| The agent gate reads the peer from the transport's `socket` extra | `agent_socket_gate` (`dashboard/agent_ipc.py`). A pipe transport would need its `pipe` extra instead |
| The client redeems and sends over `unix_socket_urlopen` only | `_open` (`agent_ipc_client.py`), `_api_urlopen` (`mcp_core_parts/gateway.py`) |
| The client checks the listener's kernel peer pid against the gateway pid on its element | `_peer_check` and `take_pickup` (`agent_ipc_client.py`) |
| A broker-stub element never gets a pickup | `_launches_server_directly` (`acp/ipc_pickup.py`) |
| A confined session's stub keeps an attested control-plane server on gatewayd and runs every other server per chat | the `PER_CHAT_ENV` branch of `_amain` and `_attested_control_plane` (`mcp_gateway/stub.py`) |
| An attested stub whose handshake fails falls back to a per-chat exec | the `FallbackRequestedError` handler in `_amain` (`mcp_gateway/stub.py`) |
| gatewayd serves a confined connection only the attested control plane | `_barred` (`mcp_gateway/daemon/connection.py`), `_caller_confined` (`mcp_gateway/daemon/identity.py`) |
| A confined session's token is marked confined before its stubs start | `send_agent_binding` is "sent before the `session/new` that starts those stubs, and awaited", with `"confined": true` (`mcp_gateway/claim.py`). It is best-effort: an unacknowledged binding returns False and the session still starts |
| gatewayd's pipe grants the user full control and has no SACL | `_owner_only_sddl` returns `D:P(A;;FA;;;<sid>)` (`mcp_gateway/transport.py`) |
| That descriptor is applied to every pipe instance created in the process | `_install_pipe_factory` replaces `PipeServer._server_pipe_handle` process-wide, and `_create_server_pipe` applies it (`mcp_gateway/transport.py`) |
| A pipe client refuses a server below Medium only when it is also below the client | `check_server_is_self` (`mcp_gateway/socketsec.py`). A Low client therefore accepts a Low server |
| The masked child runs at Low integrity | `build_token` and `_set_low_integrity` (`sandbox_windows_launcher.py`) |
| The harness process and its first thread grant the user `GENERIC_ALL` | the descriptor `start_harness` passes to `CreateProcessAsUserW` (`sandbox_windows_launcher.py`) |
| Every object the harness creates, its child processes included, grants the user `GENERIC_ALL` | `_open_token_to_user` sets the token's default DACL to the user and SYSTEM (`sandbox_windows_launcher.py`) |
| A confined session is kept off shared backends | `uses_shared_backends` (`mcp_gateway/session_confinement.py`). Its docstring also says the Low child "could not open the gateway's pipe in any case" |

An object with no mandatory label is treated by Windows as Medium with no-write-up.
A Low process asking for `GENERIC_READ | GENERIC_WRITE` on gatewayd's pipe therefore
gets `ERROR_ACCESS_DENIED`. #54245 measured exactly that from inside a live mask
plan, and measured the same open succeeding at Medium. The same label has no
no-read-up, so a Low process's `GENERIC_READ` open of that pipe succeeds, and
Phase 0 measured that open (section 11). The rest is read from the code, not
measured: gatewayd's admission check compares only the owner SID
(`_windows_check_peer_is_self` in `mcp_gateway/socketsec.py`), and a client
without write access cannot send a Register frame.

### 2.2 What it costs

A Windows user who runs a Codex-backed Bot on the default sandbox sees every
`kirocrew-*` tool and cannot use one. Calls fail with `internal_secret_missing`, or
with the identity error the per-chat fallback raises when the signed session
mapping cannot be read under the mask (#54245, "Relevant log output"). Turning the
sandbox off is not a workaround: an enforced harness is refused without its mask.

### 2.3 Why the obvious fix is not enough

Open question 2 of the mask RFC names two ways forward
(section 11 of `docs/request-for-change/rfc-windows-harness-mask.md`): an agent channel
for Windows, or a Low label on `_owner_only_sddl`. Each fixes one cause. The label
alone leaves directly launched servers with no credential (cause 2). The agent
channel alone leaves attested stubs unable to reach gatewayd (cause 3). Neither
answers the catch the mask RFC names in R5 (its section 8): one Low process of a user can
open another, so a capability bound to the server's process is not kept from other
Low processes. Section 7 compares the options.

## 3. Goals

1. A Kiro Crew server started directly by a masked harness on Windows redeems a
   capability and completes gateway-backed tool calls for its own session.
2. A broker stub started by a masked harness for an attested control-plane server
   reaches gatewayd and is served that server.
3. A process below Low integrity, an AppContainer process, a process with a
   restricted token, a process of another account, and a remote client cannot use
   either new pipe.
4. A Low process of the user that is not one of a session's hardened processes
   cannot read that session's pickups, capabilities or session tokens (5.8), apart
   from the residuals section 8 lists.
5. Nothing a Medium or High process uses today changes: the owner-only gatewayd
   pipe, the dashboard TCP listener and the internal secret path stay as they are.
6. Every refusal is recorded to the security event log, as on the agent socket
   today (`_audit` in `dashboard/agent_ipc.py`).

## 4. Non-goals

- Separating the agent's shell from its own session's Kiro Crew tools. The agent
  already holds those tools through its MCP servers, so a call from its shell grants
  it nothing new (known limit 2 of `rfc-sandbox-ipc-capability.md`). Calling them
  without the harness's own approval prompt is the same open issue it names.
- Giving masked sessions shared, pooled third-party backends. `uses_shared_backends`
  stays false for them (`mcp_gateway/session_confinement.py`).
- Owner authority from inside the mask. The agent pipe serves internal routes and
  the session query only, as the agent socket does (`agent_socket_gate`).
- Changing the Linux or macOS agent socket.
- Hiding Windows Credential Manager (mask RFC S5) or any other residual of the mask.

## 5. Design

### 5.1 Shape

| Piece | Change |
|---|---|
| `mcp_gateway/transport.py` | A descriptor builder for the two shapes of 5.2. `_install_pipe_factory` looks the descriptor and pipe type up by pipe address in a registry the new listeners fill. An address with no entry gets today's owner-only descriptor and type |
| `dashboard/agent_ipc.py` `start_agent_site` | On Windows, installs the pipe factory in the dashboard process, binds the agent pipe of 5.3 and records it so `agent_socket_bound()` answers true |
| `dashboard/agent_ipc.py` `request_on_agent_socket`, `agent_socket_gate` | On Windows, a request whose transport is a pipe is on the agent pipe. The gate reads the peer from the pipe handle with the checks of 5.5 |
| `acp/ipc_pickup.py` `with_ipc_pickups` | Adds the agent pipe's name to the element beside the pickup and the gateway pid |
| `agent_ipc_client.py` | Hardens its own process (5.8), then on Windows opens the pipe named on the element, checks the server (5.5) and sends HTTP/1.1 over it |
| `mcp_gateway/gatewayd.py` | Serves the confined gateway pipe of 5.6 beside the existing one and writes its own pid beside the salt file |
| `mcp_gateway/transport.py` `connect` | A caller below Medium dials the confined address and checks the server against that pid |
| `mcp_gateway/daemon/identity.py`, `daemon/connection.py` | A connection accepted on the confined pipe is confined and takes its identity only from a confined token |
| `sandbox_windows_launcher.py` | The harness's process and thread descriptor become the hardened descriptor of 5.8 |
| `mcp_gateway/stub.py` | A stub below Medium hardens its own process before it reads its token (5.8) |

### 5.2 Pipe security descriptors

Both new pipes get the same descriptor:

```
O:<user SID>D:P(A;;0x0012019f;;;<user SID>)(A;;0x0012019f;;;OW)S:(ML;;NWNR;;;LW)
```

| Part | Value | Why |
|---|---|---|
| Owner | the user | as today |
| DACL | protected, the user granted `FILE_GENERIC_READ \| FILE_GENERIC_WRITE` (`0x0012019f`) | the access a client open asks for. `FA` (today's grant) also hands out `WRITE_DAC` and `WRITE_OWNER` |
| `OW` (OWNER RIGHTS) ACE | the same mask | without it the owner keeps implicit `READ_CONTROL` and `WRITE_DAC`, and a Low process of the user could rewrite the pipe's DACL. Phase 0 measured it on a named pipe with this descriptor: a Low client's `WRITE_DAC` open is refused with the ACE and admitted without it (section 11). Integration test 6 of section 9 pins it, and phase 1 does not ship if it fails |
| SACL | mandatory label Low, no-write-up and no-read-up | admits Low and above. An Untrusted process is refused in both directions. With no-write-up alone, a read-only open from Untrusted would pass the label check |

The mask `0x0012019f` includes `0x4`, which on a pipe is `FILE_CREATE_PIPE_INSTANCE`.
A Low process of the user can therefore create further instances of a new pipe. The
server and its clients run under one SID, so the right cannot be withheld from one
and granted to the other. The clients' server checks of 5.5 are the control.

The owner-only pipe keeps `D:P(A;;FA;;;<sid>)` with no SACL
(`_owner_only_sddl`). Setting a label at or below the creator's own level
when the object is created is documented to need no privilege. Phase 0 measured it
for a Medium creator (section 11). A High (elevated) creator is **unverified**.

The descriptor goes in at `CreateNamedPipeW`, so a descriptor that cannot be built
or applied fails the create, and the listener does not start. Nothing ever serves a
new pipe with a default descriptor.

An AppContainer process is refused by the DACL, which names no package SID
(phase 0 measured the refusal on a pipe with this descriptor, section 11, and
integration test 1 pins it).
A process with a restricted token is refused at the gate (5.5), because its
restricting SIDs could include the user's own SID, which the DACL grants.

The pipe factory today installs one descriptor for every pipe instance in the process
(`_server_pipe_handle` inside `_install_pipe_factory`). The agent pipe lives in the
dashboard process, and the confined gateway pipe lives in gatewayd beside the
owner-only one, so the factory must choose per address. A registry keyed by the full
pipe address, filled before `start_serving_pipe` is called and read under one lock,
does that. An address with no entry falls back to owner-only, so a forgotten entry
fails closed. The dashboard installs the factory before it binds the agent pipe.
Without it, asyncio's stock `PipeServer` would create instances with a NULL
descriptor, which the module docstring of `mcp_gateway/transport.py` records as
readable by Everyone.

### 5.3 The agent pipe

**Name.** `\\.\pipe\kirocrew-agent-<32 hex>`, where the suffix is 16 random bytes
minted at each gateway start. The name is not a secret from Low processes of the
user, who may open it anyway. It keeps another account from taking the name before
the gateway binds it, the reason `resolve_address` hashes a salt into the gateway
pipe's name (the comment on `_PIPE_NAME_PREFIX` in `mcp_gateway/transport.py`).

**Delivery.** The name rides the server element's `env` as a new
`KIROCREW_IPC_PIPE`, beside `KIROCREW_IPC_PICKUP` and the gateway pid
(`with_ipc_pickups`). `take_pickup` pops the pickup and the gateway pid today
(`agent_ipc_client.py`) and would pop the pipe name with them. A pickup with no
pipe name on Windows is dropped, as a pickup with no gateway pid is today.

**Bind.** Every instance is `PIPE_TYPE_BYTE | PIPE_READMODE_BYTE` with
`PIPE_REJECT_REMOTE_CLIENTS`, and the first is created with
`FILE_FLAG_FIRST_PIPE_INSTANCE`. Byte type because the pipe carries an HTTP stream.
The gateway pipe is message type and flips each instance to byte read mode
(`_create_server_pipe`). The agent pipe needs no message boundaries
at all, so it takes byte type from the start, through the registry of 5.2. A failed
first create means someone holds the name: the gateway logs it, issues no pickups,
and masked servers keep today's refusal.

**Serving.** aiohttp ships a `NamedPipeSite` that serves a runner over
`loop.start_serving_pipe`. That call goes through `PipeServer._server_pipe_handle`,
which the factory replaces, so the instances carry the descriptor of 5.2.
**Unverified** at the pinned aiohttp version, and nothing on main uses it. The
dashboard already runs a proactor loop on Windows (`dashboard/listener_guard.py`
works around a proactor accept-loop defect), which `start_serving_pipe` needs. If
`NamedPipeSite` does not fit, a site that calls `loop.start_serving_pipe` with the
runner's protocol factory does the same.

**Placement.** On Windows the dashboard serves no other pipe. The AWS hand-out
listener it also starts binds nothing there (`start` in `aws_vend/listener.py`
returns `None` on Windows). So
`request_on_agent_socket` answers true for every request whose transport carries a
`pipe` extra, and the agent gate decides it. asyncio's proactor pipe transports set
that extra to the instance's `PipeHandle`, and main already reads the raw handle
from it for gatewayd's peer check (`_resolve_pipe_handle`,
`mcp_gateway/socketsec.py`). Whether aiohttp hands the gate that same transport
under `NamedPipeSite` is part of the **unverified** mark under Serving above. A
request on the agent pipe cannot be misread as a TCP request, and nothing on a pipe
reaches the cookie, bypass or secret arms of `token_auth` (`_token_flow` in
`dashboard/token_auth.py`). A dashboard that later serves a second pipe must add its
own placement rule first.

**Protocol.** Unchanged: `POST /api/ipc/redeem`, the capability header,
`GET /api/ipc/session`, internal routes only, no `X-Internal-Secret` on any route
but redeem (`agent_socket_gate`). The capability store needs no change
(`CapabilityStore`). The redeem route should also refuse a request
that carries the secret, so the rule holds on every route.

**Issuance.** `with_ipc_pickups` already limits pickups to enforced harnesses
(`with_ipc_pickups`) and to `PICKUP_SERVERS` and Connection bridges
(`acp/ipc_pickup.py`). On Windows an enforced harness runs only
under the mask, which is what makes those servers credential-less. Sessions that
read the secret keep their array byte for byte.

### 5.4 Client side on Windows

`agent_ipc_client.py` gets a Windows `_open`:

1. `WaitNamedPipeW` with the caller's timeout, then `CreateFileW(pipe,
   GENERIC_READ | GENERIC_WRITE, 0, NULL, OPEN_EXISTING, FILE_FLAG_OVERLAPPED |
   SECURITY_SQOS_PRESENT | SECURITY_IDENTIFICATION)`. `ERROR_PIPE_BUSY` retries until
   the timeout. Identification level means a server can never act as the client.
2. The server checks of 5.5, before the first write.
3. One HTTP/1.1 request, `Connection: close`, written and read with overlapped I/O
   so `timeout` holds, and read to the end of the stream.

It stays synchronous to its caller, like `unix_socket_urlopen`, and has no TCP
fallback. A refused or missing pipe is an undelivered request, so the caller's
existing handling applies (`open_with_capability` in `agent_ipc_client.py`).

### 5.5 Peer checks

**Gateway side.** The gate opens the peer process once per connection with
`PROCESS_QUERY_LIMITED_INFORMATION` and holds the handle while the connection lives.
The peer pid, owner SID, level and token type come from that handle, so a
recycled pid cannot answer for them after the open. The capability store reads
start times and parents by pid (`start_fn` and `ppid_fn` of `CapabilityStore`),
and the gate leaves it so. A pid recycled between the open and those reads has a
new start time, which the capability binding refuses.

| Check | When | How | Refusal |
|---|---|---|---|
| Peer pid | every request | `GetNamedPipeClientProcessId` (`get_peer_pid` and `_windows_peer_pid` in `mcp_gateway/socketsec.py`) | `ipc_peer_unverified` |
| Peer start time | every request | `GetProcessTimes` on the held handle, the value `pid_start_token` reads on Windows (`instances/run_marker.py`), compared with the capability's binding (`CapabilityStore._alive` and `CapabilityStore.verify`) | `ipc_capability_invalid` |
| Owner SID | every request | the held handle's token user equals `current_user_sid()`, as `process_owner_sid_and_integrity` reads it (`platform_owner_compat.py`) | `ipc_peer_unverified` |
| Integrity | every request | the same token's level RID is exactly Low (`0x1000`) | new `ipc_peer_integrity` |
| Token type | every request | `TokenIsAppContainer` is 0 and `IsTokenRestricted` is false (new helper). The mask's own token is a `CreateRestrictedToken` result with no restricting SID (`build_token`), so it should pass. Phase 0 measured `IsTokenRestricted` false on the launcher's real token (section 11), and integration test 1 pins it | `ipc_peer_integrity` |
| In the session's runtime | redeem only | the existing ancestry walk to the runtime root (`CapabilityStore._descends_from`, called from `CapabilityStore.redeem`) with Windows `get_ppid` (`platform_compat_identity.py`) | `ipc_peer_not_in_session` |

The pid race between `GetNamedPipeClientProcessId` and `OpenProcess` remains for
one call. A recycled pid would have to belong to a Low process of the user, and the
capability binding then refuses its start time.

Exactly Low, because these pipes exist for masked children. A Medium process has
today's path and needs neither pipe. Refusing it makes a misrouted call loud and
keeps the confined meaning of 5.6 from applying to a process that is not masked.

The Windows ancestry walk reads `th32ParentProcessID`, which can name a parent that
has exited and whose pid was reused. Windows also lets a process name another
process as the parent of a child it creates (`PROC_THREAD_ATTRIBUTE_PARENT_PROCESS`),
given a handle with `PROCESS_CREATE_PROCESS` on that process. The walk's own end test
(`current <= 1` in `_descends_from`) is a POSIX root test. On Windows `get_ppid`
returns `-1` on failure and does not raise, so the same test is also where a failed
lookup ends the walk. Otherwise it ends on pid 0 or at the 64-hop cap
(`_MAX_ANCESTRY`). The walk is a boundary only
because 5.8 denies `PROCESS_CREATE_PROCESS` on hardened processes to every other
process of the user. Against a process that can still create children under the
session tree (the agent's shell, under its own harness), the walk proves only that
the caller is in that session, which is what it is for.

**Client side, before the first write:**

| Pipe | Check | How |
|---|---|---|
| Agent pipe | server pid is the gateway that issued the pickup | `GetNamedPipeServerProcessId` (`_windows_server_pid` in `mcp_gateway/socketsec.py`) equals the gateway pid on the element, as `_peer_check` does today |
| Confined pipe | server pid is the running gatewayd | equals the pid gatewayd wrote beside the salt file (5.6) |
| Both | server owner SID is ours, and its level is Medium or above | `process_owner_sid_and_integrity(server_pid)`. Stricter than `check_server_is_self`, which admits a Low server for a Low client |

The owner and level check reads a Medium server's token from a Low client. The
helper opens the process with `PROCESS_QUERY_LIMITED_INFORMATION` and then opens its
token (`process_owner_sid_and_integrity`). Phase 0 measured that a Low process can
open a Medium process's token for query and read its owner SID and level (section
11). No caller on main does it, because a Low client never gets past `CreateFileW`
today. On any failure the helper returns
`None` and the client refuses the server. So the check fails closed, and if the
query is refused, both channels are off for every masked session. Integration test 13
pins it. If that test fails, the existing `check_server_is_self` fails the same way,
because it reads the server's SID and level from the same token. There is then no
working client check to fall back to, so phase 1 does not ship until a different
server check is designed and reviewed.

A Low or Medium process of the user can add an instance beside a live server or take
a name while no server holds it (5.2). The pid check refuses both before anything is
written, so neither a pickup nor a Register frame reaches it. The stub's existing
`check_server_is_self` call in `connect` (`mcp_gateway/transport.py`) stays, and
the confined check runs after it.

### 5.6 The confined gateway pipe (cause 3)

**Name.** `transport.resolve_address` with a domain tag in the digest, `sha256(salt
\0 "confined" \0 path)`, under the same prefix (`mcp_gateway/transport.py`). The salt
file is the one gatewayd already writes. `serve` writes a fresh salt on each call
(`write_pipe_salt`), so the confined listener binds from the same `serve` run as the
owner-only one and reuses its salt. A second `serve` call would rename the owner
pipe. #54245 reports that `resolve_address` worked from inside a live mask plan, so
the salt is readable at Low. **Unverified** beyond that report.

**Server pid.** gatewayd writes `<socket>.pid` (its pid and start time) beside the
salt, owner-only, after it binds. The folder is the gateway's runtime folder
(`default_socket_path` in `mcp_gateway/rewriter_overlay.py`), which is not one of
the folders the mask labels Low. With no label it reads as Medium with no-write-up,
so a Low process cannot write the file. **Unverified** on a host, and integration
test 14 pins it. A confined client refuses a server whose pid and start time
differ.

**Who dials it.** `transport.connect` reads the caller's own level once
(`process_owner_sid_and_integrity(None)`). Below Medium, it dials the confined
address and adds the server pid check of 5.5. At Medium or above nothing changes.

**What it accepts.** gatewayd serves the confined pipe with its own client callback:

1. The gate checks of 5.5 (pid, SID, exactly Low, token type). A refusal is audited
   through `_audit_peer_denied`, like the owner pipe's (`_peer_admitted` in
   `mcp_gateway/daemon/identity.py`).
2. An allowlist of frames, the ones a token-bearing stub sends: `register`, then
   `ping`, `ensure_backend`, `unregister` and MCP data (`run_bridge` in
   `mcp_gateway/stub_bridge.py`, `_ensure_backend_admitted` in
   `mcp_gateway/stub_link.py`). `recaller` is left out. `_recaller_loop` in
   `mcp_gateway/stub.py` starts only when the Register carried no session key and
   no `stub_session_token`, which step 4 refuses here, and its frame carries caller
   fields. Any other type closes the connection and is audited. The owner's frames
   (`claim`, `abort`, `agent-binding` and the rest) stay on the owner-only pipe,
   where the owner gateway at Medium or above sends them.
3. The connection is confined because of the listener. The fact lives on the
   connection, and `_confined` reads it before the token and the attested chain
   (`mcp_gateway/daemon/connection.py`). `_barred` then serves only an attested
   control-plane backend. `_handle_connection` calls it on Register before any
   backend is attached, and again on every attach and forward through
   `_drop_if_confined` and `_admission`. A confined connection is never served
   another backend. Any other reader of `_caller_confined` for a connection must go
   through `_confined`.
4. Identity comes only from a `stub_session_token` that a confined `agent-binding` or
   claim named (`_CONFINED_TOKENS`, `mcp_gateway/daemon/identity.py`). The binding is
   sent and awaited before the `session/new` that starts the stubs
   (`send_agent_binding`), so the token is known before the stub registers. The token
   is honoured only when the peer walk places the caller under the runtime its
   binding named, as on the owner pipe today (`_resolve_register_identity`). The walk
   is a boundary on Windows only because 5.8 denies `PROCESS_CREATE_PROCESS` (5.5).
   The Register frame's own caller is never taken (today it is taken only from the
   owner), and a peer walk alone grants no identity on this pipe.
   `send_agent_binding` is best-effort, so a missed binding means the Register is
   refused and the stub falls back. A Register whose token no confined binding named
   is refused and audited, and the stub falls back as it does today
   (`FallbackRequestedError` in `_amain`).
5. The backend a confined connection gets is resolved by gatewayd from its own
   configuration for the pool key, then attested (`_attest_control_plane`,
   `mcp_gateway/daemon/connection.py`). No target, argument or environment
   value in the Register frame chooses what is started. **Unverified** that every
   field of the Register frame is ignored for target choice, which phase 2 audits.
6. The kernel peer pid and start time are recorded at accept, as the attested chain
   is today, so a warm-pool claim that later re-keys the token lands on the right
   connection.

**Bind failure.** If the confined first instance cannot be created, gatewayd starts
without it and logs why. Attested stubs below Medium then fall back as today.

The owner-only pipe is not relabelled. A Medium stub, the owning gateway's control
frames and every existing caller stay on it.

### 5.7 Capability binding and redemption on Windows

The same as the Unix agent socket, as amended in section 10 of
`rfc-sandbox-ipc-capability.md`:

- A pickup is 32 random bytes, stored as a sha256 digest, bound to
  `(stub token, server name, runtime root pid)` (`CapabilityStore.issue`).
- Redemption binds a capability to `(peer pid, peer start token)`
  (`CapabilityStore.redeem`). A redemption from a different pid while the
  holder still runs is refused `ipc_pickup_held`.
  A redemption from the holder's own pid replaces its capability, and one after the
  holder exits rebinds the pickup to the new caller. So a pickup stays
  redeemable while its session lives whenever its holder is gone.
- Every request is admitted only for the session the bound stub token names at
  that moment (`agent_socket_gate`).

Windows has no `PR_SET_DUMPABLE`. `_set_non_dumpable` is a no-op off Linux
(`agent_ipc_client.py`). On Windows the server's first act is the hardening of
5.8, before `take_pickup` runs. The pickup also sits in the harness's memory. The
launcher's hardening covers the harness process, and its later threads are the
residual of 5.8.

### 5.8 Process hardening

The launcher already writes the harness process's descriptor
(`start_harness` in `sandbox_windows_launcher.py`). It writes this one instead, for the
process and its first thread:

```
D:P(A;;GA;;;SY)(A;;0x00101000;;;<user SID>)(A;;0x00101000;;;OW)
```

`0x00101000` is `SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION`. Every other
process of the user, at any level, then cannot open the harness for
`PROCESS_VM_READ`, `PROCESS_VM_WRITE`, `PROCESS_CREATE_THREAD`, `PROCESS_DUP_HANDLE`,
`PROCESS_CREATE_PROCESS` or `PROCESS_TERMINATE`. The OWNER RIGHTS ACE removes the
owner's implicit `WRITE_DAC`. The masked token holds no debug privilege
(`build_token`), so nothing at Low reads through the
descriptor. A Medium process of the user keeps `SeDebugPrivilege` only when it is
elevated, which is outside this threat model (section 8).

Every Kiro Crew server that redeems a pickup, and every stub below Medium, applies
the same descriptor to its own process with `SetSecurityInfo` as its first act,
before it reads its pickup or token from the environment. The stub's token is the
`KIROCREW_STUB_SESSION_TOKEN` environment value (`STUB_SESSION_TOKEN_ENV` in
`mcp_gateway/claim.py`). The harness keeps working handles to these children,
because `CreateProcess` returns a handle with the process rights whatever the
child's descriptor says. Phase 0 measured `0x13ffff` on that handle, in a helper
child created the launcher's way: every right but `WRITE_DAC` and `WRITE_OWNER`
(section 11).

**Threads.** A thread object takes its descriptor from the token's default DACL,
which grants the user `GENERIC_ALL` (`_open_token_to_user`). A Low process of the
user could then open a thread of a hardened process for
`THREAD_SET_CONTEXT | THREAD_SUSPEND_RESUME` and run code in it without any process
handle. So each server and stub that hardens itself also sets its own token's
default DACL to the hardened descriptor with `SetTokenInformation`
(`TokenDefaultDacl`), and applies the descriptor to the threads it already has. The
change stays inside that process and the children it starts later. A stub that
falls back to a per-chat exec starts its backend after this change. Phase 0
measured a bare interpreter child of such a process: it starts when it shares its
parent's console or has none, and fails at start (`0xC0000142`) when it is created
with a new console and no window (`CREATE_NO_WINDOW`) (section 11). The per-chat
exec passes no creation flags (`_fallback_spawn_child` and `_fallback_filtered_child`
in `mcp_gateway/stub_fallback.py`), so its backend shares the stub's console. Toolhelp also stops listing a process's threads once its own
descriptor is hardened, so a process lists its threads before it hardens itself.
For the harness the launcher can harden only the first thread. Later harness
threads keep today's descriptor, because changing the harness token's default DACL
is alternative H. Phase 0 measured both on helper children: a self-hardened
process's threads are refused to another Low process, and in a child hardened the
launcher's way the later threads are not. The real harnesses' threads were not
opened. The gateway reads
them with `PROCESS_QUERY_LIMITED_INFORMATION`, which the descriptor grants.

The harness token's default DACL (`_open_token_to_user`) is not changed.
The agent's shell and the other children of the harness keep today's descriptor,
because they hold nothing this channel issues.

What the hardening leaves:

- The window between a server's or stub's start and its `SetSecurityInfo` call.
  During it the environment block holds the pickup or the stub's session token and is
  open to other Low processes of the user. A token read there is still refused on the
  confined pipe from outside the session's tree (5.6 step 4). The window is the
  server's interpreter start-up. Phase 0 measured about 0.1 s to a bare interpreter's
  first statement at Low, and about 0.45 s until a venv interpreter has imported
`kiro_crew.agent_ipc_client` (section 11). A real server launch was not timed.
- The harness's threads after the first (see Threads above).
- The three harnesses keep working under the hardened descriptor: phase 0 ran one
  real turn with a shell tool call on each (section 11). The gateway does not. Its
  process-tree drain opens the harness with `PROCESS_TERMINATE`
  (`descendant_termination_handles` in `platform_compat_winproc.py`, called from
  `_drain_windows_process_tree` in `platform_compat_wintree.py`), and the hardened
  descriptor refuses it. With `PROCESS_TERMINATE` added to the user and OWNER RIGHTS
  ACEs (`0x00101001`), the drain succeeds on all three harnesses. That right lets
another Low process of the user end a hardened process, a denial of service only,
and phase 1 carries it unless a maintainer chooses otherwise. The same mask on a
thread object means `THREAD_RESUME` (`0x1000`) and, with the added bit,
`THREAD_TERMINATE` (`0x1`), so phase 1 may give threads their own mask. Neither was
measured on threads, and the phase 0 tests pin `0x00101000`.

Unsettled: if phase 0 shows the hardening breaks a harness and no narrower descriptor
works, phase 1 does not ship for that harness until a maintainer accepts the
section 8 residual for it in writing.

### 5.9 Surfaces

- `kirocrew doctor` gains a Windows row: whether the agent pipe and the confined
  gateway pipe are bound, and the last refusal code each recorded. A squatted name
  shows here.
- The `uses_shared_backends` docstring stops citing the pipe as a reason.
  The decision it documents does not change.
- R5 and open question 2 of `rfc-windows-harness-mask.md` point here.

## 6. Phases

| Phase | Contents | Exit criteria |
|---|---|---|
| 0 | A Windows test helper that starts a child at a chosen level (Low, Untrusted), one in an AppContainer and one with a restricted token. Tests that pin today's behaviour: a Low child cannot open the owner-only gatewayd pipe for writing. A measurement of the 5.8 hardening on a test build, which ships nothing to users. Its results go into section 11 of this document in the same PR | On a Windows host, one real turn completes on each of the three harnesses with the hardened descriptor, and integration tests 10 and 11 pass. The helper runs on the Windows CI runner (**unverified** that the runner lets a test lower a token, though the mask launcher makes the same calls). Built: the host results and what is still open are in section 11 |
| 1 | Per-address descriptors in the pipe factory (5.2), the agent pipe (5.3), the Windows client (5.4), the gateway-side checks (5.5), the launcher and server hardening (5.8), and the owning specs under `docs/system-specs/` for each. Blocked on phase 0 for any harness that breaks under the hardening (5.8), on integration tests 6 and 13, and on a maintainer's written answer to residual 4 of section 8 | On a Windows host, a Codex session under the mask calls `goal_read` and a Computer Use tool and both succeed. A masked Codex session and a masked OpenCode session each call `request_server` from a typed message, the approval card appears in the dashboard, and approving it adds the server. The agent still writes no `mcp.json` itself. Every test of section 9 for the agent pipe passes |
| 2 | The confined gateway pipe (5.6), the gatewayd pid file, the stub's choice of address and its self-hardening, and the owning specs for each | A mask session's `kirocrew-mate` stub reaches gatewayd and lists and calls its tools. A non-control-plane server in the same session still runs per chat. The section 9 tests for the confined pipe pass, and so do integration tests 10 and 11. Those two pin the 5.8 `PROCESS_CREATE_PROCESS` denial for the hardened harness and servers, and the peer walk behind the 5.6 step 4 identity check is a boundary only while that denial holds |
| 3 | The doctor row (5.9) | `kirocrew doctor` names both pipes on Windows |

Phase 1 alone fixes cause 2 and leaves cause 3 as it is. Each phase can be reverted
alone. Nothing is written to disk beyond the existing salt file and the gatewayd pid
file.

## 7. Alternatives considered

| | Option | Fixes | Verdict |
|---|---|---|---|
| A | An agent channel for Windows: a Low-openable named pipe with the Unix socket's caller checks (mask RFC open question 2, first option) | cause 2 | Taken, as the agent pipe of 5.3, but not alone: without 5.8 any Low process of the user can lift a pickup |
| B | A Low label on `_owner_only_sddl` (open question 2, second option) | cause 3 | Rejected. It opens the whole owner pipe to every Low process of the user: owner frames, Register identity and unconfined serving. Only the owner checks inside gatewayd would stand between a Low process and a shared, pooled backend of another session |
| C | A plus a separate Low-labelled gateway pipe that confines by listener, plus process hardening (this document) | causes 2 and 3 | **Chosen**. The Medium pipe keeps every guarantee it has, the Low pipe can serve only what a confined session may reach, and the hardening keeps what each session holds inside it |
| D | Route every Kiro Crew server of a masked session through broker stubs, so one Low gateway pipe covers both causes | causes 2 and 3 | Rejected. Stubs are a per-server operator choice and empty by default (`rfc-sandbox-ipc-capability.md` alternative 4). The Connection bridge reaches the dashboard's Connection proxy route (`_is_connection_bridge` in `acp/ipc_pickup.py`) and would still need the agent pipe |
| E | Hand each server a pre-connected pipe handle, as the cron `socketpair` does on POSIX | cause 2 | Rejected. The harness starts its MCP servers itself, and Kiro Crew cannot add an inherited handle to that spawn |
| F | TCP loopback with the capability, mapping the peer port to a pid | cause 2 | Rejected. Any account can connect, the port-to-pid lookup is a second, racy query, and a pipe gives the SID and label gate before accept |
| G | Separate the shell from the servers with restricting SIDs or an AppContainer | the same-user problem | Rejected by the mask RFC's own measurements: restricting SIDs break Schannel (section 9.1 there) and an AppContainer breaks the harness (section 9.2 there) |
| H | Hardening through the token's default DACL, so every process in the tree is closed | the same-user problem | Rejected for now. It changes every kernel object the tree creates, which the mask RFC measured as fragile (its section 5.2: without the user named, "the child dies at start or cannot start a process") |

## 8. Threat model

| Caller | Can it use a new pipe? | What it gets |
|---|---|---|
| Another local account | No. The DACL names only the user, and the names are random or salted | Nothing. If it takes a name first, the bind fails and the channel is off (fails closed) |
| A remote client | No. `PIPE_REJECT_REMOTE_CLIENTS` | Nothing |
| A process below Low, an AppContainer, a restricted token | No. Label, DACL and the gate's token check | Nothing |
| The user's own Medium or High process | It can open the pipes and is refused at the gate (5.5) | Nothing new. It can read the internal secret today, and it can rewrite Kiro Crew's own files, the salt and the pid file included. As a squatter it is out of scope, as it is for the owner-only pipe today |
| A Low process in the session's own tree (the agent's shell) | Yes | Its own session's internal-route surface, which it already holds through its MCP tools |
| A Low process of the user outside the session (another masked session, any other Low program) | Yes | Nothing without a pickup, capability or confined token, and 5.8 keeps those out of its reach |

**The same-user Low problem.** Without 5.8, every masked process grants the user
`GENERIC_ALL` (`_open_token_to_user` and `start_harness` in
`sandbox_windows_launcher.py`). Windows gives a process object a mandatory label at
its own level with no-write-up and no-read-up (measured by phase 0, section 11), so
that label does not stop one Low process from opening another. Any Low
process of the user could then read a session's pickup or token, inject into its
servers, and create children under its tree to pass the ancestry walk. It would act
as that session's servers, which are tools the mask does not reach today. Computer
Use acts at the gateway's level on the user's desktop, so through this route a Low
process would reach a Medium desktop. Sessions can belong to different Bots of one
owner, so the reach would cross Bots too.

With 5.8, those opens are refused, and what is left is:

1. The start-up window of 5.8, during which a server's pickup or a stub's token is
   open to other Low processes of the user. A stolen token is refused on the confined
   pipe unless the thief is under the session's runtime (5.6 step 4). If one redeems
   first while the server still runs, the server's own redemption is refused
   `ipc_pickup_held`, audited, and reported as a tool error. An attacker that redeems
   and exits leaves no refusal: the server's later redemption succeeds (5.7). The
   audit log still shows two redemptions of one pickup from two pids.
2. The agent's shell can still act inside its own session (non-goal 1).
3. A Low process that can still create children under a session's tree (the agent's
   shell, through its unhardened siblings) passes that session's ancestry walk. It
   still needs that session's pickup, which 5.8 keeps from it.
4. The harness's threads after the first, which a Low process of the user can open
   (5.8, Threads). Through one it could run code in the harness and read what the
   harness holds. Phase 0 measures this, and phase 1 does not ship until a
   maintainer accepts it in writing or a fix closes it.

What holds against every Low process:

- No owner authority. The agent pipe serves internal routes and the session query
  only (`agent_socket_gate`), and the confined pipe serves only attested
  control-plane backends (`_barred`).
- No other session. A capability acts for the one session its stub token names
  (`agent_socket_gate`). A confined-pipe connection needs a token a
  confined binding named.
- No secret. Neither pipe returns the internal secret, and the agent gate refuses a
  request that carries it on every route but redeem (`agent_socket_gate`,
  and 5.3 closes redeem too).
- A record. Every redemption, refusal and confined registration is audited.

**Squatting.** gatewayd writes a fresh salt each time it binds (`write_pipe_salt`,
called from `serve` in `mcp_gateway/transport.py`), and the agent pipe's suffix is
fresh at each gateway start (5.3). A name taken before a start is therefore not the
next name. A Low process of the user can still take the confined name between the
salt write and the first bind, because the salt is readable at Low. It can also add
an instance of either pipe beside a live server (5.2). The clients' pid checks refuse
such a Low server before writing. A squatter that holds a name keeps that channel off
for as long as it runs, and the doctor row shows it. That is a denial of service
only, and it needs a Low process the user already runs.

**Impersonation.** The agent client opens with `SECURITY_IDENTIFICATION`. A stub's
asyncio connect does not pass quality-of-service flags (`create_pipe_connection` in
`connect`, `mcp_gateway/transport.py`). It checks the server before its first write,
also in `connect`, so a server never reads a message it could impersonate from. The
gateway never impersonates a pipe client. It reads the peer's token from its process,
as `_windows_check_peer_is_self` does (`mcp_gateway/socketsec.py`).

## 9. Tests

Unit tests run on every platform with fakes for the Win32 calls:

1. The descriptor builder returns the 5.2 string for a Low listener and today's
   `D:P(A;;FA;;;<sid>)` for an owner-only one.
2. The pipe factory picks descriptor and pipe type by address, and an unknown
   address gets owner-only and message type.
3. `agent_socket_gate` on a pipe transport refuses a foreign SID, a Medium peer, a
   Low AppContainer peer, a Low restricted peer, a changed start time and a missing
   pid, each with its code, and admits a Low peer with a live capability.
4. `with_ipc_pickups` on Windows adds the pipe name, and a client with a pickup but
   no pipe name drops it.
5. The Windows client refuses a server whose pid is not the gateway pid, and a
   server below Medium when the client is itself Low.
6. On the confined pipe: a frame outside the allowlist, `recaller` included, closes
   the connection, a Register with no confined token is refused, a Register with one
   from a peer outside its runtime is refused, a Register with one from inside it is
   confined, and `_barred` refuses a non-control-plane backend for it.
7. `transport.connect` from a fake Low caller dials the confined address and refuses
   a server whose pid differs from the pid file.
8. The redeem route refuses a request that carries `X-Internal-Secret`.

Windows integration tests, on the Windows CI runner, with the phase 0 helper:

1. A Low child opens the agent pipe and the confined pipe. An Untrusted child and an
   AppContainer child are refused on both, for a read-only open as well as a
   read-write one. A restricted-token child whose restricting SIDs include the
   user's own opens both (phase 0 measured it on the 5.2 descriptor) and is
   refused at the gate with `ipc_peer_integrity` (5.5).
2. A Low child still cannot open the owner-only gatewayd pipe for writing.
3. A Low child with no pickup gets `403 ipc_capability_invalid` on an internal route.
4. A Low child that is not under the session's runtime root gets
   `ipc_peer_not_in_session` on redeem.
5. A capability redeemed by one Low child and sent by another is refused.
6. A Low child cannot change either pipe's DACL or label (`SetSecurityInfo` with
   `WRITE_DAC` refused). This pins the OWNER RIGHTS assumption of 5.2.
7. A Low child that creates a second instance of the agent pipe and of the confined
   pipe receives nothing: the clients refuse it before writing.
8. A Low child's Register on the confined pipe with no confined token is refused and
   audited. With one it is served a control-plane backend only. A Low child outside
   the session's runtime that presents that session's token is refused.
9. A Medium client on either new pipe is refused `ipc_peer_integrity`.
10. A second Low child cannot open a hardened harness or a hardened server for
    `PROCESS_VM_READ`, `PROCESS_VM_WRITE`, `PROCESS_CREATE_THREAD`,
    `PROCESS_DUP_HANDLE` or `PROCESS_CREATE_PROCESS`, and cannot rewrite its DACL.
    It cannot open a hardened server's threads for `THREAD_SET_CONTEXT`, and it
    cannot open the Medium dashboard or gatewayd for `PROCESS_VM_READ`.
11. A Low child that tries to create a process with a hardened server as its parent
    (`PROC_THREAD_ATTRIBUTE_PARENT_PROCESS`) is refused.
12. Four servers that connect to the agent pipe at once all complete, through the
    `ERROR_PIPE_BUSY` retry.
13. A Low child reads the owner SID and level of the Medium dashboard and of
    gatewayd through `process_owner_sid_and_integrity`. This pins the client-side
    level check of 5.5.
14. A Low child cannot write or replace the gatewayd pid file.

The phase exit criteria in section 6 that name a real turn are live checks on a
Windows host, because the CI runner has no harness sign-in.

## 10. Backward compatibility

- Linux and macOS: no code path changes. `start_agent_site` keeps its `AF_UNIX` branch.
- Windows, Medium callers (crons, the CLI, the desktop app): unchanged.
- Windows, masked harnesses: gateway-backed tools go from refused to working. Their
  processes become unopenable by other processes of the user, so a debugger or a
  process explorer run at Medium without elevation can no longer read them.
- An older gateway issues no pipe name, so a newer server takes today's path. An
  older gatewayd serves no confined pipe and writes no pid file, so a newer stub's
  connect fails and it falls back to the per-chat exec (`FallbackRequestedError` in
  `_amain`, `mcp_gateway/stub.py`), which is today's behaviour.
- No config key is added.

## 11. Phase 0 results, and what is not measured

### 11.1 What phase 0 adds

- `test/windows_integrity_child.py` starts a child with the caller's own token, at
  Low (the launcher's real token from `build_token`), at Untrusted, in an
  AppContainer, or with a restricted token (a new token built the way the mask
  token is, Low and standard user, with restricting SIDs that include the user's
  own). Every child runs in a kill-on-close Job. A
  Python interpreter does not start at Untrusted (`0xC0000142`), so the Untrusted
  child starts at Low and lowers its own token before it does anything else, as
  browser sandboxes do.
- `test/windows_integrity_probe.py` is the child's program, passed to the
  interpreter on its command line, so an AppContainer child needs no access to the
  checkout. It opens pipes, processes and threads, reads a token, starts a child
  under a chosen parent, and hardens itself with the 5.8 descriptor.
- `test/test_windows_integrity_child.py` pins today's behaviour and the 5.8
  properties. Each child reports the token it was asked for. No child below the
  caller's level opens gatewayd's owner-only pipe (`_create_server_pipe`) for
  writing. A hardened Low process refuses another Low process each of
  `PROCESS_VM_READ`, `PROCESS_VM_WRITE`, `PROCESS_VM_OPERATION`,
  `PROCESS_CREATE_THREAD`, `PROCESS_DUP_HANDLE`, `PROCESS_CREATE_PROCESS`,
  `PROCESS_TERMINATE`, `WRITE_DAC` and `WRITE_OWNER`. It refuses each of
  `THREAD_TERMINATE`, `THREAD_SET_CONTEXT`, `THREAD_SUSPEND_RESUME` and `WRITE_DAC`
  on its main thread and on the two threads it starts after hardening itself. An
  unhardened sibling grants `PROCESS_VM_READ` and `THREAD_SET_CONTEXT`. A Low
  process cannot start a child with a hardened process as its parent, and can with
  an unhardened one.
  These are integration tests 10 and 11 of section 9 with the helper's own
  hardening standing in for the launcher's and the servers' (phase 1), and the
  hardened mask they pin is `0x00101000`. Phase 1 carries `0x00101001` (5.8), so it
  takes `PROCESS_TERMINATE` out of the refused rights, and `THREAD_TERMINATE` too
  unless threads get their own mask. A further test is integration test 13: a Low
  child reads the caller's owner SID and level. It skips for an elevated caller,
  which is unmeasured.
- The measurements in 11.2 beyond those tests came from a script and a launcher
  patch that are not committed. The script used an earlier revision of this helper
  that also took a creation descriptor, a default DACL mask and console flags.

### 11.2 Measured on a Windows Server 2022 host

The host was Windows Server 2022 (build 20348). Everything ran as a standard local
user at Medium in an interactive session, through Kiro Crew from `b9a4850f95`
with this document's phase 0 tests added. The test results are for the committed
helper. The other measurements and the real turns ran on its earlier revision
(11.1).

- **The new tests:** all 14 pass, in one worker and in four. The nearby suites
  (`test_sandbox_windows_mask*.py`, `test_socketsec*.py`,
  `test_gateway_pipe_death.py`) give 240 passed and 46 skipped. Two mutations show
  the tests catch a regression: a Low label on `_owner_only_sddl`
  (`S:(ML;;NW;;;LW)`) fails the Low and restricted cases, and a no-op hardening
  fails the tests 10 and 11 cases.
- **Default process label:** a process object carries a mandatory label at its own
  level with no-write-up and no-read-up (policy `0x3`), at Medium and at Low.
- **The mask token:** `IsTokenRestricted` is false and `TokenIsAppContainer` is 0
  on `build_token`'s token.
- **gatewayd's owner-only pipe:** a write or read-write open is refused below the
  caller's level. A `GENERIC_READ` open succeeds from Low, Untrusted and the
  restricted child, because an object with no label has no no-read-up. Only the
  AppContainer child is refused, by the DACL. gatewayd's admission check compares
  the owner SID alone (`_windows_check_peer_is_self`), so it admits such a
  connection, and a client without write access cannot send a Register frame. That
  part is read from the code, not measured. 5.2's `NR` closes the same gap on the
  new pipes.
- **The 5.2 descriptor on a named pipe (test 6):** created by a Medium process with
  its label in place. Low opens it read-write. Untrusted is refused read-write and
  read-only. The AppContainer child is refused. The restricted child opens it, so
  the 5.5 token-type check is what refuses it. With the OWNER RIGHTS ACE, a Low
  client's `WRITE_DAC` and `WRITE_OWNER` opens are refused and `READ_CONTROL` is
  granted. Without that ACE, `WRITE_DAC` is granted.
- **A Low client reading a Medium server's token (test 13):** works. Opening the
  process with `PROCESS_QUERY_LIMITED_INFORMATION` and its token with `TOKEN_QUERY`
  returns the owner SID and level `0x2000`.
- **The launcher's handle:** a child created with the hardened descriptor still
  hands its creator a handle with access `0x13ffff`, every right but `WRITE_DAC`
  and `WRITE_OWNER`. The creator, a Medium process of the same user, cannot reopen
  the child by pid for `PROCESS_VM_READ`.
- **Residual 4 (section 8):** in a child hardened the launcher's way (process and
  first thread at creation), another Low process is refused `THREAD_SET_CONTEXT` on
  the first thread and granted it on each of the three later threads. The residual
  is real as written.
- **Self-hardening and the token's default DACL:** a process that sets its default
  DACL to the 5.8 descriptor starts a child that shares its console, or has none,
  and that child runs. A child created with a new console and no window
  (`CREATE_NO_WINDOW`) fails at start with `0xC0000142`. The user masks tried in
  the default DACL were `0x00101000`, `0x0013FFFF`, `0x001FFFEF`, `0x001FFFED`,
  `0x001FFFFF` and `GENERIC_ALL`. The first four fail the same way. The last two
  let the child start and grant the user every right. Only the first keeps the
  hardening. Toolhelp lists no threads of a process once that process's own
  descriptor is hardened, so a process takes its thread list before it hardens
  itself.
- **The start-up window (5.8):** at Low, a bare interpreter runs its first statement
  0.104 to 0.123 s after process creation (five runs). A venv interpreter has
  imported `kiro_crew.agent_ipc_client` 0.438 to 0.482 s after creation.
- **One real turn on each masked harness:** OpenCode 1.19.6, Codex through
  codex-acp 2.17.0 (Codex 0.179.0) and GitHub Copilot CLI 1.0.100, each behind a
  local mock model server (no credits), with the launcher's descriptor replaced by
  the 5.8 one on a test build that was not committed. Each turn ran one shell tool
  call and returned its output. The same three turns ran on the stock launcher
  first. Under the hardened descriptor a Medium process of the user is refused
  `PROCESS_VM_READ` on the OpenCode and Copilot harness processes. The Codex
  adapter process was seen only through the gateway's refusal below. Its children,
  Codex's `node.exe` app server and `codex.exe`, kept today's descriptor: a Medium
  process opened them for `PROCESS_VM_READ`.
- **The gateway under the hardened descriptor:** its process-tree drain opens the
  harness for `PROCESS_TERMINATE` and is refused, and the request logs
  `OSError: Windows descendant handles unavailable` with `winerror=5`
  (`descendant_termination_handles`). It happened once on each harness and never on
  the stock launcher. No harness process was left once the gateway stopped. With
  `PROCESS_TERMINATE` added to the user and OWNER RIGHTS ACEs (`0x00101001`), the
  three turns complete and the drain logs nothing (5.8).

### 11.3 Not measured

- Whether the helper runs on the Windows CI runner. It needs a runner that lets a
  test build a Low token, start an AppContainer child and find its Python
  interpreter readable by `ALL APPLICATION PACKAGES` (true for the host above, where
  Python is under `Program Files`). The first Windows CI run of the pull request
  that adds it is the first evidence. The caller-token case expects the caller's
  own level, so an elevated runner reports High there. A run counts as that evidence
  only where the AppContainer cases pass rather than skip. On a second Server 2022
  host, both AppContainer cases failed in a standard user's scheduled task, in an
  administrator's and as SYSTEM through SSM. On a third, from the same image, the
  child's `import _ctypes` failed as SYSTEM and in a standard user's scheduled task
  with `ImportError: DLL load failed while importing _ctypes: A dynamic link library
  (DLL) initialization routine failed.` There, as SYSTEM, adding the ACE
  `(A;;GA;;;AC)` to the window station `Service-0x0-3e7$` and to its `Default` desktop
  let the import work, and restoring their original DACLs broke it again. The real
  AppContainer cases each create a profile in the caller's account, so they skip
  unless `KIROCREW_APPCONTAINER_TESTS=1` is set, which the Backend Tests (Windows) CI
  job sets. The
  AppContainer cases skip on any `_ctypes` DLL load failure in the child. On the
  `windows-latest` runner, with Python under `C:\hostedtoolcache`, the AppContainer
  child exited `0xC0000135` (`STATUS_DLL_NOT_FOUND`) with no output. The cases also
  skip when the child exits that way and the DACL of the interpreter's
  `python3XY.dll` parses fully and holds no ACE that could grant an AppContainer
  access (`AC`, a package SID or a capability SID). Tests 10 and
  11 skip for a SYSTEM caller: the helper's descriptor, like the one in 5.8, grants
  SYSTEM `GENERIC_ALL`, so a Low sibling whose user SID is `S-1-5-18` opens the hardened
  process. On the third host, with the SYSTEM ACE taken out of the helper's
  descriptor, that sibling was refused.
- A Kiro Crew server or stub hardening itself in a real session, and the start-up
  window of a real `kirocrew mcp-core` launch under a harness. Phase 0 measured the
  helper's own process and the interpreter's import time.
- A High (elevated) creator setting the 5.2 label.
- The other **unverified** marks above: aiohttp's `NamedPipeSite` at the pinned
  version, the salt file's readability at Low beyond #54245, the Register frame's
  fields in target choice, and the pid file's folder at Low.
- A standard-user account on Windows 10 or 11 with an interactive desktop. This
  host is Windows Server.
