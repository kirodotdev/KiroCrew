# Instances Module (multi-instance management over SSH tunnels)

Lets a single Kiro Crew gateway (the **hub**) manage and switch between several
**remote** Kiro Crew instances (dev hosts, EC2, home servers) over SSH **or AWS
SSM Session Manager** tunnels, embedding each remote dashboard as an iframe pane
below a switcher strip. On by default (`instances.enabled`); `false` turns it off.
No tunnel opens until the owner adds a crew and connects it. The transport is
per-instance (`connection_method`) — see §13.

> **Naming — "Remote Crew".** The user-facing surfaces label this feature
> **Remote Crew**: the Settings section (*Settings → Remote Crew*), the
> top-header switcher group ("Remote Crews" / "Switch crew"), and the
> keyboard shortcuts. This is deliberately distinct from the product name
> **Kiro Crew** and from an agent **crew** (an assistant with its own
> workspace/memory — `kiroCrewAgentsPage`, the Crew Members page). The **code and
> config** underneath use "instance" throughout (`/api/instances`,
> `instances.json`, `InstancesPanel`, EC2 `instance_id` / `ssm_target`), so a
> displayed "crew" and a stored "instance" are the same thing seen from two
> sides. i18n key names and internal identifiers (including the
> `remoteCrewPanel` component/key namespace) track the code, not the label, and
> this spec's prose below uses "instance" wherever it is describing the
> registry, the tunnel or the EC2 box rather than the surface.

> **Section numbers in this document are an API.** Code cites them:
> `dashboard/handlers_instances.py` cites §6, `dashboard/session_transfer.py`
> cites §14 and `dashboard/session_transfer_staging.py` cites §1. Do not renumber
> existing sections; append new material as new trailing sections.

Code: `src/kiro_crew/instances/` (registry, tunnel manager, port allocator, token
mint, diagnostics, injection validation, run-marker, shared constants
(`constants.py`), the warm set (`warm_set.py`), the tunnel keeper
(`tunnel_keeper.py`), the remote-update job table (`remote_update.py`), the stored
crew reference (`crew_ref.py`) and the chained-hop port guard (`hop_port_guard.py`, §17)) plus
`src/kiro_crew/dashboard/handlers_instances.py` (control plane, with its owners
`handlers_instances_gate.py`, `handlers_instances_peer.py` and
`handlers_instances_crew_reads.py`) and the frontend
`InstanceTabBar` / `InstancesViewport` / `Settings → Remote Crew` surfaces.

---

## Table of Contents

- [1. Overview](#1-overview)
- [2. Enabling the feature](#2-enabling-the-feature)
- [3. Architecture](#3-architecture)
- [4. The connect → warm → self-heal lifecycle](#4-the-connect--warm--self-heal-lifecycle)
- [5. Configuration](#5-configuration)
- [6. API (owner-only control plane)](#6-api-owner-only-control-plane)
- [7. Security model](#7-security-model)
- [8. Using it (step by step)](#8-using-it-step-by-step)
- [9. Remote host types](#9-remote-host-types)
- [10. Troubleshooting](#10-troubleshooting)
- [11. Input validation (`validation.py`)](#11-input-validation-validationpy)
- [12. The gateway run-marker (`run_marker.py`)](#12-the-gateway-run-marker-run_markerpy)
- [13. The SSM connection method (`connection_method`)](#13-the-ssm-connection-method-connection_method)
- [14. Session transfer (send a session to another instance)](#14-session-transfer-send-a-session-to-another-instance)
- [15. Federated session search (search every connected instance at once)](#15-federated-session-search-search-every-connected-instance-at-once)
- [16. The Fargate connection method (`connection_method = "fargate"`)](#16-the-fargate-connection-method-connection_method--fargate)
- [17. Chaining (a crew reached through another crew)](#17-chaining-a-crew-reached-through-another-crew)
- [18. Crew-scoped session reads (the `crew=` MCP scope)](#18-crew-scoped-session-reads-the-crew-mcp-scope)

---

## 1. Overview

A Kiro Crew gateway normally binds the dashboard to loopback only. The Instances
feature lets the hub reach *other* gateways running on remote hosts by opening an
SSH `-L` forward to each remote's loopback dashboard port, minting (for a crew
that runs a gateway; a headless crew mints nothing, §16) a short-lived
dashboard token on the remote, and embedding the remote dashboard in an
`<iframe>`. You switch panes from a dropdown (`InstanceTabBar`, plus
Cmd/Ctrl+digit in the Electron shell); the hub keeps the most-recently-used set
"warm" (tunnel + iframe live) and lazily reconnects the rest. The switcher is a
menu rather than a row of chips by DEFAULT because the number of configured crews
is unbounded: the closed trigger costs constant width, and unread counts stay
visible on it as an aggregate badge over every crew that is not on screen. Local
and the crew on screen are always chips; a user who switches between the same
two or three crews can PIN those out of the menu into always-visible chips
beside it, spending header width only on the destinations they actually use —
see [Pinned crew chips](#pinned-crew-chips).

**Key properties**

- **On by default, no network until asked.** With no `instances` key the flag is
  on, but it opens no listener and dials nothing: a tunnel opens only when the
  owner adds a crew and connects it. `instances.enabled=false` turns it off. The
  flag is read at gateway startup, so a change needs a restart.
- **Owner-only.** The control plane is never reachable via Slack and requires the
  dashboard owner's identity: an unauthenticated caller gets `401`, and any other
  authenticated identity, an app token included, gets `403 owner_only`.
- **Loopback-only.** Tunnels forward `127.0.0.1:<local>` to remote
  `127.0.0.1:<remote>`.
- **Warm, not persistent.** Tokens are short-lived (20h cap) and re-minted
  before they lapse; a pane is dropped once its Crew leaves the warm set.

---

## 2. Enabling the feature

It is on by default. To turn it off (`false`), or back on after that:

```bash
kirocrew config set instances.enabled true
kirocrew restart
```

Settings → Remote Crew offers the same toggle (it PATCHes
`instances.enabled` through `/api/config/kirocrew`) and then shows a
"restart required" hint, because the flag is only consulted in the gateway's
`on_startup` hook.

When enabled at startup, the gateway:

1. creates the instances registry + `SshTunnelManager` and auto-reconnects every
   instance whose `was_connected` hint is set, retrying a failed one within the
   self-heal budget (see **Startup revive** below), and
2. extends the dashboard CSP `frame-src` with `http://*.localhost:*` so an
   embedded remote dashboard on a `*.localhost` host can render.

Loopback origins (`http://127.0.0.1:*`, `http://localhost:*`, plus the https and
`0.0.0.0` forms) are in `frame-src` **unconditionally** because the Web Preview
panel needs them; only the `*.localhost` wildcard is instances-gated.

With the flag off, `/api/instances/*` returns `403` with a `{code: "instances_disabled"}` body and the panel shows an
opt-in card. The SPA keys its silent handling on that `code`, not on the `403` status: the route's other `403`s (`owner_only`, Slack-origin) share the status but are not "feature off", so `isInstancesDisabledError` matches only the `instances_disabled` code.
The `instances_disabled` `403` is an answer, not a failure, and an idle tab asks `GET /api/instances` once
while it holds. The `['instances']` key's defaults (`instancesQueryDefaults`,
`website/src/api/queryClient.ts`, set on the key prefix because it has many observers) do not
retry that 403 and do not re-read it when the tab is shown again (React Query treats an
errored read with no data as stale whatever `staleTime` says); the viewport's 60 s poll
stops (`instancesPollInterval`, `website/src/utils/instancesDisabled.ts`); auto-connect's
focus and visibility refresh (`useAutoConnectInstances`) is skipped. Each ask the gateway
refuses writes a `denied` row to the security event log, so an idle tab used to add two
rows a minute and two per return to the window (#45815). The answer is re-read where it
can change: the Remote Crew panel's enable action and the socket reconnect in
`hooks/websocket/serverState.ts` both invalidate `['instances']`, and a reader that
mounts later (Settings opened) still asks, so an enable made from the CLI or another
window shows here when Settings opens or after the restart it needs anyway. The code
stays out of the transport's refusal cache (#33619) for the same reason.
An `owner_only` `403` tells a caller that is not the machine owner (a Shared Crew teammate,
whom `teammate_access` keeps off every `/api/instances` route, or a messaging-link session)
that the list is not theirs to read. The top bar (`InstanceTabBar`) and its sidebar stand-in
(`SearchDock`'s `RemoteCrewNamesError`) show nothing for it, as for an owner with the feature
off, and the viewport's 60 s poll stops (`isPermissionRefusal`). A tab return still re-reads
it; the transport keeps that refusal for 60 s, so such a re-read reaches the gateway at most
once a minute. Every other reader keeps its own handling (a failure notice, or working on
without the list), and the error journal still records it. A Slack-origin `403` shows as a
failure everywhere.
`GET /api/instances` also reports `active`, which is true only when
the SSH manager actually exists: `enabled && !active` means the flag was set
after startup and a restart is still pending.

---

## 3. Architecture

```
 +----------------------- Hub gateway (this host) ------------------------+
 |                                                                       |
 |  Dashboard SPA                                                        |
 |   |- InstanceTabBar    switcher dropdown: Local + crews with intent   |
 |   |- InstancesViewport  warm <iframe>s: http://<host>:<port>/?token=  |
 |   +- Settings > Remote Crew  add / edit / connect / diagnose / remove |
 |            | owner-only JSON API (SEL-audited)                        |
 |  dashboard/handlers_instances.py                                      |
 |            |                                                          |
 |  instances/ package                                                   |
 |   |- registry.py         ~/.kiro/crew/instances.json                  |
 |   |- port_allocator.py   free-loopback-port probe (base 7778)         |
 |   |- token_mint.py       ssh <host> kirocrew token -> JWT (never logged)|
 |   |- validation.py       injection-safe ssh_host / remote_bin guards  |
 |   |- run_marker.py       <home>/run/gateway-<port>.bin launcher hint  |
 |   |- ssh_tunnel_manager  supervised ssh -N -L, probe, self-heal, refresh|
 |   |- ssh_tunnel_manager_*  its owner modules (table below)            |
 |   +- diagnostics.py      ssh -> remote-dashboard -> local-forward ladder|
 +-----------------------------------------------------------------------+
        | ssh -N [-C] -L 127.0.0.1:<local>:127.0.0.1:<remote> <ssh_host>
        v
 +--------------- Remote gateway (dev host / EC2 / home server) ---------+
 |  kirocrew gateway bound to 127.0.0.1:<remote_port> (registry default  |
 |  5476, the port a stock gateway binds)                                |
 +-----------------------------------------------------------------------+
```

Module responsibilities:

| Module | Responsibility |
|--------|----------------|
| `registry.py` | Persistent list of configured instances (`~/.kiro/crew/instances.json`) + `last_active_id`. Light charset check on `ssh_host`/`remote_bin` (SSH) or `ssm_target`/`aws_profile`/`aws_region`/`ssm_run_as` (SSM) at add/update, per `connection_method`; the `fargate` arm requires an ECS task target and the `ssm` arm refuses one (§16); every mutation re-reads the file and writes atomically while holding a lock keyed by the registry's path and shared by every registry object over it, so two objects in one gateway cannot clobber each other; a mutation reads strictly (`_read_for_update`: a missing file is an empty registry, a present one is read with the Windows sharing-violation retry and parsed from its bytes, so UTF-8 with or without a byte-order mark, UTF-16 and UTF-32 all load, and any other read error, bytes none of those decode, a parse error, a non-object root or a non-list `instances` raises `RegistryUnreadableError` before anything is written), while `list`/`get` read with the same retry, so a read that lands in another process's write on Windows sees the file rather than an empty registry, and degrade a damaged file to empty with a warning; a separate CLI process is outside that lock and always reads a whole file, but a mutation it interleaves can still be lost. |
| `port_allocator.py` | Probes for a free loopback port at or above `tunnel_base_port` (7778). A port counts as free only when it is free on **every** loopback address (`127.0.0.1` and `::1`), since the forward binds one family and a foreign listener on the other leaves `localhost:<port>` ambiguous; an address the host cannot assign at all (`EADDRNOTAVAIL`/`EAFNOSUPPORT`/`EPROTONOSUPPORT`, e.g. IPv6 disabled) reads as free rather than occupied, while a probe that could not be *run* (`EMFILE` and friends) propagates rather than being coerced to either answer. A single-address primitive (`_is_addr_free(port, host)`) answers the narrower "did *this* forward's own address come free" question that orphan reclaim asks. On POSIX the probe sets `SO_REUSEADDR` so a `TIME_WAIT` remnant from a just-closed forward is not a false "in use" (it exempts `TIME_WAIT` only, never a live `LISTEN`). On Windows that option lets a second socket bind and listen beside a live listener that set it too (OpenSSH's `-L` listener does), so the Windows probe sets `SO_EXCLUSIVEADDRUSE` instead, which fails against any socket still bound to the address; Winsock does not refuse a fresh bind over `TIME_WAIT` remnants. |
| `token_mint.py` | Runs `kirocrew token --ttl --port --embed-parent-port` (with `KIROCREW_EMBED_FORWARD_PORT` set to the forward's local port when known) on the remote over SSH (run-marker first, then a bin-candidate ladder) and parses the JWT out of the printed URL. Token is returned in memory only, **never logged**. A mint that times out or is cancelled (an instance edit stopping its refresh, a gateway shutdown) kills and reaps its ssh child (`platform_compat.kill_and_reap`) before raising. `run_remote_kirocrew` kills its ssh on a timeout only: a cancelled `restart` or `update` is left to finish rather than cut off partway. On POSIX every ssh here, in `diagnostics.py` and the ssh tunnel runs under a group leader (`under_group_leader`): a `/bin/sh` that leads its own process group, runs ssh as its child, passes a SIGTERM sent to it alone on to ssh, and once ssh has exited SIGTERMs its own group and exits with ssh's status. ssh sends its `ProxyCommand` only SIGHUP on exit, so a proxy that ignores it was left running under init, one per failed mint, probe or tunnel start during an outage. The leader is alive when it signals, so the group id cannot have gone to another process. A proxy that also ignores SIGTERM, or one that `setsid`s out of the group, is still left. The one-shot argv adds `ControlMaster=no` <!-- wokeignore:rule=master --> so it never starts a shared background connection whose proxy the leader would end. The leader wraps ssh only when its head is an absolute executable, so a gateway with no ssh client still gets the spawn `OSError` (`ssh_client_missing`). The recorded tunnel forwarder is the leader; the orphan reclaim matches its wrapped command line (and, for a record with no argv fingerprint, the unwrapped one an older gateway spawned) and signals the whole group of a verified forwarder that leads one, by the group id read at verification. |
| `ssm_token_mint.py` | The SSM sibling of `token_mint.py`: runs the same subcommand via `aws ssm send-command` through the launcher's `cloud.ssm` chokepoint, reusing the shared remote-command builders. Token in memory only, **never logged**. See §13. |
| `validation.py` | The authoritative injection-safe guard on `ssh_host` / `remote_bin`, and on `ssm_target` / `aws_profile` / `aws_region` / `ssm_run_as`, applied immediately before any command line is built. See §11. |
| `run_marker.py` | Records the running gateway's own `kirocrew` launcher (and pid) keyed by port, so a remote mint execs the same venv the live gateway runs from. Also backs zero-config client port discovery. See §12. |
| `ssh_tunnel_manager.py` | Supervises one tunnel child per instance — `ssh -N -L` or `aws ssm start-session` — with readiness wait, health probe, 2-tier self-heal, proactive token refresh, stored-token liveness probe, remote restart. One state machine, two forwarder shapes; the `fargate` method shares the SSM forwarder, and a headless crew mints nothing whatever its method (§16). An SSM child's stdout is captured and drained alongside stderr, because the close notice that names why a forward ended is printed there. |
| `diagnostics.py` | Dependency-ordered failure probes; reports the first broken link. `diagnose_instance` (SSH ladder), `diagnose_instance_ssm` (SSM ladder) and `diagnose_instance_fargate` (ECS task ladder, §16). A probe that times out kills and reaps its ssh child; one whose diagnosis is cancelled (an instance edit, a gateway shutdown) kills and reaps it (`platform_compat.kill_and_reap`) before the cancel propagates. A probe whose ssh child cannot be spawned (no OpenSSH client on the gateway's PATH) reports `ssh_client_missing`, not a host failure. |
| `handlers_instances.py` | Owner-only, enabled-gated, SEL-audited HTTP control plane: the registry, connection, remote-update, session-search and session-send routes. It is the import path of its three owners, `handlers_instances_gate.py` (the owner gate `_guard`, the SEL audit, registry access and the chain policy every handler shares), `handlers_instances_peer.py` (the routes that read a connected peer — capabilities, approval state, versions, live sessions — and the proxy to it) and `handlers_instances_crew_reads.py` (the MCP-only crew-scoped session reads, §18). New gate or registry primitives go to the gate owner; a new route that reads the peer goes to the peer owner. |

`ssh_tunnel_manager.py` stays the import path, and `SshTunnelManager`'s behaviour lives in
sibling `instances/ssh_tunnel_manager_*.py` owner modules, one responsibility each; new work
goes to the owner of its responsibility. A member's body is a module-level function there
whose first parameter is `self` (annotated `SshTunnelManager` for type checkers only, so
`typing.get_type_hints` or `inspect.signature(eval_str=True)` on a bound member needs
`SshTunnelManager` passed in through `localns`, and raises `NameError` without it), and
the class binds it by name under one comment header per owner (`connect =
_lifecycle.connect`, `staticmethod(...)` for a static method), ahead of `__init__`, the one
member whose body stays in the class. Every member therefore stays an attribute of the one
class: a patch of a method on the class or on an instance reaches every caller, a
`SshTunnelManager.__new__` build works, and the manager's state stays on the instance. Each
owner's docstring names the instance fields its members write and read. A bound member's
`__qualname__` and `__module__` name its owner (no reader keys on them).

A class an owner defines keeps `kiro_crew.instances.ssh_tunnel_manager` as its
`__module__`, so a traceback and `gateway.log` name the path callers import it from.
Introspection that follows `__module__` therefore resolves through the facade:
`typing.get_type_hints` evaluates the class's annotations in the facade's namespace, which
binds every name they spell (`TunnelState`, for `TunnelStatus`), and `inspect.getsource` on
the class looks in `ssh_tunnel_manager.py`, which holds no class body, and raises `OSError`,
so read a moved class's source from its owner module. The module-level helpers, constants and classes
live in the owners: the facade keeps every import it had bound, and serves each moved
definition from the owner that defines it, so a write through it reaches every owner binding
the same object (`kiro_crew._facade_mirror`). Owners log under the
`kiro_crew.instances.ssh_tunnel_manager` logger, import only owners listed before them in
`_OWNERS`, and never import the facade at run time.
`test/test_ssh_tunnel_manager_bindings.py` pins the member inventory, the binding and the
reach.

| Tunnel manager owner | Owns |
|---|---|
| `ssh_tunnel_manager_child_text.py` | the forwarder child's text contract: the loopback argv builders (`_build_ssh_tunnel_argv`, `_build_ssm_tunnel_argv`), the ssh and SSM stderr signals, the SSM stdout close-reason anchors (`_ssm_close_reason`), and the banner and stdout sanitizers |
| `ssh_tunnel_manager_child.py` | supervising one forwarder child: `_SshTunnel` (spawn, readiness wait, health probe, stdout and stderr drains, exit errors, stop), `TunnelState`, `TunnelStatus` |
| `ssh_tunnel_manager_peer.py` | requests over a connected crew's forward: resolving the forward and refusing one that moved, the far-end identity gate, the link-to-cookie exchange, `token_validates`, `proxy_request`, `send_session_bundle`, `peer_capability`, `peer_version`, `search_sessions_remote`, `ProxyRequestError` |
| `ssh_tunnel_manager_transport.py` | reaching a crew and minting its credential: `_TransportParams`, `_Mint`, the per-transport timeouts, `_resolve_transport` and the chained resolver, the `/api/health` gateway-id probes (`_peer_identity`, `_peer_gateway_id`) and the cycle check, `_mint_for`, `_mint_through_parent` |
| `ssh_tunnel_manager_ports.py` | who owns a local forward port: `_reserved_ports`, the lent-hop holds and `hop_ownership_violations`, the forwarder identity record, `_reclaim_orphan_forwarder` and `_verify_and_reclaim_forwarder` |
| `ssh_tunnel_manager_tokens.py` | credential custody after a mint: `_store_token`, `_credential_forward_moved`, the proactive refresh loop, chained retirement, `get_token` and the TTL readers, and lending a credential to another pane (`mint_embed_token`) |
| `ssh_tunnel_manager_lifecycle.py` | the manager-lock lifecycle: `connect`, `disconnect`, `_teardown_locked`, `reconfigure`, `shutdown`, the status readers, `apply_config`, `_persist_hint` |
| `ssh_tunnel_manager_self_heal.py` | the two-tier self-heal: `_on_tunnel_exit`, `_recover_after`, `_rebuild`, `_recover`, `_mark_recovered` and the recovery tasks |
| `ssh_tunnel_manager_remote_ops.py` | operations on a crew's own gateway: `diagnose`, `restart_remote`, `start_remote_update` and its version check, and `restart_in_progress` |

**The local forward port is allocated, not mirrored.** `connect()` takes a free
loopback port from `PortAllocator` (from `tunnel_base_port`, skipping ports the
registry has already handed out) and does not require it to equal
`inst.remote_port`. The embedded iframe loads from `http://<host>:<local_port>`
and the remote gateway accepts that on any port because `check_origin` trusts a
loopback `Origin` that equals the request's own `Host` — exactly the shape the
iframe produces — `build_allowed_hosts` compares hostname only, and the session
cookie is keyed off the browser-facing port (`_cookie_port_from_host`), so
distinct local ports get distinct cookies in the shared `127.0.0.1` jar. This
does not weaken CSE SEC-016: a malicious local page on an arbitrary port sends
its own `Origin` while `Host` stays the gateway's, so the two differ and the
request is rejected; browsers forbid scripts from forging either header.

Mirroring the port (`local_port = inst.remote_port`) would require every
simultaneously-connected instance to use a distinct remote port, which stock
defaults contradict: a stock gateway binds the same default port on both ends.
Reconnects prefer the instance's own recorded port so the iframe origin and its
cookie stay stable, but only while that port is free, not covered by a live hop
lease, and not recorded by another row; otherwise the crew takes the first free
port this cycle — with one
deliberate exception: a **rebuild** (`connect?rebuild=1`, §4 step 1) excludes the
port it just freed from the allocation, so the rebuilt forwarder lands on a
different port. Rebuild exists to escape a tunnel that passes every probe yet
never finishes serving one stream, and the field evidence for that stall is
port-correlated (every case so far sat on the first allocated port), so a new
origin is the point rather than a cost; the pane's Retry reloads at the new
origin and mints its own port-scoped cookie.

**Platform note.** The hub side of this feature assumes a POSIX host with an
OpenSSH `ssh` client on `PATH`, and run-marker port discovery refuses outright on
non-POSIX (§12). Treat a Windows hub as unverified.
On a Windows gateway the ssh transport is not yet supported
(`docs/guides/windows-install.md`), so the Remote Crew form's connection-method
list badges "SSH tunnel" as not supported on Windows and its hint points to AWS
SSM instead (`InstanceFormFields.tsx`, keyed on `useGatewayPlatform()`). The
option stays selectable: a host whose OpenSSH client is on `PATH` can still
connect, and a spawn that fails names the platform constraint.
On a Windows gateway a new add form starts on AWS SSM Session Manager. A form
filled in from an add link stays on SSH tunnel, because the link names an SSH
host.

**Frameless-window drag.** Under the desktop app's frameless macOS shell the
window is dragged solely by `-webkit-app-region: drag` `.host-drag-strip`
regions, and the per-pane strips are gated off once a remote-instance overlay is
up — so `InstancesViewport`'s connecting/loading overlay and its
connection-error/disconnected overlay each render a `.host-drag-strip` across the
top (clipped clear of the Windows/Linux caption controls) to keep the window
draggable while a pane is connecting or has failed. The injected no-drag rule
leaves the `InstanceTabBar` switcher, Retry and ErrorNotice clickable under the
strip. On Windows both this overlay strip and the per-pane gap strips stop at the
zoom-aware `--mc-win-drag-reserve` the main process pushes onto `<html>`, read
through `winDragReservePx()` (`lib/electron.ts`, falling back to
`WIN_CAPTION_OVERLAY_WIDTH`, 138px, until a value arrives). The caption buttons are
fixed in DIP, so a static 138 CSS px would reach over Minimize below 100% zoom; a
`MutationObserver` on `<html>`'s style re-renders the strips on each zoom step.

---

## 4. The connect → warm → self-heal lifecycle

1. **Connect.** `POST /api/instances/{id}/connect` validates the ssh inputs,
   allocates a free local forward port, starts
   `ssh -N -L`, waits until the local forward accepts a TCP connection, mints a
   dashboard token on the remote over SSH (for a crew that runs a gateway; a
   headless crew's connect mints nothing, §16), and returns the live status plus the
   token. Until that token is **stored**, the state the dashboard reports
   (`_status_for` in `handlers_instances_gate.py`, behind `GET /api/instances`,
   `GET /api/instances/{id}/status` and so the sidebar) is `connecting`, not
   `connected`, although the tunnel's own state is already `CONNECTED`: a
   reported `connected` is a promise that the crew can answer a proxied request,
   and the sidebar polls a connected crew's sessions, so a poll landing during
   the mint would otherwise be refused `503 proxy_no_credential` and journaled as
   an error on a crew that is coming up fine. The reported state is **derived**
   on each read, never recorded: a `CONNECTED` tunnel to a crew that needs a
   credential (no `turn_url`) with no token in the manager (`get_token` empty)
   reads `connecting`. So a connect cancelled mid-mint leaves nothing stale (the
   crew reads `connecting` until the connect handler's token probe re-mints and
   stores), and a self-heal rebuild that moved the forward and dropped the old
   token reads `connecting` until its own mint is stored. No server-side path
   re-mints for a forward that stays tokenless: the next client connect does
   (a tab click, the restore on load and the auto-warm all connect a crew the
   list does not report `connected`), and until then the crew reads
   `connecting` rather than `connected` with every poll refused. The connect
   response itself carries the forward's raw state beside any error. A headless or Fargate
   crew's forward needs no token and reads `connected` as soon as it is up. The
   manager's own `status()` and `status_all()` are untouched and keep answering
   about the forward: the peer requests (`_peer_target`, which `connect`'s own
   `_prime_peer_session` goes through after the store) and the remote verbs
   read them, and each keeps its own refusal for a forward with no credential
   (`proxy_no_credential`, `transfer_no_credential`, `search_no_credential`).
   Connect is **idempotent**: an already-connected instance returns its
   current status, and the handler then *probes* the stored token before handing
   it over (see below). Two opt-in query flags bend that in opposite directions,
   and they are mutually exclusive (`400` together):
   - `?rebuild=1` — the pane's Retry after a load watchdog fired on a document
     that DID navigate. Every probe says the tunnel is healthy, so the idempotent
     connect would hand back the same forwarder and the pane would reload into
     the same stalled stream. Rebuild tears the CONNECTED tunnel down under the
     manager lock with `keep_intent=True`, then runs the normal connect with the
     freed port excluded from allocation (§3). A teardown whose stop raises is
     returned as an ERROR status / `502`, the old tunnel left intact and tracked.
     Audited as `connect/rebuild`. One consumer: `InstancesViewport`'s Retry.
     **Provisional.** The recovery rests on a hypothesis — that a fresh
     forwarder on a new port clears the stalled stream — which the
     `[pane-assets]` journal exists to confirm or refute. Until a field
     `STALLED → retry rebuild=true → ready` trace is on record the flag is not a
     stability commitment: if the trace shows the stall recur on the new port,
     the flag, the §3 port exclusion and the mutual-exclusion `400` are removed
     together rather than kept as API.
   - `?only_if_connected=1` — the viewport's auto-warm. Answers a CONNECTED
     tunnel exactly like a plain connect but, for a tunnel that is not up, spawns
     nothing, mints nothing and leaves `was_connected` untouched: `200` with
     `state=disconnected`, `code=instance_not_connected`, audited
     `connect/declined`. Decided under the same lock `disconnect` holds, so an
     auto-warm racing an explicit disconnect can never re-open the tunnel the
     user just closed. Auto-warm pre-mounts panes for tunnels that are already
     up; bringing one up is the fan-out's and the click's job. The client keeps
     the mounted pane's token when the port is unchanged
     (`keepTokenIfPortUnchanged`), so an auto-warm never reloads a pane; a select,
     a retry and an auto-connect always take the fresh token.

   The browser loads
   `http://<dashboard-hostname>:<local>/?token=...` in an iframe, deliberately
   reusing the parent's own hostname so the pane is same-site with the parent and
   `SameSite=Lax` auth cookies are not withheld. When the parent page is a safe
   reload (`?safe=1`, `lib/safeReload.ts`), every pane URL it builds, direct or
   relayed, carries `safe=1` too (`utils/instancePaneRelayUrl.ts`), so a pane
   restored after a crash does not reopen the startup module or chat that froze it.
   The host model says so with `paneStartup: true`, and a pane mounts app startup
   modules only under a host that sends it (`StartupModules.tsx`).

   **Non-loopback dashboard origin.** The pane can embed only when the dashboard
   is itself open on an origin the CSP `frame-src` admits — the loopback set
   `127.0.0.1`, `localhost`, `0.0.0.0` (each http or https) plus http
   `*.localhost`, matched client-side by `isEmbeddableLoopbackOrigin`
   (`website/src/lib/tunnelOrigin.ts`) against the server's
   `_LOOPBACK_FRAME_SRC` / `_INSTANCES_FRAME_SRC_EXTRA`
   (`src/kiro_crew/dashboard/server.py`), including the deliberate `[::1]`
   omission. On any other origin (a reverse proxy or tunnel hostname, `[::1]`,
   https `*.localhost`) the browser's CSP would refuse the frame, so the pane
   mounts **no iframe and arms no load watchdog**; it renders an explanatory card
   up front (keeping the `InstanceTabBar` strip as the escape hatch back to
   Local) instead of the misleading 15s "tunnel looks connected" timeout. The
   same-origin pane carrier that would lift this restriction is out of scope.
2. **Warm set.** The `warm_set_cap` most recently opened remote Crews, SSH
   and relay together, stay warm: an SSH crew's iframe mounted (hide-not-unmount,
   so switching never reloads or re-runs the token handshake) with a live tunnel
   and WebSocket, a relay Crew's pane loaded in the desktop shell. The default
   (`0`) is **automatic** and `GET /api/instances` resolves it to
   `WARM_SET_CAP_AUTO_CEILING` (5) flat (`resolve_warm_set_cap`): not from the
   registry, because the cap is shared with relay Crews the registry does not
   hold. An explicit integer is served verbatim, above or below 5.

   *Opened* means brought to the front of the dashboard (a switcher click, a
   shortcut, a deep link, a reload restoring the pane). `useCrewWarmKeeper`
   (`website/src/hooks/useCrewWarmKeeper.ts`) records that order in the
   `localStorage` key `mc-crew-recent` (crew ids and endpoint IDs only, never a
   port or token), so the next start warms the same Crews. A background connect
   or prewarm never counts as an open. Sign out and Switch account
   (`closeRelayCrews`) forget the relay entries, so the next account never warms
   a Crew only the last one opened. `rankWarmCrews`
   (`website/src/lib/crewWarmSet.ts`) picks the set: opened Crews by recency
   first, then free slots go to SSH crews never opened, in registry order, so a
   new install still connects its machines. A relay Crew never opened is never
   picked, so no access token is minted for a Crew nobody asked to see. Relay
   Crews count only in the desktop shell with the pane bridge; a browser opens
   them in another tab.

   With **Auto-connect crews** on, startup auto-connect and auto-warm reach only
   the SSH crews in the set, and each relay Crew in the set that is online and
   has no pane gets a hidden one, one at a time, through the desktop shell's
   `relay-crew:prewarm-pane` channel. It is the click's open (the same mint, the
   same partition, so exactly the token a click would get) with two limits: only
   the main window's dashboard may call it, and it answers `ALREADY_OPEN` for a
   Crew with a window, a pane or an open in flight, so it never raises, reloads
   or re-mints a Crew that is open. Each prewarm writes a `relay_viewer.token`
   audit row with no click, and a hidden pane parks its renewal, so a pane mints
   twice in its first minutes and then stops. A shell without the channel
   prewarms nothing. A Crew that falls out
   of the set loses its warm pane: an SSH crew's iframe unmounts (the tunnel and
   `was_connected` stay, so the switcher entry persists and re-warms on the next
   click) and a relay pane closes, its tab with it. The Crew in front is never
   dropped. Re-warming re-mints the token and cold-boots the remote SPA, so from
   the user's seat a dropped pane is hard to tell apart from a dropped
   connection. The viewport's own LRU eviction past `warm_set_cap` and the
   desktop shell's `RELAY_PANE_WARM_CAP` (10) remain as bounds on each kind.
   A relay pane the person closed, or the shell closed, is not prewarmed again
   until they open it. A click whose answer lands after they picked something
   else still counts as an open: `openRelayPane` records it before the tab
   exists. Any SSH entry outside the set and not in front is dropped as soon as it
   is written (a Connect in Settings, a late auto-connect answer), so it never
   pushes a Crew in the set out. A `kirocrew://chat?crew=` link records its crew
   once its connect is admitted, just before the warm entry is written
   (`connectInstanceInto`'s `beforeWarm`), so it keeps that entry and a refused
   link moves nothing. If storage cannot be written, the page keeps the order in
   memory. A failed prewarm is tried again on the auto-connect backoff (below,
  "Auto-connect backoff"): after a minute, then twice as long after each further
  failure. The first show of a
   prewarmed pane asks the shell to open it again, which reloads a pane left on
   the relay's error page.
3. **Health probe.** While CONNECTED, a per-tunnel loop probes the forward
   **end-to-end** every `DEFAULT_PROBE_INTERVAL_SECS` (10s, not user-configurable;
   `<= 0` disables the probe): a `GET` at the transport's own unauthenticated
   liveness path through the local forward that must return a completed HTTP
   response within `DEFAULT_PROBE_HEALTH_TIMEOUT_SECS` (4s). Any status line
   counts as alive — a status code proves bytes traversed to the far end and
   back — so the code itself is not inspected. The path is the far end's: a
   gateway forward answers `/api/health` credential-free, and a headless crew's
   front answers `FARGATE_HEALTH_PATH` (`/health`); the probe picks the
   headless path when `turn_url` is set, which it is for every headless crew
   (§16). It matters that the path is the far end's own liveness route rather
   than a fixed one, because the headless front authorises before it routes and
   would emit a `control` deny record
   for every probe aimed at a path it does not serve. Only a timeout or
   connection error (no response) fails a probe; after `probe_failure_threshold`
   (3) *consecutive* failures the child is terminated so recovery fires. A
   probe that misses its budget is not dropped: its request stays open for the
   longest it can wait and still count: (`probe_failure_threshold` - 1) x
   (interval + budget) + budget, 32s at the defaults, so at most
   `probe_failure_threshold` are open at once, and each later
   probe waits on every open request, so a late answer on any of them counts as
   a success. That late answer is the one signal that tells a far end that is
   alive but slow (a crew short of memory answering in 5 to 30s) from a forward
   that relays nothing, on every transport: ssh, ssh through a `ProxyCommand`,
   SSM and the fargate lane all show both as a connect accepted with no bytes
   back until the far end answers. A refusal relayed back (far end down) ends
   its request at once and is never an answer, so with no older request open
   it is a miss without waiting out the budget. A far end silent for the whole
   window cannot be told from a dead forward and is torn down at the same time
   as one. A success, a teardown, `stop()` or a crash cancels every open
   request, so an answer older than the last success never counts for a later
   probe. A
   successful probe also clears the self-heal attempt counter (§4). A bare TCP
   connect (`_port_reachable`, used only by the readiness wait) is deliberately
   **not** enough here: for an SSM forward the process accepting the connect is
   `session-manager-plugin` on loopback, which a zombie forward keeps bound
   while relaying nothing, so a connect-only probe passes forever on the very
   stall this catches — a tunnel that is alive but no longer forwarding.
4. **2-tier self-heal.** On unexpected child exit: **Tier 1** rebuilds the tunnel
   reusing the existing token; **Tier 2** re-mints the token over SSH and then
   rebuilds. Capped at `max_recovery_attempts` (8) consecutive attempts with a
   capped-exponential backoff (`recover_backoff_max_secs`, 30s; the wait grows
   1, 2, 4, 8, 16 then holds at the cap). A rebuild that fails outright spends
   only that backoff — roughly a two-minute window, long enough to outlast a
   transient drop (screen lock, proxy warmup). A dead-far-end forward that
   re-binds but never answers additionally spends one probe window per attempt
   (`probe_failure_threshold` x `probe_interval`, 3 x 10s = 30s), so its handoff
   to diagnosis takes `attempts x (30s + backoff)` ~= 6 minutes at the
   defaults.
   The counter resets when the steady-state probe answers end-to-end (proving
   the forward reaches its far end), or on a successful `connect()` — a rebuild
   that only re-binds the local port while the far end stays dead (a forward
   whose remote gateway is down) does NOT reset it, so recovery reaches the cap
   and hands off to diagnosis instead of respawning a healthy-looking forward
   every interval. Because the reset is driven by an observed live probe rather
   than by the bind-only rebuild, a single slow probe right after a rebuild
   cannot ratchet the budget down permanently: the next good probe clears it. A
   successful rebuild records the replacement child's `local_port` alongside its
   `forwarder_pid` / `forwarder_start` / `forwarder_sig` in one write — the same
   field set `connect()` persists. A rebuild takes its port from the live
   tunnel, and `forwarder_sig` is a MAC over that port, so the port travels with
   the identity that signs it; recording one without the other points both the
   pane URL and the reclaim's signature check at a port the recorded child is
   not bound to. If it
   gives up, the diagnosis ladder runs automatically. The slow SSH I/O runs
   *without* the manager lock so self-heal cannot stall a concurrent
   connect/disconnect/shutdown.
   A plain `connect()` landing mid-recovery (the dashboard's auto-connect, a
   Connect) moves the tunnel generation and the recovery stands down: the connect
   owns the crew, and self-heal never supersedes a connect (`_rebuild` checks the
   generation under the lock before it stops anything). A connect that then FAILS
   pops its tunnel and arms nothing, so the recovery is scheduled again with its
   normal backoff (`_resume_if_superseding_connect_failed`), counted against the
   same attempt cap and outage window, and runs from the registry row (no tunnel
   is tracked) on the row's recorded port, unless another row records that port or a
   hop lease covers it (a port `connect()` would not prefer either); with no
   dialled instance to validate against, an `asg:`/`param:` target is resolved from the row and the crew is
   minted for on the instance the resolver names now, as `connect()` does, and
   then rebuilt there. That resume happens only while the
   manager's outage window for the crew is still open, and the row is read again
   under the lock when the backoff ends: `was_connected` must still hold and the
   crew must be neither `disabled` nor `cloud_stopped` (the startup revive's own
   skip), so a Disconnect in between stops it, and a newer connect that is live
   wins. The outage window opens at the child's exit, so a connect that fails
   during the first backoff is covered the same way. A disconnect and `shutdown()`
   close the window (`shutdown()` also marks the manager shut down before its
   first stop, which the exit seam, `_retry_recovery` and a recovery's phase 1
   read, and ends the generation of every instance with a recovery in flight, not
   only of the tracked tunnels, so a recovery running from the row cannot install
   after cleanup). A CHAINED crew is never run from the row: `connect()` refuses
   a chained forward on its cycle guard and its far-end identity check, which
   self-heal does not run, so a rebuild from the row would store the carried token
   on an unverified hop; such a crew is left to the next connect, and the
   exit-seam self-heal of a tracked chained tunnel is unchanged. Out of this: the
   pane's rebuild Retry (`?rebuild=1`) tears a tracked tunnel down and closes the
   window with it, and the startup revive is unchanged.
5. **Proactive token refresh.** A per-instance loop re-mints the token at
   `DEFAULT_TOKEN_REFRESH_FRACTION` (0.8) of its TTL, ahead of the 20h cap. The
   frontend mirrors the same 0.8 threshold, comparing `token_ttl_remaining` with
   the status field `token_ttl_total` (the minted token's full TTL), and skips
   the *active* pane, so a reload never interrupts the pane in use.
   A teardown or reconfiguration cancels the loop and awaits its unwinding
   before the coordinates change (`_cancel_token_refresh_and_wait`); a loop
   that is already done is not awaited, since CPython 3.14's `asyncio.gather`
   refuses a finished task created on an earlier, closed event loop.
6. **Stored-token liveness probe.** A token can go stale while the tunnel stays
   CONNECTED (a failed self-heal re-mint, or a remote `kirocrew restart` that
   invalidates tokens). An iframe loaded with a stale token gets a
   server-rendered 403, so the SPA never boots to fire the reactive
   `mc-auth-expired` recovery. `connect` therefore probes
   `GET /api/status?token=...` over the *existing* forward (no SSH,
   `DEFAULT_TOKEN_PROBE_TIMEOUT_SECS` = 2s) and is deny-by-default: anything
   short of a 2xx forces a fresh mint, and if that mint also fails the response
   is a clean 502 rather than a token the gateway cannot stand behind. Its
   `error` says the token could not be confirmed or re-minted and to check that
   the remote gateway is running: the token may have hours left, and a stopped
   remote gateway is the usual cause. The manager keeps the failed mint's own
   error (`last_refresh_error`, from the failure until the next re-mint starts
   or the crew disconnects), and the answer appends it in parentheses
   (`handlers_instances_remint.py`), cut to `_REFRESH_ERROR_MAX_CHARS` with
   both ends kept, so ssh's own last line survives a verbose log. A mint
   that ssh itself failed (exit 255) with ssh's own refusal in stderr,
   `Permission denied (<methods>)`, which an expired certificate also ends in,
   is a refused sign-in (`SshAuthRefusedError`). The App Registry's clone
   diagnostics read that line with the same matcher,
   `kiro_crew/ssh_auth_refusal.py`. The answer says the host
   refused the SSH key or certificate and carries `code: ssh_auth_refused`.
   This is the case where the tunnel still reads connected, because the live
   forwarder keeps the session it opened before the credential stopped being
   accepted. A `Permission denied` with no method list (a ProxyCommand that
   could not run, `(os error 13)`), a remote command's own `Permission denied`
   (exit 126) and a stray `publickey` in a verbose log are not read as a refused
   sign-in. `refresh-token`
   answers a failed mint the same way, with `code: ssh_auth_refused` or
   `instance_token_refresh_failed`.
7. **Diagnose / restart.** `?diagnose=1` runs the probe ladder on demand;
   `POST .../restart` runs `kirocrew restart` on the **remote** over SSH
   (itself service-aware), after which the local probe detects the bounce and
   self-heals.

**Startup revive.** When the feature is on, the startup hook reconnects every
instance with `was_connected` set, serially (so they do not contend for allocated
forward ports) and each wrapped, so one unreachable host neither aborts the rest
nor crashes startup. It runs as a background task rather than awaited, because
`on_startup` fires *before* the HTTP port is bound and serial SSH connects would
delay the bind past the desktop app's gateway-wait window. The crews that fail are
tried again in later passes, up to `instances.max_recovery_attempts` passes in all,
with a wait between passes that doubles from 1 s up to
`instances.recover_backoff_max_secs` (1, 2, 4, 8, 16, 30 and 30 s at the defaults,
about 90 s in all). A cause that clears on its own shortly after the gateway starts,
such as an SSH agent or a short-lived SSH certificate that is not in place yet, then
needs no click. Each pass reaches every crew still failing before the next wait, so
one down host holds up no other. The attempt cap and the wait cap are the
self-heal's, passed in by the startup hook from the config; nothing new is
configured. Unlike the self-heal, the revive does not try again later in the hour:
it stops after its last pass. The retry is a loop over
`connect()` here, not the manager's from-row self-heal: that one runs only inside
the outage window a dropped tunnel opens, rebuilds on the row's recorded port and
never runs for a chained crew. A crew at startup has no such window and may have no
recorded port, and `connect()` runs the cycle guard and far-end check that a
chained crew needs. Every revive connect passes `only_if_intended`, which reads
`was_connected` under the manager lock that `disconnect` clears it under, and a
crew whose intent is clear spawns nothing and is not tried again. The revive's list
is older than a Disconnect that lands while another crew's connect holds the lock,
and a successful connect writes the intent back, so a check made before the lock
could undo that Disconnect. A crew removed, disabled or cloud-stopped since the
revive began raises in `connect()` and is not tried again. A crew still failing
after the last pass leaves `was_connected` true and keeps the failure reason, so
the entry persists showing why it is down and its Retry reconnects it. A crew
whose `disabled` or `cloud_stopped` flag is set is skipped with its
`was_connected` intact, and one chained behind a disabled crew is refused by
`connect()` and spawns nothing. A gateway restart or stop that lands mid-revive,
a backoff wait included, stops it at the next instance, with every remaining
`was_connected` left set: the restart's pre-exec seam and the stop's cleanup hook
have already torn the tunnels down, so one connected after that would outlive the
gateway. The boot close sweep of remote dispatch runs after the last pass, not the
first, so a crew that comes back on a retry is swept too.

**The same supervisor without a gateway: `kirocrew desktop tunnel`.** The desktop
app's client-only mode runs no local gateway, so nothing above is running there,
yet its window reaches a remote crew through exactly this kind of forward.
`instances/tunnel_keeper.py` runs `_SshTunnel` (readiness wait, zombie probe, exit
classification) and `_recover_backoff_secs` on their own, for one fixed port pair,
and the desktop app spawns it when a crew's `remoteHosts` entry carries
`manageTunnel: true`, or, with the local gateway off, when a launch finds nothing
answering the crew's port and nothing listening on it (so no forward of the user's
own is taken over). A save of the crew that leaves the option unticked ends that
launch's forward. The Add/Edit Remote Crew forms open ticked for a crew being
added. It deliberately takes none of the manager's registry, token
minting or hop leases: the app fetches its own token over SSH. A connect resets the
backoff, so a laptop waking from sleep reconnects within seconds, and the app also
bounces the keeper on the OS resume event. It stops, always, when stdin
closes, so the forward cannot outlive the app. Windows is not offered, for the same
reason the ssh transport above is not.

**Remote Crew panes through the desktop keeper.** In that mode the dashboard is the
remote gateway, and each pane it frames loads `http://localhost:<local_port>/`, where
`<local_port>` is the forward the remote gateway opened on ITS OWN machine (above).
Every `connected` check runs there too, so without more the pane times out on the
laptop and Retry only moves it to another port the laptop lacks as well. The keeper
therefore also holds pane forwards: a `forward <port>` line on its stdin starts
`127.0.0.1:<port> -> <crew host>:<port>` with the same supervisor and backoff
(`PaneForwards`), `drop <port>` tears it down, and each reports
`tunnel: pane <port> connected`, `... down (...); retrying in Ns` or
`... refused (...)` on stdout. The dashboard's own port, a port outside 1..65535
and a request past `MAX_PANE_FORWARDS` (32) are refused. The app asks for the union of
the warm pane ports its windows on the launch port show
(`window.remoteCrewPaneAPI.forwardPorts`, admitted only from a top frame on that
port's dashboard origin), drops a port no window shows any more, and asks every
keeper it starts, a replacement or the first one after the crew opts in, for every
port still shown. `InstancesViewport` mounts a
pane's frame, and arms its load watchdog, only once its forward has been tried
(`lib/paneForward.ts`); a forward that is refused or never comes up within
`PANE_FORWARD_WAIT_MS` (20s) loads anyway, so the watchdog and the port probe explain
it as before. A browser over a hand-run `ssh -L` gets no such help: the pane's
unreachable-port panel names the port to forward, its own alone.

**The pane's credential names the page's port.** A crew's CSP admits as frame
ancestor only the port its token's `embed_parent_port` claim names (§17.3), and the
remote gateway mints every token it keeps with its OWN port, while the keeper may
serve the page on another (`--local-port` differs from `--remote-port` when the
laptop's port is taken). So every warm-writer passes the token through
`lib/paneCredential.ts` before the warm entry is written, the connect paths in
`connectInstanceInto` and the re-mints (proactive refresh and `mc-auth-expired`)
alike. A token whose claim is the page's own port (`window.location.port`), or that
names none, is used as it is with no further request. Otherwise the page asks
`POST /api/instances/{id}/embed-token` with its own port and `own_page: true`, and
frames the answer's token on the answer's port. That route stores nothing, so the
gateway's own credential for the crew keeps its own port; it records the hop lease
any lent credential gets, the lifetime is the capped lent one (`LENT_HOP_TTL_CAP`),
and the crew's frame-ancestors still name exactly one port's loopback origins. For a
crew the gateway reaches through a parent, `own_page` has the parent mint it for the
page's port (§17.3). A mint that fails is a failed connect: no warm entry is written and
the pane's panel shows the gateway's reason. The decision rests on the two ports,
never on the desktop bridge, so a plain browser over a hand-run forward on another
port gets it too.

---

## 5. Configuration

### 5.1 `instances.*` config keys

Transport defaults and bounds live in `kiro_crew.instances.constants` and are
referenced from `InstancesConfig`, so the documented values and runtime policy
cannot drift.

| Key | Default | Meaning |
|-----|---------|---------|
| `instances.enabled` | `true` | Primary switch, read at gateway startup; `false` turns the feature off. Also gates the CSP `frame-src` `*.localhost` extension. |
| `instances.crew_reads_enabled` | `false` | Lets the **agent** read another crew's sessions through the `crew=` scope of the three session read tools (§18). A second opt-in on top of `enabled`, off by default because a peer's transcripts enter the agent's context as untrusted text. Read per call by the gateway route's gate (no restart); off, every crew read answers `403 crew_reads_disabled` before any caller is resolved or any peer is reached. The tools themselves are unchanged; only the `crew=` argument is refused. |
| `instances.pane_relay` | `false` | Serves a remote crew's pane through the hub's own origin instead of the loopback forward port, for a hub reached over an HTTPS tunnel or Tailscale Serve (RFC `rfc-remote-crew-pane-relay`), or a pod dashboard on its own link host (`canLoadPaneDirectly` in `website/src/lib/tunnelOrigin.ts`: a crew's gateway refuses that name). A front that signs in every request by its own cookie (an SSO-gated tunnel, an authenticating proxy) refuses the relayed pane's sub-requests, which its opaque origin sends with no cookie and `Origin: null`. While a remote tab is active on a non-loopback origin the viewport sends one `GET /api/health` with `credentials: 'omit'` and `redirect: 'manual'` (`website/src/api/signInFront.ts`): a 401, a 403 or an opaque redirect reads as such a front, and then the non-loopback card and a relayed pane's load watchdog name the localhost route instead of the relay steps or the generic text; a 2xx carrying `ok: true`, or any other answer, keeps the card as it is, and the watchdog adds a conditional hint to its generic text. Nothing about the relay, the capability or the CSP changes with the answer. Read per call by the mint and relay routes (no restart). Off: `POST /api/instances/{id}/pane-relay` answers `403 pane_relay_disabled`, no capability is minted, and the relay route (`* /instance-pane/{tail}`) answers `404` — so turning it off leaves the loopback pane path unchanged. On: a non-loopback dashboard mints a capability and loads the pane from `/instance-pane/<capability>/` under the hub origin; the relay forwards each request on the manager-held remote session, gated by the route-class allowlist (every route the dashboard SPA calls, read by `test/pane_spa_call_sites.py` and pinned by `test_every_spa_call_site_is_classified`, minus the credential-minting and owner-equivalent routes in `_DENY_CREDENTIAL`, which include the remote terminal (`/api/ws/terminal/{session_id}`, `POST /api/terminal/external`) because its unsandboxed shell could mint an owner credential that outlives the capability, every route that defines, installs or starts a process the remote runs outside the agent's tool gate for the same reason (a custom or installed MCP server, an MCP apply or gateway launch, an agent spec or plugin, a script hook or its test run, a cron job, an app install, update or enable and the registries apps install from, and the KAS bundle, browser and Feishu SDK downloads; including the whole installed agent config write (`PUT /api/agent/config`); turning an existing definition on or off stays allowed), every route the Kiro relay holds local (`kiro_relay.limits.is_local_credential_path`: an external app registration, which returns the app secret, and the relay viewer, which uses the remote's own Kiro sign-in; pinned by `test_no_route_the_kiro_relay_holds_local_is_relayable`), every write outside the chat-use scopes (`_RELAYED_WRITE_SCOPES`: chats, approvals, questions, cards, guides, notifications, the sandbox-document and artifact-download stashes, artifact comments, chat attachments (`POST /api/upload/file`), read-aloud playback (`/api/voice/synthesize`, `/api/voice/cancel`), an MCP App's message and tool callbacks (`/api/mcp-apps/message`, `/api/mcp-apps/call`), sessions and feedback, minus `_RELAYED_WRITE_EXCLUDED`: a chat's environment and its file, a session import, a chat's workspace or project root, auto-approve mode, approve-for-me and the all-session approval mode (`/api/chat/mode`), binding a chat to a Slack or other channel (`slack-link`, `mirror-link`), a push subscription and a sessions restart; plus `_RELAYED_WRITE_EXACT`: a Bot's chat thread, its greeting and its fresh start, `/api/members/{slug}/thread`, `/greet`, `/fresh-start`), because a file write, a setting or an install reached by a route nobody listed would turn the capability into durable control of the remote (`_DENY_OWNER_WRITE`, pinned by `test_a_relayed_pane_keeps_only_chat_writes`), the stored script-hook and cron-script reads (`GET /api/hooks`, `GET /api/kiro-hooks`, `GET /api/crons/{job_id}/script`, and a chat environment's workspace browser `GET /api/chat/slots/{slot}/environment/browse`, which run no credential scan), and the unscanned raw download (`GET /api/file-download`) the credential-redaction switch (`PUT /api/security/credential-redaction`) and the installed agent config read (`GET /api/agent/config`, whose MCP env and headers are returned as stored), the MCP server and agent-spec reads whose command arguments and URLs are returned as stored (`GET /api/mcp`, `GET /api/mcp/custom/{name}`, `GET|POST /api/mcp/probe`, `POST /api/mcp/probe/{name}`, `GET /api/agents/detail/{name}`) and the portability export (`GET /api/portability/export`, workspace files and agent templates unredacted), any of which would hand a project file's live credential to a capability holder; a route the SPA does not call stays denied), a fail-closed Origin/CSRF check and `Cache-Control: no-store`, rebasing the remote shell's root-absolute bootstrap refs under the capability prefix so the pane boots. A document other than the SPA's own is never served under the pane capability: a model-written document the pane loads (`sandbox-doc/<id>/<token>`, `api/artifact-downloads/<id>`), and any other GET the browser marks with a document `Sec-Fetch-Dest` (`document`, `iframe`, `frame`, `object`, `embed`; an SVG opened from `file-raw`, a theme page), the relay answers with a `302` to `/instance-doc/<doc-capability>/<path>` (`instance_pane_doc_relay`), whose capability (`instance_pane_doc_capability`, 5 minutes, held by the pane store) is bound to that one path and query, GET, and the pane capability's forward, peer and own liveness, so it reaches no `/api` route, no WebSocket and no other document. One widening: the doc capability of a theme page (`api/theme/<slug>/overlay/<id>`, `.../topbar/<mode>`) also serves that theme's own `api/theme/<slug>/assets/` folder, because the page's CSP plays media from it by a relative URL that resolves under the doc prefix; theme assets are inert data under the remote's no-script CSP. An installed app's static UI bundle and art (`/apps/{name}/ui/{path}`, `/apps/{name}/art/{path}`), which the SPA loads by URL rather than through a `fetch` call site, are allowed on the pane capability, as are a downloaded feature clip (`/feature-videos/{release}/{name}`) and the shell's icons (`/logo.png`, `/favicon.ico`); the app's own backend (`/apps/{name}/api/...`) stays denied. That route keeps the remote's own document CSP minus `frame-ancestors`, always with an opaque `sandbox` (no `allow-same-origin`), sends no `Access-Control-Allow-Origin`, and every relay response carries `Referrer-Policy: no-referrer`, so neither a document's URL nor its referrer holds the pane capability. The SPA side keeps the same rule: an MCP App is never rendered inline from `srcdoc` (which would inherit the pane's URL) but stashed through `useSandboxDoc` and loaded by its `/sandbox-doc/` URL in every pane, so in a relayed pane it too lands under a doc capability; a refused or stalled stash shows an error notice with a Retry that mints a fresh URL. The stash keeps what the app's frame grants (`mcp_app`: its sanitized connect and base-uri origins, form submission) and carries the dashboard's own CSP as a second policy, so the relayed app reaches what the same app reaches in a direct pane; the doc relay keeps every policy of such a header. A worker the relayed SPA starts from a root-absolute build URL (`/assets/x.worker.js`) is rebased under the capability prefix by the shim (`relayWorkerHref`), so it loads from the remote, not the hub. The SPA's error journal and every "Ask the agent" prompt scrub the capability segment (`redactSecrets` in `utils/errorReport.ts` masks `/instance-pane/<cap>/` and `/instance-doc/<cap>/`, and the journal's endpoint and route pass through it too), so a report from a relayed pane never hands the live capability to the agent or the chat history. Every request the relay forwards also carries `X-Kirocrew-Pane-Relay` (`instance_pane_marker.PANE_RELAY_MARKER`), which the peer forwards and the remote's `owner_view_for_request` reads as no owner view, so a relayed pane's file reads stay credential-redacted even when the remote owner turned the switch off (the marker can only take that bypass away). The relay itself also runs the credential redaction over every relayed text, JSON and XML body (`text/*`, `application/json`, `application/xml`, `+json`, `+xml` such as an SVG; the pass runs off the event loop; not binary bodies, not `text/event-stream` or NDJSON streams), on the pane and the doc relay alike, whatever the remote handler did (`instance_pane_body_redaction`): the body is buffered up to 8 MiB (`SCAN_MAX_BYTES`) and a larger one is refused `502 relay_body_too_large`, and every partial (`206`) body of a scanned type is refused without being read (`502`, `relay_range_scanned` on the pane relay), since a slice can split a credential so the pass sees neither half, and a masked slice would no longer match its `Content-Range`; a binary `206` (media) still streams through. A request body over 1 MiB, or of unknown length, is streamed to the remote (`_relay_request_body`) rather than read whole, re-checking its capability every 15 s and once more before its last byte, so an upload cannot finish after the capability lapsed, so a chat upload past the hub's `client_max_size` reaches the remote, whose own limit applies; `proxy_request` refuses a streamed body together with `remint_on_auth_failure`, whose retry would resend it. The hub's service worker never intercepts `/instance-pane/` or `/instance-doc/`, so its cached shell cannot stand in for a relay response, and the relayed pane's frame carries the relay CSP's own `sandbox` grants as its `sandbox` attribute (`RELAY_PANE_SANDBOX`, pinned to `pane_csp`), so a response without its CSP still cannot run on the hub origin. The dashboard's shared header middleware (`_apply_security_headers`) adds no `frame-ancestors` policy and no `X-Frame-Options` to a response under `/instance-pane/` or `/instance-doc/` whose handler set its own CSP, because a frame nested in the relayed pane (onboarding's look preview) has the opaque pane as an ancestor, which `'self'` cannot match. The response headers the SPA reads (`X-Truncated` and the rest of `_APP_RESPONSE_HEADERS`) are forwarded and named in `Access-Control-Expose-Headers`, since an opaque pane's fetch is cross-origin and sees no other header. The request headers the SPA writes are all admitted by the pane's preflight and forwarded to the peer (`_APP_REQUEST_HEADERS`, `_CALLER_FORWARDABLE_HEADERS`; a test reads every `X-...` header the SPA sets), and the CSP's prefix origin takes one scheme from `is_https_request`, so a proxy chain's `X-Forwarded-Proto: https, http` cannot split the policy. The CSP names that prefix under the request's `Host` and, when it differs, under the `dashboard.url` origin (`_prefix_origins`; an international host in its `xn--` form, and only while the live `allowed_origins` holds the origin, so one that governance withdraws is no longer named), so a proxy that sends `Host: localhost:<port>` still gets a policy for the address the browser is on; `X-Forwarded-Host` is never read for it. A relayed stylesheet's root-absolute `url(/...)` references are rebased under the prefix (`rewrite_pane_css`), since the browser resolves them outside the SPA's URL shims. A non-shell response the pane does load under its capability also carries the remote's own CSP as a second policy (a comma-separated value, enforced together, so the stricter wins). A nested client-side route with no server route (a popout, `popout/chat/<slot>`) is the SPA shell, by the same rule as the SPA fallback (`token_auth_paths.is_spa_shell_path`), and is served and rewritten as the shell. Every relayed HTTP body and WebSocket re-checks its capability every 15 s (`stream_while_authorized`, `_pump_websocket`) and closes once it stops validating; both validators (`_valid_capability`, `_valid_doc`) also read `instances.pane_relay`, so turning it off closes relays already open. The mint and renew answers carry `forward_generation`; the dashboard compares it with the instance list's `connected_at`, and a loaded pane is never given a new capability on its own: a rebuilt forward, a lapsed capability or the one-hour hard deadline shows a Reconnect bar instead of navigating the pane, so unsent text is not lost unasked, and a failed renewal is simply retried. No writer drops a loaded pane's capability: a writer that knows nothing of the relay (a token refresh, an auto-reconnect, a connect on a new port) hands `setWarm` a bare `{port, token}`, the relay fields carry over unless the writer names them, a moved port raises the Reconnect bar, and a relayed pane's load key ignores port and token. An `mc-auth-expired` from a relayed pane is the manager-held token going stale (a dead capability answers 404), so it takes the same bounded re-mint (`MAX_REACTIVE_REMINTS`) as a direct pane, with no reload. A relayed pane's load watchdog arms when its capability lands, so a relay error page that never announces readiness reaches the load-error panel and its Retry. A refused mint (for example `pane_relay_remote_unsupported`) is shown with its reason and a Retry, not the localhost-only card, and is not re-asked on its own; its "Ask the agent" returns to Local (`onHandoff`), since the card covers the chat the hand-off opens. The load-error panel's Retry is the person starting over, so once its connect (which may rebuild the forward) succeeds, a relayed pane's capability is dropped and a new one is minted for the forward now in place. The mint also requires the remote's version (`peer_version`, the gate that fences remote execution) to name the hub's release: equal to the hub's, or one side the desktop build's `X.Y.Z-<label>.N` and the other the `X.Y.ZrcN` that `release.yml` stamps into that release's CLI wheel (`apps/version.same_release`). It answers `409 pane_relay_remote_unsupported` otherwise, because the pane runs the remote's own bundle. The relay injects the built shim (served at `/vendor/opaque-origin-shim.js`) as the shell's first `<head>` script (`_inject_opaque_shim`); it is built from `lib/opaqueOriginShim.ts` by the `opaque-origin-shim-asset` Vite plugin outside the app bundle, so only a relayed pane loads it. It gives the opaque pane safe stand-ins for every Web API that throws there (probed in Chromium, top level and framed): in-memory `localStorage`/`sessionStorage`, an IndexedDB `open` that fails asynchronously, empty Cache Storage, a service-worker container with no worker, an http(s) `Worker` started through an opaque loader (a `data:` module importing it, or a `blob:` classic worker running `importScripts`), an empty `document.cookie`, immediate Locks, a zero `navigator.storage` estimate, and a `BroadcastChannel` that never throws. It runs only when `self.origin === 'null'`. Every pane-to-host bridge of a relayed pane (notifications, unread counts, the last chat, scroll and cursor relays, image copy) posts to the hub origin its host model came from (`relayHubOrigin.relayedHostOrigin`, recorded by `hostRelay`), since a relayed pane has no referrer and no loopback hub, and the hub posts a deep link to a relayed pane's own window with `'*'`. Known limit: microphone and camera capture are refused in the opaque pane, so dictation and QR scanning do not work there (its composer shows no mic, and a push-to-talk key starts nothing), and a relayed pane has no terminal. The warm-set evictions drop a relayed pane last, since its opaque document keeps unsent drafts only in its own memory: a re-warmable pane goes first, and a set of only relayed panes still keeps its cap. A relayed pane's terminal shows that it is not available there instead of dialling a socket the relay refuses. A mint's `pane_slot` is at most `PANE_SLOT_MAX_CHARS` (512) characters (`400 pane_slot_too_long`). The capability store holds at most `CAPABILITY_MAX_LIVE` (64) live capabilities, dropping the oldest past it; the dashboard reserves only its app slot at boot (`instance_pane_store_slot`), and the store, the mint and renew handlers and the relay are imported and built on first use, so a gateway with the relay off loads none of them. A relayed pane answers an approval one call at a time: the remote's three approval routes (`/api/chat/slots/{slot}/approve`, the crew-worker approve and the channel-agent approve) refuse any answer that leaves a standing grant (trust, always allow, yolo) with `403 relayed_pane_one_call_only` when the request carries the relay marker (`instance_pane_marker.refuses_standing_approval`). The remote's folder create and update refuse, for a relayed request, the fields that decide what the remote runs (`project_dir`, `steering_dirs`, `default_agent`, `default_destination_crew`, `default_prompt`, `chat_expiry_hours`; `403 relayed_pane_folder_field`), and a relayed chat create ignores `project`. The mint also requires the remote's `/api/version` to advertise `pane_relay_protocol` equal to this build's (`instance_pane_marker.PANE_RELAY_PROTOCOL`), so a remote that reports the same package version without enforcing these restrictions is refused (`409 pane_relay_remote_unsupported`). The needs-a-local-address card shows the `kirocrew config set instances.pane_relay true` command with its copy button (`ConfigSetCommandRow`); in a pod it is `kirocrew pod exec <pod> -- config set ...`, from the `pod` name `GET /api/instances` serves, since a plain `config set` changes the main install. For a POSIX pod with a custom root or registry, `pod_paths` supplies the launcher and the `KIROCREW_POD_ROOT` and `KIROCREW_POD_ENV_DIR` overrides for that command. It is read-only in the Settings card (set through `config set` / the config file), like `instances.crew_reads_enabled`. Each capability is bounded on top of its lifetime and peer pin (`instance_pane_bounds`): a burst of 300 requests with 20 a second earned back (a document the capability hands to `/instance-doc/` spends from the same bucket on each request, after that route's own checks, and past it gets a plain `429` with `Retry-After: 1`), and 8 WebSockets open at once. Past either the relay answers `429` with `Retry-After: 1`, exposed to the pane, with a body that names no `error`, so the dashboard reads an HTTP one as a throttle and re-sends a read, or a write it counts as safe to repeat, after a short wait, after the capability, path, route and Origin checks, so an unknown capability still gets the plain `404` and a request those checks refuse keeps its own answer and spends nothing; the pane's CORS preflight is answered without spending a request, and the upstream WebSocket handshake has a 30-second deadline so a stalled one gives its socket back; a refused socket is audited (`pane_relay_ws` `denied`), the first request past the bucket is audited (`pane_relay_serve` or `pane_relay_doc_serve` `denied`, `rate bound`) and the rest of that spell only logged at debug, until the bucket admits a request again, so a flood past the bucket writes no audit line per request. |
| `instances.warm_set_cap` | `0` (automatic) | Max remote Crews kept warm at once, SSH and relay together, the most recently opened first (bounds memory and connections; each warm Crew is a full dashboard SPA). `0` is 5; an explicit value is honoured exactly. Negative values fall back to automatic. |
| `instances.default_destination` | `""` | Instance id that **Send a copy to** lists first and marks as the default (§14). Served with `GET /api/instances`; resolved against the registry only when the menu renders, so an id naming no registered crew marks nothing. A folder's `default_destination_crew` overrides it. |
| `instances.tunnel_base_port` | `7778` | First local loopback port the allocator hands out. Out-of-range values fall back to the default. |
| `instances.ssh_compression` | `true` | Add `-C` to the tunnel argv. See §5.2. |
| `instances.connect_timeout_secs` | unset (SSH `15.0`, SSM `25.0`) | How long (secs) to wait for the local forward port to accept connections before declaring a connect attempt failed. Hosts behind a ProxyCommand or jump host need longer (the proxy handshake runs before ssh begins the forward). An explicit value applies to both transports, including a value equal to either transport's default. Values below 1 fall back to the transport defaults; values above 120 are clamped to 120. |
| `instances.mint_timeout_secs` | unset (SSH `30.0`, SSM `90.0`) | How long (secs) to wait for the remote `kirocrew token` mint before failing a connect. The mint rides the same ssh transport as the tunnel, so a host behind a ProxyCommand or jump host pays the proxy handshake here too (the connect flow spawns two proxy-bound ssh children: `connect_timeout_secs` budgets the first, this budgets the second). An explicit value applies to both transports, including a value equal to either transport's default — size it for the slowest transport in use. Values below 10 fall back to the transport defaults; values above 120 are clamped with a warning. |
| `instances.max_recovery_attempts` | `8` | Consecutive self-heal attempts before the tunnel is left disconnected. Below 1 falls back to the default; above `MAX_RECOVERY_ATTEMPTS_CEILING` (100) is clamped with a warning, so a pathological setting cannot turn bounded self-heal into a near-infinite retry loop. |
| `instances.recover_backoff_max_secs` | `30.0` | Cap on the per-attempt backoff. Non-positive falls back to the default; above `RECOVER_BACKOFF_MAX_CEILING_SECS` (300) is clamped, bounding the worst-case wall-clock recovery window. |
| `instances.probe_failure_threshold` | `3` | Consecutive health-probe failures before a non-forwarding tunnel is torn down. Below 1 falls back to the default. |
| `instances.managed_env_endpoint` | `""` | HTTPS base URL of the Kiro managed-environment service (`kiro_crew.managed_env`); plain `http://` only to a loopback host. Read only while the `crew_client` feature preview is on, so never on an LTS build (`managed_env/settings.read_settings`). Empty or malformed, every call raises `SettingsMissing`, which names the key. The `/api/managed-environments/*` routes (`managed_env/routes.py`) call it, and Remote Crew's launch form and row actions call those routes. The launch form also lists the person's environments another client made (Kiro web, the IDE, another Crew); Add posts `/api/managed-environments/<id>/adopt`, which records the id in the lane's added-ids file beside its ledger (mode 0600, `managed_env/guard.py`) only when a fresh List for the current sign-in shows it, then writes the crew row. An added id takes Stop, Resume and Connect, never Delete; under a different sign-in id it is usable again only after a live List under the current sign-in shows it. |

```bash
kirocrew config set instances.warm_set_cap 3
kirocrew config set instances.ssh_compression false
kirocrew config set instances.connect_timeout_secs 45
kirocrew config set instances.mint_timeout_secs 60
```

`instances.warm_set_cap` is also set in **Settings → Remote Crew → Settings**
("Crews kept loaded"): a stepper for 1..20 and **Use automatic** for 0. Below
it, in the desktop app, a read-only row shows how many remote Crews are loaded
and their memory and CPU (`remote-crew:usage`, `website/electron/remote-crew-usage.js`).
A pane Chromium hosts in the main window's own process is counted but not
measured, and the row says so.

Constants that are **not** user-configurable: the probe interval (10s), the
end-to-end health-probe timeout (`DEFAULT_PROBE_HEALTH_TIMEOUT_SECS`, 4s), the
token refresh fraction (0.8), and the stored-token probe timeout (2s).

**Which of these a config write reaches (`SshTunnelManager.apply_config`).** The
manager registers `live.watch_section(self, "instances", method="apply_config",
fail_closed=False)` in its own `__init__` — `method` because the `reconfigure`
name is already taken here, and `fail_closed=False` because the section carries
no authorization, so a degraded document's defaults are the right answer. A config
write pushes `connect_timeout_secs`, `mint_timeout_secs`, `ssh_compression`,
`max_recovery_attempts`, `recover_backoff_max_secs` and `probe_failure_threshold`
onto the running manager. Every one of those is consulted per operation — per
connect, per mint, per recovery attempt — so pushing it is a genuine hot apply
rather than a value that only mattered at construction. The probe threshold is
additionally propagated into the tunnels ALREADY running: each one copied it when
it was built, and would otherwise keep tearing itself down on the old count. The
push is an attribute set on the live tunnel, not a restart, because the threshold
is compared against a running counter — so the new value takes effect on the next
probe without dropping a healthy forward.

`tunnel_base_port` is deliberately left alone. The allocator has already handed out
ports from the old base and live tunnels hold them, so moving the base mid-flight
would only fragment the range; it applies to a manager built after the change.
`instances.enabled` stays a startup read (§1), and `warm_set_cap` is applied by the
warm table rather than here.

`apply_config` is not `reconfigure`: the latter is the per-instance edit barrier
described under `PATCH /api/instances/{id}`, which tears one tunnel down and
rewrites its coordinates under the manager lock. They share no code.

### 5.2 `instances.ssh_compression`

Adds `-C` (zlib transport compression) to the supervised `ssh -N -L` argv. It is
on by default, and the reasoning is specific to what travels over this one
forwarded stream: the *entire* remote dashboard, meaning the SPA bundle on first
connect plus every subsequent API and WebSocket frame. That payload is
JS/HTML/JSON, which compresses well, and the gateway does **not** gzip its HTTP
responses, so `-C` is the only compression anywhere in the path and nothing is
double-compressed. The dominant deployment is a dedicated remote gateway host
reached over a higher-latency link, where spending remote CPU to save bandwidth
is the right trade. On a fast or local link the CPU cost can outweigh the
bandwidth win, which is why it stays tunable.

The flag is held on the `SshTunnelManager` and re-read from config on every write
(§5.1), but each `_SshTunnel` copies it into its argv when the child is spawned, so
a change applies to tunnels built AFTER it — a live forward keeps the setting it
started with until it reconnects. Only the *tunnel* argv is affected. The
token-mint and diagnostics `ssh` invocations do not compress (they are single short
commands, so there is nothing to gain).

### 5.3 Registry file

`~/.kiro/crew/instances.json`, one record per instance:

```
id, name, ssh_host, remote_port (default 5476), local_port (0 = unallocated),
ttl (default "20h"), remote_bin, was_connected, forwarder_pid (0 = none),
forwarder_start ("" = unknown), forwarder_sig ("" = unsigned),
forwarder_argv_sig ("" = not recorded), disabled (false = on),
cloud_stopped (true = its EC2 instance was stopped from the panel)
```

That is the SSH core; the SSM fields are in §13, `provisioner_id` in §8, and the
`via_*` chain fields in §17.

plus a top-level `last_active_id`. `id` is a slug (`^[a-z0-9][a-z0-9-]{0,62}\Z`)
derived from `name` when not given, with a numeric suffix on collision. The file
holds **connection coordinates only**: no credentials or tokens are ever written
there. Every anchored validator in this package ends with `\Z`, never `$`: Python's `$` also matches just before a trailing newline, so a `"20h\n"` would pass a `$`-anchored check and then reach an ssh/ssm argument list carrying an embedded newline. `ttl` is validated against the SAME bound the token minters enforce
(`^[1-9][0-9]{0,3}[hm]\Z`): a value this layer accepted but they rejected would
persist and then fail at the next connect, blaming the tunnel for a bad edit.

Two persisted hints drive lazy reconnect:

- `was_connected` is sticky "connection intent". It is set when a tunnel opens
  and cleared **only** on an explicit user disconnect, deliberately surviving
  gateway shutdown and a failed auto-revive, so the frontend keeps the entry in an
  error / click-to-reconnect state instead of dropping it. It is also what the
  frontend keys entry visibility on (`was_connected || connected || warm`).
  A crew whose `disabled` flag is set, or one chained behind such a crew, gets no
  entry even with `was_connected` kept: `connect()` refuses it, so it has no pane,
  and a kept row would show that refusal as a tunnel error. It reads Off in
  Settings -> Remote Crew, where it is turned back on.
- `last_active_id` records the instance most recently connected to. `connect()`
  writes it and `remove()` clears it, and any value that no longer resolves to a
  live record is dropped on the next write. Nothing in the gateway reads it:
  startup revive keys on `was_connected` and revives *every* intended instance,
  not just one, and the active pane is frontend state. `get_last_active()` is the
  only reader and has no production caller.

An in-place restart tears the tunnels down before it execs. The dashboard
restart (`dashboard/handlers/updates_apply.py::_restart_gateway`, the only in-app
restart) replaces the image
with `os.execv`, which skips the cleanup hook that runs `shutdown()`. The exec
keeps the pid, so a forwarder left running would still name the gateway as its
live parent: the orphan reclaim below refuses it and the allocator routes around
its port for the life of the process. So the instances startup hook in
`_register_instances_hooks` (`dashboard/server_runtime/instances_lifecycle.py`)
registers `shutdown()` with the pre-exec seam
(`pre_exec_stops.register_pre_exec_stop`) when it creates the manager, and its
cleanup hook unregisters it once its own `shutdown()` has returned, so a hook
the graceful shutdown's bound cancels mid-teardown leaves it for the gateway's
exit path, which runs the seam before its `os._exit`. `shutdown()` drops each
tunnel from the manager only after that tunnel's `stop()` returns, so the exit
path's run reaches a tunnel the cut left mid-stop. The restart calls `run_pre_exec_stops()` once,
after the sessions close and the MCP broker stops. The seam runs every
registered stop concurrently under one 10 s bound and never raises, because the
sessions are already closed and a wedged child must not strand the restart. The
teardown must not block the event loop while it runs, or the bound could not
fire: an SSM forwarder's tree kill is awaited through
`platform_compat.kill_process_tree_async`, which runs Windows' `taskkill /T` off
the loop, and the synchronous form is kept only for the orphan reclaim, which
already runs in a worker thread. `shutdown()` keeps the hints above and the hop
leases, so the new image's startup revive re-takes the lent hop ports and
reconnects each intended instance on its recorded port. A refused or deferred
restart returns before the seam runs and leaves the tunnels up.

The HTTP server keeps serving between the seam and the exec, and a forwarder
started in that window would outlive the exec like the ones the seam just
stopped. `_restart_gateway` holds `state._gateway_restart_in_progress` from before any
teardown work until the exec returns or is refused. The two routes that start a
tunnel read it. `POST /api/instances/{id}/connect` answers `409` with
`code: restarting` before the manager is called, and the startup revive stops
at the next instance (the `was_connected` intent stays, so the new image
revives the rest). `?only_if_connected=1` starts nothing and is answered as
usual. `shutdown()` stops every tunnel at once, so the 5 s wait of each
forwarder that ignores SIGTERM runs beside the others' and the seam's 10 s
bound covers any number of them.

The seam is for owners that supervise a child process. A cleanup hook whose
resources end with the exec (in-memory state, files, sockets the exec closes)
does not register. The dashboard tunnel does not register: its provider stop
spawns and supervises no process. The sleep inhibitor registers too
(`dashboard/server_runtime/prevent_sleep.py`): its `caffeinate -i -w <pid>` /
`systemd-inhibit` helper (`power.py`) watches the gateway pid, which the exec
keeps, so the helper would hold the block for the new image as well. Its stop
cancels the prevent-sleep poll, so the poll cannot engage the block again, and
releases the block. The poll arms it after setup and the prevent-sleep cleanup
hook unregisters it. The Browser Harness supervisor
(`dashboard/server_runtime/browser_lifecycle.py`) and the loop stall watchdog
(`dashboard/server_runtime/heartbeat.py`) register too.

A restart that lands while a `connect()` holds the manager lock across a slow
`tunnel.start()` can cut `shutdown()` off at the bound while it still waits for
that lock, so it stops nothing. The connect gate above stops new connects from
starting, but a connect already in flight keeps its lock. Making `shutdown()`
independent of that lock is separate work.

A forwarder the seam does not stop in time (the lock wait above) outlives the
exec as before this seam existed, and that leak is accepted. The new image does not reclaim it
at startup. On POSIX the exec keeps both the pid and the process start time, so kernel facts cannot tell
a child of the old image from one of the new image. Telling them apart would
need an in-process boot mark compared against each platform's start token, on
a path that signals processes. Getting that wrong kills a forwarder this image
still owns, which is worse than the leak.

A third hint pair, `forwarder_pid` + `forwarder_start`, exists for crash
recovery rather than reconnect intent: `connect()` records the spawned
forwarder child's pid and its opaque `platform_compat.process_start_time`
identity next to `local_port` (one write), and a successful self-heal rebuild
moves both to the replacement child. A gateway hard-kill (SIGKILL/crash) never
runs teardown, so the forwarder survives, reparented to init, still holding its
port and its session to the remote. The next `connect()` reclaims exactly that
child, best-effort (a failed reclaim never fails the connect). The registry is
agent-writable state, so a recorded claim is honored only when it
authenticates: the record must carry `forwarder_sig`, the gateway's own HMAC
over (instance id, pid, start time, port, and, when `forwarder_argv_sig` is
set, that fingerprint plus the spawn transport `ssh`/`ssm`) under a key derived from the SEL
trust root (`sel_hmac_key_path()`, domain-separated exactly like the
`session_pid_sig` sidecar protocol) — a root an agent can neither read nor
replace, so a record written, edited, or re-pointed by anything but the
gateway fails verification outright and nothing is ever signalled for it.
Behind the MAC, defense in depth from kernel-owned facts: the candidate must
be a genuine ORPHAN — not a pid this manager currently supervises, and
whose spawning gateway is gone (`_forwarder_orphan_state`). On POSIX that is
reparented to init (`get_ppid == 1`), which no live gateway's forwarder is
(subreaper hosts read as non-orphaned and merely miss the reclaim). Windows
never re-parents, so there the recorded parent pid counts as gone only when
nothing runs at it, or when the process now at it was created after the
forwarder (pid reuse, `platform_compat.created_after`); a live parent created
before the forwarder, or any order that cannot be settled, is refused. A
refused orphan test is logged. Then, iff
the recorded
`local_port` probes occupied AND both identity halves are recorded AND the
pid's live start time equals the recorded one AND its argv is confirmed, it is
signalled. The argv half has two forms. A record carrying `forwarder_argv_sig`
(the sha256 `platform_compat.process_argv_fingerprint` took of the child's
kernel-reported argv right after spawn: `/proc/<pid>/cmdline` on Linux, the
`KERN_PROCARGS2` vector on macOS; Windows records none) must have the live
process fingerprint to the same value. Recorded
and observed share one basis, so a shebang `aws` v1 entrypoint (the kernel
shows `<interpreter> /path/aws ...`) or a compression/host/port setting edited
since spawn is still reclaimed. Because the fingerprint is
inside the MAC, erasing it from a signed record fails verification rather than
falling back. The spawn transport is signed with it because it picks the signal
scope (pid for ssh, process group for SSM): a record whose settings switched
transport since spawn fails verification and is never signalled. A record without one (written by an older gateway, or whose argv
was unreadable at spawn; its MAC is the four-field form) keeps the older check:
the **full argv exactly equals** the forward command line the manager would
construct for the recorded port (`platform_compat.process_argv_matches_exact`; on Windows, where a
process has one command-line string rather than an argv vector, the live
`Win32_Process.CommandLine` must equal `subprocess.list2cmdline(argv)`
character for character). The signal is SIGTERM
escalating to SIGKILL on a bounded grace, with the start-time identity
**re-verified before the SIGKILL** (the grace window is exactly where a pid can
exit and be recycled); pid-scoped for ssh, whose child shares the dead
gateway's process group; group-scoped for SSM, whose child owns its group, with
completion judged by the whole group being gone and the port actually
releasing. Every pid signal goes through `kill_pid_pinned`, which on Windows
re-checks the recorded start time under an open process handle at the kill,
because the WMI command-line read sits between the identity check and the
signal (on POSIX it is a plain `kill_pid`). A Windows SSM forwarder is not
signalled at all: the group signal there is an unpinned `taskkill /T`, and
ending only the `aws` wrapper would strand its plugin child with nothing
recorded pointing at it. It is logged and its port stays excluded. The Windows
check proves the command-line string, not the vector: a process that rewrote
its own command line to that exact string would pass, so the start-time pin is
what rules out pid reuse; a target launched through a `.cmd`/`.bat` shim runs
under `cmd.exe`, never matches, and is left alone. Anything short of
full identity — either hint missing, start time differing or unreadable, argv
or command line unreadable, or any argv element differing — means the identity
cannot be confirmed: the process is left alone (logged, and SEL-audited when
anything was signalled) and allocation simply skips its port; the freed port
returns to the pool at the next allocation rather than being re-taken by the
same connect. Reclamation is keyed on the manager's OWN recorded identity,
never a process-table scan — matching the table by argv pattern is what once
SIGTERMed forwards operators had opened themselves.

`disconnect()` resets `local_port` to the unallocated sentinel together with
`was_connected` and the forwarder identity pair in one write, so a freed port
is never left reserved and a stale identity never reaches a later reclaim's
checks.

---

## 6. API (owner-only control plane)

All routes are gated by `_guard()`: **deny-by-default**. It rejects a
Slack-origin request (an `X-Session-Key` starting `slack:`) with `403`, rejects a
request with no `request["user"]` with `401`, rejects any authenticated identity
that is not the dashboard owner (`is_owner_dashboard_request`; app tokens included)
with `403 owner_only`, and rejects a disabled feature with `403`. Every call, success and denial alike, emits a SEL audit event
(`instances_<operation>`).

| Method and path | Purpose |
|---|---|
| `GET /api/instances` | List instances + live status + `warm_set_cap` + `active`. |
| `POST /api/instances` | Add an instance. A rejection carries a machine-readable `code` beside its human message, so a client can branch without parsing prose: `invalid_json` / `invalid_body` (unreadable request), `invalid_field` (a named field failed validation), `instance_duplicate` (the name is taken), `instance_invalid` (the record as a whole is not addressable), plus the chain refusals for a chained crew (`chain_parent_unknown`, `chain_duplicate`, `chain_too_deep`, `chain_parent_full`, `chain_parent_not_ssh`; see §17.4). A present `instances.json` the registry cannot read when the write starts answers `503 instances_file_unreadable` and leaves the file unchanged; `PATCH` and `DELETE` answer the same, except that they look the crew up first, so a file every read rejects answers their `404`. The dashboard forwards the code into its error → agent hand-off, which is why it has to be on the wire rather than derived from the message. |
| `PATCH /api/instances/{id}` | Edit `name`/`ssh_host`/`remote_port`/`ttl`/`remote_bin`/`connection_method`/`ssm_target`/`ssm_run_as`/`aws_profile`/`aws_region`/`via_remote_port`/`disabled` (`id`, `via_instance_id` and internal hints are not editable). `disabled` is the owner's per-crew off switch. `disabled: true` goes through the same `reconfigure()` teardown as a built-field edit (below) on every request, even when the record already reads off: the record is read before the lock, so an enable and a connect can land in between, and on an idle crew the teardown changes nothing. `disabled: false` only clears the flag; the dashboard then connects the crew itself. Editing a built field of a crew that others chain through tears its chained crews down first, and aborts the edit when one will not stop (§17.4). Editing a field the tunnel is BUILT from (everything except `name` and `ttl`) disconnects a live tunnel first, because it would otherwise keep forwarding the old port to the old host under the new label; the teardown passes `keep_intent=True` so it does not touch `was_connected` — that flag records a USER disconnect, so a reconfiguration leaves it alone and a real disconnect arriving mid-edit still wins. The crew therefore keeps its switcher entry and reconnects in one click. The teardown and the coordinate rewrite happen as ONE operation, `SshTunnelManager.reconfigure()`, which holds the manager lock across both. Done as two steps a `connect` can read the OLD record in between, and whether its tunnel is already CONNECTED or still CONNECTING when the write lands decides whether any after-the-fact sweep would notice it — so the window is removed rather than narrowed: a racing `connect` either completes before (and is torn down inside the section) or starts after (and reads the new coordinates). It also cancels and AWAITS that instance's in-flight self-heal first: recovery reads the record before it takes the lock, so a recovery already running carries the pre-edit coordinates and would reinstall a tunnel to the old machine. Because that cancellation itself awaits, a reconfiguration additionally raises a per-instance BARRIER before the cancellation's first await; while the barrier is up the scheduling seams refuse to start work — `_on_tunnel_exit` will not begin a self-heal, a backed-off one returns without acting, and `_schedule_token_refresh` will not restart a mint loop — so nothing can slip into the window. Whether a built-field edit tears down at all is decided under the manager lock, never from the route's own read, which precedes the lock and which a concurrent edit and connect can make stale: every request naming a built field passes `reconfigure()` a `needs_teardown` predicate (`_moves_the_tunnel`), which re-reads the record under the lock. When every named built field already holds the value sent, the write lands in that same hold of the lock and the barrier never goes up, so the tunnel and its self-heal are left alone; otherwise the edit takes the barrier and the teardown as above. A disable passes no predicate and always tears down. Self-heal is cancelled AND awaited before the coordinates move, because it rebuilds from the record it read. The token-refresh loop is unwound by the teardown instead — after the stop succeeds — so a REJECTED edit leaves the live tunnel holding both its credential and its refresh; in both cases the cancellation is awaited, since a mint already in flight would otherwise store a token for a tunnel that is being replaced. A teardown that raises ABORTS the edit with `503` / `code: tunnel_teardown_failed` and persists nothing: a stop that failed leaves the old forward live, so advancing the record would describe one machine while the still-open tunnel serves another — and that tunnel is the one the user reaches. Nothing is discarded unless the stop succeeded — the tunnel keeps its place in `_tunnels` along with its token and refresh task — so a failed stop can neither leave an untracked process holding the port nor a live forward without a credential. The registry write is also shielded from cancellation: a client hanging up mid-write must not unwind the `async with` and free the lock while the write is still in flight. An edit sends only the fields that DIFFER from an IMMUTABLE snapshot of the record taken when its form opened (not the live polled record, which a concurrent CLI edit would move under the user), so the later of two concurrent saves cannot revert the earlier one's corrections; optional fields travel as explicit empty values, so emptying one clears it instead of being read as "leave as-is". The dashboard does NOT reconnect afterwards: any automatic reconnect races an explicit Disconnect arriving mid-save, so the row offers **Connect** instead. A crew CORRELATED to a cloud stack has its `connection_method`/`ssm_target`/`aws_profile`/`aws_region` frozen in the edit form and omitted from the request — Stop/Start/Delete resolve the machine through those, so editing them would strand a billing instance. That freeze is enforced **server-side too**: this endpoint rejects the four addressing fields for a correlated cloud instance with `400` / `code: cloud_instance_addressing_locked`, so a non-dashboard caller (CLI, script, the agent driving this owner-only API) cannot rewrite the coordinates and strand a billing instance. Correlation is resolved against the cloud launch store via `_is_correlated_cloud_instance()`, checked against the record already fetched for the edit. An SSM crew that cannot be correlated is offered no lifecycle action, so its fields stay editable — that identity is how the dashboard finds the machine to stop or delete, and editing it away would strand a billing instance. |
| `DELETE /api/instances/{id}` | Disconnect then remove, cascading over the crews chained behind this one. Every captured crew comes down first, deepest first, and a stop that raises answers `409 remove_teardown_failed` with NOTHING deleted: rows removed over a live forwarder strand it with its minted token and take the `forwarder_pid` reclaim hint with them. `404` when no row has that id, decided before any deletion so a missing parent cannot take its orphaned descendants with it. On success the body carries `removed` and nothing else. A second pass follows the deletion and cannot refuse, because the removal has already happened, so a forward a racing connect re-established after the rows went is written to the gateway's warning log rather than into the response -- see §17.4. |
| `POST /api/instances/{id}/connect` | Open tunnel + mint token. Returns the token. Idempotent by default; `409` with `code: restarting` while a gateway restart is under way (nothing is started); `409` with `code: instance_disabled` when the crew, or a crew up its chain, is disabled (nothing is started), its `error` naming the crew that is off by id; `409` with `code: instance_stopped` when the crew's cloud machine was stopped from the panel (`cloud_stopped`); `?rebuild=1` (Retry after a load-watchdog verdict: tear down and re-spawn on a different local port) and `?only_if_connected=1` (auto-warm: answer an up tunnel, never bring one up — a down tunnel is a `200` with `code: instance_not_connected`) are the two opt-in exceptions, mutually exclusive (`400`), described in §4 step 1. A failure carries a machine-readable `code`, and that code is the failure-diagnosis ladder's OWN verdict (`ssh_unreachable`, `remote_down`, `tunnel_down`, …) promoted to the top level, so a client reads which link broke without walking into `diagnosis`. Only a verdict that is present AND **negative** is promoted: the stored diagnosis is the last ladder RUN, so a stale `ok` from before the failure would otherwise be published as this call's reason. A re-mint the crew's host refused at the SSH sign-in is `ssh_auth_refused`, ahead of any stored verdict, because that mint is the newer reading (§4 step 6). With no usable verdict the stage that failed names itself — `instance_connect_failed`, or `instance_token_unconfirmed` when the tunnel came up but its credential did not confirm, which also covers the forward MOVING while the credential was being confirmed: the probe and any re-mint both await for seconds while the response's port is already frozen, so the live status is re-read before the token is attached and a port or state that has changed is refused rather than answered with half a pair. The frontend applies the same present-AND-negative rule before quoting a verdict or its probe chain into the agent hand-off, for the same staleness reason. |
| `POST /api/instances/{id}/refresh-token` | Force a fresh mint and return the new token. See below. |
| `POST /api/instances/{id}/pane-relay` | Mint a pane-relay capability for one pane (RFC `rfc-remote-crew-pane-relay`, Phase 1a — the dark store + mint slice; handler `instance_pane_relay.api_instances_pane_relay`). Owner-only (`_guard`). Refused `403 pane_relay_disabled` while `instances.pane_relay` is off, and `409 forward_down` unless the instance's forward is `CONNECTED` with a live `local_port`. On success returns `{capability, expires_in_secs, hard_expires_in_secs}` to the owner's browser only; the capability is a bearer secret (`secrets.token_urlsafe(32)`), held only in memory keyed by its SHA-256, 15-minute lifetime with a 1-hour hard cap, bound to the instance, forward generation (`connected_at`), forward port, pane slot and the minting peer. Never logged. The mint and every refusal write a SEL audit event (never the capability). The capability is consumed by the relay route `* /instance-pane/{tail}` (handler `instance_pane_relay_route.api_instance_pane_relay`, lazy-imported off the boot path): it validates the capability (peer, generation, port, lifetime), forwards the request on the manager-held remote session through the route-class allowlist (`instance_pane_route_class`, credential-minting routes denied; the routes it lists as minting, returning or managing a credential are also what an app's pod calls refuse, through `is_credential_route`, [app-kit-platform](app-kit-platform.md) section 40), applies a fail-closed Origin/CSRF check and `Cache-Control: no-store`, and rebases the remote shell's root-absolute bootstrap refs under the capability prefix (`instance_pane_shell_rewrite`). The relay marks its upstream request `Forwarded` so the remote's `is_direct_local_request` fails closed (a relayed pane is not a direct local owner request), and the WebSocket upgrade (`/api/ws*`) is carried by a dedicated bidirectional relay. The non-loopback dashboard mints and loads the pane in `components/InstancesViewport.tsx` (the mint/renew lifecycle lives in `components/usePaneRelayCapability.ts`). |
| `POST /api/instances/{id}/pane-relay/renew` | Renew a LIVE pane-relay capability (handler `instance_pane_relay.api_instances_pane_relay_renew`), same owner gate and setting as the mint. The current capability is sent in the JSON body, never the URL. Renewal extends the SAME capability in place (`PaneCapabilityStore.renew`): a new 15-minute window clamped to the ORIGINAL one-hour hard deadline, so the loaded pane keeps its secret and a long-open pane cannot extend relay authority past the hard ceiling. The answer reports the actual remaining soft and hard lifetimes. Renewal applies the relay's own checks first (`_valid_capability`: peer pin, a `CONNECTED` forward on the minted port and `connected_at` generation) and requires the URL's instance to be the capability's, so a forward that self-healed on the same port is not renewed. Any refusal, a capability holding a lone surrogate included, is the same `404 not_renewable`, and the pane re-mints. |
| `POST /api/instances/{id}/embed-token` | Mint that crew's token for ANOTHER gateway's pane, carrying the caller's own dashboard port as the embed-parent claim. Called by a hub that reaches the crew by riding one of OUR forwards and so holds no key for it. Stores nothing -- our own credential for the crew is untouched. Refuses a crew we reach through a further hop (`chain_too_deep`), which is the depth cap seen from this end, and a crew whose forward moved while its token was in flight (`instance_hop_changed`): the token and the port it is paired with are one claim, and the mint is taken without the manager lock. `own_page: true` says the caller is a page of OUR OWN served through a forward on another port (§4); a crew we reach through a parent is then minted by the parent for that port instead of refused, because that pane rides no hop past ours. Any `own_page` other than a bool is `400 invalid_field`. See §17.3. |
| `POST /api/instances/{id}/disconnect` | Tear down one tunnel. |
| `GET /api/instances/{id}/status[?diagnose=1]` | Live status; `?diagnose=1` runs the failure ladder and merges the result. For a chained crew it probes the parent hop and can answer `chain_parent_missing`. |
| `POST /api/instances/{id}/restart` | Restart the remote gateway over SSH. Refused for a chained crew, which this dashboard cannot run commands on ("Restart it from that crew"). Runs `restart --when-idle --max-wait 0` on the remote: one check of its in-flight work, then a restart only if there is none. That command and the forced bare `restart` run on `REMOTE_RESTART_TIMEOUT_SECS`: the connect at the operator's `mint_timeout_secs` ceiling (120s) plus the restart command's own stop wait (30s) and the clamp ceiling of its ready wait (180s), each pinned to the CLI's constant by a test, so a restart that takes a minute or more is read from the command's own exit instead of the runner's 60s default timeout (`rc=-1`, reported as a failed restart of a crew that did come back). Before the restart the hub reads the crew's `/api/status` once; when it reports `update_armed_at`, the command runs on `REMOTE_RESTART_APPLY_TIMEOUT_SECS` instead (330s plus `update_next_start.APPLY_BOUND_SECS`, 900s), because a foreground or in-place restart of such a crew waits for its boot-time apply before the new gateway serves. A failed read, or a crew that does not report the field, keeps 330s. A service-managed crew's restart returns after its settle window, so nothing changes there. The route answers synchronously, so a busy crew is refused `409 busy` with `turns` and `background`, a crew too old to check is refused `409 peer_cannot_wait`, and a crew that cannot establish it is idle (including a busy exit whose marker is not exactly `kirocrew-restart-busy` and a JSON object with non-negative integer `turns` and `background`) is refused `409 idle_check_failed`. The optional body `{"force": true}` runs the bare `restart`. Any other body is `400 invalid_body`. No dashboard control posts to this route (the panel's restart is the Update job's "Restart now", below); its callers are API clients, which send `force` themselves. |
| `GET /api/instances/bots` | Every CONNECTED crew's bots, for the Bots page's other-crews section: `{crews: [{id, bots: [{name, display_name}], error, omitted}]}`. One `/api/agents` read per connected crew through `SshTunnelManager.peer_capability` (the closed path set capabilities uses; no path is added to it and the proxy is unchanged), run concurrently. The reply is unwrapped with `_cap_list(payload, "agents")` and reshaped by `_cap_rows` to those two fields (redact + clamp, row cap 500). The rows are the crew's roster up to that cap, not the subset its own Bots page lists by default: `/api/agents` rows carry none of the fields that page filters on. The rows past the cap are counted in `omitted` (0 for a failed read), and the page shows "N more bots" under that crew's group for them, with or without a search typed. A crew whose read fails reports no bots and the carrier's code in `error` (`capability_unreachable` when the read raised), so the page says it could not be read instead of leaving it out. The page names each group from `GET /api/instances`, lists only the Remote Crew connections the switcher has a tab for, and shows a crew missing from this reply by its tab's state: a tab in the error state gets the same short "Couldn't reach this crew" notice a failed read gets, with no raw cause on screen (#61357) and an ask-agent hand-off whose report carries the crew name and the cause (the read's code, or the tunnel's error); only a tunnel error also shows in the crew's tab and Settings row, since a failed read on a connected crew leaves the tunnel connected, and any other state shows the tab's state word (`crewBadge`, the Sessions list's crew-group words). Owner-only through `_guard`. |
| `GET /api/instances/versions` | Every CONNECTED crew's version beside this gateway's: `{local_version, instances: [{id, name, version, behind, updatable, error}]}`. One `/api/version` read per connected crew through `SshTunnelManager.peer_capability` (the closed path set capabilities uses), run concurrently. `behind` is `_remote_is_behind(local, peer)`: strictly older by the update checker's own pre-release-aware ordering (`_is_newer`), so `0.9.0rc3` is behind `0.9.0`; an empty or unparseable version is never behind. A crew that does not answer reports `version: ""` and its read failure in `error` (the carrier's code, e.g. `capability_unreachable`), which the row and the post-update offer report. A reply naming no version, or an all-zero placeholder such as `0` (`apps.version.known_version`), reports `version: ""` with `error: capability_malformed_reply`, never a version to compare. `updatable` is false for a chained, fargate or headless crew (`_can_run_remote_commands`, the display side of the manager's refusals), so the dashboard offers Update only where the gateway would run it. The capabilities reply carries the same `behind` beside `version_match`, which the crew-window header reads, and `ahead`, the same compare with the two sides swapped. Strings cross `_cap_str` (redact + clamp). Owner-only: `_guard` plus an explicit `is_owner_dashboard_request`. |
| `POST /api/instances/{id}/update` | The explicit "Update remote" action. Starts a background job (`SshTunnelManager.start_remote_update`) that runs `kirocrew update` on the remote through `_run_remote_subcommand` -- the same SSH / SSM runner `restart` uses, resolved through the same run-marker launcher -- with a `REMOTE_UPDATE_TIMEOUT_SECS` (600s) budget and a redacted stdout tail on failure, then, only when the update exits 0, a restart that waits for the crew's in-flight work (`_restart_when_idle`). Each check is one remote `restart --when-idle --max-wait 0` (see [cli](cli.md)), on the `REMOTE_RESTART_TIMEOUT_SECS` budget the Restart route uses (the same command restarts when the crew is idle; a busy answer returns at once), as is the "Restart now" bare `restart`. The job reads the crew's `/api/status` once before its idle-gated asks, and once before "Restart now"; when it reports `update_armed_at`, those commands run on `REMOTE_RESTART_APPLY_TIMEOUT_SECS` (330s plus `update_next_start.APPLY_BOUND_SECS`, 900s), because a foreground or in-place restart of such a crew waits for its boot-time apply. A failed read, or a crew that does not report the field, keeps 330s; a service-managed crew's restart returns after its settle window, so nothing changes there. The crew's own gateway counts its turns, subagents, workflows and other background work with the quiescence census, and restarts only at zero. While it is busy the job is in phase `waiting_for_idle` with the last counts in `waiting: {turns, background}` and, best-effort, the work the crew named in `waiting.holders` / `waiting.holders_more`, and it asks again every `REMOTE_UPDATE_IDLE_POLL_SECS` (15s) for up to `REMOTE_UPDATE_IDLE_WAIT_SECS` (600s, pinned equal to the CLI's `--when-idle` default wait). If the crew is still busy then, the job fails with `code: still_busy` and nothing restarted. Each check asks the runner for its stdout tail and reads the busy marker, the last line, by an exact prefix and `json.loads` of the counts after it, because the CLI prints the marker last on stdout while the runner keeps only the head of stderr. The names come from the line just before the marker in the stdout part of the runner's message (after its ` | stdout tail: ` join; a line before the join is stderr, which a login banner or proxy controls, and is never read): exactly the `kirocrew-restart-holders` prefix plus one JSON object, read with `work_holders.read_payload`, which re-cleans each kind and name with `clean_name` (a peer's reply is untrusted), keeps at most `work_holders.LIST_CAP` (5) entries and adds the rest to `holders_more`. Anything unreadable (missing, clipped or damaged by the tail, a wrong shape) means no names for that answer, never a different outcome: the counts and `busy` are decided as without it. No log line, audit record or error sentence the hub writes from a readable answer carries a name (the crew checks the line against its own build's copy of this stdout handling; a hub whose redaction differs could read such a crew `refused`, and the runner's message then carries what the crew printed), and the restart route (`POST /api/instances/{id}/restart`) does not read them. A crew whose CLI or gateway predates the check (argparse exit 2, or exit 69) fails with `code: peer_cannot_wait` ("Update it from its own dashboard"), also without restarting. A crew that cannot establish it is idle (exit 78 with its refused marker: the check failed, or a restart there would reach more than the gateway it checked) fails with `code: idle_check_failed` and the crew's reason in `error`. The optional body `{"force": true}` is the panel's confirmed "Restart now", offered on all three codes. The panel's message for each of these codes, and for a failed restart, says only that the update ran: `update` also exits 0 when nothing was newer, so it never says a new version is installed, and it offers "Restart now" as the way to start a version the update may have installed. It skips the `update` that job already ran, runs the bare `kirocrew restart`, then verifies as usual, and `job.force` records it. Any other body is `400 invalid_body`. A zero exit does not prove an install (`kirocrew update` also exits 0 when it is already current or managed elsewhere, and the running gateway reports a new version only after its restart), so the job then reads the crew's own `/api/version` through `peer_capability` until it differs from the version read before the update, for up to `REMOTE_UPDATE_VERIFY_SECS` (180s, every 5s): a different version is `succeeded`, the same one `unchanged`, no answer `unverified`. When the version before the update could not be read, any answer is `unverified` too, with that answer in `version_after`: nothing proves it changed, so the panel shows that version without calling it an upgrade (an all-zero placeholder such as `0` is no answer: `peer_version` reads it through `known_version`). Peer version strings are kept only when version-shaped (`clean_version`) and unchanged by the credential redactor. Nothing from the request body reaches the command: `force` only skips the update step and the idle wait. On a release-build hub (`release_channel.release_refs(__version__)` non-empty and the version passing `clean_version`) the update step is `update --release <this hub's own version>` (`remote_update.update_subcommand`), so a crew detached at a release tag moves to the hub's release tag instead of origin's main branch (see [cli](cli.md)); any other hub sends the bare `update`. When the crew answers argparse's exit 2 (`_ARGPARSE_USAGE_EXIT`: a CLI that predates `--release`), the job reruns the bare `update` once, with the same budget, and uses that result. Refused before anything runs, by the gate `restart` shares (`_remote_command_target`): `404 not_found`, `400 invalid_transport`, `409 chained`, `409 headless` (fargate or a headless provisioner), and `409 already_running` while this crew's job runs. Answers `202 {ok, job}`. The remote's own update policy provider, install layout and updater decide what `update` does; an expired transport credential surfaces as the runner's own error. Owner-only: `_guard` plus an explicit `is_owner_dashboard_request`, so an app token is refused. Nothing schedules it: it runs only on this request. |
| `GET /api/instances/{id}/update` | The latest update job for this crew (`instances/remote_update.py`): `{job: {state: running/succeeded/unchanged/unverified/failed, phase: updating/waiting_for_idle/restarting/verifying/done, started_at, finished_at, elapsed_secs, error, code, waiting: {turns, background, holders, holders_more}, force, version_before, version_after}}` (`code` is `still_busy`, `peer_cannot_wait` or `idle_check_failed` on a job that stopped short of its restart, else `""`), or `{job: null}` when none ran since the gateway started. `waiting.holders` lists the crew's named holders (`{kind, name, since_secs, count}`, best-effort, `[]` and `holders_more: 0` when none were readable); like every `/api/instances` route, this read answers only the hub's machine owner. A failed job keeps the phase it failed in and a redacted, clamped error tail; an exception in the job body records only its type name. The job outlives the crew's restart and reconnect, so the dashboard reads the outcome here, not from the tunnel state. Gateway shutdown cancels a running job. Same owner gate as the POST, and every allowed read is audited. |
| `POST /api/instances/{id}/crew-turn` | One chat turn against a CONNECTED headless crew on the MicroVM lane (`src/kiro_crew/dashboard/handlers_crew_turn.py`). Body `{"thread", "message", "stream"}`: `thread` is the crew's slot id, so the same id continues one conversation for as long as the VM holds its transcript; `stream` defaults to `true`. Owner-only, like the proxy: it runs with the owner's AWS credentials and sends the crew's control secret. Only `TURN_LANE` (`microvm`) is served; any other lane, Fargate included, is refused `409 crew_lane_not_served` BEFORE any secret is read, and its crew stays reachable at the turn URL its card shows. The gateway resolves the target from the live status's `turn_url` (`409 crew_not_connected` when there is none), reads the per-crew control secret named by the lane's crew record through the AWS CLI off the event loop (`503 crew_secret_unavailable` when the reference is unrecorded or unreadable), addresses the turn to the crew name the deployment serves rather than the instance's display name (`503 crew_name_unavailable`), and sends the secret in the control header. The reply passes the peer redactor on the way out: a non-streamed body that cannot be redacted is refused `502 crew_reply_unredactable`, and a streamed reply is reassembled into whole SSE events, each redacted before it is relayed, with an event too large to scrub ending the stream. An unreachable crew answers `502 crew_unreachable`. Request validation answers `400 bad_request`, `413 message_too_large`, `404 instance_unknown` and `503 instances_unavailable`. |
| `GET /api/instances/{id}/capabilities` | What a CONNECTED peer can do, read by New chat on crew and the crew window: `version` (+ `local_version` and `version_match`, which is `versions_compatible(local, peer)`: same major.minor, exact string equality for a non-semver build id, false for an empty peer version; an all-zero placeholder such as `0` reads as empty, and an empty version always carries its reason in `unavailable.version`, `capability_malformed_reply` when the read answered without one), `agents` + `default_agent`, the peer's `default_model` (the model a session there with no agent and no model starts on) and `fallback_model` (its `agent.fallback_model` as set), each `null` from a peer whose `/api/agents` reply carries none, and `null` with `capability_value_too_long` in `unavailable` for one over `ADVERTISED_MODEL_ID_MAX_CHARS` (256), never cut, and `null` with `capability_malformed_reply` for one the peer sent as a non-string (a crew sends `null` for one it could not read or send whole), `models`, `effort_levels`, `workspaces` + `default_workspace`. Aggregates five fixed peer reads (`/api/version`, `/api/agents`, `/api/models`, `/api/effort-levels`, `/api/workspaces`) through `SshTunnelManager.peer_capability` — a closed path set, deliberately NOT the prefix-fenced proxy below, which would have granted the peer's mutating `PUT /api/agents/{name}` in the same stroke. The reads fan out concurrently, each under `DEFAULT_CAPABILITY_PROXY_TIMEOUT_SECS` (8s) except `/api/models`, which gets `DEFAULT_MODELS_CAPABILITY_PROXY_TIMEOUT_SECS` (20s): the model list is the one read whose COLD path runs bounded subprocess work on the peer (up to 5s sandbox-backend detection + up to 10s `kiro-cli chat --list-models` + up to 3s entitlement revalidation, ~18s worst case — the named production bounds `_SANDBOX_BACKEND_PROBE_TIMEOUT_SECS`, `_LIST_MODELS_SUBPROCESS_TIMEOUT_SECS` and `_READ_PATH_PROBE_DEADLINE_SECS`), so an 8s budget would kill every cold read and report a healthy peer as `capability_unreachable`. One failed read does not fail the request: the reply is a PARTIAL document with the miss named per-field in `unavailable` (`capability_unreachable`, `capability_unauthorized`, `capability_peer_too_old`, `capability_peer_revalidating`, …), so the frontend disables exactly that control. A peer whose `/api/models` answers its deliberate `503 model_list_revalidating` (an entitlement revalidation in flight) maps to `capability_peer_revalidating`; any other non-2xx is `capability_peer_refused`. The dashboard reads it in two places: New chat on crew (`chat-sidebar/create.ts`) refuses to create a session on a peer whose `version_match` is false, and the crew window (`CrewChatWindow`) re-reads it every 5s until `version_match` is true, so a reconnect unlocks the window; both word a mismatch through `crewVersionMismatchText` (the reason for an unknown version, else which side is older from `behind` / `ahead`); the window's model picker (`useCrewWindowModelPicker`) marks the model list failed when `unavailable.models` is set rather than showing an empty list. Replies are untrusted input: every string crosses the redact + clamp chain (`_cap_str` / `_cap_rows`, row cap 500) before reaching a picker. Owner-only, like the proxy and the federated search. |
| `GET /api/instances/{id}/approval-state` | A CONNECTED peer's machine-wide YOLO flag, for the crew window's approval-mode picker: `yolo` (bool; `null` when the read failed or carried no boolean). Reads the peer's `/api/status` through the same closed `SshTunnelManager.peer_capability` carrier and forwards that one field and nothing else. A route of its own so the window's 30 s poll reads one peer endpoint, not the roster. A failed or raising read answers 200 with `yolo: null`. Owner-only, like the capability read. |
| `GET /api/instances/{id}/chat-slots` | A CONNECTED peer's live sessions for the merged Sessions sidebar (`read_peer_slots`). Read-only. Each row is re-shaped to an allowlist of fields (`_clean_peer_slot`), a `parent` citation keeps only its string `slot` and `key` halves (`_clean_peer_parent`), and the server stamps each keyed row's `row_identity` as `<instance_id>:<key>`. Every peer row is listed, including the peer's own row for a local relay archive's chat; the archive projects its own local key, so the two never share a sidebar identity. While this hub is restarting the crew (`SshTunnelManager.restart_in_progress`: a remote command that may restart its gateway is running, a plain Restart's crew has not answered its `/api/version` again within `REMOTE_UPDATE_VERIFY_SECS`, or its update job is `verifying`), a read the crew does not answer (`proxy_peer_unreachable`, `peer_slots_interrupted`) is answered `503 proxy_peer_restarting`, which the sidebar's poll leaves out of the error journal; every other failure keeps its own code. A crew that has just started answers its list once its saved chats are back (`tab_waits.py`), well within the 120 s this hub waits for it. One that stops before that answers `409 session_loading`, which is `503 proxy_peer_restarting` too, whoever restarted it; an open crew chat window asks such a crew again (`crewPeerGet`). See the feature map's merged-sessions row. |
| `ANY /api/instances/{id}/proxy/{path}` | Generic chat proxy — the carrier for the remote-crew chat view. Forwards a **bounded slice** of a CONNECTED peer's `/api/` surface over the already-open tunnel via `SshTunnelManager.proxy_request`, relaying the reply redacted (a proxied chat turn streams SSE for minutes, so the client timeout is connect + read-idle, never total). Credential rules match the federated search: the manager-held token travels as the port-scoped cookie and never reaches the browser; a `401/403` gets exactly one transparent re-mint retry; `allow_redirects=False` (a compromised peer answering 30x must not steer the hub — SSRF). Path policy is a **canonicalization**, not a pattern check, and runs before any URL is built: the caller's path is percent-decoded to a fixed point (bounded by `PROXY_PATH_MAX_DECODE_PASSES`, a deeper chain is refused), then every segment must be a plainly-named token — no empty segment, no all-dots segment, and only unreserved/sub-delim characters — and the forwarded path is **rebuilt from exactly those vetted segments**. Vetting the decoded form and forwarding the rebuilt one is what closes encoded traversal at any depth: a half-decoded `%252e%252e` matches no denylist rule yet still normalizes back into the control plane. On that canonical form the vet policy is a **positive prefix allowlist** (`_PROXY_ALLOWED_PREFIXES`, `api/chat` + `api/stream` today): only the peer's `api/chat` subtree and its `api/stream` event feed are forwarded — each a prefix grant, so every route under one is reachable, which is the chat feature's own wire surface — and everything outside the named prefixes is refused by default: the peer's own `api/instances` plane (one hub cannot chain through a peer into a third machine's SSH control plane), the peer's token-minting routes (whose JSON replies would carry a minted peer credential back through the hub in-band), and any endpoint the peer grows outside the allowlisted prefixes. Beside the prefixes sit eleven **exact routes** (`_PROXY_ALLOWED_ROUTES`), one method and one whole-path shape each, where `*` is exactly one vetted segment and never a fixed sibling the crew's router registers beside the room id (`_PROXY_ROUTE_RESERVED_SEGMENTS`: `presets`): `GET api/channels`, `GET api/channels/*` and `POST api/channels/*/messages`, the hub's list, read and post in a connected crew's rooms, the post forwarded only when its body is a JSON object with no `thread_id` (else `400 proxy_thread_reply_denied`), and then as that vetted object re-serialized with `Content-Type: application/json`, never the client's bytes under the client's charset (a UTF-7 body reads one key to the hub's `json.loads` and `thread_id` to the crew) ([decision](../../decisions/2026-12-17-a-hub-lists-reads-and-posts-in-a-connected-crews-rooms.md)); every other method or shape under `api/channels` (closing a room, member changes, a room approval, the crew's preset list, the WhatsApp and Weixin setup routes) is refused, and a test walks the live router so a new route under one of those shapes fails until it is decided. The other nine are the crew's Smart notification inbox, gathered in the hub's own bell ([app-notifications](app-notifications.md#waits-on-the-persons-other-crews)): `GET api/notifications/inbox`, `POST api/notifications/inbox/dismiss`, `POST api/notifications/ack`, `POST api/notifications/mute`, `DELETE api/notifications`, `POST api/ask-question/*/answer`, `POST api/approvals/*/approve`, `POST api/approvals/*/reject_once` and `POST api/crons/*/ack`; the two approval routes must name the request (`origin=coordinator`, `slot`, `instance`, else `400 proxy_approval_denied`) and are forwarded with an empty JSON object, never the client's body, which could ask for the session; the rest of those four surfaces (their lists, Approve for a session, note settings, job edits) stays on the crew's own dashboard. `api/stream` is the peer's own SSE broadcast endpoint and the out-of-turn half of the chat view: the per-turn reply streams back from `api/chat`, while session-list and slot-state changes arrive on `api/stream`. When the crew window's event feed opens again after a loss it reads the peer's slot row and page again, because frames sent in the gap are not replayed. It is deliberately that endpoint and **not** its WebSocket sibling `api/ws` — a WS row would need a `101 Switching Protocols` to cross this proxy, and the reply content-type gate below exists precisely to stop a peer serving anything but JSON/SSE onto the authenticated hub origin, so an upgrade would tunnel straight through it. Note what the row admits: that feed is per-client but not per-slot, so a hub holding it receives the peer's whole notification/slot broadcast rather than only the session on screen — peer content crossing to a hub user who is already the peer's owner (this route is owner-only), so it widens volume, not privilege, and is the reason it is a named row rather than a blanket `api/` grant. A new prefix is added to the constant explicitly, never by widening back to deny-only; the constant's exact value is pinned by a test so widening is always a reviewed act. Methods limited to GET/POST/PUT/PATCH/DELETE; inbound bodies capped at `PROXY_REQUEST_BODY_MAX_BYTES` before buffering. No browser Origin or cookies are forwarded to the peer (the hub presents as a same-origin loopback client), and the hub's own `?token=` credential is **stripped from the forwarded query** — the browser may authenticate the proxy request with it, and forwarding it would hand the peer a replayable hub credential. Replies are gated to an **allowlist**: only `application/json` and `text/event-stream` content types are forwarded (a compromised peer must not serve active content that executes on the hub origin), and only allowlisted headers (`Content-Type`, `Cache-Control`, `X-Accel-Buffering`) cross back on an SSE reply — `Set-Cookie` and everything else is dropped, with `X-Content-Type-Options: nosniff` added. **Every reply is redacted before the browser sees it** (the crew window renders peer text directly), with the `redact_peer_text` chain (`dashboard/peer_redaction.py`): an `application/json` body is buffered whole and redacted as one decoded document, then re-sent as a fresh JSON response; an SSE stream is cut into events (CR/CRLF normalised, an event's `data:` lines joined into one payload, the way the browser reads it) and each event is redacted before it is written. Both are bounded by `PROXY_REDACT_BUFFER_MAX_BYTES`: a JSON reply past it is refused with `proxy_reply_too_large` (502), an SSE event past it ends the stream; a reply nested past the recursion limit is refused as `proxy_reply_unredactable`. Nothing is ever forwarded unredacted, and the allowed content types are pinned to exactly the two with a redaction path. Typed failures (`proxy_peer_not_connected`, `proxy_no_credential`, `proxy_unauthorized`, `proxy_origin_refused`, `proxy_peer_unreachable`) map to 5xx with a machine-readable `code`; a GET the crew does not answer while this hub is restarting it (as on the chat-slots route) is `503 proxy_peer_restarting` instead of `proxy_peer_unreachable`, and a write keeps the 502. |

**Three routes cross the token boundary, and they are the only three.** `connect`,
`refresh-token` and `embed-token` each return a minted dashboard token in their
response body. `refresh-token` exists because the browser needs to replace
an embedded pane's credential without tearing the tunnel down: proactively at
~80% of the TTL for a non-active pane, and reactively when an embedded dashboard
posts `mc-auth-expired` for the active pane (rate-limited client-side to one
re-mint per instance per 10s so a persistently-rejecting remote cannot spin a
reload storm). A pane whose own silent refresh was refused for good words an auth denial for a pane (`api.client.pane_sign_in_refused`, or `api.client.pane_stale_owner_sign_in_again` for a stale owner; no banner or paste step) and asks for a silent refresh again after 30 s, so a pane whose cause was repaired recovers without a reload. `embed-token` exists because a hub chaining through us has no key of
its own for the crew behind us, so we mint with the hub's embed-parent port and hand
the result back (§17.3), and because our own page served through a forward on another
port needs a token naming that port (§4). The invariant is the same on all three: the
token is delivered to the authenticated owner only, is **never logged**, and **never**
appears in a list or status payload. The count is what to keep straight, since a
narrower reading would leave a route out of any audit of where tokens leave the
gateway: the set is `connect` + `refresh-token` + `embed-token`, and nothing else.

Status codes worth knowing: `503` when the manager is not running (feature
enabled after startup). `instances.enabled` is restart-marked and the manager is
built only by the startup hook, so every `/api/instances/{id}/*` route that needs
it answers the same body from `_manager_unavailable_response()` in
`handlers_instances_gate`: code `instances_manager_unavailable` and a message
that tells the user to restart the gateway (chat-slots included). Settings -> Remote Crew keys on that code to tell
the user to restart. Then `404` for an unknown id, `502` when a connect, refresh,
or remote restart fails, and `400` on invalid add/update input (including a
locked addressing-field edit on a correlated cloud instance — see §7).

`restart` is wired end to end (route, handler, `restart_remote`, and an
`api.restartInstance` client method) but no dashboard surface calls it today, so
it is reachable only by an authenticated owner driving the API directly.

A token is stored against a tunnel GENERATION, not just against "some tunnel for
this instance". Every install bumps a per-instance counter; a mint captures the
counter before it starts (mints run without the manager lock, so a slow one must
not block connect/disconnect) and, under the lock, refuses to store its token if
the counter moved. Without that stamp the only check available is
`instance_id in self._tunnels`, which is true again for the REPLACEMENT tunnel —
so a mint in flight across an edit-plus-reconnect, or across a self-heal
reinstall, would overwrite the valid new token with one the current remote never
issued, and the embedded dashboard would be handed a dead credential. The stamp
covers every mint path rather than an enumerated list: the request-driven
`refresh_token()` the embedded dashboard calls is not a task in `_refresh_tasks`
and cannot be cancelled by name, so cancellation alone could never have reached
it. A refresh also refuses to START while the reconfiguration barrier is up,
since the coordinates it would read are about to move; the caller reports "no
token" and the client retries after the edit.

### 6.1 Why a transport edit tears the tunnel down instead of answering `409`

The obvious cheaper contract is to REFUSE a transport edit while a tunnel is live
(`409`, "disconnect first") and check-and-write under the existing lock. That
deletes `reconfigure()` and everything it carries — the per-instance barrier, the
recovery index, cancel-and-await on two task families, the shielded write — from a
manager that is already large. It was rejected for one reason: **a transport edit
is most often made because the tunnel is broken, and a broken tunnel is exactly
what does not report itself as down.** A crew whose host moved, whose port was
taken, or whose AMI runs a different remote user sits in `connected` or
`connecting` while being unusable; `409` would answer "disconnect first" to a user
who is editing precisely because connecting is what stopped working, and it hands
them a two-step where the failure mode of forgetting step one is a silent
mismatch between the record and the live forward.

The machinery is also not paid for by this feature alone. Every piece exists
because a tunnel's coordinates can change under a task that already read them —
which is equally true of the self-heal and token-refresh loops, where the same
coordinate-staleness hazard lives. Making the
edit path safe hardened those seams rather than adding a new hazard: the barrier
is what stops a backed-off self-heal from reinstalling a tunnel to a machine the
user has moved on from, with or without an edit in flight.

What the design deliberately does NOT do is reconnect afterwards. Saving ends
disconnected and the row offers **Connect**, because any automatic reconnect races
an explicit Disconnect arriving mid-save. So the cost is bounded: the save closes
what its own edit invalidated, and never reopens anything on the user's behalf.

---

## 7. Security model

- **Owner-only, never via Slack.** A Slack-origin `X-Session-Key` is rejected.
  `_guard` then checks in two steps: no `request["user"]` (set by the token-auth
  middleware) answers `401`, and an authenticated identity that is not the
  dashboard owner (`is_owner_dashboard_request`; app tokens and the per-user
  tokens messaging transports mint) answers `403 owner_only`.
- **Loopback-only forwards.** `ssh -N -L 127.0.0.1:<local>:127.0.0.1:<remote>`,
  with `AddressFamily=inet` to avoid an unexpected `::1` bind, `BatchMode=yes`
  so a missing credential fails fast instead of prompting, and
  `ExitOnForwardFailure=no` so a `LocalForward` the user's ssh_config adds for
  the host on another port, already held by their own ssh session, cannot end
  the tunnel. The tunnel's own forward failing to bind is still a detected
  failure rather than a silent hang: ssh names that port on stderr
  (`cannot listen to port: <n>`, kept on by the `LogLevel=INFO` pin), and the
  stderr drain ends the child on it, at connect or later, so the connect fails
  or self-heal runs with the same
  `ssh forward bind failed` error; a line naming another port neither ends the
  child nor classifies a later exit as a bind failure, while a forward the
  ssh_config adds on the tunnel's own port number prints the same line and
  counts as the tunnel's own.
  `-N` without `-f` is deliberate: `-f` would fork ssh
  into the background and leave the gateway unable to supervise or kill the real
  forwarder. The multiplexing pins in §9 close the same hole from the
  ssh_config side.
- **No local shell.** `ssh` is always spawned with an argv list, so `ssh_host`
  cannot inject local shell syntax; `ssh_host`/`remote_bin` are
  injection-validated immediately before every command line is built (§11).
- **Tokens.** Short-lived bearer tokens (`MAX_SESSION_TTL_SECS` caps the session
  at 20h) minted over SSH, returned only to the in-memory caller, never logged,
  and never present in list/status payloads. The mint's failure path carries a
  bounded stdout tail that is token-substituted and credential-redacted first,
  and the scan window is bounded because the redaction regexes hold the GIL.
  Its stderr is redacted whole, off the event loop, and only then cut to the
  same window size (the end for the mint, the start for a remote subcommand),
  so no cut separates a secret from its label. Every one-shot ssh run
  (mint, remote subcommand, diagnostic probe) reads its pipes through
  `token_mint.communicate_capped`, which keeps each pipe's first and last
  `_KEPT_PIPE_BYTES` (256 KiB) and drops the middle, along with the line each
  cut splits, so a remote that prints without end costs bounded memory.
- **postMessage relay.** The parent validates every embedded-frame
  `event.origin` against an exact loopback http origin (`127.0.0.1`, `localhost`,
  or a single-label `*.localhost`) **and** requires the port to belong to a
  currently-warm tunnel before trusting any message. The kinds it accepts are
  the ones `InstancesViewport`'s `onMessage` handles (unread slots, auth expired,
  switch instance, readiness and boot, lease alive, chained-crew, crew pin, stable order,
  focus mode and chrome, cursor-away watch and cancel, scroll-touch watch and
  cancel, clipboard image, drag gaps, native notify, pane active slot);
  a switch target is re-validated against the known instance list; a
  `relay:<endpointId>` target (a pane's Remote Crews row) brings an open relay tab
  forward, or for a Crew this window lists brings Local forward and opens it from
  the top bar (`?relay_crew=`), whose cover and refusal notice say how it went;
  any other id does nothing (`lib/paneRelayCrews.ts`). In the desktop app the host
  model sent to the pane in front carries those rows (`relayCrews`: endpoint ID, name, type, the relay's
  state words, last seen, open and current; never the Crew's URL, a token or
  the account), so the
  switcher an SSH Crew draws lists the Remote Crews too. `relayCrewsFailed` says
  the window's latest read failed (the rows are the last ones loaded, none on a
  first read), and that switcher then shows the same notice the top bar's group
  does. Opening that switcher posts `mc-relay-crews-watched` up, and the host
  re-reads its list as its own switcher's open does (`useRelayViewerCrews`'s
  `refreshOnOpen`: no re-read within 5 s of an answer, and the 15 s pace for an
  offline Crew for a few minutes), accepted only from the pane in front, the one
  sent the rows. `mc-native-notify`
  carries user-visible text, so it is accepted only from a resolved tunnel origin
  and only when every field has exactly the expected type
  (`parseNativeNotifyEnvelope`), with title, body and tag bounded.
  `mc-pane-active-slot` is accepted only from a resolved warm tunnel origin, and
  its key is shape-checked (`isPaneSlotKey`, `[A-Za-z0-9._:-]{1,259}`: the gateway's 249-character
  slot-key cap plus the `dashboard:` prefix) before it
  is stored under the instance id that origin resolved to. The parent's outbound
  `postMessage` to a direct pane is addressed to that pane's exact loopback
  origin. Only an opaque relayed pane, whose origin is `null`, is posted with
  `*`, and always to that iframe's own window (`paneTargetOrigin`); messages from
  either kind are still attributed by source window plus origin
  (`resolvePaneBySource`). Inbound, the
  pane accepts the host model, the ready ack, `mc-open-slot` and `mc-open-member`
  only from `window.parent` (whose origin the pane's CSP `frame-ancestors` pins).
- **Pane MessagePort (RFC `rfc-remote-crew-pane-relay`, Phase 3, partial).** Once
  a pane has received the first host model by `postMessage` (which is how it
  learns the host's origin), it sends `mc-pane-port-hello` and the parent answers
  only the window it mounted for that pane (`event.source === iframe.contentWindow`)
  with one `MessagePort` (`lib/panePort.ts`), addressed to the origin the hello came
  from: a direct pane's loopback origin, or `*` for a relayed pane, whose opaque
  origin cannot be named. A reload says hello again and gets a fresh port; the old one
  is closed, as is the port of a pane that leaves the warm set. What the pane
  sends over its port goes through the same handler as a window message, as that
  pane's own; the parent's model, scroll-touch, cursor-away and clipboard replies
  go over the port when there is one and by `postMessage` when there is not, and a
  pane that never says hello keeps `postMessage` for everything. The pane hands each
  port message to its listeners as a `message` event from its parent at the recorded
  host origin. Only the unread count, drag gaps and those replies use the port so
  far; the other senders move in later changes.
- **Last-chat hint on reconnect.** A pane's own `mc-active-slot-<mode>`
  lives in its origin, which carries the tunnel's local port, so a reconnect on a
  new port starts the pane with empty storage. The pane therefore reports its
  active chat (`mc-pane-active-slot`), and the hub keeps one last chat per
  instance id in its own storage (`lib/paneLastSlot.ts`). The hub adds
  `lastSid=<chat>` to the pane URL only when it next loads that pane: the src is
  computed once per port, token and Retry count, so recording a new chat never
  changes the src of a pane that is already loaded. The pane uses the hint once,
  for its first automatic pick, and only if that chat is still in its own slot
  list. It is not a `?sid=` deep link: a gone chat falls back to the stored chat,
  then the first chat, with no error banner. On a Shared Crew that first chat is
  the first one no other person started, or a new chat when there is none
  (`pages/chat/sharedCrewLanding.ts`). Its one other writer is an accepted
  crew deep link whose select is about to (re)load the pane (below).
- **Crew deep link.** `kirocrew://chat?crew=<crew id>&sid=<key>` opens a session
  on a remote crew (`website/src/lib/crewDeepLink.ts`; the desktop grammar is
  `website/electron/deep-link.js`). `crew` is the registry id, never the display
  name (names are not unique); the key follows the slot-key rule capped at 128
  characters, within the hint store's limit. The resolver rebuilds it as
  `/chat?crew=<id>&crewSid=<key>`, with no `sid`, so an older hub never opens a
  same-named local session; a `crew` that is not an id becomes the value-free
  `/chat?crewError=1`. The app window host sends the same route when a window a
  crew serves asks to show one of its sessions (app-kit-platform, *What a window
  the user is acting in may ask of the shell*). The hub runs the link (pane
  switch, connect rule) only from the native navigate channel, and matches the
  id against a crew list read fresh for the link (not the cached
  `['instances']`, which can still say
  `connected` for a tunnel that died while the window was hidden). The same
  route on the dashboard's own address only opens the crew window (below). The newest
  native link wins: a crew link whose read answers after a later link arrived,
  or after the user switched panes, is dropped silently. A link that arrives
  before a reloading window has restored its remembered pane wins over that
  restore, which then finds no pane to restore. A
  malformed link, an unknown id, a crew turned off, a crew with no dashboard
  pane, or a list that failed to load each raises its own message in the shell's
  error banner (`agentSwitchNotice`, drawn over every local page and above the
  crew window), so the user reads which one to fix, and opens nothing: only the
  local crew comes forward so the banner is on screen.
  - **Connect rule.** With auto-connect on, the link selects the crew the way a
    tab click does, connecting it if needed. With it off, the link never brings
    a tunnel up: it asks with `onlyIfConnected` and, if no tunnel is up, refuses
    with "crew not connected".
  - **Delivery.** The hub holds one pending key in total
    (`instances.pendingPaneSlot`, shared with a bot click, below; a newer link or
    click replaces it, a switch to another pane or that pane going away drops it)
    and posts `mc-open-slot` (key only)
    once the pane is ready for a page loaded after the link (a pane whose tunnel
    died waits for its reconnect's reload). The pane opens it with the nav intent
    a local session link uses, from any page, and a gone chat gets the usual
    notice. When the link's select starts a connect (auto-connect on, and no pane
    yet or a tunnel that is down), the key is also written as the last-chat hint,
    so a remote crew on an older build, which ignores the message, still opens it
    on load; in every other case (auto-connect off, a live pane) only the crew
    switches there. Known limit: a dead forwarder the gateway has not noticed yet
    still reads `connected`, so the key reaches the pane on screen, which a tab
    click would show just as broken.
  - **On the dashboard address.** `/chat?crew=<crew id>&crewSid=<key>` (and
    `/chat/<slug>?…`) typed or linked into the hub's own address opens that
    session in the crew window over the local chat page, the window the
    sidebar's crew rows open (`useCrewAddressLink`). It runs in the hub only,
    never in a pane, a popout or an `/embed/` frame (the embedded chat keeps its
    own `?crew=&key=`), on every new address entry that carries the route. It
    drops `crew`, `crewSid` and `crewError` from the live address at once (the
    chat page's URL writer copies every other param, so a reload never re-reads
    them; it copies the router's committed search, which can still hold the
    route while the replace's transition is pending, so it leaves out each of
    the three the live address no longer carries, `withoutSpentCrewLink`),
    forgets a remembered pane and brings the local crew forward, then
    checks the id against the shared `['instances']` list: a malformed link, an
    unknown id, a crew turned off, a crew with no dashboard pane or a list that
    failed to load raises the same message as the native link and opens nothing.
    A link whose list read answers after a newer address link arrived, after
    the user picked or opened a session or closed the window, or while a crew
    pane is in front or another page is shown, opens nothing and shows nothing.
    It has no connect rule: it never switches to the crew's pane and never
    starts a tunnel, because any web page can open a dashboard address. A crew
    that is not connected opens the window in its not-connected state, which
    goes live once the tunnel is up; known limit: a crew outside the warm set
    stays not connected until the user connects it from its tab. The address
    takes no `sid`: a `sid` beside it is read as a local session, as always.
- **A bot on another crew.** A click on a bot in the Bots page's other-crews
  section (`pages/members/OtherCrewsBots.tsx`) selects that crew the way its tab
  does, then holds the bot's roster name in the same single pending slot a crew
  deep link uses (a newer link or click replaces it; a switch away or the pane
  going away drops it; a pane the select reloads gets it only for its new page).
  Once the pane is ready the hub posts `mc-open-member` (name only, to the pane's
  exact origin), and the pane opens `/members?member=<name>` with the nav intent
  a local link uses, from any page, without a reload: a page with unsaved changes
  is asked first, and a name the crew no longer has gets the Bots page's usual
  handling. The pane takes a non-empty name of at most 128 characters, the
  length the hub's bot read keeps; a roster name is free text, so it is encoded,
  not shape-checked. No capability is read and no last-chat hint is written: a
  crew on an older build has no listener for the message, so it shows the page
  its tab would.
- **Active pane on reload.** `mc-active-pane` in sessionStorage
  (`lib/activePaneMemory.ts`) stores only the crew id, never a port or token.
  Reload keeps it. A new window starts empty and opens on Local. The first
  instances poll restores it once through the viewport's own connect, the one
  Retry uses, with the same connect condition as a tab click. An id that
  is not a switcher tab falls back to Local and is dropped. A crew picked, or
  a crew deep link opened, before that poll wins. Embedded panes never save or
  restore it.
- **Why a connect failed, on the pane.** Every pane connect path (tab click,
  auto-connect, auto-warm, Retry) runs `connectInstanceInto`, which stores a
  refused connect's message per crew (`instances.connectError`). The in-pane
  panel shows it after Retry's own error and the polled `status.error`, so a
  crew whose tunnel is up but whose gateway is not still says why. A connect
  that warms the crew clears it, and so do leaving the crew and dropping its
  warm entry.
- **Auto-connect backoff.** The fan-out (`useAutoConnectInstances`) runs on
  every `['instances']` poll (60 s), so a crew whose connect keeps failing would
  be dialled once a minute all day. After each failed auto-connect the crew
  waits `connectBackoffDelay(failures)` before the next one
  (`website/src/lib/connectBackoff.ts`): `CONNECT_BACKOFF_BASE_MS` (one poll)
  after the first failure, doubling after each, capped at
  `CONNECT_BACKOFF_MAX_MS` (30 minutes). A short drop still comes back on the
  next poll. Returning to the window fans out like a poll, so it does not try
  a crew that is still backing off: the 20 s per-attempt cooldown keeps
  guarding focus bursts, and the backoff decides on top of it. A refused key
  does not change when the window regains focus, so letting focus skip the
  wait would bring back a dial on every return to the window.
  The relay Crew prewarm (`useCrewWarmKeeper`) uses the same record, keyed by
  `relayCrewKey`. Only these background connects are held back: a tab click,
  Retry or Connect in Settings always connects and clears the record
  (`connectInstanceInto` with `via` `select` or `retry`, and both Settings
  panels' connect), and so does bringing a relay Crew to the front, a connect
  that writes the crew's warm entry, or a prewarm that opens its pane.
  The record is per window and in memory, so a reload starts it again.
- **CSP.** `frame-ancestors` is `'self'` plus the exact parent origin carried in
  the minted token's signed `embed_parent_port` claim, never a wildcard and never
  a hardcoded port, so a local page with no validly-signed token can never frame
  the dashboard. The claim survives the link-to-session exchange and every
  `/api/auth/refresh` rotation: it rides on the refresh chain the link opens and
  on each access token a rotation mints, so a pane reloaded after a refresh keeps
  its parent.
- **App web origins in a pane.** The same claim lets the crew serve an app's web
  origin (`http://<app>.apps.localhost:<pane port>`) on the pane's forward port,
  which is not one of the crew's dashboard ports: the crew's token layer records
  the pane port and its parents from a pane token it authenticates, and its app
  web origin router admits only recorded, unexpired ports (App Kit spec §18k).
  An SSH mint also passes the forward's local port, so the token carries a signed
  `embed_forward_port` and records only that port. The hub sends it as the
  `KIROCREW_EMBED_FORWARD_PORT` environment variable of the remote `kirocrew
  token` (which turns it into `/api/token/local?embed_forward_port=`), not as a
  flag, because a crew whose CLI predates the claim would refuse an unknown flag
  and fail the mint. An `embed-token` mint for this gateway's own page carries
  it as the hop port; a mint lent to another gateway, a chained mint and an SSM
  mint carry none, and the crew then records the port in `Host`. It rides the
  link-to-session exchange and every rotation like `embed_parent_port`.
- **Untrusted ssh stderr.** A proxy banner is ANSI-stripped, credential- and
  exfiltration-redacted, and truncated before it is surfaced in status, and it is
  a secondary detail only: failure *classification* keys on real ssh signals, so
  banner prose can never be read as an auth verdict. When a classification phrase
  matched, the fixed-width truncation window is centered on the matched phrase
  rather than the head of the buffer -- on the phrase itself, not its line, since
  the proxy controls the buffer and can make a single line arbitrarily long -- so
  benign stderr written earlier (e.g. arbitrary `LocalCommand` output) cannot
  consume the budget and truncate the classified reason out of the surfaced
  detail.
- **Untrusted SSM close notice.** The session-manager plugin prints every close
  notice to its *stdout*, so an SSM forward pipes that stream too and drains it
  in the background for the tunnel's life. The buffer is bounded the same way
  stderr is, and is ANSI-stripped, control-stripped and credential-redacted at
  read, before any matching. Matching is line-anchored on the fixed literals the
  plugin prints, so the session banner and per-connection lines cannot be
  mistaken for a close notice. The service-supplied reason text inside a notice
  is a **classification signal only**: it never leaves the classifier, so it
  reaches neither the operator nor the log, and every surfaced message is
  composed from this repo's own wording. A notice whose reason is unrecognised,
  or absent, is reported as a plain AWS-ended close rather than given a cause
  the stream does not establish.
- **Trust root.** `<data-home>/run/` (the run-marker dir) is on the
  `is_sensitive_path` floor, so agent file tools can neither read nor write it.
  See §12 and [security.md](security.md).
- **SEL audit trail.** Every control-plane action is audited, reads included.
- **An add link fills in a form, nothing more.** The desktop app's
  `kirocrew://remote-crew/add` link can be opened by any program or web page
  that can hand the OS a URL, so it reaches no control-plane call: it writes the
  add form's draft in the dashboard's memory and opens the page. The record is
  created only by the user's Add click, through the same validation as typed
  input. That click is the trust decision: from it on the crew is one the user
  added, so with **Auto-connect crews** on (the default) its tunnel opens once it
  is added if it falls inside the warm set (§4, item 2), as for a crew typed by hand, and
  otherwise when it is opened. That is why the form names the link and
  its SSH host. See [Adding a crew from a link](#adding-a-crew-from-a-link).
- **Addressing fields locked for a correlated cloud instance.** `PATCH
  /api/instances/{id}` rejects an edit to `connection_method`/`ssm_target`/
  `aws_profile`/`aws_region` (`400`, `code: "cloud_instance_addressing_locked"`)
  when the instance's current `ssm_target` matches an EC2 instance id in the
  cloud launch job store (`kiro_crew.cloud.connect.is_launched_instance()`) —
  i.e. Kiro Crew provisioned it, as opposed to a hand-added SSM record. These
  four fields are how `coordsOf()` (`RemoteCrewPanelCrewRow.tsx`) builds
  `{profile, region, instanceId}` for Stop/Start/Delete; rewriting them on a
  correlated instance leaves those actions unable to resolve the real EC2
  stack, which then keeps running and billing with no dashboard path to reach
  it. The dashboard already freezes these fields client-side for a correlated
  instance and never sends them; this is the server-side backstop for any
  other owner-authenticated caller (CLI, script, the agent itself). A
  hand-added SSM instance is unaffected — its `ssm_target` won't match any
  launch job, so the lock never engages.

---

## 8. Using it (step by step)

1. **Enable** on the hub: `kirocrew config set instances.enabled true && kirocrew restart`
   (or the Settings → Remote Crew toggle, then a restart).
2. Open the dashboard and go to **Settings → Remote Crew**. This panel is the
   control plane only; it does not embed remote dashboards. See
   [The Remote Crew page](#the-remote-crew-page) for its layout.
3. **Add** an instance: **+ Add Crew → Connect a machine you have**.
   - *Name*: any label.
   - *SSH host / alias*: what you would type after `ssh` (see §9).
   - *Remote port*: the port the remote gateway listens on. Instances may share
     it — the local forward port is allocated independently.
   - *Token TTL*: default `20h`.
   - *Remote kirocrew path*: only needed when `kirocrew` lives somewhere
     non-standard on the remote.
4. Click **Connect**. The hub opens the tunnel and mints a token.
5. **Switch** panes from the switcher in the top header (the **Local** chip,
   always shown, returns to your own dashboard). In the Electron shell, Cmd/Ctrl+digit jumps
   between panes in switcher order. Each row names its tunnel state in words on
   screen next to the status dot — colour is reinforcement, not the carrier, so
   the row that errored is findable without hovering every entry. Crews you switch
   between often can be PINNED beside the trigger as chips, so the switch costs no
   dropdown click — see [Pinned crew chips](#pinned-crew-chips). While a crew's
   pane fills the page, the browser tab is titled with that crew's name instead
   of the hidden local page. A switch also moves the keyboard, as a relay
   Crew's pane does: the pane in front gets focus while the window is active,
   or once it is active again (its own last-focused element comes back), a
   pane still loading gets it once it is ready, a pane under a menu or dialog
   of this window gets it once that closes, and a pane that goes behind or
   under the connecting or error panel gives it up. So a shortcut typed right after a switch reaches the crew on
   screen. While a crew covers Local, the local chat shortcuts (next and
   previous chat, chat jumps, recent chat) do nothing, so they cannot change the
   hidden local chat (`useFrontPaneKeyboard`, `useKeyboardShortcuts`).
6. **Diagnose** a flaky instance (runs the ladder), or **Disconnect** it, from
   its row's details. A row shows one main action for its state; **Diagnose**,
   **Edit settings**, **Remove** and the rest sit behind the row's chevron, so
   everything past the main action is one click deep. A Diagnose verdict
   taken while the crew was not connected goes away on its own once that same
   crew shows Connected, auto-connect included, so it never sits beside a
   healthy row. A verdict taken while the crew was connected stays until it
   is dismissed or replaced.

### The Remote Crew page

`RemoteCrewPanel` (`website/src/pages/settings/`) draws three sections and one
modal:

- **My Crews** — every crew this gateway added or launched, a launch still
  creating its machine, and the person's own relay Crews: the relay list's
  `PERSONAL` entries (their own machines hosting on their sign-in), drawn after
  the other rows as `SharedCrewsCards`' rows with the **Private** tag
  (`usePersonalRelayCrews`, `PersonalRelayCrewRows`). Those show while the
  other rows are loading or failed to load, and hide while the relay list is
  hidden. The
  header carries the count of all of them, Refresh (which also re-reads the relay
  list) and **+ Add Crew**; the "no crews" text shows only when none of them is
  there and the relay list has answered, not while it is unread or its read
  failed.
- **Shared with me** — the Shared Crews this person can open over the relay
  (`SharedCrewsCards`, the list behind the header switcher's Remote Crews
  group, in the desktop app and a browser alike), every entry but the
  `PERSONAL` ones, with the admin note; hidden while the relay viewer is off.
  Where the page has no **My Crews** section (management off, owner or not),
  `SharedCrewsCards` draws the `PERSONAL` entries itself in a **My Crews**
  section above it, only when there is one.
- **Settings** — the **Use Remote Crew** switch (owner-only
  under `config.access`, drawn only while the instances list read succeeds;
  turning it off writes `instances.enabled` false and the page then shows the
  off card with its restart note, and the same switch, off, alone in a
  Settings section below `SharedCrewsCards`), **Auto-connect crews** and the
  default destination crew.
  The personal **Remote Control** card (Turn off) sits below it, at the foot
  of the page: Settings > Advanced is not routed, so it cannot move there.

**+ Add Crew** opens a modal with two choices. **Set up a new Crew** shows the
built-in launcher (the AWS prerequisites checklist, the launch form and the
progress card) or the lane an edition draws; **Connect a machine you have**
shows the add form. Both forms' state is held by the panel and the store
(`crewForms`), so closing the modal and opening it again loses nothing, and the
setup form's provisioner and preflight queries run only while it is on screen. A
successful add closes the modal: the crew is a row of My Crews. A launch keeps
running when the modal closes, and shows as a row of My Crews. A
`kirocrew://remote-crew/add` link opens the modal on the add form.

A crew row, collapsed, shows its icon, name, status (Connected, Disconnected,
Stopped, Connections: Off; Deleting… or Stopping… while a delete or stop of
that cloud crew is in flight, since its tunnel reports Connected until the
machine is gone) and source badges (**EC2** and **SSM** or **SSH**),
any blocking tag (**Needs sign-in**, **Can't connect** for a tunnel error, the
**Behind** version badge), and ONE main action for its state, in this order:
an armed confirm or a teardown in progress holds the slot; then **Start** for
a stopped cloud crew (before sign-in: signing in needs it running), **Sign in**
(opens the details on the sign-in block), nothing for a crew switched off, **Diagnose** for a tunnel error, the
**Update** control while the crew is behind, **Open** (switches to the crew
as its switcher entry does, `useSelectInstance`) for a connected crew with a
dashboard, with a finished update's outcome beside it, and otherwise **Connect**. A connected fargate crew has no main
action: it has no dashboard to open.

The chevron (a disclosure button with `aria-expanded`) opens the details: the
instance or host with its region, the port, the Connections switch, who manages
the crew, why it needs attention (the tunnel error, the stopped note or the
missing sign-in), a contribution's detail, the fargate turn URL, the sign-in
block, and the other actions: Connect or Disconnect, Diagnose, Edit settings,
then Stop / Start / Delete… for a correlated cloud crew or Remove… for any other.
These replace the old overflow menu; a contributed provisioner's menu items keep
a small menu of their own there (`remoteCrewRowActions`). A row that needs
sign-in opens with its details showing, also when the box check reports it
signed out after the row first drew. While a confirm is armed or a teardown
runs, the other actions stand down.

A launch still creating its machine is a **Setting up** row. Its status (for
example "Setting up · 2 of 4") is a disclosure button that opens the launch
steps, "Keeps running if you leave this page." and the Cancel that removes the
crew. While the provision step runs, a line under the status shows the time
since Launch (cloud.md). While the launch is `awaiting_signin` the status reads "Waiting for you
to sign in · 3 of 4" with the key mark, the sign-in step shows the key instead
of a spinner, and the row shows the same sign-in box as the setup card
(`SigninPromptBlock`: code, Copy, Open sign-in page) outside the disclosure, so
the code is visible without opening the row or the Add Crew modal. A polite
status region announces the code once when it arrives. From "Yes, remove",
through the list's and the polled copy's re-reads of the job, and while the
gateway holds the accepted Cancel (`cancel_requested` on the job), the button,
here and on the setup card, reads "Cancelling…" and stays disabled until the
launch acts on it. A
cancelled launch keeps its row while its instance is deleted, and for 2 minutes
(`LAUNCH_CARD_SHOWN_MS`) after the job's last write: the status is a
**Cancelled** badge and a line under it reads
"Removing <tag>…" with a spinner, then "Removed <tag> after cancellation." once
AWS confirms, or the error when the delete failed or did not confirm. The list
keeps polling while a removal runs, and "No crews yet" waits for the row to go.

Every configured row carries separate source and transport badges from the
instance record. `connection_method="ssm"` shows **SSM**; every other transport
shows **SSH**. A record whose persisted `provisioner_id` is `aws_ec2` also shows
**EC2**, independently of launch-job history. `provisioner_id` is stamped by
`register_instance` on each launch registration and relaunch, and carries the
lane that created the box: `aws_ec2` for the EC2 lane, which is the parameter's
default, and `aws_fargate` for a Fargate task. The two are separate from
`connection_method` because a Fargate task is reached over the SSM transport
without being an EC2 instance, so the pair `connection_method="fargate"` with
`provisioner_id="aws_fargate"` is the ordinary Fargate row. A record created
before the field existed carries `""` until its next relaunch, and until then
the launch-job correlation supplies the EC2 badge and posture. A hand-added
record with no known provisioner shows only its transport rather than being
guessed into an EC2 category.

One residual for operators: an EC2 row registered before `provisioner_id`
existed whose launch job has since been garbage-collected shows only its
transport badge, and Remove on it is NOT confirm-gated — Remove could stop a
billing machine without a warning — until a relaunch stamps it. Relaunch the
crew to get the guard now, or check the AWS console before removing. A one-time
heuristic backfill was judged and rejected: stamping rows whose `ssm_target`
sits in a known launcher region would mis-stamp hand-added SSM crews in that
region, and a wrong `aws_ec2` stamp produces a false billing warning and a
false "delete it in the AWS console" remedy on a machine the launcher never
created. `provisioner_id` is data the launcher records at registration, not a
guess inferred later.

Renaming a crew is done from **Edit settings**: its Name field writes through
the same `PATCH /api/instances/{id}` as every other field, and the registry
persists the new name. A successful save invalidates the shared instances
query, updating the list and pane labels; an API rejection stays beside the
open draft instead of closing the form. The held draft is keyed only by crew,
so an in-app route remount reopens that crew's full form, and choosing Edit
settings again on the same row reuses the draft. Switching to another row while
a draft exists is refused until Save or Cancel, so unsaved work is never
cleared by changing rows.

A save is bound to the form that started it. While its request is in flight, that
form freezes its fields, Save, and Rebase. The exit button reads "Stop waiting"
while pending and stays enabled. It aborts the request client-side, refreshes
the instances list, and returns the form to editable with its typed draft kept.
The client cannot tell whether that save landed; the refreshed list shows the
current state. An inline status names that outcome and offers
Save again or Cancel. The refresh shows a save the gateway already applied;
stopping the wait does not undo it. When no save is pending, the button reads
"Cancel". Navigating away also aborts the request; the held draft is restored on
remount, enabled for another save. The server may still apply a request despite
the client cancellation, even after that one refresh;
the shared `['instances']` cache is re-read every 60 seconds by the instances
viewport and on window focus (while the feature is on, § 2), so the list shows the
server's record within a minute. If the record changed meanwhile, the shared Rebase path reconciles the
restored draft with the record that exists now.

An unsaved edit is held by the PANEL, keyed by crew, not by the form component.
The crew list unmounts for any number of reasons the form cannot see — the agent
hand-off navigates out of Settings, and so does any sidebar click — and an edit whose only home was the
form's own state came back silently reverted to the stored record. Because a
guard can only refuse the exits it enumerates, the values are lifted instead of
defended: the form is re-seeded from that draft when it remounts. The draft carries
its **baseline** — the record it was typed against — and not just the values:
re-deriving the baseline from the current `inst` on remount would rebase a stale
draft onto a newer poll, so a port someone changed from the CLI meanwhile would
read as a difference and be written back to its old value by a save the user
thought only touched the host. One snapshot anchors everything: `dirty` and the
request body both measure against that baseline, so a restored draft is unsaved
work rather than a clean form, and a field the user never touched is never a
difference. Only three things clear it: **Cancel** (the user choosing
to discard), a successful save, and the crew ceasing to exist. That last one is
anchored to the crew's EXISTENCE rather than to the Remove button, so a removal
from the CLI or a cloud Delete clears it too — ids are derived from the name, so a
crew added afterwards can land on the same id, and a surviving draft would remount
on a different machine and let Save overwrite settings the user never typed. It is
gated on a SUCCESSFUL poll, so an errored fetch is not read as "all crews gone"
and does not throw unsaved work away.

A live id is not proof of a live RECORD, though: a crew removed and recreated under
the same derived id between two polls never leaves the list. So the draft is also
checked against the record's **machine-addressing** fields (`connection_method`,
`ssh_host`, `remote_port`, `ssm_target`, `aws_profile`, `aws_region`). When one of
those moved externally, the form says so, names the fields, and **withholds Save**
until the user adopts the current record. This is deliberately not a silent choice
either way, because the two situations that produce the signal are
indistinguishable from the client and want opposite outcomes: a concurrent CLI edit
should keep the user's typing, while a replacement must never receive it — only the
person looking at the row can tell which happened. A label or lifetime changed
elsewhere does NOT trigger it: that cannot make this a different crew, and the
baseline diff already stops the save from reverting it.

Adopting the record is a **three-way merge**, with the draft's original baseline as
the merge base: fields the user typed are kept, every field they did not touch is
taken from the record that exists now, and the baseline advances to it. Keeping the
old values wholesale would convert untouched-but-stale fields into deliberate
writes — the very clobber the baseline exists to prevent.

A save that tore the tunnel down also drops the crew's WARM pane. That pane is an
iframe holding the old local port and token, so once the tunnel behind it is gone
it cannot be revived by reconnecting — it would reuse a credential the new tunnel
never issued and sit on 403. The decision reads the saved record's own status
rather than guessing from which fields changed, so a name-or-ttl-only edit (which
tears nothing down) keeps its working pane. Opening a DIFFERENT crew's editor while one
holds unsaved changes is still refused outright — that is about two editors being
open at once, not about the unmount — and the refusal renders at the row that was
clicked, so it reads beside the Edit settings button that was pressed.

> Prerequisite: you can already `ssh <ssh_host>` non-interactively from the hub
> (a valid key or cert in your `ssh-agent`, no password prompt), and the remote
> has `kirocrew` installed with a gateway running on its loopback port.

### Adding a crew from a link

A page that lists a user's machines can hand one to the desktop app with

```
kirocrew://remote-crew/add?host=<ssh host>[&user=<u>][&port=<n>][&name=<label>]
```

The app comes forward on **Settings → Remote Crew** with the add form filled
in and a line above the fields saying the values came from a link. The link
fills in fields and does nothing else: no record is written and no tunnel opens
until the user presses **Add remote crew**. That click is the decision to trust
the host. After it the crew is handled like one typed by hand: with
**Auto-connect crews** on (the default) it connects once added if it falls inside
the warm set (§4, item 2: the `instances.warm_set_cap` Crews opened most recently, then the
rest in the order they were added) and otherwise when it is opened; with it off
it waits for **Connect**.

| Key | Form field | Rule |
|---|---|---|
| `host` (required) | SSH host / alias | With `user`, the field gets `user@host`. The result must pass a copy of `validate_ssh_host` (§11). |
| `user` | SSH host / alias | The user part of `user@host`; refused if `host` already names one. |
| `port` | Remote port | The REMOTE GATEWAY's port, `1`-`65535` with no leading zero. The port ssh dials, like the user's identity and jump hosts, stays in `~/.ssh/config`, as for a crew typed by hand. |
| `name` | Name | Not blank, at most `INSTANCE_NAME_MAX` characters, no control or invisible formatting character. |

`website/electron/deep-link.js` resolves the link. It refuses, with a logged
reason and no other effect, a link over 8192 characters, a path other than
`/add`, a key outside the four or a repeated one, credentials or a port in the
authority, a fragment, and any value outside its rule. An accepted link becomes
the route `/settings/instances?host=…[&port=…][&name=…]`, rebuilt from the
checked values and delivered over the `navigate` channel the native menu uses.
The shell's handler (`lib/remoteCrewAddLink.ts`) is the only reader of that
query: it brings the local Crew forward (Remote Crew is its page), asks the page
on screen before leaving it, hands the values to the store
(`prefillCrewAddForm`) and opens the bare `/settings/instances`. The page never
reads its own URL, so a browser opening the same address fills in nothing.

The add form holds one draft, so the newest link replaces whatever it held,
typed values included. Each link bumps a counter that keys the Remote Crew
panel, so a panel already open remounts with the Add Crew modal open on the add
form with the newest values, and the form scrolls into view once on that mount.
A later visit, with the link's values already taken by the form, does not open
the modal on its own. The link stays on the
draft while the user edits it, so the line naming it stays too; a successful Add
or a form cleared back to its defaults drops both. A link opened while Remote
Crew is turned off waits in the draft until the add form can show it.

### Pinned crew chips

Switching between two crews through the dropdown costs a click every time. Two
chips are always shown: **Local**, the place every crew is reached from, and the
crew on screen. Any other crew can be PINNED from the pin icon on its own
dropdown row (lit for pinned, unlit outline for not), which lifts it out of the
menu into an always-visible chip beside them. Local's row has no pin. Nothing is
pinned by default. A chip click only switches crews; only the `▾` caret, always
shown and bordered, opens the menu.

The pin sits on the row rather than in a second list of the same crews below it,
and it is a SIBLING menu item of the row's switch target rather than a button
inside it: a `menuitemradio` may not contain another interactive element, so a
nested pin would be invalid ARIA and unreachable by the menu's own arrow keys.
Clicking a pin toggles it and leaves the menu open, so several crews can be
pinned in one visit without navigating anywhere.

Pinning is per crew rather than one expand-everything switch because the header's
budget is a PIXEL budget, not a crew count: three crews named after real hosts
outgrow it while six short names fit. Choosing WHICH crews are worth header space
is what keeps that budget spendable on the ones actually being switched between.

| Concern | Behaviour |
|---|---|
| Storage | `localStorage` key `mc-crew-switcher-pinned`, a JSON array of instance ids. A stored `__local__` (the local dashboard, pinnable before Local became an always-shown chip) still parses and changes nothing. A module-level store broadcasts changes, because several bars in one realm are mounted at once and hidden with `display:none` rather than unmounted — a per-component hook would leave a hidden bar on a stale value until it remounted. A remote pane's embedded bar is a separate cross-origin realm and does not read that store: the parent relays its pin set into each pane (`pinnedCrews` in `mc-host-model`) and a pin toggled in a pane posts `mc-set-crew-pin` back up, so every bar shares one pin set. |
| Migration | The predecessor was one expand-everything flag, `mc-crew-switcher-expanded`. On first read a `'1'` there still migrates to a pinned `__local__`, which is now a no-op because Local is always a chip. The legacy key is dropped in the same pass. |
| Order | The crew on screen leads as its own chip, then Local (unless Local is the crew on screen) and the pinned chips, then the dropdown. Every chip, the leading one included, only switches crews; the leading chip is a plain tab and does not open the menu. The dropdown TRAILS the chips so it stays adjacent to the last one and reads as "and the rest"; it carries the aggregate unread for every crew not on screen, clipped ones included. The active crew is never also a pinned chip — two copies of one name would spend the budget twice. |
| Width bound | None of its own. The switcher sits in the topbar's left grid track (`minmax(0,1fr)`) inside `.tb-left`, which carries `min-width:0` and `overflow:hidden`, so the track structurally prevents it from reaching the centered search column — see [the three-track topbar](#pinned-crew-chips). The one exception is the phone Bots page, below. |
| Phone Bots page | The phone bar is one row, and on the Bots page the Bot's identity stack is centred on the viewport with a 7rem floor ([crew-mode](crew-mode.md), the phone shell bar). The chip row sits before the drawer toggle, so each pinned chip moves the toggle toward that floor, and no grid track knows the floor. There the page caps the row: `useBarStackCap` measures how far the lead's innermost control, at its 44px touch target, stays short of the floor less 4px, and publishes the row's width plus that room as the row's budget (`setCrewChipRowBudget` in `components/crewChipRowFit.ts`). The sum does not depend on the row's width when measured, so the fit settles in one pass. The row keeps the whole chips that end within the budget (`wholeChipsWidth`) and is capped at the last one's edge, so no chip is cut through. The rest are clipped past that edge and their menu rows say *no room*, as for any cut chip. Only the icon-only chips of that bar (`compact`, below) are fitted. With stable order, the crew on screen is one of the row's chips; when the fit cuts it, it leads as its own chip, as in the default order, and its menu row is not marked *no room*, so the bar always names the crew on screen. On the local Bots page that crew is Local, the row's first chip, which the fit cuts below 330px. With a 34px chip, the caret and the drawer toggle after it, no pinned chip fits below 406px, one does from 406px and two from 482px. Other pages publish no budget, and the named chips are unchanged. |
| Overflow | The row is a single `nowrap` line with `overflow: hidden`, and the chip at the boundary is CUT rather than dropped. Wrapping into a hidden second row would keep every chip whole, but a wrapped row still holds its full ALLOCATED width with the wrapped chips' space empty — which pushes the trailing dropdown away from the last visible chip by a gap that changes with the viewport. Filling the row keeps the two adjacent (measured at the 4px flex gap, asserted by the capture harness). A trailing fade marks the cut edge, so a cut chip reads as "there is more, in the dropdown next to me" rather than as a rendering fault. Cut chips stay reachable in the dropdown, whose row marks them *no room* so a pin with no visible chip does not read as a pin that failed. The pin's accessible name and hint carry the mark everywhere. In the Bots page's phone bar (`compact`), which has no hover, the row also shows it as a muted line under the crew's name (`pinned_no_room`, `aria-hidden` because the pin's name already says it). |
| Phone form | On the Bots page's phone bar (`compact`, which `shellHeader.tsx` sets on the members route of the phone single bar) every chip, the crew on screen included, is icon-only: Local is its house, and a remote crew is a badge (`CrewLetterBadge` in `components/crewStateMark.tsx`) in place of its state dot. The badge holds the crew's icon (see [Crew icons](#crew-icons)), or, for a chip with no icon (a Relay Crew tab), the crew's letters. Neither the name nor the state word is drawn, because that bar shares one row with the page's own controls and the Bot's centred identity stack. Every other surface keeps the named chip, phones included: the chat page's phone bar, the crew strips and an embedded pane's switcher. The badge is the crew's first letter, or the shortest prefix of at most two characters that tells it apart from the other remote crews the switcher lists (`crewBadgeLetters`, case-insensitive). It counts every listed crew, not only the connected ones, so a badge does not change when another crew connects. It is filled with the state colour while the tunnel is live. Otherwise it is outlined in the state colour with a 1px border whose style names the state, so the state does not rest on colour alone: dashed for a tunnel error, dotted while connecting, and solid when stopped or disconnected. A tunnel error or a stopped tunnel also puts a small pip on the badge's outline at its lower right (`BadgeStateMark`), over the icon or the letters alike: Lucide `CircleAlert`, a disc with `!`, for an error, and a filled Lucide `Square` for stopped. That tells the two states a reader acts on apart without the outline and without colour. The pip is absolutely positioned, so the chip is no wider with it, and it is `aria-hidden` because the name already carries the state. While a tunnel connects, the chip shows its spinner in place of the badge. The name and the state stay in the chip's `aria-label` and hint, and the menu rows keep both in words. An icon-only chip is never shrinkable: it has no name to give up. The named chip is unchanged. |

**Why the switcher needs no width cap.** The topbar is a three-track CSS grid:
`minmax(0,1fr) | clamp(240px,22vw,480px) | minmax(0,1fr)`. The search column is a
flow-internal track, not an absolutely positioned overlay, so a wide left cluster
cannot reach it: `.tb-left` is `min-width:0` with `overflow:hidden`, and the track
simply gives the chips less room. That is the whole bound, and it holds at every
viewport width and under the macOS Electron 84px header inset (which narrows the
tracks rather than shifting content over them).

This is worth stating because the obvious alternative is wrong in a way that
already shipped once: a hardcoded fraction. `max-w-[42vw]` on the chip row reached
~538px at 1280px, which under the previous absolutely-positioned search overlay
pushed its available space under the minimum width and unmounted it outright. A
fraction cannot track a viewport-relative sibling; a grid track does it by
construction.


Counting which chips were cut off is read-only and one-directional: the result is
consumed only by the dropdown's rows, which are portalled and contribute nothing
to the header's width, so nothing sized by the measurement lives inside the thing
being measured. The dropdown's own unread badge is absolutely positioned for the
same reason — appearing must not change the button's width, since the chip row is
sized from the space that button leaves. The rule itself (a chip whose trailing
edge passes the row's visible width is cut) is a pure function, `clippedChipIds`,
because jsdom performs no layout and a rendered test could never distinguish a
fitted row from a clipped one. `offsetLeft` is only sound there because the row
carries `position: relative`, making it the chips' offsetParent and putting both
in the same coordinate space as its `clientWidth`. The phone Bots page's fit
does size the row from its chips, and stays sound for the same reason: a
`nowrap` line of chips that never shrink places each chip at an offset that does
not depend on the row's own width.

### Add remote crew and Settings

The switcher's menu ends with two actions behind a separator, **Add remote
crew** and **Settings** (`crewSwitcherActions.tsx`). Managing crews belongs to
the whole window rather than to the crew on screen, so both open the Remote
Crews window over whichever crew is visible instead of that crew's Settings.

| Concern | Behaviour |
|---|---|
| No remote crew | The bar is a single `+` (desktop widths only; a phone's empty header cell stays empty) whose menu is Local plus the two actions. It shows only once the instances list has loaded, and not while the feature is turned off. |
| The window | `remoteCrewsWindow.tsx`: a modal holding today's `RemoteCrewPanel`, mounted once by the shell header and rendered in the global overlay scope, so it stays above whichever pane is visible. Its open state is a module store, like the pins. **Settings** opens it on the crew list. |
| Add-only | **Add remote crew** shows Add a Crew alone; the panel mounts hidden behind it because it owns the add forms' state. The list appears only after a crew is added, a cloud launch is accepted or still pending, or when management is turned off; a cancel closes everything. |
| Closing | Picking a crew closes the window, reselecting the crew already on screen included. A successful chat hand-off closes it and brings Local forward. |
| Local Settings | When Local is visible on a Settings route, the window never mounts a second panel: **Settings** navigates to `/settings/instances`, and **Add remote crew** opens Add a Crew on that page's panel. |
| Inside a remote pane | The window is the host's. The pane's actions post `mc-open-remote-crews` (`{add}`) up, and the host opens its window. They are shown only when the host model carries `crewActions: true`; an older host omits it, so its pane shows neither action rather than a click that does nothing. |

### Crew icons

A remote crew's name is the only thing that tells it apart from the others, and
the Bots page phone bar's chip draws no name. So each remote crew
wears an icon on its chip and its switcher row, and on that bar the icon is the
whole chip. **Local** keeps the house.
The store and the glyphs live in `website/src/components/crewIcons.tsx`, and the Settings picker in `website/src/components/crewIconPicker.tsx`.

| Concern | Behaviour |
|---|---|
| Icon set | Twenty `lucide-react` glyphs, stored by word (`star`, `moon`, ...). None is a glyph the switcher uses for something else: house, lock, pin, cloud. |
| Assignment | The top-level bar assigns an icon to every crew with a dashboard the first time a list read succeeds, before paint. Each new crew draws at random from the icons the listed crews use least, so duplicates appear only once all twenty are taken. A crew no longer listed does not count, so its icon is free again. A failed read assigns nothing, because an empty fallback is not the crew list. |
| Storage | `localStorage` key `mc-crew-switcher-icons`, a JSON object from instance id to icon word, in `DURABLE_PREF_KEYS` so the host backup restores it on a new profile. A module-level store broadcasts changes, for the same reason as the pin set. Every write and every adopt starts from the map in storage at that moment, with this tab's copy filling in only an entry storage lacks, so a tab never writes its older copy over a pick made in another one, even while that tab's `storage` event is still queued. After storage refuses a write, this tab's copy wins instead for as long as storage still holds the value it held then, so an assignment does not re-roll and a pick does not snap back. A write from another tab changes that value and makes the stored entry win again. The `storage` listener re-reads storage rather than taking the event's value, which can be older than a later write. Every read goes through `crewIconOf`, an own-key lookup, because a crew id can be `constructor`. A stored word that names no icon is dropped on read. Entries for removed crews are not pruned. |
| Setting | Settings > Remote Crew, a crew's details, **Icon**: a picker that applies at once, like the on/off switch. Settings loads it on demand through `lazyRetry`, so its icon names and option grid stay off the first load, and a failed load shows one line with Try Again in its place. It saves through `savePrefExplicitly`, because a pick is the user's own choice and an assignment is only a default. A fargate crew has no dashboard pane and no chip, so it gets no icon and no picker. An embedded pane's Settings shows no picker either, because that pane's switcher draws the icons its host relays. |
| Connection state | On an icon-only chip (the Bots page phone bar) the icon sits in the badge's disc and takes its fill and outline styles, so the state reads from the shape there too: filled while live, dashed for an error, solid when stopped or disconnected, and the spinner while a tunnel connects. In the switcher's rows and on a named chip a 6px mark on the icon's corner carries the state, and its shape says it too (`markShape`): a filled dot while live, a diamond for a tunnel error, a hollow ring when stopped or disconnected. The rows keep the state word, and a named chip still says any non-ok state in words. With no icon (a Relay Crew tab, or a pane whose host relays none) the mark is the whole glyph. Every desktop form is 1em square, so a chip's shrink floor is fixed arithmetic. |
| Remote panes | A pane is a separate realm, so the parent relays each tab's icon in `mc-host-model` (`tabs[].icon`). The pane keeps only a word from its own icon table and drops anything else. An older host sends no icon, and its pane shows the bare mark. |

---

## 9. Remote host types

The only thing that varies per remote is the **SSH host** you configure: the hub
always runs a fixed `ssh <ssh_host> ...` argv (`BatchMode=yes`,
`ExitOnForwardFailure=no`, `LogLevel=INFO`, `ServerAliveInterval=30`,
`ServerAliveCountMax=3`, `AddressFamily=inet`, `ControlPath=none`,
`ControlMaster=no`, `-L`/`-N`, plus `-C` <!-- wokeignore:rule=master -->
when compression is on). Anything `ssh` can reach **non-interactively** works.
`ssh_host` accepts `host`, `host.fqdn`, an `~/.ssh/config` alias, or
`user@host`, and rejects any segment starting with `-` (ssh option-injection
guard).

**Multiplexing is pinned off; everything else is inherited.** A tunnel is a
supervised foreground child, and a forward the gateway cannot supervise or kill
reports as `ssh exited with code 0` while it is in fact still serving. A
multiplexed session does exactly that — ssh hands the forward to an existing
shared connection and exits. `ControlPath=none` is the enforcement: with no path
resolved there is no socket to join. `ControlMaster=no` states the policy, and <!-- wokeignore:rule=master -->
is not sufficient alone — an inherited `ControlPath` still routes into a shared
connection.

Everything else per-host — `User`, `IdentityFile`, `Port`, `ProxyJump`,
`ProxyCommand` — is still inherited from `~/.ssh/config`; the registry carries no
inline equivalents and depends on that. **Pinning a directive the user may also
set is not free**: ssh takes the first value obtained and reads the command line
first, so a pinned `-o` silently discards theirs. The two multiplexing pins are
safe because a supervised tunnel must never share a connection, but the same
move on, say, `IgnoreUnknown` would drop the pattern a cross-platform config
relies on and turn a working setup into `Bad configuration option`.
`ExitOnForwardFailure=no` and `LogLevel=INFO` also discard the user's values,
and only for this child. The host block's `LocalForward`/`RemoteForward`/
`DynamicForward` lines are inherited (only `ClearAllForwardings`, which also clears
the tunnel's `-L`, could drop them), and with `yes` one of them already held
elsewhere ended every connect. The child's stderr is read by the gateway alone, and
the tunnel's own bind failure is read off it (§7), so its verbosity is pinned.

The one-shot ssh commands are a different case: the token mint,
`restart_remote` and the diagnostics probes (`token_mint._build_ssh_argv`), and
the desktop app's token fetch (`website/electron/remote-token.js`). Their exit
status is the whole result and they own no forward, so their multiplexing is left
alone. They do pin `ClearAllForwardings=yes`: an inherited `LocalForward` would
let a one-shot ssh bind that port while it is free, keep running after its
command for the connections riding it, and drop them all when its timeout kills
it. Each sends its remote command as `sh -c '<command>'`: sshd runs the command
through the remote user's login shell, and these commands are POSIX `sh`, which a
fish login shell refuses (#56596). A `'` or `\` in the command goes in double
quotes, because fish reads `\'` and `\\` as escapes even inside single quotes.

**An inherited `ProxyCommand` runs under the ssh child's `PATH`.** A
GUI-launched desktop-app gateway has launchd's minimal `PATH`, and the proxies in
real use look a tool up by name (an SSM connect helper that execs
`session-manager-plugin`, `sh -c "aws ssm start-session ..."` needs `aws`), so
every ssh child failed with `ssh exited 255: Error: session-manager-plugin is not
installed` while the plugin sat in `/usr/local/bin`. Every ssh spawn — tunnel,
token mint, `restart_remote`, the diagnostics probes — therefore goes through
`token_mint.ssh_spawn_argv_env`: the `ssh` head is resolved against the inherited
`PATH` only (`resolve_ssh_bin`, which logs the file it found and the `PATH`
entry that matched by the file's folder (`via=cwd` when Windows searched the current
directory before `PATH` and found it there), or `via=not_found`, at INFO once per process per distinct
answer, through `program_resolution.resolution_record` with the home folder
written `~`), and the child gets `deploy.engine.tool_spawn_env`, the env the
SSM transport's `aws` child is built from. That helper APPENDS the well-known install dirs
(`/opt/homebrew/bin`, `/usr/local/bin`; on Windows the plugin installer's
`%ProgramFiles%\Amazon\SessionManagerPlugin\bin` and the CLI v2 installer's
`%ProgramFiles%\Amazon\AWSCLIV2`, which a gateway started before the
install never has on its `PATH`) and withholds them for a bare head, so
the inherited `PATH` keeps first claim on every name and an `ssh` found only in
those dirs is never exec'd. Before building that env, each spawn re-runs the
provenance walk for `session-manager-plugin` and `aws`, so a dir holding a
refused copy stays off the child's `PATH` whether or not an SSM check ran first,
and a repaired copy is back at the next spawn without a restart. Each spawn starts
with the env that call returned with its argv; the supervised ssh tunnel takes
both from one worker-thread step (`_SshTunnel._spawn_argv_env`) and builds no
second env on the event loop. That holds for one start of a tunnel object at a
time; every connection attempt builds its own object. The SSM tunnel's env is
built after its argv, in that same step. The SSM
transport's `aws` child also drops the
gateway's Python interpreter settings (`sandbox.without_python_env`), because
aws-cli v1 is Python; the ssh children keep them, since a `ProxyCommand` can run
any program of the user's and stripping there would change more than `aws`. When
the proxy still cannot find its program, the tunnel and mint errors say so and
name the `PATH` the child was given, instead of the "connection closed" that ssh
prints afterwards reading as a network drop. "Cannot find" means ssh exited 255
and its stderr holds a phrase in `token_mint.PROXY_TOOL_MISSING_SIGNALS`: the SSM
plugin's "not installed" wording, a POSIX shell's "not found", or Windows
OpenSSH's `posix_spawnp: No such file or directory` (it starts a `ProxyCommand`
without a shell). Its `CreateProcessW failed error:2` line is not used, because
`error:2` also begins unrelated codes such as `error:225`. When that program is a refused
`session-manager-plugin`, they name its file, the refusal, for an ownership
refusal every file and folder the provenance check refuses on the way to it
(each path terminal-escaped), every other copy the same walk refused with its
reason, and
the fix instead (`cloud.ssm.session_manager_plugin_unavailable_message`), and the
proxy's own output is logged at warning level, not shown: it is the plugin's "not installed, run setup"
line, and that setup reinstalls the refused file (`token_mint.with_proxy_output`).
For any other
missing program, a refused plugin or `aws` is named when it is what hid that
program: the program sits in the refused tool's dir (such as
`/opt/homebrew/bin`) and that dir is not on the child's `PATH`. A refused `aws`
is named, for an ownership refusal, with every file and folder the check refuses
on the way to it (`cloud.ssm.refused_components_sentence`). The diagnosis
ladder's `ssh_unreachable` reason adds the same text for a host whose
`ProxyCommand` runs the plugin.

An accepted `session-manager-plugin` can still be out of a child's reach: the
fallback dir it was found in (for AWS's installer link that is `/usr/local/bin`,
never the folder the link resolves to) fails the directory check, or holds
another refused tool, so it is not on the child's `PATH`
(`deploy.engine.aws_tool_left_off`). When the directory check refuses that dir,
a program missing from a `ProxyCommand` that sits in it (the plugin, or `aws`
beside it) is named with that dir and the check's reason
(`token_mint.left_off_plugin_folder`, read only when no plugin is refused). The
SSM forward's plugin error names the dir and why for both causes instead of the
install step, and so does the `ssh_unreachable` reason for a host whose
`ProxyCommand` runs the plugin by name (`token_mint.left_off_plugin_message`).
None of this changes what is accepted, offered or started. The read runs no
sweep: on the ssh lane a refusal an earlier sweep recorded may be stale until the
next one.

### Dev host / home server (primary)

Use your SSH config alias or `user@hostname`. As long as a key in your
`ssh-agent` (or the default identity) covers auth, `BatchMode` succeeds without
prompting and no key path is needed.

### EC2 (and other key-based hosts)

EC2 differs from a directly-reachable dev host in three ways that matter here:

| Aspect | Direct dev host | EC2 |
|--------|-----------------|-----|
| Auth | key in `ssh-agent` / default identity | key pair (`-i key.pem`), or SSM Session Manager |
| Login user | resolved by your ssh config | `ec2-user`, `ubuntu`, `admin`, and so on: must be explicit |
| Reachability | direct | often via a bastion (ProxyJump) or SSM-only (no public SSH) |

**Recommended: configure an SSH alias.** Because `ssh_host` accepts an alias, put
the EC2-specific bits in `~/.ssh/config` on the **hub** and reference the alias.
The fixed `ssh <alias> ...` argv inherits all of it:

```ssh-config
# ~/.ssh/config on the hub
Host my-ec2
  HostName ec2-1-2-3-4.compute-1.amazonaws.com
  User ec2-user
  IdentityFile ~/.ssh/my-key.pem
  # Optional: reach a private instance through a bastion ...
  ProxyJump bastion-host
  # ... or via SSM Session Manager (no inbound SSH needed):
  # ProxyCommand sh -c "aws ssm start-session --target %h --document-name AWS-StartSSHSession --parameters portNumber=%p"
```

Then add an instance with **SSH host / alias = `my-ec2`**. Prerequisites on the
hub: a passphrase-less key (or an `ssh-agent` already holding it, since
`BatchMode` will not prompt), and `kirocrew` installed with a gateway running on
the instance's loopback port.

Simpler cases work without an alias: `ec2-user@10.0.1.5` and
`ubuntu@ec2-1-2-3-4.compute-1.amazonaws.com` are both accepted `ssh_host`
values, provided the matching key is the default identity or in the agent.

**The cloud launcher registers instances here.** `kirocrew cloud launch`
best-effort registers the box it created in this registry using the **native SSM
transport** — `connection_method="ssm"` with the EC2 instance id as `ssm_target`,
plus the launcher's `aws_profile`/`aws_region` (`cloud/connect.py:register_instance`).
The dashboard then tunnels, refreshes tokens, and self-heals the box over SSM with
no SSH key, no inbound port, and no hand-edited `~/.ssh/config`. `kirocrew cloud
destroy` unregisters it (matched by `ssm_target`) after deletion confirms.
The legacy `ssm_proxy_ssh_host` helper (registering the id as `ssh_host` behind an
`~/.ssh/config` `ProxyCommand`) is retained for reference only; the managed
path does not use it.

### Provisioning from the dashboard (`/api/cloud/*`)

The Remote Crew settings page can create an EC2 instance in the user's own AWS
account without dropping to the CLI. `dashboard/handlers_cloud.py` exposes the
launcher behind the same owner-only guard as `/api/instances/*`: an
authenticated owner (`request["user"]`), non-Slack, POSIX only, `403` otherwise.

**The two read-only launch routes are the POSIX exception.** `GET
/api/cloud/launch` and `GET /api/cloud/launch/{id}` parse a local job store and
shell to nothing, so they answer on every platform (`_guard(..., posix_only=False)`);
everything that can provision, stop or terminate stays POSIX-gated with
`400 posix_host_required`. The list is what makes the crew rows classifiable
(cloud-launched vs hand-added), and the panel waits for it before rendering
anything — so gating it on Windows replaced the whole Remote Crew list, SSH rows
included, with a cloud-provisioning error and no way to connect or remove
anything. On a Windows host the route answers with whatever launch history is
persisted in the config dir — normally nothing, since nothing there could have
created a job, though a config dir carried over from a POSIX host still reports
its real jobs.

**On a Windows gateway the Set up a new Crew form shows one notice, not the AWS checklist.**
`RemoteCrewWindowsNotice` replaces the built-in lane's prerequisites card and
launch form when the gateway platform reads `windows` (`useGatewayPlatform`), or
when the preflight answers `400 posix_host_required` (the platform signal may not
be cached yet). A known-Windows gateway does not send the preflight at all. The
refusal comes before any AWS call, so the notice says the profile was not used
and is not the problem, and never shows the credentials row or a disabled Launch. When the refusal is how
the form learned it, that sentence renders through `ErrorNotice` with the
rejection's report and the agent hand-off; a known-Windows gateway gets it as
plain text. It names the two ways forward: `kirocrew cloud launch` in PowerShell,
which runs on Windows (by its full path from a desktop install, which adds nothing
to `PATH`), and a gateway inside WSL. It links the guide in
[windows-install.md](../../guides/windows-install.md#launch-a-cloud-crew-from-windows).
A lane an edition draws itself keeps its own form.

**A host with no sandbox answers `503 sandbox_unavailable`, not a 500.** Every
AWS CLI call goes through `cloud.aws.run_aws`, which wraps it with `wrap_argv`.
On a host with no sandbox backend and `allow_unsandboxed_exec` unset that raises
`SandboxUnavailableError` before anything reaches AWS. The refusal stands, but
the preflight, the task read and stop/start/delete answer it as a `503` carrying
`code: sandbox_unavailable`, the exception's `kind`, `detail` and `remedy`, and
an `error` that says the credentials were not checked and points at `kirocrew
doctor`. The setup form keys on the code to show that sentence in the
reader's language. For the `apparmor_userns` remedy the `503` also carries
`fix_command`, the install guide's fix for this launch: `kirocrew service
install`, or, on an AppImage launch, the bundled CLI by absolute path (plain
`kirocrew` when that path cannot be found) running `sandbox install-profile
--path <the AppImage>`, shell-quoted. The `error` and the setup alert name that
command instead of `kirocrew doctor`, and the alert offers it to copy, saying it
asks for a sudo password and needs a restart after it. For
`container_apparmor_userns` the fix is on the host of the container, so
`fix_command` is null: the `error` links the Docker guide, and the alert shows the
setup screen's two steps (`agentHarness/ContainerHostProfile.tsx`). When the
preflight fails for any reason, its no-result line says the check did not run
instead of "check your credentials".

**A service row is not checked when the credentials are not.**
`iam.reachability_check` calls EC2, CloudFormation and SSM only after
`sts get-caller-identity` succeeds, so with `reachable: false` their three flags
are `false` without having been checked. The setup form draws those rows as "Not
checked yet" with a hollow mark and no Copy policy JSON, never as a missing
permission, the same as `kirocrew cloud doctor`, which lists them only
when AWS is reachable.

**A failed credentials check names its cause.** `iam.reachability_check` sets `cause`
to `cli_missing`, `profile_not_found` (with `profile_missing`, the name the CLI could
not find) or `region_rejects_credentials`, and puts the fix in plain words in `note`;
`detail` stays the CLI's own text. The Region verdict is `InvalidClientTokenId` from
STS in the chosen Region while the same read-only call succeeds in `us-east-1`. That
does not prove the Region is disabled (an enabled opt-in Region also rejects a session
token valid only in Regions enabled by default), so the note names both causes and
their fixes. With no Region, or `us-east-1`, it stays a credentials failure. The setup form leads the
credentials row with that sentence and folds `detail` behind a collapsed Details toggle
under it, as it does under the missing-helper and env-credentials sentences; the row's
agent hand-off still carries `detail`. `cloud doctor` prints
`note`, a launch job's pre-flight failure leads with it, and `cloud list` prints the same
sentence in place of `tag:GetResources failed: ...`; so do `stop`, `start` and the
dispatch safety net behind the `status`, `connect`, `login`, `logout` and `destroy`
lookups, in place of `could not query stack ...`. When the CLI error reads like a
security token the Region rejects or a program the CLI could not start, the verb runs
doctor's check and prints the cause it names, or the missing-helper fix; any other error
prints at once. Doctor and these verbs name the one AWS CLI install guide
(`aws.AWS_CLI_INSTALL_URL`).

| Method and path | Purpose |
|---|---|
| `GET /api/cloud/preflight?profile=&region=` | AWS reachability + the prerequisite checklist (the doctor checks as JSON). An installed plugin whose folder the gateway's children do not get on their `PATH` keeps `session_manager_plugin: true` and adds `session_manager_plugin_left_off_path`, `_folder` and `_reason` (each `""` otherwise), and `session_manager_plugin_left_off_code`, `"strict_policy"` when the strict check (`KIROCREW_PROVIDER_BIN_STRICT`) left the folder off, else `""`. A refused plugin or `aws` CLI carries `session_manager_plugin_refused_components` or `aws_cli_refused_components`: for an ownership refusal, every file and folder the check refuses on the way, as `{path, reason}` (`ssm.refused_components_to_name`; `[]` otherwise), which the Add Crew row shows one per line under its sentence. |
| `GET /api/cloud/identity` | The launching machine's own Kiro sign-in (from `kiro-cli whoami`), so the launch form can preselect a sign-in target. A suggestion only: never a credential and never the launch's authority. |
| `GET /api/cloud/instance-types?profile=&region=` | The EC2 instance types the Region offers for a Crew host, `{region, instance_types: [{instance_type, vcpu, memory_gib, arch, zones}]}` (`cloud/instance_types.py`, cached five minutes). Backs the launch form's Custom instance type; the form says offered is not in stock. |
| `GET /api/cloud/iam-policy` | The minimum IAM policy document to paste into the user's account. |
| `GET /api/cloud/provisioners` | The lanes the Set up a new Crew form may offer: `{id, kind, label, posix_only, steps}` per provisioner, from the CPP `remote_provisioners` seam ([platform-context.md](platform-context.md)). The stock build lists the single `aws_ec2` lane. Answers on every platform, like the two history routes: the tab needs it to pick a form, and each row's `posix_only` carries the platform answer for that lane. Adding a lane: [adding-a-remote-provisioner.md](../../guides/adding-a-remote-provisioner.md). |
| `GET /api/cloud/launch` | List launch jobs, in progress and finished. |
| `POST /api/cloud/launch` | Start a launch job; returns the job immediately. `409` when one is already in flight. Body `{provider_id?, profile, region, size_key, subnet_id?, instance_type?, login_target?, skip_signin?, confirm_recipient?}`; `skip_signin: true` launches without the Kiro sign-in (the step is skipped and no login starts on the box), and a non-boolean answers `400 invalid_body`; `provider_id` defaults to `aws_ec2`, and an id the seam does not list or cannot back answers `400 unknown_provisioner` before any job file exists. `instance_type` (built-in EC2 lane only) launches that type instead of the `size_key` tier and is refused with 400 `invalid_instance_type` unless the Region offers it for a Crew host. The check reads AWS, so it runs after the provisioner's POSIX gate: on a Windows gateway a body naming a type answers `400 posix_host_required` with no AWS read, as one without a type does. `subnet_id` pins a built-in EC2 launch to that subnet; an invalid one, one sent with any other provisioner, or one the launch's own subnet check refuses (run before any job file exists), answers `400 invalid_subnet`, and any other AWS failure of that check answers `502 aws_call_failed`. The job carries `provider_id` and `subnet_id`, and its step labels are the provisioner's. |
| `GET /api/cloud/launch/{id}` | Poll one job: per-step state plus the device-code prompt while signing in. |
| `DELETE /api/cloud/launch/{id}` | Remove a failed launch that left nothing behind (`left_nothing`: no instance, never registered, and provisioning never started or its rollback confirmed the delete, `rolled_back: true`); the launch card calls it when the person closes that card. `409 launch_job_kept` for any other job, whose record may name a billing machine or a registered crew, and for a launch an app made, whose record the app reads until the sweep retires it; the card is then only hidden in that browser. `404` for an unknown job. Not POSIX-gated: it removes one local file (`dashboard/handlers_cloud_launch_close.py`). |
| `POST /api/cloud/launch/{id}/forget` | Forget an app's host whose removal kept failing, once `hosts_sdk.forget_allowed_at` has passed; `409 launch_job_kept` with `forget_allowed_at` before that, `404` for an unknown job. Owner only: an app's page may declare it, and an app token is refused `403 cloud_owner_only` ([cloud.md](cloud.md#hosts-an-app-launches)). |
| `GET /api/cloud/launch/{id}/task` | The current ECS state of the container task a finished Fargate launch recorded: one `describe-tasks` for that ARN, answered as `{job_id, task_arn, read_at, task}` where `task` is the sighting (cluster, task id, `last_status`, `desired_status`, `started_at`, `stopped_at`, `stopped_reason`) or `null` when ECS does not list the ARN, and `read_at` is when this read happened. Read-only and owner-only; POSIX-gated like every route here that runs the AWS CLI. Refusals name their cause: `launch_job_not_found` (404), `launch_task_not_recorded` and `unknown_provisioner` (400), `provisioner_cannot_describe` (400, a lane without this read, by capability rather than by id), `aws_call_failed` (502). |
| `POST /api/cloud/launch/{id}/cancel` | Request cancellation; honored between steps and inside the sign-in wait. A cancel during provisioning is acted on when the provision step returns; the EC2 engine ends its deploy within about a second of the cancel (a launch resumed after a restart still waits for its stack), and the stack it created is rolled back. It also stops the remote `kiro-cli login` **before** that rollback and regardless of whether the rollback confirms: teardown can end in `DELETE_FAILED`, and an instance that survives with a login still polling would sign the crew in minutes after the owner cancelled. Stopping the login is deliberately not a `logout` — the box may hold an older session the cancelled attempt never touched. The job is saved `cancelled` at once with the provision step `active` and "Removing <tag>…" until the delete confirms, then `done` with "Removed <tag> after cancellation.", or `failed` with the error on the job; the dashboard keeps polling a cancelled job while that step is active. The cancel is written to the job file before the `200`, so a gateway restart before the worker acts on it still rolls the stack back (the `launch_job.py` row of [cloud.md](cloud.md)). |
| `POST /api/cloud/launch/{id}/signin` | Acknowledge the device-code prompt (`409` when none is pending; `409 launch_crew_removed`, with no code, when its host was removed or asked to go). |
| `POST /api/cloud/launch/{id}/signin/restart` | Re-run **only** the sign-in step on a crew that already exists, for a launch that finished unsigned: a fresh device code, run with the job's stored `login_target` so a company-SSO crew is not retried through a Builder ID prompt. Owner-only; never re-provisions. `400` when the job never created a crew, `409 launch_crew_removed` when its host was removed or asked to go, `409` while a launch or sign-in is already running on the same instance, or while a launch has not created its instance yet; a job on another crew's instance does not block it. The RUNNING transition is persisted under the launch lock that admitted the request, so a second restart arriving in that window cannot pass the same check. That lock is one for every crew and covers only the check and the claim, not the remote login, so two restarts on one crew still serialize. |
| `POST /api/cloud/launch/{id}/signin/skip` | Go on to Connect without the Kiro sign-in while a launch is signing in (`202`, the job). It sets the running worker's skip event: the worker stops the remote `kiro-cli login` the way a cancel does (so a later approval of a shown code cannot sign the crew in), marks the sign-in step skipped with `signin_skipped: true`, and registers the crew. A skipped crew is not badged **Needs sign-in**, gets no sign-in box and is not probed; the card's sign-in step reads "Skipped." and the card carries the one line that says it can sign in later in its own Settings → Kiro Account. The crew row is decided by the instance's newest launch only, so an older unsigned launch on a reused stack cannot put its code back on the row. `404` for an unknown job; `409 signin_skip_unavailable` once the worker closes skip acceptance at the end of the sign-in step (before Connect), the launch is over, or no worker in this process runs it. The skip is written to the job file before the `202`, so a gateway restart before the worker acts on it still skips the sign-in; a code already showing then cannot be stopped, and the step says so. `kirocrew cloud launch --no-login` is the CLI's form. |
| `POST /api/cloud/{tag}/stop` | Stop the instance behind a stack tag. On success the crew's Instances row (every row whose `ssm_target` is the instance EC2 acted on) gets `cloud_stopped`, and its tunnel is torn down under the manager lock (`handlers_cloud_paused.py`), so the panel row (`RemoteCrewPanelCrewRow.tsx`) shows it as Stopped with Start as its button, `selectAutoConnectTargets` skips it, and no connect path dials it. When a row cannot be saved, the answer is `500` with `code: cloud_state_not_saved` and `action_completed: true`: the AWS action happened, and pressing the button again retries the save. |
| `POST /api/cloud/{tag}/start` | Start it again, and clear every matching row's `cloud_stopped`; a save failure answers like Stop. |
| `DELETE /api/cloud/{tag}` | Terminate the stack (`wait=False`; a denied human-action check surfaces as `403`). |

**A launch is a durable job, not a request.** It outlives both the HTTP call and
the browser tab: `cloud/launch_job.py` writes one JSON file per job under
`<config_dir>/run/cloud-launch-jobs/` (the `run/` tree is on the sensitive-path
floor, so an awaiting-sign-in job's device code is not readable by agent file
tools) and rewrites it after **every** state
transition, so progress survives navigating away and a reload. The steps are
`preflight → provision → signin → connect`, and
`RealLaunchEngine` (`cloud/launch_engine.py`) binds them to the existing
`iam.reachability_check`, `ec2.deploy`, `login.start_device_login` and
`connect.register_instance` — the dashboard path adds no AWS logic of its own
beyond reading `ec2.list_stack_events` for the provision step's sub-step
(cloud.md), and registration lands in this registry exactly as the CLI's does. A failed
provision step is rolled back through `teardown` whether or not a stack was
created. The engine's optional `resource_exists` (`ec2.find_stack` for the EC2
lane; for the Fargate lane its `startedBy` task lookup, the one teardown uses) is
read first, so a confirmed delete of a stack that never existed reads
"was never created, so it is not billing" instead of "was removed", and the job
saves `never_created: true`. The built-in `aws_ec2` Set up form treats that job
like a failure before provisioning: its line says how to retry and Launch itself
is the retry. Any other failure from provisioning on keeps its same-settings
guard, so repeating the settings takes "Launch another crew".

**A launch that did not start keeps the end of its machine's output.** An
exception from `provision` may carry `failure_log`, the machine's last output
before it was removed; when the provision step is the one that failed, `run_launch` stores it on the job as `failure_log`
(`cloud/launch_failure_log.py`: credentials redacted through
`redact_via_context`, the user name in a home path replaced by `~`, the last 60
lines of at most 400 characters, the truncation marker included). The job's error line and the step detail get the same home-path scrub. The managed-environment lane passes the output
of the install step that stopped. The failed launch card shows it behind
**Show log** / **Hide log**, drops the "runs on the gateway" line, and can be
closed: closing a `left_nothing` job deletes its record (`DELETE
/api/cloud/launch/{id}`), any other failed job, and one an app launched, is hidden in
that browser only. An app's host that was removed or asked to go gets no card. Closing
a failed card records its `created_at` in this browser (`mc-cloud-launch-closed-before`),
and no finished launch from then or before gets the card back, so an older one does
not take its place. The card stays when the person leaves the page, and the next
launch replaces it. `LaunchJobStore.create` deletes the same lane's earlier
`left_nothing` records (best effort: one it cannot remove waits for the next launch),
so at most one such record per lane waits on disk.

**A skip during sign-in startup is honored when startup returns**, even if it
returns no device-code URL. An unconfirmed login is stopped and marked skipped;
an already-confirmed sign-in or verified identity refusal keeps its result.

The launch form keeps an off **Sign in to Kiro on the new crew** choice in its
in-memory `CrewLaunchDraft`, alongside the subnet and identity, so navigating to
chat and back does not turn it on. An absent `signinOnLaunch` means on; an
untouched form still has no draft. A successful launch drops only the draft it
used, including that toggle, and preserves edits made while the request ran.

The form's Identity Center start URL check mirrors `normalize_start_url`, and a
typed URL it refuses keeps Launch off and says which rule it breaks (not
`https://`, a disallowed character, a user name or password, a port number, or
not a web address), under the field and beside Launch, in the sign-in chooser's
own sentences. An empty field shows no error under it; the hint beside Launch
asks for the start URL and region.

**A restart resumes a launch its engine can resume, and terminalizes the rest.**
The worker is a daemon thread, so a gateway restart takes it with the process
while the job file still reads `running`. On first store use in a new process, a
job a restart stopped after provisioning began and before its crew connected
runs again on a new worker when its lane's engine has `resume_provision` (the
built-in EC2 lane does): it waits for the stack the launch started instead of
creating one ([cloud.md](cloud.md), the `launch_job.py` row). Then
`LaunchJobStore.reap_orphans()` marks every other non-terminal job it does not own
as `failed` ("interrupted"), because the alternative is worse than an error: a progress card
that can never advance, and a `cancel` that returns 200 while signalling a thread
that no longer exists. Ownership is tracked (`adopt()`) so a live process never
reaps its own in-flight jobs. The CloudFormation stack may well have completed in
AWS, so the message points the user at their crew list rather than implying
nothing was created. A cancelled job whose removal step is still `active` is the
one terminal shape the reaper touches: its step goes `failed` with an
"Interrupted — … restarted while removing … may still be running and billing" error.

One shape is parked rather than failed: a job whose connect step already ran.
The crew exists and is registered, so `failed` would hide a working instance
behind a red card. It is parked `done` with the sign-in step skipped and — when
the sign-in never confirmed — its device code **kept**. The remote `kiro-cli
login` is `nohup`'d on the instance and outlives the gateway, so the code it is
polling for is still live; discarding the local record would leave a poller
nothing tracks, whose approval signs the crew in silently. Kept, the job lands in
the stale-code shape the dashboard already serves: **I approved it — check now**
re-probes the box and clears the badge if the approval landed, and **Get a new
sign-in code** replaces the login (killing the old poller) if it did not.

Because the gateway cannot answer the device login on the user's behalf, a job
parks in `awaiting_signin` with the verification URL and user code exposed as
job state until the owner confirms it in the browser.

### What is reachable through which mechanism

| Need | Where it goes |
|------|---------------|
| Custom login user | `user@host` in `ssh_host`, or `User` in an ssh-config `Host` block |
| FQDN / IP target | direct `ssh_host` value |
| Identity file | `IdentityFile` in an ssh-config `Host` block (there is no inline field) |
| Non-22 SSH port | `Port` in an ssh-config `Host` block (there is no inline field) |
| Bastion / ProxyJump | `ProxyJump` / `ProxyCommand` in an ssh-config `Host` block |
| SSM-only instances | `ProxyCommand` with `aws ssm start-session` |

The registry deliberately carries no inline `-i` / `-p` / `-J` fields. The
ssh-config alias path covers every case above, including bastions and SSM, which
inline flags could not express, and it keeps the hub's argv fixed: a
user-controlled `-i` path would be a new injection surface on a command line
whose current variable parts are all charset-bound literals.

---

## 10. Troubleshooting

| Symptom | Likely cause / fix |
|---------|--------------------|
| Settings → Remote Crew shows the opt-in card | `instances.enabled` is false. Set it and restart. |
| Enabled but the panel says "not active" | The flag was set after the gateway started; the SSH manager is created at startup only. Restart. |
| "Pop out to window" in a crew's pane, in the desktop app | Opens a desktop window that frames the crew's own pop-out page. The pane runs on the crew's tunnel port, and the desktop window-open handler (`website/electron/external-scheme.js`) opens in-app only a page on the window's own origin, so the pane (it knows its hub is the desktop app from the host model's `electron` field, `isDesktopAppPane` in `website/src/lib/hostRelay.ts`) opens the HUB's `/popout/crew?port=<pane port>&path=<pop-out path>` instead (`website/src/lib/crewPopout.ts`). That page (`website/src/pages/CrewPopoutFrame.tsx`) frames the path only when `port` is a connected crew's tunnel port and the path stays on that crew's origin under `/popout/`, with the credential the viewport's warm path gets (`onlyIfConnected`, `paneCredentialFor`) and the pane's own `allow` list; otherwise it says so and frames nothing. It answers the framed page's handshake with a host model naming the desktop app, so a pop-out opened inside it takes the same path, and closes its window when the framed page's Return asks (`mc-close-popout`). The framed pop-out does not get the pane's clipboard-image or native-notification relays. The pane takes this path only when its hub's host model advertises the framing page (`crewPopout`), so under an older desktop hub, or before any host model, it still says the desktop app can't open it. A pane whose hub is a browser opens its own window. A crew opened through the relay, in the desktop app's relay window or pane, opens its pop-out as a desktop window on the crew's own session (`website/electron/relay-crew-window.js`: a window open on the crew's own origin is allowed, gets the view's guards and window-open handler and no preload, and closes with the crew). Decisions: [2026-11-22](../../decisions/2026-11-22-a-remote-crew-pane-pops-out-into-a-framed-desktop-window.md), and for relay crews [2026-11-30](../../decisions/2026-11-30-a-relay-crews-pop-out-opens-a-desktop-window-on-the-crews-own-session.md). |
| Iframe is blank or black | On a loopback dashboard origin, the pane's embedded SPA never announced readiness within 15s, so the error panel with **Retry** appears (Retry force-reloads even an identical src). An iframe reports no load error to its parent, so readiness is a lease (`components/usePaneLease.ts`): a pane whose `mc-embedded-ready` carries `lease: 1` is pinged with `mc-embedded-ping` after every later document load, on activation and every 10s while it is the visible active pane, and the pane document answers `mc-embedded-alive` with the same nonce (`lib/paneLeaseAnswer.ts`, installed from `main.tsx` for the document's lifetime). A pane on an older version that announces no lease keeps one-shot readiness. A pane that misses the 15s deadline after a load (counted from the first load nobody has answered, so a page that keeps reloading itself cannot hold it off), or two 5s deadlines in a row, loses readiness, and this watchdog then shows the panel. A pane frame that detaches (the viewport unmounts behind a setup screen, or Retry remounts it) loses readiness too, so its replacement is watched until it announces ready. On a non-loopback origin the CSP `frame-src` refuses the frame outright, so no iframe is mounted and no watchdog runs: the pane shows the "needs a local dashboard" card (see §4 step 1), and Retry would not help — open the dashboard on a loopback origin instead. |
| A widget's "Open in new tab" in a crew's pane, in the desktop app | Opens the widget's own artifact in the artifact pop-out, which takes the framed path of "Pop out to window" in a crew's pane, because the desktop app refuses the `blob:` window the pane would make. "Own" means the artifact saved for this widget, found by the slug derived from its message and body, never a slug the agent named; when the cached probe says there is none, the click probes once more (`website/src/components/WidgetFrame.tsx`). A welcome widget, a widget the agent gave a slug, and a widget with no artifact (an Incognito or Temporary chat) keep the `blob:` window, which the desktop app refuses, and the widget says so; under an older desktop hub the artifact pop-out's own "can't open" message shows. Decision: [2026-11-28](../../decisions/2026-11-28-a-widget-in-a-remote-crew-pane-pops-out-as-its-artifact.md). |
| Connect fails with `the remote machine is stopped (start it, then Connect)` | The crew's `ProxyCommand` printed `… is not running (status: STOPPED)` and ssh exited 255 (`_SSH_MACHINE_STOPPED_SIGNALS`). The host name is right, so this row never carries the `ssh_host` hint, whatever line ssh adds after the proxy's. Start the machine, then press Connect. Any other status the proxy prints is classified as before: a guess at "start it" would send the person the wrong way. **Diagnose** reads the same line from its ssh probe's stderr, on the same exit 255: its `ssh_unreachable` reason then says the remote machine is stopped and to start it, then Connect, instead of pointing at SSH access or the host alias. |
| Connect fails with `ssh tunnel transport drop (… check this instance's ssh_host)` | The ssh child died before the forward ever came up, which is how a proxy answers for a host that no longer exists under that name (rebuilt, renamed, decommissioned). Fix `ssh_host` in the instance's settings. A drop on a tunnel that was up does not carry this hint — that host was reachable. Nor does a 255 whose stderr holds the `mint-and-attach:` line of Kiro Crew's own managed-environment `ProxyCommand` (`managed_env.remote._MINT_LINE`): that line already names the cause, so Connect shows `ssh exited 255: mint-and-attach: …` whatever line ssh adds after it, and no proxy or transport phrase inside it picks another cause. |
| Token mint fails with `exited 127` / `kirocrew binary not found` | The remote's `kirocrew` is in none of the candidate paths (§12). The stderr names the override: set the instance's `remote_bin` to its path in `~/` form. |
| The pane says the crew's token could not be confirmed or re-minted, while the top pill reads connected | The SSH forward is up but the remote gateway does not answer for the token, and a fresh mint failed too. Start the remote gateway (see the `Could not reach gateway on port N` row), or use **Diagnose**. |
| Token mint fails with `Could not reach gateway on port N` | Nothing is listening on the remote: an installer put the binary there but never started a gateway. The stderr names the remedy: `kirocrew gateway` for this login, or `kirocrew service install` for one that survives logout. |
| Connect fails with an SSH auth error | Refresh your SSH credentials (re-add the key to `ssh-agent`); `BatchMode` never prompts, so a missing credential is an immediate failure. Tunnels self-heal once auth is restored. |
| Connect fails for another reason | Use **Diagnose**. The ladder reports the first broken link: `ssh_unreachable` (check SSH access or the host alias), `ssh_client_missing` (the local OpenSSH client could not be started: install it or put `ssh` on the gateway's PATH), `remote_down` (remote gateway not listening), `not_connected` (SSH and remote are fine, this instance has no tunnel yet: click Connect), or `tunnel_down` (reconnect). |
| "local port N was taken while connecting" | The allocator picked a port that something grabbed in the moment before `ssh` bound it. Retry. If it persists, stop whatever keeps taking ports in that range or move `instances.tunnel_base_port` to a quieter one. |
| Instance keeps dropping | The health probe plus 2-tier self-heal retry: a rebuild that fails outright spans roughly a two-minute window (8 attempts, capped-exponential backoff), while a forward that re-binds but whose far end stays dead additionally spends one probe window per attempt (`probe_failure_threshold` x `probe_interval`, 3 x 10s), so handoff to diagnosis takes `attempts x (30s + backoff)` ~= 6 minutes at the defaults. Tune `instances.max_recovery_attempts` / `recover_backoff_max_secs` / `probe_failure_threshold`; both recovery values are clamped so they cannot loop indefinitely. If self-heal gives up, diagnosis runs automatically. Check the remote gateway and SSH stability. |
| A pane vanished from the warm set but its switcher entry is still there | Its Crew fell out of the warm set: more recently opened Crews, SSH or relay, filled `warm_set_cap`. The tunnel is untouched: selecting the crew re-warms it, though the re-mint plus SPA cold boot makes that look like a reconnect. Raise `instances.warm_set_cap` to keep more Crews warm. |
| Every token mint fails on one remote, though its gateway is healthy | The remote's `~/.local/bin/kirocrew` probably points at an uninstalled checkout. See §12: the run-marker is what makes mint follow the *running* gateway's install. |

---

## 11. Input validation (`validation.py`)

`instances/validation.py` is the **authoritative** injection guard for the two
user-controlled strings that reach an `ssh` command line. It lives next to the
tunnel manager rather than in the registry on purpose: the registry's
`_SSH_HOST_RE` / `_REMOTE_BIN_RE` checks are an *early reject* for obviously
malformed input at add/update time, while these functions run immediately before
each command line is built, which is the only point where the value is actually
dangerous. That ordering matters because the registry's load path
(`Instance.from_dict`) is deliberately tolerant and does **not** validate, so a
hand-edited or hand-migrated `instances.json` can hold anything at all until one
of these functions sees it.

Two distinct attacks, two distinct rules:

- `validate_ssh_host()` closes **ssh option injection**. Even with no local
  shell, an `ssh_host` like `-oProxyCommand=...` is parsed by ssh as an *option*
  and can run an arbitrary local command. It therefore rejects an empty value,
  anything over 255 chars, more than one `@`, an empty user or host segment, any
  segment beginning with `-`, and any character outside
  `[A-Za-z0-9._-]` (with the segment required to start with a letter, digit or
  underscore). It returns the stripped host so callers use the validated form.
- `validate_remote_bin()` closes **remote shell injection**. `remote_bin` is
  embedded, double-quoted, into the single command string the *remote* shell
  evaluates, so it forbids every shell metacharacter, `$` included (no command
  substitution or expansion the gateway does not control), and bounds the value
  to 512 chars of `[A-Za-z0-9._/~ -]`. An empty string is legal and means "use
  the candidate search".

Failures raise `SshValidationError` (a `ValueError`).

Where it is called, and what each caller does with a rejection:

| Caller | Behavior on rejection |
|--------|----------------------|
| `SshTunnelManager.connect()` | Returns an ERROR status carrying "invalid ssh settings", retained in `_last_error` so the switcher entry can explain itself. |
| `SshTunnelManager._recover()` | Aborts self-heal for that instance with a warning (no point retrying an unusable record). |
| `SshTunnelManager._refresh_token_once()` | Aborts the refresh with a warning. |
| `SshTunnelManager.restart_remote()` | Returns `{ok: false, message: "invalid ssh settings: ..."}`. |
| `SshTunnelManager.start_remote_update()` | Returns `{ok: false, code: "invalid_transport", message: "invalid ssh settings: ..."}`. |
| `SshTunnelManager.mint_embed_token()` | Answers `400` with code `instance_invalid`. |
| `SshTunnelManager._remint_parent_under_lock()` | Aborts the parent-hop re-mint with a warning. |
| `tunnel_keeper.run()` | Prints `Refusing tunnel: ...` and exits `2` before spawning `ssh`. |
| `diagnostics.diagnose_instance()` | Short-circuits to an `unknown` diagnosis with a clear reason, **before** spawning any `ssh`. |

The desktop app's add link checks its host against a JavaScript copy of the
`validate_ssh_host` rule (`isSshHost` in `website/electron/deep-link.js`), so a
link can never fill in a host the gateway would refuse. The copy is stricter in
one way only: it refuses surrounding whitespace instead of stripping it.
`website/electron/test/fixtures/ssh-host-samples.json` is run through both sides
(`deep-link.test.js`, `test/test_cli_open.py`), which also pin the copy's
255-character cap to `_MAX_HOST_LEN` and its label cap to `INSTANCE_NAME_MAX`.

The remaining variable parts of the remote command are bounded by their own
validators in `token_mint.py`: `_validate_ttl` (`<1-4 digits>[hm]`) and
`_validate_port` (an int in 1-65535). The bin candidates and the data-home path
segments are trusted module constants.

---

## 12. The gateway run-marker (`run_marker.py`)

`instances/run_marker.py` writes and reads
`<data-home>/run/gateway-<port>.bin` (the running gateway's own `kirocrew`
launcher path), `<data-home>/run/gateway-<port>.pid` (its pid) and
`<data-home>/run/gateway-<port>.start` (that pid's start-time identity, section
12.2). It also names the two internal-API credential sidecars a serving gateway
publishes beside those, `<data-home>/run/gateway-<port>.secret` and
`<data-home>/run/gateway-<port>-<address>.secret` (section 12.1). A gateway on a
non-default data home also writes `~/.kiro/crew/run/gateway-<port>.home` (its
home path and launcher) into the default run dir, consumer 1 below. It has two
unrelated consumers, and separating them is the point of the module.

### Consumer 1: remote token mint targets the running gateway's install

Token mint SSHes to the remote and resolves `kirocrew` from a fixed PATH
candidate list (`REMOTE_BIN_CANDIDATES`) whose first entry is
`$HOME/.local/bin/kirocrew`; the one-liner installer's venv and the managed
launcher directory `~/.toolbox/bin` (the same one `env._EXTRA_PATH_DIRS` searches
locally) follow it. When no candidate is executable the snippet exits 127 after
a per-candidate diagnosis and a last line naming the `remote_bin` instance field
as the override, in `~/` form (the validator refuses `$`). When that first
launcher symlinks into an *uninstalled* checkout (no `.venv`), every mint fails
even though the gateway itself is healthy, because the gateway runs from a
different venv. Rebuilding and restarting the gateway does not fix mint, since
mint never consults the gateway's own install, and the refresh loop then fails on
every cycle, which surfaces to the user as a pane that periodically disconnects
and reconnects.

The fix: at startup the gateway records the absolute path to *its own* launcher,
keyed by the port it serves. The mint shell snippet reads that marker first and,
when it names an executable file, `exec`s it, so mint uses the same venv as the
live gateway. The snippet probes three data homes in priority order, since the
remote's non-interactive SSH shell usually does not export `KIROCREW_HOME`:

1. `$KIROCREW_HOME` when set and non-empty; else, when
   `$HOME/<CONFIG_DIR_NAME>/run/gateway-<port>.home` names a data home holding
   the port's marker and an executable launcher (lines one and two), the snippet
   runs that launcher with `KIROCREW_HOME` set to that home. The pointed marker
   only gates liveness and is never read or run, and neither line is eval'd,
2. `$HOME/<CONFIG_DIR_NAME>` (the current default, `.kiro/crew`),
3. `$HOME/<LEGACY_CONFIG_DIR_NAME>` (`.kirocrew`, for a not-yet-migrated remote).

Those two home segments are **interpolated from the shared
`kiro_crew.config.paths` constants**, the same ones the marker *writer* derives
its default from, so reader and writer cannot drift apart on a future data-home
rename. An absent or stale marker, or one that does not name an executable, falls
through to the candidate search, so nothing regresses on an older remote. An
explicit `remote_bin` is never overridden by the marker: it is the user's
deliberate choice.

A remote shell without `KIROCREW_HOME` never sees a marker under another data
home (a second gateway on `KIROCREW_HOME=~/.kiro/crew-wrapped`), so outside a pod
such a gateway also writes `gateway-<port>.home`, naming its data home and its
launcher, into the default run dir when that dir already exists. A
`--test-mode` gateway neither writes nor removes the pointer: it is a throwaway
on a temp data home, and its pointer would land in the real home. A source-tree
launch has no launcher, so it writes an empty launcher line, which mint ignores.
With no default run dir there is no pointer, which is logged (sandbox priming
creates it; see security.md). In both cases mint behaves as it does without a
pointer. A default-home gateway removes the pointer for its own port, and a
clean stop removes it when it still names the stopping
gateway's home. A gateway writes or removes the pointer only when it published a
listener covering `127.0.0.1` on that port (that address or `0.0.0.0`), mint's
IPv4 target; otherwise it leaves the pointer alone and logs the skip at boot.
Discovery and pruning list only `gateway-*.bin`, so a pointer is never pruned or
advertised as a port. The pointer lives in the fenced default run dir, but the
home it names is on no other gateway's floor, so mint runs only the launcher the
pointer names and uses the pointed home's marker as a liveness gate, never
reading or running it.

Known limits of the pointer:

- Where a host lets `127.0.0.1` and `0.0.0.0` share a port, two gateways from
  different data homes can both cover `127.0.0.1` there. The last writer decides
  the pointer; pointer selection and the forwarded listener can disagree, so
  the mint is refused. A clean stop can race another home's pointer write on the
  same port and remove it; that gateway has no pointer until its next boot.
  A default-home gateway, and one that cannot take the pointer lock, remove the
  port's pointer even while another home's gateway still covers it there.
- A SIGKILLed gateway leaves its pointer, and mint follows it to that home until
  its marker goes, another home's gateway on that port rewrites the pointer, or
  a default-home gateway covering `127.0.0.1` on that port takes the marker
  lock.
- On Windows, where the listener guard rebinds a lost listener, coverage is read
  only at the boot write and the clean stop: a boot write during a rebind leaves
  no pointer until the next boot, and a stop during one leaves the pointer,
  inert without its `.bin`.
- Pointer writes on a port hold `gateway-<port>.home.lock` in the default run
  dir. A write whose gateway has already stopped writes nothing, and one that
  lands after the stop removes itself, so it never replaces another home's
  pointer. A gateway that cannot take that lock removes the port's pointer and
  writes none until its next boot: a boot write that stalls past shutdown's 5 s
  wait holds it, and so can an agent that holds the readable lock file.
- A data-home path containing a newline is not supported by the two-line pointer.

`restart_remote()` and the remote update (`kirocrew update`, then `restart`)
resolve their verbs through the same path, pointer included, keyed by the
instance's `remote_port`, over SSH and SSM alike (`_run_remote_subcommand`).
The pointer branch runs `restart --port <port>` (and `restart --port <port>
--when-idle --max-wait 0` for the idle-gated form), because a bare `restart`
restarts the default home's service unit.

The launcher path is derived from `sys.executable`'s sibling console script
(`kirocrew`, or `kirocrew.exe` on Windows) and is deliberately **not** resolved
through symlinks, because the console script sits next to the possibly-symlinked
interpreter in the venv's `bin/`, not next to the real interpreter. When no such
script exists (a source-tree `python -m kiro_crew` launch) the marker is written
**empty**: the mint clause requires a non-empty executable path so an empty
marker is inert there, but the *filename* still matters to consumer 2.

### Consumer 2: zero-config client port discovery

The marker's filename advertises which port a gateway serves, so `marker_ports()`
lets a local client command (`token` / `status` / `logout` / `stop`, via
`port_resolution.resolve_client_port`) find a gateway on a non-default port with no
configuration. That path reads only the filename and ignores marker *contents*
entirely. Resolution order is `--port`, then `KIROCREW_PORT`, then `KIROCREW_BOUND_PORT`
(below `KIROCREW_PORT`, for pod isolation), then a port named by `dashboard.url`, then the sole gateway-owned marker, then the default 5476.

**A marker is not proof a gateway is there.** `clear_marker()` runs only on
graceful shutdown, so a crash or SIGKILL leaves the file behind and an unrelated
process may since have bound that port. Because client commands send the local
secret (`X-Local-Secret`) to whatever answers, the consumer must verify the
listener before trusting a discovered port. `port_resolution._gateway_owns_port()`
does that in four fail-closed steps: the recorded pid must exist, must itself
hold a listener on the port, on any address
(`platform_compat.process_owns_port_listener(pid, port)` is `True`), must be
owned by the caller's uid
(which closes pid recycling into another user's process), and must look like a
gateway by argv (defense in depth only, never the sole proof). Discovery is
skipped outright on non-POSIX hosts, where no owner can be reported and the
file-permission argument does not hold, so Windows users keep `--port` /
`KIROCREW_PORT`. This module deliberately offers no bare "is something
listening" helper, so no caller can mistake reachability for identity.

The live gateway prunes markers naming other ports on startup, EXCEPT any whose
gateway passes the same ownership proof its readers use. `gateway.lock` makes a
gateway a singleton per data home only when every start goes through it, and in
practice one machine runs several that share a home (a second gateway launched by
hand, one started from another checkout that inherits the default data home, a
cutover overlapping its predecessor). A blanket prune deletes a LIVE gateway's
marker and pid sidecar, which makes it undiscoverable to `token` / `status` /
`stop` and destroys the evidence section 12.1 depends on. The ownership check fails
closed by RETURNING FALSE rather than raising -- non-POSIX returns False outright,
and a missing or throwing listener-lookup tool is folded into False as well -- so a
False answer means "ownership not proven", NOT "process gone", and the two cases are
indistinguishable from the caller. Such a marker still prunes, so markers do not
accumulate forever -- but the prune removes only the marker, the pid sidecar and its start identity, never
the credential, because treating False as death would strip a LIVE incumbent's
credential on every Windows host and push its clients onto a shared file a newcomer
may have replaced. `clear_marker()` owns credential deletion. It deletes the
port-keyed credential and the address-keyed entries THIS generation published,
recorded as they are written (`run_marker.note_published_listener`) and read back
at shutdown (`run_marker.published_listeners`). Scoping it to its own is what a
port cannot do: two gateways in one data home can hold the same port on different
addresses, and deleting by port takes the sibling's credential while it is still
serving, answering 403 to every client that had already read it. An entry this
generation did not publish is therefore left in place, which costs one refused
round trip -- the client that reads it is refused and moves on to the next
candidate for that family -- against costing a live sibling every client it had.
Deletion touches the filesystem, so a coroutine offloads `clear_marker()`
(`asyncio.to_thread`) rather than calling it inline; a repo-wide AST test holds
that.

**Publication lifecycle.** Marker reads and writes for one port serialise on a
per-port lock, `run/gateway-<port>.lock` (`marker_lock_path`), because a pid-record
check and the write it authorises must not be separable. `write_marker` declines
when the pid record names another live gateway. The pid record and its `.start`
token are first written by `write_identity_record`, under the same lock and check,
at the start of the credential publication (`_write_instance_credentials`), so
they are on disk before any credential, before `/api/ready` answers 200 and before
`KIROCREW_READY`: every CLI command that sends the owner secret checks its peer
against that record. Taking the lock there can hold READY back by at most
`_MARKER_LOCK_TIMEOUT_SECS` (5 s). The write is best-effort, as `write_marker`'s
is: an unavailable lock, a record naming another live gateway or a failed write
skips it and boot goes on. `write_marker` still runs after READY, for the launcher
marker, the pointer and the prune, and rewrites the same record. A gateway that loses one bound
address while it keeps serving the others retracts that address's listener
credential and its in-memory record together (`withdraw_published_listener`, via
`listener_claims._withdraw_listener_sidecar`) before it rebinds, and publishes it
again once it holds the address. On Windows the secondary-family listener has its
own guard against a failed `accept()`, reconciled against the live socket. A late
`write_marker` that lands after shutdown cleared is undone by
`clear_late_marker_write`, which never deletes a credential and touches nothing
when the pid record names another process.

### 12.1 The internal-API credential is keyed to one listener

`<data-home>/run/gateway-<port>.secret` holds the internal-API credential of the
gateway serving that port, written `0600` beside the marker.
`<data-home>/run/gateway-<port>-<address>.secret` holds the same credential under
the address that gateway actually bound, with `:` rewritten to `_` so the name is
legal on Windows. `clear_marker()` removes both.

**A port names a SET of listeners, not one party.** `KIROCREW_BIND` takes any
address, so a gateway on `::1:<port>` leaves `127.0.0.1:<port>` unbound and
seizable -- by an `ssh -L` tunnel's local end, or by a co-resident process -- and a
credential looked up on the port alone resolves to that other listener's entry.
The port-keyed file therefore says only "some gateway in this home served this
port"; the address-keyed file is the one that names the party a client is about to
dial. A caller that can name its dial address reads the address-keyed entry and
refuses when it is absent, because an entry that merely shares the port is a
fail-open wearing a hit's clothing. What the credential buys is a dashboard token,
and that token is a bearer, so the question is which listeners the name a client
dials can reach. The answer is made safe at the SOURCE rather than by rewriting
the destination: a gateway bound to a loopback literal, to `0.0.0.0` (which
already serves `127.0.0.1`), or to `::` (bound `IPV6_V6ONLY`, so it already serves
`::1` but not `127.0.0.1`), also binds the other loopback family on the same port and the same `web.AppRunner`
(`_start_secondary_loopback_site`), publishing one address-keyed entry per bound
address. A client about to dial an ambiguous name therefore requires an entry for
EVERY family that name resolves to, and refuses when one is missing
(`listenerSecretsFor`); a client dialling a literal requires that address's own
entry. Refusing costs one explicit sign-in.

The desktop app needs no `::1` entry for a name on a host where no interface has an
IPv6 address (`hostHasNoIPv6` in `website/electron/local-token.js`): `::1` does not
exist there, so the gateway cannot bind it and no other process can hold it. It reads
the interfaces on every call, and any IPv6 address, an unreadable list or an empty one
keeps the refusal. The Python readers dial `127.0.0.1` and never meet this case.

Nothing rewrites a destination, and that is deliberate. The document stays on its
configured origin, because a browser partitions storage by origin -- moving it
strands every existing user's unsent drafts in the bucket they were written to --
and because several call sites compare the configured origin string by exact
equality. The second bind is best-effort and degrades with one log line, in which
case the coverage requirement simply refuses and the user signs in.

The one sender that cannot read the sidecars first is a login link, which carries
its token to whatever the browser reaches. So the second bind's outcome is
published too: when the gateway does not end up holding the address (the bind
fails with any error but `EADDRNOTAVAIL`, `EAFNOSUPPORT` or an address-family
lookup error, which mean this host has no such family, or the bound site cannot
start), it logs a WARNING and writes `run/gateway-<port>.login-host` holding the
loopback literal it does hold. So does a Windows gateway whose primary or second
listener dies, from the moment it dies (`_listener_lost`), so the record is in
place while the guard retries; a rebind that binds the address again rewrites it
from what is still down (`_listener_restored`), and a give-up keeps it
(`_secondary_listener_given_up`). Only a gateway that bound both families rewrites
the record this way; one holding a single family keeps what boot wrote, so a guard
never names or clears an address the gateway never held. A loss whose record cannot be written counts as
a failed withdrawal, so the guard ends that listener's life instead of serving on
(`write_login_host` returns whether the write landed).
`urls.login_link_host` reads it, so every link that names `localhost` for this
host's listener names that literal instead: the startup link and the auto-open,
`kirocrew token`, the `kirocrew restart` banner, the Slack DM link and the
channel `/dashboard` links without a `dashboard.url`. The startup lines of an SSH
or SSM session name the laptop's end of the forward (cli.md, Startup lines), and
their `ssh -N` forward target, which this host resolves, names the literal, as
does `kirocrew doctor`'s remote-access hint (`urls.ssh_forward_args`). A
configured `dashboard.url` or host is printed as configured. Every other outcome
removes the record at boot, as `clear_marker()` does at shutdown, so links are
`localhost` whenever both families are held or the other one does not exist on
the host.

The desktop app reads the same record (`loopbackNameUncovered` in
`website/electron/runtime/gateway/token-sources.js`). While it names a literal, or
cannot be read, a `localhost` origin on that port is not the app's own gateway:
`ownsLocalListener` answers false, the host-capability IPC gate's port-owner probe
answers `foreign` without asking the pid probe, and no `mc_token_<port>` cookie is
borrowed or delivered for it (`gateway-session-token.js`, checked at every send, so a
cookie cached before the port became shared stays home). The pid-based
`classifyPortOwner` is not the judge here: it sees listeners by port number, not by
address, so it cannot tell a holder of the other loopback family from one on a LAN
address.

The server's host-canonical 302 (`should_canonicalize_host`) converges the
loopback names AND literals for the SPA's per-origin settings, since every
spelling in that set reaches this same gateway. What it never does is move a
CREDENTIAL: a navigation carrying `?token=` is served where it was addressed
rather than redirected, because a 302 preserves the query. A navigation that
already bears this gateway's session cookie (`mc_token_<port>` or
`mc_refresh_<port>` for the port in its Host, `refresh_tokens.bears_session_cookie_for_host`)
is served in place too: the cookie is host-only, so a browser signed in on
`127.0.0.1` would arrive at `localhost` with no session and read "Session
expired". That gate does not depend on which families are bound. The redirect itself does: when the canonical
host is an ambiguous loopback name, the 302 is withheld while this gateway does not
hold every loopback family that name resolves to
(`build_host_canonical_redirect(holds_every_family=...)`), because the browser
would follow it carrying the host-only session cookie. A `0.0.0.0` primary never
counts as holding them: its `::1` is its own network namespace's, and a container
that publishes only its IPv4 port leaves the browser's `[::1]` free. The document is then served
in place, with a `not canonicalizing` warning, at the cost of split per-origin
settings while a family is uncovered. A caller that names the loopback ADDRESS it dials reads the
address-keyed entry and refuses when the family that address reaches is uncovered
(`config/loader.read_local_secret(port, dial_host=...)`, mirroring the app's
`listenerSecretsFor`); it falls back to the port-keyed file only for a gateway that
published NO listener entry for the port at all -- an older gateway, or one that
could not name its bound address -- because there is then no other listener's
credential to be confused with. The container runtime, which resolves a port and
nothing finer, still reads the port-keyed file, which is why it stays published.

The credential is generated per gateway start (`os.urandom(16).hex()`) and kept in
memory as the value the auth middleware compares against, so it identifies ONE
generation. Published only to one shared `<data-home>/.local_secret`, it would be
last-writer-wins per home: a second gateway starting in the same home would replace
the file while the first kept serving the port, the incumbent would go on comparing
against its own in-memory value, and every internal caller would send the
newcomer's credential to the incumbent. The whole internal channel would answer 403
with a body of exactly `Forbidden` until one of them restarts: `learn_add`,
`spawn`, `session-keepalive`, artifact writes, the task runner, all at once, with
no warning and no metric.

Two rules keep the two halves paired:

- **The writer** (`dashboard.server._write_instance_credentials`) writes the
  per-port file ALWAYS and FIRST, then one address-keyed file per address this
  gateway bound, then the shared `.local_secret` only when no other gateway in
  the home is verifiably alive on a different port. The shared file is still
  written in the single-instance case because pre-per-port readers (an older CLI,
  a cron script from a previous install) know only that path.
  The order and the error handling are both load-bearing. `_write_secret_file`
  raises `OSError` on any failure -- a Windows DACL apply that cannot resolve the
  invoking SID is one, a Windows program that keeps the file open without write
  sharing past the bounded retry (`atomic_write.retry_read_sharing_window`, about
  half a second) is another -- and `start_dashboard` answers an `OSError` from
  publication by tearing the runner down, so the port-keyed credential a booting
  pod waits on is written before anything that could abort. The address-keyed
  write is therefore CONTAINED: it logs the file NAME and continues, because its
  absence costs one explicit sign-in while an `OSError` there would cost the whole
  gateway. An empty bound address suppresses that write rather than filing the
  credential under a guessed address.
- **The reader** is ONE shared helper, `config.loader.read_local_secret(port)`: it
  returns the credential for the port the caller is about to dial and falls back to
  `.local_secret` when no per-port file exists. It takes an optional `dial_host`, the
  loopback address the caller is about to send the credential to. When a caller names
  it, the read is per LISTENER (`run_marker.read_listener_secret`, the Python twin of
  the app's `listenerSecretsFor`): every loopback family that host reaches must be
  covered by an entry carrying one shared secret, and the helper FAILS CLOSED --
  returning `""` with no port-keyed fallback -- when listener entries exist for the
  port but none covers the dialed family, because that fallback would hand the
  credential to whatever else holds the address. It falls back to the port-keyed read
  only when the gateway PROVABLY published NO listener entry for the port at all (a
  pre-per-listener gateway), where nothing else claims the port;
  `run_marker.has_listener_entries` is three-valued for exactly this and its `None`
  (an enumeration error, absence unproven) fails closed like a covered-but-uncovered
  `True`, never re-opening the fallback over an unreadable `run/`. A caller with no
  `dial_host` keeps the port-keyed-then-shared read. It lives there rather than in
  each reader because every surface that implements its own read reintroduces the bug
  for itself. **`port` is required.** An optional port would resolve the dial target
  from process context, so a converted call site could read the credential for one
  gateway while dialing another -- the same desync, reintroduced one call site at a
  time and invisible in the hunk under review. A caller with no port resolves one
  explicitly and passes it, where the choice is reviewable. Each TCP-loopback caller
  names a loopback LITERAL as its `dial_host` -- `127.0.0.1`, or `::1` where
  `loopback_http.loopback_dial_host(port)` finds the gateway exported
  `KIROCREW_BOUND_HOST=::1` for that port -- `cli_server`, `mcp_core` (derived from the base it dials), `mcp_shared`,
  `mcp_cron`, `mcp_listing_relay`, `cron_script`, `cron_trigger`, `computer_use/screencast`,
  `cli_commands_gateway_api`, `doctor_checks/workload` and the Sage review driver -- and dials that same literal in its URL, NOT the
  ambiguous `localhost`. A literal reaches ONE family, so a gateway that bound only v4,
  or a wildcard/container bind (`0.0.0.0`) whose `::1` bind failed and so publishes a
  single v4-family entry, still authenticates; the ambiguous name would demand BOTH families and refuse such
  an ordinary single-family deployment even though the dial reaches that very gateway.
  `app_lifecycle_client` passes NO `dial_host`, as do `memory_forget_client`,
  `mcp_secrets` and `kas_connection_bridge`: each request
  travels the owner-only UNIX SOCKET, not TCP loopback, so the credential is not paired
  to a dialed TCP address and a listener lookup would wrongly fail closed on a bind
  with no v4 counterpart, silently dropping an uninstall to its file-only path while
  the backend keeps running. A test greps for a no-argument call so an ambient-port
  shape cannot come back.
- **The dialed port's own credential outranks any path a caller names.**
  `cron_trigger.trigger_cron_job` resolves the credential for the IPv4 loopback
  listener it posts to FIRST (`run_marker.read_listener_secret`, refusing outright
  when listener entries exist for the port but none covers that address), then the
  port-keyed read for a gateway that published none, and only then the `secret_path`
  its caller named. It does its OWN resolution rather than calling `read_local_secret`
  because that helper's tail is the home-wide `.local_secret`, and the named path must
  outrank that file: both callers pass `config_dir() / ".local_secret"`, which is
  exactly the file a second gateway generation replaces, so preferring it over the
  named path would reinstate the defect this module exists to prevent.
  The cost of that order, stated rather than hidden: a crash-orphaned
  `run/gateway-<port>.secret` (the prune never deletes credentials, see section 12)
  is preferred over a correct named path, so a caller that genuinely names another
  home's credential for a port this home once served would send the stale one and get
  a 403. No caller does that today -- both name the ambient home-wide file -- and
  closing it properly means the credential-path parameter going away rather than the
  order flipping.

A denial carries a machine-readable `code` (`internal_auth_mismatch`) beside the
prose, because a genuine permission denial produces the same `Forbidden` body and a
consumer matching on text misdiagnoses one as the other. It also names both sides by
fingerprint (a short SHA-256 prefix plus length, never the value), so a
cross-generation mismatch is distinguishable from a forged header and from a caller
that had no credential at all; without it a real desync is unattributable from the
log. An empty provided value also carries its own code (`internal_secret_missing`),
because the gateway received no credential from that client; a mask that withholds
the credential or a listener desync are possible causes, not a pairing one.

### Why `run/` is on the sensitive-path floor

The marker names a path that the gateway `exec`s on the remote host **outside**
the agent sandbox, and `run/` also holds the sandbox launcher scripts. An agent
that could write into this dir could point a marker at an attacker-controlled
binary and get it executed unsandboxed on the next routine token refresh: a
reachable sandbox escape, which the owner and `-x` checks do not stop because
agent writes run as the same user. `run/` is therefore classified read+write
sensitive in `security._SENSITIVE_HOME_DIRS`, under every known data-home prefix.
The dir is created `0700` (re-applied on an existing dir, since `exist_ok` does
not re-apply mode) and every file is written `0600` through the shared
`atomic_write` helper, whose unique `mkstemp` + `os.replace` closes the
same-user symlink TOCTOU a predictable `<name>.tmp` would leave open. Every
legitimate writer opens these paths directly and does not route through the file
gate, so gateway startup and spawn are unaffected.

### 12.2 The pid's start identity is a separate sidecar

`<data-home>/run/gateway-<port>.start` holds the start-time identity of the
process named by `gateway-<port>.pid`. `run_marker.pid_start_token()` is its single
producer and it CHAINS two platform helpers, because neither covers every host and
using either alone costs a platform:

- `platform_compat.get_process_start_id()` is preferred — the same producer session
  PIDs use, in-process (no subprocess), and microsecond resolution on macOS, where
  `process_start_time`'s `ps -o lstart=` spelling is only 1-second granular, so a
  PID recycled inside the same second would reproduce an identical value.
- `platform_compat.process_start_time()` is the fallback, and on **Windows** it is
  what `get_process_start_id()` dispatches to: it reads the process creation
  `FILETIME` (100-ns units) through a query-only handle. `get_process_start_id()`
  implements all three platforms — Linux `/proc` field 22, macOS libproc, and
  the Windows `process_start_time()` leg — and answers `None` only on an
  unrecognised host or a failed read, never on Windows categorically.
  Without the Windows leg the token would be empty on every Windows host, so a pod
  there could never prove ownership — an unsatisfiable requirement rather than a
  strict one. `metrics.md` records the complementary trap: `get_process_start_id`
  must not be used alone as a *liveness* test, because a `None` (a process it may
  not introspect) must read as "identity unknown", never as "owner dead".

The fallback's value is whitespace-collapsed, because the macOS `ps` spelling is
space-padded and the reader requires a single token; Windows returns a bare
integer, so the collapse is a no-op there.

It is a **separate file, not a second line in the pid sidecar**. The reader
shipped in every released client takes the WHOLE pid file, strips it and requires
`isdigit()`, so a two-line record reads as `None` — and an older client venv
sharing this data home would then have `_gateway_owns_port()` deny a gateway that
genuinely is ours. `_pid_record()` therefore stays byte-identical to the
historical `<pid>\n`, and `read_pid_record_path()` returns `(pid, start_token)` by
reading the pid from the path it was given and the token from the `.start` sibling
beside it. `write_marker()` writes `.start` first (both orders fail closed; this
one narrows the window in which a published pid has no identity), writes it even
when empty so a predecessor's token can never be left in place, and both
`prune_markers()` and `clear_marker()` remove it with the pid it attests.

An absent, oversized, non-ASCII or whitespace-bearing `.start` file all read as
`""` = **unproven**, never as a wildcard match: `pod.runtime_attestation._pod_recorded_pid()`
re-probes the live identity and refuses unless it agrees verbatim, which is what
lets a PID-record/`MainPID` agreement attest with no listener evidence at all. A
record with no identity is refused for a *different reason* than a stale one, and
the two need opposite remedies — a crash leftover is fixed by a restart, while a
missing identity means the pod's checkout predates this sidecar, so its worktree
must be rebuilt and re-provisioned. `pod.runtime_attestation._unproven_remedy()` splits them,
because a refusal that prescribes a restart which cannot work sends an agent
round a loop that never terminates.

---

## 13. The SSM connection method (`connection_method`)

Each instance record carries a `connection_method`: `"ssh"` (default), `"ssm"` or
`"fargate"` (§16).
SSM tunnels over AWS Systems Manager Session Manager, so it needs no inbound
port, no sshd and no distributed key — reachability is an IAM decision
(`ssm:StartSession` on the instance ARN) rather than a network one.

| Method | Tunnel command | Client prerequisites | Mint path |
|--------|----------------|----------------------|-----------|
| `ssh` (default) | `ssh -N -L 127.0.0.1:LP:127.0.0.1:RP <ssh_host>` | non-interactive SSH access | `ssh <host> kirocrew token` |
| `ssm` | `aws ssm start-session --document-name AWS-StartPortForwardingSession --target <ssm_target> --parameters portNumber=RP,localPortNumber=LP` | AWS CLI + `session-manager-plugin`; `ssm:StartSession`, `ssm:SendCommand`, `ssm:GetCommandInvocation` | `aws ssm send-command` → `kirocrew token` |

Records are back-compatible: an `instances.json` written before this feature has
no `connection_method` and loads as `"ssh"`.

**A method this build does not know is refused, never dialled as SSH.** Records
load without full validation, so a hand-edited value or one written by a newer
build (`outbound`) reaches the gateway. `SshTunnelManager._resolve_transport`
normalises the method (trimmed, lower-cased; absent or blank means `ssh`) and
raises `validation.UnsupportedConnectionMethodError` for anything outside
`CONNECTION_METHODS`. It subclasses `SshValidationError`, so every caller that
already catches transport-validation errors (self-heal, token refresh, the
remote verbs, the lent hop) refuses the crew. `connect()` re-raises it instead of
storing an error status, like `InstanceDisabledError`, and spawns nothing;
`POST /api/instances/{id}/connect` answers `409` / `code:
connection_method_unsupported`. `diagnose()` returns that same code as its
verdict and runs no probe, since the SSH ladder would dial whatever `ssh_host`
the record holds.

SSM-only registry fields: `ssm_target` (an EC2 `i-…` or SSM managed-instance
`mi-…` id, or a resolver, below), plus optional `aws_profile`, `aws_region` and
`ssm_run_as`. Only the profile **name** is persisted — never a credential; the
AWS CLI resolves credentials via its own provider chain.

**Resolver targets.** On the `ssm` method only, `ssm_target` may say where the
id is found instead of being one: `asg:<group>` names an Auto Scaling group,
whose one `InService` instance is the target, and `param:<name>` names an SSM
parameter whose value is the id. `validation.split_ssm_resolver` owns both
shapes (charset-bound, never starting with `-`, AWS's own length caps); the
registry's ssm arm admits them beside `ssm_target_matches`, which stays closed
to them, as does `validate_ssm_target`. `cloud.ssm.resolve_ssm_target` makes the
one read-only call (`autoscaling describe-auto-scaling-groups`, or `ssm
get-parameter` without decryption) with the row's own profile and region, and
raises `validation.SsmTargetUnresolvedError` (an `SsmValidationError`) unless it
gets exactly one EC2 or managed-instance id; its message never quotes the
parameter's value. The id it returns still goes through `_resolve_transport`
and `validate_ssm_target` before any argv is built, and nothing writes it back
to the row.

Where it is looked up follows what the call is for. The paths that build a
forward -- `connect` and `_recover` -- call `_with_resolved_target` before
`_resolve_transport`, off the event loop, so a replaced instance is reached on
the next rebuild. `_recover` still validates under its Phase 1 lock (against the
dead forward's dialled id), looks the target up after releasing it, and then
re-reads its stamp under the lock and stands down if a connect or disconnect
landed during the lookup, as it does after a chained mint; it retries an
unresolved lookup on the usual backoff within the attempt cap, because zero or
two `InService` instances is what a rolling replacement looks like for a moment,
and any other invalid target still stands it down. Tier 1 reuses the held
token, which only the instance the old forward reached issued: when the lookup
names another instance the token is dropped, and a resolver crew holding none
goes straight to tier 2, which mints from the new instance before it rebuilds
and stores that credential only once the rebuild has installed the forward to
it. The stamp moves as a failed tier-1 install would move it, so tier 2 binds to
the generation it expects and a mint still in flight for the old forward is
refused. One that lands first -- a refresh started after that move still mints
over the old forward -- is dropped by the install itself: `_rebuild` drops the
held token whenever the forward it installs dials another `ssm_target` than the
one it replaces. A failed tier-2 mint retries the same way next attempt, so the
crew is never left connected without a credential from the instance it reaches,
nor with one from another. The mints that serve an
already open forward -- the token refresh, the lent hop and the parent-hop
re-mint -- call `_with_dialled_target` instead, which takes the id from the live
tunnel's `TunnelStatus.ssm_target`: a fresh lookup could name a replacement the
open port does not reach, and the credential has to come from the machine it
leads to. The remote verbs do the same while the crew is connected, so restart
and update act on, and read back, the machine its pane shows; with no connected
forward they look the target up. Diagnose always makes its own lookup: it
answers what a connect would reach now. A failed spawn of `aws`
during a lookup is raised as `SsmTargetUnresolvedError` too, so no caller dials
anything. `connect` reports it as "could not look up the SSM target: …".

A resolver row is never a launched or correlated cloud crew: `is_launched_instance`,
`cloud destroy`'s `unregister_instance`, `register_instance`'s re-launch match,
the Stop/Start row match, `handlers_crew_turn._record_for` and the panel's
cloud-tag lookup (which alone offers the Stop/Start/Delete buttons that call
`coordsOf`) all compare the row's literal `ssm_target` with an instance or node
id, which an `asg:`/`param:` value never equals. `hasDashboardPane` reads only
the method, so a resolver row keeps its pane.

`ssm_run_as` is the **remote POSIX user** SSM commands run as: `cloud.ssm.run_command`
wraps every remote command in `sudo -u <user> -i bash`, and its default
(`ec2-user`) is a *launcher* assumption that holds only for provisioned AL2023
boxes. Without a per-instance override, an Ubuntu AMI would bring the tunnel up
and then fail the mint — and, because the readiness probe also runs through that
same wrapper, `diagnose_instance_ssm` reports `ssm_user_unknown` for a perfectly
healthy remote gateway. The field defaults to `ec2-user` (so existing records and
launcher-provisioned boxes are unaffected), is charset-validated as a Unix
username like the other SSM coordinates, and an empty value resolves to the
default rather than emitting a bare `sudo -u ''`.

### One state machine, two transports

`_SshTunnel` builds either argv from the same class, and `_TransportParams`
(resolved once per operation by `_resolve_transport`) carries the validated
per-transport values so `connect` / `_rebuild` / `_recover` /
`_refresh_token_once` / `restart_remote` share one code path. The health probe,
2-tier self-heal, proactive refresh, stored-token liveness probe and startup
auto-revive are transport-agnostic.

Two SSM-specific behaviours:

- **Process-tree teardown (all platforms).** The SSM child gets process-group
  isolation at spawn — `start_new_session` on POSIX, `CREATE_NEW_PROCESS_GROUP`
  on Windows, passed explicitly per the `platform_compat` recipe — and teardown
  reaps the whole tree through `platform_compat.kill_process_tree` (`killpg`
  POSIX / `taskkill /T` Windows). This matters because the
  `session-manager-plugin` grandchild is what actually holds the forwarded port:
  `terminate()` on the `aws` wrapper alone orphans it and wedges the port. Doing
  this with raw `os.killpg`/`os.getpgid` would silently degrade to
  wrapper-only termination on Windows, which Kiro Crew supports. Windows records
  no process group and `taskkill /T` cannot walk a tree whose root has exited,
  so the wrapper's creation time is read at spawn. When either pipe is still
  open after the settle wait, teardown drains what the exited wrapper anchors
  through `platform_compat.kill_process_tree_pinned` against that identity, off
  the loop, and waits for the forward to settle. Only when the identity is
  missing, the drain refuses or raises, or the pipes stay open does it log one
  WARNING naming the instance and `127.0.0.1:<port>`.
- **Readiness timeout.** `session-manager-plugin` completes a WebSocket handshake
  with the SSM service before binding, so the SSM transport uses a longer default
  connect timeout than a direct ssh TCP connect. An explicit caller-supplied
  timeout still wins for both.

`_ssm_exit_error` classifies the child's exit with SSM vocabulary (expired
credentials, `ssm:StartSession` denial, missing plugin, target not a connected
managed node, local bind conflict) rather than running SSM stderr through the ssh
auth/transport matchers, which would mislabel an `AccessDenied` as an ssh auth
failure. The detail it quotes is cut to 200 characters (`_BANNER_DETAIL_MAX_CHARS`),
except an IAM denial, which is kept whole up to the stderr buffer's own bound
(`_MAX_STDERR_CHARS`), so AWS's one sentence still names the action, the
resource to grant and the policy gap however long the role, session or resource
name. A denial whose text names StartSession (not, say, a refused AssumeRole)
also sets
`TunnelStatus.error_code = "ssm_start_session_denied"`, kept beside the reason
after the failed tunnel is dropped (`last_error_code`, read only while
`last_error` still answers that reason). Settings → Remote Crew shows a plain
sentence for that code in the row's Why and the Connect failure, with the
error's own text (ARNs and account IDs included, never redacted) folded under
it.

Stderr is not the only input. The plugin exits `0` with an empty stderr whether
the session went idle, the transport was lost, or the session never started, so
those three would otherwise collapse into one bare exit-code message. The close
notice that tells them apart is on stdout, which the forward therefore captures
under the rules in §7. `_ssm_close_reason` reads that buffer and returns
one shape -- idle, closed, resume-timeout, start-failed, or nothing matched --
and `_ssm_exit_error` composes its own message and remedy from the shape. A real
stderr signal still outranks the close notice, and a stop this code initiated is
never classified at all. The remedy points at Connect on the crew's card, the
surface a Fargate crew actually has, and states no timeout duration: the idle
window is a Session Manager preference, not a value this code knows.

### Diagnosis ladder

`diagnose_instance_ssm` mirrors the SSH ladder with an SSM first rung, so an
offline agent is not reported as a dead remote gateway:

0. for a resolver target only: does the lookup name one id? → no ⇒
   `ssm_target_unresolved`, with the lookup's own message as the reason (a
   sandbox refusal of the `aws` spawn is `unknown`, as in rung 1); the later
   rungs probe the id it names, and a `ssm_target_missing` for that id says to
   wait for its agent to register or to update the parameter, never to type a
   fixed id over the resolver
1. managed node online? (`describe-instance-information`) → no ⇒ `ssm_unreachable`,
   or `ssm_target_missing` when the read succeeded and SSM lists no node with that id
2. remote dashboard up? (`send-command` + curl on the remote loopback, with `--noproxy '*'` so a proxy the remote's environment sets is never asked; the SSH ladder's curl is the same) → no ⇒ `remote_down`,
   or one of the four causes below when the probe can tell
3. local forward reachable? → no ⇒ `tunnel_down`, else `ok`

Rung 2 does not stop at "nothing answers". Its one `send-command` runs a snippet that
also curls each port a gateway run-marker names (`run/gateway-<port>.bin` under the
data homes the mint reads, `$KIROCREW_HOME` then the default and legacy ones, and the
default run dir's `gateway-<port>.home`) and
checks whether the launcher the mint would run for `remote_bin` is executable (a bare
command name is looked up through `PATH`, the way the shell runs it). Every
line it prints is tagged (`status`, `port`, `bin`), so a login shell's own output is not
read as an answer. The causes, each worded with the crew setting that fixes it, are
picked in this order once the configured port is silent:

| Code | What the probe saw | Reason names |
|---|---|---|
| `ssm_access_denied` | `send-command` itself failed with an authorization error | the three SSM permissions, no ARN or account id |
| `ssm_user_unknown` | sudo's `unknown user` on stderr: the `ssm_run_as` account does not exist | **Remote user** |
| `remote_wrong_port` | a marker port other than `remote_port` answers and no marker names `remote_port` itself (a live gateway prunes other ports' dead markers, so one for `remote_port` means that crew's gateway ran here and is down: `remote_down`) | **Remote port**, set to the lowest such port |
| `remote_not_installed` | the snippet ran to its end and found no executable launcher and, unless a custom `remote_bin` is set, no run-marker (the mint runs a marker's launcher first, and only a gateway that ran writes one) | **Remote kirocrew path**, or installing for that user |

A marker outlives a crashed gateway, so only a marker port that answers counts. A
snippet that did not run to its end (a timeout, a cancel) proves nothing about the
remote and stays `remote_down`, as do every other dispatch failure and an installed
remote with no live gateway. Nothing here is a new AWS call or permission: the probe
already ran over `send-command`.

Connect's mint names two of those causes itself. When the SSM mint fails with sudo's
`unknown user` on stderr, or with the candidate search's own
`NO_LAUNCHER_MARKER` line (no launcher where the mint looked; a bare exit 127, which a
launcher that ran or a custom `remote_bin` can return too, does not count), its
`TokenMintError` starts with the same sentence as `ssm_user_unknown` /
`remote_not_installed`, then the raw status and redacted tails. The sentences live in
`ssm_token_mint` and the ladder imports them, so Connect and Diagnose cannot word one
cause two ways. The not-installed sentence carries its own way out: the Session
Manager shell for the target (with the crew's AWS profile and Region when set,
`ssm_token_mint.not_installed_reason`), `sudo -iu` to the remote user, the one-line install and
`kirocrew service install`, and a link to the EC2 guide's SSM section.

`ssm_unreachable` and `ssm_target_missing` are SSM-specific diagnosis codes; the shared
rungs reuse SSM-worded reasons so the copy never tells an SSM user to "check SSH access".
`ssm_target_missing` exists because `ssm_target` is a fixed id: after an instance is
terminated or replaced (an Auto Scaling instance refresh gives it a new id) the row keeps
the old one, and `StartSession` answers that id with the same "not connected" error as
an offline agent. The first rung's own read already separates the two -- a listed node
with a non-`Online` `PingStatus` versus no listed node at all -- so this costs no extra
AWS call and no extra permission. An instance whose agent never registered (no instance
profile, no agent, no route to SSM) and a wrong account or region also list no node, so
the reason names all three causes. A terminated instance SSM still lists, a read that prints
nothing, and a read that errors all read as `ssm_unreachable`, so if SSM answers an
unknown id with an error rather than an empty list the result is the less specific code,
never a wrong one. Nothing resolves a fixed `ssm_target` to its replacement; a
row that should follow one uses a resolver target instead (above).

A `SandboxUnavailableError` from rung 1's `aws` spawn is not an SSM answer: the hub's
own sandbox refused to start the CLI, so no call reached AWS. The ladder stops there
with `unknown` and the error's own message, never `ssm_unreachable` and its SSM agent
and IAM advice.

### Reuse of the launcher's SSM primitives

Argv building and remote execution delegate to `cloud.ssm`
(`build_port_forward_argv`, `run_command`) rather than duplicating them, so the
two features cannot drift on the SSM document or parameter shape. Those calls run
in the gateway process, which has no `KIROCREW_SESSION_KEY`, so the launcher's
agent-session chokepoint does not apply; the `hooks.py` denied-command list gates
agent *tool* calls and likewise does not gate the gateway's own children.

### The mint keeps the token out of SSM command history

SSM retains each `send-command` invocation's parameters and output for up to 30
days, readable with `ssm:GetCommandInvocation`. So the mint runs through
`cloud/ssm_handout.py` (see [cloud](cloud.md)): the command carries the token
subcommand, a port and the SHA-256 of a one-time secret; the remote mints only for
the connection that sends the secret over a short SSM port forward, writes the
token back on it (only when the subcommand exited 0), and prints the subcommand's
output with every `?token=` value and every bare token shape replaced, so the cause
classification (`_mint_failure_cause`) and the redacted error tails still read the
same output. A failed run is a `TokenMintError` before any handed-over token is
read. The whole hand-over, its wait for the forward included, runs inside
`instances.mint_timeout_secs`, so the chained mint's budget still outlasts it. The
token is in neither the history nor CloudTrail.

The hand-over finds the remote's Python from `python3` on `PATH`, then from the
crew's own `kirocrew` launcher (the custom `remote_bin`; else the launcher the
gateway on that port recorded in its run marker, then the candidate paths), then
`python3.X` on `PATH`. A remote with none fails closed: the token subcommand does
not run and the mint raises `TokenMintError` starting "This host has no Python to hand
the token over safely.", which the Instances connect shows. The SSH transport has no
equivalent exposure.

`ssm_token_mint.py` is listed in `security_posture.NON_EGRESS_REDACTION_MODULES`
alongside its SSH sibling: it redacts remote output on the way into an exception,
which is not an egress boundary.

### Interaction with §9

§9 documents reaching an SSM-only instance through an `~/.ssh/config`
`ProxyCommand` — still valid as a manual option, and still `connection_method="ssh"`:
the reachability lives in ssh config and Kiro Crew is unaware of it.
`connection_method="ssm"` is the direct alternative, requiring neither sshd nor a
key on the remote — and it is what
`cloud/connect.py`'s registry integration
uses (`register_instance` sets `connection_method="ssm"`, `ssm_target=<instance-id>`).
The legacy `ssm_proxy_ssh_host` helper is kept for reference only.

---

## 14. Session transfer (send a session to another instance)

Copies one dashboard session from this instance to a connected peer. The user
picks it from any session menu: **Send a copy to ▸ `<instance>`**.

Code: `src/kiro_crew/dashboard/session_transfer.py` (the sending side's bundle
assembly, and the import path of its owners: `session_transfer_staging.py` for the
bundle format, staging dirs and bundle files, `session_transfer_layers.py` for
reading Layer A and B and writing Layer B on arrival, `session_transfer_intake.py`
for admitting and parsing an arriving body, and `session_transfer_install.py` for
validating and installing it),
`src/kiro_crew/dashboard/transcript_snapshot.py` (the bundle's consistent
transcript read, under its `TRANSFER` rules),
`SshTunnelManager.send_session_bundle` (delivery),
`handlers_instances.api_instances_send_session` (control plane), and the frontend
`SendToInstanceSubmenu` mounted inside the shared `SessionActionsMenu`.

The submenu lists the **default destination crew** first, marked as the
default: the session's folder's `default_destination_crew` when it names a
registered crew, else `instances.default_destination` (§5). It only orders and
marks the menu; an offline default is disabled like any other offline crew, and
nothing is sent without the click. The override is per folder: a subfolder does
not inherit its parent's value and falls back to the global default. In Folder
settings the empty choice names the crew that global default resolves to, or
"(none)" when it names no registered crew.

### 14.1 Why it needs no new transport

A session is a portable JSONL transcript (`<data-home>/sessions/<key>.jsonl`:
a metadata line then `{role, content, ts}` records) and the receiving side
already knows how to turn one into a live tab — that is what
`chat_persistence` does on every gateway restart. So a transfer reuses two
things that exist: the tunnel from §4 and the rehydrate path.

The gateway binds loopback by default (`dashboard/urls.py:is_local_only`
always returns `True` in the public build; only a `KIROCREW_BIND` override, meant
for containers, widens the bind), so an instance tunnel is the only
sanctioned way to reach a peer. Nothing here opens a socket.

### 14.1a Two layers — and why Layer B is what makes resume real

The transcript above is only the **display** copy (*Layer A*). The context the
model actually holds — the compaction/turn state, keyed by a kiro-cli session id
— lives in a **second store outside the crew home**:
`kiro_sessions_dir()/<sid>.json` + `<sid>.jsonl`, joined to a slot through
`session_map.json`. Call it *Layer B*.

This split is the whole fidelity story. Ship Layer A alone and the peer has a
browsable history but no resumable context: `SessionMap.get` finds no usable sid
and the next turn falls back to `_build_history_prefix()`, a condensed ~8K-char
text prefix — no tool state, no real context window. Ship Layer B too and the
peer resumes through `session/load` under its own fresh sid, which is the same
fidelity a local gateway restart gives.

So `bundle_version` 2 carries an optional `layer_b`. It is **optional by
design**: a v1 sender, or a session that never opened a kiro-cli context, ships
Layer A only and the peer degrades to the prefix. Both versions stay accepted so
a newer instance can still receive from an older one.

On import Layer B's **host-naming fields** are rewritten — a fresh `sid`
(so copy-never-move holds and a repeat send cannot collide), `cwd` and the
filesystem `allowed_*_paths` cleared (matching the `project` decision below —
the session arrives unscoped), `agent_name` set to the target-resolved agent —
and the sender's tool grants (`permissions.trusted_tools`,
`permissions.allowed_commands`) are emptied, so this host's approval posture
applies, as the KAS import already does by dropping `autopilot`; the deny-only
fields (`denied_tools`, the filesystem `denied_*_paths`) are kept. The
**conversation payload travels byte-exact**. That distinction is
forced, not stylistic: thinking blocks inside `conversation_metadata` carry a
provider `signature` over their own content, which is validated when the
conversation is replayed, so rewriting any covered byte makes the peer's *next
turn* fail — long after the import reported success. Scrubbing
Layer B on both boundaries alters a signature in **41%** of one developer
machine's 704 measured real sessions. Redacting this artifact and
transplanting it cannot both hold; what bounds the exposure is the destination
(the operator's own peer, over a tunnel they authenticated, stored `0600`), not a
scrub of the payload. **Layer A keeps its redaction** — that text is rendered and
re-read as context. Inbound Layer B is validated structurally (parse-only, never
rewritten) and refused whole if any record fails to parse. Materialisation is
**best-effort**: if it fails, the import still succeeds as the transcript-only
copy rather than failing an already-persisted session. The pair is installed
only when the new slot starts on kiro-cli (`_slot_starts_on`, the provider
factory's own member-aware gate): it joins with provider `acp`, so a slot on KAS
or any other backend would drop it at its first turn (`detect_provider_switch`)
and reopen from the transcript. There it imports transcript-only and its tab is
marked.

**A KAS session travels as `layer_b_kas`.** The default engine keeps a session
as `<kiro home>/sessions/<bucket>/sess_<id>/` (`session.json` + `messages.jsonl`),
not as the pair above, so the sender reads it there (a `sess_` sid is KAS's own
mark) and ships it under its own key, with the same `{envelope, events}` shape.
Not under `layer_b`, which an older importer would install as a kiro-cli pair: it
drops the unknown `layer_b_kas` and lands transcript-only, and the bundle's
`layer_b_skipped` marks its tab. `messages.jsonl` travels byte-exact;
`session.json` leaves without `_meta` (the sender's MCP server URLs and headers)
and `description`. On arrival it is installed under a fresh `sess_` id, owner-only,
in the bucket of the runtime's default work dir (`<data home>/workspace`), with an
empty title, no `_meta`, `description` or `autopilot`, and that directory as its
paths (KAS refuses to load a session with none), then joined with provider `kas`.
KAS finds a session by id in any bucket, so a resume from another directory (a
crew member's) still loads it. `agentMode` is kept: a resolved agent is re-applied
on resume, and KAS falls back from a mode it does not have. A failure removes the
session's files and directory and imports transcript-only, as for the pair. It is
installed only when the new slot starts on KAS (the same `_slot_starts_on`
gate): a slot on another backend would drop a `kas` join at its first turn and
reopen from the transcript, so it imports transcript-only and its tab is marked,
as before this key. The size and v1
fallbacks of the send drop both keys.

Sub-agent conversations deliberately do **not** travel. Their results were
already injected into the parent conversation, so they are inside Layer B
already; only `spawn_continue` against one specific sub-agent is lost on the
peer.

### 14.2 Copy, never move

Import **always allocates a new slot key** and never mutates or deletes an
existing session, on either side. Consequences worth stating:

- the source tab is untouched, so a failed transfer costs nothing;
- a repeat click sends a second copy rather than erroring, so the action needs
  no confirm step and no idempotency key;
- there is no "move" verb and nothing in this feature can destroy a
  conversation.

### 14.3 What travels, and what deliberately does not

| Field | Travels? | Why |
|---|---|---|
| transcript (`user` / `assistant` turns) | yes | Layer A — the portable display copy. Tool and system frames are dropped from it: they reference local tool state. An `inject` row that opened a turn (`TURN_OPENING_INJECT_KINDS`: `cron`, `mcp_app`, `resource`, `synthesis`, `automation_notice`, `workflow`, `heartbeat`) travels as the `user` prompt the model received, with an additive `injected: <kind>` key, in a sent copy and in both export formats (§14.7). An importer stores it as a `user` turn marked `personAuthorityWithheld`, so a Regenerate there does not lend the cron's or app's text the person's authority over session directives, and `textInjected`, so that Regenerate runs it as injected text, not as the person's words; it also carries `importedInjected`, so a re-export sends it as `injected: "injected"` again and the next import withholds the person's authority too; an older importer drops the key. |
| `section_markers` | yes, when the session has any | The agent's chapter breaks. Each carries `at` (the count of transcript turns before it), `label`, `content` and `ts`; label and content are credential- and exfiltration-redacted and capped. The importer checks each one against `SECTION_MARKER_SCHEMA`, redacts it again and puts it back between the same two turns; a bad marker refuses the bundle with a `transfer_section_marker_*` code. An older importer drops the key. |
| **`layer_b`** (kiro-cli context: envelope + events) | **yes (v2)** | Layer B — the real context window, so the session RESUMES rather than replaying a lossy ~8K prefix. Only host-naming fields are rewritten on arrival (fresh `sid`, cleared `cwd`/`allowed_*_paths`, target agent), and the sender's tool grants (`trusted_tools`, `allowed_commands`) are emptied so this host's approval posture applies, as for KAS's `autopilot`; deny-only fields are kept. The conversation payload travels **byte-exact and unredacted**, because its thinking-block signatures are validated on replay. Optional, and best-effort on import. |
| **`layer_b_kas`** (a KAS session: `session.json` + `messages.jsonl`) | **yes (v2)** | The same, for the default engine's session store (§14.1a). `messages.jsonl` is byte-exact; `session.json` drops `_meta` and `description` before it leaves, and gets a fresh `sess_` id, an empty title and this host's default workspace on arrival. |
| sub-agent conversations | no | Their results are already inside Layer B as injected context. Only `spawn_continue` on one specific sub-agent is lost. |
| memory (preferences, semantic KV, lessons) | no | A workspace's memory is a per-instance scope, and copying it across hosts is the risky, hard-to-undo part of a transfer. The peer keeps its own. |
| `title` | yes | Prefixed `⇄ ` and suffixed `(from <origin>)` on arrival, so a transferred tab is never mistaken for a locally-born one. The prefix is stripped before re-bundling so a session bounced back and forth does not accumulate one prefix per hop. The sender's `origin` is its `dashboard.instance_label` when set, else its host's first DNS label (`local_instance_label`), so two gateways on one host send distinguishable origins only once each has a label. |
| `agent` | hint only | Applied only if the target has an agent by that name, else dropped. An agent template is a local object; carrying the name blindly would leave the slot pointing at nothing. |
| **`project`** | **no** | The headline decision. The source's checkout path almost never exists on the target (a Mac worktree path on a Linux dev desk), and a slot pointing at a missing directory scopes file search and steering to nothing. The session arrives **unscoped** and the user re-picks a project. |
| `model` | no | Accounts differ in entitlement, so an id the source is served can fail at runtime on the target. The target resolves its own default ([model-selection](../common/model-selection.md)). |
| `workspace` | no | Workspaces are per-instance memory scopes; a matching name still means a different memory. |
| `folder_id`, `tags`, `tags_revision`, `pinned`, `artifact`, `app`, `linked_session_key`, `forked_from`, `forked_from_created_at`, `fork_point_mid`, `fork_point_ts`, `fork_direction` | no | Local-graph references that would dangle (`tags_revision` is the per-instance change identity of `tags`; it travels with them). |

`bundle_version` is refused when **outside the supported set** (`{1, 2}`) rather
than best-effort parsed: the two ends are independently-updated installs, and a
silently misread field would land as corrupted conversation. Accepting both
versions is what lets a v2 instance still receive a copy from a v1 one.

### 14.4 API

| Method and path | Purpose |
|---|---|
| `POST /api/instances/{id}/send-session` | Sending side. Body `{"slot": "<local slot key>"}`. Bundles the local session and delivers it over that instance's open tunnel. |
| `GET /api/chat/slots/{slot}/export` | Sending side, file hop. Streams the SAME bundle as a gzipped download instead of over a tunnel — see §14.7. `?format=md` streams it as a human-readable Markdown transcript instead; see §14.7a. |
| `POST /api/chat/slots/import` | Receiving side, for BOTH arrival routes. Accepts a bundle — gzipped or plain JSON, sniffed from its own bytes — and materialises a new slot. Answers `{ok, key, title, messages, resume_mode, folder_id}`; `folder_id` is the arrival folder in THIS instance's own tree (`""` when unfiled), so the client can open its path. An optional `import_key` in the bundle makes a retry answer the session the key already made, with `existing: true`; see §14.5a. |

`send-session` goes through the same `_guard()` as every other route in §6
(owner-only, never Slack, feature-gated, SEL-audited by `_audit` as `instances_<operation>` with
operation `send_session`). It returns `{ok, instance, remote_key, messages, resume_mode}` (`resume_mode` is the peer's, `""` from an older peer).

Status codes: `404` unknown instance or unknown local slot, `400` a
non-persistent source session or a malformed body, `503` the manager is not
running or the source could not be persisted first, `502` the peer refused or
was unreachable (the peer's own `code` is forwarded). After assembly, the sender
passes the exact validated chain keys that produced the bundle to
`ConversationLog.publication_hold` immediately before the tunnel POST. Any
membership change is retryable as `503 transfer_snapshot_unstable`. The hold
ends before that awaited call, so it never blocks the event loop. Serialising a
large bundle to its upload file takes long enough for the line to tighten
meanwhile, so `send_session_bundle` runs the same revalidation again (its
`recheck` hook, off the loop) after each serialisation and immediately before
the request; a line tightened there is the same `400` / `503`, with nothing
sent. The transmit itself is the accepted residual window.

**`send-session` is NOT another token-crossing route.** §6's invariant holds:
`connect`, `refresh-token` and `embed-token` remain the only routes whose response
carries a minted token (§6 owns that set). The chat proxy cannot join them in-band
either: its
allowlist (§6) forwards only the peer's `api/chat` and `api/stream` surfaces and
three exact room routes — none of which mints anything — so the peer's own token-minting routes are
unreachable through it. That is a property of the allowlist, so it must be
re-checked whenever a prefix or route row is added: a new row that reached a minting route
would make the proxy a token-crossing route without touching this file.
The transfer needs the
credential but the browser does not, so the
request is issued **inside `SshTunnelManager.send_session_bundle`** — the token
never leaves the manager and is never logged. The minted token is a sign-in
link, which the peer refuses as a cookie, so the manager trades it once at
`GET /api/status?token=` and sends only the resulting session cookie (so it
cannot land in the peer's access log). The trade runs as soon as the link is
stored (connect, re-mint, self-heal), inside the link's click window, and the
session is cached against that link. Any audit of where tokens leave the gateway
still finds exactly the routes §6 names.

### 14.5 Trust model for an inbound session

An imported transcript is untrusted input that later becomes context an agent
re-reads, so:

- reaching `/api/chat/slots/import` requires a valid dashboard credential, which
  in practice means a token this hub minted on that host — a peer cannot push a
  session into an instance it has no credential for;
- the body is **streamed to disk** on arrival and never held in memory
  (`_read_bundle_body`), so a session of any size is copied rather than refused —
  the owner's decision that a transfer is never blocked by size. Validation is
  STRUCTURAL only (version, that `messages` is a non-empty array of
  `{role, content}` objects, field types); there is no message-count, per-message
  or total-content ceiling, and no byte ceiling either. The host's own resources
  bound an arrival instead: the disk headroom stops the write, and the memory
  admission gates the parse;
- every message's role is checked against `user`/`assistant`;
- assistant content is credential- and exfiltration-redacted on the way in,
  matching the fork path. User turns are left verbatim: redacting what the human
  typed would corrupt their own words;
- **import does not drive a turn.** The session lands as a tab and waits for the
  user to type. This is the feature's main security advantage over an
  agent-facing "send a message to a peer" tool: no inbound text can make a
  remote agent act.

### 14.5a Arrival: one route, one set of rules

`POST /api/chat/slots/import` is the **only** server route behind both ways a
session can arrive — a peer's `send_session_bundle` pushing over the tunnel, and
a person importing an exported file from `ImportSessionItem`. So everything
that must hold for "a session arrived here" is written in `api_chat_slot_import`
and nowhere else. Three rules live there.

**An import key makes a retry find the session it already made.** A caller that
may resend an import it never heard back from sends `import_key` in the bundle
(1-128 characters of `A-Z a-z 0-9 : _ -`; a present field that is not one, `null`
included, is `400 transfer_bad_import_key`). The key is a bundle field and not an
`Idempotency-Key` header because that header is `crew_api_idempotency`'s contract,
which replays a first answer and refuses a different body; this key answers with a
session and lets a deleted one import again. The first import of a key answers
`existing: false`; one that comes back with a key whose session is still here
creates nothing and answers `200 {ok: true, key, resume_mode, existing: true, ...}`
with that session, whatever bundle it carries. Imports of one key run one at a
time, so two concurrent ones make one session. The record of which session a key
made (`dashboard/session_import_keys.py`, the `session-import-keys` kind under
`member-records/`, one file named by the SHA-256 of the caller's app scope and the
key, never the key) is written, and its directory and that directory's parent
synced, before the transcript, and
taken back only when the import is cancelled (under the key's lock); any other
failure leaves it naming a transcript that is not there, which reads as gone, so a crash between them leaves a record naming
no session, never a session with no record. A record is kept 30 days from its
write (`TTL_SECS`): an older one reads as none, and a sweep at most hourly, started
when a keyed import releases its key, removes expired files (an unreadable one by
its modification time), each re-read under that key's lock so a record an import
has just replaced is kept. Whether the session is still here is read off its transcript's
`created_at`: a session the person deleted, or one that never landed, lets the key
import again (`existing: false`), and so does a transcript holding only the
import's frozen-prefix line (the gateway stopped before the full save); a closed
one still answers; an unreadable transcript or record is
`503 transfer_import_key_unverifiable` rather than a second session. A cancelled
import keeps the key locked until its record write finishes and is taken back. The
slot-cap check runs after the key lookup, because a repeat's answer may be a
session that already holds the last slot. With no key the route answers as it
always did, with no `existing` field.

**The body is gzip or plain JSON, decided by its own first two bytes.** Not by
`Content-Type`: `GET .../export` answers `application/gzip`, a browser uploading
that same file off disk sends whatever its platform guesses, and the tunnel sends
`application/json` — sniffing the magic (`1f 8b`) keeps all three working without
asking any caller to relabel what it already sends. The tunnel's plain-JSON body
is unchanged on purpose: the sender is an independently-updated install, so a
receiver that started demanding compression would refuse every peer that has not
shipped this yet. Either way the document is read as UTF-8. One leading
byte-order mark (`EF BB BF`), which a Windows editor writes when it saves "UTF-8
with BOM", is dropped before the parse, as `json.loads` drops it from bytes.

**The body streams to disk; it is never held in memory.** The raw body is
written to a temp file under the crew home a chunk at a time
(`_stream_request_to_file`), a gzip body is stream-decompressed to a second temp
file (`_gunzip_file`), and only the parse loads the document. Reading
`request.content` rather than `request.read()` is deliberate: `request.read()` /
`.post()` / `.json()` buffer the whole body and are the calls aiohttp enforces
`client_max_size` in, so reading the raw stream bypasses that limit — exactly as
the streaming multipart upload in `dashboard/file_api/uploads.py` streams past the same limit
under its own bound. A session of any size therefore arrives rather than being
refused, and memory is bounded by the disk write, not by the body's size.

**Staging files are reclaimed.** Every import and export temp file lives in
`data_home()/tmp/session-{import,export}` and is removed in `finally` by the
transfer that made it. A crash or kill skips that, so the first use of each
directory in a gateway process removes its direct-child regular files older than
the process (`_sweep_orphaned_staging`); symlinks and subdirectories are never
followed or removed. Without it, orphans would count against the disk headroom
and the disk gate would refuse imports the volume could hold.

**Layer B is validated one record at a time.** Its JSONL records sit inside one
JSON string, so the memory admission cannot count them; `_events_jsonl_is_loadable`
walks the string by index instead of splitting it, keeping one record alive.

**There is no size wall, operator-set or otherwise.** A byte ceiling would bound
the disk and the memory an arrival uses, and both are bounded directly (the disk
headroom and the memory admission below), so a ceiling would only refuse
sessions the host can hold. The body is not read through `client_max_size`, so
there is no comparison against it either.

The per-body streaming bounds the ARRIVAL; the sum across concurrent arrivals is
what reaches a host, so an arrival is also ADMITTED rather than merely started.
`_expansion_admission` caps how many bundles are resident at once and keeps a
short queue in front; anything past the queue answers `429 transfer_expansion_busy`
immediately rather than parking, because a queue that grows without limit is the
same failure with a delay in front of it.

The upload itself runs before that permit, so a slow sender never holds it, but
each upload holds a staging-file descriptor while it streams. `_upload_admission`
caps how many bodies stream at once (`_MAX_CONCURRENT_UPLOADS`); it is taken
before the staging file is opened, released when the stream ends, and past it an
upload answers `429 transfer_uploads_busy` with no file opened.

Validation and the receive-side row build run in worker threads, and only the
newest `_IMPORT_WINDOW` (500) rows are hydrated into the slot, the same window a
session opened from History gets. The older rows are written straight to the
transcript as its frozen prefix just before the durable save, which carries them
verbatim, so every row lands on disk exactly once and neither the slot's
in-memory cap (`_MAX_SLOT_MESSAGES`) nor the hydration cost depends on the
session's length. Each row's `meta.mid` and `ts` are minted once, before the
split, so the prefix and the window agree on identity. The prefix is written one
row at a time into a staged file that is renamed into place, never joined in
memory. A save that fails removes the prefix file, and a cancelled import
abandons it: the writer's thread outlives the task, so the worker marks the
file published after its rename and the cancellation arm marks the import
abandoned, each reading the other's flag in the same step, and whichever comes
second removes the file. The lock covers only those two flags, never the rename
or its retry sleeps, so the event loop never waits on the worker. The durable
save that follows runs as a shielded future for the same reason: its worker
cannot be stopped and reads the prefix back as it writes, so a cancellation
that lands during it removes nothing until the save finishes, then removes the
transcript it wrote. A gateway that exits before that save finishes can still
leave the transcript behind; that residual is accepted.

The permit is held from the moment the body is on disk to the end of the
ARRIVAL: it is entered on an `AsyncExitStack` the handler owns, which is why the
arrival is a separate function from the route. What has to be bounded is how many
parsed bundles are resident at once — a bundle is resident through validation,
redaction and persistence. The upload itself is NOT under the permit: it holds
one chunk of memory however large or slow it is, so a sender trickling a byte at
a time must not occupy a permit every other import waits on. The temp files are
removed as soon as the document is parsed: it is the parsed bundle that must be
bounded, not the bytes on disk.

**A sender that goes quiet is cut off.** The body read has no total deadline,
because a body has no size ceiling, but a no-progress one
(`_stalling_chunks`): every chunk that arrives moves it
`DEFAULT_SESSION_TRANSFER_TIMEOUT_SECS` ahead, the same rule the sending side's
upload follows, and a lapse answers `400 transfer_body_unreadable` and removes
the temp file.

**The disk write stops before the volume fills.** A small gzip body can expand
to anything once there is no ceiling, so the raw stream and the decompression
both re-read the volume's free space every `_DISK_CHECK_EVERY_CHUNKS` chunks
(4 MiB) and stop once it is down to `_DISK_HEADROOM_BYTES` (1 GiB), answering
`507 transfer_disk_full`; nothing is imported and the temp files are removed. A
volume whose free space cannot be read is not gated. A write the kernel refuses
for lack of room (`ENOSPC`, `EDQUOT` from a disk quota, `EFBIG` from a file-size
limit), which the headroom check cannot see, answers the same `507`
(`_is_disk_full`); any other write error keeps the body's own code. The temp files are created
in a worker (`_new_import_temp`), never on the loop.

**The parse is admitted by memory, and waits rather than refuses.** With no size
ceiling, what keeps a large import from exhausting the gateway is
`_memory_admission`: before the document is parsed it reserves a text factor
times the document's size on disk, plus
`_PER_VALUE_BYTES` (96) for every JSON value the parse can build and
`_PER_MESSAGE_BYTES` (1 KiB) per message, since a document of many small values
costs far more in objects than in text (an array of empty objects is about 24
times its size). The factor follows the document's widest character, because
CPython stores a whole string at the width of its widest one: `_parse_factor`
is the decoded text's width plus twice the parsed strings' width, at least
`_PARSE_MEMORY_FACTOR` (3). ASCII is 3, one CJK character 5 or 6, one emoji 9
(escaped) or 12 (raw); measured peaks are 2.05, 4.75, 7.25 and 8.0. All three
figures are read off the file a chunk at a time by `_measure_document`: rows
(messages and section markers) as the objects directly inside a top-level array,
found by bracket depth outside strings so an escaped key cannot hide one, the widths by UTF-8 lead bytes and `\u` escapes, values by
the `{` `[` `,` `:` bytes outside strings, one of which precedes every value but
the outermost (escapes are dropped and string contents cut out first, so a
code-dense transcript or an embedded log reserves nothing for the marks in its
text). It is admitted
only once the available memory, less what other admitted imports have reserved
and a fixed headroom, covers it. Both memory readings are the host's clamped to
the gateway's own cgroup (`_gateway_memory`): the tightest `memory.max` on its
ancestry and the headroom under it (`_cgroup_memory_bounds`, over the walk subagent
sizing uses, `subagent._container_cgroup_reading`), so a gateway in
a memory-limited unit or container is budgeted against that limit, not the host. Short of that it WAITS, re-reading every
`_MEMORY_POLL_SECS`, so a large session imports late rather than not at all, and
two large imports run one after the other. It refuses only when waiting cannot
help: the estimate is larger than the host's total memory (`413
transfer_bundle_too_large`, naming both figures), or nothing was freed within
`SESSION_IMPORT_MEMORY_WAIT_SECS` (`429 transfer_expansion_busy`, retryable). A
host whose memory cannot be read is not gated. The reservation spans the whole
arrival, on the same stack as the permit. The parse decodes text as it reads, so
the raw bytes are never resident beside the document, and the arrival drops the
raw document once validated and the Layer B text once written.

A corrupt or truncated stream answers `transfer_invalid_gzip`, distinct from
`transfer_invalid_json`, because "your file did not survive the trip" and "your
document has a syntax error" send a reader to different places. A concatenated
(multi-member) gzip is refused rather than decoded to its first member: the
export writes exactly one member, so decoding one and dropping the rest would be
a truncation nobody asked for. A body opening with the zip signature
(`PK\x03\x04`, the shape of a Kiro IDE session export) answers
`transfer_unsupported_format`: the file is fine, its format is one the import
does not read.

**The session is filed under `Imported` / `from <sender>`.** The second rule, and
the reason it lives beside the first: a gzipped file arriving from a person and a
plain-JSON bundle arriving over the tunnel are the same event carried by different
transport, so the encoding must decide neither how the bytes are read nor where
the session lands. `src/kiro_crew/dashboard/arrival_folders.py` owns it; the
decision record, including why the tunnel's previously-unfiled default was
changed, is
[rfc-arrival-provenance-filing.md](../../request-for-change/rfc-arrival-provenance-filing.md).

`<sender>` is the bundle's redacted `origin`. It names a folder and confers
nothing: `origin` is a field of an untrusted bundle, so it is never read as an
identity. A bundle with no `origin` is filed under `Imported` directly rather than
under an invented "from unknown". The names are ASCII English literals, because a
folder created here is an ordinary sidebar row a person can rename, and a name
re-derived per render from the active locale would fight that rename.

Four properties make the filing safe to run on an authenticated write route:

- **An app-scoped arrival creates no folder and adopts none**, so it lands
  unfiled. The folder store has a global ceiling (`MAX_CHAT_FOLDERS`), and an app
  token that could create a folder per arrival could loop imports with distinct
  `origin` values until the person is refused a folder of their own. The identity
  is the caller's, from the shared `effective_request_app` rule — never from the
  body.
- **Placement is resolved only after the slot exists**, as the last `await` before
  the durable save. The handler re-checks the live-slot cap after its own last
  `await` and can answer `409` there, and a folder written in front of that check
  is left behind when it fires.
- **Find-or-create is atomic across both levels**, inside one `mutate_folders`
  transaction — the shape `ensure_channel_folder` already uses (§ chat folders) —
  so two arrivals from one peer cannot each create a folder with the same name,
  and a delete of `Imported` cannot land between the two appends. The lookup
  compares the name the store WRITES (trimmed and clipped to 100 characters), or a
  long sender name would miss the clipped row a previous arrival wrote.
- **Filing is best-effort, and a mid-import delete is repaired.** A ceiling
  refusal or a store write failure lands the session unfiled rather than failing
  an import that would otherwise work. The folder is re-checked immediately before
  the durable save and again after the slot is re-registered in `state._slots`:
  for the whole finalisation stretch the slot is retracted from that mapping,
  which is what the folder delete handler's unfile sweep iterates, so without the
  second check a delete in that window would leave a dangling `folder_id`.
  The repair writes only while `state._slots` still holds that slot OBJECT. A
  close landing inside the folder-existence await pops the slot and then persists
  `closed=True`, so an unguarded repair would write the imported object's
  `closed=False` over it and resurface the tab the person dismissed; the repair is
  skipped instead, which leaves a dangling `folder_id` on the archived record —
  the state the folder delete handler already documents as ignored on the next
  load. The condition is deliberately the opposite polarity to
  `chat_handlers._slot_still_ours`, which counts an absent key as still ours
  because a close pops before its own teardown.
  Best-effort covers the FOLDER, never the transcript: before the handler reports
  success, one delete witness runs on EVERY path, and a session deleted while the
  import was finishing is rolled back with a `409` rather
  than reported as landed. Two distinct witnesses reach that one refusal. The
  repair's own save returns a clean `False` — not an exception — when the
  delete-won guard fires; and because a save reporting success does not imply that
  guard decided anything (best-effort converts a raising save to success), the
  import also asks `session_was_deleted` unconditionally afterwards. Every
  finalisation save is also PINNED with `expected_slot_name`, because the
  synchronous `state._slots.get(slot.key) is slot` check in front of it is
  check-then-act: the save's executor wait frees the event loop, so a close landing
  in that gap pops the slot and persists `closed=True` while the in-flight save
  still holds `closed=False` in memory. Absent the pin, `chat_persistence` skips
  its commit-boundary recheck entirely and the stale snapshot lands on top of the
  dismissal, so the tab the person closed comes back. With the pin, a `False` has
  TWO meanings and they take opposite paths: re-reading the map (synchronous, so it
  cannot race) separates them. A map that no longer holds this slot means the pin
  refused, so a close or replacement won — the import landed and the close is the
  person's own later action, so the write is SKIPPED and success still reported.
  A map that still holds it means the delete-won guard fired, which is terminal and
  answers `409`; reporting a pin refusal as a deletion would claim data loss that
  did not happen. Without that
  second, unconditional check the common case is unguarded: a `DELETE` landing in
  the folder-existence await removes the transcript while the folder it points at
  is still fine, so the repair branch is skipped entirely and the handler would
  answer `200 ok` for data that no longer exists. Nothing re-arms after either
  witness, so reporting the import as landed would be a success no later flush
  ever corrects. Nothing awaits between that unconditional check and the response,
  which is the second half of the invariant and why the arrival-row mark below
  sits above it: any await in that gap reopens the window the check closes,
  because the `DELETE` lands inside the await and the check has already passed.
- **A failed import takes back the folders it created.** The row is committed
  before the transcript's durable save, and nothing reclaims an empty chat folder
  afterwards, so every later failure path passes the rows the filing reports in
  `ArrivalFiling.created_rows` to `discard_arrival_folders`. Only rows the filing
  CREATED, never one it adopted: adopting means the person already owned that row.
  Four guards, all inside the one transaction so no answer can go
  stale: a row any LIVE slot is filed into is left alone, because a concurrent
  arrival or a person's move can have filled it; a row whose child survives is
  left alone, because removing it would orphan that child; a row carrying the
  `arrival_adopted` marker is left alone, because a later arrival has filed into
  it; and a row the PERSON has edited is left alone, because none of the first
  three can see an edit. A rename, colour, icon, tag, project directory, default
  agent or move files no session into the row, writes no marker and leaves no
  child, so all three earlier guards pass and the edit would be deleted with the
  row. The window is the whole finalization tail rather than one failing save: the
  last of the three rollback call sites is the delete-witness refusal, past the
  transcript save, the folder-existence await and the shared-row mark, so a row is
  already visible in the sidebar while it can still be reclaimed. The comparison
  is against the record the RESOLVER wrote — carried in `created_rows` as
  `(id, name, parent_id)`, not stamped on the row — so a surviving row's record
  stays identical to a hand-made folder's and a successful import leaves no
  bookkeeping in the store. Content fields (`name`, `parent_id`, `project_dir`,
  `default_agent`) plus the presence of any key a created row never carries
  (`color`, `icon`, `tags`, `owner_app`) count as an edit; `order`, `collapsed` and
  `hidden` are sidebar position and view state and do not, because they carry
  nothing a person loses when an EMPTY auto-created row is removed. A case-only
  rename counts as an edit even though `_find` deliberately treats it as the same
  folder, because lookup wants those to be one row and deletion wants to know the
  person touched this one. The marker exists because the live-slot read cannot see an ARCHIVED session
  — it is popped out of `state._slots` — so a row an archived session is filed
  into looks unoccupied and has no surviving child. It is written on the LANDED
  path (`mark_arrival_folder_shared`) rather than in the resolving transaction,
  and only for the destination
  the filing adopted: an adoption that never becomes a session needs no
  protection, and a mark written at adoption time could not be taken back, so two
  concurrent same-origin imports both failing their durable save left each
  other's rows marked and the pair leaked for good. Either way the rollback needs
  no scan of persisted sessions. An archived session reaches one of these rows a
  second way, which the marker does not cover: a person drags an unrelated session
  into a brand-new arrival folder and closes its tab. A hand move is not an
  adopting import, so it writes no marker, and the row has no surviving child
  either, so every guard passes and the rollback would delete a placement that
  archived session still names — a dangling `folder_id`. The folder handler
  records the destination id in memory on the state (`note_folder_filed`), past
  its own durable save so a placement that was refused claims nothing, and the
  rollback unions that set into the same occupancy read. In memory rather than
  stamped on the row because an arrival row is deliberately indistinguishable from
  a hand-made one, so a flag would have to be written for EVERY destination and
  would leave bookkeeping on ordinary folders; memory is also the matching
  lifetime, since the rollback it protects runs seconds later in the same process
  and a restart has no in-flight import to roll back. The set holds ids, so it is
  bounded by the number of distinct folders filed into rather than by how often
  they are filed, and an id is never dropped, so moving the session out again
  leaves the row spared — erring the same way the marker does, toward a folder the
  person can delete over one something points at. That write sits immediately ABOVE the final
  witness, because it is the last await on the path: below the witness its await
  would yield the loop past the last check, so a `DELETE` landing inside it
  removes the transcript and pops the slot while the handler still answers
  `200 ok`, which is the identical window the witness exists to close. A second
  witness below the write buys the same guarantee and costs either an extra `stat`
  on every import that adopted nothing or a conditional witness, which is the case
  analysis the unconditional shape refuses. The ordering's cost is that one
  refusal can follow the mark: a delete landing in that await leaves the row
  marked while the import gives up, so the creating import's rollback can never
  reclaim it — one visible, deletable row, and only when the creating import also
  failed, which the next arrival from that origin adopts rather than duplicating.
  It is an optional key, the shape
  `create_folder_record`
  already uses for `color` and `owner_app`, and it is one-way: a row that has been
  shared is never reclaimed again, which errs toward leaving an empty row the
  person can delete rather than removing one somebody is filed into. That write
  REPORTS whether the row is marked, and the handler acts on the answer, because
  the mark is the only thing sparing an adopted row once the session archives out
  of the live-slot occupancy read. A write that raised, or a row already gone,
  reports unprotected; the handler then clears and persists the session's
  `folder_id` under the same slot-identity guard the filing repair uses, so the
  session is genuinely unfiled rather than left pointing at a row a concurrent
  creator's rollback can reclaim. Reporting rather than raising keeps filing from
  failing an import whose transcript has landed. That same landed write carries the
  UNHIDE: re-engaging a hidden folder un-hides it, matching the folder CRUD
  handler's unhide-on-assign rule, but an adopted row is absent from `created_ids`
  so no rollback can put the flag back. Applied during resolution, any import that
  later failed would have flipped the person's visibility preference on a row it
  filed nothing into — deterministic, not a race. So the filing REPORTS the adopted
  rows it found hidden in `ArrivalFiling.hidden_ids` and leaves them alone, and the
  landed write flips them in the same transaction as the mark, costing a landed
  import no extra round trip. A failed unhide does not report the placement
  unprotected: it leaves a row merely hidden, which the person can reverse and
  which costs the placement nothing. The window
  the move opens is the sliver between the durable save and that write, during
  which the slot is retracted from `state._slots`: a creator's rollback landing
  there deletes the row, and the handler's own filing repair then renders the
  session at the top level — the outcome an unfiled arrival always had, and the
  same one a folder delete produces. The ids are walked in reverse
  (they are recorded parent-first), so the child is taken before its parent and
  the parent then satisfies the second guard on the same pass. The rollback never
  raises — the caller is already answering a failure, and a store error here would
  replace a precise coded refusal with a 500.

  This covers the durable-save `503`, the generic finalisation failure and both
  `409` refusals. It deliberately does NOT cover
  cancellation: that arm rolls back synchronously because awaiting inside a
  cancelled task is not dependable, while the folder store's lock is async. A
  shutdown or disconnect mid-import can still leave one empty row, which stays
  recoverable by hand because the row is an ordinary visible folder.
- **A refusal claims only what it achieved.** The transcript is persisted before
  the final witness runs, and that witness reports "deleted" for three different
  situations: the file is gone, the file belongs to a NEW incarnation, and
  existence is unverifiable. Only the first makes "nothing was kept" true, so the
  refusal reads the disk once through `session_transcript_remains` and answers
  `409 transfer_import_deleted` when nothing is left, or
  `409 transfer_import_deleted_partial` when a transcript remains. The remaining
  file is deliberately NOT unlinked: a new incarnation belongs to another session,
  and an unverifiable read names nothing that can safely be removed. That probe
  fails closed toward "something remains", because the dangerous direction is
  promising a clean slate that does not exist.

  Its key-scoped unwinding reads the slot table for THREE outcomes, not two,
  because `dict.get` answers `None` for an absent key exactly as it does for a
  replaced one. This object still holding the key: pop it, drop the Layer B join
  and remove the pair. A DIFFERENT object holding it: touch nothing, because the
  slot, the join and the files are that writer's. No object holding it, which is
  what the ordinary permanent delete leaves behind: drop the join and remove this
  import's OWN pair, since nobody else owns it and the delete does not unwind
  these module-local helpers. The last case is scoped to the sid this import
  already knows: the unlink targets that sid rather than the one the join reports,
  and the join is dropped only while it still NAMES that sid. An absent key is not
  evidence that the mapping at it is this import's — a replacement can register its
  own join and be popped again inside the same tail — and a forget by key alone
  would take that replacement's mapping and its continuable mark with nothing to
  re-arm, since this refusal return is terminal. `resumable_sid` and
  `forget_conversation` both resolve `_session_map.get` on the same folded key, so
  the guard reads the exact value the forget would report and delete, and both are
  synchronous with no await between them.

### 14.6 Direction and topology

The submenu on a given dashboard lists **that** gateway's registry, so a push
runs hub → peer. Because each remote dashboard is embedded as an iframe (§3), a
"send" driven from inside a remote pane would need that remote to reach back to
the hub — usually impossible (a dev desk cannot SSH to a laptop). Sending in the
other direction is therefore done by registering the peers you want on each host
that should originate a transfer, and a hub-initiated **pull** (read a peer's
session over the same forward) is the natural follow-on that would make
remote → hub and remote → remote work without any reverse reachability.

### 14.7 The file hop (`GET /api/chat/slots/{slot}/export`)

The same bundle, written to a file instead of pushed down a tunnel. Code:
`src/kiro_crew/dashboard/session_export.py`, with the menu action
`ExportSessionItem` mounted beside `SendToInstanceSubmenu` in the shared
`SessionActionsMenu`, and `ImportSessionItem` — the reverse direction — mounted
directly beside it, because the file this reads is the file that row writes. The
same row is also mounted among the create entries of the sidebar's New menu,
since an import creates a session.

**Import outlives its menu.** A native file picker blurs the window, and Radix
menus close on window `blur`, so the row unmounts before the user confirms a
file. The picker therefore opens from an input on `document.body` with a native
`change` listener, and the upload runs through `useMutation` option-level
callbacks, which still fire for an unmounted row. On success the row is listed
in the answer's `folder_id` and the slot list is refreshed; a failed refresh is
not surfaced, because the switch loads the session by key and the next slot
frame lists it. The resume answer in `chat_api/resume.py` carries the same
`folder_id`, on both the revive and the already-open path, so a resumed session
in a collapsed folder opens that path the same way.

**The import respects a move made during the upload.** The row captures the
user's position with `captureForkOrigin` when it is chosen, and on success
switches only if `forkMayOpen` says the user has not moved since, the rule a
create or fork follows. When it switches, it does so with `keepTargetOnMissing`
(right after the answer, a 404 is the create/fetch race) and asks the sidebar
to open the folder path with `requestSlotFolderOpen`, so a collapsed Imported
folder shows the row. When the user has moved, the import stays listed and does
not switch.

**The outcome lands in a shell notice.** The unmounted row cannot show an
outcome, so `ImportSessionOutcomeNotice` does. Each layout mounts one copy: the
popout and embed frames above the app's layout branch, the dashboard inside its
local pane. A refused import is always reported there. A success is reported
there only when the import did not switch because the user moved: it names the
session ("Imported: <title>") with Open and Dismiss. Open switches with
`announceOnMissing`, because a session that is gone or fails to load minutes
later is a real failure, and opens the folder path. The dashboard's copy also
goes to `/chat` through `useGuardedLeave`; the frames' copies route themselves.
An import in flight keeps every mounted import row disabled.

**Why the hop exists.** §14.4's send is a request/response between two live
gateways, so it needs both machines up at the same moment, reachable from one
account, with a working tunnel between them. A laptop that is asleep can receive
nothing, and two machines that never see each other have no path at all. A file
needs none of that.

**It adds no format.** `bundle_version` stays **2**. The keys the export adds
(`injected`, `section_markers`) are additive, which is what keeps §14.3's compatibility promise: `_validate_bundle`
refuses an unrecognised version outright but drops an unknown KEY silently, so a
version bump would stop every instance that has not updated from receiving
anything, while a new optional key costs it nothing.

The response is `application/gzip` with
`Content-Disposition: attachment; filename*=UTF-8''<percent-encoded name>` and
`X-Content-Type-Options: nosniff`. The name is `<title-slug>-<stamp>.kcsession.json.gz`.
The slug is script-PRESERVING — a CJK, Cyrillic or accented title keeps its
characters, because the header carries them percent-encoded, which is the spelling
every other download handler already ships (`handlers/files.py`,
`handlers/diagnostics.py`, `handlers/wakatime.py`). Percent-encoding is also what
makes the header injection-proof: a title cannot contribute a quote, a semicolon,
a CR or an LF.

Status codes: `404` unknown slot, a slot an app token does not own, or a
CHANNEL-LINKED slot named by an app token — all three answer the same code,
because a distinguishable 403 would let an app enumerate slots, or learn which of
its own slots carry a channel link, across the isolation boundary (CWE-204);
`400` an incognito or
temporary session (`export_slot_not_persistent`) or one with no visible messages
(`export_bundle_empty`); `503` no consistent
view of the transcript could be taken (`export_snapshot_unstable`, retryable);
`500` any other assembly failure (`export_failed`). SEL-audited as
`chat.slot_export`. There is no size refusal: a session of any size exports.

**Owning the slot is not owning the transcript.** A channel-linked slot displays a
conversation that lives on the channel's own session, and `get_or_create_slot`
auto-binds that link from a channel-shaped slot NAME, which the creating caller
supplies. So an app can hold a slot it legitimately owns whose transcript belongs
to a channel it does not. An app token is therefore refused on any channel-linked
slot rather than the handler reasoning about the binding — fail closed, because
the cost of being wrong is a foreign conversation leaving the app sandbox. The
dashboard owner is unaffected, being entitled to both.

**Export is never blocked by size.** There is no producer-side reject preflight:
a session of any size exports, carrying the FULL conversation and (when the
operator opted in) the FULL Layer B. There is no "refuse a bundle the importer would
reject" preflight, because the importer does not refuse on size either — the
two halves agree by both dropping the ceiling, not by consulting one shared bound.
The only structural refusals left are an empty transcript (`export_bundle_empty`)
and the non-persistent/ownership guards above.

**Egress streams; the document is never encoded in memory.** `_read_layer_b`
copies the event log to a private snapshot under the crew home, validating each
record as it copies, and the bundle carries it as `LayerBEvents` rather than as
text. `write_bundle_json` then writes the wire document a message at a time and
streams the log out of the snapshot, byte-for-byte what
`json.dumps(bundle, separators=(",", ":"))` produces, so every importer reads it
unchanged. The file export writes the gzip to a temp file (`_stage_export`) and sends it
from there (`_StagedExport`, a `StreamResponse` that owns the file's handle and closes it
before removing the file once the send ends), so neither the document nor its compressed form is resident.
A commit that never hands the file to a response removes it itself. Both removals are
shielded (`_shielded_release`), since a cancelled handler would otherwise withdraw a
removal still queued for a worker. Unlike `FileResponse`, the send ignores Range and
conditional requests (always a full 200) and carries no `ETag` or `Last-Modified`: the file is single-use and
deleted after the send. The tunnel send (`send_session_bundle(..., serialise=...)`)
uploads a plain-JSON temp file, re-serialised per attempt. `release_bundle_files`
removes the snapshot on every exit, including a discarded snapshot retry. The
send's timeout bounds each connect and read, not the whole request, and its read
budget outlasts the importer's memory wait. The peer's reply is read under
`SESSION_TRANSFER_REPLY_MAX_BYTES` (256 KiB) before it is decoded, since with no
total timeout nothing else bounds it; a longer or non-JSON reply reads as `{}`. The upload itself carries a
no-progress deadline instead (`_upload_chunks`): each chunk aiohttp pulls moves it
`DEFAULT_SESSION_TRANSFER_TIMEOUT_SECS` ahead, so a peer that stops reading ends
the transfer, and it is cleared once the body is sent.

**An older peer still refuses on size, and the send falls back.** A receiver on
an earlier release enforces the ceilings this side dropped and answers
`transfer_layer_b_too_large` or `transfer_bundle_too_large`, so
`send_session_bundle` resends once without Layer B and the peer answers `prefix`
("Sent (transcript only)"). A bundle with no Layer B to drop is refused as it was.

Three properties worth stating because they are easy to lose:

- **Layer B leaves in an export only on an explicit operator opt-in, and is
  withheld by default.** An export CAN carry §14.1a's byte-exact, unredacted
  Layer B so an installed file RESUMES through `session/load` rather than
  replaying a lossy prefix. Byte-exact is forced, not chosen: the thinking-block
  signatures inside Layer B are validated on replay (§14.1a), so redacting and
  transplanting cannot both hold and there is no redacted variant. Because an
  export can be shared with another person, unredacted context must not ride
  along unasked: `rfc-s3-backup.md` O1 assigns that risk to the operator, not the
  exporter, and its minimum bar for a sensitive payload in a bundle is
  conjunctive (`rfc-s3-backup.md`, Security considerations) -- a config key OFF by default AND an
  explicit per-invocation flag. So Layer B travels only when the caller is
  the dashboard operator AND `dashboard.export_include_layer_b` is enabled
  (standing permission, default `false`) AND the request carries
  `?include_layer_b=true` (this export asked).
  A default-on would ship the implementer's decision to everyone who never chose,
  the opposite of what O1 assigns, so the default withholds: the export sets
  `layer_b_skipped`, the loss is stated rather than inferred from an absent key,
  and the importer marks the arriving tab "transcript only". Layer B is also
  withheld with the same flag for a mid-turn snapshot (its context would lag the
  visible transcript); a session that never opened a kiro-cli context sets neither
  key (it had nothing to carry). When both conditions hold and Layer B is carried,
  `layer_b_skipped` is absent and the tab is not marked.
- **The filename is an egress surface, not decoration.** A name is displayed by
  whatever holds the file — a share, a bucket listing, a chat attachment — so the
  slug is built from the bundle's **already-redacted** title and never from
  `slot.title`.
- **An incognito or temporary session cannot be exported.** Those transcripts
  are kept for the user's own History and nothing is produced FROM them (no
  lesson, no summary, no snapshot); a bundle written into a file is such a
  product, so it is refused rather than best-effort served. After bundle assembly
  and compression, the handler revalidates the chained live metadata lines under
  `ConversationLog.publication_hold` while constructing the synchronous response.
  The hold covers the response commit without crossing an await; the subsequent
  socket write is the accepted residual transmit window. The `allowed` audit
  record is written only once that commit has taken the response, so a line
  tightened during the build leaves exactly one record -- the `denied` (or the
  `failure` on lock contention) -- and never an `allowed` naming bytes that were
  not transmitted.
- **No conversation changes, and nothing installs.** An export creates, moves and
  deletes nothing, so a repeat costs the source nothing and the action needs no
  confirm step. It is not a pure read of the disk, though: like `send-session` it
  FLUSHES a dirty slot first, because slicing a stale transcript would ship a
  superseded turn — so an export can persist pending session state and fails
  rather than exporting when that write fails. Reading such a file back is
  `ImportSessionItem` beside this row, which posts the file's bytes unchanged to
  `/api/chat/slots/import` — see §14.5a for what that route accepts.

### 14.7a The Markdown rendering (`?format=md`)

The same endpoint, the same assembled bundle, written as a document for a person
instead of for the importer. Code:
`src/kiro_crew/dashboard/session_markdown.py`; `?format=md` answers
`<title-slug>-<stamp>.kcsession.md` as `text/markdown; charset=utf-8`.
Both formats are mounted as sibling rows of `ExportSessionItem`, the JSON one
first, each naming what its file is for rather than sharing a label split by a
format suffix — the Install row directly below reads one of the two back, and a
row that only names its file type leaves the reader to work out which.

**Why a query parameter and not a second route.** Every guard on the JSON path
has to hold identically — the app-scope ownership checks, the
incognito/temporary refusal, the transcript locking, the empty-transcript
refusal, the publication hold, the SEL audit. A second route is a second place
for one of them to be forgotten. The handler normalises surrounding whitespace
and ASCII case before matching `md`; every other `format` value falls back to the
JSON bundle rather than erroring. The two formats share those route guards and
the bundle's egress redaction (the title and the `source` record's `workspace`
and `project` are credential- and exfiltration-redacted and local-path-scrubbed;
assistant bodies and `injected` (§14.3) turn bodies are credential- and
exfiltration-redacted only, so a local path written there stays, the login in it
included; user turns are left verbatim), but not an identical payload privacy
shape: Markdown excludes Layer B, while JSON may carry unredacted Layer B after
§14.7's explicit twofold opt-in. The audit entry records which format was served.

**It never carries Layer B, whatever the operator opted into.** The format gate
sits AHEAD of §14.7's twofold opt-in, so `?format=md&include_layer_b=true`
resolves `include_layer_b=False` and the context window is never even read.
Markdown installs nowhere, so byte-exact unredacted context has no job in it —
and a document whose purpose is being pasted into a review, a ticket or a chat
is the last place it may appear.

**Message content is written verbatim.** Transcript content already IS Markdown —
that is what the dashboard renders — so escaping it would destroy the fenced code
blocks, tables and lists this format exists to preserve. Assistant content is
already egress-redacted, because it is the same bundle text §14.7 ships; user
turns are written verbatim, as in the JSON bundle, because redacting what the
person typed would corrupt their own words. The one structural consequence is
handled: a message ending inside an unterminated code
fence, or inside an HTML block that runs to its own terminator past any blank line
(`<pre`, `<script`, `<style`, `<textarea`, `<!--`, a `<?` processing instruction, a
`<!` declaration, `<![CDATA[`: CommonMark §4.6, conditions 1-5), would otherwise
render as code or hide every later turn — silent loss at read time — so the
renderer closes it at the message boundary. Detection matters in BOTH directions,
because a manufactured closer is itself content and a bare fence line is a valid
opener: closing a construct that was never open swallows the rest of the document
just as surely. So the renderer never guesses what is open: it parses each message
with a CommonMark reference implementation (`markdown-it-py`, a runtime dependency
for this reason) exactly as it will land in the file, followed by the separator and
a stand-in for the next heading, and adds a closer only when the parser reports
that heading swallowed — the closer the swallowing block itself names. Every closer
is re-verified by the same parse before it is accepted. A fence inside a list item
or block quote therefore draws no closer, and needs none: the `---` separator
before the next heading ends the container and the fence with it, and the parser
says so. A message the parse cannot settle is written as plain text inside a
backtick fence longer than any backtick run it holds, verified by the same parse
as a closer: that one message reads as its source instead of rendered, and no
other turn is touched. Only a message even that cannot settle fails the export
with the ordinary audited `export_failed` rather than shipping a guess. A message
longer than 262,144 characters (`_MAX_PARSE_CHARS`) is not parsed at all, because a
parse builds more than ten times its size in line tables and tokens. It is written
as plain text in the same kind of fence straight away, and that fence needs no parse
to be trusted. The role heading before it is a top-level heading, a backtick fence
opened there ends only on a line of at least its own length of backticks, and the
message holds no run that long. The guard
stops where the parser does: raw HTML that CommonMark treats as ended (an element
on a line of its
own, an unfinished tag, a comment that a list item or quote ended without its
`-->`) is a downstream HTML renderer's contract, and this export names no
renderer. The title is collapsed
to one line for the same reason: a heading is one line, so a newline in a
user-renamed title would otherwise put a second, unescaped block beneath it. The
metadata lines (the title, each role heading's label and timestamp, the provenance
cells) are data, not Markdown: each is html-escaped and its inline openers (`\`,
`` ` ``, `*`, `_`, `[`, `]`) are backslash-escaped (`_escape_inline`), so a title
reading `![t](https://host/t.png)` renders as that text, never an image fetched when
the file is viewed. The provenance table also escapes `|`, since an unescaped one
shifts every later column.

**Streamed, never assembled.** `write_markdown_file` writes a message at a time
into a temp file in the same `data_home()/tmp/session-export` staging directory
the gzip path uses, and the response streams from that file — so a long session's
rendered text is never resident, and both formats are reclaimed by one sweep.

**What it does not carry.** Tool calls are not in the bundle: `messages` holds
only `session_transfer._VISIBLE_ROLES` (`user`, `assistant`), and the transcript's
`tool` rows are filtered out before the bundle exists. Rendering them means
widening the egress boundary with its own redaction pass over tool inputs, which
is its own change. A `user` message marked `injected` (§14.3) is headed by its
sender (`## Cron`, `## App`, `## Workflow`, else `## Injected`) rather than
`## User`.

### 14.8 The `source` provenance record — recorded, never applied

An export carries an optional `source` object so a reader can answer "what was
this session running under?". Present on the file hop; the tunnel's bundle does
**not** carry it, because a send is an existing working flow and there is no
reason for this to change what it puts on the wire.

| Field | Meaning |
|---|---|
| `model` | the model the source session was pinned to |
| `reasoning_effort` | the source's effort setting |
| `approval_policy` | `""` interactive, `"auto"` auto-approve every tool |
| `workspace`, `project` | named as text only; both are local scopes §14.3 drops. Credential- and exfiltration-redacted like the title, being the only free text in the record |
| `exported_at` | ISO instant the file was written |
| `producer` | the exporting gateway's version, for diagnosis only |

`origin` and `agent` are NOT repeated here — both already sit at the top level
of the bundle, where the importer reads them.

**The reader is a person, not a caller.** An export is a user-facing artifact
whose whole point is being inspectable (§14.7), and somebody deciding whether to
install a session needs to know what model produced it, at what effort, and above
all whether the transcript was produced under auto-approval. Every field earns
its place against THAT reader. A field only a future caller would want does not
go in, which is why `mode` and `autocompact_pct` are absent: both are re-derived
per turn, so they are pointless to apply and there is nothing for a human to do
with them either.

**Every field is display and diagnosis only. None of it is applied.**
`approval_policy` is why that has to be stated rather than left to taste:
`"auto"` means auto-approve every tool, so a bundle that carried it as an
*applied* setting would let a session arrive on another machine pre-authorised to
run tools without prompting — a privilege escalation across a trust boundary, and
the same class of defect `subagent._validate_agent` refuses when it declines to
default an unknown agent name. An imported session always lands interactive.

**No field is ever required.** A reader asks whether a key is present and
well-formed, never whether a version implies it must be there. That is the real
compatibility mechanism, because a version number only coordinates a linear
history: two forks can each add their own fields and each stamp the same number,
and a reader that trusted the number would then look for fields its own branch
associates with it. So `producer` records which code wrote a file for diagnosis
and is **never read as a gate**.

`approval_policy` has one wrinkle the others do not. It has no durable copy
anywhere — the live session object is its only home — so a conversation whose
session is gone (evicted, or not re-opened since a gateway restart) has no policy
to report. Absence therefore means "not known" while `""` means "interactive",
and the two are kept distinguishable on purpose: collapsing them would make the
field's only interesting reading, that a transcript was produced under
auto-approval, indistinguishable from a gateway with nothing to say.

## 15. Federated session search (search every connected instance at once)

`GET /api/instances/search-sessions` answers one query with sessions from the
local gateway **and** every instance whose tunnel is currently `CONNECTED`. The
dashboard's two search surfaces switch to it automatically whenever at least one
warm connection exists (the ⌘K palette's Sessions tab and the sidebar's Older
Sessions search); with no warm instance they keep calling the plain local
`/api/sessions/search`, so a peerless install never pays the detour.

### 15.1 It is the hub-initiated pull §14.6 anticipated

The search reuses the transfer's transport shape exactly: the hub GETs a peer's
own `/api/sessions/search` **over the already-open forward** — no SSH spawn, no
new port, no reverse reachability. `SshTunnelManager.search_sessions_remote`
follows `send_session_bundle`'s credential rules to the letter: **the token
never leaves the manager** (§6's invariant holds — `connect`, `refresh-token` and
`embed-token` remain the only routes whose response carries one), it travels as the
port-scoped cookie so it cannot land in the peer's access log, and a `401/403`
gets exactly one transparent re-mint retry, because a retained credential can go
stale while the tunnel stays `CONNECTED`.

"Follows the same rules" is **enforced rather than asserted**: all four
peer-request methods — `send_session_bundle`, `search_sessions_remote`,
`peer_capability` and `proxy_request` — resolve their target and credential through one shared private
pair, `_peer_target` (connected-only, loopback target, port-scoped cookie name)
and `_peer_cookie_header` (credential re-read per attempt, sent as a cookie,
never logged). A new caller inherits the invariant instead of copying it.
Every peer carrier also refuses when the resolved forward's `(port, generation)`
moved before the credential is spent (`_require_peer_forward`): a teardown in the
await window frees the port, and the next connect may take that exact port for
another crew.
What is deliberately *not* shared is each method's error contract: the
`proxy_`/`transfer_`/`search_`/`capability_` code families belong to separate route
contracts, so the helper reports a neutral reason and each caller names its own
code as a literal — a drift test asserts the first three stay distinct.

One 403 is not a credential failure: the crew's CSRF barrier refusing a write's
`Origin` (its whole body is `CSRF check failed: request origin not allowed.`).
A fresh credential cannot change that answer, so `proxy_request` and
`send_session_bundle`, which write to any connected crew, spend no re-mint on it
and report it as `proxy_origin_refused` / `transfer_origin_refused`, which says
the crew's origin check refused the request and points at the crew's gateway
log. The read-only carriers only send `GET`, which that barrier never checks,
and the chained mint (`_mint_through_parent`) writes only to a top-level parent,
which always gets its own loopback `Origin`.

Each peer request runs under `DEFAULT_SEARCH_PROXY_TIMEOUT_SECS` (6s) — sized
between the token probe (2s, a bare ping, which would produce false
"unreachable" verdicts on a loaded peer doing real scan work) and the transfer
budget (30s, which would let one dead tunnel stall a keystroke-driven search).
Peers are fanned out concurrently, so the slowest peer bounds the whole reply.

### 15.2 Merging without a cross-instance score

The aggregator **rank-interleaves**: position *k* of the reply cycles through
each source's *k*-th best hit, local source first. Raw scores are never compared
across gateways — each instance may run a different ranking version (a newer hub
searching an older peer, or vice versa), so a numeric merge would silently
prefer whichever version inflates its scores. Interleaving needs no score wire
format, keeps every source represented in the top rows, and preserves each
source's own internal order.

An unreachable or refusing peer never fails the request: it is reported in the
reply's `unreachable` array as `{id, name, code}` so a caller can tell what was
NOT searched instead of having the result set silently narrowed. The shipped
dashboard surfaces log the report (a visible "N instances unreachable" affordance
is a follow-up); only CONNECTED peers are fanned out, so a miss here is a rare
mid-search transient rather than the steady state for a down instance.
Machine-readable codes distinguish a stale credential (`search_unauthorized`)
from a dead tunnel (`search_unreachable`), a peer error (`search_peer_refused`),
and a garbled reply (`search_malformed_reply`); the same codes are recorded in
the SEL audit event for the request, so an operator can audit which peer failed
and why without reproducing the search.

### 15.3 Peer replies are untrusted input

A peer's rows are re-shaped through a strict allowlist before they reach the
browser: only known fields are copied, strings are type-checked, and `title` /
`snippet` are re-run through the local credential + exfiltration redaction — the
peer claims to have redacted, but this hub does not take its word for it. Rows
from a peer additionally carry `instance_id` + `instance_name`; local rows carry
neither, so the reply shape for a hub with no peers degrades to exactly the
local search's own. A local row a live slot owns gets `open: true`, the same
mark the plain search sets; `open` is not on the peer allowlist, so a remote row
never carries it, even from a peer that set it.

The endpoint runs behind the same `_guard()` as every §6 route (owner-only,
never Slack, `instances.enabled`, SEL-audited as `instances_search_sessions`)
and mirrors the local search's input contract (`q` sanitized, capped at 256
chars, min `SEARCH_MIN_CHARS`; `limit` default 50, max 200). The local rows are
also redacted here: the aggregator calls `conversation_log.search_sessions`
directly rather than going through the `/api/sessions/search` handler where the
local redaction normally lives.

### 15.4 What the UI does with a remote row

A remote row's transcript lives on the other gateway, so the local dashboard can
neither resume nor delete it:

- **Activation switches panes.** Both surfaces route through
  `useSelectInstance` (the single owner of switch-to-a-pane semantics, §3), so
  clicking a remote row activates that instance's embedded pane —
  reconnecting it first if needed. With the "Chat on a crew" preview on, the
  sidebar's peer rows open the crew window instead. The iframe protocol's
  open-session message, `mc-open-slot`, is used by the crew deep link (§7);
  these rows do not send it yet.
- **The local delete action is hidden** on remote rows. `deleteHistorySession`
  targets the LOCAL session file; with colliding keys across gateways it would
  delete a same-keyed, unrelated local conversation.
- **⌘Enter (open in local split grid) is inert** for remote rows in the
  palette — bound to an explicit no-op, because an absent handler makes the
  palette's Enter dispatch fall back to plain activation and the chord would
  silently switch panes.
- Remote rows are badged with the instance's **raw name** (never translated —
  it is the user's own label, which also keeps the change i18n-neutral), and
  result ids are namespaced by instance so two gateways' same-keyed sessions
  cannot collide in the palette's keyed list. Snippet-highlight offsets are
  shifted by the prefix length so remote rows highlight the same match a local
  row would.
- Any federated-endpoint failure in the UI — including the `403` when the
  instances feature is off — falls back to the plain local search, which is
  always the floor.

---

## 16. The Fargate connection method (`connection_method = "fargate"`)

A `fargate` instance is reached over the same `aws ssm start-session` port-forward
the `ssm` method uses (§13), aimed at an ECS task target instead of an EC2
or managed-instance id. The task is a crew container whose only listener is its
chat API on port 8080; there is no dashboard behind the forward and no `kirocrew`
process on the task, so everything the `ssm` method does after the forward is up
(mint a token, refresh it, probe it, restart the remote gateway) has nothing to
act on and is refused rather than attempted. The connection IS the forward, and
the status reports the local URL of the chat API in place of a token.

| Method | Tunnel command | Client prerequisites | Mint path |
|--------|----------------|----------------------|-----------|
| `fargate` | `aws ssm start-session --document-name AWS-StartPortForwardingSession --target <ssm_target> --parameters portNumber=RP,localPortNumber=LP` (same child as `ssm`) | AWS CLI + `session-manager-plugin`; `ssm:StartSession`; `ecs:DescribeTasks` for the diagnosis ladder | none |

Registry fields are the SSM-transport set: `ssm_target` (an ECS task target,
`ecs:<cluster>_<task-id>_<runtime-id>`), plus optional `aws_profile` and
`aws_region`. `ssm_run_as` is neither validated by the `fargate` arm nor read by
its transport, since nothing is executed on the task. `remote_port` is the port
the forward reaches on the task, the container's chat API port (`FRONT_PORT`,
8080, in `src/kiro_crew/cloud/fargate/taskdef.py`); the registry's default is the
stock dashboard port, so a `fargate` record sets it.

`registry.CONNECTION_METHODS` is `("ssh", "ssm", "fargate")` and
`registry.SSM_TRANSPORT_METHODS` is `{"ssm", "fargate"}`: the two methods whose
forwarder is `aws ssm start-session` and which share the `ssm_target` /
`aws_profile` / `aws_region` coordinates.

**Headless crews on other methods.** "No dashboard" is a property of the CREW,
not of the `fargate` method. `registry.HEADLESS_CREW_PROVISIONERS` is
`{"aws_fargate", "microvm"}`, and `registry.is_headless_provisioner(provisioner_id)`
is the one judge of it. A MicroVM crew (`provisioner_id = "microvm"`, see
[cloud.md](cloud.md)) is reached over the plain `ssm` method, aimed at the
guest's `mi-` managed-node id, yet it runs the same headless front as a Fargate
task. So every rule below that this section states for `fargate` is keyed on
`method == "fargate" or is_headless_provisioner(...)` in the code, and holds for
a headless crew on any method: `_TransportParams.headless` carries the answer to
the sites that have no instance row in scope; `_mint_for`, `connect()`'s mint
step and `restart_remote` refuse or skip; `turn_url()` is set, so the health
probe aims at `FARGATE_HEALTH_PATH` (`/health`) and the pane reads the turn URL
from the status. One difference: the MicroVM front runs the strict posture,
which requires the per-crew secret on `/health` too, so a probe that sends no
secret is answered `403` (alive, because any status line counts) and the front
records a `control` deny for it.

### 16.1 Registry (`src/kiro_crew/instances/registry.py`)

`Instance.validate()` has one arm per method. The `fargate` arm requires
`split_ecs_target(ssm_target)` to return parts, the same splitter the connect
path reads the target with, so a stored `fargate` record is one that lane can
open; an EC2 id under `fargate` is refused. The `ssm` arm refuses the mirror
image: `ssm_target_matches()` is the shared SSM-transport charset and admits the
ECS shape, so before that check the `ssm` arm asks `split_ecs_target()` and
raises `InvalidInstanceError` (naming the `fargate` method) when the target is
an ECS task. Without that refusal an ECS target could be stored under `ssm`, and
its connect would forward and then fail at the mint; a record that was stored
before the refusal existed is caught by the connect-time mirror in 16.2.

`validate()` runs from `add()` and `update()` (and from the edit handler's
pre-check on the proposed record), never from the loader, so a record already on
disk is not dropped on load; it is refused the next time it is written, and an
`ssm` record carrying an ECS target is also refused at connect (16.2). A record
migrates from `ssm` to `fargate` in one `update()` call that changes both
`connection_method` and `ssm_target`, because `update()` applies every change and
then validates the whole record.

### 16.2 Tunnel manager (`src/kiro_crew/instances/ssh_tunnel_manager.py`)

`_resolve_transport` validates the target with `validate_ssm_target` and then
requires `split_ecs_target` to succeed, so an EC2 id on a `fargate` record is
refused before any command line is built. The `ssm` arm asks the same splitter
and refuses when it succeeds, raising `SsmValidationError` naming the `fargate`
method: this is the connect-time mirror of the registry's write-side refusal
(16.1), for records written before that refusal existed, which would otherwise
forward to a task with no SSM agent and fail at the mint with a generic error.
`connect()` reports it as an error status, spawns no forwarder and mints
nothing. `_TransportParams.forwards_over_ssm`
is true for both `ssm` and `fargate`, and `tunnel_kwargs()` hands the child the
`ssm` transport: the forwarder argv is identical to the `ssm` method's, and what
differs lives on the manager, not in the child.

- **No mint, anywhere.** `_mint_for` is the chokepoint every mint path funnels
  through (connect, self-heal, proactive and on-demand refresh) and it raises
  `TokenMintError` for `fargate` before dispatching anything. `connect()` skips
  the mint step for `fargate`, so no token is stored and no refresh is scheduled;
  `get_token()` answers `""` and `token_ttl_remaining()` answers `None`.
- **`TunnelStatus.turn_url`.** Set at connect to
  `http://127.0.0.1:<local_port>` + `FARGATE_TURN_PATH`
  (`/v1/chat/completions`, from `src/kiro_crew/cloud/connect.py`) and included in
  `to_dict()` only when non-empty; it is empty for the dashboard-bearing methods.
- **`restart_remote` refuses.** Nothing runs `kirocrew` on the task, so the call
  returns `{"ok": False, ...}` before any command is built and tells the user to
  stop and relaunch the task instead.
- **Health probe runs, aimed at the container's own liveness path.** The
  `fargate` child is an ordinary `_SshTunnel`, so the end-to-end health probe
  (§3) runs for it too. The container front process serves only its chat API
  (`FARGATE_HEALTH_PATH` = `/health`, and `/v1/chat/completions`) and authorises
  before routing every other path, emitting a `control` access-denied audit
  record for anything else. The probe therefore aims at `/health` (selected by
  the non-empty `turn_url`) rather than the gateway's `/api/health`, so a
  healthy `fargate` tunnel is neither torn down nor spamming its own audit log.
  Any completed HTTP response counts as alive; only a stalled forward (no
  response before the timeout) fails the probe.
- **`diagnose` routes to `diagnose_instance_fargate`.**

### 16.3 Diagnosis ladder (`src/kiro_crew/instances/diagnostics.py`)

`diagnose_instance_fargate(ssm_target, local_port, aws_profile, aws_region)`
validates the coordinates and splits the target (an invalid value answers
`unknown`), then runs read-only probes in this order and stops at the first
broken link:

1. `task_exec_ready`: the `describe-tasks` exec-readiness preflight on the task.
   Not ready answers `ssm_unreachable` with the preflight's own reason. An `aws`
   CLI that cannot be started (any `OSError` other than a missing binary, which
   the preflight already reports) answers `ssm_unreachable` with that reason, not
   an error out of the ladder. A `SandboxUnavailableError` (the hub's own sandbox
   refused to start `aws`) answers `unknown` with the error's message, as in the
   SSM ladder.
2. If no local port is recorded, `not_connected`.
3. `local_forward`: a TCP connect to `127.0.0.1:<local_port>`. Refused answers
   `tunnel_down`.
4. Otherwise `ok`.

There is no remote-dashboard rung: the task serves a chat API and runs no
`kirocrew`, so nothing could be sent over SSM to ask it.

### 16.4 Control plane (`src/kiro_crew/dashboard/handlers_instances.py`)

`POST /api/instances/{id}/connect` on a connected `fargate` instance answers
`200` with the status body carrying `turn_url` and **no `token`**. The handler
branches on `turn_url` being present: the token probe and the re-mint that the
other methods run on an idempotent connect are skipped, because there is no token
to validate and a re-mint would be refused by the manager.

### 16.5 Frontend

`website/src/utils/remoteCrew.ts` exports two predicates that mirror the
registry's sets: `usesSsmTransport()` (true for `ssm` and `fargate`; the card
addresses the crew by `ssm_target` + AWS profile/region) and `hasDashboardPane()`
(false only for `fargate`). `hasDashboardPane()` gates the switcher
(`InstanceTabBar`), startup auto-connect (`useAutoConnectInstances`) and
federated session polling (`useInstanceSessions`), so a `fargate` crew gets no
tab, no pane, no auto-connect and no rows in the session palette.

In `website/src/pages/settings/RemoteCrewPanelCrewRow.tsx` a connected `fargate` row
renders the status's `turn_url` in a copyable field (`TurnUrlField`) and shows no
Open control: the URL answers JSON, so a control that promised a dashboard would
be the defect the field replaces.

### 16.6 Seam

`FargateLaunchEngine.register()` (`src/kiro_crew/cloud/fargate_engine.py`) adds a
launched task to this registry, so a `fargate` record is normally created by the
launch rather than by hand; Settings, the API and the CLI remain the way to add one
for a task launched some other way, or to repair a launch whose registration did
not complete.

The launcher holds a task ARN, which this registry does not address, so `register`
resolves a target before it writes one: it polls `ecs:DescribeTasks` for the crew
container's `runtimeId` (`REGISTER_TARGET_POLL_SECONDS`, up to
`REGISTER_TARGET_TIMEOUT_SECONDS` of ELAPSED time on a monotonic clock, with the
last sleep cut to the remaining budget so the ceiling is the documented number and
not that number plus one round trip per poll, returning on the first read that
carries one), composes `ecs:<cluster>_<task-id>_<runtime-id>` from the task's own
coordinates, and reads it back through `split_ecs_target` before handing it to
`connect.register_instance(connection_method="fargate", remote_port=FRONT_PORT,
provisioner_id="aws_fargate")`. The port is passed explicitly because
`register_instance` defaults to the stock dashboard port, which nothing in the task
listens on (§16's field notes). The provisioner id is passed explicitly for a
different reason: it is persisted source metadata, not a dispatch key. The engine
driving a launch is resolved from the launch job's own provisioner id and never from
a registry record, so this stamp selects nothing; what reads it is the dashboard's
crew list, which captions a row by it and picks the lifecycle guidance and Remove
warning it shows. A Fargate task left with the EC2 default is therefore presented as
an EC2 instance and its owner pointed at the wrong console.

An absence is not a death until the task has been seen. `RunTask` and
`ecs:DescribeTasks` are eventually consistent, so a task accepted moments ago is
legitimately missing from the first read; the poll waits through an absence that
precedes any sighting and treats only a DISAPPEARANCE -- an absence after a sighting
-- as terminal. Calling the first case gone would fail the launch of a task that
goes on to start and bill, and because the failed step is CONNECT rather than
PROVISION the provision rollback does not run, so nothing would stop it.

`FargateLaunchEngine.teardown()` removes each stopped task's record, after ECS
accepts the stop. `register` is this lane's last launch step, so a cancel observed
just after it unwinds through teardown with the row already present, and a stopped
task that keeps its row leaves a crew list entry whose target resolves to nothing.
The removal is `connect.unregister_ecs_task(cluster, task_id)`, which finds the row
by reading each ECS target back through `split_ecs_target` and comparing cluster and
task id: a teardown holds the task ARN and never the runtime id, so it cannot match a
whole target, and a `ecs:<cluster>_<task-id>_` prefix test would let cluster `crews`
remove a row belonging to cluster `crews_eu`. This is the Fargate counterpart of the
EC2 lane's `cloud destroy` unregistration, which matches on the whole `ssm_target`
because for that lane the target IS the instance id.

A target is composed only from a task that is actually serving, and every state
after `RUNNING` is refused before that point. ECS runs a task through
`PROVISIONING`, `PENDING`, `ACTIVATING`, `RUNNING`, `DEACTIVATING`, `STOPPING`,
`DEPROVISIONING`, `STOPPED`; the three after `RUNNING` are billable while nothing is
listening, because the ENI is being torn down, and the container keeps its
`runtimeId` through all of them. So neither the presence of a runtime id nor
`TaskSighting.is_running` can decide this: that property answers a BILLING question
and admits every state but `STOPPED`, which is right for the teardown warning it
serves and wrong here. `TaskSighting.is_serving` answers the reachability one, and
`is_past_running` separates "not serving yet" from "never serving again" so a
`PENDING` task is polled while a `STOPPING` one is refused. `desiredStatus` counts
too: a task ECS has been told to stop is on that path even while `lastStatus` still
says `RUNNING`.

Idempotency is `register_instance`'s own: it matches an existing record by
`ssm_target`, so registering the same task twice updates that record in place and
preserves its id, allocated local port, TTL and `was_connected`.

Which failures are fatal follows the task, not the lane. A task that is gone or past
running -- any of the four states from `DEACTIVATING` on, or one ECS no longer lists
-- raises `RuntimeError` and fails the launch: there is no running crew behind it to
add by hand and none to tear down, so reporting the launch as done would leave the job
green for something unreachable. Every other failure raises
`launch_job.RegistrationUnavailable`, which the launcher records on the connect step
while still reporting the task as launched -- a denied `ecs:DescribeTasks`, a
container still starting at the budget, coordinates that form no target, and a
registry write that declined. The task may be running and billing in those, so the
remedy is to add it here by hand or tear it down, and a launch reported as failed
would describe the one thing that did work as the thing that broke. A failed read
counts as may-be-running, so a missing permission never reports a live crew as dead.

That non-fatal path writes the failed connect step and the terminal status in ONE
save. A failed connect step beside a non-terminal status is the combination
`reap_orphans` reads as an interrupted launch, and it rewrites the status to `FAILED`
-- so persisting the step on its own would leave a window where a restart turns the
intended `DONE` into a red card over a running crew, which is the outcome this whole
path exists to avoid.

---

## 17. Chaining (a crew reached through another crew)

Real setups are multi-hop. The machine showing the dashboard (A) connects a dev
machine (B), and B -- not A -- is the one that can reach a third box (C): a freshly
provisioned desktop, a host whose key lives on B. Connecting from A fails when only B
holds C's key, so B connects to C and A shows C.

Chaining reverses a stated property of Remote Crew -- "a connected
instance cannot connect onward to another instance" -- because B, not A, is the
one that can reach C.

Remote Crew is present inside an embedded pane, and the depth, cycle and width rules
are enforced on the gateway (§17.4), not by hiding a tab in the frontend.

**C is not nested inside B's pane. C becomes a top-level tab of A.** B does the
connecting; A does the showing. Every crew and further crew sits in one tab bar,
drawn as a tree in the switcher. Because no pane is nested, C's pane is one iframe
deep exactly like every other pane, so the two gaps a nested design would hit -- a
CSP `frame-ancestors` chain, and a level-2 tunnel port the top browser cannot reach
-- do not arise.

### 17.1 The record

A chained `Instance` carries three fields, which travel together:

| Field | Meaning |
|---|---|
| `via_instance_id` | The crew in THIS registry whose hop this record rides. |
| `via_remote_port` | The loopback port ON THAT CREW where its own forward to this one listens. |
| `via_remote_id` | The parent's own id for this crew, which addresses the parent's embed-token mint (§17.4). Required on a chained record. |

All three empty is a top-level crew -- the loader defaults them, so an
`instances.json` with none of them reads as top-level. A partial set is refused
rather than half-applied: every consumer would read it
as top-level while the record plainly means something else.

A chained record keeps its own `ssh_host` and `remote_port`. They describe the crew
on ITS machine and name the row in the switcher; they are never dialled from here,
because this gateway has no route to them. That is the whole reason the chain exists.

### 17.2 The forward

`_resolve_chained_transport` builds the forward from the PARENT's coordinates:
`ssh -L <local>:127.0.0.1:<via_remote_port> <parent host>`. That is a second
connection to the parent, targeting the port where the parent's own forward already
listens, so the browser reaches C at A's `localhost:<local>` like any other pane.
Nothing is executed on the parent, so the chained params carry no `remote_bin`.

The reclaim path builds the same argv: an orphaned forwarder is identified by its
EXACT argv, so a reclaim computed from the crew's own port could never match, and a
mismatch reads as "not our child" -- the leaked forwarder would keep the port forever.

Disconnecting a crew tears down every crew chained behind it first, deepest last.
Their forwards ride the hop being closed, so leaving them up would leave a pane that
looks connected and answers nothing. The children keep `was_connected`: the user
turned off the PARENT, so reconnecting it must be able to bring its crews back.
Removing a crew removes those rows too -- a row left behind describes a forward that
can never be opened again.

### 17.3 The token, and why it is not the generic proxy

A pane's token carries an `embed_parent_port` claim, and the crew's CSP admits only
that port as its pane's frame ancestor. A hub therefore needs a token for C minted
with the HUB's port -- and it has no key for C.

So it asks B. `POST /api/instances/{id}/embed-token` takes `embed_parent_port`
(and an optional `own_page` flag, below) and mints over the transport B already holds, returning the
token, B's own loopback port for that crew, the lifetime B issued the token under,
and B's own IDENTITY for the hop -- `hop_id` and `hop_gen`. It is owner-only like every other
route in this plane. B stores nothing: the token belongs to the hub's page, and
writing it over B's own credential would break B's own pane for the same crew.

The token and that port are ONE claim. B's mint is a multi-second round trip taken
without its manager lock, and `status()` hands out the tunnel's live status object,
which a teardown pops without zeroing the port on it -- while B's allocator gives
the port a teardown just freed to the next connect first, since it takes the first
free port above its base. So a crew disconnected mid-mint, and any crew connected
before the mint returns, would pair one crew's token with another crew's forward,
and the hub would forward to whatever now answers there. B reads the hop once
before the mint, confirms the tunnel generation, connected state and port are all
unmoved after it, and refuses (`instance_hop_changed`) rather than answering with a
pair it cannot vouch for. The generation is compared as well as membership because
a reconnect satisfies membership again.

**A page of the hub's own on another port.** The same route answers the hub's OWN
page when the browser reaches the hub through a port forward on another number (§4):
it names that page's port and sets `own_page`. That pane rides the hub's forward to
the crew and no hop further, the depth the hub's own pane already has, so for a crew
the hub reaches through B the depth refusal does not apply. The hub asks B by this
same route, with the page's port in the one field (`_mint_through_parent`'s
`embed_parent_port`), so B's own refusal still sees the hub as the asker. B's reply
then passes what a stored chained credential passes: the far end of the hub's forward
must answer as the gateway B named, the reply's hop and identity must match the ones
the forward was built against (`_credential_forward_moved`, which retires the forward
on a mismatch, as a B answering that the crew is not one it holds does, the same as
on the refresh), and the hub's own port is leased for the lifetime B issued. Without
`own_page` the refusal stands, because a gateway asking would ride one hop further
than its own registry counts. The flag gives the owner-only caller nothing it lacks:
`connect` returns the same crew's token, minted for the hub's own port.

This is a NARROW carrier (`_mint_through_parent`), deliberately not a widening of the
generic `/proxy/{path}` route in §6. That route's prefix allowlist refuses the peer's
`api/instances` plane precisely so one hub cannot chain through a peer into a third
machine's SSH control plane, and refuses the peer's token-minting routes so a minted
credential never returns in-band through a caller-chosen path. Both refusals stand
unchanged. What chaining adds is one endpoint whose target is derived here from the
child's id, never supplied by a caller.

The pane's postMessage to its host carries only the notification -- "crew X is up on
my port N" -- and never a token. That is what makes it safe for the notice to travel
through frame code at all: the hub mints its own over a credential it already holds.

#### The credential-and-hop pairing

A dashboard token is a bearer credential for ONE crew, and it reaches that crew only
over the forward it was minted against. Deliver it over a different forward and it
reaches whoever is behind that one instead. Minting is a multi-second round trip, so
the forward can move inside it, which gives one rule:

> A chained credential may only be stored or returned after proving that the hop the
> forward currently rides is the same hop it was minted for. Otherwise discard the
> mint.

It is enforced in ONE place rather than at each exit. `_credential_forward_moved`
answers why a credential must not be used, or nothing, and `_store_token` -- which
every credential store passes through -- calls it and discards. `minted_at_epoch` is
a required argument there, so a caller cannot store without saying which forward it
minted against, and a store site added later cannot forget the rule. The parent-side
mint is the one exit that RETURNS a credential instead of storing it, so it calls the
same function and refuses with `instance_hop_changed`.

BOTH sides of the pairing pass through that one place. The mint returns the parent's
whole answer -- credential, hop and lifetime together -- and publishes none of it; the
store writes the hop and the lifetime behind the generation fence, then compares. That
ordering is the point: the hop is the very value the comparison reads, so a mint that
published on its way out could put a superseded port where the check looks and leave it
comparing stale to stale.

Three readings, because the forward moves three ways. It is gone. Another forward took
its place -- membership reads true again after any reinstall, so the generation counter
is what tells one from the next. Or the crew holding the hop now serves this crew on a
different loopback port, which neither membership nor the generation can see, because
our own tunnel was never touched. Both values compared are already recorded:
`_chained_hop_port` holds what the mint reply named, and a chained tunnel's
`remote_port` IS the hop it dials.

This is why the self-heal mints before it rebuilds and stores AFTER: its mint is where
the parent names its current port, and until a rebuild has that forward on that port
there is no forward this credential may travel over. A heal whose rebuilds never land
stores nothing, and the credential already held stays -- a stale token yields a 403 the
client recovers from, where one delivered over another crew's forward is a disclosure
nothing downstream re-checks.

What this rule proves, and what it does not. It proves the forward rides the hop the
mint named AND that the hop is the same one this forward was built against, by the
parent's own identity for it -- the id it knows the crew by plus the generation of its
forward to it, both stated in the reply. That is why the comparison is on an identity
and not on the port number: the parent's allocator hands a just-freed port to the next
connect, so the same number names a different forward after ordinary churn, and a
comparison on numbers clears exactly the case it exists to refuse.

Both fields are REQUIRED, with the lifetime's strictness rather than the port's: an
unreadable port is dropped and the caller refuses to dial, while an unidentifiable hop
would let the dial succeed and weaken only the check guarding the credential. Requiring
them costs no compatibility, because the endpoint and the fields ship in the same
change -- a parent that answers this route at all has them, and a parent that predates
the feature has no route, which the `404` branch already names.

Identifying the hop is not enough on its own, because it only decides whether to
accept a NEW credential. The forward and token ALREADY in place are the ones riding a
hop that changed hands, and refusing a replacement leaves them exactly where they were.
Three things therefore act, and they are not redundant -- but they do not all do the
same KIND of work, and which does what is the point of the paragraphs below: two keep
the credential from reaching the wrong gateway, and the third retires a forward that
cannot work any more.

**Prevention: a lent hop is withheld from allocation.** When this gateway mints a
chained credential it records the hop it named and the moment that credential expires,
and `_reserved_ports` keeps that port out of `allocate` until then. So while a hub's
token is valid, the port it forwards to is never handed to another crew, and the moment
the disclosure needs does not arise. The deadline is the TTL this gateway itself issued,
so nothing is expected of the hub and no state crosses the boundary -- this is not a
lease. After the deadline the token is dead, so withholding the port any longer would
leak ports for no benefit.

That issued TTL is CAPPED at `LENT_HOP_TTL_CAP` (30m), taken as a minimum against the
crew's own row so a row configured shorter keeps its figure. The cap is on the credential
that LEAVES; this gateway's own pane is not lent to anyone and keeps the row's lifetime.
One number has to reach three places -- the lifetime the remote crew issues the token
for, the deadline the lease is recorded under, and the `ttl` the answer reports -- so it
is computed once and passed to each, rather than re-read from the row at each site. A
site disagreeing with the others would either free the port under a live credential or
have the hub schedule its re-mint after its token is already dead. The hub takes the
shorter of the reported figure and its own row, and re-derives its interval on every
cycle, so the cap moves the hub's schedule without any edit on its side. 30m rather than
less because the re-mint fires at `DEFAULT_TOKEN_REFRESH_FRACTION` of the lifetime,
leaving 20% of it -- 360s -- as the margin a mint has to finish inside, against a worst
case of `MINT_TIMEOUT_CEILING_SECS + 15` for a chained mint; a cap that ate that margin
would expire the token mid-mint and reload the hub's pane on every cycle.

That record lives at the DOCUMENT level of the registry file, keyed by port
(`_RegistryDoc.hop_leases`, written by `lend_hop`, read back by `live_hop_leases`), and
NOT on the row of the crew whose hop was lent. The placement is the whole of its reach,
because the two ways a reservation could be lost are exactly the two a document-level
record survives: removing the crew deletes its row, and restarting the process drops
anything held only in memory, while the credential the reservation protects stays live
through both. Removal is the case that decides it -- `remove` filters the instance list
and structurally cannot reach the lease table -- and row placement was tried and
rejected for exactly that reason rather than never considered.

The reservation is a PRECONDITION of handing the token over, not a note taken on the way
out, and three things make it one. It is written under the manager lock, in the same
critical section as the check that the hop is still ours -- validating outside the lock
and writing inside would leave a gap the width of the acquire, and that gap is the whole
hazard. The write propagates its error rather than going through the registry's
best-effort hint helper, whose documented behaviour is to swallow one: right for a hint
that only has to be usually-there, wrong for the record that keeps this port away from
another crew. And a reservation that cannot be written refuses the mint with `503`
`instance_hop_lease_failed`, because a credential this gateway cannot protect is one it
does not issue.

**The reservation is not ownership, so the port is also held by the OS.** Everything
above keeps a lent port out of THIS gateway's `allocate`, and that is a smaller
guarantee than it reads as: the port is still free at the OS level. Once the forward
serving the lent crew is torn down, any other local process may bind it -- including a
second gateway with its own registry, which cannot see this reservation at all -- and
the hub goes on dialling that port, so whatever bound it is handed a live bearer token.
Neither identity check helps, because both run on a MINT and an established pane does
not re-mint per request; the proactive re-mint is scheduled at ~80% of the token's
lifetime, so the exposure lasts as long as the credential does -- which is what bounds
it at the lent-TTL cap above rather than at the crew's 20h row. `HopPortGuard`
(`hop_port_guard.py`) closes it by binding the port itself for the reservation's life,
armed by the teardown that frees it and by `sync_hop_holds` at startup -- load-bearing
there, because the reservation is persisted and a listening socket is not, so a restart
would otherwise hold every lease and own nothing.

The socket LISTENS, and that is forced rather than chosen: a socket that is bound but
not listening does not refuse a second `SO_REUSEADDR` bind, which is what both OpenSSH's
forward listener and this module's own availability probe issue. The OPTION differs by
platform, because its meaning inverts: on Windows `SO_REUSEADDR` lets another process
steal an ACTIVE listener, and omitting it is not enough either, so the non-POSIX branch
sets `SO_EXCLUSIVEADDRUSE` instead -- the same branch, for the same reason, as
`browser_cli.view` and the dashboard's own listener. Setting `SO_REUSEADDR`
unconditionally holds nothing at all on Windows, which is a platform-specific no-op of
exactly the kind that is easy to miss.

So the handshake completes and a stale client does transmit -- "the credential is never
sent" is not reachable -- and what is reachable is that nothing reads it. The guard
accepts and closes at once with `SO_LINGER` 0, never reading a byte, so **a stale pane
sees its connection RESET immediately** rather than hanging on a queued connection or
reading an orderly empty reply it could mistake for success. The refusal is deliberately
blunt: answering something courteous like `410` would mean draining the request first,
and the request is what carries the credential. Each hold carries its own deadline and
expires itself, so it cannot outlive the credential and squat a port that is free again.

**Where the holds are taken, and why the placement is part of the mechanism.** Reading
the lease table is a file read plus a parse of every row, so it never runs on the event
loop -- the same rule `_reserved_ports` already follows, whose comment says a synchronous
version "would stall unrelated requests and heartbeats". At startup the whole re-take
runs in a thread behind the tracked task that also backgrounds the revive, so it is off
the gateway boot path, and it completes BEFORE the revive because a revive reconnects
instances that allocate ports. In teardown the read is taken AHEAD of the forward's stop
rather than after it: awaiting anything between the port's release and its bind would
stretch the one gap this mechanism cannot close from two adjacent statements to however
long the shared default executor takes to schedule, so only the bind -- one non-blocking
loopback syscall, one port rather than one per lease -- stays in line.

A hold that cannot be taken is REMEMBERED and retried, not logged and forgotten: a lease
whose bind failed once and is never retried is a live lease with no socket, which is the
exposure itself reached by a different route. The usual cause is one of this gateway's own
leaked forwarders still occupying the port after a hard kill, and the retry takes it the
moment that process goes.

**A port counts as in use only while a forward is actually LISTENING on it -- CONNECTED
state -- not while any tunnel object remembers the number.** An unexpected `ssh` exit
leaves its tunnel in `_tunnels` with `local_port` intact and the state ERROR, and past
`max_recovery_attempts` it stays there, so counting it as in use would skip the hold for a
port the OS has already freed while the credential naming it is still valid. This is
deliberately NARROWER than `_reserved_ports`, which counts every port any tunnel or row
remembers and is right to: the two run in opposite safety directions, since over-counting
costs the allocator only a port it declines to reuse, while over-counting here withholds a
hold. Under-counting here is the cheap error -- the bind loses to the live forward and the
port is recorded as owed and retried.

The exit path therefore takes the holds BEFORE its backoff, not after the rebuild: the
child is already gone, so waiting would leave the port unheld for the whole delay on every
flap and permanently once attempts run out. The recovery releases its own hold immediately
before the rebuild rebinds -- otherwise the hold blocks the self-heal -- and re-settles the
holds in a `finally`, which one call covers both outcomes because of the invariant above: a
rebuild that succeeded leaves the tunnel CONNECTED and its port in use, and one that failed
or gave up leaves the port free and therefore held.

Reclaiming such a forwarder is REFUSED while its port carries a live lease. The reclaim
exists to hand a crew its recorded port back, and a lent port is one `allocate`
deliberately routes around, so freeing it recovers nothing and converts a port safely
occupied by this gateway's own dead child into a free one a stranger can bind while a hub
still forwards a bearer token to it. The orphan is the ownership in that state, and a
stronger one than a held socket; it is reclaimed by the next connect once the lease
lapses, and lingering is already a tolerated outcome on that path.

Two windows stay open by construction and are not claimed closed. The forward must
release the port before the guard can bind it, which is the gap between two adjacent
statements. And a gateway EXIT releases every hold, because a socket cannot outlive the
process holding it, while the credential stays valid -- the remote crew issued it and
nothing on this side can invalidate it, there being no revoke primitive to call. A
holder that survived the process would have to be a separate deployable component, and
revoking would be a new cross-gateway contract, so neither is in this mechanism's reach.
What IS in its reach is the window's LENGTH: it runs to the lease deadline, which is one
capped lent TTL, and the next start re-takes every hold through `sync_hop_holds`.

**Why detection is still needed: an identity mismatch is not a port reuse.** Prevention
answers every route by which a lent port could be handed to a different crew, so the
case left over is the one where no port is reused at all: the parent still holds this
crew and simply serves it on a DIFFERENT port. No reservation ever applied to that new
port, and the old one is still withheld -- so prevention has nothing to withhold that
would help, and the forward here is left dialling a port the crew it was built for has
moved off. That is a gap in principle rather than in an unlucky deployment, which is
what makes comparing the identity load-bearing rather than a second opinion on a
question prevention already settled.

**Detection on the parent's own answer -- retirement, not a second guard.** With the
reservation at the document level a removed crew's port stays withheld, and the guard
holds it, so this path is not what keeps the credential away from another process --
prevention and that hold are. What it does is
retire a forward that cannot work again, because the crew it reaches is gone from the
parent. Recording that here is worth more than counting it as a third guard it is not.
A re-mint that fails because the parent ANSWERS that the crew is not connected there, or
not there at all, is terminal for the forward: retrying cannot recover a hop that is not
ours, and the forward still points at a port the parent is free to reassign once the
reservation lapses. The two codes are read from the reply's
`code`, never from its sentence, and raised as `HopRetiredError` so the caller acts on
which failure it saw rather than inferring "gone" from "failed". The code is read BEFORE
any status branch, because the status alone cannot separate the two 404s: a build with no
chaining route and a parent that no longer holds this crew both answer 404, and only the
second is a retired hop. That body is read under the same cap as the success reply -- an
error body from another gateway must not be the one unbounded read on the wire -- and a
reply past the cap is not parsed, so it stays an ordinary retryable failure. Every other mint
failure keeps the deliberate non-terminal retry: a timeout is a blip, and tearing a
working chain down over one would turn every hiccup into a disconnect the user has to
undo.

**Detection on a disagreeing identity.** Fires at a different moment -- the parent
still holds the crew and merely serves it somewhere else -- so the comparison above
runs and the credential is refused. The forward is retired with it, because that
forward is the one riding the moved hop. Prevention normally has that port withheld
already, so this branch is depth rather than the only guard -- one mechanism protecting
the credential would make a bug in it silent. Only this branch retires: a superseded
generation is rejected by the store's own fence before the comparison is reached, and a
port-only disagreement is also what the connect path produces while a forward is being
built, so retiring on either would tear down a healthy tunnel. A port-only
disagreement needs no retirement anyway, because the port the forward still dials is
one prevention is holding.

Retirement keeps the user's intent (`was_connected` stays set), so an ordinary
reconnect brings the crew back on a hop that is actually ours. Clearing it would
present a security teardown as the user having turned the crew off.

What none of this does is LEASE the hop: nothing asks the parent to hold a port until
the hub says it is finished, and no notification crosses the boundary in either
direction. The reservation expires on a clock the parent already owns.

**What a chained row's own coordinates are, and are not.** For a row carrying
`via_instance_id`, the dial target is the PARENT's host plus `via_remote_port`; the row's
own `ssh_host` and `remote_port` are records and are never dialled from here. That is
worth stating because those two fields arrive in the announcing pane's payload, which is
untrusted -- and an origin check cannot help, since the sender is the remote gateway the
owner deliberately connected to and therefore holds the correct origin. What makes a
forged value harmless is the branch, not a check on the value. In
`ssh_tunnel_manager_transport.py`: `_resolve_transport` returns `_resolve_chained_transport` as its
FIRST branch whenever `via_instance_id` is set, that resolver builds its
`_TransportParams` with `ssh_host=validate_ssh_host(parent.ssh_host)`, and the
`via_instance_id` field's own declaration states the rule. The branch that reads
`inst.ssh_host` is the unchained one, below the return; a chained row never reaches it.
Cited by symbol rather than by line, because a name survives the refactor that moves a
line -- and a stale citation is how an auditable claim quietly becomes an asserted one.

So a forged notice can put an arbitrary string on a row, and cannot make this gateway
connect anywhere new. What it can influence is `via_remote_port` -- a loopback port on
the PARENT, a machine the actor in this threat model already holds, and one whose own
gateway mints the token regardless. The depth cap, the width cap, the duplicate guard and
the cycle guard are all applied here against a registry the pane never sees, so the
bounded result is rows pointing back through the same parent, visible in the Remote Crew
list and removable with the cascade.

Because those fields are records rather than targets, the dashboard does not render them
where a verified target goes: a chained row shows its host marked as reported and omits
the crew's own gateway port, so an attacker-chosen string cannot borrow the authority of
a field the rest of the list uses for something this gateway actually dials.

### 17.4 The four guards

All four are decided SERVER-SIDE on the hub, because the request can originate
inside an embedded pane whose code the hub does not control. The frontend displays
the reason and enforces none of them. The pane's announce does skip two cases the
hub cannot see: a crew with no dashboard pane (`hasDashboardPane`) and a crew the
pane itself reaches over a hop (`via_instance_id` set), since the hub would persist
such a row before any refusal. A caller other than the pane can still create that
residual row.

**Depth cap.** `MAX_VIA_HOPS` is 2 -- A to B to C, three levels counting the hub --
and `api_instances_add` refuses a deeper chain before anything is written or dialled
(`chain_too_deep`). It also refuses a parent that is not configured here
(`chain_parent_unknown`) and one reached over SSM, whose forwarder takes no second
local forward from this gateway (`chain_parent_not_ssh`).

The cap is enforced from BOTH ends, and the second end is not redundant: a hub counts
hops in its own registry and cannot see that the parent reaches that crew through a
further one. So `mint_embed_token` refuses to mint for a crew it is itself chained
behind, unless the asker is one of its own pages (`own_page`, §17.3), whose pane rides
no hop past it.

**Width cap.** `MAX_CHAINED_PER_PARENT` is 8, counted over one parent's direct
children, and `api_instances_add` refuses a further crew behind a parent already
carrying that many (`chain_parent_full`). Depth and width are independent: a chain
two hops deep is legal however many crews sit at the second level, so the depth cap
alone bounds nothing about population. It needs its own cap because these rows are
created by the parent's pane announcing crews rather than by anyone at this
dashboard, and each one the hub accepts is another forward it opens and another
token it mints. Counted per parent so one parent cannot crowd out the others.

**One row per remote crew.** `api_instances_add` refuses a chained add whose
`(via_instance_id, via_remote_id)` pair is already on the record
(`chain_duplicate`), inside the same `_CHAIN_MUTATION_LOCK` critical section as the
insert -- which is what makes it decisive, since two racing announcements would
otherwise both read a list without the other's row. It belongs on the hub and not
in the announcing pane: the pane decides from a list it refreshes only AFTER the
add and the connect that add triggers, so a second announcement arriving inside
that multi-second window reads a list without the first row and asks for a
duplicate. The registry would take it, under a `-2` suffixed id, leaving one
remote crew with two rows, two forwards, two tabs and two charges against the
width cap, removable only by hand. The announcing pane treats this one refusal as
benign -- it refreshes its list and relays nothing, because the crew is present
and nothing the user did failed.

**A residual forward is logged, not returned.** The `409 remove_teardown_failed`
refusal reaches the user: it is an error response, so the removal mutation rejects
and the panel shows the gateway's sentence. The other case cannot be an error at
all -- a forward a racing connect re-established after the rows were deleted, which
the second pass could not stop. The removal itself succeeded, so the response says
so and the residual goes to the gateway's warning log naming the crew.

It is deliberately NOT a field on the success body: both callers of `removeInstance`
await without touching the body, so a field there would be a public contract with no
reader, and it would let a real gap look answered. The honest surface for this is a persistent warning
about a forward with no row -- a notification affordance, not a line in a panel that
is about to lose the row it would hang off -- and until that exists the log is where
an operator reads it.

`via_instance_id` is not PATCH-editable. Re-parenting would move a crew onto a hop
whose depth was never checked; only `via_remote_port` is editable, which is how a
child is re-pointed after its parent reconnects on a new port.

**Cycle guard.** A stable `gateway_id` (one random id per `KIROCREW_HOME`, minted on
first read, exposed on `/api/health` behind the same direct-local gate as `version`)
is what tells two dashboard ports apart. People see it too, as its first 8
characters: `kirocrew token` prints the prefix of the minting gateway's id on stderr
beside its sign-in URL, and the sign-in banner names the serving gateway's prefix
when it refuses a pasted URL whose signature it cannot verify (only when
`/api/health` sees the browser as direct-local), so a person can tell which Kiro
Crew a URL is for ([cli](cli.md), [dashboard-token-auth](dashboard-token-auth.md)).
After a chained forward comes up, the hub
reads the far end's id: equal to its own, or to any ancestor's, and the forward is
torn down and the connect refused. Ids are compared, never `ssh_host` strings -- one
machine answers to many spellings, so a string comparison would refuse unrelated
crews and still admit real loops. The refused status carries
`error_code = "chain_cycle"`. The row is already stored by then, because the check
needs the hop open, and a loop never connects on a retry, so the hub dashboard
removes the row its own announcement adoption just added when its connect answers
that code, and relays the reason to the pane. A connect that fails for any other
reason keeps the row. The file is a READONLY sandbox leaf (`sandbox._CREW_READONLY_LEAVES`; the Linux spawn
mints the real id before sealing, so the seal has a name to bind) and write-protected on
the agent file tools, so a sandboxed process cannot write the `gateway_id` name. The
mint itself still writes a temp file beside it in the data home, which is not sealed.

Two deliberate limits. A crew that reports no id is allowed: the loop it cannot rule
out is a nested pane, not an escape from a boundary, and the depth cap already bounds
the arrangement -- refusing would make chaining unusable against every crew that has
not been updated. Note that "no id" covers two cases, not one: a build older than the
field, and a caller the direct-local gate above fences off. The hub's own read rides
the loopback end of a forward it just opened, which that gate treats as direct-local,
so the second case does not arise on this path. And a TOP-LEVEL crew is not
cycle-checked at all: one pointing back at this gateway is what the product already
allows, and refusing it here would break a working setup over an arrangement chaining
does not introduce.

### 17.5 What the user sees

Remote Crew is present inside a pane, and a refused connect explains itself.

The switcher draws the tree: a chained crew renders under its parent, indented one
step with a connector glyph, and its subtitle names the crew it goes through as well
as the machine. Children grey out with their parent, because they share its tunnel.
A chained crew whose parent has no tab (never connected) is drawn at the top level
rather than hidden, still names that parent in its subtitle (resolved from the full
instance list), and reads unreachable through it, since a parent with no tab is not
connected. The tab bar itself stays flat -- a chained crew's chip carries the path
(`parent › child`) instead of an indent, so it does not read as just another
top-level crew.

### 17.6 Out of scope

SSM as the B-to-C transport. The hop A rides must be ssh, and a chained crew's own
transport is whatever B uses to reach it -- which A never touches. Chaining a crew
behind an SSM-reached parent is refused with a named code rather than half-working.

---

## 18. Crew-scoped session reads (the `crew=` MCP scope)

§15 gives the **dashboard** a federated read; this gives the **agent** one. The
three kirocrew-core session read tools — `search_chat_history`, `list_sessions`,
`get_chat_session` — take an optional `crew=<id|name>`. Without it they read the
local `ConversationLog` exactly as before; with it they read that remote crew's
own sessions over the tunnel. The local (no-`crew`) path is byte-for-byte
unchanged, so a peerless install and every existing call are unaffected.

### 18.1 Why a new endpoint set, not the §15 route

The MCP process is a separate process from the gateway and reaches it over the
`X-Internal-Secret` handshake — it cannot present as an owner *dashboard*
request, which is what `api_instances_search_sessions` (§15) requires. Rather
than teach that bulk-disclosure route a second identity type (dual-auth on the
one endpoint that fans every peer's titles/snippets is exactly the shape that
invited the §6 proxy's repeated findings), the agent gets its own three GET
endpoints:

| endpoint | backs | peer route reached |
|---|---|---|
| `GET /api/crew-sessions/search?crew=&q=&limit=` | `search_chat_history` | `/api/sessions/search` |
| `GET /api/crew-sessions/list?crew=&limit=` | `list_sessions` | `/api/sessions` |
| `GET /api/crew-sessions/read?crew=&key=&max_messages=` | `get_chat_session` | `/api/sessions/{key}` |

The handlers live in `handlers_instances_crew_reads.py`, an owner module of the
`handlers_instances` facade beside `_gate` and `_peer`. They are **STRICT
internal-secret** (`server_internal_paths._STRICT_INTERNAL_API_PATHS`, prefix
`/api/crew-sessions`) — no browser calls them, exactly like
`/api/sessions/summarize`. They are registered in `_register_mcp_routes`
(`server_runtime/mcp_routes.py`), NOT the dashboard-only connections block, so
both gateway entrypoints route them. A headless `--slack-only` gateway builds no
tunnel manager, so there (and with `instances.enabled=false`) the handlers answer
`instances_manager_unavailable` (`MANAGER_UNAVAILABLE_CODE`, the same answer every
instances route gives without a manager) rather than a route miss the tool would
read as "no such endpoint", and never `crew_unknown` for a crew that is in the
registry. The binder imports the facade on first request, so the boot path does
not pay for it. Each
handler re-asserts authorization itself
(`_authorize_crew_read`): strict is not self-enforcing at the handler, since
a header-absent request falls through to cookie auth and a `local_only=False`
deployment reclassifies strict paths as mixed, and these reads disclose remote
session data. That assertion is **positive, not a denylist**, and it is the bar the
guide routes already apply to a tool call that acts for the person: the gate
delegates its shared arms to `handlers/guide.py`'s `_resolve_agent_caller`, the one
caller resolver the guide, card and member routes share, and keeps only the arms a
crew read adds. One resolver, so a fix to it reaches every gate at once. The arms, in
order, each with its own refusal code so an audit reader sees which signal failed:

0. **Feature flag** (`crew_reads_disabled`): `instances.crew_reads_enabled` (§5) is
   read first, per call. Off (the default), the route refuses before anything is
   resolved for the caller and before any peer is reached, and the refusal is
   audited like every other arm. Its own code, so the tool can tell "disabled on
   this install" from a refused identity. A separate switch from `instances.enabled`
   because turning Remote Crew on for the dashboard must not, by itself, put a
   peer's transcripts into the agent's context.
1. **Owner-minted namespace** (`owner_only`): a declared `X-Session-Key` that is not
   `is_owner_minted_session_key` (`dashboard:` or its persisted `dashboard_` spelling)
   is refused before anything is resolved for it. `subagent`, `side`, `cron`, every
   channel namespace, the legacy `channel:{id}:{agent}` shape, the workflow family and
   anything minted by a transport added later all take this refusal, so an unforeseen
   identity class fails closed. A positive test, because a denylist cannot secure
   this: a channel-born session carries NO app claim and the app-platform `channel:`
   prefix is absent from `CHANNEL_SESSION_NAMESPACES`, so each denylist addition
   closes one reported class and leaves the next open. First, because it is a
   property of the key's spelling and needs no trust, and because the resolver's
   `caller_slot_key` maps a channel session key onto the dashboard slot that mirrors
   it -- right for a guide, wrong here. An absent key is left to the resolver.
2. **The shared caller resolver** (`_resolve_agent_caller`, called with
   `instances.crew_{search,list,read}`, which are in its `_USER_TURN_OPERATIONS`), with
   its own codes: the internal secret (`internal_secret_required`); no app claim
   (`app_caller`); a present key (`missing_session_key`, 400) that the transport
   attests (`unattested_caller`: the Unix-socket peer attestation `token_auth` sets, or
   the signed per-session token the MCP launcher publishes and `_get` forwards as
   `X-Session-Token` -- every same-machine process the gateway spawns holds the
   internal secret, so a declared key with nothing behind it is the caller's word); a
   live slot for it (`no_live_slot`, 409, which also covers an app-owned tab popped
   with a call in flight); not app-scoped (`app_scoped_caller`); not an unattended cron
   or workflow slot (`unattended_caller`); a turn running in it (`no_dashboard_turn`,
   409, the arm that refuses a channel's own session answering a message the dashboard
   merely mirrors); not a turn a channel participant opened or steered
   (`channel_caller`, the `_turn_channel_origin` / `_turn_channel_narrowed` flags set
   at the turn's outermost start or at a steer's admission and cleared at its end); and
   a turn **a person sent** (`not_user_turn`, `_turn_user_sent`, which a `session_send`,
   a cron or app injection, a loop wake and a sub-agent completion never set and a
   steer that is not the user's clears). The MCP side resolves the caller through
   `require_strict_session_key` **before** any crew read and sends the key that gate
   returned, so a tool whose identity degraded refuses at the tool rather than
   reaching this route headless; the key is a **required** parameter on all three crew
   helpers. The resolver's refusal is re-audited here as a crew-read denial carrying
   the caller's key.
3. **Private-memory fence** (`private_memory`): the resolved key is checked with
   `private_memory_store_for_session`; a session bound to a private member store is
   refused, and so is one whose binding cannot be read (`OSError` / `ValueError`).
   §18.4 describes the same fence in the three tools; it is held HERE too because the
   tool process is not the only caller that can present the internal secret and an
   attested key. A fenced member's own shell can read the sandbox-visible
   `.local_secret` and call this route over the gateway's socket with its own
   `X-Session-Key`, and `_verify_unix_peer` attests that key because the process IS
   that session; only a gateway-side check stops that call, which is how
   `workflows/service.py` holds the same fence.
4. **The crew-specific slot arms** (`_slot_refusal`, read from gateway memory the turn
   runner writes and clears, never the agent-writable metadata line): a turn **the
   owner sent** (`not_owner_turn`, `_turn_owner_sent`, below); and not a slot
   automation opened on another caller's behalf (`owner_only`, either the in-process
   mint witness `_lineage_minted` or the restored `_created_by`).
5. **Non-owner dashboard subject**: if a `user` claim is present at all (a
   `!dashboard`-minted browser token reaching a mixed-internal route), it must be the
   configured owner, delegated to `is_owner_dashboard_request` (§15.1's bar).

**No ancestry is resolved, and `crew=` is an owner's-tab capability.** A delegated
session carries a key the gateway minted, but a key says nothing about *for whom*:
`spawn_run` mints `subagent:<id>` identically whether the parent is the person's tab
or a Slack participant's thread. The records that could say so are each unfit to
decide it, and each was found, in turn, to let a channel participant's or a cron's
work read a peer with the owner's authority: a subagent's run folder is
agent-writable (`subagent_persistence` writes `parent_session` into `state.json`
there); a slot's `created_by` is restored from the agent-writable metadata line after
a restart, so a worker's agent can clear it and come back as an unattributed tab;
`CronJob.session_key` lives in `crons.json`, which the crew sandbox exposed
read-write when this was decided (now sealed read-only as the `cron-store` directory); and a parent slot's turn
provenance is reset when the parent's turn ends while a background child is still
running, so a child spawned from a channel participant's turn would outlive the
flags that refused it. So a delegated caller is refused by namespace, and a child
that needs a peer's history asks its parent, which is where the person is. The
adjacent security layer reaches the same conclusion about delegated callers:
`mcp_dashboard._DELEGATED_CALLER_PREFIXES` refuses them because their absence of an
app "proves nothing about who it runs for".

**The user-sent arm is the one the authorization rests on.** A slot's creator can be
cleared by its own agent or lost across a restart; the opener of the turn that is
making the call cannot be invented, and the gateway holds it for exactly the turn's
duration. The creator arm refuses the ordinary worker cheaply (a cron's
`send_to_session` into its own worker is not user-sent either, since `chat_send` reads
the attested `cron:` key into `_person_send`, so both arms refuse it), and the one chain it
cannot see, a worker whose restored attribution was cleared, is closed by the
user-sent arm on its own: `cron_creator_admission` fences a cron to slots that still
carry its `_created_by` (a blank one "matches no caller", `_created_by_other`), so the
orphan's cron can no longer send into it; a `session_send` runs a turn that is not
user-sent; and the only user-sent turn such a slot can run is the person opening the
tab and typing, at which point the person *is* there. This also states the
capability's shape plainly: a `crew=` read works from the turn the person is having
with their agent, not from a loop wake, a cron's run or a delegated worker.

**The owner arm says *which* person.** `_turn_user_sent` records that a person sent
the turn, not who: `/kirocrew dashboard` on Telegram, Teams and Webex mints a
dashboard token for a channel user the install allow-lists, and their sends reach
`api_chat` as a non-app request exactly as the owner's do, so a turn they open in
the owner's install is user-sent and passes every arm above. The tool call itself
carries no `user` claim (identity on the internal-secret transport comes from the
calling session), so arm 5 never sees them either. What these routes disclose is the
owner's peer corpus, read with the owner's manager-held credential, so the gateway
records the owner predicate for the request that dispatched each turn and keeps it
for the turn's duration, as `_turn_owner_sent` on the slot (`slot_ladder`):

- **passed by the dispatcher on the turn's own call**
  (`_run_chat(_directive_owner_origin=)`), never written onto the slot: `api_chat`'s
  idle send, `regenerate` and `rewind` each pass `is_host_owner_dashboard_request(request)`
  (decided at request time; a Shared Crew teammate passes the owner gate but is not
  the owner, so its turn carries no mark). The mark lives in that one dispatch, so a dispatch that
  never starts (a Shared Crew admission that expires or is refused, a task cancelled
  before its first step) takes it with it;
- **carried on a queued entry** as `_directive_owner_origin`, stamped by the
  composer's busy-slot and held-behind-sub-agents paths and by the responsive path,
  reset to the *editor's* on a queue edit, and never persisted
  (`slot_queue_repository` drops it on restore with its two siblings, for the same
  reason: the transcript line is agent-writable). The drain reduces it with **`all`**
  over every entry a successor turn consumes, so a merged batch that folds another
  dashboard user's words in with the owner's runs without the mark, and passes the
  result on the successor's own `_run_chat` call;
- **adopted at every turn's outermost entry** (`turn_entry`): the call's value is
  read into `_turn_owner_sent` only when the opener is also user-sent, so a dispatch
  that declares nothing (the spec-builder runtime, a loop wake, a
  cron) starts from False and nothing an earlier dispatch or turn left on the slot is
  ever read; and **cleared on every turn exit** (`queue_cycle`), the
  handed-off depth-1 exit of a `/prompts get` expansion included, which the other
  provenance flags' depth-0-only reset does not cover -- a mark that survived that
  exit would be authority left on the slot, and clearing early costs only a refusal;
- **narrowed by a steer that is not the owner's**: `steer_into_running_turn` takes an
  `owner_origin` keyword, defaulting to False, and clears the running turn's mark at
  admission, before the RPC, for the same reason it clears `_turn_user_sent` for a
  non-user steer: the model can act on the injected text before the RPC returns. The
  composer passes the owner predicate; every other caller (a peer's `session_send`, a
  channel steer, a nudge) says nothing and narrows. A steer the turn ended before
  consuming requeues with the mark its own sender earned, from a `_steer_owner_origin`
  map kept in lockstep with the user and channel maps;
- **carried by a recovery requeue as the dying turn held it**: `_queue_recovery`
  (`turn_ledgers`), the one requeue every runtime-loss arm uses (the dead process,
  the retryable ACP error, a Stop's recovery), stamps `_directive_owner_origin` from
  the slot's `_turn_owner_sent` as it stands at the requeue, and never wider than
  the user mark. A recovery is a second turn of the same request: without the stamp
  the drain would compute False for the successor and the owner's retried lookup
  would be refused as `not_owner_turn`; read off the slot rather than the turn, a
  non-owner steer that narrowed the dying turn narrows its retry too. The entry is
  process-local like every other carrier of the mark, so a durable restore still
  drops it.

The arm's absence is a refusal, not an admission: a slot double from before the field
existed reads as not-owner. The spec-builder runtime dispatches user-origin turns
without declaring, so its turns consume a False declaration and cannot `crew=` read; that
is the fail direction. The machine owner's own request on the OpenAI-compatible route, the
Crew API and Continue declares.

`crew` is a **query param** (not a `{id}` path segment) so the
paths stay static and match the strict prefix set cleanly; the handler resolves
it against the registry — an **exact id first, then a name** (so an id is never
shadowed by another entry whose name collides with it) — off the loop, and 404s
an unknown crew (`crew_unknown`). A name resolves only when **exactly one** crew
carries it: the registry de-duplicates ids, never names, so a shared name is
refused with `409 crew_ambiguous` and the agent is told to use the id, rather than
silently reading whichever row came first. The caller's value arrives through
`sanitize_string` (NFC, hidden characters dropped) while registry names are stored as
typed, so a name is compared **through the same pipeline**: a name the owner typed with
a decomposed accent still resolves, and two names that differ only in a form the
pipeline folds away are `crew_ambiguous` rather than silently the first one (ids are
slugs and compare as stored). The tool schema's `crew` pattern accepts any registry display
name (spaces/Unicode; control characters barred), because the registry allows
them and a tighter charset silently broke `crew=<name>` for ordinary names.

### 18.2 Transport reuse — no fourth hand-rolled peer request

All three legs ride the **generic `mgr.proxy_request` carrier** (§6) — `search`
too, because it needs the peer's confirmation header and
`mgr.search_sessions_remote` (§15.1) returns only the body — and the same
`_peer_target`/`_peer_cookie_header` invariant holds: the token never leaves the
manager, travels as the port-scoped cookie, and gets one transparent re-mint on
`401/403`. So no new peer-request method is added; the handlers only read the
response. Reading is delegated to `read_capped_response` (the helper the adopt
path and the peer-slots read already use, §15) under
`PEER_SESSIONS_REPLY_MAX_BYTES` (8 MiB) because a peer is untrusted input — an
unbounded body must not exhaust hub memory before any per-field clamp runs, and a
single `read(n)` on a chunked reply would resolve at the first buffered chunk and
silently yield a truncated body. That cap is its own symbol rather than a reuse of
`PEER_SLOTS_REPLY_MAX_BYTES`: this one is sized against a **full transcript**, not
a row list, so the row-list bound would truncate honest payloads.

### 18.3 Peer replies are untrusted input (same rule as §15.3)

Every field a peer returns is re-shaped locally: only known keys are copied,
types are checked, `key` is length-bounded, and human text is **redacted (local
credential + exfiltration patterns) BEFORE any clamp** — the peer's own
redaction is not taken on faith, and redacting first keeps a credential
straddling `_PEER_FIELD_MAX_CHARS` from being split into an unmatched fragment.
Search titles/snippets and list previews are then clamped to
`_PEER_FIELD_MAX_CHARS`; transcript **message bodies are redacted without that
short clamp** (legitimately long, already bounded by the 8 MB buffer cap). The
decode and that re-shaping pass run as one unit, **off the event loop for a reply
over `_OFF_LOOP_BYTES`** (64 KiB, the peer proxy's `_redact_sse_event_async`
threshold): the gateway runs every chat stream and the liveness heartbeat on one
loop, and a megabyte transcript's decode plus the multi-pattern redaction of every
message would otherwise hold it for the whole pass; a small reply stays inline,
where the thread hop would cost more than the work. The pass runs outside the peer
time budget, since a thread cannot be cancelled and a slow redaction is not a slow
peer. A **short field over `_FIELD_MAX_RAW_CHARS`** (four times the clamp) is
**replaced by a placeholder, never cut**, so a hostile peer cannot put megabytes of
redaction work behind a 2 KiB field; the field is judged whole or refused whole,
because cutting the raw text can split a credential so its detector cannot see
the shape (the chain strips hidden Unicode after any cut, so zero-width padding
could move a secret's delimiter past a fixed cut and then vanish, leaving the
secret inside the clamp). An honest short field never approaches the bound. A
refused `key` on the read leg (separators, `..`, over-long) is audited as a
denied `crew_read` with `crew_bad_key` before the 400, like every other arm's
refusal, since the audit middleware skips GETs. Two
guarantees of the local tools are carried onto the crew path: **incognito /
temporary sessions are excluded**, on all three legs, and the exclusion is held to
a **capability gate** on each ([#11954](https://github.com/kirodotdev/KiroCrew/issues/11954),
shape 2). The hub sends `exclude_incognito=1` on every peer call, and the peer's
three routes (`handlers/sessions_parts/history_reads.py`) answer every 200 of that
arm with `INCOGNITO_EXCLUDED_HEADER` (`X-KiroCrew-Incognito-Excluded: 1`), their
proof that the parameter was understood. A peer from before the arm existed ignores
the unknown parameter, serves unfiltered rows and sets no header, and the hub
refuses that reply **before reading its body** with `502 crew_peer_too_old` — the
exclusion is enforced by the reader, never merely honored by the peer. The gate is
on the reply itself rather than on a version table, so there is no list of which
builds understand which parameter to keep current. The header is defined once,
beside `INCOGNITO_MEMORY_MODES` in `history_derivation.py`, because it is the wire
form of the same privacy contract.

What the peer does under that arm is the same discipline on each route, because a
row's `memory_mode` is a SNAPSHOT and the content beside it (a preview, a snippet,
the rows) is a later read: a writer tightening the line between the two would
otherwise ship restricted content under a persistent label. On `GET /api/sessions`
restricted rows are dropped BEFORE paging (so `limit` counts eligible sessions and
a restricted session at the head cannot hide an eligible one), then each page row's
ON-DISK line is re-judged under its transcript lock in the same hold as its preview
read (`transcript_withholds_derivation`), and a row whose line tightened, or cannot
be read, goes with its preview. On `GET /api/sessions/search`
(`_search_excluding_incognito`) the ranking is asked for its WHOLE bounded scan
window (`search_candidate_cap`, the same pull the local `search_chat_history` makes
before it filters, because any window sized off the caller's limit is a count of
restricted matches above which an eligible one goes silently missing), each match
is re-judged against its on-disk line and its snippet RE-READ under one lock hold,
restricted matches are dropped before the limit, and a busy lock drops the row
("cannot vouch"). On `GET /api/sessions/{key}` the arm reads through the history
DERIVATION seam (`ConversationLog.derive_messages`), the same seam the local
`get_chat_session` uses: the on-disk line is validated with the rows under one
lock hold, a restricted line answers `[]` (header still set), and a busy transcript
lock or a line that cannot be read answers `503 transcript_busy` rather than `[]`
(the seam raises `TranscriptBusy` for both: nothing about the session's privacy
was measured), so a retryable state is never read as an empty conversation; every
arm fails closed and none ships rows. The hub still drops any
returned row whose `memory_mode` is restricted, through the canonical
case-normalizing `is_incognito_transcript` (a peer is untrusted input, so
`Incognito` refuses like `incognito`); that is the version-independent floor, and
it costs nothing. And **`read` filters to
`REPLAY_ROLES`** before tail-capping, dropping the `system`/tool rows and the
steered sub-agent reports and wakes that `get_chat_session` also excludes. The
hub sends its `max_messages` to the peer with
the read, and a peer that knows the parameter answers through
`ConversationLog.derive_recent`, the read the local `get_chat_session` makes: the
newest `max_messages` rows of `REPLAY_ROLES` (role and content, steered wakes and
task-brief rows left out, at most 200), taken from the end of the file under the same lock hold as the
line's verdict. Its cost and its reply then follow the count and not the
transcript's size. A peer from before the parameter ignores it and answers the
whole transcript; the hub shapes either reply the same way, so a transcript over
`PEER_SESSIONS_REPLY_MAX_BYTES` is refused only by such a peer. `read` additionally vets the `session_key` (no
separator, no `..`) and percent-encodes it into the peer path so it cannot
traverse — the same "validate then rebuild" discipline as the §6 proxy. The
`search`/`list`/`read` proxy read is bounded by a total-time budget (`_CREW_PROXY_TIMEOUT`,
under the MCP client's own read timeout) so a reachable-but-slow peer maps to a
clean `504` rather than a false "unreachable". The peer's own answer survives the
hop with its meaning intact (`_peer_status_error`): its `503` (the transcript lock
the `exclude_incognito` arm reports as retryable) is `503 crew_peer_busy`, its
`404` is `404 crew_session_not_found`, any other refusal is `502 crew_peer_refused`
naming the status and nothing from the peer's body, and a reply over the read cap
is `502 crew_reply_too_large`; `crew_malformed_reply` is reserved for a 2xx that is
not JSON. Every call emits a SEL audit event
(tool name `instances_` plus `crew_search`, `crew_list` or `crew_read`) carrying the resolved instance id
**and the originating MCP caller's session key**, so an audit reviewer can see
which agent session read which remote crew's history.

### 18.4 What the scope does NOT do

- **Not on by default.** `instances.crew_reads_enabled` (§5) is a second opt-in on
  top of `instances.enabled`; until it is set the gateway answers every crew read
  `403 crew_reads_disabled` (§18.1 arm 0) and the tool reports that message.
- **Search-and-read only.** There is no crew-scoped write, resume, or delete;
  the agent cannot continue a remote session through these tools.
- **Connected peers only.** An offline crew returns a clean "unreachable" error,
  never a silent empty result.
- **Not federated.** Unlike §15, a crew read targets exactly one named crew — it
  does not fan out across every connection.
- **No cross-scope filters.** Local-only knobs (`before`/`after`/
  `all_workspaces` on search, `summarize` on list) do not apply in `crew` mode.
- **Not available to a private-memory session.** A Crew Member fenced to a
  private V2 store cannot use `crew` on any of the three tools. No local record can
  adjudicate a peer key — a remote crew's transcripts carry no local private-store
  provenance at all — and reading a peer crew's whole corpus is the boundary
  crossing the fence exists to prevent. The three tools therefore resolve the
  caller's own binding (`_caller_private_store`, over
  `private_memory_store_for_session`) **before** the `crew` branch and refuse when
  it returns a non-empty store name; `""` is an ordinary session. An unreadable
  binding refuses too, since "unknown" on a cross-crew read has to fail closed.
  The key resolved by each tool's entry `require_strict_session_key` is the key
  used for this check *and* the key put on the wire, so no path checks one identity
  and acts as another. The gateway route holds the same fence on the attested key
  (§18.1 step 3), because the tool process is not the only caller that can reach the
  route with the internal secret and that session's own attested key.
