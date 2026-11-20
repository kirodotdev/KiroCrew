# LLM Provider Abstraction

Kiro Crew drives every LLM through one seam: the `LLMProvider` ABC in
`providers/base.py`. `AcpProvider` (`providers/acp.py`) is the only implementation
the factory selects; `AcpSessionProvider` (`acp/session_provider.py`) is a second
concrete subclass, the adapter a shared-runtime session is swapped onto once
`AcpRuntime` is up.
`agent.provider` is fixed to `"acp"` (enum `["acp"]`) — the provider is not the
harness selector. **Which harness that one provider drives is a separate
decision, taken from `agent_sdk/backends.py`**: `agent.acp_backend` names a backend id
and `BASELINE_SELECTABLE_BACKENDS` decides which ids an operator may choose.
Several are selectable on a plain public build, so "one provider" never meant
"one backend".

## Architecture

Member execution carries one immutable member/store selection into provider
allocation. `member_context` controls native instruction deduplication; it is not
a security capability and does not choose a database. Memory access uses the
Gateway's captured execution record and ordinary authenticated transport.

Retention mode is established before provider startup. A restricted session is
one whose `memory_mode` is `incognito` or `temporary` (any non-persistent mode;
[session.md](session.md) owns the term). Restricted sessions bypass
resumable warm providers, suppress Crew raw frame recording and discard known
native transcript files on teardown, including a declined late startup. A shared
runtime suppresses recording once it receives a restricted session. Provider
stderr and reader-exception text are also excluded from restricted diagnostics;
exit codes and the authentication-failure signal remain available. Provider
engines can still write their own files during a live process; teardown cleanup
cannot guarantee removal after a crash or for undocumented engine storage.

Each harness's own record of a restricted session goes at teardown too. An
OpenCode session's rows (its session, messages, parts, event log and child
sessions) are deleted from OpenCode's `opencode.db` after the process ends
(`agent_sdk/opencode_transcripts.py`). A pi or goose session is deleted by the
harness itself: the provider sends its advertised `session/delete` before the process
ends, which removes pi's session file and pi-acp's map entry, or the session from
goose's own session store. Persistent sessions keep their records.

The ordinary host sandbox and backend capability checks apply independently.
Member memory requires no extra OS filesystem view, HMAC capability or platform
isolation admission. See [the memory contract](memory-skills-hooks.md).

```
┌─────────────────────────────────────────────┐
│  Consumers (handler, gateway, cli, session) │
│  Use LLMProvider interface only             │
└──────────────────┬──────────────────────────┘
                   │
         ┌─────────┴─────────┐
         │   LLMProvider ABC  │
         │   providers/base   │
         └─────────┬─────────┘
                   │
            ┌──────┴──────┐
            │ AcpProvider │
            │ acp.py      │
            └──────┬──────┘
                   │  backend id from agent_sdk/backends.py
                   └─ harness selected from the live backend registry
```

`agent_sdk/backends.py` is the selection authority: it defines the ids, the membership
floor (`ACP_BACKENDS_KNOWN`) and the selectable baseline, and re-exports every
capability set a backend opts into from the `backends_*` owner that defines it. Do not re-describe that seam here —
[harness-parity.md](harness-parity.md) holds the invariants that keep the Kiro
path from being widened for an adapted harness,
[harness-onboarding.md](harness-onboarding.md) the sequence a new harness walks,
and [agent-host-contract.md](agent-host-contract.md) the host obligations every
adapted backend meets, KAS included, as a worked example. The transport itself (framing, timeouts, binary resolution,
config isolation) is [acp-client.md](acp-client.md); this file owns the
*interface*.

**One provider, by invariant:** `AcpProvider` is the only provider the factory
builds, and `agent.provider` stays `enum=["acp"]`. There is no Bedrock or
standalone provider and no multi-provider dispatch factory, because a second
`agent.provider` value would route around every harness-parity invariant.

The Claude Code harness has its own page: [claude-code-provider.md](claude-code-provider.md).


## Session Environments contract

Session Environments (a developer feature preview) chooses where a session's
workspace tools execute; Coder, Fly.io Sprites and boxd are the workspace
providers. Shared helpers live in `session_environment.py` (the start-stage and
remote-workspace records, the local-only tool fence,
`SessionEnvironmentUnavailable`), apart from the LLM provider selector:
placement adds no `agent.provider` value and selects no model. Gateway hosting
and whole-Crew deployment are out of scope.

Configuration lives in Settings > Session Environments, shown by the per-device
toggle under Settings > Developer > Feature Previews (schema in
[config](config.md)): a Coder URL and named profiles, never credentials. Save
writes the section atomically; edits stay local until Save and survive refetches
and rejected writes. Saving starts no compute, removing a profile stops or
deletes nothing external, turning the preview off changes nothing, and an older
gateway shows an unsupported notice. "Verify readiness"
(`POST /api/session-environments/check`, owner-only, saved configuration only)
runs `coder whoami` and `CoderClient.probe` per profile, plus
`git_gateway.login_status` per proxied git host, which runs only status
commands (`gh api rate_limit` for the GraphQL limit, 0 without a sign-in, which
asks as the active account the proxy lends and costs no quota,
`glab auth status`, `az account show`) and reads
their exit codes with output discarded. A host that falls back to git's
credential helper reports `unchecked` rather than asking the helper, since
asking would hand the gateway the secret; the card says that row cannot be
checked and says to clone a private repository over HTTPS on the gateway so
the helper saves the login (a bare `git credential approve` waits on stdin),
and a `not_signed_in` row names the
sign-in command to run on the gateway. Under the `strict` tier
`git_gateway.git_readiness` runs no command and reports every host `withheld`,
and the card shows one row saying no gateway login is shared. It touches no
workspace. The Sprites check lists at most one sprite per profile (proving its
token) and the boxd check runs one `boxd machine list` (proving the CLI's
login); neither creates or wakes anything. "Manage"
(`GET /api/session-environments/workspaces`, owner-only) lists registry rows
without a Coder command.

### Placement and the tool fence

A session environment is a disposable worker, never a second crew. The
conversation, memory, lessons, skills, approvals, tool gate, audit log and
engine stay on the gateway; the guest holds only the workspace, a tool server
for it and no model credential, so losing a worker loses at most uncommitted
changes. The whole-Crew Fargate lane (`cloud/fargate_engine.py`) is not a session
host, and engine-in-guest was rejected: both put memory and approvals out of the
gateway's reach.

The guest runs `remote_session/workspace_tools.py`, a stdlib-only MCP server
(`read_file`, `write_file`, `edit_file`, `list_directory`, `glob`, `grep`,
`run_command`) confined to the profile working directory: paths resolve through
symlinks and are refused outside the root, reads cap at 256 KB and command
output at 64 KB (tail kept as it drains), and `run_command` is an unrestricted `/bin/sh` with
a timeout of at most 30 minutes and credential variables withheld; a timeout
kills the process group before reaping the shell. The guest needs only Python 3,
and guest files must run on Python 3.9 (a test runs the worker under it). Guest
writers share a lock sidecar; on Windows the writer polls a non-blocking
byte-range lock up to a bounded ceiling (as `platform_lock_compat` does) and
refuses the write on expiry.

The fence is on the gateway. A remote session's agent definitions unmount every
engine built-in (`AcpRuntime._remote_workspace_agents` keeps `@server` grants,
expands `*` to the servers sent, and replaces each built-in with its workspace
equivalent: `fs_read`/`glob`/`grep` with the read tools, `fs_write` with
`write_file`/`edit_file`, `execute_bash` with `run_command`, `@builtin` with all
of `@workspace`; an empty or read-only allowlist stays one, `_workspace_grants`).
Built-in exclusions also exclude their replacements, and core wildcards keep the
complete requested pattern. Workspace tools cannot skip the gateway gate: shell
arguments meet command policy and the deny floor, and file tools carry their
read/write scopes, matched as the guest's own paths on any gateway OS (POSIX,
or Windows for a Windows connected computer; `platform/guest_paths.py`;
governance.md, "Path matcher — remote-workspace targets"), so a Windows gateway attaches a workspace too. The link stops reading (so acknowledging) while the session's
reader is behind, holding the guest at its unacked window. The fence needs a
host whose tool allowlist travels over the wire; only KAS qualifies, so any
other backend is refused before a workspace is touched
(`check_remote_workspace_supported`). Crew tools that act on the gateway machine
are fenced too: the `kirocrew-core` tools in `LOCAL_ONLY_CORE_TOOLS` are left out
of the grants (a whole-server grant is narrowed per tool by
`_without_local_only_grants`, from the declared titles table),
`LOCAL_ONLY_SERVERS` (computer use, and cron, whose jobs run here) are not sent,
and each of those servers refuses its tools in band
(`refuse_local_only_tool`) when the choice record says remote or cannot be read.
`test_every_core_tool_is_classified_for_remote_sessions` makes each new core
tool local-only (`task_run` and `workflow_run`, which start agents here) or
reviewed remote-safe. `deploy_artifact` refuses only `local_dir`; the
computer-use refusal is about placement, not governance.

### Transport

Git from a remote workspace to GitHub, GitLab, Bitbucket and Azure DevOps is
proxied through the gateway, so the credential never goes to the guest. Session
start runs `begin_git_proxy` in the background (it never delays the start, and
a failure only costs that git access): a guest worker runs `git_proxy.py`, a
stdlib HTTP server on guest loopback that writes the port to the file the
gateway names with the required `--port-file` (one per launch; there is no
shared default on either side), and the gateway's
`git_gateway.GitProxyChannel` answers it over that worker's own authenticated
link. `workspace_tools.run_command` gives each command git's environment config
(`GIT_CONFIG_COUNT`, so the workspace template needs git 2.31 or newer: an
older git ignores those variables and reaches the host directly, without the
gateway's login), appended after any `GIT_CONFIG_*` entries the command's
environment already sets, rewriting each host's spellings
(`workspace_tools.GIT_PROXY_REWRITES`, pinned equal to `git_gateway.HOSTS`:
`https://`, `git@host:` and `ssh://git@host/` for the first three, HTTPS only
for `dev.azure.com`, whose SSH path shape differs) to `/<host>/` on the proxy,
for the lendable hosts only, and only while the port answers (a stale file from
a dead proxy must not break public clones). Which hosts are lendable is the
gateway's call: once the guest proxy sends a `lend` frame, the channel
publishes `{"t": "lend", "hosts": [...]}` (`GitProxyChannel.lendable_hosts`:
empty under `strict` or an unknown tier, else each host whose credential
sources answer; values never leave the gateway) at once, every
`LEND_REFRESH_SECS` (60 s), and as soon as an upstream 401 drops a cached
login. Hosts are looked up concurrently, each under its own lock, and until
the first full list is out each host is published as soon as its login is
found, in a frame marked `"partial": true`, so a slow source for one host does
not hold back another's; a refresh publishes only its full list. A login the host refused is not lent again until its source returns a
different value (a source such as `gh auth token` can keep printing a revoked
token), so that host goes direct until a fresh sign-in. The proxy keeps the list as `<port> <host>...` in `<port file>.lend`
(`<port> * <host>...` for a partial one),
removes it on exit, and `git_proxy_env` re-reads it for every command; a list
that is unreadable routes nothing. A list that is missing, or names another
port, means the gateway has not answered this proxy yet (the proxy removes the
file before it asks): a command run then waits for the first answer, up to
`GIT_PROXY_FIRST_LEND_WAIT_SECS` (20 s, above one credential CLI's 15 s limit),
so a first private clone right after the session starts still gets the login.
A partial list keeps the command waiting, since a host still being looked up
would be left out of its rewrite; a complete list, even an empty one, is used
at once. Past the wait the command routes what has been found (nothing if no
list came), and if the proxy stops it routes nothing. The proxy itself starts in
the background, and writes its port file only once it listens (its server binds
without a host-name lookup, which can stall on macOS). Each new tool server is
told by the launch whether a proxy start is in flight (`starting:<n>`, from
`RemoteWorkerLaunch.git_proxy_state`) or not (`none`). Only during an in-flight
start, and within the tool server's first `GIT_PROXY_FIRST_LEND_WAIT_SECS`, does
a command with no listening port file wait for it. The wait ends as soon as the
port answers, or when the launch writes start `n`'s number to
`<port file>.failed` because that start failed. With no start in flight, a
missing proxy costs no wait. A host that
is not routed keeps the workspace's own git login (its SSH key, its
`GIT_ASKPASS`), exactly as without Kiro Crew, so under `strict` everything goes
direct. `GIT_ASKPASS` and the terminal prompt are never changed; a credential
helper scoped to the proxy's own URL answers `quit=1`, so a routed request
that ends in a 401 prompts no one. The protected-branch rule below covers
routed pushes only: a push made with the workspace's own login goes straight
to the forge, as from any machine holding that key. No
git config file is written, so a terminal opened outside the tool is
unaffected. The channel accepts only git's smart-HTTP requests
(`info/refs?service=git-upload-pack|git-receive-pack` by GET, the two pack
endpoints by POST) whose repository path matches that host's shape in
`HOSTS`: `owner/repo` on GitHub and Bitbucket, nested `group/.../project` on
GitLab, `org/[project/]_git/repo` (percent-encoded names) on Azure. Every
segment is decoded and refused if it is empty, `.`/`..`/`-`, starts with `-`,
or holds a separator, `@`, `:` or a control character. Leading-dot repository
names such as `.github` remain valid. The upstream URL
is rebuilt from those parts (GitLab gets `.git` so it does not redirect), so the
guest cannot aim it elsewhere. It then asks
`vet_and_audit("network.egress", <host>, agent=<calling agent>, fail_closed=True)`.
The calling agent is captured by `AcpProvider` and carried through proxy startup
into the channel, never taken from a guest frame. An absent identity refuses
proxy startup and forwarding; a task-bound agent profile still intersects the
policy ceiling even on an unrestricted dashboard surface. A push asks no one:
before a `git-receive-pack` POST goes upstream, the channel reads its
ref-update commands (`PushCommands`: optional `shallow` lines, then
`<old> <new> <ref>` pkt-lines up to the flush, capped at 8 MiB) and refuses the
whole push when any command updates or deletes a protected branch
(`is_protected_ref`, which reuses the local git-publish floor's
`_PROTECTED_BRANCHES` and `_normalize_ref` on the lower-cased ref, so
`refs/heads/main`, `refs/remotes/<r>/main` and any case of them match exactly
as `git push origin <ref>` does locally; parity is at the destination-ref
level, since the local check's refusals of unresolvable spellings such as a
bare push or `--all` reach the proxy already resolved to concrete refs). The refusal is a receive-pack result
that marks every command `ng` (in the side band the client asked for, every
packet within its size limit, with the reason on a `remote:` line), so git prints `! [remote rejected]` per ref; a
client that asked for no report gets a 403. Nothing of a refused push goes
upstream. A body that cannot be read (a bad pkt-line, a short ref name, a
compressed body, a body that ends before its flush, a signed push's
certificate) is refused with a 403. Every other push, a force-push or delete
of a feature branch included, goes through unprompted, as it would locally,
and any process in the workspace can make one, as any local process can. Every
push decision writes one SEL `governance_decision` row (`_audit_push`: scope
`git.push`, the repository and refs as the item, outcome `allowed` or
`denied`, rule `no-protected-branch`, `protected-branch`, `unreadable-push`,
`strict-sandbox` or `windows-unverified`), best-effort, so a failed write never changes the answer. A
request refused before the egress check (a host or endpoint the proxy does not
carry, or a channel with no calling agent) writes one denied row too (scope
`git.request`, rule `not-proxied` or `no-agent`). The
channel then takes the credential from that host's sources on this
machine, in order (`host_credential`): `gh auth token` for GitHub (Basic
`x-access-token`), `glab config get token` then git's credential helper for
GitLab (Basic `oauth2`), git's credential helper for Bitbucket (Basic
user:password, an app password or API token), and `az account get-access-token`
for the Azure DevOps resource then the helper for Azure (Bearer, or a PAT as
Basic). The helper is asked with `GIT_TERMINAL_PROMPT=0` and
`GCM_INTERACTIVE=never`, so it answers from what is stored and never opens a
prompt or a browser on the gateway. Under the `strict` agent sandbox tier, which
hides those logins from local agents, the proxy lends none
(`gateway_logins_lent`: the configured tier and its readability from one
`KiroCrewConfig.load()`, with the governance floor applied, read per request; an unreadable tier counts as strict, and so does a
load that `KiroCrewConfig.load()` marked degraded -- an unparseable
`config.json` or `config.local.json`, or a degraded `agent` section -- because
that load stands field defaults in rather than raising). Under `strict` the
guest routes nothing here (the published list is empty); a request that still
arrives, from a list published before the tier changed, is read upstream
anonymously, a private read's 401 reaching git as a 403 naming the strict tier,
and a push is refused with that message before its body is read. Other tiers
lend as described here, by the maintainer's choice of "strict lends no gateway
git login at all" over per-tier lending: under `standard` and `cc` a remote
session is also lent logins those tiers hide from local agents (`~/.azure`
under both, `~/.git-credentials` under `cc`), so its git reach can exceed a
local agent's on the same tier.
Each host's value is cached in memory for
five minutes, never logged or framed, sent upstream only, with no redirect
followed, and the response is streamed back. An upstream 401 drops the cached
value. For a push it reaches git as a 403 naming that host's sign-in step; a
read retries once anonymously (so a public repository still clones), and if
that also gets a 401 it reaches git as that 401, which prompts no one because
the proxy's URL has its own `quit` credential helper. Azure's legacy `ORG.visualstudio.com` URLs and clone
URLs carrying a user (`https://ORG@dev.azure.com/...`) are not rewritten. The proxy lives as long as the session's CURRENT
workspace relay: a start can make more than one (an early tools probe, a
respawn), so the git relay's `close` stops the proxy only when the closing relay is
the newest one `workspace_server` made (`_git_proxy_relay`, which survives
`close_relay` forgetting `launch.relay` at a runtime's normal end; a restart's
replacement close leaves the proxy to the restart's own `begin_git_proxy`),
ending its input first so it removes its own port file,
so an older relay idling out cannot leave a live session without git. The agent's
remote-workspace notice says git to the four hosts works as usual: through the
gateway, with its login, for a host it can lend for, and with the workspace's
own login otherwise (only that under `strict`), and that a protected-branch
push through the gateway is refused; it tells the agent not to hunt for keys or
unset the rewrites, and does not mention `GIT_ASKPASS`, which stays the
workspace's. `git_proxy.py` ships in the installed worker
files, and the gateway starts it with `--build`, the SHA-256 of its own copy:
a guest of another build (or started without one) exits before it frames
anything, and a guest link that ends before its first frame marks its start
failed, so version skew ends git's wait at once instead of hanging. A
request's upload flows on credit: the guest sends at most
`git_proxy.UPLOAD_WINDOW` body frames ahead of the `credit` frames the gateway
returns as it takes each piece, so the gateway's frame reader never waits on
one request and a stalled upload cannot hold back its own `cancel` or another
request; a guest past its window fails only that request. Pinned end to end by `test_remote_git_proxy.py`,
which runs a real `git` clone and push through the real proxy and channel
against `git http-backend`, and asserts the token never crosses to the guest.
The git-only `GitProxyLink` binds its output reader to a byte watermark: when
unread bytes fill the reader, it stops feeding the wire endpoint before more
output can be acknowledged. It pauses through the base link's own consumer
gate, so the link's stall check counts a busy git reader as reading, not as a
silent connection. The worker's unacknowledged-byte limit then stops
the guest producer, including when an upstream push stops draining its body.
If the guest cannot finish delivering the response (or uploading its request),
it sends a `cancel` frame for that request id. The channel cancels and awaits
only that request's task, closing its upstream response and releasing its
live-request slot without waiting for the rest of a repository download.

Git LFS inherits the same URL aliases. Its batch and lock-verification POSTs
receive a 307 redirect to their original HTTPS endpoint after the egress check,
without reading or attaching a gateway credential. Object transfers run directly
from the workspace: public LFS remains anonymous, while private LFS requires
workspace-side authentication. `test_remote_git_channel_bounds.py` verifies real LFS
clone/smudge and pre-push upload through this exclusion, as well as bounded wire
receive flow and git status/log/diff failure reporting through `ErrorNotice`.

A vendor tunnel is not assumed to deliver ACP byte for byte (an SSM port forward
rewrote LF into CR; ECS Exec does not forward piped stdin), so tunnels use
integrity-checked framing with no fixed per-message timeouts, in
`kiro_crew.remote_session`:

- `wire` (sans-IO): an HMAC-SHA256 handshake over fresh nonces and the resume
  position, base64 data pieces of at most 32 KB, and control lines (ack,
  resend, ping, retire, close), each MACed under a per-connection,
  per-direction key, so a frame cannot be forged, reflected or replayed.
  Sequence numbers and unacked data persist across connections, so a
  reconnect delivers every byte exactly once; the unacked window is bounded.
- `worker` (guest): reads and unlinks its secret file, listens on loopback,
  attaches only an authenticated gateway (a newer one replaces the old),
  withholds credential variables from its child, stops the child after
  `wire.ORPHAN_TIMEOUT_SECONDS` (600 s) without authenticated inbound traffic,
  and retires on SIGTERM. It should run as a different OS user from agent tools.
- `link` (gateway): sends keepalives, redials with jittered backoff, renews its
  300 s lease only on authenticated traffic, and reports LOST, REFUSED,
  RETIRING or FINISHED.

`AcpRuntime.set_remote_workspace` adds the workspace server to every session's
`mcpServers` (new and resumed). Its command is the bridge
`python -P -m kiro_crew.remote_session.client --pipe`, exiting 0 when the relay
ends the stream or 75 when it cannot reach the relay. The bridge never dials: it
runs in the engine's sandbox, which cannot use the gateway's `coder login`, and
is launched more than once per runtime. `remote_session.relay.WorkspaceRelay`
runs on gateway loopback instead: for each bridge presenting the runtime's relay
token (a 0600 file in a 0700 directory, compared in constant time) it starts a
guest worker with a fresh one-use secret, runs `RemoteLink` over
`coder ssh --disable-autostart` and pipes bytes to the bridge. It serves at most
four connections, stops each one's worker when it ends, keeps one pre-started
spare (replaced at `wire.SPARE_MAX_AGE_SECONDS`), and closes with its runtime or
after 15 idle minutes. `coder.remote_worker` installs the guest files in one
`coder ssh` under `umask 077` through per-process temp names, starts the worker
as a transient systemd user service or under `setsid`/`nohup`, and gives each
worker its own id (`<binding>-<8 hex>`) carrying `_GATEWAY_EPOCH`, so runtimes
sharing a binding cannot overwrite each other and the first start in a new
process (`reap_stale_workers`) stops workers a previous gateway left running.

#### Connected computers transport

Connected computers are off while the Shared Crew preview is active, because a
teammate's chat must not reach another person's computer before ownership checks exist.

A connected computer (the user's own local machine, behind a feature flag that
is off by default) reuses `WorkspaceRelay` and the bridge unchanged; only the
link differs. The local machine dials OUT one WebSocket per grant through the
Remote Crew SSH local forward (`connected_computers/connector.py`), and the
gateway multiplexes tool servers over it as channels
(`connected_computers/protocol.py`: JSON text frames, `MAX_FRAME_BYTES` 64 KiB,
data pieces of at most 32 KiB, a 1 MiB credit window per channel and direction,
`MAX_CHANNELS = MAX_EXPOSED_MCP + 1`: all 16 exposed servers plus one workspace
channel per chat, counted by session key, so one chat's servers never use up
another chat's room on the same computer; and `MAX_CONNECTION_CHANNELS = 4 *
MAX_CHANNELS` per connection across its chats, a memory bound since each
channel may hold up to its 1 MiB window unread). The connector enforces that
same `MAX_CONNECTION_CHANNELS` bound across the whole connection. Per-chat
limits are enforced on the gateway: the unchanged `open` frame carries no chat
identity. The native dialog offers at most `MAX_EXPOSED_MCP`
servers too; its cross-language contract test pins that equality. `protocol.decode`
refuses a `ready` that exposes more than `MAX_EXPOSED_MCP` servers, and
`test_connected_computers_broker.py` pins `MAX_CHANNELS == MAX_EXPOSED_MCP + 1`. The gateway names only a channel kind
(`workspace` or `mcp:<exposed name>`), never a path, argv or environment, and
any unknown op or field is refused. Unlike `wire`, there is no resend and no
resume: a channel lives on exactly one connection generation
(`broker.DeviceConnection.generation`), and when that connection ends, is
replaced by a same-or-newer credential, is revoked or the flag turns off, every
channel on it ends as interrupted. A replaced socket's late frames and its late
`detach` reach only itself, never its replacement.

`launch.ChannelLink` relays bytes unchanged in both directions. It does not
parse JSON-RPC, retain call ids or wait for a newline before sending bytes.
Replies of any length, including ones larger than 8 MiB, stream through bounded
pieces without accumulating a whole reply. On link loss the bridge closes and
the tool server stops. Nothing is retried, resent or fabricated: there is no
replacement reply or added newline, even after a partial reply. The link never
redials or moves work to another connection or computer. A clean channel EOF
ends the stream after bytes already received have drained.

The per-link retained-state budgets are explicit in `launch`:

| Retained field or work | Budget and enforcement |
|---|---|
| `error`, `label` | Error text at most `_MAX_ERROR_TEXT_CHARS` (1,024); label uses identity's `LABEL_MAX` (64 characters) |
| Writer and reader locals | `_MAX_WRITE_BYTES` (8 MiB plus one byte) caps the borrowed write argument before any await; the relay normally supplies only its 64 KiB `_CHUNK`. Each write piece and output read is at most `_LINK_IO_BYTES` (32 KiB). An oversized batch is not sent and ends the link |
| Tasks and waiters | One producer and one consumer; overlapping calls are refused, not accumulated on locks. One connect task; EOF is idempotent. The reader awaits the channel directly, whose failure wakes an in-flight read |
| Channel buffers | The protocol's 1 MiB credit window bounds unread bytes in each direction; the link has no request or reply queue |

A slow reader stops granting receive credit. A writer waits for send credit
before sending the next bounded piece, retaining at most its capped input batch
and that piece. Loss wakes channel readers and credit waiters; the bridge ends
rather than waiting for another reply. Channel caps, frame bounds and credit
budgets apply independently of the number or shape of JSON-RPC messages.

A channel open that is cancelled or fails before it is handed out
(`Channel.abandon`) sends `close` for it, so a tool server the computer already
started is stopped; a late `opened` for it is dropped. A channel this side
closes (`Channel.aclose`, `abandon`, an `open` the computer did not answer in
`OPEN_TIMEOUT_SECS`) leaves the channel table before anything is awaited, so a
frame the computer sent before it read the `close` is dropped instead of
failing the connection and every other chat's channels with it.
`DeviceConnection.send_close` keeps the number out of use until the `close` is
on the wire, so a new channel's `open` never goes ahead of it. Since the
computer answers an `open` with `opened` or `refused` first, a `data`, `eof`,
`credit` or `closed` frame for a channel still opening belongs to an earlier
holder of the number and is dropped, never applied to the newer channel. On the computer, the
connector handles frames in order, so a `close` always follows its `open`. A
tool server is stopped (`connector._LocalChannel.stop`) by ending its stdin,
then `platform_compat.terminate_and_reap`: SIGTERM to its process group,
`STOP_GRACE_SECS` (3 s) for the group to empty, then SIGKILL, signalled only
while the leader is unreaped; Windows and an already-exited child get the
platform tree kill. Under the Linux plan the tool server's bubblewrap has its
own pid namespace and `--die-with-parent`, so nothing in it outlives it.
Scratch creation, the plan's `wrap` (its file probes and the seccomp pipe
write) and scratch removal after a stop or a
failed confined start all run in worker threads (`confinement.run_owned`,
`confinement.wrap_off_loop`), as does the self-test probe's `wrap` and the
controller's plan lookup, so slow or stalled storage never blocks the loop that
enforces revocation and bounded shutdown. A wrap or scratch that a worker
finishes after its caller was cancelled is released there: the `Confined` fds
closed, the folder removed.
`workspace_tools` starts each command in a session of its own, which the group
stop does not reach. It runs unchanged from every other remote workspace: its
SIGTERM retirement unwinds a running command (`_unwind`). When a `run_command` is
unwound (retired on any host, or timed out on a host without `timeout` such as
stock macOS), it signals its own group (`_stop_group`: TERM, then KILL to whatever
is left of the group after the grace, even when the shell itself exited on TERM),
so a background job it started does not outlive it. The guest file cannot import
`platform_compat_kill`, so that one `os.killpg` site is a maintainer-accepted
entry in `test_kill_chokepoint_ratchet.py`. Whatever is left in the sandbox ends
with the tool server's own PID namespace. Pinned by
`test_connected_computers_broker.py`. macOS and Windows have no such
namespace, so there the connector starts the tool server with `--end-commands-with-server`:
on POSIX each command runs in a process group of its own (no `timeout`
wrapper), which the server tracks until the group empties
(`workspace_lifetime.CommandGroups`). A timeout ends the command's whole group:
SIGTERM, up to 1 s, then SIGKILL, so a test runner's children stop with it. A
group whose command returned but left a background child stays tracked, and
every tracked group is ended the same way before the server exits: when its
input ends, on SIGTERM (the connector's group stop, whose 3 s grace covers the
server's 1 s), and when a once-a-second check finds the connector that started
it gone, after which the server exits on its own. A SIGTERM that lands while a
command starts is held until the command is tracked, then acted on
(`CommandGroups.spawning`), so no started command is missed. A group is signalled only by
the id read when its command started, and forgotten once no member answers, so
an id the system has handed on is never signalled. On macOS this guarantee is
weaker than on Linux and Windows, by the owner's decision: a process a command
moves into a session of its own (`setsid`, `start_new_session=True`, a
double-forking daemon) leaves its tracked group, so neither a timeout nor
revoking the share ends it. It keeps running under the same Seatbelt profile,
with that profile's access to the shared folder and the network, until it exits
or the computer's user ends it. Seatbelt has no PID namespace or job to end
every member, and a sweep of descendants would still miss a process re-parented
to `launchd`. On Windows the server first
joins a job that ends every member when the server exits (kill on job close),
and refuses to start when the job cannot be made. Every other Windows child,
an exposed MCP server included, starts through the same file as a launcher
(`workspace_lifetime.py --run-in-job -- <program>`, `confinement.windows_job_argv`):
it holds the program in its own kill-on-close job and waits, so a helper the
program detached ends when the launcher exits or the connector kills it, even
after the program itself has exited. It runs nothing when the job cannot be made. Both live in
`workspace_lifetime.py`, which ships beside the tool server like
`workspace_git_bodies.py`. Under `cmd.exe` a command holding a line
break is refused with a hint to join steps with `&&`, since `cmd /c` runs only
the first line, and the tool's description says so. A command is also refused
in a folder whose name holds `& | < > ^ "` (`CMD_SPECIAL_CHARS`): cmd expands
`%CD%` before it reads those, so the folder's name would add commands the
approval never saw. A macOS child reads only the devices it needs (`/dev/null`,
`/dev/zero`, `/dev/random`, `/dev/urandom`, `/dev/tty`, `/dev/dtracehelper`,
`/dev/fd`), never all of `/dev`, where the user's other terminals are readable. The gateway accepts a
reported root that is absolute and normalized as its own system writes it:
POSIX, or Windows with a drive letter or a UNC share (`protocol.valid_root`).
Pinned by `test_connected_computers_platforms.py`.

A connected-computer workspace attachment that fails or is cancelled closes all
workspace and local-MCP relays opened by that attempt before re-raising. This
covers partial MCP setup and workspace installation before the runtime's close
callback or end-watcher owns the relays, freeing the shared relay capacity without
waiting for idle expiry. Both the initial start and a resume respawn use this
cleanup; other workspace providers keep their existing attachment behavior.

#### Connected computers handshake and confinement

The connector credential is a bearer and never travels on the socket, even
after a valid gateway hello. Enrollment returns a **peer key**
(`connector_token.peer_key_from_secret`: HMAC under the gateway's token signing key of gateway
id, device id, fingerprint and `cgen`; derived, never stored, new with every
fresh enrollment or revocation), kept in the local grant beside the credential.
The upgrade request carries only `X-Connector-Device`, a fresh 64-hex
`X-Connector-Nonce` and `X-Connector-Generation`, the `cgen` claim of the
credential the computer holds (`connector_token.credential_generation`). It grants
nothing: it only says which enrollment's peer key the gateway proves, so a
computer whose record was revoked or removed still gets an authenticated answer.
`Authorization` is refused 400 `credential_too_early`. An unknown device, a
generation newer than the record's, or (without the header) an inactive record
is refused 401 before upgrade; the connector only retries that with back-off,
since a relay can forge it. With the preview off the path is not served at all
(see Flag-off parity below): the dashboard gate refuses the connector 403, which it
retries the same way; with the preview on but Session Environments unreachable the
socket answers 503 (`protocol.REMOTE_OFF_STATUS`). The gateway's `hello` adds its fresh nonce and
`gateway_proof` over both nonces and both ids. The connector checks it in
constant time before sending anything.

`auth` carries only the unsigned credential payload and an HMAC-SHA256 proof
keyed by the complete credential, over a client-proof domain label, both ids and
both nonces. `connector_token.verify_auth` reconstructs the credential signature
locally with the existing token primitive, compares the proof in constant time,
then calls `connector_token.verify`: signature, audience, gateway, device record,
fingerprint, owner, record status, `cgen`, and expiry last. The record must
match the hello's enrollment. The reconstructed token stays inside the gateway
for periodic rechecks, never in a response or log.

Revocation lives on the device record, written when it happens: Disconnect
(`DeviceRegistry.revoke`, also run by a local Off's or Stop sharing's queued
`forget`) marks the record `revoked` and bumps `cgen`; Remove marks it
`removed`. The dashboard's revocation generation and logged-out nonce list are
not consulted for a connector credential, and every dashboard sink refuses one
(`token_auth_tokens.validate_token` refuses `aud` = `CONNECTOR_AUDIENCE`, so the
cookie and link paths, app tokens and `POST /api/auth/logout` can neither accept
nor revoke it). A dashboard logout therefore does not end sharing.

The gateway builds the session frames (below) as soon as it sends `hello`, so
`auth`, `ready` and its own answer are all authenticated. Its first frame is
`admitted` (auth and ready verified, the computer attached to the broker) or
`refusal` with the `CredentialRejected` code, sent before it closes. After
`ready`, the final admission (`ws_route._admit`) re-reads the record with
`connector_token.verify_standing`, attaches and sends `admitted` inside the
device's admission fence (`ConnectionBroker.admission`, a per-device lock).
Immediately before attaching, it also checks the live preview snapshot, with no
await between that check and the attach; an off or absent snapshot refuses with
`connected_computers_disabled`. A disable sweep that finished during `ready` or
the standing lookup therefore cannot miss a subsequently admitted connection.
Disconnect and Remove from the dashboard (`remote_routes.end_device`) write the
record and call `broker.disconnect` inside the same fence. So an end made
between `auth` and `ready` refuses the admission, and one made later finds the
attached connection and ends it; the `admitted` send is bounded (5 s) so a
stalled relay cannot hold a Disconnect. A `revoke`/`remove` from the CLI runs
in another process and is caught by the 15 s re-check. The record
is checked before expiry, so an expired credential of a revoked or removed
computer is refused `revoked` / `removed`, never `expired`. While a socket is
open, `connector_token.verify_standing` re-checks the record every 15 s (expiry is
not checked there: an admitted socket stays open past it); Disconnect and Remove
also end a live socket at once with an authenticated `refusal`
(`broker.disconnect(refusal=)`), and the switch turning off sends `stop`.
`DeviceConnection.stop` bounds the send lock acquisition and the final send
together to 5 s, then always attempts the socket close under a separate 5 s
bound, including after a stalled send or caller cancellation. Thus a blocked
credit send cannot hold Disconnect, Remove, feature-disable cleanup or shutdown.
A frame that fails its MAC or sequence is never answered with a refusal (a relay
could have sent it): the socket just closes. Close codes (4401, 4400, 4503) are
still set, as diagnostics only.

Close codes, close reasons, upgrade statuses (401, 403, 503) and unwrapped
frames are not authenticated: a relay on the forwarded port can forge every one
of them, so the connector reads none of them (`Connector.admitted` is set only
by the authenticated `admitted`). Only an authenticated `refusal` raises
`connector.AuthenticatedRefusal`. Sharing renews automatically for as long as it
is on; the controller's model (`controller.py`):

- Before each dial the credential is renewed over SSH when it has under
  `RENEW_BEFORE_SECS` (1 h) left by the local clock, already expired included
  (`LocalController._renewal_due`), and also after the gateway's authenticated
  `expired`. There is no allowance or once-only rule.
- An authenticated `refusal` in `protocol.TERMINAL_REFUSALS` (`revoked`,
  `removed`, `superseded`, `unknown_device`, `wrong_device`, `wrong_owner`) ends
  the grant (below); so does the same code in the remote's SSH answer to a
  renewal, or an answer naming another gateway or device.
- Everything else is a failed attempt: a run without admission, a MAC, sequence
  or schema failure (`Connector.protocol_failed`), lost liveness, any close, any
  upgrade status, any other refusal code, SSH not reaching the remote, and a
  local read of the grant or the switch that failed (a `VaultDocError` is
  retried in the same grant task, never restarting it). Back-off
  doubles from 5 s to its 300 s cap, with the reason in the grant's state, and
  resets only after an authenticated admission without a protocol failure.
- Switch reads that may load config files run through `asyncio.to_thread`: a
  stalled read must not hold the liveness watchdog, a channel stop or a connector
  stop. The final gateway admission check uses only its live config snapshot,
  without yielding or falling back to disk, so it is atomic with attachment.

Renewal (`enroll.renew`) sends the credential it replaces on the SSH command's
stdin; the remote (`connected-computer enroll --stdin`) runs
`connector_token.verify_for_renewal`, which checks the signature, audience,
gateway, device record (active), fingerprint, `cgen` and owner (the SSH user)
and skips only expiry. `DeviceRegistry.enroll(renew_cgen=)` requires the record
still to carry that `cgen` in the same locked write, and keeps it: a renewal
does not move `cgen`, so a renewal whose answer was lost can be repeated with
the same credential. A refusal answers a `code` (`EnrollmentFailed.code`). So a
renewal is accepted iff the record is active at the credential's generation,
whether the credential expired or not, and never after a Disconnect, a Remove or
a local Off's forget, connected, offline or expired.

`authenticated.SessionFrames` derives a session key with HMAC-SHA256 under the
peer key over a session domain label and canonical JSON of both identities and
nonces, then derives separate client-to-gateway and gateway-to-client keys.
Every frame after `hello`, including `auth`, `ready`, `admitted`, `refusal`,
`open`, data, credit, close and `stop`, is `{seq, frame, mac}`. The MAC covers canonical ASCII JSON of `seq` and
`frame`; each direction starts at zero and accepts only the next sequence,
through 2^64-1. Send locks cover encoding and sending together. A missing,
tampered, reflected, out-of-order or replayed frame ends the socket before
handling its payload. The outer envelope shares the existing 64 KiB limit;
32 KiB data pieces and credit windows are unchanged. A relay can forward, read,
delay or drop bytes, but cannot steal the bearer, impersonate either endpoint
on another connection, or inject authenticated tool frames. SSH supplies
confidentiality; MACs do not encrypt content.

Dropping is caught by authenticated liveness (`authenticated.Liveness`). Once
admitted, each side sends a MACed, sequenced `ping` every
`protocol.HEARTBEAT_SECS` (15 s), and drops the connection when no frame passed
its MAC and sequence check for `protocol.LIVENESS_DEADLINE_SECS` (45 s). The
deadline is a watchdog task of its own, scheduled from the last authenticated
frame: it never sends and never takes a send lock, so a relay that stops reading
(stalling sends and the send lock) does not hold it. Each heartbeat send is
bounded by the deadline; a send that fails or overruns drops the connection
too. The WebSocket's own pings and pongs never count, so a relay that drops the
tail of the traffic (the last data, `close`, `stop` or `refusal`) while keeping
the transport alive cannot hold the connection open. The connector's deadline
runs from `ready`, so a missing `admitted` ends it too. On the computer each
frame's work (`Connector._guarded`: an `open` preparing a confined process, a
`close` stopping one, the per-`data` switch check) is raced against the
deadline; when it passes first the work is cancelled without being awaited, the
run returns and `stop_all` stops every running channel, including one whose
own stop was cancelled midway (`Connector._stopping`). An `open` checks again
before it spawns and after, and starts no channel once the run is ending. A lost
deadline is an interrupted connection, never a refusal: the controller redials
with back-off; on the gateway the computer is detached and its channels end as
interrupted. The clock and the heartbeat wait are injected
(`Connector(clock=, sleep=)`, `ws_route._new_liveness`), so tests move time
without sleeping.

Compatibility: the local connector shipped in the desktop app and standalone
local gateway must be updated with the remote gateway. The preview's bearer
`auth` and unwrapped frames are refused, with no downgrade path; stored grants
and enrollment payloads are unchanged. No third-party connector is supported.
A rollback must roll back both ends together and restores the bearer-relay risk.

Every connector child runs under an OS allow-list (`confinement.py`), with two
policies kept apart. **Network access**: IP networking (out, in and bind) is the
user's own shell's; no network namespace is added. **Credential protection**:
only the root, a private scratch (also `HOME`) and the named runtime paths are
visible; the environment is built from nothing; and no local IPC endpoint of
the user's session is reachable. On Linux bubblewrap, and the child's first
step inside it, start with only the bare base environment (`PATH`, `HOME`,
`TMPDIR`, `USER`, locale); the child's own settings, an exposed server's `env`
included, are `--setenv` pairs in an unlinked file on an inherited descriptor
that the first step reads only after its folder check, so a loader variable
such as `LD_PRELOAD` pointing into the root never runs before that check, and
no value sits in an argv. TLS trust mounts are limited to
`/etc/ssl/certs`, `/etc/ssl/cert.pem`, `/etc/ca-certificates`,
`/etc/pki/tls/certs` and `/etc/pki/ca-trust`, each only if present. The whole
`/etc/ssl` and `/etc/pki` trees are not mounted, so their private-key directories
are not exposed as runtime dependencies. Linux (bubblewrap, user/pid/ipc/uts
namespaces) shares the user's network namespace and so its ABSTRACT unix
sockets (an X11 display, a session bus), which no mount hides; the plan hands
bubblewrap a seccomp program (`seccomp.py`, on `--seccomp FD` through an
inherited pipe) that answers `EPERM` to `socket(AF_UNIX, ...)`, to the io_uring
calls, to `keyctl`/`add_key`/`request_key` (bubblewrap gives the child no session
keyring of its own, so it would inherit the user's, which can hold Kerberos
tickets; `seccomp.DENIED_CALLS`) and to the x32 number space, and kills any other
architecture.
`socketpair(AF_UNIX, ...)` is allowed for `SOCK_STREAM` and `SOCK_SEQPACKET`
only: a datagram pair (`SOCK_DGRAM`, or `SOCK_RAW`, which the kernel makes one)
answers `EPERM`, because `sendto` with an explicit address on it reaches an
unconnected abstract datagram listener. A filesystem unix socket inside the root is refused
too, since seccomp cannot read the address. A processor with no table
(`seccomp.TABLES`: x86_64, aarch64) has no plan.

macOS (`confinement_macos.MacPlan`, `macos-seatbelt`) runs every child under
`sandbox-exec -p` with a `(deny default)` profile: reads of the system runtime
(`/usr` by its system subtrees, `/System`, `/bin`, `/sbin`, `/private/etc`), the
developer tools, the Python install and the tool-server files; under each package
prefix (`/opt/homebrew`, `/usr/local`) only its toolchain (`bin`, `sbin`, `lib`,
`libexec`, `include`, `share`, `opt`, `Cellar`, `Frameworks`), never its `var` or
`etc`, which hold the user's service data and configs (a database's files, a
server's config). Those two are denied again after every read allow, so a Python
install at a prefix cannot reopen them, and then only Homebrew's certificate
bundles (`etc/ca-certificates/cert.pem`, `etc/openssl@3` and `etc/openssl@1.1`
`cert.pem` and `openssl.cnf`) and git's system config (`etc/gitconfig`,
`etc/gitattributes`, which Homebrew git refuses to run without reading) are
readable again; a shared root under one stays
shared, since the root's allow comes last;
reads and writes under the resolved root and scratch; stat-only access to their
parent folders; IP networking; the Mach services in `MACOS_MACH_SERVICES` only
(no LaunchServices, Apple Events, preferences, keychain or pasteboard); and unix
sockets only under the root, the scratch and the name resolver. The read-only
runtime and tool paths are denied writes after the root is allowed them, since
Seatbelt is last-match-wins. `sandbox-exec` and the in-fence launcher
(`confinement_exec.py`, `python -I -S`) start with the bare base environment; the
child's environment is written to an unlinked owner-only file in the scratch,
handed over as an inherited descriptor, read inside the fence, and the launcher
then `execvpe`s the child, so no `DYLD_` value runs before the fence and no value
sits in an argv. A folder name holding a line break or NUL is refused.

Windows (`WindowsUnconfinedPlan`, `windows-none`) has no OS sandbox, by the
owner's decision: the child runs as the user, in the root, with an environment
built from nothing (system names, homes and temp folders pointed at the scratch,
the local gateway's credentials withheld), and the workspace tool server still
refuses paths outside the root (`Workspace.resolve`) and runs commands through
`cmd.exe` from the system folder (`--shell cmd`). A network folder cannot be
shared from Windows: `cmd.exe` cannot start in one and would run the command in
the Windows folder instead, so `resolve_root` refuses a root whose real path is
a UNC share (a drive letter mapped to a share included), at share and at every
start, and the tool server refuses a command whose working folder is one
(`workspace_tools.windows_network_folder`). Every other program either
side starts by a bare name (an exposed MCP server's command, the git views'
`git`) is looked up only in the child's `PATH` entries that carry a drive or a
UNC share, never `.`, an empty or a relative entry, and never in the current
folder, which `CreateProcess` and `shutil.which` would search first and which is
the shared root (`workspace_tools.windows_program`, which uses no `which`: each
entry is tried with each `PATHEXT` extension in order, Windows' default
`.COM;.EXE;.BAT;.CMD` when unset, and a name already ending in one is tried as
it is first); not found refuses the
start, or answers "git is not installed". A command it runs, and an
exposed local MCP server, can read and change any file the user can. The consent
describe (the desktop host's, which the dashboard share and the menu both use) carries `confinement: {plan, fenced}`
from `describe_confinement`, and the native dialog's first question says so in
plain words when `fenced` is false. Any other system has no plan and refuses
with `UNSUPPORTED_OS_REASON` (`confinement.plan_for_this_machine`).

`self_test` runs once per grant per controller, before its first connector
start, and refuses the computer unless the standalone `confinement_probe.py`
entry point, run once unconfined (the control) and once confined, answers as a
fence does against witnesses created for that check: a file, a folder and a
unix socket outside the root (an abstract one on Linux, a socket file on
macOS), a symlink in the root pointing out, a loopback TCP listener, on macOS an
excluded Mach service (`MACOS_MACH_WITNESS`, `com.apple.cfprefsd.daemon`), and
on Linux the session keyring (a read-only `keyctl(KEYCTL_GET_KEYRING_ID)`, number from `confinement.keyctl_number`).
The control must reach every non-link witness, except the keyring, which a host whose own
seccomp refuses `keyctl` (a container's) cannot reach and so has none to protect.
Both runs refuse the symlink witness through no-follow opens: it checks probe I/O
safety, not sandbox symlink traversal. Probe files live inside a fresh random
subdirectory of the shared root, with independent random leaf names. Creation
uses exclusive no-follow opens; reads and directory listings also refuse links
at every traversed component. Cleanup uses symlink-safe directory removal.
The confined run must read and write the root, write a file in its own scratch
through `TMPDIR` (`scratch_write`), reach the TCP listener, and reach no other
witness (`judge_self_test`). The reason names the probe that failed. The
self-test goes through the same `wrap` as every connector child. A self-test
cancelled midway (a revoke, a shutdown) leaves nothing behind: the
witnesses are prepared through `run_owned`, so ones a worker finishes after the
cancel are released, and a probe still running is killed and reaped before the
witnesses go. Pinned by `test_connected_computers_confinement.py`.
`test_connected_computers_real_sandbox.py` runs the actual `self_test` and an
outside-root write attempt through the real LinuxPlan, bubblewrap and seccomp.
Its fixture probes a trivial command through `plan_for_this_machine()` and the
real bubblewrap wrapper with a bounded timeout, rather than probing Python's
userns permission (AppArmor can grant the two executables different permissions).
Only unavailable confinement or a failing bubblewrap capability probe skips the
proof; timeout and self-test failures remain failures. CI's `backend-test-sandbox`
(Backend Tests (namespace sandbox)) lane explicitly selects it and installs the
Ubuntu bubblewrap package.

#### Connected computers local grants, protection and Off

Route registration lists both remote and local endpoints without importing the
connector, controller, enrollment, vault or confinement modules. The import
inventory in `test_connected_computers_routes.py` pins the complete route list
and keeps these runtime imports on the request path. The local routes only list
and narrow (grants, revoke, Off); no route grants. Native consent runs only on the
desktop host's stdio pipe (Connected computers desktop host, below), which no HTTP
caller reaches, whatever credential it holds.

The dedicated CLI child's `_stdio` duplicates stdout for protocol replies, then
redirects descriptor 1 to stderr before controller startup. Writing replies to
the duplicate alone would still let incidental Python or native output corrupt
the parent's JSON-line pipe. The gateway never calls this stdio setup; its one
redirect is classified in `test_embed_load_keeps_stdio.py`.

The desktop host's `describe` captures bounded immutable connection coordinates
when approval starts: the displayed name and instance id, SSH target, command and
ports, connection method, SSM target/run-as/AWS selection and chaining coordinates.
It refuses changed coordinates rather than relabeling an existing approval. Its
`share` re-resolves and compares them before enrollment,
including after acquiring the pair lock, and uses a detached snapshot for the
SSH call. A mismatch refuses the consent and requires fresh approval; it never
enrolls the replacement connection. The grant persists those same bounded
coordinates, as does any queued remote revoke. Before renewal sends its saved
credential or a reconnect dials, the controller re-resolves and compares the
record with that persisted approval, then uses a detached snapshot. A mismatch
or a legacy grant without coordinates ends the grant's connector with a fresh-consent
instruction, without sending a credential or starting a replacement connection.
Queued forgets also withhold their remote operation on a mismatch. An enrollment
rollback uses the original detached approved target, not a fresh registry lookup.
Credential replacement retains the approval; it never adopts newly edited coordinates.

Enrollment replies include their remote record generation (`cgen`), persisted on
the grant and copied into each pending forget, including rollback without a saved
grant. Renewal carries its issued generation forward. Every SSH forget sends that
retired generation with the device id and fingerprint. The remote
`DeviceRegistry.forget_enrollment` compares all three and revokes in one existing
vault compare-and-swap transaction; a competing enrollment causes the comparison
to run again against the new record. A stale or duplicate request succeeds as
`already replaced` without changing the replacement. Missing, malformed or zero
legacy generations take the same safe no-op path: no guessed current generation
is ever used to revoke. Every forget also names the gateway that made the
enrollment (`gateway_id`); a different gateway now answering at the same address
answers `already replaced` and changes nothing, so a revoke queued for an old
install never ends a new one. The local queue can acknowledge that success; the old
local grant is already revoked. Remote device management's explicit Disconnect
and Remove remain current-record owner actions.

Both the local sender and remote gateway must carry this version for scoped
cleanup. An older remote CLI ignores the generation field and is unsafe for this
race, so upgrade the remote first; no client-side lock substitutes for its atomic
comparison. The connector WebSocket protocol is unchanged.

Switch reads used for revocation distinguish unknown from Off. The loader records
`_read_degraded_sections` separately from the sticky `degraded_sections` set;
the live watcher carries that read's provenance even while retaining older valid
values during a file tear. A degraded
`dashboard` or `dashboard.feature_previews` section, this read's unreadable
base/overlay flags, or an exception from the Shared Crew authority yields
`local_switch = None`; unrelated sticky degraded sections and historical whole-file
markers do not disable the preview or suppress a real Off. New work still fails closed.
The config-change hook and desktop watcher revoke only on authoritative `False`.
An unknown-to-Off transition revokes even though its previous snapshot was unreadable;
unknown-to-On recovery starts the controller and reconciles saved grants without
running the revoking off-to-on sweep. The desktop watcher resumes reconciliation
on that same transition. Unchanged
known-off snapshots remain a no-op, preserving flag-off parity.
An unknown new read keeps the watcher running and does not revoke saved grants.
The controller's periodic reconciliation also reads the authoritative tri-state
switch. Desktop hosts pass their own asynchronous `switch_state` reader to the
controller, keeping None distinct from their boolean admission gate's False.
Reconciliation never consults the global flag when that reader is supplied.
Standalone controllers use the production tri-state flag by default; an explicit
boolean-only `enabled` reader remains authoritative for True/False decisions.
On False with active grants it calls the same local `off()` path used
by `disable.turn_off`: persist revocations and bump the Off generation, stop connectors and
queue remote cleanup. The active-grant check and Off are serialized between
reconciles, so repeated or concurrent Off ticks do not advance the generation
again. This covers repaired configuration whose normalized settings match the
previous degraded snapshot and therefore produce no shared-watcher change event.
None stops new work without revoking grants; the shared config watcher is unchanged.

The shared LOCAL grant mutation methods emit one credential-free SEL permission
event after their successful vault update, outside CAS retry callbacks. They cover
share, local revoke, Off and reset. Entry points carry the HTTP request subject,
`cli` or `desktop-host` through the operation; background work without a known
actor uses `connected_computers`. The remote registry emits no shared audit:
remote HTTP Disconnect/Remove retains its request-aware `_audit_end`, and remote
CLI enrollment, revoke, remove and scoped forget emit once with caller `cli`.
Local HTTP success-only duplicates are removed; request middleware and
refusal/consent-handshake audits remain separate event kinds. Events contain
operation/outcome and bounded resource ids or counts, never root paths,
coordinates, fingerprints, credentials or keys.
Audit submission is best-effort with a warning on failure; a committed revoke
is never undone because its audit sink failed.

The local grant document (`local_store.py`, one entry of the local file vault)
holds no secret in the clear. The vault's own key is a file beside it, so the
vault alone is not OS-backed. Each grant's connector credential and peer key,
and the install key, are AES-GCM sealed under a 32-byte data key the OS keeps
(`protected_store.py`), with the field name and grant id as associated data, so
a sealed value moved to another field or grant does not open. The document
records only the key's id. The OS store is the Linux Secret Service
(`secret-tool`, resolved from fixed system folders with
`trusted_system_bin_quiet`, never `PATH`, the key on stdin), the macOS login
Keychain (`/usr/bin/security`, the key sent on stdin to `security -i`; exit 44 is
"no item", any other failure unavailable; a save is proved by reading it back),
or on Windows the key sealed by DPAPI for this user (`CryptProtectData`,
`CRYPTPROTECT_UI_FORBIDDEN`, entropy bound to the data home's account) in
`connected-computers-key.dpapi`, written atomically with an owner-only DACL;
one item per data home
(`account_for`). Key initialization holds `connected-computers-key.lock` in that
same data home through the OS save and vault key-id write. Each caller opens its
own descriptor through `platform_compat`, excluding both sibling threads and
other processes, and re-reads both stores under the lock before making a key.
The lock is separate from the vault's write lock, which the key-id write takes.
Every save is read back. No tool, no session bus, a locked or
silent keyring (30 s), any other platform is
`ProtectionUnavailable`: a consent is refused before any SSH enrollment (the
desktop host's `describe` and `share` answer `protection_unavailable`), a renewal
is not stored, and a connector does not start. Nothing falls back to plaintext.
An empty key lookup while a key id and sealed values exist is also
`ProtectionUnavailable`: a dismissed Secret Service unlock can return exit 1
with empty stdout/stderr, indistinguishable from an absent item. The controller
preserves the grant and retries; it never replaces the key or marks the grant
ended. A different returned key is `SealBroken` while sealed values exist and
is never silently replaced. For a genuinely lost key, `kirocrew
connected-computer reset-protection` (interactive) revokes every grant and drops
the sealed values, after which the next consent makes a new install key, so each
remote gateway sees a new computer. A plaintext install key from an earlier
build is sealed in place (same fingerprint, so the same device id); a plaintext
credential is never used. The install fingerprint is stored beside the sealed
key: it is not a secret, and a remote revoke needs it with the keyring locked.

Status, revoke and the local Off read and write metadata only and need no OS
store. Every refused permission decision on a path with no HTTP audit (an SSH
enroll, renew or forget, a desktop-app share, a channel open, a tool call turned
off on this computer) writes one credential-free SEL event,
`connected_computer_<operation>` with outcome `denied:<code>`
(`permission_audit.permission_denied`). A local Off (`revoke_all`, from the gateway or the CLI) revokes every
active grant, bumps `off_generation` and queues one remote revoke per
(instance, device) pair (`pending_forget`) in ONE vault write. Every revoking
write drops revoked grant records, oldest first, until the document fits its
size limit (`_reclaim_to_fit`), so a queued revoke can never be what stops an
Off from being saved. A consent
redeemed across an Off from any process is refused in the write that would add
its grant (`add(expect_off_generation=)`, `TurnedOff`, 409 `turned_off`), and its
remote enrollment is undone or queued. The generation compared is the one read
when the consent BEGAN, before its native dialog opened
(`share.read_off_generation`, at the desktop host's `describe`), so an Off made
by the gateway or the CLI while a dialog is open, in a process that cannot
clear the host's open consents, still refuses that grant. The gateway then stops each connector
within `controller.STOP_BOUND_SECS` (10 s) before any remote call; the CLI waits
`RECONCILE_SECS + STOP_BOUND_SECS` for a running gateway to do so. Only then is
each remote told (`drain_pending_forgets`, under `pair_lock`, which a consent's
enrollment also holds). The drain rechecks the queued enrollment identity after
resolving the destination and before sending. A success removes the entry, and
a failure updates its back-off, only if the atomic vault transaction still
matches the captured device id, generation, fingerprint and destination. A
same-key replacement from another process is neither removed nor delayed by the
old attempt. Retry timestamps and counters are not part of that identity.
An unreachable remote keeps its entry, retried with
back-off (60 s doubling to 1 h, the exponent capped so a long-failing entry
never overflows, at most 64 kept) by the reconcile loop; the
grant stays revoked and nothing re-enrolls it. A fresh consent for the same pair
drops that pair's stale entry, since its enrollment already moved the device's
`cgen` and refused the old credential there. Pinned by
`test_connected_computers_protected.py`.

A gateway started with the switch off does nothing for this feature: no
controller, no vault read, no task (`disable.start_if_enabled` reads the live
snapshot only). Started with it on, it starts the controller and keeps every
saved share, so a restart does not end sharing. If the admitted startup's
second switch read is authoritative `False`, it revokes before starting any
controller; if it is unknown, it preserves grants and starts nothing. A failed
revocation keeps direct reconciliation blocked until startup settles successfully.
Recovering an unknown read is not an off-to-on transition.
The revoke of shares an Off left
behind while no gateway ran here happens when the switch is turned ON
(`disable._start_local`): a live off-to-on transition runs the same persisted Off
(`controller.off()`, remote revokes queued) before the controller starts, since
no share can have been made under a switch that was off. The one case this does
not reach is a switch turned off and back on while no gateway ran here at all.
A re-enable waits for a startup still in flight; direct reconciles after a
share wait too. If that startup fails, starts stay blocked until a
successful one. Startup and config-change tasks are joined before shutdown
stops the controller, so none can start it after cleanup.

There is one active grant per remote gateway: `add` revokes an active grant
with the same instance id OR the same `gateway_id`, because two local entries
for one gateway (a local-gateway Remote Crew row and a desktop `desktop-<port>`
connection, say) share one device record there, and the newer enrollment ended
the older credential. A queued revoke of that same device on that gateway is
dropped, whichever entry queued it.

The controller's registry lookups for connection, renewal and pending remote
revokes run in worker threads: waiting on the registry lock never blocks the
local event loop.

A terminal outcome ends a grant's connector for good: an authenticated
refusal in `protocol.TERMINAL_REFUSALS`, a renewal the remote refused with such a
code or that answered as another gateway or device, confinement unavailable
(`ConfinementUnavailable` from the plan or `self_test`, and an `OSError` while
preparing or spawning the self-test, shown by its type only), or sealed values
that do not open (`SealBroken`). `LocalController._end` records it in `_ended`
and on the grant itself (`Grant.ended`, `LocalGrantStore.set_ended`, a metadata
write that needs no OS store), and `reconcile` starts no grant carrying it, so
neither this process nor a restarted gateway or desktop host re-runs the
self-test or redials. A failed write stays in `LocalController._unsaved`, is
retried by every reconcile while the grant stays stopped, and the state reads
`... (not yet saved)` until it lands. It clears only when the grant stops being active (revoked,
or replaced by a new consent, which is a new grant id). A self-test that passed
is cached per grant for the controller's life (`LocalController._tested`), so a
redial never runs it again. A remote refusal leaves the local grant active, so
the card keeps its Stop sharing.
Pinned by `test_connected_computers_protected.py` and
`test_connected_computers_state.py`.

A narrowing made by ANOTHER local process (the CLI's Off, the other controller
host) reaches an already-open channel at its next input: the connector re-reads
the local switch and the grant before forwarding each `data` frame
(`Connector._may_work`) and, when either says no, ends the socket, which stops
every process tree it started. The reconcile loop (`RECONCILE_SECS`) remains the
bound for a command that is already running. Pinned by
`test_connected_computers_completion.py`.

A removed device record is terminal: later revoke or remove requests retain the
same tombstone and credential generation. Neither fresh enrollment nor renewal
can reactivate it (`devices.DeviceRegistry._set_status`).

The desktop app holds no key of its own. Its local controller
(`connected_computers/desktop_host.py`) is the same Python process type the
gateway runs, so it uses these same adapters; an
Electron `safeStorage` key would be a second key holder the gateway cannot
read, and is not used.

#### Connected computers desktop host

A desktop window on a Remote Crew with no local gateway still needs a local
controller. The desktop main process then supervises
`kirocrew connected-computer desktop-host` (`connected_computers/desktop_host.py`;
Electron owner `website/electron/runtime/gateway/connected-computers-host.js`)
and talks to it over the child's own stdin/stdout, one JSON object per line
(`{"id", "op", ...}` answered by `{"id", "ok", ...}`, at most
`MAX_LINE_BYTES` per line and `MAX_IN_FLIGHT` at once). The host opens no
socket or port. It is the gateway's own authority, not a copy: the same
`LocalGrantStore`, OS adapter and Off generation, `share.share_computer` (the
one share path), and `LocalController` under the machine's
`ControllerLock` (`connected-computers-controller.lock` under the config home),
so a gateway and the host never both run connectors. This pipe is the only way
a grant is written: the gateway serves no route that grants, so a local process
holding its internal secret (an app backend) or a dashboard session cannot
share a folder without the native dialogs.

| Op | Fields | Does |
|---|---|---|
| `hello` | `instances`, `consent_only` | Names the app's own Remote Crew connections; must come first, once. `consent_only` (a boolean, default false) makes the host consent-only, below |
| `instances` | `items` | Replaces them after an edit in the app |
| `describe` | `instance_id` | Crew name and exposable local tools, for the native dialog, plus a one-use `consent` token bound to that instance and the Off generation read now (refused without OS protection; at most 16 open) |
| `share` | `instance_id`, `consent`, `root`, `mcp` | Spends exactly that token (`no_consent` when unknown, spent, expired after `CONSENT_TTL_SECS` or minted for another instance), then `share_computer` with its generation; refusals carry `share_computer`'s codes (`turned_off`, `protection_unavailable`, `refused`, `enrollment_failed`, ...) |
| `status` | | `controller.status()` and the switch |
| `revoke` | `grant_id` | One grant: local refusal, bounded stop, then the remote |
| `off` | | `controller.off()`; works with the switch off and the keyring locked |

An instance is `{id: "desktop-<local port>", name, ssh_host, remote_bin,
remote_port, local_port}`, exactly those keys, at most `MAX_INSTANCES`; the id
must name its own local port, the SSH host can be neither an option nor shell
text, and a malformed entry refuses the whole message. Only ids the app named
can be shared with. The app takes them from its own `remoteHosts` store, and a
menu action carries no value from a page, so a page cannot name or widen a
share (B13). The target is the focused window's own local port. On a frameless
window (Windows, or Linux under a CSD Wayland compositor such as stock GNOME)
the menu is the page's own titlebar, reached over the `app-menu:*` IPC, and
every sender there is a Remote Crew page. The Connection menu is fenced from
remote senders, so its three sharing items (`CONSENT_DIALOG_ITEM_IDS` in
`windows-menu-model.js`) pass for a remote sender only from the focused window:
each only opens a native dialog, and nothing changes until the person clicks
in it. One sharing flow runs at a time; a click while its dialogs are open
opens nothing more.

The hello reply says `running`, `elsewhere` (another process holds the lock;
exit 4, the app does not respawn) or `disabled` (the switch is off: every
active grant is revoked, exit 3). The host polls the switch every
`poll_secs` (`flag.local_switch`, off the loop: a configuration it cannot read
is unknown, not Off, so it revokes nothing and is read again on the next poll);
turned off while running, it revokes everything, makes one
bounded pass over the queued remote revokes and exits 3. Nothing is restored
when it is turned on again. While the host is `disabled` every sharing menu item
is hidden (`menuVisibility`), and the app offers no way to turn the switch on:
that is only Settings > Developer > Feature Previews. The app reads the switch
before every host start through `kirocrew connected-computer preview`, an
asynchronous query (never on the main thread, so no window waits on a cold CLI)
in the data home it hands its gateway, which delegates to `flag.local_enabled`
and `flag.local_switch`, including the edition lock and Shared Crew exclusion;
a launch that starts no host reads it once the same way.
The bounded query starts no desktop host. A host starts only on
`"enabled": true`, the authority that admits new work; `switch` only tells an
Off apart from an unknown read. It answers on, off or unknown: a
failed, timed-out or unparsable query, or a configuration that could not be
read (`switch: null`), is unknown, which starts no host and is never recorded
as an Off (the host reports `unknown`, not `disabled`). With it off or unknown,
no host runs and every sharing menu item stays hidden. A query that reads the
switch off is the Off itself: it revokes every active grant in that data home's
own store and moves its Off generation, which refuses a consent still open,
before it answers (the local Off, needing no network and no keyring; the
controller tells remote gateways when it next runs). Where nothing was ever
written no host ever ran, so it writes nothing. The controller likewise runs
the local Off once for each Off it reads, grants or not. The Off lives in the
data home, never in one app's own storage, so every desktop app on that data
home sees it and no share it ended comes back when sharing is turned on again.
An Off made and undone while nothing read the switch is not seen. stdin EOF (the app quit or died) stops every
connector, releases the lock and keeps every grant (exit 0). A first line that
is not `hello`, or a line past the stream limit, exits 2 and is not respawned.
The app respawns any other exit after 5 s, at most 5 times in a row, and ends
its stdin and then sends SIGTERM 8 s later on quit. Linux, macOS and Windows run
the host (on Windows its stdin is read on a thread, since the app's pipe cannot
be read by the event loop); any other system runs none: the CLI refuses there
and the menu stays hidden. Pinned by
`test_connected_computers_desktop_host.py`,
`website/electron/test/connected-computers-host.test.js` and
`connected-computers-desktop.test.js`.

The Python desktop host also has a consent-only mode, selected by
`consent_only` in its hello; the desktop app selects it for one share asked
for from a local gateway's dashboard (`shareFromDashboard` in
`connected-computers.js`, on a fresh host per share that is never respawned).
Its reply says `consent`, or `disabled` when
the switch is authoritatively off (exit 3). It serves only `describe` and
`share` (any other op answers `consent_only`); besides the app's own
connections it may name the local gateway's registry entry by id (at most
`MAX_INSTANCE_ID` printable characters), and only one reached over SSH. Its
share runs `share_computer` against a controller stand-in that starts and
reconciles nothing: it never takes the controller lock or runs a connector,
and the local gateway that holds the lock starts the grant's connector on its
next reconcile (`RECONCILE_SECS`). It never revokes: a switch turned off while
it runs ends it (exit 3) and the gateway's own Off revokes. Pinned by
`test_connected_computers_desktop_host_consent.py`.

#### Connected computers dashboard

The local sharing card renders failure-derived grant states (`unavailable`,
`refused`, or `disconnected` with a reason) through an inline `ErrorNotice`.
The reason is visible, with an agent hand-off because the row holds no unsaved
draft. Ordinary lifecycle states remain text; state titles reuse the catalog.
Every card here mounts only while the preview is on in this browser. The desktop
shell's consent bridge (`connectedComputersAPI`) exists on Linux when the app runs
a local gateway, whatever the preview; with the preview off the consent-only
host's hello answers `disabled`, so the share is refused
(`connected_computers_disabled`) before any dialog. The keyring is checked at
`describe` time, not from the host's hello.

Every surface renders only while the `mc-preview-connected-computers` preview
flag is on (Settings > Developer > Feature Previews, `FeaturePreviewsSection`),
and the backend still refuses on its own. A 403 whose code is
`connected_computers_disabled` is the only refusal a surface treats as "feature
off" and hides; any other error, an auth refusal included, renders through
`ErrorNotice`.

| Surface | Where | Reads / writes |
|---|---|---|
| `ConnectedComputersCard` | Remote gateway, Settings > Session Environments | `GET .../devices` (10 s poll); Revoke and Remove per row, Remove behind a confirm (a removed computer never re-enrolls). Every action is disabled while one is in flight; a failed one names the computer. Removed rows are not drawn; a repeated name shows its id (B09) |
| `LocalSharingCard` | This computer, Settings > Remote Crew | `GET .../local/grants` (10 s poll); Share per Remote Crew reached over SSH with no active grant; Stop sharing per grant (B07); Turn off all sharing behind a confirm (`POST .../local/off`) |
| Composer environment chip | Every chat | `profiles` rows with `provider: "connected_computer"` carry `connected` and `label_is_shared`; the menu shows the root while online, the id when the name repeats, and "Offline" |

Share makes no HTTP call (`lib/connectedComputers.ts`): the page hands only the
crew's registry id to `window.connectedComputersAPI.share`, and the desktop
shell's consent-only desktop host writes the grant after the native dialog; the
folder and the tools come from that dialog (B02, B13). Without that bridge (a
browser tab, the PWA) the card says sharing needs the desktop app and offers no
Share. A cancelled dialog shares nothing and shows a neutral status, not an
error. Every Share button is disabled while a dialog is open, and the shell
refuses a second share while one is open (`busy`). The share refusal codes
(`not_local`, `connected_computers_disabled`, `protection_unavailable`,
`protection_broken`, `turned_off`, `enrollment_failed`, `unknown_instance`,
`no_consent`) each map to one sentence; any other code (`no_desktop_host`,
`busy`, `connection_changed`, a timeout) is shown with its code. With the local switch off (`enabled: false`) the card offers no
Share but still lists grants with Stop sharing and Off, which only narrow. The
grant's English `state` is mapped to a short label by prefix and kept as the
row's tooltip.

A chat fixed on a connected computer shows a plain locked status (no machine
metrics card) and, when the computer is not connected, a status note beside
it: offline while it is still enrolled (B10), or "no longer connected to this
gateway" when it is revoked or removed and so absent from `profiles` (B12).
The chat stays bound in both cases; the chip never offers another machine.
Pinned by `ConnectedComputersCard.test.tsx`, `LocalSharingCard.test.tsx`,
`SessionEnvironmentChip.connectedComputer.test.tsx` and, for the Feature
previews switch, `ConnectedComputersPreviewToggle.test.tsx`. The desktop shell's
`connected-computers:share` IPC channel takes only the crew id and refuses
any window that is not the local dashboard (`electron/test/ipc-registrar.connected-computers.test.js`).

#### Connected computers behaviors

The picker reserves every configured provider profile id before offering connected
computers. `session_environments.routing._provider_ids_of` enumerates the applied
configuration, including Coder profiles whose URL is cleared and ids shared by
multiple provider lists. A computer with any such id is omitted, just as for a
collision with a visible profile. The connected-computer exclusion runs only
while its preview is enabled. Both the picker GET and the choice PUT use that
same filtered list, so a hidden profile cannot make a computer pick look like
reselecting the stored provider's bare id. No device is renamed or rebound.

Where each scenario is decided, so a change to one seam names the scenario it can break.
Tests: `test/test_connected_computers_session.py` (B10, B12, a crafted start while off),
`test/test_connected_computers_broker.py` (B07, B08, B10, B11, the per-chat and
per-connection channel bounds and bounded stop I/O),
`test/test_connected_computers_admission.py` (disable sweeps during admission),
`test/test_connected_computers_flag.py` (flag-off parity) and
`test/test_connected_computers_routes.py` (route registration loads no connector code).
Additional tests: `test/test_connected_computers_behaviors.py` (B03, B04, B05, B08, B14, old
providers), `test/test_connected_computers_mcp_filter.py` (B14 tools turned off locally),
`test/test_connected_computers_flag_http.py` (crafted requests while off) and
`test/test_connected_computers_flag.py` (flag-off parity).

| Scenario | Decided by |
|---|---|
| B03 work runs only on the chat's computer | `coder.session_launch.prepare_for_session` sends a `connected_computer` choice to `provider.prepare_connected_session` before any profile or config is read; `ConnectedComputerLaunch.dial` opens channels on that one device id; `start_worker` takes a channel kind only (`workspace`, `mcp:<name>`), never an argv or path; built-in file and shell tools are replaced by `@workspace` (`_remote_workspace_agents`); the agent loop and the gateway's own servers stay on the gateway |
| B04 declined approval, no effect | `may_skip_gate` never keeps `@workspace` or `@connected-computer-*` (governance.md); a declined call is never written to the link; recording a worker starts nothing on the computer |
| B05 out of scope | the root is resolved and refused at consent (`root_policy`), including a root that holds or is inside the running `kiro_crew` package, the Python install or the folder the interpreter is started from (a Homebrew `bin` link), whose code runs unconfined; it is re-resolved before every confined start (`Connector._open`), and a root that is now a symlink or whose real path differs from the stored one is refused (SEL `root_changed`) before anything is bound; the plan then reads that folder's identity through a no-follow walk of the stored path, and the child's first step, inside the sandbox, runs the command only when the folder mounted at the root has that identity (`confinement._checked_root`); the read-only runtime binds are mounted after the writable root so they stay read-only; the tool server resolves every path through symlinks and refuses one outside the root (`remote_session/workspace_tools.Workspace.resolve`: reads, writes and `cwd`); every child, the workspace tools and each exposed MCP server, is spawned through the plan on the granted root (`Connector._open`), whose sandbox makes only the root and a scratch folder writable and keeps descendants inside it (bwrap `--unshare-pid --die-with-parent --new-session`) |
| B08 loss | a lost or ended link closes the bridge and stops the tool server, refuses later writes and never redials (`ChannelLink`); nothing is retried, resent or fabricated. The chat stays bound, so a start on an offline computer is refused, never moved. A runtime's close and end-watcher end only the relays it attached (`ConnectedComputerLaunch.own_relays`, captured at attach and at registration, closed by `close_relays`), so a runtime that dies after a respawn attached new relays to the same launch never closes the respawn's |
| Files, Git, health and terminal panels | the dashboard has no channel of its own to the computer: `session_browse._resolve` refuses a row recorded `connected_computer` with `ConnectedComputerOnly` before any config or Coder lookup, answered 409 `connected_computer` (the terminal parks as on the wrong machine), and `RemoteFilesPanel` shows a neutral notice for such a placement instead of browsing |
| B14 exposed MCP | mcp.md § Servers a connected computer exposes: ticked stdio servers only, the agent's own grants decide, every call meets the gate; a tool turned off in the computer's own MCP config (`disabledTools`) is snapshotted into the grant and kept off by the connector on the computer (`mcp_filter.ToolFilter`: the call gets a tool error and never reaches the server, the tool is trimmed from `tools/list`; an entry matches exactly or, with `*`/`?`, as a glob, as kiro-cli reads it, mcp.md), so the server is shared with its other tools rather than refused. Each start re-reads the local MCP config (`local_mcp.live_limits`), which only narrows: a tool turned off since joins the list, and a server removed, turned off or no longer exposable does not start |
| Flag off | config.md § Connected computers: enrollment, connector access and new computer choices remain unavailable; a chat already placed on a connected computer runs on this server when Session Environments or the preview is off. The picker offers no computer, so a crafted choice is an unknown profile; narrowing (revoke, remove, Off) still works |

Old providers are unchanged except where named: Coder and VM sessions send the same
`mcpServers`, wording and one relay token (`extra_servers` and `notice` are absent for
them); `CHOICE_PROVIDERS` only gains `connected_computer`; while the preview is on, a
person's own MCP server whose name starts `connected-computer-` loses auto-approve on every session
(mcp.md), and with it off that server keeps the answer it had before. In the chat's trust
mode a connected computer's tools run without asking, as every tool does in that mode; the
sensitive-path and denied-command floors still judge `@workspace` calls as the built-ins
they replace (governance.md § Path matcher). Linux and macOS confine every child
natively; Windows has no OS sandbox by owner decision and says so at consent; any
other system refuses with a plain reason (B06).

With Session Environments or the connected-computers preview off, a chat placed
on a connected computer runs on this server as before. The developer-flag early
returns in runtime startup, placement GET, eager prewarm, and the local file and
terminal guards match the ordinary Session Environments behavior. With developer
mode off, no choice store is read. With developer mode on but the preview off,
`SessionEnvironmentChoices.resolve_choice` treats a computer row or its typed
marker as local; inheritance returns no remote placement without rewriting the
stored computer binding. Re-enabling both switches restores that saved choice.

Alongside the empty legacy marker under `bound/`, each computer binding writes an
empty `<session-hash>.connected_computer` marker atomically before its row. With
both switches on, this marker preserves a computer's placement when its row is
missing or unreadable, including a continuing child's lost row during inheritance.
With the preview off it identifies the computer without reading a damaged store,
so that chat can still run locally without changing other providers' handling of
unreadable choices. It does not authorize a remote start or prove an attachment.
Clearing and pruning remove both markers only after the row write succeeds;
rebinding to another provider removes the typed marker after the new row is durable.
No marker migration runs at boot.

With both switches on, a computer-bound chat bypasses local warm pools and eager
prewarm, and its start uses the computer's tool servers. Files/Git/health/save and
remote terminal panels retain `ConnectedComputerOnly` only for that active remote
placement. With either switch off, local prewarm, runtime startup, local files and
local terminals follow the server-local placement. A remote-only panel can still
report that the chat is local, just as for any local chat.

The config watcher's hook
returns before scheduling anything, gateway shutdown finds nothing to close, the
environment picker reads only the switch, the device list refuses (403), and the
shared remote-workspace start builds the same `mcpServers`, wording and close as
before. The connector socket path answers exactly as a path no route serves, for
an unauthenticated and an authenticated caller alike: its token-auth exemption
(`token_auth_paths._exact_method_bypass`) holds only while the preview is on in the
live configuration, so off it meets the dashboard gate (403 `Token required` without
a credential), and its route, registered for every method, raises the router's own
404 (`remote_routes.api_connector_connect`). aiohttp routes are frozen at boot, so
the route itself stays registered. The routes are registered on every gateway, but registering them
(`remote_routes.register_all`) imports only the switch: the socket handler
(`ws_route`), broker, registry, vault and credential code load on the first request
that needs them (`test/test_connected_computers_routes.py`).

### Binding a session

A session runs remotely only when the owner binds it through
`PUT /api/chat/slots/{slot}/environment` (owner-only; `{"profile": id}` binds,
`null` clears). The choice is stored per session key in an owner-only
session-choices file under the data home's Coder directory and applies at the
next runtime start; a running runtime never moves. Startup skips placement
reads only when both configuration and the choices file are absent. Once the
session has a message the choice is locked unless its remote workspace was
never created (`GET` reports `locked`; a changing `PUT` answers 409
`environment_locked`), and the composer chip (`SessionEnvironmentChip`) becomes
a status. A changed choice arms the slot's deferred reset; only a choice back to
this machine prewarms. `session_environments.default_profile` binds a new owner
dashboard chat (`apply_default_environment`, only while it has no choice and no
messages; any failure leaves it local); scheduled jobs, channels and peer chats
are untouched. A bound session bypasses the warm pool, whose children are local
engines (`kirocrew.session.pool.decision` outcome `bypass_remote_environment`).

Preparing reserves a row in the Coder ownership registry before any compute
exists (a non-empty `deployment_id` is required and never retargeted; rows of
another deployment are left alone), then finds, creates (with an auto-stop) or
starts the workspace with the gateway's `coder login`, adopting it only when
its owner, template and uuid match. A workspace deleted outside Kiro Crew is
never silently recreated. Every failure raises `SessionEnvironmentUnavailable`;
an unreadable choice record, or a bound session whose profile is gone, is
refused, so a bound session never falls back to the gateway machine. When a
session with history gets a new workspace (`PreparedRemoteSession.created`),
`mark_workspace_recreated` makes the next `[PROJECT]` rail say once that it is
empty. The per-message context names the guest directory instead of the
gateway project (`remember_remote_workspace`), and
`ResourceStatus.context_line(remote=True, workspace_memory=...)` judges each
machine on its own reading in `[RESOURCES]`. A tight gateway, which runs the
engine and its subagents, only flags sub-agent waves. The workspace's memory is
the last `session_health` reading (`remember_remote_memory`), read from cache
and refreshed in the background at most once a minute per session whatever the
read found, and never while the `[RESOURCES]` line is switched off
(`refresh_remote_memory_soon`) on the gateway loop `remember_remote_workspace`
recorded, through the health read the session's provider registered
(`register_remote_health`; Coder registers `session_health` when it prepares the
session, and a session with none is never read; the read belongs to the session's
placement, so a runtime's end, including a resume respawn that registers none,
keeps it and only a session switched back to local or a finished subagent drops it;
when the table is full a session with no live runtime is evicted first), so a turn never waits on the
remote machine and a stopped one is
never woken. A reading older than five minutes is ignored. A workspace is tight
when its free memory is at or below the smaller of the gateway's pressure floor
and a quarter of its own total, so a small idle workspace is not. A tight workspace
gets the "targeted tests, serialize builds" advice, a healthy one reports its
free memory, an unmeasured one says so, and the line is silent when both
machines are clear.

A subagent of a remote session inherits its environment:
`inherit_environment_for_subagent` writes the child's choice with a `parent`
owner key resolved to the root session, and `prepare_for_session` reuses the
owner's workspace. The child takes the dedicated-process arm with its own
worker and fence; an unreadable choice or a malformed `parent` refuses the run.
Its spawn owes only the local engine's reserve ([subagent](subagent.md)).

### Start progress

A first start can take minutes, so `session_environment.report_start_stage`
records `checking`, `provisioning` (only when compute is created or started),
`connecting` and `starting_agent`, plus `entered` (stages so far) and
`reconnect` (this gateway already had the session attached). The record is in
memory, bounded, and cleared in the `finally` of
`AcpProvider._start_kiro_runtime`. `GET /api/chat/slots/{slot}/environment`
returns it as `starting`; the chip polls once a second only while a turn runs.
A turn start reads the record once: it joins a read already in flight (enabling
the query starts one for a stale record) rather than cancelling it and sending
the same request again.
The setup card shows every stage before the current one as done, and appears
only for a first connection or a restart that enters `provisioning`. Coder
lifecycle calls run under the Coder client's output and timeout bounds, not the
64 KB guest-command bound.

### Archive, retention and shutdown

Archiving a session (tab close, session control's close, the idle sweep) calls
`coder/retention.schedule_archived` as a background task that never delays or
fails the close. `warn_unsaved_work` first reads `git status` in each running
workspace within `UNSAVED_CHECK_SECS` and publishes one `system.agent` notice
naming unsaved work. A status the guest cut at its read cap (`truncated`) has
its partial last record dropped and its file count worded "at least N". The
workspace is then stopped and stamped
`deletion_due_at` = now + `ARCHIVED_RETENTION_DAYS` (7, fixed: a stopped workspace
still holds its disk). Reopening before
the deadline clears the stamp: a History resume awaits `retention.keep_reopened`
before it publishes the tab (`retention.resume_check` for Coder, `reopen_session`
for a sprite or boxd machine, which identity-checks the live VM first and leaves a
same-name replacement alone). A cancellation that fails refuses the resume with
`reopen_retention_failed` (503, retryable); so does a reopen whose registry
write fails (only a replacement VM under the recorded name is left alone and
not kept). A resume refused after the
cancellation archives the still-closed session again; a refused revive of a
session that was never closed archives nothing. `prepare` runs the check
again and restarts the same workspace. `retention.run_sweeper` (every minute, first pass
30 s after boot) runs `sweep_due`: a due row is flipped to `deleting` under the
registry lock (`begin_deletion`, the critical section `cancel_deletion` also
takes), its owner, template and uuid are proven, the workspace is deleted, and
only then is the row dropped. A failed delete retries next pass, a reopen while
`deleting` is refused with "try again in a minute", and a later reopen
provisions a fresh workspace. Unstamped rows are left to Coder's auto-stop.

On a graceful shutdown with `session_environments.stop_on_shutdown` on (the
default), `_shutdown_and_exit` runs `retention.stop_for_shutdown` under
`SHUTDOWN_STOP_SECS` (8 s, inside the 10 s graceful budget so the hard-exit
cleanup and audit flush still run before SIGKILL), never raising: it stops every running
registry-owned workspace except stop-destroys-compute ones and stamps nothing.
That covers rows whose profile was since removed, so the settings card shows the
stored switch as it is and keeps an "on" switch usable with no profile left.
Without one, the worker's orphan timeout (above the link lease, so a restart
reconnects first) and the Coder deadline, which only the gateway extends, stop
the guest. Retention deletion needs a running gateway; a stopped workspace keeps
billing for storage meanwhile.

After a disconnect the in-flight turn is lost until the user presses Resume;
pending approvals are dropped and their commands never ran remotely. An active
`run_command` dies with its process group when the guest worker retires or
orphans; detached background processes are not tracked. The next message
reconnects to the same workspace.

### Sprites and boxd: one persistent VM per session

Fly.io Sprites profiles (`session_environments.sprites_profiles`) and boxd
profiles (`session_environments.boxd_profiles`) give each session its own VM
that keeps its disk when idle. A choice row records the resolved provider beside
its profile id; `session_environments/routing.py` (`profile_provider`) derives
the provider from the id for `prepare_for_session`, `session_browse` and the
dashboard (legacy rows are tagged `coder`). `prepare_for_session` refuses a row
whose recorded provider
is neither `coder` nor the one the id now names, so a removed profile whose id
another provider reuses never moves the session onto a fresh VM. A `coder` row
whose session already owns a Coder workspace row is refused the same way, so
an archived workspace never stays due for deletion behind a moved session. An id in more
than one provider list is unavailable at launch and omitted from the picker.
The start gate counts Sprites and boxd profiles as configuration beside the
Coder URL and profiles. Unlike a Coder profile, a Sprites or boxd profile may
leave `workdir` blank: each start reads the machine's login home (`$HOME`, which
must be absolute) and records it on the session's row (`SessionResource.home`),
which the session, Files and the terminal then use.

The provider-neutral `session_environments/` package holds what more than one
provider shares, so `coder/` keeps only Coder's own code: `routing.py` (the
provider table, the cross-provider id rule and the guard above), the VM branches
of browse and retention (`browse.py`, `retention.py`), and `persistent_vm.py`.
A test keeps `sprites_session` and `boxd_session` from importing any of it from
`coder/`. Both providers share `persistent_vm.py`: `SessionResourceRegistry` (one file per
provider under the data home, fail-closed on a corrupt or unknown-version file,
reading only declared row fields, written atomically under a blocking
cross-process lock, so every call runs through `asyncio.to_thread`) and
`PersistentVmEnvironments`, which owns when a VM is created, kept or deleted:

- `prepare` bumps the owner's `retention.session_lifecycle` generation and runs
  under its lock, as the Coder path does. `check_ready` (a Sprites token in the
  vault, the boxd CLI installed) runs before anything is reserved.
- A name (`kirocrew-` or `kc-` plus 16 random hex digits) and its row are
  written BEFORE the create call, so a failed create is reclaimed immediately or
  by a later prepare or archive; cleanup reads the live VM first. The returned
  provider id is recorded, and a VM answering under the name with another id is
  refused, never adopted. The row records the Sprites `token_secret`, so a
  sprite whose profile was removed is still deleted when due. The retention task
  starts when either registry exists, even with no profiles or Coder URL (an
  off-loop probe; a metadata failure keeps maintenance enabled, and live config
  is rechecked after it), so archived-row sweeps and boxd shutdown hibernation
  survive profile removal. A VM deleted outside Kiro Crew is replaced under a
  new name (`created`).
- `retention._archive` archives Sprites and boxd VMs inside the same lifecycle
  lock and generation check: the row is stamped due in `ARCHIVED_RETENTION_DAYS`
  before any remote call. boxd arms its own `delete-after` timer for the same
  days and hibernates the machine; a sprite goes cold
  on its own. Live identity is checked before arming a timer and before
  deletion, so a same-name replacement is never touched. A reopen before the
  deadline clears the stamp (and boxd's timer): a History resume does so at once
  (`retention.schedule_reopened`, under the lifecycle lock, superseding a queued
  archive, creating and waking nothing), and `prepare` again on the next start.
  A failed boxd undo keeps the stamp so that start retries it.
- `retention.sweep_once` runs `PersistentVmEnvironments.sweep_due` for both
  providers before the Coder sweep, with or without a Coder URL; it is
  registry-only while nothing is due and re-reads each due row under the
  session's lifecycle lock before deleting. One provider's failure is logged
  once per distinct message and never stops the other.
- `stop_for_shutdown` hibernates every boxd machine (rows untouched); sprites
  need no call.
- The environment health card and the unsaved-work check resolve the session
  with `wake=False`: a VM whose live record is not `running` (a cold or warm
  sprite, a hibernated boxd machine) reports `stopped` with no exec, since an
  exec would wake it. The Files panel and terminal are explicit requests and
  may wake one.

Sprites is reached through its API alone (`sprites_session/client.py`): the
token is read from the vault per call by the profile's `token_secret`, sent only
as the `Authorization` header, and never framed, logged or passed to the sprite.
`SpritesShell.run` is one non-TTY exec WebSocket with the worker secret on
stdin, and `SpritesWorkerLaunch.dial` opens the proxy WebSocket to the worker's
`127.0.0.1` port, so `RemoteWorkerLaunch`, the workspace relay and the git proxy
run unchanged. A sprite is created with URL auth `sprite`, never `public`. The
dashboard terminal runs `sprites_session.terminal` as its PTY child
(`bridge_argv` takes only a minted sprite name, its recorded id and a secret
name; the bridge re-checks that id under the token it loads) on a POSIX
gateway. boxd uses the gateway's own `boxd auth login`; a one-way fingerprint
of `boxd auth --json` (account and active org) is recorded per machine, so a
lookup miss under another account or org is refused, never read as a deletion,
and so is a miss after which the account read differently than before it.
The fingerprint (Sprites: of the token) is saved with the reservation before
the create, and the create refuses under any other one, so a create cut short
before its record is bound still names the account its machine lives in.
`boxd machine exec <m> -- sh -c <cmd>` streams stdin and stdout and returns the
remote exit code like `coder ssh`, so `BoxdShell` drops into the unchanged
launch, and the terminal is `boxd machine exec --tty <m>` changing into the
session's working folder before it starts a login shell. Machine names are
validated before any argv is built. The Files and terminal views look the VM up
(`GET /v1/sprites/{name}`, `boxd machine get`) and never create one. The
Settings card stores a Sprites token through a masked field straight into the
vault (`POST /api/secrets`) and never deletes vault entries; a failed vault
listing renders `ErrorNotice` with a Retry that preserves drafts.

### Dashboard views

Views that read the gateway's project switch on `useSlotRemoteEnvironment`:
the composer drops the project chip, the Git view renders `RemoteGitPanel`
(below), and the Files
tab renders `RemoteFilesPanel`. It reads through
`GET /api/chat/slots/{slot}/environment/browse?op=list|read&path=`
(owner-only; `coder.session_browse` runs `workspace_tools.py --browse` with the
request on stdin and the tools' confinement and caps) and saves through
`PUT /api/chat/slots/{slot}/environment/file` `{path, content, expected}`
(owner-only, SEL-audited, the separate `--write` mode). A save whose `expected`
differs from the file answers 409 `file_changed`, a truncated or binary read is not
offered for saving, a stopped workspace answers 409 `workspace_stopped`, and
outdated guest files are reinstalled once before a retry: a guest lacking the
mode, or one that answers a browse op with `op must be …`. The Git view becomes
`RemoteGitPanel`: the branch (plain text titled read-only) and its unpushed
and unpulled commit counts as plain muted text titled as read-only counts, one
coloured status letter per file (`??` shown as `?`, each titled
with what happened to the file), a per-file HEAD-to-worktree diff opened directly
under its row, with a notice when the bodies exceed a combined 256 KB,
and the last 50 commits, from the dashboard browse ops
`git_status|git_log|git_diff`. The gateway asks the guest for `git_bodies` for a
diff; a guest that does not know that op is reinstalled once, never asked for a
patch of raw content. `git_log` sends each commit's date as unix
seconds (`%at`), which the panel formats in the reader's language as the local
Git panel does; a value no date can hold is shown as sent. The panel's "Ask the agent" links stage a draft in the chat
composer, titled to say nothing is sent until the user sends it. The git ops'
output and error text pass the shared credential and exfiltration-URL redactor
at the gateway; status and log preserve NUL records and newlines (withholding
record bodies if a multiline match consumes newlines; a status record keeps its
`XY ` code and only its name is masked), while archive-warning
counts read the raw guest status. Status arrives as NUL porcelain; newline
records from older guest files are read too. For `git_diff`, the guest reads the
HEAD blob with `ls-tree` and `cat-file` and the worktree file directly. A renamed
row (`R`) sends its old path as `from`; the guest reads the HEAD side there,
confined like the path itself, and names it `old_path` (a `from` that HEAD does
not hold is ignored), so the gateway writes git's `rename from` and
`rename to` lines and diffs the two bodies; it writes no `similarity index`,
since it does not reproduce git's score. A copy (`C`) diffs
as a new file. The guest also returns `old_mode` (the HEAD entry's) and
`new_mode` (from `lstat`: `100755` when the owner execute bit is set, `100644`
otherwise, `120000` for a symlink, `160000` for a gitlink), taking the index
entry's mode (HEAD's when the index lacks the path) where `core.fileMode` or
`core.symlinks` is false, as git does; an absent side's
mode is null. The gateway writes `old mode`/`new mode`, `new file mode` or
`deleted file mode` after `diff --git`, so a mode-only change or a pure rename is
a header-only patch, never an empty diff. A missing
side is absent, an unborn HEAD is empty, and directories and paths missing on
both sides fail. Gitlinks use `Subproject commit <sha>` bodies from the
superproject's `--submodule=short` diff with `--ignore-submodules=dirty`, without
running inside a submodule (the raw format reports an all-zero new id for an
unstaged gitlink). Only the synthetic commit line is retained, never its patch.
That diff runs only for a worktree directory or a removed gitlink: a gitlink
replaced by a regular file or symlink keeps its synthetic HEAD body and reads the
replacement with the bounded worktree read, so no unbounded git output is buffered.
A gitlink whose index entry was replaced by files under the path is refused as a
directory before that diff runs, and every body read, the index listing and the
submodule summary included, is streamed to `MAX_READ_BYTES + 1` bytes.
The path's parent is confined; a symlink's body is its link text,
even when it names a file outside the workdir. NUL in either body's first 8000
bytes yields a binary notice without bodies, and so do differing bodies that are
not valid UTF-8, whose replacement characters could otherwise make them read as
equal text. HEAD blobs are streamed with at most
`MAX_READ_BYTES + 1` bytes retained; reaching that bound stops the read, and a
timeout keeps the same 30-second cleanup as the other Git reads. Every Git read
runs under coreutils `timeout`, as `run_command` does, so the stop reaches the
read's whole process group; a Git read never signals the group itself (only an
unwound `run_command` does). The status
and history reads are streamed to the same bound, so one huge commit subject or
untracked list is never buffered whole. When `timeout` is present but `git` is
not, the read still reports "git is not installed".
The worktree read has the same bound. When the two bodies together exceed
`MAX_READ_BYTES`, the guest sets `truncated` and sends no body, only `git`, the
path, the modes and any `old_path`. The gateway builds no hunks for a truncated
reply, whatever bodies it carries: it returns `truncated` with only the
`diff --git` and extended header lines (mode, rename, new or deleted file) when
there are any, and otherwise empty output, which the panel shows as its cut-off
notice with the link to ask the agent for the full diff. Regular worktree CRLF
endings are converted to LF when `check-attr text eol` or `core.autocrlf` enables
Git's text conversion: explicit `-text` wins, while `text=auto` and automatic
conversion require a NUL-free body and, as git's `has_crlf_in_index` does, an
index blob that is not text with CRLF (HEAD stays the old side; the index blob
is read, bounded, only when a staged change makes it differ from HEAD's).
Attribute/config reads use the same guarded
Git prefix and never run filter drivers. Truncation is recorded before newline
normalization, so reducing CRLF bytes cannot hide an incomplete read.
Before whole-body redaction, the gateway withholds every line from an unmatched
PEM `BEGIN` marker through the body's end, using one credential tag per line and
preserving the final-newline state. Any indentation and label are covered; only
a later `END` of the same label closes a block. This applies to both bodies of
every complete read: the shared redactor masks a footerless key only through
unindented base64 lines, so an indented key with no `END` would otherwise show.
Complete blocks still pass through the normal whole-body redactor.
The gateway redacts each entire returned body and the path with
`redact_via_context` BEFORE building the patch. The hunks are git's own:
`git_no_index_diff.no_index_diff` runs `git diff --no-index` over the two masked
bodies in a private temp dir, the same spawn and argv the file panel's
`/api/file-diff` uses, and the gateway keeps only the lines from the first
`@@`, under its own header. A CR inside a line stays in it. Git output with
no `@@` but a `Binary files` line shows as binary; a git diff past its 10 s
timeout (a hard bound on Windows too: the spawn goes through
`platform_compat.run_killing_tree_on_timeout`, which ends git's whole
tree) returns the same cut-off reply as an over-cap file (header only,
`truncated`), and any other failure is `git_failed` with no patch.
Identical masked bodies with no mode change or
rename yield an empty diff;
raw bodies and guest patches never reach the dashboard. All of it is
fixed-argv read-only git in the guest's own checkout, with `core.fsmonitor`,
the pager, external diff, textconv and `log.showSignature` disabled, and every
filter driver the repository configures blanked for the read (a driver name
that cannot be given to `-c` stops the read as `git_failed`); status and the
gitlink short diff pass `--ignore-submodules=dirty`, so git never runs inside a
submodule, whose own config could name filters too. Lazy object fetches are disabled
with `--no-lazy-fetch` and `GIT_NO_LAZY_FETCH=1`; a missing object fails as
`git_failed`. Git lacking the flag (before 2.44, which also ignores the
variable) runs a config-only probe for an `extensions.partialClone`,
`remote.*.promisor` or `remote.*.partialclonefilter` key (any value counts; a
failed probe refuses every read). With none, every read runs as usual. With one,
`git_bodies` reports that git 2.44 or later is needed, since a HEAD body is a
blob the clone may lack; `git_status` (with `--no-renames`, because only inexact
rename detection reads blobs) and `git_log` (commits only) still run, with
`GIT_ALLOW_PROTOCOL` empty, so a lazy fetch's `git fetch` is refused before any
transport starts and a read that needs a missing object, such as a treeless
clone's missing HEAD tree, fails as `git_failed` instead of fetching.
It reads only the local repository, so it needs no gateway git login and implies no
private-remote access, which the `strict` tier withholds. A terminal opened
from a remote chat carries `remote_slot` and opens
`coder ssh --disable-autostart <workspace>`, or closes the socket with a coded
error (`terminal_wrong_machine`, or `terminal_placement_unavailable` while the
chat's placement cannot be read) rather than opening a local shell.

Once a remote session is fixed, its chip opens `EnvironmentHealthCard` on hover
(or focus and click): workspace name, guest directory, state, CPU cores and
architecture, load averages, memory and disk meters, and uptime. It reads
`GET /api/chat/slots/{slot}/environment/health` (owner-only), which runs the
browse mode's read-only `stats` op (no environment, process list or paths),
polling every 15 seconds only while the card is open. A guest whose files
predate `stats` answers with an unknown-op error, so `session_health` installs
the current worker files once and asks again. Its header says it is a read-only
status. An unavailable read leads with a plain "isn't responding" title over
the guest's own reason, kept for the agent hand-off; an oversized or
undecodable memory sample is omitted rather than published partially; in a
container workspace the cgroup memory limit and CPU quota replace the host
node's figures when they are lower, usage being the working set without
reclaimable page cache, and the node's load average and uptime are left out; a
stopped workspace reports `state: stopped` and is never started to be measured.

### Provider requirements

Every provider meets these before a session is offered on it. A worker serves
one owner. The gateway holds a heartbeat-renewed lease, so a worker that misses
it is lost, not slow. A lost worker never loses the conversation: the gateway
restores it on a fresh worker with `session/load`. A retiring worker accepts no
new turns, ends the turn in flight, reports release and exits. Teardown is
idempotent, deletes only resources whose ownership record the gateway wrote,
and never stops a shared parent resource another session still uses.

CLI failures report the exit code and operation timing, never stderr, which is
drained unretained because remote commands can print unlabelled credentials.
Stdout and stderr are capped while reading, timeout and cancellation kill the
process tree, and structured stdout is validated per operation.

### Spawn audit boundary

The Coder lifecycle and transport children run on the gateway with fixed argv
from saved configuration and validated registry names; guest commands are
quoted remote arguments with payloads on stdin. They need the host login, so
each has a justified entry in `test/test_spawn_audit.py` instead of the agent
sandbox. The guest-script rule covers only execution inside the guest
(`worker.run`, `workspace_tools.run_command` and `_run_grouped`, which runs
the browse git reads; none can import the gateway sandbox), never a gateway
CLI reaching a guest; gateway-side agent-influenced commands use the sandbox
chokepoint. The two `main` entries are in-process `asyncio.run`. No
directory-wide exemption exists.
The boxd lifecycle CLI is a gateway spawn with fixed machine verbs, validated
gateway-created names, saved snapshot/CPU settings and a validated retention
duration, no local shell or agent-selected cwd, and stdin closed; it needs the
host login. The Sprites terminal's bridge argv runs isolated Python with `-P`
so the terminal's working directory cannot shadow the standard library.

The gateway's Git credential and readiness CLI calls also have individual audit
entries: their verbs and host names come from the fixed credential-source and
host tables, never guest argv. Every CLI and Git helper executable passes
`github_runner.validate_provider_executable(require_protected=True)` off-loop:
user-writable installs and overrides are refused, even outside a project. Children
receive a minimal environment with a trusted system PATH, no interpreter injection,
and a non-project cwd. Git helper discovery uses protected Git in its installation
directory and stops repository discovery there. Global/system config is read only
as data: fixed helper selectors (`store`, `cache`, `osxkeychain`, `manager`,
`manager-core`, `libsecret`, `wincred`, or the exact `gh auth git-credential` shape)
are rebuilt with protected absolute executables, found in Git's exec-path or, for a
helper installed outside it (Git Credential Manager in `/usr/local/bin`), in the
trusted system directories. Shell snippets, configured paths
and extra arguments are not executed. `store` and `cache` run only Git's `get`
action against their default locations, never a write. Host-scoped keys and helper
resets are retained and passed to `credential fill` as `GIT_CONFIG_KEY_n` /
`GIT_CONFIG_VALUE_n` pairs, never as `-c key=value` text (a free-text subsection
can hold `=`, which git would split at; a key holding `=` or a control character
is skipped). `credential fill` reads only that synthesized configuration,
with the original global/system files disabled, preventing a config swap from
changing what executes. A host with no usable protected helper fails to authenticate;
readiness still discards every output stream without reading a secret.
Known limitation: the helper is asked per host, with no repository path, so a
helper set for one path under a host (`credential.https://dev.azure.com/<org>.helper`)
is not matched; a helper set for the host (`credential.https://dev.azure.com.helper`
or `credential.helper`) is. In that case the host is not lent (its git uses the
workspace's own login), and the refusal and the gateway log name the setting to use.
On a Windows gateway the same validated helpers are run without git's shell:
git runs every helper through `sh -c`, and Git for Windows keeps `sh` in its own
`usr\bin`, which is not on the trusted `PATH`. `_fill_directly` runs each
helper's validated executable with `get`, in git's config order, honouring an
empty value's list reset and the host-scoped keys `credential.https://<host>.helper`
(`_helper_applies`), and speaks the helper protocol itself: a user name one helper
returns goes to the next, an expired password is dropped, `quit` stops. The secret
is read from the helper's stdout pipe only; it is in no argv, environment or
file. Git Credential Manager, which Git for Windows ships in its prefix's `bin`
(`mingw64\bin`, `ucrt64\bin`), is a candidate there under the same
protected-install walk: the folder of the trusted git (often the `cmd\git.exe`
redirector) and the `bin` beside `git --exec-path`'s `libexec\git-core` are
both searched. A
lookup that times out or is cancelled kills the CLI's whole process tree (`az` is
`az.cmd`). The relay token file gets an owner-only, inheritance-protected DACL
(Owner Rights and the gateway user's SID), read back before the token is
written; otherwise the file is removed and the launch fails.
A Windows gateway that cannot read its own SID or load the security-descriptor
API lends nothing (`lending_unverifiable`): the lend list is empty,
`host_credential` and the git-helper source refuse with `WINDOWS_LENDING_UNVERIFIED`,
a push is refused whole (audited as `windows-unverified`), and readiness reports
`unsupported`, which the card states in one line. With remote workspace paths
matched as POSIX on any gateway, a remote workspace starts on a Windows
gateway too, so lending works there end to end: workspace, guest proxy, gateway
lookup and lent login.

### Template contract

A Coder template for remote sessions provides a pinned image and architecture,
an unprivileged user with a writable home and workspace root, the same
workspace across starts, the Coder agent, Python 3 and a POSIX shell, no
gateway, model, Git or storage credential, and outbound access with no public
ingress. Its storage must survive a stop unless the profile sets
`compute_survives_stop: false` (such as MicroVM): neither archive nor
`stop_for_shutdown` stops that workspace, and the unsaved-work notice says its
files go when the compute stops. `retention.compute_survives_stop` reads the
flag from the bound profile when it still names the template, else from every
profile on that template; no match reads `false`. Without systemd the
`setsid`/`nohup` worker fallback may not survive Coder's SSH session cleanup.

### Kiro Cloud Sessions (removed)

Kiro Cloud Sessions, the provider that ran a whole session in a Kiro cloud
sandbox through Kiro Agent, was removed. `session_environments.kiro_cloud_profiles`
is a retired key (`config.session_environments.RETIRED_SECTION_KEYS`): the loader
ignores it, a whole-section write accepts it and drops it, and it has no leaf
path or change-card class, so no write stores a profile. A saved
`default_profile` naming one of those profiles, and no active one, loads as
`""`, so new chats run on this machine and Settings shows that. The first write to the section removes
the retired list and sets such a default to `""` (`core_config_patch._drop_retired_keys`),
so it never comes to name an active profile that later reuses the id. Naming it
as the default again is an explicit choice, refused like any unknown id unless
an active profile has it.

A choice row an older build tagged `kiro_cloud` still reads
(`session_launch.REMOVED_KIRO_CLOUD_PROVIDER_ID`) and is never written
(`SessionEnvironmentChoices.set` takes `CHOICE_PROVIDERS` only). Its start, file
browse, health and terminal refuse with `KIRO_CLOUD_REMOVED` ("Kiro Cloud
Sessions were removed; start a new chat") before any profile lookup (browse and
health as 502 `unavailable`; the terminal parks as `terminal_wrong_machine`), so an id
another provider now uses never moves it. The choice lock keeps it fixed once
it has messages, since its conversation lives in Kiro's cloud. A subagent of
such a chat inherits the row (no cloud session id is carried) and is refused
the same way. Kiro Crew deletes no sandbox those chats left; they stay under
Kiro's own retention. Transcript rows such chats wrote with `meta.kind`
`cloud_session_replayed` or `cloud_session_replaced` render as the generic
error card with their stored text. `capabilities.kiro_cloud_sessions` stays in
the governance catalog as inert data (see governance.md).

The `session_request` harness seam is answered by every host the backend table
serves by returning the request and agent unchanged, except that ordinary KAS
adds `_meta.kiro.modeId` to a `session/new`, naming its first injected agent or
the start agent it registers beside one that declares MCP servers
([agent-host-contract](agent-host-contract.md) §1, selection row), and codex adds
`_meta.mcpStartupAwaitTimeoutMs` to a `session/new` or `session/resume` that
carries MCP servers, so codex-acp answers only once each is ready or failed
(capped below the `session/new` floor): without it codex gives MCP startup about
one second at the first turn, and a gateway stub still starting then is offered
on none of that turn's tools. codex-acp ignores the key on `session/load`, which
is why codex restores with `session/resume` (`ACP_BACKENDS_RESUME_WITHOUT_LOAD`);
`load_session` asks the seam inside its KAS branch and, for every other host,
once the request is built.

## Essential-context delivery contract

Application code imports `ContextPromptProvider`, `ContextStreamEvent` and
`context_provider_of` through `kiro_crew.agent_sdk`, never through the provider
or ACP packages. The SDK driver admits real provider classes without evaluating
dynamic proxy attributes. Event protocols expose only the read-only evidence the
receipt needs; the receipt stream preserves the caller's concrete event type.

`kiro_crew.agent_sdk.drivers.acp.projected_session_mcp_servers(agent, *, work_dir=None)`
is a synchronous driver helper for the deterministic workflow test scenario,
not a top-level SDK export. It returns the existing filtered list of dictionaries
and preserves resolver errors; async callers offload it. Projection itself neither
authenticates the caller nor starts a server. Ordinary provider capability checks
and authenticated transport remain responsible for admission; canonical execution
records supply memory routing.

A caller holding its normal session lease supplies the actual `LLMProvider` as
`context_provider=provider` to `ContextBuilder.build_message`, together with the
trusted `session_key`, resolved `memory_store`, execution `agent`, project and
scope flags. The builder validates and renders a complete snapshot and stages it
in `provider.essential_delivery`; building or previewing is never acknowledgment.
Previews omit `context_provider`. Shared-runtime callers pass their own project
explicitly, rather than inferring a per-session cwd from the shared runtime.

The returned prompt remains complete and may undergo the caller's normal prefix
transforms. Send it through `provider.stream(prompt)` or `stream_and_collect`.
No caller-side acknowledgment call is needed. ACP implementations match the exact
staged envelope, remove it only when the same scope/content is acknowledged in
that native conversation, and acknowledge only a raw successful end-turn after
non-control output or tool activity, or a cancel after such output on a harness
that keeps a cancelled turn (below). Empty, synthetic, failed and other cancelled
attempts cannot commit a receipt. Closing a stream after its genuine terminal is
supported; closing earlier invalidates the receipt. Compaction, conversation
clear, agent switch and client/process replacement invalidate prior evidence,
including an in-flight candidate. `kiro_crew.agent_sdk` names every invalidating
observation (`CONTEXT_EVENT_COMPACTION`, `CONTEXT_EVENT_CLEAR`,
`CONTEXT_EVENT_AGENT_CHANGED`; the set is `essential_delivery
.RECEIPT_INVALIDATING_EVENTS`). Both ACP providers also invalidate BEFORE
dispatching a history-discarding slash command (`/compact` and `/clear`, the
`RECEIPT_RESETTING_COMMANDS` set, applied through `EssentialDelivery
.prepare_command`), because the status notification can be absent (a backend
that treats the command as plain text) or arrive only inside the next turn's
stream; other slash commands keep prior evidence. A `/clear` empties the native
history while the session id and process stay the same, so without this the
next warm turn would deduplicate against an acknowledgment the conversation no
longer holds. The receipt observes events yielded inside a `stream` or
`stream_command`, and in a turn no prompt opened: `stream_unsolicited` and
`stream_observe`, on both ACP providers, hand each event to
`EssentialDelivery.note_event`. If a between-turn notification is yielded only
after the next prompt is written, an otherwise unchanged warm prompt can omit
essentials before that event invalidates the receipt. Whether kiro-cli emits such
between-turn notifications, and whether the queued frame surfaces before or after the next
prompt is written, has not been established by a live run (see "Native harness
notifications relied on" below).

A bind may name one `volatile` span of its envelope, which is then acknowledged
apart from the rest: while the rest is acknowledged in this conversation, a send
whose only change is that span carries the span alone. A member's essentials
name their `[CURRENT ASSIGNMENT]` section, the part `save_notes` rewrites. A
span that does not occur exactly once in the envelope and in its native form is
ignored, and the bind digests the whole envelope as before.

A member's essentials scope names the model the session serves and the model's
context window. Both are unknown before the backend answers the first turn (on
`auto`, `""` and `None`), so each goes through `EssentialDelivery.settled`: the
first known value after an unknown one keeps the value the scope already named,
as does an unknown reading later, and only a change between two known values (a
model or window switch) changes the scope and re-sends the essentials. The
essentials text takes no window input, and a change in it re-sends through the
text digest whatever the scope says. Invalidation forgets what was settled.

A cancel voids every receipt, before the cancel is sent and again when the turn
ends without a real `end_turn`, except on a harness whose
`SessionCapabilities.keeps_history_on_cancel` is set (KAS and Claude Code): there
a turn the engine ends `cancelled` leaves the earlier acknowledgments standing,
because the conversation they describe is still there, and a cancelled message
the model had answered (text or a tool call before the cancel) is acknowledged as
a completed one is, since the conversation keeps it too; one cancelled before any
output stays unacknowledged. That is the cancel a Bot's responsive steer sends
when its grace runs out. KAS evidence: in a 41-hour Bot
conductor session (601 turns, 30 cancels) no cancel was followed by a history
revert, and on 2026-12-14 a steer's cancel of a slim resume left that prompt and
its partial answer in place (its pause event read `aborted`, with no tombstone). The
`checkpoint_revert` tombstones in such logs follow `error` turns that never
answered: Crew rewinds that one prompt before it re-sends
(`discard_unanswered_prompt`), and everything before it stays. So on a harness
whose `SessionCapabilities.keeps_history_on_unanswered_failure` is set (KAS,
kiro-cli and Claude Code), a turn that fails before any model output (no text, no tool call: a
throttle, a dropped connection, an exception) leaves the earlier acknowledgments
standing, and its own candidates unacknowledged; a turn that failed after output
still voids every receipt. Every other harness voids every receipt on any failed
turn: nothing shows its conversation survives one, and a second copy is the safe
error. Both prompt paths pass the capability as `EssentialDelivery.stream`'s
`unanswered_failure_keeps_history`. On kiro-cli the rule holds by its own log
contract: it appends a prompt to its session log only once the model has answered it
(`replay.build_interrupted_turn_preamble`, the rule `_native_session_lacks_the_prompt`
reads), so an unanswered prompt never enters the history the next turn runs on; and
a failure that kills the process serving the turn leaves a new `context_incarnation`
for the next turn, which no earlier acknowledgment names. Harness Radar evidence: 174
of its 466 full injections followed a turn with no first token. Claude Code
evidence (claude-agent-acp 0.113.0 with Claude Code 2.1.331, and 2.1.323): after a
turn cancelled before the model answered, while it streamed, or while a tool ran,
the next model request still carried every earlier turn and the cancelled prompt,
followed by Claude Code's `[Request interrupted by user]` line, or
`[Request interrupted by user for tool use]` when a tool ran. A failed request behaves
the same way: a Bot chat whose credentials expired kept every failed prompt, and
re-sending the member essentials after each of 115 failures grew its history past
5 million tokens.

A delivery holds one envelope per slot, each with its own acknowledgment. A turn
that carries member essentials binds those (`ESSENTIALS_SLOT`, the default). Any
turn that carries the `[REPLY FORMAT RULES]` block, on a provider that reports its
compaction (`LLMProvider.reports_compaction`), binds the block in `RULES_SLOT`, so
the engine is not sent the rules on every message, in a member's chat too. Its
suggest_followup paragraph, which only a turn a person sent carries, is bound in
`FOLLOWUP_SLOT`, so an automated turn that leaves it out does not change the
rules' digest. Every such turn, interactive or not, binds its `[RUNTIME]` line in
`RUNTIME_SLOT` and its `[PROJECT]` line in `PROJECT_SLOT` when it carries the rules
or its caller read the re-injection mark (`needs_reinjection` not `None`). Under the
same condition it binds the standing guidance its request prefix starts with
(`build_message`'s `once_prefix_context`, a Bot conversation's reply-first
paragraph) in `PREFIX_GUIDANCE_SLOT`. A turn
in a Slack thread binds the block that only names the thread in `THREAD_SLOT`. These
six are `SEND_ONCE_SLOTS`. A start binds its own `[RUNTIME]` header in
`RUNTIME_SLOT` with `stands_for` set to the follow-up line: the receipt records
that line's digest, so the first follow-up on the start's surface is not sent it. A
channel's follow-up line brings the channel's diff rule, so its digest is recorded
only when the start states that rule too.
A build that does not bind one withdraws its candidate
(`EssentialDelivery.withdraw`), keeping the acknowledgments. A forced bind drops
only its own slot's acknowledgment, and `EssentialDelivery.forget` drops the
named slots' (here and in `_RETAINED`): a build that reads a set
`needs_reinjection` forgets every send-once slot it does not bind. Invalidation
and a failed attempt drop every slot's. A start's or a resume's `[RUNTIME]`
header bind is always forced, so a start never strips its own header. The
per-turn send-once binds are forced only by `needs_reinjection` (see
[context-management](../../architecture/context-management.md)), and they share
the limit in the paragraph above.

Acknowledgments also outlive their provider, as digests only, keyed by the
session key and the native session id (`essential_delivery._RETAINED`, at most
512 conversations, in process memory): `build_message` names the conversation on
every build (`EssentialDelivery.name_conversation`), a commit keeps the slot's
digest there, and anything that voids receipts (`invalidate`, a failed attempt, a
forced bind of that slot, `forget` of that slot) drops them. A slim resume whose restored history holds
the session start (the re-injection mark read and unset, on a provider that
reports compaction) adopts them for its own incarnation
(`EssentialDelivery.adopt_retained`) and binds its essentials unforced, so an
unchanged snapshot and unchanged send-once lines are not sent again after an idle
expiry; a changed one still differs in digest and goes out. It does not adopt the
`[RUNTIME]` line's receipt (`RUNTIME_SLOT`): a resume builds no
`[RUNTIME]` follow-up line, while its session header names the resume's own
surface, so the earlier provider's digest would take the line out of the next
turn when that turn is back on the earlier surface (a resume from a linked Slack
thread, then a dashboard turn). The resume's header is bound for that line
instead, as a start's is, so only a follow-up on the resume's own surface is not
sent it. A resume after a compaction, with an unread mark,
or after a gateway restart (nothing kept) sends in full as before.

`EssentialDelivery.report_next_send(prompt, report)` is how the Context tab's
"Prompt as sent" (`prompt_trace`, [metrics](metrics.md)) learns what the agent
read: the next `stream` calls `report` once with the text it hands `send`, after
the envelope swap. It fires only when that stream's message is the very object
passed, so a slash command, or a prompt that failed before reaching the delivery,
drops it rather than filing another text under the turn.

### Native harness notifications relied on

This dedup depends on the harness reporting every native context loss it
performs. That is not an ACP-spec guarantee: the public ACP protocol defines no
compaction or truncation notification, and `_kiro.dev/*` is a Kiro-private
extension without a published contract. What the code relies on, per backend:

- kiro-cli: `_kiro.dev/compaction/status` (every `status.type`, including
  started, completed, failed and the recovery variants, maps to
  `compaction_status`), `_kiro.dev/clear/status` (→ `clear_status`) and
  `_kiro.dev/agent/switched` (→ `agent_switched`). Evidence is the shipped
  binary's own method strings (kiro-cli 2.21.4) plus the local parsers in
  `acp/_dispatch.py` and `acp/session_handle_dispatch.py`; no end-to-end run against a real
  kiro-cli has confirmed that every silent trim path emits one of these.
- KAS: `summarization_started/completed/failed` session-info frames map to
  `compaction_status`; `/compact` and `/clear` are plain prompt text there,
  which is why the command path pre-invalidates instead of waiting.
- Codex ACP 2.0.0 and 2.2.2, Claude ACP 0.84.0 and 0.97.0: negotiate
  `clientCapabilities.session.compaction = {}` (only these two backends) and
  translate native `compaction_update` frames by `compactionId`. `in_progress`
  becomes started; completed resets context counts; failed preserves them;
  cancelled closes the lifecycle silently and preserves them.
  Repeated frames and late starts after a terminal produce no duplicate notice.
  Claude terminal-only frames are accepted. A dangling Claude native start uses
  the same fallback as its text-notice path, settled on `AcpClient` (Claude
  sessions never run on the runtime transport): natural `end_turn` completes it,
  while other endings abandon it without claiming success or failure. A
  synthesized settlement retains the ID to suppress delayed/replayed notices.
  The missing-terminal fallback is fixture-covered. Recorded native Claude
  captures cover manual `/compact` and automatic compaction (57,477 → 7,940
  tokens); both emitted explicit terminal frames. Codex still
  reports a missing terminal as failed. Unknown status values and
  summary chunks are ignored. Older adapters retain their marked Codex tool
  pairs and Claude text notices. This capability does not opt into AIR or alter
  tool-output delivery.

History loss without any observed invalidation is not detected by the receipt:
unchanged warm turns can continue omitting the snapshot until another invalidation,
content change or conversation replacement requires delivery. A notification
observed only after a prompt was dispatched cannot repair that already-sent
prompt; it invalidates the receipt for subsequent delivery. Neither behavior is
a guarantee that a silent trim recovers on the next turn.

`context_provider_type` reports the actual backend label, independent of the
installation's `agent.provider` setting. `native_context_documents` defaults to
empty. Kiro member launches capture admitted selected-template sources after
materialization and governance checks. Successful activation of that same agent
in the same cwd transfers source responsibility to the handle. This relies on
Kiro's supported `--agent` prompt/resources contract, not a per-file model receipt.
Changes to a launch-version source receive a complete manual replacement.
Kiro's implicit workspace-root AGENTS and default/always steering in project and
global steering directories also belong to that launch contract while the
workspace inherits kiro-cli's default resources. In an opted-out workspace, the
native skill projection keeps the authored projected view unchanged. For a
non-member Kiro runtime, successful selection of that view records the paths of
the markdown files its declared `file://` resources match, from the exact
`NativeSkillProjection.specs` entry the child will load; no file body is read.
A rejected view aborts startup. A missing projection, missing view, or a path
walk error records no launch documents and does not stop the spawn.
SOUL is native-owned only when explicitly declared.
The mirrored steering reference records engine/version differences for conditional
modes, so Kiro uses the fallback selector instead of claiming full native support.
A KAS member session records the `file://` resources its activated wire definition
declares and, beside them, the operator's global always-steering
(`global_always_steering_documents`, the same scan `kiro_launch_documents` runs)
and the workspace guides of the session's cwd: its `AGENTS.md` and the
always-included documents of its `.kiro/steering` tree
(`workspace_native_documents`, keyed as the snapshot keys them). The KAS engine
that registered the agent loads all three itself whatever the inheritance setting
says, so the snapshot a fresh session starts with blanks those bodies instead of
sending them a second time (a steering file in neither tree, such as a folder
guide, keeps its body). A workspace guide the snapshot would replace with a
not-loaded note, or a cwd the snapshot would refuse, records nothing and does not
stop the session.

Folder steering is deliberately NOT part of that launch contract. A chat filed
into a folder that declares `steering_dirs` (see [config](config.md)) has those
directories read by `kiro_crew.folder_steering.collect_folder_steering` and the
resulting documents placed into session-start context by the context builder, for
EVERY provider — kiro-cli, Claude Code, Codex, KAS, and any config-authored
harness — with no provider branch on that path. `SpawnContext`, `AcpRuntime` and
the harnesses carry no folder-steering field, so every harness produces an
identical `SpawnPlan` for a folder chat and a non-folder chat; delivery cannot be
lost by adding a provider. A file whose realpath lies under the chat project's
`.kiro/steering` or under `~/.kiro/steering` is skipped ONLY where the active provider
already delivers those trees -- kiro-cli loads them natively while the workspace
inherits kiro-cli's default resources, the Claude Code seam, Codex, OpenCode and Pi
receive the explicit steering load, KAS reports `native_steering` -- so they are not sent twice; on a
harness with no such path (Goose, DeepSeek and the rest) the folder
delivers them like any other document rather than skipping rules nothing else
would carry. The explicit load serves only the Kiro Crew default agent, so on
Claude Code, Codex, OpenCode and Pi the folder still delivers the trees in a custom
agent's chat.
The context builder's entry points (`build_message`,
`build_session_context`) pass a harness to the member essentials builder only
when the caller or its context provider names one, so an unnamed harness keeps a
private member inheriting. One rule holds everywhere the value is read: a harness
that is not named is not assumed to be kiro-cli, so the folder dedup on that
same turn skips nothing as delivered and the folder carries the trees whole. For an
opted-out non-member kiro-cli chat, fresh folder rendering and compaction
reinjection skip only the canonical document paths recorded from the projected
view when the process launched. kiro-cli re-reads its declared resources for
every request, so the record holds paths alone: a recorded guide reaches the
model through kiro-cli's own read, as the file reads at that request, and the
folder never sends it in any version. A guide the record does not name, one
created after launch among them, is collected as usual. Nothing is recorded when
the files the view declares total more than 128,000 bytes on disk
(`_LAUNCH_RECORD_MAX_BYTES`), whatever their extension: kiro-cli drops whole
files once they pass three bytes per token of the model's context window
(kiro-cli 2.27.0 kept 490,000 bytes and dropped a file at 494,000 on the
164,000-token window, the smallest it lists), and the model can change
mid-session. The total is checked at launch and again each time the session's
provider hands out the record, so a declared file that grows past the bound
mid-session, or a new one a declared glob picks up, hands the folder every guide
again from the next render on. The record applies only while the session
activates the same projected agent view it was read from: when `set_mode` ran,
the alias it sent must be the launch alias; otherwise the projection must still
name the launch alias for the agent. After the agent's declared resources
change, the folder sends every guide. The projected view itself is unchanged, so
a chat with no folder steering keeps kiro-cli's declared project tree. A missing
provider, projection, view, or launch record makes the folder carry its trees
whole, preferring a duplicate over losing a guide; a launch record that cannot
be taken is logged as a warning naming the agent and the error, and leaves the
record empty. A view the projection rejects stops the session from starting, so
no context is delivered at all. Documents honor the steering
`inclusion` frontmatter (`always`, or absent, is included; `manual`, `auto` and
`fileMatch` are skipped and left to their native trigger), and each file is
admitted against its own declared directory as the trust base, so a symlink can
never read outside the root the operator pointed at. A root that is, contains,
or lies inside a memory store (every configured V1 workspace -- the default
`workspace/` under the crew data home and each `workspaces` entry, wherever its
directory points -- or the `memory_stores/` tree) is refused by the folder API
and skipped by the collector (compared casefolded, so an alternate-case spelling on a case-insensitive filesystem is the same silo): a named memory store is a silo, and folder
steering must not carry one store's Markdown into another store's prompt. The
fence is built from the configuration's `workspaces` table, and while that table
cannot be read (an unparseable `config.json` or a non-object `workspaces` value,
which the loader records as a degraded section rather than repairing to `{}`) the
fence is INCOMPLETE and fails closed: the folder API refuses to admit any steering
directory (clearing to `[]` still works), and the collector reads nothing and
emits a `[FOLDER STEERING OMISSION: ...]` line saying so -- the default
directories alone are not the fence when an operator's external workspace may be
missing from it. An unparseable `config.json` is remembered for the life of the
gateway (fail-closed and sticky), so the fence stays incomplete until the file is
repaired AND the gateway restarted; a degradation of the `workspaces` value alone
clears once the file is repaired. The
stored value is bounded as STORED (the canonical spelling, after `~` and link
expansion), and re-validated per entry on every resolve: a directory that has
since vanished or become refused is skipped with a warning while the rest of the
chain still steers; only a malformed stored shape fails the resolution.
The section's own frame,
`[FOLDER STEERING — …]` / `[END FOLDER STEERING]`, is a prompt-boundary marker in
the same set as `[CURRENT USER REQUEST —]`: a copy planted in a channel message,
a memory line or a steering body is neutralized by the session-context scrub and
by the renderer's body scrub, and the genuine frame is minted AFTER that scrub
(outside the `[SESSION CONTEXT …]` block on a fresh session, and around the
already-scrubbed bodies on compaction reinjection), so only the operator-selected
section ever carries it. The non-member section is
capped like the existing steering section; a member (private-memory) chat carries
the documents inside its essentials envelope instead, which applies its own
document-count and per-source byte bounds; a private-member chat in Temporary
memory mode receives no folder steering, exactly as that mode withholds the
member's project documents (the envelope is built with reads blocked), whereas a
non-member Temporary chat still receives it. Collection itself is bounded twice --
a 64-document ceiling on what is read and a 4096-entry ceiling per root on what
is enumerated -- and a ceiling that fires is never silent: the section ends with
one `[FOLDER STEERING OMISSION: …]` line per fired ceiling stating what the model
is not seeing in the terms the walk saw it -- unexamined Markdown candidates past
the document ceiling; and, past the entry ceiling, the Markdown files the listing
had already produced but will never read (counted as files) separately from the
directories never listed or entered (counted as directories, a floor) -- and a member
envelope that had to drop a tail carries the same counts as one extra
`folder-steering://omitted` essentials document, so a capped tree never reads
like a complete one. After provider compaction the section is re-injected under
a `[REINJECTED AFTER COMPACTION — folder steering]` line. The tree is read only
through descriptor-pinned directory handles (parent chain pinned, each child
opened relative to its parent with `O_NOFOLLOW`, one descriptor per level of the
active ancestry); on a platform that cannot open a directory relative to a
descriptor (native Windows) the folder API refuses a non-empty `steering_dirs`
before any filesystem call and the collector skips a stored value with a
warning, because a by-name `isdir`/`realpath` on a swapped junction is itself
the outbound SMB probe.

KAS inline prompts and file resources come from the actual `customAgents`
definition sent by `session/new`. File expansion uses that definition, not a
reread of a possibly different project template. Successful activation publishes
those source versions to the direct `AcpSessionProvider`; other agents' definitions
cannot supply its ownership. The inline prompt is published (as
`template://<agent>#prompt`) only when the session's KAS is known to apply it: a
relay kiro-cli at or above `KAS_AGENT_PROMPT_MIN_KIRO_CLI`, or Crew's bundled engine
at or above `KAS_AGENT_PROMPT_MIN_ENGINE`, the engine release that kiro-cli floor
ships (`acp/kas_engine_prompt.py`; the bundle is the same engine package, so it is
judged by its own release). An unknown release publishes none. The
`[AGENT SYSTEM PROMPT]` block is left out when it equals that published prompt word
for word, at session start and on the turn after a compaction (the engine's summary
keeps its first message, seen on the wire with KAS 0.66.179:
`SessionCapabilities.keeps_agent_prompt_on_compaction`), and
a member's essentials keep only the header of a `#prompt` document
whose body equals it. A session's own custom agent whose prompt carries Crew's
placeholders is sent that prompt as the block renders it, on live readings
(`acp/kas_prompt.py`), so the two are equal unless a reading moved before the first
turn; a session whose record names a Bot keeps the raw text its essentials compare.
On the relay at that floor (`KasHarness.session_head_sent`;
never Crew's bundled engine), a dashboard session of the default agent whose spec
prompt is the managed stub
gets the session head in the stub's place (`session_head.py`, decision
`docs/request-for-change/rfc-kas-session-head-in-agent-prompt.md`): the three blocks
that do not change within a session, `[AGENT SYSTEM PROMPT]`, the dashboard
`[CRITICAL RULES]` and `[TOOL NAMES]`, folded like the message and followed by a
short gateway note. The engine caches its first message, which holds that prompt, so
later chats read those bytes from the cache. The runtime records each block
(`crew-head://agent-prompt`, `crew-head://critical-rules`, `crew-head://tool-names`)
on `session/new` and `session/load`, and a session start, or the turn after a
compaction, leaves a block out
only when its record equals it byte for byte. A resumed chat that started with a head
(`head_sid` on the session map) and whose resumed session holds none gets
`[AGENT SYSTEM PROMPT]` back in its resume message, because the engine then rebuilt
its first message from the stub. Another agent, a prompt a person wrote, a
non-dashboard key and every other harness get no head. Resource
URIs and their order remain unchanged on the wire, and conditional, skill and knowledge resources keep native selection.
Exact template and body matches omit initial manual copies. The complete-envelope
budget is checked BEFORE omission: 65,000 characters including wrappers, plus
the length of a prompt Kiro Crew writes for its own agent, with
whole guides left out and named when it is exceeded
([memory-skills-hooks](memory-skills-hooks.md)); reads
refuse above 260,000 bytes per source, and resource expansion is bounded to 64
unique documents. KAS's existing registration ceiling is 50 custom agents, not a
file-body budget. An id in `agent_files.KAS_RESERVED_AGENT_IDS` (`default` and
the built-in mode ids `vibe`, `spec`, `quick-spec`, `bug-fix`, `plan`,
`autonomous`; exact, case-sensitive) is sent on the wire as
`agent_files.kas_wire_agent_id(id)` (`<id>-crewmate`) -- the engine accepts an
entry under the id itself and either drops it or keeps its own built-in under
it, so it would surface only as an unadvertised mode or as the built-in running
under the Bot's name. The projection and every Crew-side record keep the
Bot's id (`crew-mode.md`, "Template names the harness cannot activate"). This repository does not establish a universal native model or
resource truncation limit; real harness versions still need that integration check.
A warm turn's snapshot, after a compaction too, takes the same native form from
the live session's launch record (`native_context_documents`): the engine
loads those sources on every request and keeps them across its own compaction
(KAS reports the same `steering` size on every turn of a session, including the
first after each compaction), and a body that changed since launch is sent
whole. A harness that records nothing (Claude Code and the rest) keeps every
body. Resume and replacement snapshots retain complete text. Frameworks without native steering receive a
conditional discovery index: the agent reads a guide only after its explicit
manual, file-pattern or description-relevance condition holds, never as an
always-on body.

### Managed-source root checks

The root table is read once per `documents_for_member` call: that call loads
configuration and resolves each unique declared admin/workspace root once
through `_comparable_root`, and every `_refuse_managed_source` check inside it
(the `_read` pre- and post-validation checks and the walk checks) reuses that
table. A `_refuse_managed_source` call outside such a read builds its own. The
next `documents_for_member` call, and so the next turn, revalidates
configuration and link targets; no authorization is cached across requests or
turns. Candidate paths remain lexical until the existing path gate
admits them, and rejected UNC roots are never resolved. Every admin-overlap and
managed-memory exclusion remains in force.

### Reproduce essential-context wire measurements

`test/test_essential_delivery.py` keeps the fresh-plus-20-warm receipt assertions
in the normal suite. Its companion no-receipt test also runs automatically and
captures the exact submitted strings as JSON, with 21 complete essential
snapshots and one current request per turn. The fake transport replaces only the
external subprocess; context construction and the provider stream run for real.
These are submitted UTF-8 prompt bytes, not model token counts or proof of native
harness ingestion.

For a before/after measurement, run that same capture test in a separate trusted
Git snapshot, then pass its log as `KIROCREW_ESSENTIAL_BASELINE` to the current
receipt test. This variable now names a UTF-8 capture log, **not a Git ref**.
The current interpreter reads JSON data only; it never executes source from the
baseline or replaces loaded modules/classes. All baseline production imports come
from the complete snapshot, not old context code mixed with current providers.

From the current checkout, the following Bash recipe uses an existing interpreter
with the project's test dependencies. Set `PYTHON` to its absolute path and
`BASELINE_SHA` to the full commit SHA of a reviewed, trusted pre-change revision.
A separate checkout/process prevents module mixing, not hostile-code execution;
never use an untrusted revision. No dependency install or live gateway is needed.

```bash
set -euo pipefail
: "${KIROCREW_SCRATCH:?}" "${PYTHON:?}" "${BASELINE_SHA:?}"
root=$(git rev-parse --show-toplevel)
sha=$(git rev-parse --verify "${BASELINE_SHA}^{commit}")
[ "$sha" = "$BASELINE_SHA" ]
measurement=$(mktemp -d "$KIROCREW_SCRATCH/wire.XXXXXX")
snapshot="$measurement/snapshot"
mkdir "$snapshot"
git archive --format=tar "$sha" > "$measurement/source.tar"
tar -xf "$measurement/source.tar" -C "$snapshot"
# Copy test instrumentation only; leave all production sources at the baseline.
cp "$root/test/test_essential_delivery.py" "$snapshot/test/"
cp "$root/test/test_member_essential_context.py" "$snapshot/test/"
cp "$root/test/member_essential_context_helpers.py" "$snapshot/test/"
export PYTHONPYCACHEPREFIX="$measurement/pycache"
export TMPDIR="$measurement"
export KIROCREW_HOME="$measurement/home"
export KIRO_HOME="$measurement/kiro"
export KIROCREW_WORKSPACE="$measurement/workspace"
export PYTEST_ADDOPTS=
unset KIROCREW_ESSENTIAL_BASELINE
printf 'BASELINE_COMMIT=%s\n' "$sha" > "$measurement/before.log"
(
  cd "$snapshot"
  PYTHONPATH="$snapshot/src" "$PYTHON" -m pytest -n0 --no-cov -q -s \
    -o addopts= --timeout=60 -p no:cacheprovider \
    --basetemp="$measurement/before-tmp" \
    test/test_essential_delivery.py::test_wire_without_receipt_fresh_and_twenty_warm_turns
) >> "$measurement/before.log" 2>&1
PYTHONPATH="$root/src" KIROCREW_ESSENTIAL_BASELINE="$measurement/before.log" \
  "$PYTHON" -m pytest -n0 --no-cov -q -s -o addopts= --timeout=60 \
  -p no:cacheprovider --basetemp="$measurement/after-tmp" \
  "$root/test/test_essential_delivery.py::test_actual_wire_fresh_and_twenty_unchanged_warm_turns" \
  > "$measurement/after.log" 2>&1
printf 'Reports: %s/before.log %s/after.log\n' "$measurement" "$measurement"
```

The after log prints `BASELINE_BYTES` and `WIRE_BYTES`: fresh bytes, all 20 warm
sizes, total bytes and envelope count. The baseline log retains the commit and
all 21 strings so their byte lengths can be checked independently. Byte totals
include real temporary-path lengths; the envelope-count and content assertions
do not depend on those lengths. Missing, duplicated or incomplete captures fail
rather than silently dropping the baseline. The recipe leaves only session-owned
scratch output for inspection and normal scratch cleanup.

## LLMProvider ABC (`providers/base.py`)

`providers/base.py` is the surface, and it is the only honest copy of it — a
hand-maintained member list here goes stale without anything going red. Read the
module.

The members that carry *contract* meaning, rather than plumbing, are the ones a
harness can get wrong:

| Member | Contract |
|---|---|
| `start` / `shutdown` / `stream` | The turn lifecycle every consumer depends on. |
| `prompt_timeout_for_deadline` | Optional immutable transport budget for an outer deadline. The default `None` preserves legacy one-argument `stream(message)` calls; capable providers receive the explicit timeout through `agent_sdk.capture_prompt_timeout`. |
| `approve_tool` / `reject_tool` | Tool-approval responses; `approve_tool` returns whether an allow answer was sent, and a provider that cannot answer must still refuse, never hang. |
| `context_usage_pct`, `context_usage_unknown`, `context_window_tokens`, `context_used_tokens` | The context meter. `context_usage_unknown` is what distinguishes "0%" from "not measured". |
| `session_id`, `cleanup_session`, `cwd` | Session identity and cleanup routing; a wrong `cwd` persists the wrong workspace on resume. |
| `served_model`, `available_models` | The model actually served, which can differ from the id Crew stored. |
| `reported_effort` | A bounded effort name from the harness effort option's `currentValue`, or `None` when it reports none. Requested levels, model-id suffixes and a reported `default` are not evidence of an applied level. ACP reads the backend-specific option; the base provider returns `None`. |
| `maybe_refresh_available_models(catalog_ids)` | Revalidate the advertised snapshot before the model picker narrows the catalog with it. The default returns the current snapshot unchanged; ACP kiro sessions re-probe a suspect snapshot that would hide a row and raise `EntitlementRevalidating` on a deadline miss. `AcpProvider` forwards only when it wraps an `LLMProvider` (the shared-runtime path); on the dedicated `AcpClient` transport it re-probes itself through `AcpClient.refresh_available_models` when a catalog row would drop, rate-limited by `_picker_probe_at` and bounded by the read deadline (raising `EntitlementRevalidating` on a miss). See [model-selection](../common/model-selection.md). |
| `steer` / `supports_steer` / `last_steer_monotonic` | The steer extension. Non-implementers answer `-32601`, so `supports_steer` must be honest. |
| `supports_refusal_steer` | Whether a deny notice steered mid-turn reaches the refused turn's model; gates deny-notice steers. Narrower than `supports_steer`. Default `False`. |
| `steer_needs_loss_recovery` | Whether a steer the provider accepted can still be dropped (codex drops injected text when a later approval is denied or the turn is cancelled); when `True`, `AcpProvider` refuses wrapper steers and only a caller that keeps and requeues the text may steer. Default `False`. |
| `has_active_turn`, `has_unfinished_turn`, `wait_turn_done` | Turn-state probes the session layer reads before reusing a process. |
| `is_session_sharing_eligible` | Whether one process may host multiplexed sessions. |
| `manual_compact_unsupported_backend`, `compaction_self_managed`, `compaction_unmanaged_backend`, `harness_managed_compaction_backend`, `harness_compact_verb_advertised`, `mcp_config_hot_reload`, `uses_kiro_identity_store` | Capability answers, each defaulting to the safe value so a Kiro path never needs a `hasattr` probe (harness-parity H14). The three compaction answers are deliberately separate questions, because a backend Crew cannot hand `/compact` to is one of three things: the harness bounds its own context (`compaction_self_managed`, default `True`), nothing bounds it and Crew recycles (`compaction_unmanaged_backend`, default `None` — the one destructive answer, so it is granted by `ACP_BACKENDS_CONTEXT_RECYCLE` membership and never by exclusion), or nobody has established which, in which case Crew declines and logs the gap. Collapsing them told a deepseek user their harness summarizes on its own, which it does not. `harness_managed_compaction_backend` (default `None`) is asked only by the threshold: it names a harness that summarizes on its own even when Crew can also serve its manual `/compact` (KAS), so the global threshold leaves it to its engine; an explicit per-session or agent threshold is compacted by Crew when the backend serves `/compact` and `harness_compact_verb_advertised` (default `False`, answered for KAS from the engine's `initialize` extension methods) is `True`. |
| `member_capabilities_supported`, `loaded_capability_template` | Full member-spec support defaults to false and is granted only by `ACP_BACKENDS_MEMBER_CAPABILITIES` membership (harness-parity H6); the observed loaded template defaults to empty. Only a dedicated Kiro or KAS runtime with a confirmed active template provides evidence; the session layer also validates the saved version and MCP registration report before showing applied. |
| `billing_stats`, `child_fidelity_aware` | Accounting and subagent-fidelity reporting. |

## LLMEvent (`providers/base.py`)

Provider-agnostic event dataclass (aliased from `AcpEvent`). The table below is
not exhaustive; the `EVENT_*` constants in `acp/types.py` own the kind list:

| Kind | Description |
|------|-------------|
| `text_chunk` | Text output from agent |
| `thinking_chunk` | Extended thinking |
| `tool_call` | Tool invocation |
| `tool_result` | Tool output |
| `permission_request` | Tool approval request (ACP only) |
| `complete` | End of turn |
| `compaction_status` | Compaction result |
| `clear_status` | Clear display |
| `agent_switched` | Agent mode changed |
| `mcp_oauth_request` | MCP server needs OAuth (has `server_name`, `oauth_url`) |
| `mcp_server_initialized` | MCP server ready after OAuth (has `server_name`) |
| `mcp_server_init_failure` | MCP server OAuth/init failed (has `server_name`, `text`) |

Terminal events also carry `synthetic_completion`. It is false for a provider's
raw result frame and true when Kiro Crew fabricates a compatibility terminal
because the result frame never arrived; consumers that account completed work
must require the raw form.

## AcpProvider (`providers/acp.py`)

The ACP provider carries its owning session key through the `session_key`
argument of `AcpRuntime.create_session` and `load_session`. The same key names
the session's broker stubs and passes through the harness's session extras;
KAS uses it when projecting native managed MCP servers on creation and resume.
The key is not read from the agent's editable environment and does not enable
member-DM control tools. Kiro and Codex accept this common harness argument
without adding custom-agent payloads; their session extras remain empty.

For KAS, `start` completes only after the active agent's required
managed MCP servers and tool exposure are ready. A failed or timed-out
initialization surfaces an error before any prompt; it does not return a
tool-less session. The session-scoped barrier and its budget are specified in
[acp-client.md](acp-client.md#kas-managed-mcp-readiness).

The one concrete provider. It spawns a long-lived harness subprocess — by default
KAS, Kiro Crew's own bundled engine, which every KAS spawn runs
(`acp/kas_route.py`) — and speaks JSON-RPC 2.0 over stdio.

`AcpProvider`'s own behaviour lives in `providers/acp_*.py` owner modules, one
responsibility each. A moved member's body is a module-level function there whose
first parameter is `self` (annotated `AcpProvider` for type checkers only), and the
class binds it by name under one comment header per owner (`change_effort =
_acp_model_effort.change_effort`, `staticmethod(...)` for `_to_llm_event`). Every
member therefore stays an attribute of the one class, so a patch of a method on the
class or on an instance reaches every caller, an `AcpProvider.__new__` build and a
`MagicMock(spec=AcpProvider)` see the same members, and the session's state stays on
the instance; each owner's docstring names the instance fields its members write and
read. A bound member's `__qualname__` and `__module__` name its owner (nothing reads
them), and `typing.get_type_hints` on one needs `AcpProvider` passed in (`localns`).
`_ACP_PROVIDER_OWNERS` lists the owners lowest layer first: an owner imports only
owners listed before it. Owners log under the `kiro_crew.providers.acp` logger, never
import `providers/acp.py` at run time, and read their globals in their own
namespaces: `providers/acp.py` keeps binding every name it imported, serves each moved
module-level helper its own code does not read (`_write_cli_overlay`,
`_RESUME_MAX_ATTEMPTS`, and the rest of `_SERVED`) from the owner that defines it, and
a write through it reaches every owner binding the same object
(`kiro_crew._facade_mirror`). `test/test_acp_bindings.py` pins the members the class had at the split (a snapshot
that may only lose entries), the binding of every member read off the class, and the
reach.

| Provider owner | Owns |
|---|---|
| `providers/acp_cli_overlay.py` | the workspace `cli.json` overlay a kiro-family spawn reads: the effort and Tool Search writers, the effort clear and the recovery read, and `_apply_effort_overlay` / `_apply_tool_search_overlay` |
| `providers/acp_model_effort.py` | the model and reasoning effort a session runs at: the picker's advertised-model revalidation, `set_model`, and the effort vocabulary, resolution, live push, rollback and clear |
| `providers/acp_runtime_start.py` | the cold start of a runtime-backed session: spawn, resume past a stale native session lock and the fresh-session fallback, the configured model pin, the startup telemetry, the session identity handed to the runtime, and the start-time check for an MCP server that gave the session no tools |
| `providers/acp_lifecycle.py` | the start and shutdown sequence, the registry claim on a derived run work directory and its reclaim, and the native session-file cleanup |
| `providers/acp_turns.py` | turns on the inner client: prompt and slash-command streams and their event translation, manual compaction and the wait for its result, cancel and steer |

`AcpProvider` keeps its constructor, its properties and class defaults, `approve_tool`
(the transport approval floor keys it on this path), `is_process_alive` and
`process_instance` (the pid-reader ratchet counts them), and the thin delegations to
the inner client; `is_claude_backend` and `provider_label` stay module functions of
`providers/acp.py`. New `AcpProvider` behaviour goes to the provider owner whose row
names its responsibility, bound in the class under that owner's header.

**The backend seam:** `AcpProvider`/`AcpClient` take an `acp_backend` id from
`ACP_BACKENDS_KNOWN`; the empty id denotes kiro-cli. Construction rejects an id
outside that registry, so a value that falls through every identity check cannot
spawn kiro-cli under a foreign label. Which registered ids an operator can select
is the separate, live `BASELINE_SELECTABLE_BACKENDS` set in
`agent_sdk/backends.py`, not a duplicated list in this file. Binary resolution and
config isolation per backend live in [`acp-client.md`](acp-client.md); do not add
a second provider or a provider-level selector (see `AGENTS.md`, "Harness parity").

Adding an id to `ACP_BACKENDS_KNOWN` also obliges a frame-replay corpus under
`test/fixtures/acp_frames/<id>/`; the requirement and what it buys are stated once,
in [agent-host-contract.md](agent-host-contract.md).

**Key APIs:**
- `start()` → `AcpClient.ensure_ready()` (spawns process, handshake, session/new)
- `start()` first waits, for a bounded time and only while the gateway's apps are starting,
  for their HTTP MCP servers to be written to the config it is about to read
  (`apps/starting_servers.py`; [app-kit-platform](app-kit-platform.md) §7.5)
- `stream()` → maps events from `stream_events()`; `allow_image=False` makes the turn text-only (see [acp-client](acp-client.md#image-support)); a `prompt_gate` is handed down to the send (the direct client's `_send_prompt`, or the shared runtime handle's `_run_turn` through `AcpSessionProvider.stream`) and called there under the stdin write lock, once a pending MCP change is applied and the prompt is built, right before the frame is written; what it raises ends the turn with nothing sent
- `stream_command()` → native slash command execution
- `approve_tool()`/`reject_tool()` → JSON-RPC response
- `context_usage_pct()` → reads `last_prompt_stats.context_pct`
- `context_window_tokens()` → reads `last_prompt_stats.context_window_tokens` (the real served window from `usage_update.size`, 0 if unknown). Used by the dashboard token text instead of re-deriving the window from the model id. A mid-session `set_model` (live switch on both `AcpClient` and `AcpSessionHandle`) rebases these stats via `AcpPromptStats.rebase_to_window`: the window is re-derived from `model_registry.model_window` (0 on a registry miss), `context_used_tokens` is kept, `context_pct` is recomputed and clamped, and `context_tokens_from_usage` is cleared so the next metadata `contextUsagePercentage` can backfill against the NEW model instead of being gated forever by the old model's `usage_update`. The dashboard model-switch endpoint then broadcasts one `context_usage` WS event with `reset: true` (both live-switch and session-reset paths, single and bulk), which lets the frontend reducer replace or delete its stored per-slot token counts — per-turn events without `reset` never delete. The post-compaction pct-0 broadcast carries the same flag.
- `compact()` → sends `/compact` via `send_command()`. The **dashboard's** manual `/compact` gates on `ACP_BACKENDS_COMPACT` first, as a pre-acquisition local command: the live session's `manual_compact_unsupported_backend` capability property (declared on the `LLMProvider` ABC with a `None` (supported) default per harness-parity H14, answered by the ACP implementations from set membership) is read when the session's provider is positively alive, else for the backend `select_provider_backend` would build (the member backend for a member session, otherwise `agent.acp_backend`) — so a refused `/compact` behaves as if the turn never started (no session created, no Slack OPTIONS expired, no one-shot turn state consumed). The reply is informational — the backend manages compaction automatically, mirroring the `cc_managed` relationship — not an error: kiro-cli answers the prompt with `_kiro.dev/compaction/status`, claude-agent-acp compacts natively in-prompt, and codex-acp intercepts the prompt as the `compact` command it advertises and reports the compaction as a `tool_call` pair, marked `_meta.contextCompaction` on 1.11.0 and unmarked on 2.2.2 (`_dispatch.parse_codex_compaction_update`; the unmarked shape only for `ACP_BACKENDS_UNMARKED_COMPACTION_PAIR`), and on KAS `AcpSessionHandle.prompt` sends the engine's own `_kiro/session/compact` verb in place of the prompt (as prompt text, the KAS model only writes a summary and the context does not shrink). That request's `{success}` answer ends the turn and the turn carries a compaction status: the engine's `summarization_completed`, else a synthesized `completed` (nothing to summarize, meter left alone) or `failed` (refused while a turn or another compaction runs). A backend outside the set would strand `wait_for_compaction()` for the full `COMPACT_WAIT_TIMEOUT_SECS`. The **auto-compact** path consults the same capability from the compaction gate ladder (`session_compaction._compact_unsupported_backend`) and then takes one of THREE arms, because a backend it cannot dispatch to is not one thing. A member of `ACP_BACKENDS_HARNESS_MANAGED_COMPACTION` (KAS, read through `harness_managed_compaction_backend`, so at the global threshold it declines here even though its manual `/compact` is served; with an explicit per-session or agent threshold and a served `/compact`, Crew compacts it instead, see `session.md`) declines with `"compact_unsupported"` before the compaction task is scheduled, so no `/compact` is dispatched and the turn semaphore is never acquired — an ungated dispatch stranded the status wait for the whole `COMPACT_WAIT_TIMEOUT_SECS` while HOLDING that semaphore and then recycled the session — and declining costs nothing there because its `summarization_completed` frame resets the meter. A member of `ACP_BACKENDS_CONTEXT_RECYCLE` (deepseek) is **recycled** instead, via `_recycle_unmanaged`: no compaction reaches it from either side, so a decline bounds nothing and its context grows into the harness's own window. That arm falls THROUGH the decline rung rather than returning from it, so `unconfirmed`, `in_progress` and `cooldown` still run first — an ambiguous reading must not spend a recycle. A backend in NEITHER set declines and is logged at WARNING naming the missing membership, because ending a conversation is not something a harness earns by never having been classified; `compaction_self_managed` is what tells that case apart from KAS's. The callback reports which arm ran (`compacted` / `recycled` / `restarted_uncompactable` / `cancelled` / `reset`, plus `waiting_for_subagents` during a hold) so a surface cannot announce a summary that never happened, and only `restarted_uncompactable` may say the backend cannot compact — a kiro-cli session whose in-place `/compact` merely timed out reaches `recycled`. `cancelled` means a user Stop ended the compaction: the cooldown is armed and the session is not recycled. Every context restart — a failed in-place `/compact` and an uncompactable restart alike — is first HELD while session-sharing sub-agents still run on the parent's process, because shutting that process down would end them unreported (`CompactionCoordinator._await_cotenants`): the callback reports `waiting_for_subagents` with `success=False`, the hold re-checks every `cotenant_poll_secs` (the manager's per-key completion event is shared, so another waiter may release it), and past `cotenant_wait_secs` only those runs are stopped with the ordinary per-run `SubagentManager.cancel`, bounded and shielded, so each still reports "stopped" into the conversation, which carries on after the restart (the parent-end helper would mark them out of delivery). A user Stop during the hold ends it: the stale restart is abandoned, the sub-agents are not stopped, and the compaction settles `cancelled` (cooldown, no recycle). Channel messages queued behind the held turn are not dropped with the old session: `CompactionCoordinator._restart_held` starts the successor first (past the recycling marker, holding its lease), moves the old session's live queue into the successor's real queue, then recycles the old one and wakes each entry's channel drain before releasing the lease, so queue verbs, teardowns and ordering behave as for any queue. Slack registers a drain for this (`_drain_slack_queue`). If the successor cannot start, the old session, its queue and its resume id are kept and the failure cooldown applies; when the failed `/compact` reported no status, the kept session also arms the one-shot re-injection flag (`session.md`, "Context compaction"). A report that waits on the parent during the hold cannot reach the old process: every waiting acquire re-validates the session's identity, so it lands on the fresh session. The **messaging-surface** `/compact` commands (Slack, Telegram, Discord, Webex, Teams, Feishu, iMessage, WeCom, Weixin and WhatsApp) gate on the same capability through `messaging.commands.compact_unsupported_backend` before dispatching, answering with `compact_unsupported_reply` (translated on the Chinese-language surfaces, plain-voiced on iMessage and WhatsApp); their context-threshold notices decline silently on such a backend — no forced hard-threshold compaction to run, and no soft nudge whose `/compact` advice cannot work — with one exception: a member of `ACP_BACKENDS_CONTEXT_RECYCLE` is WARNED once, before its session is restarted, with a message that offers `/new` instead (`messaging.commands.context_recycle_warning`, `context_recycle_warning_zh` on the Chinese surfaces). That warning is keyed to the session's live `session.autocompact_pct` rather than the channel's `soft_threshold_pct` — it fires in `[threshold - CONTEXT_WARN_MARGIN_PCT, threshold)` (`recycle_warning_due`), because the channel soft default (80) sits above the recycle default (70) and a warning keyed to it would land after the restart — and the per-conversation latch is cleared outside that band so the next fill after a restart warns again. Gating covers only command dispatch — KAS auto-summarization frames keep mapping to compaction status.
- Dashboard manual `/compact` while conversation-history replay is still pending (the replay lease is armed and the provider session holds nothing yet): it answers at once with `COMPACT_REPLAY_PENDING_NOTICE` ("Nothing to compact yet: the restored history is delivered with your next message."), awaits no compaction status, does not re-arm skills context, and leaves the replay lease armed for the next prompt.
- Dashboard manual `/compact` on a fresh provider session no ordinary prompt has reached yet (a brand-new chat; the first-turn history debt `first_turn_history_owed` is still armed) on a backend that does not compact inline: kiro-cli ends that turn with "Conversation too short to compact." and no compaction status, so it answers at once with `COMPACT_FRESH_SESSION_NOTICE` ("Nothing to compact yet: the agent's session starts with your next message."), awaits no compaction status, does not re-arm skills context, and leaves the debt armed for the next prompt.
- `cancel()` → sends `session/cancel` notification
- `supports_effort()` / `change_effort(level)` / `clear_effort()` → reasoning-effort control (see below)
- `ultracode_enabled()` / `set_ultracode(enabled)` → the claude harness's per-session ultracode switch; `None` on every other session (see [claude-code-provider](claude-code-provider.md#the-ultracode-switch))
- `fast_mode_enabled()` / `set_fast_mode(enabled)` → the claude harness's per-session Fast mode switch, the same way; `None` on every other session (see [claude-code-provider](claude-code-provider.md#the-fast-mode-switch))
- `is_alive()` → `AcpClient.is_responsive()` (600s stale threshold)
- `is_process_alive()` → OS-level process check

**Reasoning effort** (Opus/Sonnet/Fable, Ergo **and GPT-5.x** — shared vocabulary in `effort.py`: levels `low|medium|high|xhigh|max`, resolution via `resolve_effort_for_model` with priority slot-override > workspace default > None). Capability authority is per harness. For kiro and claude the registry answers (`model_supports_effort`). On KAS it answers only while the session's options name `effortLevel`: KAS serves that select per model, and a session whose options name none (kiro-cli 3.8.1 serves none for `amazon-ergo`) answers False, as `change_effort` does. For members of `ACP_BACKENDS_EFFORT_FROM_ADVERTISED_OPTION` (antigravity, pi, deepseek, goose, opencode) the session's advertised config option answers `supports_effort` (False when the advertised list contains only `off` — an off-only option signals no real thinking level; for every member `_sync_effort_levels` admits the advertised levels to the validation set through `register_reasoning_effort_values` and never replaces the global fallback order, which a slot whose provider advertises no effort option of its own, kiro-cli, is served; after a live `set_model` the option read is the one the `model` write's own `session/set_config_option` result carries, which `AcpClient.set_config_option` stores as `AcpSessionHandle.set_config_option` does, because the `config_option_update` that precedes it is only buffered by `_wait_for_response`) and the allowed levels: `_resolve_effort` passes `levels=` (the advertised list) and `normalize=` (`effort_config_option_value`, the backend's spelling of a level) to `resolve_effort_for_model`, so the fold runs before the advertised-list filter and before the write. A Crew level a member has no spelling for (deepseek's `medium` and `xhigh`) is hidden, not mapped: `AcpProvider.accepts_effort_level` answers False for it, the dashboard effort route refuses it with a 400 `effort_level_not_offered` before anything persists, `change_effort` raises on it, and `_set_effort_config_option` writes nothing for it and walks its step-down over advertised rungs only, so every value pushed to a member is one that session advertised. A STORED level a member does not offer (the slot's pick after a switch to a model with a lower ceiling) stays stored, and `AcpProvider.effort_left_unapplied` answers which level runs instead: the effort option's `currentValue`, else the resolved level, else `""` for the model's own. The dashboard reports that pair on `selection-capabilities` (`effort_unapplied`, `effort_running`, see [model-selection](../common/model-selection.md)), and `_apply_initial_effort` logs `ACP stored effort not applied` when a session start drops a stored level. `_set_effort_config_option` answers whether it wrote a level, and `_apply_initial_effort` logs `ACP initial effort applied` only when it did: a resolved level the push skipped (the session lists no effort option, does not advertise the level, or the adapter answers `Unknown config option`) is logged at WARNING as `ACP initial effort not applied`, because the session then runs at the model's default while the slot keeps the level. The registry capability is a conservative allowlist of known-capable families (`opus`/`sonnet`/`fable`/`gpt`/`ergo`, plus Haiku 5.5 and later through a version gate that refuses every older `haiku` id before the registry is asked, since the claude_code registry folds `claude-haiku-4.5` onto an effort-capable Sonnet; a version-less `haiku`, the alias Claude Code passes through, takes the `supports_effort` of the registry row that lists it, as `opus` and `sonnet` do, and a Haiku spelling no row owns is refused), verified against kiro-cli 2.12/2.13 over ACP and, for `claude-haiku-5.5`, kiro-cli 2.31.1, and, for `amazon-ergo`, kiro-cli 3.8.1, which answers `/effort` on it with "Effort set to <level>" — kiro rejects `/effort` on the other third-party models (deepseek/minimax/glm/qwen/auto) with "Effort configuration is currently not available on <model>". A new model family lands as unsupported until confirmed (safe default: the slider hides). On kiro-cli (`ACP_BACKENDS_EFFORT_OVERLAY`) it is applied via a workspace `cli.json` overlay at `<work_dir>/.kiro/settings/cli.json` → `chat.modelDefaults.<model>.<key>.effort`, written before every spawn (`_write_cli_overlay`) and read back on the provider's first `start()` (`_recover_effort_overlay`, which calls `_read_cli_overlay` in a worker thread) so the provider's map names the level kiro-cli will run. The constructor opens no file: it runs on the gateway event loop, and a repository can track `cli.json` at any size. Every read and rewrite of the file is capped at `_CLI_JSON_MAX_BYTES` (1 MiB, also the cap on the bytes a rewrite publishes); a larger file is left unread and unchanged, so the recovery reads `{}`, the effort and Tool Search writers log a warning and leave it alone, and `_clear_cli_overlay_effort` answers False because the file may still name the level. A level whose effort write was refused that way is pushed live instead (`_effort_overlay_too_large`): `change_effort` and a clear to a workspace default push `/effort` and keep the level stored, the unpinned start bind pushes it on every start and every in-place fresh conversation (`new_conversation`), and a pinned start pushes its resolved level after the spawn (`_apply_initial_effort`). A clear to Default with no workspace default, and a Default recorded during a turn, are refused: the file may still name a level for the model, so `clear_effort` answers `None` (the route's retryable 409), `forget_effort` answers False, and the stored level stays. The file stays byte-for-byte unchanged. The two writers start from `{}` only when the file is absent, its text does not parse as JSON, or its top level is not an object: any other read failure, an `OSError` included (`EACCES`, `EIO`, a Windows sharing violation), makes the writer raise, its caller logs a warning, and the file keeps every key it held instead of being rewritten with Kiro Crew's keys alone. The overlay's scope is the work dir, so every session in one project shares one entry per model. KAS never opens it and takes the level as the `effortLevel` config option, so the file is neither written, read back nor cleared for it: read back there, it started a new chat at whatever level another chat in the same work dir picked last. A KAS slot keeps its pick across a gateway restart through its own transcript metadata, which the dashboard hands the factory as `reasoning_effort_override`, and across a compaction restart or reset successor through the session's recorded override, which the dashboard effort route replaces with the live pick (`SessionManager.record_effort_override`). KAS also keeps a session's level in its own record: a live model switch keeps it and `session/load` restores it. Its `model` select names the model's own level (`defaultEffortLevel` in `_meta.kiro`, read by `_engine_default_effort`), so with no level resolved a start puts a session that runs another level back on it, and `clear_effort` writes it live when no workspace default and no inherited level applies (`_clear_to_engine_default`; the factory passes KAS its `inherited_effort` for this), which also covers a model switch with no level of its own. A Default pick, or a Bot saved back to Default, then reaches a resumed or switched chat rather than leaving the old level running. A session the dashboard does not start (cron, Slack, webhook) resolves its level from config (crew pin, role, `agent.reasoning_effort`) on every cold start: a level picked live on such a session from a dashboard slot reaches its successors, but a cold start from the channel side reads no dashboard slot, for effort as for the model. The `<key>` sub-object is **family-specific** (`effort_settings_key`): `output_config` for Claude models, `reasoning` for GPT and Ergo models — kiro silently ignores the wrong key, so a mismatched shape would survive a live push but drop on respawn. `_write_cli_overlay` removes stale effort from the other family key while preserving unrelated settings; `_clear_cli_overlay_effort`/`_read_cli_overlay` sweep both keys. Every in-product writer of that file takes the shared `.kirocrew-cli-settings.lock` sidecar (see [acp-client](acp-client.md)), under one of TWO ceilings: a native launch takes the startup one (it cannot wait, and a launch that loses the lock falls back to authored agents), while an operator action takes a ceiling far above projection's own sub-second critical section. `_clear_cli_overlay_effort` is an operator action, so it runs through `asyncio.to_thread` — waiting that long on the loop would freeze every session — and losing the lock there means a stuck holder rather than routine contention. The WRITE side is the same shape and gets the same treatment: `change_effort` applies the overlay off-loop under the action ceiling and refuses to push live at all unless it persisted (a write refused for size, above, excepted), rolling the per-model override back and raising, because the file is what a respawn reads — reporting a live change over a write that did not land promises a level the next reset undoes. The pre-spawn overlay writes keep the startup ceiling and run off the loop in `start()`; the provider constructor writes nothing. A launch cannot wait long, so a write that still loses the lock logs a warning and the spawn reads the file as it stood. That is what keeps its answer two-valued: a failure that happened by design would need a third state for "nothing changed", and one that means something is wrong does not. It returns whether the file stopped naming the model: an absent file, an absent entry and a malformed file are all successes (`_read_cli_overlay` reads a malformed file as `{}` too, so nothing re-seeds), while a lock failure and a read that fails on a file that EXISTS under the held lock leave the level on disk. `clear_effort` answers that case with a THIRD outcome (`None`), not a bool: both bool values make the handler commit the cleared slot value — the reset branch before its teardown, and the success path before its final 200 — so either would show "default" over an overlay that still holds the level, and `False` additionally resets into re-reading that same level. `None` means nothing changed on either side, and the handler answers it with a retryable 409 `effort_overlay_busy` that commits nothing and resets nothing. `change_effort` has no such case: it raises, because a change that did not persist is a failure rather than a no-op. Clearing to a resolvable workspace default runs under the same write-first discipline: it applies the overlay off-loop under the action ceiling and pushes `/effort` only once that landed, because a live push over a write that did not persist reports a default the next spawn replaces with the level just cleared — a failed write there restores the popped override and answers `None` as well. `clear_effort` must not report a clear on that answer — the level is still on disk and `_recover_effort_overlay` fills `_effort_per_model` on the first `start()`, so the session reset a clear asks for would re-apply it. It restores the popped entry and logs a warning naming the model, and returns True — not False: the handler resets the session on False, and that reset would re-read the same level, so the operator would pay a reset and still run the old effort. True here means "no reset needed", which is the true answer when nothing changed on either side; the warning is what asks for a retry. The `change_effort` rollback path restores the level the same way for the same reason, in both of its shapes: the one that clears an overlay its live push never applied, and the one that rewrites the overlay back to the prior level. When either write loses the lock the file keeps the attempted level and construction re-seeds from it, so the map follows the FILE and a warning names the level a respawn adopts — reporting an undo the next spawn contradicts would be worse than admitting the rollback is incomplete. Live change pushes `/effort` with the TuiCommand args form (`send_command(args={"level": …})`). kiro-cli answers a level it refuses with `success: false` and no JSON-RPC error, so `send_command` raises `AcpCommandRefused` (an `AcpError` tagged `command_refused`) on that answer. `change_effort` rolls the stored level and the overlay back, warns and re-raises. A cold start would replay a refused level, so no caller resets on one: the dashboard effort route answers the 400 `effort_refused` a relaunch refusal gets and keeps the slot's level, the live model switch and the workflow pool's warm reuse keep their session with a warning, and the `set_model` re-apply, the warm-pool claim and the knowledge worker pool warn and keep the level the session runs. A refused `clear_effort` push keeps the route's reset fallback, because the clear already dropped the stored level and wrote the default to the overlay. The factory threads `reasoning_effort_override` → `effort_per_model[current_model]`, keyed by the configured spelling; on the claude client path `start` moves that entry to the model the session records after `ensure_ready` (claude records the advertised spelling, e.g. `claude-opus-5-5[1m]` for a `claude-opus-5.5` pin), and leaves it in place when every spelling was refused and the session runs the backend default. For an advertised-option harness the factory carries the level forward and leaves judgement to `_resolve_effort` once `session/new` has advertised the option, so a cold start does not drop it on the registry's answer. When nothing is pinned (the resolved model is empty, as with an explicitly empty `agent.model` or a pin that collapses to `auto`), the factory passes a valid level, or any level on an advertised-option harness, as `unbound_effort` instead of keying it, because no model id exists until the backend answers `session/new`. Every effort read and write keys on `_effort_model`: the pinned model, else the backend-reported `served_model` once known. `_bind_unbound_effort` runs on every (re)start, after the session is ready and before `_apply_initial_effort`. It stores the level under the served model, replacing any level already stored there: a live change moves the unbound level with it, so a stored level that differs can only be one a previous run left in the workspace overlay, which construction seeds the map from on kiro-cli, and keeping it would run the session at a level the caller did not ask for. On the kiro family, whose level otherwise rides the spawn-time overlay, it pushes the level live through `change_effort` whenever the overlay does not already hold it, which also writes the overlay for the next spawn. That covers an unpinned kiro-cli, which is launched without `--model` and serves its own `chat.defaultModel` when one is set. Before that call the map holds the level the session was spawned with (the overlay's, or none), so a push kiro-cli refuses rolls back to that level rather than leaving the requested one in the map and the overlay while the session runs another. kiro-cli reports `currentModelId` `auto` for an `auto` session, and `served_model` filters that to `""`, so such a session still offers no effort, as before. A level the serving model does not take, or one with no served model at all, is logged as not applied once per provider. `clear_effort` drops the unbound level so the next restart does not bring it back, and a successful `change_effort` replaces it. Otherwise, when a valid requested effort cannot be threaded on a cold start (the resolved model is not effort-capable) the factory's gate logs one warning naming the level, the session, and the resolved model — reporting its own drop decision on surfaces that construct a fresh provider, an explicit `reasoning_effort_override` always warns (a caller's own dropped request is the event the gate exists to surface), while a drop sourced only from the config default (`agent.reasoning_effort`) is deduped once per (model, level) for the factory's lifetime so one static configuration fact does not repeat on every construction. A `reasoning_effort_override` on a warm-pool claim is applied post-claim via `provider.change_effort` (updating `_effort_per_model` and the `cli.json` overlay write) rather than bypassing the pool, recovering pool-hit startup latency; if the claimed model does not support effort, `change_effort` returns False and a corresponding drop warning is logged. The dashboard handler routes through `change_effort`/`clear_effort` and resets the session only when there is no live provider, `clear_effort` answers False, or a live push fails other than by a `change_effort` level kiro-cli refused. Non-effort-capable models persist the slot value without a live apply or reset.

**MCP Tool Search** (kiro-family backends — see https://kiro.dev/docs/cli/mcp/tool-search/): loads MCP tool specs on demand ("search-and-call") instead of sending every tool definition each turn, keeping the context window clear when many MCP servers are configured. Gated by the `agent.tool_search` config toggle (default **on**; auto-surfaces as a Settings toggle since the schema is generated from the dataclass).
- **kiro-cli (Rust engine):** applied via the **same** workspace `cli.json` overlay used for effort (`<work_dir>/.kiro/settings/cli.json`), written deterministically before every spawn and on each restart by `_write_tool_search_overlay` (called from `start()`), scoped to `ACP_BACKENDS_TOOL_SEARCH_OVERLAY`. The engine activates deferral only when the agent's `tools` also grants `tool_search`, so on this channel the loader invariant is the engine's. When enabled it writes the flat keys `toolSearch.enabled=true` plus `toolSearch.minPct`/`toolSearch.minTokens`, taken from `agent.tool_search_min_pct` / `agent.tool_search_min_tokens` (defaults `5` / `50000`, mirroring kiro-cli's own thresholds; clamped to 0-100 and >= 0, non-numeric falls back to the default); when disabled it writes `toolSearch.enabled=false` and drops both thresholds.
- **Why the thresholds are not forced to 0:** deferral costs a round-trip — a deferred tool's spec is absent from the model's tool list, so the first direct call fails with `A tool with the name '<name>' does not exist` and has to be recovered with `tool_search`. That only pays once the specs are genuinely large, which is what the thresholds express (kiro-cli defers when EITHER is exceeded). Setting both to `0` restores unconditional deferral for operators who want it. The thresholds are always written **explicitly** rather than omitted, so a value already in the file is replaced rather than silently kept.
- Writing both `true` and `false` makes the Kiro Crew toggle authoritative over any value in the user's global `~/.kiro/settings/cli.json`. The write is merge-safe with the effort `chat.modelDefaults` keys in the same file.
- kiro-cli reads workspace settings only from `<cwd>/.kiro/settings/cli.json`, so the overlay cannot move out of the work dir. When the work dir is a git work-tree top, the shared overlay lock adds the overlay and its lock to the repository's local `info/exclude`, keeping the user's `git status` clean (see [acp-client](acp-client.md)); an already-tracked `cli.json` is not hidden.
- **KAS:** never opens `cli.json`; it reads the setting from the ACP `initialize` request, `clientCapabilities._meta.kiro.settings.toolSearch` — a process-wide channel filled by `AcpRuntime._handshake_client_capabilities`, entered from the spawn path only when the harness answers `client_meta_settings` (the harnesses in `ACP_BACKENDS_CLIENT_META_SETTINGS`; every other host reads its constant with no new step), from the same `agent.tool_search*` values (`agent_sdk/tool_search.py`). KAS 2.34's deferral path reads none of `enabled`, `minPct` or `minTokens`: it defers **every** MCP tool whose `<server>::<tool>` id is not on `toolSearch.neverDefer` (and whose server is not an operator mandatory server), and injects its own `tool_load` / `tool_call` to reach them. So the client keeps the invariant: for a spawn agent whose spec grants no `tool_search`, and for every spawn agent while `agent.tool_search` is off (`acp/runtime_spawn_launch`: `not (loader_granted and enabled)`), `neverDefer` lists every MCP tool that spec can call (`agent_sdk/tool_search.kas_never_defer_ids`) — `@server/tool` as `server::tool`, a tool glob and a whole-server `@server` grant expanded from the names Crew already holds for that server (`acp/runtime_spawn_launch._known_server_tool_names`: the last probe's `tools/list`, read from the probe cache; it never imports a Crew server's declaration module into the gateway, because that package is writable by the agent's uid), `"*"` as every server in the spec's `mcpServers`; KAS has no server-level or wildcard `neverDefer` form, so a server Crew holds no list for stays deferred and reachable through KAS's `tool_load`, which is the host's behaviour without the list. On a custom agent (`acp/default_crew_servers.is_custom_agent`) the Crew servers Crew itself added are the exception: `crew_added_servers` names each whose entry is exactly the managed launch, and `agent_sdk/tool_search.custom_agent_never_defer_ids` leaves their whole-server and `"*"` share off the list, adds `CUSTOM_AGENT_JOB_TOOLS` (`spawn_run`, `spawn_sub_agents`, `spawn_status`, `mcp_server_wait`), and keeps every tool the author named one by one, so Crew's own tools are deferred there as on the default agent while the author's stay direct; a custom agent whose spec grants the loader (`"*"`, `@builtin`) is sent those same job tools (`job_tool_ids(..., custom=True)`), because `crew_added_servers` is asked for every spec on a host that reads the channel. The handshake reads the spec and asks `crew_added_servers` inside one `build_reuse.one_build` block, so a spawn for a custom agent reads each installed app once to learn that no app owns the agent (`manager_lookup._declared_agents`), and nothing is kept past the block. With `agent.tool_search` on, a spec that grants the loader is sent the spawn agent's declared job tools on `neverDefer` (`agent_sdk/tool_search.job_tool_ids`, reading the one `JOB_TOOLS` table; [mcp.md](../../architecture/mcp.md#what-belongs-in-kirocrew-core-and-what-does-not) states its rules and budgets), so the calls that agent's prompt makes its procedure (and, for the default agent, its most used small tools) cost no load round trip, and no `neverDefer` at all when it declares none or when the operator set `ASBX_KIRO_MANDATORY_MCPS`. `enabled` is still sent, as `true` only when the spawn agent's spec grants `tool_search` — named in `tools`, or via `"*"` / `@builtin` — and does not take it back in `excludedTools`; it is sent as an explicit `false` otherwise — never omitted, so a host default cannot flip a session into "deferred, unreachable". The spec judged is the one the KAS projection puts on the wire (`AcpRuntime._projected_spawn_spec`: the freshness gate's snapshot for a derived agent, else `acp/harness/kas.resolve_projected_spec`, the call the projection itself makes, after the same `ensure_agent_materialized` self-heal the projection runs; for a Bot's worker process started for one session, that session's worker spec with the Bot's own file merged in, `mate_worker_projection`, as the projection merges it, while a process other sessions run on keeps the stock worker spec) — so a project checkout's `.kiro/agents` spec is judged exactly when it is the one projected; an unreadable spec grants nothing. The setting is process-wide, so every later `create_session` on a deferral-enabled process judges the payload it is about to send: a projection that grants no loader — another agent, or the same agent whose spec has since lost the grant — is refused with `AcpToolSurfaceBindingError` (an `AcpWorkspaceBindingError`), which the run-runtime caller already answers by giving that session a runtime of its own. The check lives in `AcpRuntime._kas_custom_agents`, the projection seam both `create_session` and `load_session` go through, so a resumed session is judged the same way. It is deliberately one-directional: a process whose handshake sent `enabled: false` may serve a later session whose agent does grant the loader — that session simply runs with full tool specs, today's behaviour and never a loss of tools — whereas the reverse pairing loses every MCP tool, which is the only shape worth a refusal. Every KAS-capable runtime constructor threads the same resolved settings — the foreground provider, its resume-respawn fallback, the companion-runtime kwargs mirror (`session_allocation._collect_parent_runtime_kwargs`, reading the parent's `LLMProvider.tool_search_settings` capability — default `None`, answered by `AcpProvider`; harness-parity H14) and the background runtime (`session_background`) — so no KAS process is left to the host's default. KAS does not read the toggle or the two thresholds — deferral there is all-or-nothing, with `toolSearch.neverDefer` as its keep-list — so Crew carries the toggle through that list: an operator who turns `agent.tool_search` off gets every MCP tool the spec can call on `neverDefer`, loader or not, and the values are still forwarded verbatim so the setting means one thing. One exception defers for a spec with no `tool_search`: a dashboard chat's own process whose every row of `acp/kas_engine_loader.GATE_ROWS` is clear (the founder's chat key, read as `""` on the KAS handshake for a task run's bootstrap provider, `founder_hosts_other_sessions`; a server whose `@<name>` would exclude the loader pins) is sent `enabled: false` with a short `neverDefer` (`kas_engine_loader.never_defer_ids`), relying on KAS's own loader; the refusal above reads `enabled` and so lets its sessions start, and `AcpRuntime.defers_mcp_tools` keeps other chats (`chat_joinable`), sub-agents (`kas_subagent_sharing`) and run steps (`session_allocation`) off that process.
- **Non-kiro-family backends** — no-op on both channels. `_apply_tool_search_overlay` returns early when the backend does not read the overlay, the handshake channel is filled only for members of `ACP_BACKENDS_CLIENT_META_SETTINGS`, and both are silent when no toggle value was threaded in (`tool_search is None`).
- **Native-resume compatibility:** for a direct dashboard turn with Tool Search enabled (dashboard session identity and no resumable linked-channel identity), the kiro backend does not use `session/load`. Before provider acquisition, dashboard chat resolves the slot's dedicated Slack field unconditionally and uses the channel-neutral `SessionMap.mirror` link only when `mirror_accepts_inbound` is true (`dashboard/session_channel.session_channel_id`, which every start ahead of a turn asks too). Thus inbound-capable Telegram/Discord links remain distinguishable when they reuse a `dashboard:*` key after restart, while outbound-only iMessage/WhatsApp mirrors still take the direct-dashboard recovery path. A loaded transcript can return without Tool Search's activated schemas: `tool_search` reports a match, but the next inference still cannot invoke that tool. The provider instead creates a fresh native session and sets `_history_replay_needed`, so `SessionManager` marks conversation replay pending against the rebuilt tool registry. That decision is the pure module-level `resume_takes_tool_search_replay` in `agent_sdk/tool_search.py` — below both callers, because the dashboard may not import the ACP layer (`scripts/check_agent_sdk_boundary.py`) — (Tool Search on, `ACP_BACKEND_KIRO`, no channel identity, a key `telemetry_channel_of` classifies as `dashboard`) — the ONE definition, read by `_start_kiro_runtime_impl` once a resume sid is in hand and by the dashboard's resume prefetch (`chat_turn.eager_spawn._eager_spawn`) BEFORE any runtime exists: a speculative load the provider replaces this way can only come back `resumed=False` and be refused after a full spawn and teardown, so the prefetch logs `left to first turn (tool-search replay)` and spawns nothing, and the first real turn takes the fresh-session path described here. On that turn the replay lease also outranks a `resumed` observation: `chat_runner._run_chat` treats the provider as holding no history whenever the lease is armed and its replay not yet delivered (`_replay_pending`), so the turn builds the full first-turn context with the replay and never takes the slim-resume path that tells the model its history was restored. Only this direct-dashboard compatibility branch also makes `defer_replay_sid_promotion` true; `SessionMap` keeps the prior full-history SID durable while that lease is pending, allocation does not publish the fresh SID yet, and `close_all()` refuses to overwrite the retained mapping while `provider_switch_replay` remains armed. Generic `session/load` recovery still requests history replay but publishes its fresh SID immediately because non-dashboard dispatchers do not own the dashboard settlement contract; a later channel restart therefore resumes the recovered native transcript rather than the stale pre-recovery SID. Replay settlement runs from the dashboard turn's `finally`, so exceptions, task cancellation, early returns, and synthetic terminals cannot bypass it. A landed, non-synthetic replay-bearing `end_turn` promotes the fresh SID, as does confirmed `/clear` after native history deletion. Cancellation, incomplete streams, and every other non-committed terminal leave the prior SID in place and re-arm replay, so a second gateway restart cannot strand a slash-only or discarded transcript. A non-committed terminal that still kept its prompt on the live session (`_kiro_cli_kept_the_prompt`, the first-turn history rule) notes the replay delivered to the provider's current `context_incarnation`: the lease keeps the prior SID, but later prompts on that native conversation do not rebuild the replay (a respawned process is a new incarnation: a turn admitted before the respawn commits and notes nothing, and the next turn sends the replay again), and the next landed non-slash `end_turn` promotes the fresh SID. That lease drives every replayable dashboard session-start prompt block (history, ContextBuilder, member context, folder, persona, and context telemetry). `AgentSpawn` hooks remain keyed to the actual provider spawn so script side effects execute once; a slash-first turn does not re-fire them during replay. Non-destructive native slash commands bypass `ContextBuilder` and leave the lease intact; a confirmed `/clear` consumes it at `EVENT_CLEAR_STATUS` so later replay cannot restore deleted history. Authorization, shutdown, or pre-dispatch Stop aborts preserve it. Async stream creation is not acceptance: a replay-bearing non-slash turn records acceptance in runner-local state only when its stream yields the first provider event, while the shared lease remains armed throughout the in-flight turn. A turn admitted on a lease whose replay an earlier turn delivered records acceptance at admission instead, so its settlement can promote the fresh SID; a slash command's answer never promotes it. Empty streams and pre-output failures therefore retain replay without settlement, and a concurrent shutdown can observe only the still-pending old SID. Final settlement synchronously promotes the fresh SID and consumes the lease only for a landed, non-synthetic, non-empty `end_turn`; every empty-response verdict is unlanded for replay durability, including the terminal give-up rung when retry budget is exhausted or auto-continue is disabled. If an accepted turn ends cancelled, the still-armed lease carries forward because kiro-cli discards that turn; the next prompt receives the full older replay plus its cancelled-turn preamble, unless an earlier turn already delivered the replay. This trades the native resume latency win, and the model's native history, for a usable dashboard tool surface: the replay keeps the newest messages within its budget and never undoes an explicit clear, but it carries no tool calls, no tool results and no reasoning, and its `[CONVERSATION HISTORY …]` header tells the model so ([context-management](../../architecture/context-management.md), block 21). Setting `agent.tool_search=false` keeps dashboard-native `session/load`; a dashboard-keyed resumable channel turn and every channel dispatcher remain on native resume regardless of Tool Search.

- **Resume guard:** `session/load` (resume) is replaced by a fresh session plus a conversation replay for a direct dashboard kiro-cli session with Tool Search on (`agent_sdk.tool_search.resume_takes_tool_search_replay`). Otherwise kiro-cli attempts it only when the prior session transcript exists on disk (`~/.kiro/sessions/cli/<sid>.json`); KAS and the `ACP_BACKENDS_HARNESS_OWNED_SESSIONS` hosts attempt it from the sid alone. A stale persisted sid with no transcript falls back to `session/new`, preventing a fresh conversation from replaying old turns (which inflated base context).
- **Working dir:** `AcpProvider.cwd` overrides the `LLMProvider` ABC default so `session_map` persists the real workspace path. AcpProvider's work_dir lives on the inner client (`_client._work_dir`), so a consumer reading `_work_dir` off the provider gets `""` for every ACP session; `provider.cwd` is the member to read. It reports the directory THIS session was bound to, not the runtime's: `AcpRuntime` records `bound_cwd` on the `AcpSessionHandle` at `session/new` and `session/load`, `AcpSessionProvider.cwd` reads it off the handle, and `AcpProvider.cwd` forwards that, falling back to `_client._work_dir` only before startup, on a raw `AcpClient`, or for a handle with no recorded directory. A shared runtime hosts sessions opened against different projects, so the runtime's own directory would make reuse validation evict a live session that bound elsewhere.
- **Keepalive reach:** `/api/session-keepalive` finds the `AcpProvider` the gateway's registry holds, so `AcpProvider.note_tool_heartbeat` hands a Kiro Crew tool's heartbeat to its live client (`AcpSessionProvider.note_tool_heartbeat`, the session handle's per-call silence timer); a client with none stamps nothing. `AcpProvider.mark_keepalive_routed`, which only that registry calls as it publishes the provider (`kiro_crew.keepalive_route`), is stored like `child_fidelity_aware` and re-applied to the `AcpSessionProvider` the kiro runtime start creates; an unmarked handle does not time calls on Kiro Crew's own servers ([acp-client](acp-client.md), "Per-call silence timer").

## Config (`config/loader.py`)

```json
{
  "agent": {
    "provider": "acp",
    "model": "auto"
  }
}
```

- `agent.provider` is fixed to `"acp"` (enum `["acp"]`); the provider is not a choice.
- `agent.acp_backend` is the harness choice, resolved through `agent_sdk.backends.resolve_selected_backend` (the top-level `acp_backends` module is a re-export shim kept for existing call sites). A stored Kiro CLI pick (`"kiro"`) resolves to KAS once the gateway confirmed the host's kiro-cli offers v3 and while KAS is selectable, so the factory builds a KAS provider for it with KAS's launch, projection, permissions and compaction; it builds the Kiro CLI provider without that confirmation ([harness-parity](harness-parity.md) H1). The Kiro CLI provider, its skill-view aliases and the `cli.json` overlay stay for that case.
- `create_provider_factory()` returns a `Callable` that builds an `AcpProvider` for the resolved backend.

An agent spec's model is consumed by kiro-cli before Kiro Crew reaches
`session/new`, so the live-session entitlement guard cannot diagnose a wrong
wire spelling at spawn time. Agent create/update validate a pin before
persisting it: they reuse the role-model validator for advertised ids and
`model_registry.acp_id_correction` for the offline positive case where the
registry recognizes a non-ACP spelling and can name its ACP id. With no live
catalog on a backend in kiro-cli's `acp` namespace, they also refuse a pin
`model_registry.lacks_acp_id` flags: a registered model with no ACP id. Ids the
registry does not know are allowed with no live catalog because they may be
valid regional or newly released ids; empty and `auto` continue to defer. Doctor
applies the same correction audit to every discoverable user- and project-scoped
spec.

## MCP Server Registration

MCP servers are passed directly in the `session/new` params. The managed servers
are the entries of `agent.py:_MANAGED_MCP_SERVERS` (see also
[`docs/architecture/mcp.md`](../../architecture/mcp.md)): `kirocrew-core`,
`kirocrew-cron`, `kirocrew-guide` and `kirocrew-mate` are unconditional, `kirocrew-computer` is spec-gated
(`_computer_use_spec_gate`), and the others (`kirocrew-dashboard`,
`kirocrew-work`, `kirocrew-crew-log`, `kirocrew-debug`, `kirocrew-panel`,
`kirocrew-secrets`) are opt-in per their entry.
User-configured servers from the agent config are merged in.

## SessionManager (`session.py`)

- Provider-agnostic via factory (one provider, `AcpProvider`, over the resolved backend)
- Calls `repair_agent_configs()` on gateway startup and periodically
- Resume: calls `set_resume_session_id()` before `start()`

### Workflow one-shot session teardown is best-effort

`workflows/agent_pool.py::_run_unpooled` (a `ctx.agent(session=...)` named
call, or the identity-cap overflow valve) tears its session down in a
`finally`: `release(key, cleanup=False)` for a named conversation (the turn
lease is returned, the conversation is kept), `destroy(key)` for a one-shot
`wf-unpooled:` key. That teardown is best-effort: a `release`/`destroy`
exception is caught and dropped so it can never replace the step's real
outcome. A successful result is still returned, and the body's own exception
(a provider failure, a `WorkflowScope.validate()` rejection after the step)
propagates unchanged; `CancelledError` is not caught, so a cancel still
propagates after the teardown attempt. The failure is logged at WARNING with
the exception TYPE only, no message and no `exc_info`, because this logger sits
on the task diagnostics path and a session error's text can carry conversation
content or credentials. Pinned by `test/test_workflows_agent_pool_unpooled_teardown.py`.

### Workflow sessions publish their own turn identity

A workflow worker's kiro-cli process has no ambient `KIROCREW_SESSION_KEY`
(`AcpRuntime` does not export one). Its eligible managed MCP elements carry an
ordinary signed per-session token, including when the broker is disabled.
Every workflow send surface also calls
`messaging.identity.publish_turn_identity(sessions, key)` at the same point in
the turn as the chat and channel dispatchers: after `get_or_create` returned the
session, before the prompt is built or streamed. `_WorkflowSessionWorker.send_message`
publishes per turn (a hard reset respawns the process, so the pid can change) and
`_run_unpooled` publishes for a named `session=` chain and for the identity-cap
overflow session. The key published is always the worker's own
(`wf-pool:{run}:{n}`, `wf-unpooled:{run}:{n}`, the named key, or the
`WorkflowScope.worker_key` hash), never the parent chat's. The writer keeps its
fail-safe contract: a session without a pid, or a fake without `get_pid`,
skips publication and never fails the turn. Pinned by
`test/test_workflow_memory_backend_reset.py::test_workflow_worker_publishes_identity_before_mcp_http`
(real child transport) and `::test_unpooled_paths_publish_identity_before_prompt`.

## Subagent Approval Mode Inheritance (`subagent_manager/turn_session.py`)

Subagents inherit the global `approval_mode=auto` config as a fallback (after the spawn's own `approval_mode` and yolo, and only while a session Trust is permitted) when:
1. No parent session key exists (spawned independently), OR
2. Parent session key exists, but the session is no longer in the store (garbage-collected) and neither the parent nor the chat its chain of sub-agents started from is an open dashboard chat whose own mode asks

If the parent session is alive but returned no policy, deny-by-default applies — the session is intentionally non-auto. An open dashboard chat whose session is not live (after a gateway restart, before its first turn) is not gone: where its own mode asks, its sub-agents ask. The whole chain is in [subagent](subagent.md), `parent_policy`.

## Turn helpers: `llm_helpers.py`

`kiro_crew.llm_helpers` runs one prompt to its answer on any `LLMProvider`: the
unattended surfaces (cron, heartbeat, the task runner, sub-agents, workflows, one-shot
background prompts) call `stream_and_collect` or `run_bg_oneliner` through it, and the
interactive `chat_runner` loop reuses its error classifiers and backoff curves. The
module is a mirror facade (`kiro_crew._facade_mirror`) over the owners in
`llm_helpers_parts/`, so every name still imports and patches as
`kiro_crew.llm_helpers.<name>`, and no owner imports the facade. New code goes to the
owner of its responsibility:

| Owner | Owns |
|---|---|
| `backend_errors` | which backend failures a turn retries and how long it waits: the prompt-busy and transient budgets and their backoff (the throttle curve included), the transient, throttle, session-not-found, connection and context-overflow classifiers, the network-drop recovery window |
| `turn_usage` | what a turn cost and which backend served it: the billing-stats walk, the turn's summed `TurnUsage`, the usage row's backend label, the `interaction` telemetry event |
| `model_fallback` | the `agent.fallback_model` chain and its story, the restore probe, the substitute `set_model` seam, the route-baseline latch and the per-session model-switch lock |
| `tool_input_denials` | the deny checks a tool call's title and input run through before anything approves it |
| `tool_approval` | `ToolApprovalPolicy`, `_resolve_permission`, and refusing a call by steering the host first |
| `turn_results` | parsing JSON out of model text, and saving a turn to history off the event loop |
| `turn_stream` | `stream_and_collect` and `stream_and_collect_json` |
| `background_turns` | `run_bg_oneliner` and `background_turn` |

A turn that ends at `timeout` or `stale_recover` raises in both collectors. One cut at a
limit (`max_tokens`, `max_turn_requests`) returns its text from `stream_and_collect` and
`run_bg_oneliner`, and raises the same non-transient `AcpTimeoutError` from
`stream_and_collect_json` and from `run_bg_oneliner(limits_fail=True)`: a record nested in
a cut JSON object would otherwise parse as the answer.

While the memory posture is critical, `background_turns` skips helper work:
`run_bg_oneliner` at `BACKGROUND` start priority and every `background_turn` raise
before acquiring a session, on the same `resource_status.admission_check` verdict that
defers cron firings and task-runner steps (fail-open, off with
`agent.admission_gate: false`), and the gate logs one INFO line per skip. The raise
lands where a failed acquisition already does, so the skipped call sends and bills
nothing and each caller's own failure path runs (history consolidation backs off and
retries). The automatic title paths (`chat_title.py`, `messaging/auto_title.py`) log it as
one WARNING line with the reason and no traceback. A one-liner its caller starts at
`FOREGROUND` is never skipped, and neither is a call passing `memory_gate=False`: the `nudge.wake` judge, whose refusal would fire the
full wake turn it exists to suppress, and an explicit retitle (`chat_title_explicit`), which a
person is waiting on.

The owners read the ACP layer's names (the `EVENT_*` kinds, `LLMEvent`, `LLMProvider`,
`AcpError`, `TurnUsage` and the rest) from `agent_sdk/drivers/acp_turn_vocab.py`, so no
owner imports `kiro_crew.acp` or `kiro_crew.providers` itself
(`scripts/check_agent_sdk_boundary.py`).

## Automatic recovery

Provider-level recovery mechanisms that fire automatically without user intervention:

**Interactive transient-5xx retry:** the interactive dashboard/Slack `chat_runner` stream loop retries a transient backend 5xx (InternalServerError / DispatchFailure / ConnectionReset, JSON-RPC `-32603`) through the shared `llm_helpers` transient classifier + backoff, **without** resetting the still-alive session. Auth/validation errors are excluded (fail-fast); on retry-budget exhaustion a clean error surfaces on a still-resumable session. A throttle (`AcpError.throttle`, read by `acp_error_is_throttle`) waits on `throttle_retry_delay`, the same doubling curve from `THROTTLE_RETRY_BASE_DELAY` (6 s, about one KAS attempt's own internal retries) instead of 2 s. Each verbatim re-send of a turn that failed before any output, a throttle or any other transient error, first calls the provider's `discard_unanswered_prompt`: on KAS that sends `_kiro/checkpoint/revertMultiple` for the failed prompt's row id (the `user_message_id_assigned` session_info_update), so the model's history keeps one copy of the prompt rather than one per attempt. It sends nothing off KAS, without the advertised `_meta.kiro.checkpoints`, after a later turn or a steer, or once the engine answered that prompt (text, a tool call, a sub-agent's dispatch or activity, or the turn's end) or its consumer left the turn, so a retry that failed before its own prompt went out (a control-plane timeout) never rewinds an answered turn before it; a failed rewind leaves the copy, so the retry goes out either way. Only a fresh session's first prompt runs its `agentSpawn` hooks, so a rewind that drops a prompt which carried their output (that prompt, or a later one that sent the kept copy) owes the kept copy to the re-send (`agent_spawn_context_owed`) while the session still runs that provider: the re-send carries it without running the hooks again, and the mark settles once the provider keeps a prompt that carried it. A rewind that is declined or fails leaves the mark as it is, since the backend may never have stored that attempt; when it did and the output was already owed, the next attempt sends it again. The unattended `stream_and_collect` path uses the same classifier and waits on the same curves (`throttle_retry_delay` for a throttle, `transient_retry_delay` otherwise; a fallback candidate's retry keeps the 2 s wait), but its same-model and fallback-chain retries replay the original prompt only while no assistant text or tool call has occurred across any attempt. Each of those re-sends first calls the provider's `discard_unanswered_prompt`, as the interactive retry does, so a background turn's model also reads the failed prompt once. Any fired tool call makes a later transient error terminal on that path, including when the tool completed without producing text. A prompt on that path that ends because a call's own silence timer ran out is not the turn's end either: `stream_and_collect` sends the same session the timed-out continuation, at most `STOP_RECOVERY_MAX_RETRIES` times, joins its text after the stalled prompt's, sums the billing of both, commits the stalled prompt's steer and gate observations as work that stands, and calls `on_complete` only with the completion the turn ends on (see [acp-client](acp-client.md), "Per-call silence timer").

A transient 5xx that arrives *after* the turn already emitted output (the `_turn_emitted` guard is set once any assistant token streams or a tool call fires) does not drop the turn: it **RECOVERS ONCE**: the streamed partial is preserved as a finalized assistant message, a brief recovery notice is appended, and a *continue* instruction (not the original prompt) is re-queued onto the SAME live ACP session — which still holds the interrupted turn's context (original prompt, streamed partial, and any completed tool results) — so the model resumes from where it stopped rather than restarting. The continue waits `throttle_retry_delay(1)` (about 6 s) after a throttle, and `transient_retry_delay(1)` (about 2 s) after any other transient or when it moves to a fallback candidate. The recovery is one-shot per genuine user turn: the allowance is consumed only when a recovery is actually enqueued and is refreshed at the start of the next real user turn, never on the synthetic recovery turn, so a repeated post-token 5xx during recovery surfaces a clean error instead of looping. When Stop is active or the turn is nested (`_prompt_depth != 0`) the partial + notice are still shown but nothing is re-queued (the allowance is left unconsumed). This recovery **also applies to turns that already fired a tool call** — an ACCEPTED TRADEOFF (owner decision), rather than failing fast: a mid-stream 5xx is rare, and the continue instruction tells the model to resume and not re-run tools that already completed. A residual double-execution risk remains only for a side-effecting/destructive tool that was still *in flight* when the 5xx hit; the owner accepts that narrow risk in favor of recovering the turn.

**Compaction-failure notice backoff** (dashboard-chat; `dashboard/chat_utils._broadcast_compaction_result`): repeated per-turn compaction failures are collapsed rather than repeated. Per slot, `_compaction_fail_streak` counts consecutive failures and the first `_COMPACTION_NOTICE_SHOW_FIRST_N` (=2) are shown verbatim ("❌ Compaction failed: …"); further failures within the `_COMPACTION_FAIL_COOLDOWN_SECS` (60s) `_compaction_fail_cooldown_until` window are suppressed, and when the cooldown elapses a single collapsed "failed Nx in a row … Consider `/compact` manually" message is shown with `/compact` guidance. A `completed` status resets the streak/cooldown. A suppressed notice is still on record server-side: `acp/client_usage.py:_handle_compaction_status` logs the raw failed-compaction notification params at WARNING in persistent memory (kiro-cli carries no dedicated error field on failure), and on the pooled path `AcpSessionHandle` writes one WARNING per failed kiro-cli frame naming the session and the reason, from its dispatch loop for a frame the session owns (a fanned-out `fanout_no_owner` copy logs nothing) and from its `wait_for_compaction` drain; the reason is left out unless the runtime's `recording_allowed` is set (persistent memory). The reason a failed notice shows comes from ONE reader, `acp/transport_errors.compaction_failure_detail` — a ranked walk of the payload's reason-bearing keys, redacted and capped, falling back to the raw payload shape when none is named — so the notice and the retry verdict (`compaction_failure_is_transient`) read the same view of the frame. The streaming dispatch loops (`AcpClient`, `AcpSessionHandle` and its KAS `summarization_failed` branch) put that reason in the event's `title`, and both `wait_for_compaction()` implementations (`AcpClient` and `AcpSessionHandle`; `AcpProvider` and `AcpSessionProvider` pass the result through) put it in the result's `summary` when the notification's own `summary` is empty — kiro-cli populates `summary` on success but leaves it empty (or `null`) on failure, which otherwise left the manual `/compact` notice at a bare "Compaction failed." while the automatic one named the cause. A `failed` notification whose `summary` is non-empty is returned as-is (redacted), a `completed` result is unchanged, and a payload naming no reason yields the reader's own fallback text ("no reason reported by the agent (raw: …)") on both paths. This is a UX/spam guard only — the underlying compaction still runs every turn on kiro-cli's schedule — and is distinct from SessionManager's proactive auto-compact cooldown.

**Compaction resets — then accurately re-reports — the context meter**: a `completed` `_kiro.dev/compaction/status` drops the stale token stats at the provider chokepoints — `AcpClient._handle_compaction_status` (every dispatch loop plus `wait_for_compaction`) and the mirrored sites in `AcpSessionHandle` (prompt dispatch loop and its `wait_for_compaction` queue-drain path) — via `AcpPromptStats.reset_after_compaction()`: `context_used_tokens`/`context_pct` zero out and `context_tokens_from_usage` clears (so fresh metadata can re-derive instead of being gated by the pre-compaction `usage_update`), while `context_window_tokens` is kept (the model did not change, so the served window still holds). kiro-cli then emits a fresh `_kiro.dev/metadata` with the real post-compaction `contextUsagePercentage` about a second after the completed status (live-probe confirmed), so `wait_for_compaction` grace-drains up to `_POST_COMPACTION_METADATA_GRACE_SECS` (5s) for it on `AcpClient`, `AcpSessionHandle`, and `AcpProvider`'s cached mid-turn result path (which delegates to the inner client via the `AcpSessionProvider` pass-through); both cached mid-turn paths (`AcpSessionHandle`'s and `AcpProvider`'s) skip it for a `compacts_inline` backend, whose compaction and post-compaction reading both arrive inside the turn and which sends no `_kiro.dev/metadata`; the drain only ends on a metadata frame actually carrying a `contextUsagePercentage` (a credits-only frame is consumed but does not end it), re-queues non-metadata frames before any poison sentinel, and lets process death (`AcpError`) propagate; `_backfill_context_window` prefers the **kept served window** over the model registry when deriving tokens from that percentage, since the served size can differ from the static entry (e.g. opus served at [1m] vs a 200K registry row). The dashboard's manual `/compact` path then broadcasts the REAL post-compaction numbers when the drain captured them, and only falls back to `context_usage {pct: 0, reset: true}` (the same contract as the threshold auto-compact callback and the in-turn `_broadcast_compaction_result` chokepoint) when no metadata arrived — the meter then self-corrects on the next turn's telemetry. A failed/timed-out compaction leaves the counts untouched and re-sends them as-is. `_context_usage_payload` treats `used == 0` with a known window as "not measured yet" and omits the token fields, so the unconditional end-of-turn broadcast cannot overwrite a reset with a false "0 / W tokens" claim.

## Installation

Kiro Crew drives `kiro-cli` over ACP — install it per its own docs, ensure it is
on `PATH`, and run `kiro-cli login`. `kirocrew doctor` reports its status.


## AcpProvider: shared-runtime startup

`AcpProvider.start()` branches on the backend. Every shared-runtime branch below
enters the same `AcpRuntime.spawn()` cold-start coordinator (default 2 concurrent
spawn+initialize handshakes per gateway loop); admission is backend-neutral, so an
adapted runtime harness neither bypasses the bound nor changes the Kiro path.

- **A runtime backend (`is_acp_runtime_backend`, i.e. membership in
  `ACP_BACKENDS_ACP_RUNTIME` — kiro, KAS and codex)** → `_start_kiro_runtime()`.
  This spawns an `AcpRuntime` (carrying the provider's sandbox mode, extra env,
  and MCP-gateway overlay/socket), resumes via `runtime.load_session()` when a
  prior transcript exists or otherwise `runtime.create_session()`, applies the
  configured model, and replaces `self._client` with an `AcpSessionProvider`
  (which implements the same interface as `AcpClient`, so downstream callers are
  unchanged). Any failure after `spawn()` kills the runtime so a half-initialised
  session never leaks an orphaned `kiro-cli`.

  This path builds a mirrored host's MCP array through that host's mirror.
  `AcpRuntime._mirrored_session_mcp` answers `None` for a backend with no mirror
  (`providers.mirrors.registry.has_mirror`), so kiro and KAS keep the pooled path
  they always had — byte-identical, no new conditional and no new failure mode on
  the shared construction path (harness-parity H13). For a mirrored backend it
  resolves the broker stubs, mints this session's stub token onto them, and hands
  them to `mirror.session_projection(...)` as `stub_elements` so ONE owner narrows
  both halves of the array: a stub carries the same `name` as the spec entry it
  rewrites, so appending stubs after a projection withheld that name would re-add
  the server as the unrestricted one of the two. `session_key` and `channel_id`
  ride the elements because a codex stdio server starts from `env_clear()` plus an
  allowlist and can learn its session no other way. `permission_surface_owned` is
  the harness's answer for this session: False wherever the runtime authors no
  native permission file, so a mirror in claude's class fails closed there rather
  than delivering tools Crew's gate cannot see; `ClaudeHarness` answers True only
  for a session whose own settings seed governs its permission surface. The
  harness still narrows transports afterwards (`session_mcp_servers`), which is
  the last word on what this session's handshake advertised.

  Two things come out of the projection that are not wire data. The per-tool deny
  set lands on `AcpSessionHandle.spec_denied_tools`, and
  `AcpSessionHandle._deny_spec_disabled_tool` refuses those calls at
  `session/request_permission` — before the event is yielded, so no consumer
  auto-approve and no human is asked to re-decide what the spec settled. It reads
  the call's identity through the same `_dispatch.identified_mcp_call` the
  `AcpClient` path reads, so the restriction cannot hold on one transport and not
  the other. The derived-spec snapshot the array was built from is re-checked once
  `session/new` / `session/load` returns
  (`AcpRuntime._require_unchanged_mirrored_spec`): for a mirrored host the array
  IS the derived spec, so a spec write landing between the build and the host
  consuming it ends the session instead of running restrictions nobody agreed to.
- **A non-runtime backend (not a member)** → `AcpClient.ensure_ready()`, one
  process per session with no shared runtime. The branch is expressed as
  positive membership, not `not is_claude_backend`, so a harness added later
  does not inherit the kiro-family path (harness-parity H5).

`AcpProvider.is_acp_runtime_backend` reads `ACP_BACKENDS_ACP_RUNTIME` directly.
There is no indirection function and no env switch in front of it, so the
FOREGROUND start path and the background path (`session._bg_runtime_backends`)
read the same frozenset — background narrows it further with
`ACP_BACKENDS_SESSION_EVICTION`, for the reason given in `session.md`,
"Multiplexed _bg runtime". Two sites narrow by that set, not one: warm pooled
reuse (`AcpSessionProvider.new_conversation`) reads it for the same reason from
the other direction — running on the shared runtime is what makes a resident
session possible, and only an evicting teardown makes reusing one cheap rather
than cumulative.

That predicate answers ONLY the transport question: which start path a session
takes. It does **not** answer who reads the kiro-family workspace `cli.json`
overlay. Codex runs on the shared runtime, reads no such file, and takes effort
over `session/set_config_option`, so the two sites that keyed overlay work off
the runtime predicate key off `ACP_BACKENDS_KIRO_FAMILY` instead, and each
overlay writer is scoped again to its own reader set (harness-parity H6). A
harness author looking for "the one gate" is looking at the frozensets
themselves; `harness_for()` serves a host whether or not a capability set names
it.

**A provider switch on codex is process-wide, not per session.** codex-acp's
`providers/set` restarts the shared `codex app-server`: it waits on every active
prompt, stops every session's async tasks, restarts the child, then resumes each
session individually — and a per-session resume can FAIL while the restart as a
whole reports success. On a per-session adapter the blast radius is the one user
who asked for the change; on the shared runtime it is every session on that
process, so one chat's provider change is a liveness event for all the others.
Nothing sends `providers/set` per session, and nothing should start.

`AcpProvider.is_session_sharing_eligible` is membership in
`ACP_BACKENDS_SESSION_SHARING` (harness-parity H6), not `not is_claude_backend`:
a capability granted by the absence of one backend is inherited by every backend
added later. It is what `SessionManager.is_session_sharing_eligible()` consults
to decide whether a parent session can host multiplexed subagent sessions. Kiro
and codex are the members.

Membership is about the PERSISTED THREAD, not about a session that stays alive.
Teardown still sends the disposing verb on both members — a subagent session left
resident on the shared process after its parent ends would hold its own MCP fleet
on a runtime nobody is using — and `spawn_continue` re-reaches the conversation by
loading the record the host kept: kiro-cli's transcript under
`<kiro home>/sessions/cli`, or the thread `codex` persists under `CODEX_HOME`. So
the question membership answers is: after this backend's teardown verb, can a
`session/load` still restore the thread?

Codex answers yes, measured on codex-acp 1.11.0 against codex 0.154.0:
`session/close` evicts (the sessionId stops answering), a `session/load` on that
closed id succeeds and the session then answers a question about the first turn,
and the same load succeeds from a RESTARTED adapter process over the same
`CODEX_HOME` — which is the shape a continuation actually takes, since the runtime
that served the subagent is usually gone. `session/delete` archives the thread and
a load afterwards refuses, but on codex-acp 2.3.0 the archive only moves the
rollout to `CODEX_HOME/archived_sessions/`, so the text stays on disk. Crew does
not send `session/delete`. A release or prune deletes the rollout files itself
(`agent_sdk/codex_transcripts.py`). `ACP_BACKENDS_HARNESS_OWNED_SESSIONS` is
what carries the restore: codex resolves a load from the sessionId alone.

KAS answers no, and that is the whole of its exclusion: `_kiro/session/delete`
REMOVES the persisted record, so there is nothing for a load to restore and a
shared subagent would strand `spawn_continue` on `conversation_gone`. A different
gap, owned by whoever gives KAS a non-destroying teardown. A KAS engine that advertises
`sessionCapabilities.close` has one, `session/close`. Crew sends it to keep a finished
task-runner or workflow session's record for `session.kas_delete_delay_secs`
([session.md](session.md#released-kas-session-records)), and to reload a live session
with a changed MCP projection (`AcpRuntime.evict_session`); the sharing membership is
unchanged. The invariants governing what an
added harness may and may not change are in
[harness-parity.md](harness-parity.md).

Native Kiro CLI spawning also prepares a bounded skill discovery view, shared by
the direct client and runtime. Its workspace settings suppress implicit native skill
inheritance; authored mappings stay available to Crew scoped search/list/read.
See [ACP client](acp-client.md#native-skill-startup-views).

### Codex dashboard session mount

For an agent explicitly granted `kirocrew-dashboard` or `kirocrew-work`, the Codex
mirror rebuilds that server's direct launch from the gateway-managed entry and
injects that session's identity, so a Conductor Mode chat and its worker have both
dispatch and the work ledger on a default install. Both creation and resume use
this projection. The Codex harness sets
`DISABLE_MCP_CONFIG_FILTERING=true`: codex-acp otherwise drops a session entry
when global Codex configuration declares the same name, leaving an unbound
server in place of the verified mount. A Kiro Crew server is never left out for
a same-named `config.toml` entry; only another server whose name that file
defines with the other transport is (`drop_config_transport_clashes`).
Spec-selected launchers
never receive that identity. Disabled, ungranted and per-tool-restricted dashboard
and work-ledger servers remain withheld, and so does a work ledger an `excludedTools`
entry may reach, since this array cannot apply one. A granted dashboard broker stub is also
admitted through the same restriction checks; gatewayd verifies its claim and
supplies per-call identity to the managed backend. A work-ledger stub is admitted
only in the exact shape below.

Every other identity-bound Crew server (`kirocrew-guide`, `kirocrew-mate` and the
rest) is admitted only as that gateway broker stub, and only in its exact shape:
a stdio element running the broker stub module under one `--server <name>`, whose `env` is exactly one stub-token pair equal to this
session's nonempty token. The server must also consume the per-call caller that
gatewayd injects (`managed_server_is_session_bound` is false for it). The same
restriction, `disabled` and `tools` checks apply. A spec-described entry for one
of these servers, and an unbound or foreign stub, stay withheld. So a Codex user
gets Crew's tools by listing those servers in `mcp_gateway.stub_servers`; without
that setting nothing changes. A Bot's chat gets them the same way: its stock
conductor spec has an overlay of its own, under its own name
([mcp: Bot overlays](../../architecture/mcp.md#bot-overlays)). A Bot's worker gets
them through its own session key, never by name: both mirrored session paths pass
that key to the stub lookup and withhold exactly the stubs it returns.

On an enforced sandbox, direct children cannot read the gateway credential or SEL
trust root; the Codex dashboard and work-ledger mounts do not relax those masks.
Kiro Crew's own directly started servers (`ipc_pickup.PICKUP_SERVERS`, these two
mounts included) reach the gateway there with a one-time agent-socket pickup on
their element ([security](security.md)), with no setting. Where this gateway serves
no agent socket, credential-bearing host readers need the broker route: configure
`mcp_gateway.stub_servers` to include `kirocrew-core`, `kirocrew-dashboard` and
`kirocrew-work`. Global Codex MCP entries
are not a substitute for this session mount.

### Single-binary work-ledger stub mount

The opencode, goose, copilot, deepseek, strands and antigravity mirrors place their array
through the shared `place_single_binary_array` (`providers/mirrors/opencode.py`),
which withholds every identity-bound Crew server, from both the spec-described
half of the array and the pooled broker stubs. The work ledger (`kirocrew-work`)
is admitted only as the gateway's broker stub, and only in its exact shape: a
stdio element running the broker stub module under one `--server kirocrew-work`,
whose `env` is exactly one stub-token pair equal to this session's nonempty
token. It still passes the `tools` allowlist and `disabled`. A switched-off tool
keeps the stub mounted on opencode only while its deny rule is in force; on goose,
copilot, deepseek, strands and antigravity the stub starts through the relay (next
section), which hides the tool. A spec-described work-ledger entry, an unbound or
foreign stub, and every other identity-bound server stay withheld.

Connected-computer dashboard controls are hidden while their browser preview is
off. The settings page also hides both sharing cards when the gateway reports
Shared Crew mode. The backend flag authority independently refuses enabling or
using a computer on Shared Crews, pending remote-person ownership checks.
Cached computer placement does not enable computer-specific chip or Files-panel
rendering after the browser preview is switched off; the gateway's resolved
placement determines where subsequent work runs.

### The MCP relay in a session's array

An MCP server the user adds, switches off or narrows must behave the same on every
harness, and an array element has no field for some of that. So the last step on both
array paths (`AcpClient._resolve_session_mcp_servers`, and `AcpRuntime`'s create and
resume through `runtime_session_setup._as_sent`) is
`acp.mcp_relay_launch.relay_elements`: an element that needs one of the things below
starts as `python -m kiro_crew.acp.mcp_tool_relay`, a small process between the harness
and the server, under the same name. Any other element is sent exactly as it was. The
array sets in `agent_sdk/backends_mcp.py` say which harness needs what, by positive
membership, each from a measurement on the released CLI.

| What the user is promised | Where a relay keeps it | What it does |
|---|---|---|
| A switched-off tool is gone and the server's other tools stay | the mirrors that declare `PerToolDeny.RELAY`, and codex for a third-party server, whose annotated tools run unasked; they name the pairs in `SessionProjection.hidden_tools` | leaves the tool out of every `tools/list` answer and answers a `tools/call` that names it |
| A server on the older `sse` transport works | `ACP_BACKENDS_MCP_SSE_RELAY` (codex, goose, deepseek, pi) | speaks to the remote server (`acp/mcp_relay_remote.py`), the harness sees a stdio one. `ACP_BACKENDS_MCP_SSE_BY_TYPE` (copilot, strands) has the transport and only needs the element typed, with no relay |
| One server that does not come up costs its own tools, not the chat | `ACP_BACKENDS_MCP_FAILURE_ENDS_START` (deepseek: every third-party server) `ACP_BACKENDS_MCP_SILENCE_HOLDS_START` (goose, copilot, strands: a server whose last status check failed, and a local one that has no check yet) and `ACP_BACKENDS_MCP_FAILURE_ENDS_TURN` (antigravity: a server whose last status check failed) | answers `initialize` and `tools/list` in the server's place, with no tools and the reason as its instructions, when the server cannot start, ends, refuses, or is silent too long: 25 seconds, or 60 for one that passed its last check. A wait on a notification counts too. The relay answers `server/discover` itself with "method not found", as the shared gateway does, so the harness asks `initialize` at once and the time starts there. A server given up on is stopped, and killed if it does not stop, while the relay goes on answering |

**What the chat says.** A relay that stands in leaves its reason in the scratch directory of
its harness process (`acp/mcp_relay_note.py`, one file for each server of each session,
written before its first answer). The launch names that directory in
`KIROCREW_MCP_RELAY_NOTES` for a harness in one of the two sets, and `note_name` makes the
file's name from the session and the server's name alone. The relay's options carry it to the
relay. The gateway, which removes each file it reads, works the name out again and never
takes one from an element, so nothing in a server's own `env` moves either end. strands gives
its servers none of its own environment, so its config passes the directory on.
`record_stand_ins` reads the files once the session exists. A chat on a process of its own reads again when the first turn
starts to answer, because copilot opens the session at once and holds that turn for its
servers; goose and deepseek hold the start itself, so a shared session (`AcpRuntime`) reads
its own files at create and at resume only. Each server is recorded as failed with that reason
(`McpSessionReport.record_pruned`), so the MCP panel lists it and the chat shows the
"started without MCP server" row before the first answer. A server that starts with no relay,
or ends later in the chat, is the harness's own to report.

On codex the hidden pairs and the stubs use the name codex registers (`codex_name`: white
space becomes `_`). Of two names that fold together the first is mounted, with its own
limits only.

An entry rarely says that a server speaks `sse`. The MCP page's status check records
which transport an address answered over (`mcp_discovery_sse.note_transport`), and until
it has run an address ending in `/sse` is taken at its word. A `disabledTools` pattern the
relay cannot match (`acp.kas_tool_limits.kas_globs`: a character class, `**`) withholds
its server whole, and the session's MCP report names it. The shorter
wait is under the 60 seconds after which strands ends its own start. Crew's own servers get no
stand-in, because an empty `kirocrew-core` would hide that the session cannot report back,
with one exception: on `ACP_BACKENDS_MCP_FAILURE_ENDS_START` under an organization's
security policy. The policy file is masked from an enforced harness's processes
(`tool_gate.adapter_hidden_credential_dirs`), Crew's own servers refuse to start without
reading it, and that harness would refuse every chat; with the stand-in the chat starts
without Crew's own tools, as it does on the other enforced harnesses.

The relay's options travel in the element's env (`KIROCREW_MCP_RELAY`) and leave it before
the server starts. An entry's own `KIROCREW_MCP_RELAY` and `KIROCREW_MCP_RELAY_NOTES` are
dropped wherever Crew puts a relay in front of it (`mcp_relay_launch.entry_env`, also for
codex's annotation relay), since a harness may take either of two values with one name. A relay that holds a remote server's headers makes itself unreadable to
the session's other processes first, and writes no header value and no error text of the
server's to stderr or into an answer. A relayed remote server is signed in by its headers
or by Crew's own Connection bridge; the harness's own OAuth does not see it. Steps that
judge a server by its launch look through the relay (`mcp_tool_relay.relayed_command`,
used by `acp.mcp_startable`), and the codex `config.toml` transport check counts a relayed
remote server as stdio.
