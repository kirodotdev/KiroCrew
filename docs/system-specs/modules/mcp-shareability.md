# MCP shareability (predicting which servers can share a backend)

Deciding whether an MCP server may share one backend across sessions is a correctness question an operator cannot answer with no information. This module answers it from evidence gathered on the host, provokes the failure before a session can be hurt by it, and remembers the answer so the cost is paid once.

Nothing about which servers a machine runs ships with Kiro Crew and nothing leaves the host: shipped defaults are empty and every verdict is derived locally. That is why there is no curated list of server names in this repository — a list would both be wrong for most installs and be an inventory of the operator's tooling.

## The ordering invariant

Evidence is ranked, and the ranking is the load-bearing property. Strongest first:

| Strength | Source | Meaning |
|---|---|---|
| `refuted` | `hazards` ledger | The gateway WATCHED this server behave per-client while shared. |
| `disqualified` | pre-flight measurement, or a config/transport fact | Ruled out before any user is served. |
| `declared` | the server's own `capabilities.experimental` | It says it was written for a pooled backend. |
| `measured` | a pre-flight that ran and found no divergence | Provoked as two callers; the handshake replayed identically. |
| `no_objection` | absence of any of the above | Nothing disqualifying was found — the weakest useful verdict. |
| `unknown` | nothing observed | Not enough evidence to say anything. |

`measured` exists because `kirocrew.caller-identity` is an extension this project invented and the MCP base protocol has no equivalent, so no third-party server will ever reach `declared`. With `declared` as the only tier a pre-flight could reach, measuring was a one-sided cost: it could REFUTE a server but never record anything in its favour, and every real server rested at `no_objection` for ever.

**`measured` does NOT recommend sharing.** The pre-flight compares the HANDSHAKE — capability shapes, `protocolVersion`, `serverInfo`, the read-only listings — and never makes a tool call. A server whose state is process-global (one browser context, one database connection, one working directory) replays that handshake identically for two callers and still cannot serve two sessions: on a shared backend one caller reads state another caller wrote. A declaration is a claim about ISOLATION, a measurement is a fact about DETERMINISM, and only the first is grounds for co-tenancy. Nor can the ledger backstop the difference: its codes describe frames the gateway could not route, not state handed to the wrong session, so a wrong `recommend_share` here would never be refuted. What `measured` does carry is `recommend_stub` plus a verdict an operator can read, which is what separates "provoked and cleared" from "nobody looked".

**An OBSERVATION outranks everything; an inference outranks nothing.** "A
measurement always outranks a declaration" would disqualify a server advertising
`kirocrew.caller-identity` for answering `initialize` differently per caller, yet
consuming the per-call caller block is precisely what the capability declares, so
a per-caller `initialize` result is the declared feature working. And two spawns
that both vary `clientInfo` cannot isolate the variable, so such a finding cannot
say whether the cause was the caller or the server's own startup.

So a divergence is a note that gates nothing, and the only thing that still
overrules a declaration is an entry in the hazard ledger — an event rather than an
inference. A server may pass the pre-flight and still be `refuted` later. The
engine (`mcp_gateway/shareability.py::assess`) is pure — no IO, no config, no clock
— so this ordering is verified by unit tests rather than by inspection.

`recommend_stub` and `recommend_share` are **separate outputs**. A stub keeps the backend 1:1 with the session (the same process topology as no gateway) and is what carries server-authored UI; sharing is the step that introduces co-tenancy. Weak evidence recommends the first and withholds the second.

The bulk stub action consults whichever of the two the global sharing switch makes true of a click, and it does so **server-side, inside the lock hold that performs the write** (`resolve_eligibility` on `POST /api/mcp-gateway/servers/stub`). The client sends candidate names and reads `stubbed` / `skipped` back. This is a placement decision, not a detail: a client can only answer for the moment it read its rows, while sharing is a separate switch another dashboard or the CLI can flip and the verdicts themselves move as measurements land. Deciding in the browser therefore leaves a window between the decision and the write, and each guard against that window — re-read the switch, bypass the query cache, compare-and-set the expected state — closes one instance while leaving the shape that produces them. Resolving inside the hold means one config state decides both, and the eligibility rule has exactly one implementation.

## The working-folder question gates routing

A routed server's backend runs in one fixed folder, inside the global sandbox on
Linux and macOS (`docs/system-specs/modules/security.md`) and outside it on Windows
(`daemon/launch.py::_backend_work_dir` ignores the session's work dir on purpose:
an in-sandbox caller must not steer a backend's cwd). That folder is
`workspace_root()/_default`, and `<data home>/run/mcp-work` on Windows
([mcp-gateway-daemon-lifecycle.md](mcp-gateway-daemon-lifecycle.md#the-daemon-names-the-backends-cwd-itself)).
A server that reads the folder it starts in, like git or file search, would therefore read the wrong
project once routed.
Kiro Crew's own reading of the launch decides first (`SOURCE_LAUNCH` and
`folder_users`, below); otherwise the operator answers per server in MCP
Management, and the answer is stored in `mcp_gateway.cwd_use` (`uses_cwd`,
`not_used`, or absent for unanswered).

- `POST /api/mcp-gateway/servers/stub` with `stub: true` refuses
  (`409 cwd_unconfirmed`, or a `cwd_unconfirmed` skip under
  `resolve_eligibility`) any server that is not one of Kiro Crew's own
  (`mcp_cleanup.KIROCREW_BIN_MCP_SERVERS`, whose launch the rewriter re-derives
  from the install), is not answered `not_used`, and has no launch fact below
  (`SOURCE_LAUNCH`). The rewriter itself asks no question: it routes a stubbed
  server unless roots, a `uses_cwd` answer or a folder-naming launch
  (`FolderDeclarations.folder_users`) keep it per chat, and it approves the
  launch too, so the gate
  that keeps a folder user per chat is Kiro Crew's reading of the launch at
  auto-share ("Auto-share at gateway start") and the roots rule, on any harness:
  kiro-cli and KAS read the same overlay.
- `_resolve_stub_servers` drops a server answered `uses_cwd`, so answering it
  unroutes it. The answer route applies that change through the broker when it
  unroutes a routed server; with no broker wired it takes effect at the next start.
- A server routed before the question existed keeps its approval and keeps
  running routed until answered. Its row asks once, and re-approving its launch
  needs the answer.
- The answer is keyed by server name. A renamed server is unanswered. A changed
  launch is refused by the launch approval and runs in the session until it is
  approved again; the stored answer carries over to that approval.
- Third-party servers that advertise `kirocrew.caller-identity`, and stdio remote
  proxies, are asked like any other: the extension says nothing about the folder,
  and a proxy cannot be told apart from a local server by its command alone.
- A server whose declared launch names no folder needs no answer
  (`folder_use.SOURCE_LAUNCH`, from `FolderDeclarations.launch_free`): every read
  declaration has a command that is not a path relative to the folder
  (`./scripts/server`), and no arg or env value is `.`, a relative path or a
  folder placeholder (`change_card_mcp_server.detects_chat_folder`). Only a flag
  whose name contains `filter` (case-insensitive) can take a glob as a name pattern:
  `--filter foo/*` and `--filter=foo/*` do not name a folder. Explicit relative
  roots and folder placeholders still win. Values with whitespace, positional
  arguments, other flags' values and env values keep the usual path rule. One
  exception is an arg or env value, or the value after a flag's `=`, that is a
  JSON array or object of at most `_JSON_VALUE_MAX_CHARS` characters: it is read
  by the strings it holds, object keys included, each by the usual path rule.
  Text that does not parse as JSON, or is longer, keeps the usual rule.
  One shell script is read as the launch it runs: `sh` or `dash` with exactly
  `-c` and a script that is `exec` and one path starting `/`, `~/`, `$HOME/` or
  `${HOME}/`, either the whole rest in double quotes (no `~/`, no space inside the
  quotes) or unquoted and followed by plain words, using only letters, digits,
  spaces and `. _ / + - =`, with no `HOME`, `ENV` or `BASH_ENV` in the server's env.
  Each word keeps the path rule. Any other script, and `bash` or `zsh` (which can
  read startup files), keep the usual rule.
  An answer of
  `uses_cwd`, or a roots request, still keeps it per chat, and one that names the
  folder is asked as before. So the question is asked only where Kiro Crew's own
  reading says the server uses the folder.
- The question is skipped when a declared fact answers it
  (`mcp_gateway/folder_use.py`). Kiro Crew's own servers and the servers the
  edition lists (`McpToolingProvider.folder_free_mcp_servers()`, none in the public
  build) are cleared without an answer, and the row reports `cwd_proven` for both.
  A stored `uses_cwd` answer outranks the edition list, so that server is asked again.
  A `roots/list` observation (`hazards.HAZARD_ROOTS_REQUESTED`, recorded even
  with one chat attached) keeps a name per chat only when every source agrees;
  any mixed case keeps the question and approval behaviour from before roots
  observations were used. `folder_use.roots_keeps_per_chat` decides this once
  from the same value-free declaration scan for the row, single-form toggle and
  rewriter. The observation is read by name across every launch that name has
  run (`HazardLedger.as_dict`, like every dashboard hazard read), so a server
  whose command or args changed after it asked stays per chat. Hazards only
  demote; on a shared backend a later launch's roots request alone moves nothing
  to a private one before the next rewrite (`hazards.retreat_codes`, below); and
  the gateway start admits a changed launch with no step. A launch-bound
  `not_used` answer (below) goes stale when the launch changes, so it is given
  again. Its sources are:
  - all agent declarations, including admitted crewmates and their service specs;
    any `secret://` env reference disagrees with running without the gateway;
  - the settings `mcp.json` declaration, with the same vault-reference rule;
  - the edition's folder-free list, which disagrees with a roots observation
    (the question is asked rather than treating that list as proof);
  - saved `cwd_use` answers, read through `effective_cwd_answer` with the current
    command/args binding: `not_used` disagrees, `uses_cwd` agrees, and an absent
    or stale answer supplies no disagreement. The binding uses only the source
    directory's agent specs, keyed by the exact server name, matching the server
    row's declared launch. Settings and crewmate launches do not join that binding;
  - canonical aliases, which join the observation, declarations and edition entries
    under either spelling of a name. For saved answers, the exact name's valid,
    launch-bound answer wins. Only when it has no valid answer are aliases consulted;
    among those alias answers, `not_used` wins over `uses_cwd`.
  An unreadable source cannot establish agreement and keeps the normal approval
  path. That covers a failed directory listing or crewmate owner record; one
  unreadable or invalid agent spec is skipped, as the rewriter and the row scan
  skip it, so the other specs still bind launches. When all sources agree, the
  row reports `cwd_roots` and `can_stub: false`, the single-form toggle refuses
  with `409 cwd_roots`, and both agent and settings declarations stay unwrapped
  at the next start or overlay refresh. A toggle press that carries
  `cwd_use: not_used` is checked against that answer, bound as the write binds it.
  The row still offers the owner's answer that the server does not use the
  folder: it sends `cwd_use: not_used` with no `stub`, and the route alone decides
  what that answer routes. It reads the routed set before and after the write
  with `_resolve_stub_servers` (roster, followers, `stub_overrides`) and the same
  folder rule. When the set does not change (the name is not rostered, or is
  declined), the answer is saved bound to the current launch, nothing is shared,
  and the reply carries `routing_changed: false`; the row then shows its Share
  switch. When the answer adds the name (a rostered server that an exact
  `uses_cwd` answer or roots alone kept per chat), the route runs the broker
  apply the toggle runs and reports its `applied` and `restart_required` with
  `routing_changed: true`, but only when the approval store already approves
  every launch the name resolves to now. Otherwise it refuses with
  `409 expected_launch_required` and writes nothing, and the page shows the
  launch and sends it with the answer as one toggle press. An answer that removes
  the name from the set (`uses_cwd`) runs the same apply. Probes still
  resolve every launch. A mixed name keeps its Share control and normal launch
  approvals; this never approves a changed launch automatically. At registration
  and respawn, `hazards.retreat_codes` excludes `roots_requested`: roots alone
  follow the folder-use rule and its saved-answer, vault and edition exceptions.
  Any other observed hazard for the launch, including `unroutable_server_request`,
  still forces a private backend. Prewarming reads the same answer:
  `HotKeyStore.top_register_payloads` skips a hot key not registered `poolable`
  or whose launch has a retreat code, and a connection served privately is not
  recorded as a hot key. The batch share remains on `_stub_eligibility`
  and skips any server with the hazard.
  The fingerprint keeps `stub_servers` and the managed-launch signature based on
  the configured roster. `roots_excluded` holds the names the common check made
  per-chat and the edition's per-chat names (`per_chat`, "Auto-share at gateway
  start", below); it invalidates cached overlays without changing the live refresh
  policy. The rewriter reads it by exact name for a name the check decided, so a
  name the check routes is wrapped even when an alias twin is kept per chat. A
  spelling the check did not decide (a raw settings key whose alias is routed)
  stays per chat when any name sharing its alias does, and a settings server,
  injected under its alias key, also stays out while that key is kept per chat.
  The gateway start's pass widens the set it hands the wrapping sites (not the
  fingerprint) with the folder users and the session-label opt-ins, named by
  their routed spelling ("Auto-share at gateway start", below).
  With the runtime fabric on, a server that the roots rule takes out of the set
  keeps its target in the daemon and its env sidecar
  (`rewriter_fabric.AttachedTargets`). No overlay names its stub, so a new session
  starts its own copy as before. An engine session opened earlier still holds the
  stub, re-attaches after the broker restart and gets a private backend when the
  launch has a retreat code; its held calls are sent there once. With the switch off
  the daemon has no target for that stub, and its call fails with "stopped being
  shared". A server that another rule keeps per chat (the edition's list, a folder
  user, a session-label opt-in) keeps no target. A pass with such a server never
  comes from the cache, since the target can be read from no overlay. A kept target
  does not count as shared: the memory reading (`GET /api/mcp-gateway/footprint`) takes
  a server as shared for new chats only when an overlay names its stub
  (`rewriter_fabric.mounted_stems`), so it offers no reload that could not help.
  Config hints such as a `.` argument are not read; an unknown server is asked.

The answer only gates routing today. Whether `work_dir` joins the pool signature
for `uses_cwd` servers is a separate decision.

## Serving several chats' folders from one backend

The backend's own folder stays the neutral one (`_backend_work_dir`). Instead
the gateway scopes each call to the chat that sent it
(`mcp_gateway/folder_scope.py`, wired at `backend_caller_scope.scope_forward`,
the one per-caller hook on the forward path):

- **The chat's folder** reaches gatewayd on the Crew-authored `claim` frame
  (`work_dir`), keyed by the attested session key, and only from this
  daemon's owner (`_owner_sender_refusal`): any process at the gateway's uid
  can reach the socket, so a claim from any other sender updates identities as
  before but its folder is ignored. The stub's register frame
  never names it. Only an absolute path is kept.
  A session on the HTTP front also carries it on its `http_grant` frame, which
  gatewayd takes only from its owner pid (`http_front.apply_grant`). A first
  grant writes it like a claim: it follows its own start's claim. A re-grant
  after a restart replays a frame from memory, so it records the folder only
  when the session has none yet (`if_unknown`) and never replaces a newer
  claim's. A call served from the grant is then scoped even when the claim was
  not applied: a first-start claim that timed out, or a restart whose claims
  replay stopped, since the re-grant replays the frame
  (`test_mcp_http_grant_folder.py`). Each entry keeps the runtime pid and start
  id the claim or grant named; past 512 entries only a session whose runtime is
  gone loses its folder, so a live session in a long turn keeps it however many
  others claim meanwhile, up to the table's hard ceiling of 65,536 entries (`live_bound`, in
  [mcp-gateway-daemon-lifecycle](mcp-gateway-daemon-lifecycle.md)). With the runtime
  fabric off the table holds at most 512, as on main: past it the oldest goes, live or not.
- **Tool scopes** are learned from the backend's own complete `tools/list`
  answers. A tool is confinable when its schema is readable and it has no
  command or URL argument. A server is confinable when every tool is. A stub
  whose agent's `tools` grants this server one tool at a time narrows the
  answer to those tools after the daemon has read it (`--granted-tools`;
  `docs/architecture/mcp.md`, "A stub lists the tools `tools` grants"), so the
  scopes and this verdict still read every tool the backend publishes.
- **A call before the list is known.** A client asks for the list once, when its
  session starts, so a server or a gatewayd that was started again meets chats that
  only call. With the runtime fabric on, such a call waits
  (`mcp_gateway/first_list_fabric.py`): the gateway asks the process for its whole
  list, once in the life of the process, and the calls that come in meanwhile wait
  for the same answer. They then go out in the order they came, through the call gate
  (below) where calls take turns. None waits longer than `WAIT_SECS` (4 s). Without a
  list by then, a folder argument the call gives is told by its name, one of the names
  the list is read for. A call that gives a command or a URL at its top level stays as
  it was sent; one further down does not count, since it can be a key of plain data. A
  folder argument that was left out is not filled: a server that checks its arguments
  says what it misses, and one that falls back to its own folder works there. A list
  that comes later is used from then on: the request for it stays open up to a minute,
  and a stop of gatewayd in that time waits for it, up to `DRAIN_SECS`, as for a list a
  chat asked for. A waiting call is cancelled, or handed to the server's replacement,
  like one queued at the call gate. Kiro Crew's own servers, a chat's own copy (it runs
  in the chat's folder) and a process that has not answered its handshake are neither
  asked nor held. With the fabric off the call goes out at once as it came, as on main.
- **`tools/call`** of a third-party server: a relative folder argument
  (`repo_path`, `cwd`, ...) becomes absolute against the caller's folder, and a
  missing required one is filled with it. Other path arguments (`path`,
  `source`, ...) are rewritten only for a server whose roots the gateway serves,
  because a server launched on a folder of its own resolves them there. That
  holds from the moment a confinable server asks for its roots: the answer
  waits on the tool list, and a call arriving first (two chats starting at once)
  would otherwise resolve against another chat's folder.
  An absolute value, a `~` value and a value holding `://` (a URL or a file
  URI) are left as they are (`folder_scope._absolute`).
  Nothing is refused: an absolute path into another chat's folder, or through a
  symlink, reads that file. All chats belong to one local user, so a shared
  folder server can read any attached chat's folder.
- **Shared Crew.** All of the roots handling below (the gateway answering
  `roots/list` with a union, the roots offer in the upstream `initialize`, and
  rewriting non-folder path arguments) applies only when the owning gateway
  said Shared Crew is off. It says so on its owner-port announce
  (`shared_crew_off`, from its running state via `folder_scope.shared_crew_off`),
  and the daemon takes the answer only from that owner-verified frame
  (`backend_caller_scope.set_shared_roots`); a daemon starts, and an unowned or
  unverifiable one stays, at "on". Then every chat belongs to one local user.
  When an announce turns it on, backends already serving chat-folder roots are
  drained. The daemon's pong reports its value (`shared_roots`), so the owner's
  liveness reconcile re-sends the announce to a respawned daemon that lost it.
  Both must hold, per backend: Shared Crew off, and every attached chat a
  local one (`backend_caller_scope.union_allowed`): a `dashboard:` key, whose
  folder the owning gateway attests on its claim. Any other key (a messaging
  channel, a cron, the `cli_chat` REPL, whose claim comes from a process that
  is not the owner, anything new or not yet known) keeps that backend per chat,
  its folder never joins the roots, and its own client answers its roots. A non-local chat joining a backend already serving chat-folder roots
  retires it before that chat's first frame is written
  (`backend_caller_scope.refusal`): the backend takes no new request from any
  chat, the connection moves it to the pool's draining list
  (`drain_matching_to_bluegreen`) and respawns onto a replacement, where the
  frame runs. Calls already on the retired backend finish there; a local chat
  with one in flight moves only after it answers (`after_own_calls`), and the
  cancels and server-request answers it sends meanwhile still go to that backend. A
  backend whose roots answer held only its own launch folders is not retired.
  With Shared Crew on, sessions may belong to different people, so a roots request
  takes the base route and the server stays one copy per chat with its own
  roots (`roots_requested`). Folder arguments (`repo_path`, ...) are still
  filled, since they name only the caller's own folder.
- **`roots/list`**: when the server is confinable and at least one folder is
  known, the gateway answers with its configured folders and every chat folder
  it has served (one root each)
  and sends `notifications/roots/list_changed` when a caller with a new folder
  attaches. A folder stays served for the backend's life once a chat used it:
  a chat's stub connection comes and goes inside one open session, so dropping
  the folder with the stub would remove an open chat's folder (bounded at 64: the oldest folder no attached chat is in makes room; when all are in use the new one is left out, logged once per backend and counted in `folders_left_out`; the session-folder table drops its oldest session past 512 and logs that once). A roots answer replaces the
  directories a server was started with (server-filesystem does), so the
  existing directories named in its launch arguments come first in every
  answer (`backend_caller_scope.launch_folders`, resolved by gatewayd before
  the spawn and kept on the backend by `note_launch`). The backend is not recycled,
  the request is not routed to a chat, and its `roots_requested` observation
  for this launch is retracted (`hazards.retract_observed`). The backend's
  upstream `initialize`, first start and respawn alike (`offer_roots` in both
  `backend_handshake` paths), offers the roots capability whatever the first
  chat's harness offered, because a server given no folder (server-filesystem
  with no directory argument) otherwise has nothing to work on and exits. When
  only the gateway offered roots and it cannot serve them, it answers the
  request itself with an error (no routing to a harness that cannot answer, no
  `roots_requested` evidence) and sends `notifications/roots/list_changed` once
  every caller's folder is known. A respawn primes the replacement before the
  stub attaches, so the chat's folder is seeded first
  (`seed_caller_folder`, from `daemon/replacement.py`) and a roots request
  during the replayed handshake is answered, not declined.
  With the runtime fabric on, a local chat is also named to the backend before its
  stub attaches (`connection_fabric.name_caller`, on first attach and on a respawn).
  A front session opened ahead sends its first frame about 0.5 s after it attaches.
  Unnamed for that time it counted as not local, so a server that asked for its
  roots then was refused, recorded `unroutable_server_request` and was withdrawn
  from sharing. A chat that is not local, or has no session yet, is still named by
  its first frame.
- **Protocol 2026-07-28** has no handshake and no `roots/list`, so a server
  given no folder can never receive one there (server-filesystem 2.4.1 refuses
  every call). The gateway answers a stub's `server/discover` on a third-party
  backend with "method not found", the answer Kiro Crew's own servers give, so
  the harness falls back to `initialize` and the roots above apply
  (`backend_caller_scope.answer_discover`). shortcut: a server that serves only
  2026-07-28 and refuses `initialize` would fail on a shared backend; none is
  known, revisit when one ships. Otherwise the
  request is recorded and routed as before. If the tool list was not yet seen,
  the gateway asks for it on an internal stub first.
- Kiro Crew's own servers (`supports_caller_identity`) are never adjusted.

shortcut: a `roots_requested` row keeps a server per chat whatever launch its
name runs later, until one of the folder-use sources above disagrees, because a
server kept per chat never reaches a shared backend that could retract it.

## Serialized co-tenancy

Some servers keep process-wide state and change it with awaits in between.
server-memory loads, changes and saves its graph per call, so 50 parallel
writes from two chats kept 1 entity on one backend. `mcp_gateway/call_gate.py`
makes some calls take turns, chosen from the tool list and never from a server
name (`serialized_tools`):

- a browser with a tab per caller (below): every call, readers too, since each
  acts on the current tab;
- a server whose declared writers (`readOnlyHint: false`) include one that
  names no target (no path, repository or URL argument): those writers only.
  They write one store the process holds; the same run then kept 50 of 50;
- nothing else. Readers never wait; writers that name a file or repository
  (server-filesystem, mcp-server-git) run side by side; a server that declares
  no annotations is plain request and response.

Serializing every server with a tool lacking `readOnlyHint: true` would put 37
of 41 measured servers in line (most internal servers declare no annotations),
with chat B waiting 16.7 s behind another chat's filesystem search. The gate never awaits on the stub's read
path: a queued call that is cancelled is dropped without reaching the server;
an in-flight one keeps the slot until its reply or `CANCEL_GRACE_SECS` after
the cancel. A call the server never saw runs once on the replacement instead
of failing. A `tools/call` that arrives after the backend died is refused
before any byte is written (`gone_before_send`), and the connection's
transparent respawn forwards it to the replacement. One still waiting in the
gate when the backend goes gets no `backend gone` error: the gate hands it
back as the stub sent it (`CallGate.fail_all`, `hold_unsent`), the backend's
`gone` event wakes its connection's read (`_read_line_or_gone` in
`daemon/connection.py`), and the connection feeds it through that same forward
and respawn. A cancel the stub sends for a held call drops it there, also
when the cancel is the frame that meets the dead backend (`take_resend`) or
is read while the replacement is made (`cancelled_ids`); such a call is never
sent and gets no reply. A call already written, a cancelled one, a second loss on the
replacement, and a `ping` (its failure is how a resource holder learns of a
gap) still fail as before. A backend that broadcast `backend gone` refuses
every later frame the same way, even while its process is still shutting down. Cost, on the servers it covers: a
call waits for the ones ahead of it, so a slow browser call delays other chats;
a stuck one is still bounded by the wedge recycle.

A browser server acts on one current tab per process. Tab tenancy applies only
to a pooled backend; a connection-private one (`exclusive_token`) serves one
chat and forwards its browser calls as sent.
`mcp_gateway/tab_tenancy.py` engages on tool SHAPE (a tabs tool whose `action`
enum holds list/new/close/select and that takes `isolatedContext`). Inside the
serialized slot the gateway lists the tabs, opens a tab for the caller when it
has none, and selects the caller's tab when another chat's tab is current. The
first caller keeps the browser's default context, which holds the user's
persistent profile (cookies, logins), so a lone chat loses nothing; every later
caller gets its own isolated context, named from a hash of its session key.
Tab tenancy runs only while the owner's verified `owner-port` announce says
its ceiling has no companion-bundled tier (`ceiling_bundled: false`,
`tab_tenancy.ceiling_bundled`): gatewayd never composes that tier, so on a
bundle-only host it would read no ceiling and permit tab calls the
administrator denied. A bundled ceiling, a missing field or an unreadable one
keeps it off (`backend_caller_scope.tab_tenancy_on`), and browser calls go as
sent, as on main. The pong reports it as `tab_tenancy`, so the owner sends the
announce again to a respawned daemon that lost it. Deciding app callbacks against the owner's composed ceiling
is a separate follow-up. The reply to a gateway tab call is read whole: it is
never spilled or truncated (`answers_internal_call`), since a listing is the
inventory of every chat's tabs and never reaches a model; every reply a chat
gets keeps the usual spill, and is limited to that chat's own tabs before it
is spilled and cut (`scope_before_spill`), so the spill file and the inline
text number the tabs as the chat calls them. The gateway's own tab calls are governed as the
caller's call of the tabs tool: before preparing, `_tab_call_denial` runs the app-callback decision
(`app_call._governance_denial`, policy ∩ profile on `@server/<tabs tool>`) for
the agent the caller's stub attached under, or for its session's surface
profile when the stub names none. A denial fails the caller's call closed with
the reason and sends nothing; every tab call made or refused writes one SEL
`log_api_access` event (`mcp-gateway.tab-call`). App callbacks keep refusing a
record with no agent (`app_call._agent_for_call`), and an app callback's
ephemeral stub attaches under the record's agent (`app_call._roundtrip`), so
the tab calls made for it are governed by the producing agent's profile too. A caller's tab
indices are its own, listings in replies show only its tabs renumbered from 0,
and the sibling close tool closes only its tabs. The tab a caller was on is
kept by index while another chat holds the page; after the caller closes an
earlier tab of its own, that index moves down by one. A browser server with one page and no tab a caller could own (no
tabs tool of that shape, and either a `*navigate` tool taking `url`: puppeteer,
or a `*navigate_page` taking `url` and no `pageId` beside a `*select_page`:
chrome-devtools-mcp without page ids, whose tools act on the page selected last)
is recorded as `single_page_browser` from its tool list, and the next chat gets its
own copy through the hazard retreat. chrome-devtools-mcp started directly on its
saved profile folder (its default, or `--userDataDir`) stays shared: Chrome
refuses a second copy on that folder, so only the first chat would have a browser.
`--isolated` in its arguments gives each chat its own copy. Tabs a departed chat left open
stay until the backend goes. With the runtime fabric on, those the chat opened are closed
(`mcp_gateway/tab_tenancy_fabric.py`) once none of the chat's connections has been
attached for 120 s, so a config change or a move to another engine keeps its page. Nobody
asks for that close, so it takes only a tab that is certainly the chat's, and each of these
leaves a tab open:

- a browser the server did not start, or one with a window, where the tab may be a
  person's. The launch decides (`starts_its_own_browser`): it must be playwright-mcp with
  `--headless` and only options from a closed list. `--cdp-endpoint`, `--extension`,
  `--endpoint`, `--config`, a script around the server and an option not on the list each
  keep every tab of that browser, as does a key Playwright reads (`PLAYWRIGHT_MCP_*`,
  `PWDEBUG`, `SELENIUM_*`, also under npm's config names). No attach option is looked for by
  name, so a new one needs no entry. A server that picks headless itself, on a Linux host
  with no display, is not on the list either;
- a tab of the default context. The browser opens the first one itself, at the gateway's
  first listing, and nothing tells it from one a person had open. So the first chat of
  each browser process leaves its page until the backend goes, as with the fabric off;
- every tab of a chat where the gateway did not see each one opened. It counts the tabs it
  makes for the chat and those of the chat's own `new` and `close`; a listing with another
  number (a popup, a page that closed itself) ends the count (`listed`). One tab gone and
  another come between two listings is not seen: both are in the chat's own context.

The close is one call at the gate, made for the chat (`close_departed`): each tab is made
current, checked to be the chat's and the browser's last, and closed by its number, and the
chat whose tab the browser goes to then is put back on the one it was on. The tabs tool takes
only a number, and when a page closes itself each later one moves down, so a number read a
moment ago can name another chat's tab. The last number cannot: once that tab, or one before
it, is gone, it names none, the browser refuses the close and the tab stays (only a tab that
also opens in that moment could take the number). A tab with another chat's behind it stays
too, and is looked at again when the gateway sees a tab of that browser close. It stops
when the chat is attached again, and with tab tenancy switched off it sends no close. A
chat with nothing to close is not listed for, since a listing would start the browser. A
chat that comes back after its tabs were closed is
told so once, in the answer to its next call. A
tabs tool offers no way to end a context, so an empty one stays, with its cookies, until
the backend goes (`test_mcp_tab_close_fabric.py`).

## Session-bound by construction, which is not the same as "ours"

The `disqualified` reason `session_bound_by_construction` names a server that resolves the calling session from its own PROCESS — an env var, a pid walk — so one backend can only ever serve one session correctly. It is decided by which servers actually consume the injected caller block, not by matching a name against Kiro Crew's managed set, since keying it on authorship would disqualify a managed server that does consume the block. All eleven managed servers (`kirocrew-core`, `kirocrew-cron`, `kirocrew-computer`, `kirocrew-dashboard`, `kirocrew-work`, `kirocrew-crew-log`, `kirocrew-debug`, `kirocrew-panel`, `kirocrew-guide`, `kirocrew-mate`, `kirocrew-secrets`) advertise and consume the block, and all eleven are in `_MANAGED_SERVERS_CALLER_AWARE`. Advertising is necessary but not sufficient for the shareable classification, and `kirocrew-computer` is the case that shows why: a caller the gateway cannot name proceeds under `unresolved:<pid>`, each CONNECTION gets its own namespace only from the per-connection nonce, an ADOPTED pre-nonce daemon injects none, and this classification is what `seed.py` turns into a config write. It qualifies because that separation is negotiated at the handshake rather than assumed — `gatewayd` advertises `tenant_nonce`, and a stub that asked to pool this server against a daemon that does not advertise it execs a per-session backend instead (`stub.must_degrade_nonce_blind`). A server that cannot make the guarantee would be named in `_MANAGED_SERVERS_ADVERTISING_BUT_WITHHELD` in `mcp_discovery_managed.py` and stay session-bound; that set is empty. The classification stays per-server because a new managed server starts unadopted.

`mcp_discovery.managed_server_is_session_bound` answers from a module-level set, `_MANAGED_SERVERS_CALLER_AWARE`, and deliberately imports nothing: the assessment must answer WITHOUT a handshake (the probe cannot spawn on every host — Windows, macOS >= 26 — and has not run at all before the first probe cycle), and it is consulted on every render, so importing a server module to read its `ADVERTISE_CALLER_IDENTITY` would execute package code from an editable checkout on a path the sandbox never confines. `test/test_mcp_managed_caller_identity.py::test_the_classification_reads_no_module_at_import_time` pins that refusal.

The drift this trades for is covered where running the code is the point rather than a hazard: `test/test_mcp_managed_caller_identity.py` drives each server's real serve entry point in the TEST process and asserts the set agrees with the `advertise_caller_identity` argument actually handed to `run_mcp_stdio_loop`, since the two disagreeing is silent in both directions. `ADVERTISE_CALLER_IDENTITY` remains each server module's own declaration and the argument it passes to the shim; it is simply not read at classification time.

## What the pre-flight decides, and what it cannot

`mcp_gateway/preflight.py` spawns the server twice with two different `clientInfo` identities and compares every facet a pooled backend replays: the SHAPE of the advertised capabilities — which keys exist and which boolean flags are set — plus the negotiated `protocolVersion`, the shape of `serverInfo`, and the `tools/list` answer. The tool list matters because it is mandatory in every revision of the protocol while tool ANNOTATIONS only exist from MCP 2025-03-26, so it is the one facet decidable on a server too old to describe its own tools; the probe already issues that request, so comparing it costs no extra spawn. Tool names compare as a SET, because enumeration order is not a promise a replayed answer keeps. Annotations compare as an unordered MULTISET of shapes and are never paired with a tool name: the prober derives `tools` and `tool_annotations` from the same list under independent predicates (a truthy name, an `annotations` dict), so a tool with an empty name is dropped from one and kept in the other and the two lists can share a length while describing different tools. Alignment is therefore not recoverable on the consuming side, whether by index or by first comparing lengths, so the question is removed instead of answered — a differing claim is still detected, while a reorder, a partial list and a mismatched filter become unobservable rather than a wrong verdict. Per-tool attribution costs nothing to give up because one reason code covers every facet and no caller reads which tool diverged. Each shape is canonicalised to a string before ordering, since the projection yields dicts and ordering dicts raises. Free-form leaf values (a build id, a session token) collapse to a presence marker, because their value is not part of the contract a pooled backend must keep identical; comparing raw objects would report every such server as caller-sensitive and make the check useless.

Divergence is proof of caller sensitivity. This is the hazard `mcp_gateway/backend.py` documents when it caches the first stub's `initialize` result and replays it to later stubs, and which it describes as unverifiable at runtime — it is verifiable offline, which is the whole point of this module.

`PreflightResult.ran` separates "answered no" from "could not ask". A server that needs a credential, a tunnel or a display this host lacks did not fail the check, and collapsing the two would mark much of a fleet unshareable. Callers MUST branch on `ran` before reading `caller_sensitive`.

Not caught, deliberately: state that appears only after real work (a server that starts keying on the caller once someone authenticates) and behaviour that needs genuine concurrency. Those remain the ledger's job, which is why the ledger outranks the pre-flight rather than being its fallback.

The pre-flight NEVER runs on a request path — it spawns processes — and never mutates the `McpServerInfo` it is given, so it cannot overwrite the status or tool list the dashboard is showing. A probe run under a synthetic identity is also excluded from the shared per-name probe cache, for the same reason.

## Where the records live

Both files sit in the gateway's per-host records directory, resolved by one
helper (`rewriter.records_dir`) that BOTH the writer (gatewayd) and the reader
(the dashboard) call:

- a configured `mcp_gateway.socket_path` wins, so gatewayd's ledger lands beside
  its real socket and the page reads the same place;
- otherwise `$KIROCREW_HOME/mcp-gateway` — the directory the socket itself
  defaults into.

The fallback is load-bearing, not tidiness. `socket_path` is empty until a broker
has been configured, and these records must exist BEFORE that: their whole
purpose is to tell an operator who has **not** enabled stubbing whether it would
be safe to. Deriving the directory from the socket made the feature inert for
exactly its audience — no verdicts, no recommendation, ever.

A bare `"."` counts as unset alongside the empty string, because `Path("")`
constructs to `PosixPath(".")` and the two are indistinguishable afterwards;
branching on truthiness alone would put the ledger in whatever directory the
process happened to start in.

## Durable contract 1 — observed-hazard ledger (schema v1)

Path: `<records dir>/observed-hazards.json`, a sibling of `hot-keys.json`. Writer: gatewayd (`mcp_gateway/hazards.py`). Reader: the dashboard.

```json
{"schema": 1, "servers": {"<name>": {
  "identities": {"<hash>": {"codes": ["..."], "count": 3, "lastSeen": 1.0}},
  "codes": ["..."], "count": 3, "lastSeen": 1.0
}}}
```

`identities` is the authoritative shape; the flat `codes`/`count`/`lastSeen` beside it are its union, written for a reader that predates the map. The version is deliberately NOT bumped: Make Live can put an earlier worktree back in front of the same data home, and a version-gated shape change would read as "future, ignore" there and silently drop every observation. Emitting both under one version costs a derived duplicate — built from the same records in the same payload, so the two cannot disagree — and keeps a downgrade readable. A reader that finds no `identities` treats the flat fields as one record under the empty identity, which is exactly how an older writer's file is absorbed.

Codes are a closed vocabulary; an unknown code is refused on write and dropped on read, because a typo that silently became a permanent hazard would disqualify a server for ever with no way to read why:

- `unroutable_server_request` — a server-initiated request arrived with no `relatedRequestId` while more than one stub shared the backend. Unroutable without a cross-tenant leak, so no chat gets it: the gateway answers the server at once with `-32601` (`backend_routing._reply_to_server_request`), as a client without that capability would, and marks the backend `unshareable_reason`. The backend is not killed at once, so a co-tenant's call in flight keeps running; once the pool retires the marked backend to the draining list, a call still running after `DRAIN_DEADLINE_SECS` (60 s) is failed there, as on any drain. Each attached connection moves to a private backend on its next request once it has nothing in flight there (`daemon/connection._should_leave_unshareable`), and the request is sent to that replacement; `pool.get_or_create` hands the marked backend to no new connection. A request that arrives with no stub attached (during a respawn's handshake) is refused the same way and marks nothing.
- `unattributable_notification` — a request-scoped notification could not be attributed to a pending call, so it was dropped rather than broadcast. A request-scoped frame on a 2026-07-28 `subscriptions/listen` stream (its acknowledgement, a list change) is attributed by the listen id its `_meta` carries (`io.modelcontextprotocol/subscriptionId`): the server saw the gateway's forward id, so the frame goes only to the stub whose pending listen that is, tagged back with the stub's own id (`backend_routing._listen_stream_frame`). A `notifications/resources/updated` on such a stream goes the same way, but only when its URI is one that listen named (`_PendingRequest.listen_uris`): the tag is the server's word, the URI list the stub's. Any other update is routed by URI through the `resources/subscribe` table, and dropped when no stub subscribed to it. A `notifications/progress` is attributed by the token its request went upstream with: on a shared backend each request gets its own (`backend_stubs._upstream_progress_token`), so two chats that chose the same `progressToken` do not record this code.

- `single_page_browser` — the tool list shows one browser page per process and no tab a caller could own, so another chat's call would move that page. Recorded with one client attached too; `hazards.retreat_codes` keeps it, so the next chat gets a private backend.
- `roots_requested` — the server sent `roots/list`, asking its client for the chat's roots. It works on the project folder, so one copy for every chat would mix projects. The request is routed to the chat that owns it unless the gateway answers it itself (above), which also retracts the observation for that launch. `hazards.retreat_codes` leaves this code out: whether it keeps the server per chat is `folder_use.roots_keeps_per_chat`'s call (above).

The first two are recorded ONLY for a shared backend (`exclusive_token` empty). A 1:1 backend legitimately owns its single client, so the same frame there proves nothing, and recording it would disqualify servers for behaviour that is correct when unshared. `roots_requested` is recorded on any backend, with one client attached too (`_record_hazard(..., any_client=True)` in `backend_routing.py`): the request itself is the evidence.

A missing, unreadable or future-schema file reads as "nothing observed" — never as "safe". Recording is in-memory and safe on the event loop; the flush is blocking IO and runs off-loop from the heartbeat sweep. Prior observations are reloaded when the sink is installed, so a daemon restart does not forget them.

**Invalidation is tied to change, never to age.** Observations are stored per launch `identity` — the command/args, effective env and binary fingerprints the pool key already holds, so the recording site stamps one without doing IO on the loop. Each identity accumulates independently and nothing is ever moved or discarded across identities, because two backends for one NAME can be live at once: a blue/green drain keeps the outgoing build serving its attached stubs while the incoming one starts, so both can still record. A store that collapsed them into one row per name would let a late frame from the draining backend overwrite what the new build had already observed, and that reads as "nothing observed" for the build actually being kept — the permissive direction.

Invalidation therefore happens on the READ: a launch whose identity has no record of its own reads as unobserved, so upgrading or reconfiguring a server clears its verdict without any write-side deletion. The identity deliberately excludes the pre-flight schema — a hazard is an observation of real traffic and stays true however the prober evolves, so folding that field in would let a schema bump erase evidence the gateway actually witnessed.

There is no expiry by age, and that is a decision rather than an omission: a server that personalises state per caller does not become safe because a month passed, so ageing an observation out would manufacture a "safe to share" that nothing observed. The one case identity cannot cover is a frame THIS gateway misattributed — our own defect, which changes nothing about the server — so `clear(server_name)` is the explicit operator path for dropping evidence that is otherwise still current, and the only way to drop it.

Row count is bounded by the number of distinct builds of a server that **actually misbehaved**: an identity appears only once a hazard is observed under it, so a well-behaved server never occupies space however often it is reconfigured. No cap is applied, deliberately — any age- or count-based eviction can evict the CURRENT build's record while a chatty outgoing one survives, which is the failure this shape exists to prevent.

A file written **without** `identities` — by an older build, or by one this build later hands back to an older one — still loads. Its flat fields become one record under the empty identity: surfaced by the name-only read so the dashboard keeps showing the withdrawal, and matching no launch for the identity-checked read, which is the honest treatment of evidence that cannot be attributed. The name-only read (`codes_for_name`) unions across identities; that is a bounded difference in the safe direction — a row may show a withdrawal the next probe clears, never a recommendation the evidence contradicts.

Because the flush runs off-loop while `record` keeps running ON it, an observation can land between building the payload and clearing the dirty flag. The generation counter is captured with the payload and dirty is cleared only if nothing moved in between: clearing unconditionally would drop that observation permanently, leaving the ledger looking clean while the file lacked the entry — a hazard the gateway actually saw that never withdraws a recommendation.

## Durable contract 2 — local pre-flight cache (entry schema v2)

Path: `<records dir>/shareability-verdicts.json`. Writer and reader: this host only; never shipped, never exported.

```json
{"entries": {"<key>": {"ran": true, "callerSensitive": false, "reasons": [], "evaluatedAt": 1.0, "reportedVersion": "1.2.3"}},
 "applied": ["<server name>"]}
```

**A stored row also records the version the server reported for itself**, as a second validity input kept OUT of the execution identity. It closes the one blind spot a launch fingerprint cannot see: a runtime-resolved launch (`npx some-server@latest`) keeps command, env and interpreter byte-identical while the code behind it is replaced upstream. It may only INVALIDATE, and only when both sides know a version and they differ — an absent version means "no information", so one unprobeable pass cannot discard a good measurement. It is not identity material because the identity is what `PoolKey` is built from and a self-reported string is not part of a pool key. A mismatch DROPS the row rather than only hiding it from that read, because the dashboard row builder is IO-free and reads rows by name without checking either validity input — a row left in place would still be rendered, as a measurement of code that has been replaced and in the permissive direction. Dropping is confined to this branch: an identity mismatch keeps the row, because `binary_version` is the string `unknown` for a binary mid-install, an `OSError` and a `which` miss alike, so there a mismatch can mean "could not tell" and dropping would discard a good measurement on a transient read. The version is whatever the server chose to call itself, so where it reaches a log line it is escaped rather than interpolated raw and bounded in length: a newline would otherwise forge a second gateway log entry and an ESC would recolor the surrounding output. Escaping is preferred over dropping those characters because it keeps the evidence that the server sent them.

**Only the expensive measurement is cached, never the composite verdict.** The cheap evidence — declared env names, advertised capabilities, observed hazards — is re-read on every request and recombined by `assess`, so a hazard observed a minute ago changes the answer immediately without invalidating anything here. Caching the composite would go stale the moment the ledger grew an entry.

An entry that cannot say whether the pre-flight `ran` is dropped on read: treating it as "ran" would fabricate evidence.

**Entry key** is the execution identity, NUL-joined: `server_name`, `command_args_hash`, `env_hash`, `binary_version`, `SCHEMA`. Reusing the hashes `PoolKey` is built from means "the MCP was upgraded" or "its env changed" invalidates the measurement for free, and — because `hash_effective_env` drops secret keys — a credential rotation does NOT look like a different server here either. A name-keyed cache would keep serving a conclusion about a binary that no longer exists. `SCHEMA` is part of the key rather than a file-level version so a smarter pre-flight re-derives instead of inheriting, and a mixed-version rollout degrades to re-evaluation instead of a wipe. A row whose stored identity carries a different `SCHEMA` is DROPPED when the file is read, not merely refused on lookup: the dashboard row builder reads rows by name without checking either validity input, so a surviving row would render as a verdict, its server would count as measured, and the action offering to measure it would be disabled -- on exactly the installs a schema bump exists to re-derive. Dropping is unconditional here because `SCHEMA` is this build's own constant and cannot differ for a transient reason, unlike a binary fingerprint.

`binary_version` is the pool's own fingerprint (`stub.binary_fingerprint`), not a placeholder, and that matters for the **in-place upgrade**: same path, same args, new bytes. Without it the key hits, the pre-flight never re-runs, and a binary that BECAME caller-sensitive hands its first caller's `initialize` result to every co-tenant. The token covers the command and the content of each argument that names a script file (`stub_register._pool_binary_identity`, a suffix in `_SCRIPT_SUFFIXES` such as `.py`, `.js` or `.jar`, with a relative argument read in the backend's `work_dir`), so an edited `server.py` is a different key and a new chat starts a process on the new code instead of attaching to one still running the old. That is narrower than `evaluate._launch_fingerprint`, which hashes every file argument: a data file the server writes (`--db-path data.db`) would re-key the pool on every write, split the chats onto new backends and drop the hazard retreat recorded for the old key. A launch naming no script, or a script with another suffix, keeps the command's own token. For a launch that **runs this install's own code** (`hashing.runs_install_code`: the gateway's own interpreter, which `command_args_hash` deliberately encodes by alias so an approval survives a versioned upgrade, with `-m kiro_crew...` or the `deps_boot` shim in argv) the fingerprint also carries `code_fingerprint()`, because there neither the path nor the argv (`-P -m kiro_crew ...` names no file) can see the release that replaced the server's code; a third-party command, including one that merely runs on that interpreter (`python3 server.py`), keeps the binary and script hashes alone. Deferring that case to the hazard ledger is not equivalent — the ledger only fires after a session has already lost its tools, which is the outcome this feature exists to prevent.

One row per configured server, keyed by NAME, with the execution identity stored as a field inside the row. Reading compares that field against the server's current identity and treats a mismatch as no measurement, so an upgraded binary or an edited command still forces a re-measurement. Keying by identity instead would make one server add a NEW row on every command edit and every binary upgrade, so the file would grow with config churn and need a size cap, an eviction policy, and a newest-wins rule for readers who only know a name; overwriting one row removes all three, and the row count follows the config rather than the history.

**`applied` is keyed by NAME, not by execution identity** — deliberately. It records that a server's recommendation has already been written into config, and an operator who switched a server off must stay switched off across an upgrade of that server; an identity-keyed marker would re-flip it the moment the binary version changed. Applied markers are NOT pruned when a server disappears from config, because a server removed and re-added should not be seeded twice: it may have been removed precisely to stop it being stubbed.

Absent or corrupt cache reads as empty, which costs a re-evaluation and never a wrong answer.

## When evaluation happens, and what it costs

`mcp_gateway/evaluate.py` owns the one policy question the layers below refuse to answer: which servers are worth paying for. Only servers whose stored measurement is missing or taken under a different identity are provoked, so the steady state is a file read and a newly installed MCP costs two spawns once. A single pass provokes at most **two** servers — four short-lived processes, fanned out under the prober's own concurrency ceiling — so a machine that just had twenty MCPs added covers them over ten probes instead of paying forty spawns inside one request. Until a server is measured it reads as `unknown`, which is the honest answer rather than a delay. Names that start the same process (command plus args) are measured one after another, and never while a probe of one of them runs: each pre-flight holds `mcp_discovery.same_process_lock` across both of its spawns, taken before its fan-out slot, so a server that allows only one copy is not refused its second spawn and left unmeasured.

It also runs, unasked, after every background probe round: the one at gateway start and the one a newly added server triggers (`mcp_probe._start_first_sight_measure`, its own task, so the boot path that awaits the probe never waits on it). That pass is budgeted (`MAX_EVALUATIONS_PER_PASS`) and takes only `evaluate.first_sight` of the round: stdio servers that just answered their probe (`status == "ok"`), never a disabled one, one that needs sign-in (`needs_auth`, or remote) or one whose env holds a `secret://` reference. A round that overlapped a shutdown starts none, and an open MCP Servers tab is told only when the pass stored a verdict.

It runs from `POST /api/mcp/probe` — the explicit action that already spawns every configured server — and never while rendering a page. A failure there is swallowed: the probe's own contract is status and tools, and a shareability problem must not cost the operator the answer they asked for.

`MAX_EVALUATIONS_PER_PASS` bounds a pass reached from a REQUEST, so a machine that just had twenty MCPs added does not spend a spawn per server while somebody waits for a page; the remainder are evaluated on the next pass and read as `unknown` until then, which is the honest answer. An operator who asks for everything gets an UNCAPPED pass instead: `POST /api/mcp/measure` runs it as a background job and `GET /api/mcp/measure` reports `{running, done, measured, total}` so the wait is visible rather than hidden in a request. `done` counts servers ATTEMPTED and `measured` counts those that produced a verdict; they are separate fields because a pre-flight that could not run leaves no row on purpose, so that server is still unmeasured when the pass ends. A progress line has to advance on `done` or it would sit at zero for a whole pass in which nothing could be reached, while any claim about the OUTCOME has to be built from `measured` — reporting one number for both is what let a pass that measured nothing close by saying it had measured everything it tried, beside a table still showing every row as unmeasured and a button still offering the same count. When `measured` is zero the closing line is withheld entirely rather than rendered with a zero: silent, but never false, and the button's own unchanged count is what tells the reader nothing landed. A BUDGETED pass does not queue behind an uncapped one: the uncapped pass runs for minutes while the budgeted caller is a request whose status and tools are already computed, so it takes the lock only if free and otherwise serves stored rows. Nothing is lost by yielding -- its own cap meant it would measure a couple of servers, "not measured yet" is a state it already renders, and the pass holding the lock is measuring the same servers. One pass runs at a time — the store is rewritten whole, so two overlapping passes would each flush their own copy and the later one would drop the other's rows. A disabled server is never provoked — probing is the act consent gates. Measuring one server is isolated from the pass: every facet compared is JSON that server chose, walked by code that recurses, so the ways a hostile or broken payload can make the walk raise are not enumerable in advance. Any failure to measure a server therefore resolves to that server being unmeasurable rather than propagating, because the pass flushes only once at the end and an escaping error would discard every verdict already paid for at two spawns each. Cancellation is not a measurement outcome and passes through.

**The server decides what the Measure button counts.** `GET /api/mcp-gateway/servers` marks a row `measure_due` when a pass can still change its verdict. Its exact name must be a `list_servers()` server that is enabled, has a command, is outside the probe quarantine and names no `secret://` value in its env (`_probe_view`); no other row's verdict can change in a pass (a quarantined server is still pre-flighted, but a pre-flight never fills the probe cache, so its row stays `unknown`). Then either its verdict is `unknown` or carries `handshake_not_reproducible`, or it has one launch, no stored pre-flight and a `declared` or `no_objection` verdict, the two tiers a pre-flight can still raise. The stored pre-flight is read by name, as the row reads it, so one from an earlier identity counts as stored until a pass replaces it. The rows come from every agent spec while the pass probes only `list_servers()`, so counting every unmeasured row would keep the button offering, after every pass, servers that only another agent declares. A server the pass reaches but cannot finish (a pre-flight that cannot run) stays counted, which is the unchanged count above; any other server is never counted, and with nothing due the button reads "Nothing left this button can measure".

## The row builder does no IO

`GET /api/mcp-gateway/servers` loads both records ONCE, off the event loop, before it builds any row; `_assess_server` is pure and takes the loaded state as arguments. Reading per row put N synchronous parses of the cache on the loop for an N-server config — enough to stall the dashboard and every chat sharing that loop — and it also let two rows in one payload disagree about the same file. Both properties are pinned by structural tests, because reproducing the stall needs a large config and a loaded host while the property itself is exact.

## Auto-share at gateway start

With `mcp_gateway.enabled` on (the default since 0.15.0; a stored `false` is
never turned back on, only reported, see `docs/system-specs/modules/config.md`),
the gateway start shares every stdio server
nobody decided about, before it computes the stub set
(`mcp_gateway/auto_share.py::share_declared_servers`, run by
`GatewayOrchestrator._auto_share_mcp_servers` as a tracked task once the
dashboard socket is bound, off the readiness path; new stubs are applied live
through `_apply_mcp_stub`, the path a Share press takes, so new chats get them
with no restart and a chat that started before that runs the server per chat; a
start with every server decided takes no config lock and applies nothing). It writes `stub_overrides[name] = true` under the config lock,
so the MCP Servers page shows the real state, and the rewrite pass then approves the
launch by itself (`LaunchApprovals.auto`: sharing has no approval step). The person sees no card,
review dialog or folder question for such a server.

- **The rewriter's own fleet.** Candidates come from `folder_use.read_declarations`
  (every agent spec, the admitted crewmates, the global settings file), the
  declarations the rewrite wraps, so a server only another agent declares is shared
  too, and an unreadable source shares nothing.
- **Decisions win.** A name with any override, on or off, on the roster or with a
  folder answer is not touched, matched by exact name and canonical alias
  (`mcp_server_alias`), so an off saved as `npm:@playwright/mcp` holds for
  `playwright-mcp`. The page stores every off as `false`
  (`mcp_gateway_stubs._record_stub_decisions`), so an off survives every restart.
  The decision is taken again inside the config lock from the locked document and
  the `config.local.json` overlay, so a global off or a decision saved meanwhile wins.
- **Left per chat, with no step:** a server disabled in any declaration (never
  spawned), a never-pooled one (`rewriter_spec.is_unpoolable`), Kiro Crew's own
  `kirocrew-*` servers (they follow their roster and leader, and the opt-in ones stay a
  choice), a remote one, a server answered `uses_cwd`, and one with any declaration
  whose command, args or env name the chat's folder (`detects_chat_folder`), and one
  with any declaration that opts into the per-session label
  (`x-kirocrew-session-label: true`, `FolderDeclarations.labelled_among`; only
  the literal `true` opts in), since a shared backend could carry no chat's label,
  and one the edition keeps in each chat (`folder_use.edition_per_chat`).
  An IANA time zone such as `America/Chicago` does not name a folder. The filter-flag
  rule above also clears `--agent-sop-filter foo/*`, but `-cp lib/*` names a relative
  classpath and keeps the Java server per chat.
  A server that asks a chat for its roots is kept per chat by the rewriter afterwards
  (`folder_use.roots_keeps_per_chat`).
- **The label opt-in holds on every start.** The gateway start's rewrite pass adds
  the opted-in names in the configured stub set to `roots_excluded` beside the
  folder users (`FolderDeclarations.labelled_among`, the one predicate the
  sharing pass, the rewriter and the dashboard read), so a `stub_overrides` on
  recorded before the opt-in was declared stops wrapping the server at the next
  start; the entry is left as it is. The server row reports `can_stub: false`
  and `session_label: true` with `cwd_roots` false, since no folder answer
  changes this, so the page's Details line names the opt-in as the reason; the
  toggle's answer-only path reports no routing change for it. The write route
  is a backstop for the same rule: an enable press for an opted-in server is
  refused `409 session_label`, and the batch share skips it with that reason
  (`mcp_gateway_stubs`), so no override or launch approval is recorded for a
  server the rewriter will keep per chat. The declarations
  that were read count even when another source could not be: the opt-in never
  widens pooling. One exception keeps today's routing: a name with a vault
  reference in any declaration (`FolderDeclarations.vault`) is not kept per chat
  by the opt-in, because the per-session element withholds the label from such
  an entry anyway and an unwrapped entry would launch with the literal
  reference.
- **The edition's per-chat list holds on every start.** An edition names, in
  `McpToolingProvider.per_chat_mcp_servers`, servers that sign in with something
  only a chat's own copy can reach, such as the chat's ssh-agent: a shared backend
  runs from gatewayd with `SSH_AUTH_SOCK` scrubbed, and only a name in
  `ssh_auth_sock_consent.json` `mcp_gateway_backends` gets the gateway's socket back
  (`daemon/launch.py`, `agent_socket_resolver`). `folder_use.edition_per_chat`
  matches a declared name to the list by itself or its canonical alias, leaves out
  a name granted that socket (shared as before) and one with a vault reference in
  any declaration (it keeps its gateway routing, since unwrapped it would launch
  with the literal reference), and keeps none when the hook raises. Auto-share
  skips the rest, and every rewrite pass adds them to `roots_excluded` (the
  `per_chat` input of `launch_resolve.rewrite_kwargs`), so a
  `stub_overrides` true already recorded stops wrapping the server at the next start,
  the entry left as it is, and a change in the list or the grant changes the
  rewrite fingerprint. The row reports `can_stub: false` and `edition_per_chat:
  true`, turning Sharing on is refused `409 edition_per_chat`, the batch share skips
  it with that reason, and the memory footprint counts it as not shareable. The
  public Default lists none.
- **Crewmate servers are shared like any other (owner-accepted risk).** The crewmate
  folder (`config.paths.mate_agents_dir`, its conductor and worker specs included)
  sits outside the sandbox's read-only seal, so a session can add a stdio server to
  an admitted crewmate file, or change the launch of one, and the gateway start
  records and shares that launch with no person's look at it. It still runs inside
  the global `standard` sandbox on Linux and macOS (not on Windows). The owner
  accepted this risk (RFC `rfc-mcp-zero-approval-sharing`); no seal is added here.
  The declaration watch does not follow that folder (`auto_share._declaration_paths`),
  so an edit there restarts no broker and resets no chat; it takes effect at the
  next gateway start, as on main.
- **A session fenced tighter than a shared backend keeps its servers per chat.**
  A shared backend runs in the global `standard` sandbox, so a session at a
  stricter tier, or an enforced harness under the credential mask, is marked
  through its environment and on each stub element's own env
  (`session_confinement.PER_CHAT_ENV`), and each of its stubs runs the server per
  chat through the local fallback. A server whose env holds a `secret://` value,
  which only the gateway resolves, is not started: its stub answers with why it
  is not available (`stub_link._serve_refusal` with the reason
  `stub_fallback._secret_refusal_reason` gives). The mount check
  leaves such stubs out, since they never register with the broker.
- **Live, not only at start.** The same task then watches the declaration files
  (`_watch_mcp_declarations`: a stat pass every 15 s, a full read only when one
  moved). When an MCP file the agent spec is built from changed by hand
  (`~/.kiro/crew/mcp.json`, `~/.kiro/settings/mcp.json`;
  `auto_share.mcp_sources_fingerprint`), the watch first rebuilds the agent specs
  (`auto_share.refresh_agent_specs`), since nothing else rebuilds them from such an
  edit on every platform. When a declaration file moved, it also brings
  `kirocrew-worker.json`, a copy of `kirocrew.json`'s servers, up to date
  (`auto_share.refresh_worker_mirror`, the worker spawn's own check) before it reads
  the launches: an app registration writes `kirocrew.json` alone, and a copy left to
  the first worker spawn would change the declared launches a second time and reset
  the open chats twice for one change. When the declared stdio launches change (a server added, removed, or
  its command, args or env edited by hand), it re-runs the pass and applies it
  through `_apply_mcp_stub`. A new value of a per-launch env nonce
  (`agent_spec_format.volatile_env_keys()`) is not such an edit: the launch
  digest the watch compares (`folder_use._launch_digest`) leaves that value out,
  as the MCP source-file digest does, so a launcher that re-stamps it into the
  agent specs on every launch changes no launch. The key itself and every other
  env value still count. The digest takes the command as the rewriter resolves
  it (`rewriter_launch._resolve_target_command`), the value the daemon target and
  the launch approval are keyed on, so a tool that rewrites an absolute command
  to the bare name that resolves to it changes no launch; a command that
  resolves nowhere keeps its written spelling, and a bare name that now resolves
  to another file is a changed launch. No `args` and `[]`, and no `env` and `{}`,
  are one launch. The broker changes only when the pass
  changed the shared set or the launch of a server the broker routes moved
  (`auto_share.changed_launch_names`); an edit to a per-chat server, or sharing
  switched back on with nothing new to share, applies without it. An unrelated
  spec edit changes nothing. The running daemon takes just the added, dropped and
  edited servers (`_replace_mcp_targets`, "Changing one server in place" in
  `mcp-gateway-daemon-lifecycle.md`), and only the chats that need the change are
  reset. When it cannot, the watch forces a broker restart (`launch_approved=True`),
  which resets every open chat.
  A launch is keyed by its declaring file too, so the same server added to one
  more agent counts as a change. That change is not a restart: when only the
  files that declare a routed server moved and its launch did not
  (`auto_share.edited_launch_names` names no routed server), the daemon already
  holds the launch, so the watch rewrites the agent overlays in place
  (`_refresh_mcp_overlays`) and resets no chat. A changed per-tool grant (a spec's
  `tools` naming the server one tool at a time, the stub's `--granted-tools`) is keyed
  with the declaring file the same way, so a `tools` edit also rewrites the overlays in
  place and restarts nothing. A reserved `kirocrew-*` name
  is keyed by the managed invocation the rewriter launches in place of its
  declared `command` and `args`, and by only the `env` keys its ownership rule
  lets through (`folder_use._launch_digest`), so a spec that
  hand-writes `kirocrew-core` takes this path too. New chats of the agent that
  gained the server get its stub, and an open chat whose backend applies an MCP
  change at its next turn is marked for it (`mark_sessions_for_mcp_change`), as
  after an MCP Servers write. A refresh that did not rewrite the overlays (it
  refused, or no broker is up yet) falls back to the forced restart. Without this, a program that writes its
  server into a spec after every rebuild restarts the broker on each turn. A
  forced restart logs a WARNING that names why. The watch runs for the gateway's lifetime and
  starts even when sharing is off at boot: a poll while sharing is off does
  nothing, and the first poll after it is turned on runs the pass once. A pass
  that fails (the config write raises, or the live apply left no broker at all,
  as after a rewriter failure) keeps the old state, so the next poll runs it
  again; a failed boot pass is handed to the watch the same way (`pending`). A
  broker start that failed and is being retried (`_mcp_gateway_pending`) counts as
  landed, so the watch does not stop it and reset every chat on each poll.
- **An add card's off is recorded.** An `mcp.server` add card that leaves a new
  local server per chat (the sharing box unticked, or not safe to share because
  of a folder signal or a missing claim) records `stub_overrides[name] = false`,
  with the `uses_cwd` answer for a folder signal when none is recorded
  (`change_card_mcp_server._kept_off`, the "Sharing: Off" line), so auto-share
  does not share what the card kept per chat. A change card keeps the server's
  current sharing, and the record restarts no chat.
- **Servers deleted from an MCP file leave the agent spec through the rebuild.** On
  an MCP file change the watch runs the spec rebuild, whose own reconciliation
  (`agent_materialization.mcp_sources`) drops a copied server no file declares any
  more and keeps an entry the owner wrote. The watch deletes nothing itself. A spec Windows refuses to open while another writer replaces
  it (a sharing violation) makes the declaration read incomplete, so the servers it
  holds are not taken for removed.
- **Removed servers leave the list.** An entry that turns on a server no
  declaration carries any more is dropped (`stale_on`), so the share list and its
  count name only real servers; a person's off for that name is kept. Only an
  entry the pass would write again when the server comes back is dropped: a name
  on the roster (`stub_roster`), one with a folder answer (`cwd_use`) and a
  `kirocrew-*` opt-in keep theirs. Nothing is dropped while a declaration file
  will not parse (`FolderDeclarations.some_unparsed`), since the server may come
  back with the fix. The
  shareability ledger's own rules (a refuted server gets a private backend)
  apply as for any stub.

This is the auto-share every recommendation would otherwise have needed, so the
verdict-driven seeding below stays unwired.

## Seeding: designed, present, not yet wired

`mcp_gateway/seed.py` turns verdicts into configuration, and it has **no production
call site** — nothing on the startup path calls `plan_seed` or `apply_seed`, so a
start does not change `mcp_gateway.stub_servers` today. The module and its tests
ship ahead of that wiring because the wiring needs the config lock and deserves its
own review; the section below is the contract it will honour when a caller exists,
not behaviour a reader can observe now.

Three properties, each chosen so the operator is not surprised:

- **At start, never mid-run.** Nothing changes under a live session, so the failure this feature exists to prevent — a chat losing a server's tools because its backend was recycled — cannot happen as a side effect of seeding. No live re-apply path is needed either: `SessionManager.refresh_defaults` deliberately does not retrofit running sessions.
- **Written into the config, not acted on implicitly.** The MCP Management page renders the resolved stub set, so materialising the verdict there is what makes the row's toggle show the true state. The operator sees the decision in a file they own. A gateway that routed differently from what the page claimed would be the dishonest alternative. The decision lands in `mcp_gateway.stub_overrides` — the roster in `mcp_gateway.stub_servers` belongs to whoever ships it, and the page resolves the two together.
- **Once per server.** After the first seed the config is the operator's; a later start that finds the same recommendation must not undo their choice.

Seeding never turns the global `mcp_gateway.enabled` sharing switch on by itself. A recommendation to share is reported in `SeedPlan.wants_share` and left for a separate decision, because flipping that switch changes topology for every stubbed server, including ones stubbed for unrelated reasons.

`plan_seed` is pure and returns a plan; `apply_seed` mutates a loaded config section and records the markers. The caller owns reading, locking and writing the file, so the same logic serves the tests and the gateway with no second implementation.

## Reason codes

`Reason` separates a stable `code` from a `detail`. The code is the enum-like vocabulary the UI translates; the detail carries verbatim observation — an env variable name, a capability path — and is NOT translated.

That split is also the export contract. The telemetry layer requires low-cardinality enum-like attribute values and forbids user content, so any future aggregation may carry `code` and never `detail`: a server name or an env variable name must not leave the host. Remote aggregation is out of scope here; the OTLP path already exists and is opt-in and local-only by default.

| Code | Strength | Ground |
|---|---|---|
| `observed_hazard` | refuted | Ledger entry; detail is the hazard code. **One of only two durable grounds for refusing to share, because it happened rather than being inferred.** |
| `not_stdio` | disqualified | No stdio pipe — out of scope, not unsafe. An entry is remote when `mcp_cleanup.mcp_entry_is_remote` says so: it has a `url` and either a `type` of `http` or `sse` or a blank or absent `command`. The rows, the rewriter and the probe all read that predicate, so a placeholder `command` (the agent spec schema requires the key) never makes a remote entry shareable. **The other durable ground, and the only remaining `disqualified` code.** |
| `handshake_not_reproducible` | note | Pre-flight saw a divergent replayed surface (capabilities, protocol version, `serverInfo` shape, or the tool list). Reported and gates nothing: see below. |
| `session_bound_by_construction` | disqualified | A managed server that resolves its caller from its own process rather than the injected caller block -- or that consumes the block yet is deliberately withheld from the shareable classification. Kept gating because a session-bound server resolves ONE session identity from its own process for every co-tenant of a shared backend, so `mcp_cron._check_cron_job_ownership` matches each caller against that single resolved key and serves one session's rows to the rest rather than merely losing a feature -- and no routing-shaped hazard code would ever record a frame that WAS routed, only to the wrong session. No current producer: `kirocrew-computer` qualifies because its pooled separation is negotiated at the handshake (`tenant_nonce`), and the reason remains the conservative default for a managed server that consumes the block yet cannot make that guarantee. |
| `rotating_secret_env` | note | Declares an env name excluded from the pool key. Detail is the name. Not emitted for a name in `mcp_gateway.pool_identity_env`, which IS in the pool key. |
| `degrades_when_shared` | note | `logging`; detail is `logging_level`. |
| `not_probed` | unknown | No handshake was observed. |
| `declares_caller_identity` | declared | Advertises the caller-identity extension. |
| `preflight_passed` / `preflight_not_run` | declared | Whether the declaration has actually been tested. `preflight_passed` is emitted only when the pass ran AND found no divergence, so it never appears beside `handshake_not_reproducible`. |
| `all_tools_read_only` | supporting | Every tool declares `readOnlyHint`. Positive evidence only. |
| `no_tool_annotations` | supporting | Annotations were unavailable; detail is the negotiated protocol version. |
| `no_objection_found` | no_objection | Nothing disqualifying was found. |
| `no_tools_listed` | supporting | `tools/list` produced nothing. |

### Why three of those are notes rather than disqualifiers

This layer exists to turn pooling ON for an operator who was never going to
hand-pick which servers may share a backend. That makes the cost asymmetric in a
way that runs opposite to the usual intuition: a wrong *yes* produces a hazard the
broker observes, retreats from and records, while a wrong *no* produces nothing at
all — the operator was not sharing anyway — and costs the layer its entire reason
to exist. Caution here is the failure mode, not the virtue.

Measured against that, three codes would disqualify on an inference alone, so they are notes:

- `handshake_not_reproducible` — two spawns that both vary `clientInfo` cannot
  separate "computed from the caller" from "varies for the server's own reasons"
  (startup feature detection, a reachability probe). The second kind gives every
  co-tenant of one process the same answer, exactly as an unpooled process does
  within its lifetime. The row is also re-derived every pass rather than frozen, so
  a wrong one lives until the next measurement instead of for ever.
- `degrades_when_shared` — the capability does not leak, because
  `backend._notification_owner` already DROPS an unattributable request-scoped
  notification rather than broadcasting it. And it is not a property of the
  server: it is a gap in this broker. Log verbosity is fixable by emitting at the
  finest level any tenant asked for and filtering down per stub.
  `notifications/resources/updated` carries no entry here because it needs none:
  the broker keeps the `uri -> {stub_uuid}` subscription table
  (`backend._resource_subscriptions`) and delivers each update to exactly the
  stubs subscribed to its URI, or to the listener whose `subscriptions/listen`
  named it. The table's contract is delete-not-relax — an
  entry leaves the moment the broker learns to attribute the frames it covers.
- `rotating_secret_env` — a secret-prefixed key is never forwarded into a shared
  backend at all (`daemon/launch.py::_declared_non_secret_env`), so a pooled backend
  receives *nobody's* secret rather than the wrong session's. What pooling costs is
  a server that authenticates from declared env; one following the documented
  pattern (read the credential from disk) declares the key without needing it and
  pools fine, and the declaration cannot tell those apart. Naming the variable in
  `mcp_gateway.pool_identity_env` is how an operator resolves that ambiguity for a
  server that genuinely does authenticate from env: the key joins the pool key, so
  it is forwarded, `_withheld_env_count` stops counting it, the rewriter pools the
  entry — and this note goes with it. The withholding tracks the guard that
  actually runs in BOTH directions; leaving the note would make the page decline a
  share the broker performs.
`session_bound_by_construction` is NOT in that list. It looks like the same
shape -- a feature that stops working -- but the consumer decides what EMPTY means,
and a session-bound server resolves ONE identity from its own process for every
co-tenant, so `mcp_cron._check_cron_job_ownership` matches them all against that
single resolved key and serves one session's rows to the rest. That is a cross-session authorization
failure, and it is the one case the retreat cannot backstop: both hazard codes
describe frames that could not be routed, so serving the wrong session's data
produces no record. No managed server produces it:
`kirocrew-computer` qualifies because the separation its UNNAMED co-tenants rely
on is negotiated rather than assumed -- `gatewayd` advertises `tenant_nonce`, and
a stub that asked to pool it against a daemon that advertises none execs a
per-session backend instead. The reason remains the conservative default for a
managed server that consumes the block yet cannot make that guarantee, and for
a new one, which starts unadopted.

`*.listChanged` is deliberately absent from all of the above: those notifications
are global broadcasts (`backend._GLOBAL_BROADCAST_NOTIFICATIONS`) and are safe to
fan out to every attached stub. One that arrives on a `subscriptions/listen`
stream carries that stream's listen id and goes to its listener only. A SEP-3415
push frame (`notifications/events/*`, `list_changed` aside) carries its
`events/stream` request id under the same key and goes to that subscriber only,
tagged with the subscriber's own id (`_listen_stream_frame`); one tagged with any
other request is dropped.

Degradation detection is by PRESENCE of the capability key: in MCP an empty
object is the standard way to advertise a capability that takes no sub-options,
so `{"logging": {}}` means `logging/setLevel` IS supported, and truthiness would
read a server that advertises logging as one that does not. What logging costs on
a shared backend is that the last caller's level wins and a log line tied to one
caller's in-flight call is dropped — noisier logs and missing lines, which is why
it is a note. A flag-leaf entry — one whose leaf can be `false`, the server
explicitly declining the capability — needs a truthiness test instead, and adding
one to `_SHARED_BACKEND_DEGRADATIONS` means adding a per-entry detection mode
alongside it. `resources.subscribe` is deliberately NOT in the table: the broker
keeps a `uri -> {stub_uuid}` subscription table (`backend._resource_subscriptions`)
and delivers each `notifications/resources/updated` to exactly the stubs
subscribed to its URI (a listen-stream update to the listener whose listen
named it), so subscriptions survive pooling and there is nothing to
warn the operator about.

Tool annotations (`readOnlyHint` and friends) exist only from MCP 2025-03-26 onward. The HTTP probes (`mcp_discovery._probe_remote`, `connections/l1_smoke.py`), the stdio probe and the gateway backend handshake offer `MCP_CLIENT_PROTOCOL_VERSION` (`2025-06-18`) and step down once to an older listed revision such as `2024-11-05` on a `-32602` answer (`downgrade_protocol_version`). Annotations are therefore treated as opportunistic positive evidence: present means something, absent means nothing.
