# Computer Use Module (native desktop GUI automation)

Lets the agent **read and drive the operator's own desktop applications** through
the platform accessibility layer: enumerate on-screen apps, walk one app window
into an indexed accessibility tree, then act on an element by index (press,
type, set a value, scroll, perform a named action) or — for UI that exposes no
addressable element — on a screen point (click, drag). macOS and Windows both drive the
full tool set, differing in how input is delivered rather than in what is
supported (see [The Windows driver](#the-windows-driver)); Linux runs Kiro Crew's own X11 driver (see [The native Linux driver](#the-native-linux-driver)). Each OS has one built-in driver and nothing is downloaded.

Two things this module is NOT, stated up front because both are load-bearing
product decisions rather than implementation gaps:

- **Element-targeted, non-pointer input is the DEFAULT and the only thing
  available out of the box.** `computer_click` with an `element_index` performs
  `AXPress`, which activates a control with no pointer involved at all, and it is
  what `auto` picks whenever an index is present. Coordinate clicking and
  `computer_drag` are available for canvases, maps and custom-drawn UI, and they
  too leave the physical cursor alone — `click_method: "app_post"` posts a
  *located* mouse event to the target process with `CGEventPostToPid`.

  The one path that warps the real cursor is `click_method: "global"`. It has to be
  NAMED by the model — `auto` never resolves onto it — and every use emits a SEL
  record under its own `tool_kind`, so the pointer stays where the operator left it
  unless the model explicitly asked otherwise. Earlier revisions of this document
  asserted flatly that "the pointer never moves"; the accurate statement is that it
  never moves *by accident*. See
  [Coordinate clicking, drag and the real-pointer path](#coordinate-clicking-drag-and-the-real-pointer-path).
- **It is off until the operator turns it on**, out-of-band, in a file the agent
  can neither read nor write. See [The keystone primary enable](#the-keystone-primary-enable).

Two optional, human-facing views ride alongside, neither of which grants the agent
anything: the [live view in the chat](#the-live-view-in-the-chat) mirrors screenshots the model
already read (or, with `computer_use.live` on, streams the driven window to its
owner), and [Cursor Motion](#cursor-motion-a-real-desktop-overlay-cosmetic-only)
draws a fake cursor on the real desktop so a watching human can see where a `global`
click or drag is about to land. Cursor Motion is **not** the pointer and is
deliberately invisible to `screencapture`.

> Prior art: the tool surface and the per-turn element-index discipline are
> modelled on the open-source `open-codex-computer-use` MCP contract (MIT),
> which we probed to validate the shape. Two pieces follow published designs. The
> Cursor Motion curve in `cursor_motion.py` follows `open-codex-computer-use`. The
> `sky_click` recipe in `macos_skylight.py` follows the macOS driver of trycua/cua (Cua AI, Inc.), as
> `open-codex-computer-use` also publishes it, and takes yabai's focus-without-raise
> and key-window event records. All three are MIT. Both pieces are written anew with no code copied,
> and `NOTICE` and the "Ported rule sets" section of `THIRD-PARTY-NOTICES` carry the
> credits. The driver, the compression pipeline and the security floors are
> Kiro Crew's own.

---

## Architecture: thin shim, in-gateway dispatch

```
kiro-cli
  └─ spawns  kirocrew mcp-computer            (stdio MCP server: kirocrew-computer)
       │      THIN SHIM — resolves session identity strictly, forwards, returns text
       ▼
     POST /api/computer-use/invoke            (loopback, X-Internal-Secret)
       │
       ▼  GATEWAY PROCESS
     dashboard/handlers/computer_use.py
       └─ computer_use/tools.py  ── the ONE dispatch chokepoint
            1. MCP_COMPUTER_SCHEMAS validation
            2. enable_state.is_enabled()                  keystone primary enable
               then service.session_refusal_for_call(state)  no desktop in this session
            3. OS identity + cached element/pointer-shape resolution
            4. gate.require_computer_use / require_pointer_move  SEL audit (no decision)
            5. policy.check_app                           target policy
            6. index freshness
               then point_click.resolve()                 coordinate auto click
               then fingerprint + policy.check_input_target
            7. service.py → ComputerUseBackend → driver; re-snapshot + redact
```

### Why the stdio process is a thin shim and the work happens in the gateway

The MCP stdio process does **no** accessibility work and **no** auditing. It checks
the keystone enable (so a disabled feature advertises zero tools), POSTs to the
gateway over loopback with the `X-Internal-Secret` handshake (the pattern
`mcp_core.py` already uses — the same `.local_secret` file; `X-Local-Secret` is its
sibling header, read only by `GET /api/token/local`), and relays the text result
back. Everything of consequence happens in the gateway.

### The shim is not spawned at all unless it can be used

`agent._computer_use_spec_gate()` decides whether `kirocrew-computer` appears in
the **emitted agent spec**: the keystone enable **and** a supported driver, or no
entry. This is a separate control from the two in-process checks, and it has to be,
because those run inside a process the spec already caused kiro-cli to spawn — they
can make a disabled feature advertise zero tools, but not make it cost nothing. It
cost ~109 MB of resident memory per chat process (including every `spawn_run`
subagent), and on a platform with no driver it cost that for a capability that could
never have done anything at all.

The support half asks **which platforms have a driver at all**
(`backend.platform_could_be_supported()`), never an inline `IS_MACOS`. That
distinction is what kept the server out of the spec on Windows after the Windows
read-path driver shipped: a hardcoded OS check left `@kirocrew-computer` in `tools`,
so the model was told the tools existed while no server was ever spawned to serve
them. `test_the_gate_names_no_operating_system` pins the predicate against that
regression.

The predicate is deliberately the CHEAP, optimistic half: it reads
`platform_compat` flags against `_SUPPORTED_PLATFORM_IDS` and answers "a driver
exists for this platform", not "it works on this host". It is **not**
`get_shared_backend().status()`, which would import the platform driver plus five
`WinDLL` loads (measured 31 ms and 32 modules on Windows) on a boot path, for an
answer the in-process checks make again anyway: `enable_state` runs in `_list_tools`
and again in the dispatcher, inside the process that would have done the work, so a
host whose driver turns out not to load still refuses — it just refuses there
instead of here. Never use this predicate to decide whether an ACTION may proceed;
for that `status()` is the only honest answer.

The keystone is tested **first** because both conditions must hold and both fail
closed, so the order is free to be the cheap one: `is_enabled()` is one small JSON
read, and it makes even the flag comparison unnecessary when the operator has not
opted in.

The gate **fails closed** — a missing, unreadable or malformed keystone yields no
entry — matching `enable_state`'s own posture, for a stronger reason: the open
position hands out the operator's whole desktop.

`is_enabled()` reads whatever the gateway last endorsed, not a tampered disk file.
`computer_use.json` is a per-file read-only sandbox leaf, and the Linux bind stops
sealing it after the gateway's next rename-save, so a prompt-injected agent could
write `enabled: true` directly past the seal; where the namespace sandbox seals it,
`enable_state.load_state` parses the gateway-endorsed copy whenever the on-disk bytes
differ (whole-file, so every key including `enabled` is covered). `save_state`
endorses its own serialized bytes before the rename publishes them (both under
`computer_use.json.lock`; a save stopped between them is undone at the next start), and the dashboard
saver's strict read (`_read_state_strict`) reconciles the same way before it mutates,
so nothing re-endorses a tampered `enabled: true`; while the keystone is pending, an
ordinary save of it is refused (`file_pending_review`) until the owner applies or discards. Where the
sandbox seals the keystone, a copy that cannot be written aborts the save, and an
unreadable copy reads as an unreadable keystone (disabled). A keystone with no endorsed copy
yet is endorsed as it is by the gateway's next start (`adopt_unendorsed`, a JSON object stored
as Kiro Crew writes one); any other is read as written until the gateway's first save of it
endorses it or a later start adopts it. A keystone that
differs from its copy (a hand edit, or an in-sandbox write) is PENDING: `is_enabled()` keeps
reading the endorsed copy until the dashboard owner applies or discards the change in
Settings > Security (owner-gated, CSRF-guarded, never an agent or MCP tool), so writing
`enabled: true` from a sandbox never enables computer use on its own. Apply runs the PUT's
own field validation (`keystone_patch`: `enabled` a boolean and not locked by policy,
`keep_screen_awake` a boolean, `allowed_apps` / `extra_denied_apps` pattern lists within the
PUT's caps, lowercased as the PUT stores them) on the keys the edit changed; a refused value answers `409 write_refused` with the
PUT's message and the keystone stays pending. This applies only where the Linux namespace sandbox
actually seals the keystone (`loosening_provenance.enforcement_active`: a Linux host that
can build the namespace sandbox, probed once per process); off Linux, and on a Linux host
without user namespaces, the keystone is read as written. Mechanism and threat:
[security](security.md) and [config](config.md).

Both in-process checks stay, and they cover what the gate structurally cannot: the
keystone flipping **off** mid-session, after the spec was written and the backend
spawned. The gate covers what they cannot: the process existing.

**The usage text follows the same gate.** How to call the `computer_*` tools is
`kirocrew-computer`'s own MCP `instructions` (`kiro_crew.mcp_instructions.COMPUTER`),
so it reaches a session exactly when the server is mounted, in the harness's own
system prompt ([mcp.md](../../architecture/mcp.md), "Server instructions travel
with the server"). The default agent prompt (`config/prompt.md`) holds a
`{{COMPUTER_USE_BLOCK}}` slot for the other case only:
`ContextBuilder._resolve_prompt_templates` leaves it empty
(`context_assembly.sections.computer_use_block(True)`) when
`_computer_use_spec_gate()` is open and fills it with a short pointer to Settings →
Computer Use when it is closed. The reading is taken whenever the session's backend
spawns -- at session start and again on a resume -- and reused by the
post-compaction re-render, so the restored block matches the tools that backend
mounted. A session open across an enable resumes its own transcript after the reset
(the session map keeps its id), and a resume re-sends no contract, so the pointer
also tells the model to read the `computer-use` skill if the tools turn up. The
mirror case, a session open across a disable, holds no stale usage text: the
instructions left with the server, and the next compaction restores the pointer.
A user prompt override under the data home (`prompt.md` there) is the user's own
text: one copied before the slot existed still carries the section inline and
keeps it whatever the gate says. The usage text names what each built-in driver
does with a keystroke and a coordinate click, so the model can relay it: on Windows
a keystroke takes the user's keyboard focus and a coordinate click presses the
control under the point or is refused; on Linux a keystroke takes the keyboard
focus, a coordinate click reaches the window without moving the pointer, and a
Wayland desktop runs element-addressed actions only. Its summary line names what
Linux `auto` drives: X11, and a Wayland desktop by element only. Pinned by
`test_context_computer_use_block.py`, `test_prompt_compact_contract.py` and
`test_mcp_instructions.py`.

`tools` is **not** touched. The `@kirocrew-computer` ref the shipped
`defaults.json` grants stays where it is: a ref resolves against the agent's own
`mcpServers` plus the global `mcp.json`, so once the entry is withheld the ref names
nothing and launches nothing. Removing it would destroy a mount the user may have
narrowed to a single tool and cannot be reconstructed on re-enable — the bare ref the
template re-adds is wider than what they chose.

The entry's `autoApprove` and user `env` keys are the one thing an off/on cycle does
reset. Stashing them would need a sidecar the agent can write, and an approval
restored from there would never reach the PreToolUse gate — see
[Managed servers](../../architecture/mcp.md#managed-servers). The operator
re-applies them. Pinned by
`test_computer_use_registration.py::TestSpecEmissionGate`,
`::TestGatedEntryIsNotPreserved` and `::TestGatedRefsAreLeftALONE`.

Three reasons the split is worth the extra hop, none of them governance:

* **the native work is centralized in the gateway.** Driver exceptions are
  converted at the one `_guarded` seam the native drivers share
  (`backend.run_guarded`), and computer use's own bounded pool
  (`dispatch_pool.dispatch_executor`, see [Threading](#threading)) keeps a wedged
  application off the event loop and off the pools the rest of the gateway uses.
  Neither mechanism contains a native process crash: a ctypes fault can terminate the
  gateway (see [Known limitations](#known-limitations));
* **the snapshot cache has to be shared.** Element indices only mean anything
  against the walk that produced them, and that cache (`index.SnapshotIndex`) lives
  in the gateway. A per-shim cache would make every follow-up action refuse;
* **the audit belongs where the action happens.** SEL is a gateway service, and the
  trail is now the operator's primary record of what the agent did to their desktop.

**The shim MUST be told the data home.** Both processes read the keystone
`computer_use.json`, and a child does **not** inherit the gateway's
`KIROCREW_HOME` — the managed spec's `env` map is the only channel, so
`agent._managed_mcp_env()` pins it there (for every managed server, not just this
one). Without the pin the two sides read DIFFERENT homes, and the failure mode is
worse than a plain error because it is silent and self-contradictory: Settings writes
`enabled: true` to the override home, `mcp_computer` reads `false` from the default
one and publishes an empty `tools/list`, so the panel shows the feature ON while the
agent truthfully reports it has no computer-use tools. Both are telling the truth
about different files. Found by running the feature under `KIROCREW_HOME` in dev mode.

The pin is resolved through `paths._valid_override_home()` rather than reading the env
var, so an override the loader itself REFUSES is not handed to a child that would then
disagree in the other direction — the guarantee is *agreement with the gateway*, not
validity. It is refreshed like `command`/`args` (not preserved like `autoApprove`,
which is a user customization): a config written under an override and later refreshed
on a default install has the stale key REMOVED. A default install emits no `env` at
all, so the spec is byte-for-byte unchanged there. Pinned by
`test_computer_use_registration.py::TestDataHomePin`.

**Session identity.** The shim resolves it with
`mcp_core._resolve_session_key_strict()` — the gateway-injected per-call caller
block first (the shim advertises `kirocrew.caller-identity`, so gatewayd injects
one whenever it can name the caller — the only source that holds on a pooled
backend serving many sessions), else the env `KIROCREW_SESSION_KEY`, else
`KIROCREW_HOST_PID` plus the HMAC sidecar signed with `sel_hmac.key` (refused
to the file tools, `VISIBLE` to a sandboxed shell). It is used for the audit
record and for the live-view relay's attribution, **not** as an authorization input: an unresolved key does not refuse the
call, because there is no per-surface ceiling left for it to select.

That is enforced in the SHIM as well as the gateway, and it has to be: neither
accepted source exists for a GUI-launched kiro-cli on **macOS**, **Windows** or
**Linux**, the three platforms, each with one native driver (`select_default_backend`
builds `MacOSBackend`, `WindowsBackend` and the X11 `LinuxBackend` in `linux_driver.py`,
and reads no `driver` key). `KIROCREW_SESSION_KEY` reaches a child only from a launcher that
already knows which session it is spawning for — the ACP spawn path
(`acp/client.py`) and the script-cron launcher (`cron_script.py`, which spawns one
process per job under `cron:<job id>`) — and `KIROCREW_HOST_PID` only from the Linux
sandbox launcher (`sandbox.main`, which exports it before re-exec). A GUI-launched kiro-cli has no such launcher
above it, so it carries neither. An earlier revision refused in the shim on the
reasoning that an unproven key is indistinguishable from an unattended surface —
with the unattended rule gone, that left the feature returning *"the calling
session could not be identified"* for every ordinary dashboard chat on macOS.
Found by using it.

The STRICT resolver is still the one called: the lenient variant walks a file
`mcp_core` documents as "agent-writable and therefore forgeable", and an empty audit
identity is honest where a forged one is a lie. The cost is attribution, not a
control. `test_mcp_computer.py::test_the_shim_carries_no_identity_refusal_at_all`
guards the absence, because a behavioural test alone passes just as well with a
refusal that happens to be unreachable.

**An unresolved key becomes `unresolved:<shim pid>[#<connection nonce>]`, never the
empty string** — and
that is a correctness fix, not cosmetics. `SnapshotIndex` namespaces entries by
`(session_key, window_key)`, so an empty key collapsed EVERY unresolved session onto
one `("", window)` slot. Since unresolved is the normal case on macOS, two concurrent
sessions observing the same window overwrote each other's element indices — and each
one's own `verify_fingerprint` still passed, because both trees describe the same
window, so the wrong-target action had nothing reporting it. kiro-cli spawns one shim
per session, so the shim's own pid separates the namespaces exactly as far as the
sessions are genuinely separate — in the 1:1 shim topology. On a POOLED backend one
process serves many sessions, so the pid separates only what the injected caller
block does not already name: co-tenants gatewayd CAN name get real per-session keys,
and the ones it cannot are separated by the **per-connection nonce** gatewayd injects
alongside the caller block (`_meta."kirocrew.tenant".nonce`). The nonce is
gateway-minted and stripped on every inbound frame like the caller block, so a stub
cannot choose to share a peer's namespace; it carries no session key, so
`CallerContext.from_meta` still finds no identity and nothing is laundered into
attribution. Both halves are read at call time rather than
captured at import, so a forked child cannot inherit its parent's string and
re-alias with it.

Absent nonce is the normal 1:1 case (no gateway, or a backend that never advertised
the caller extension), and the key stays `unresolved:<pid>` — correct there, because
one process is one session. It is ALSO what a pre-nonce gatewayd produces: `manager.py`
adopts whatever healthy daemon already holds the socket, so a daemon that outlived a
package upgrade keeps serving and injects nothing, and the backend cannot tell that
apart from the 1:1 case (absence of both blocks is ambiguous by construction). The
backend therefore cannot be the layer that judges it; the HANDSHAKE is, because the
daemon actually serving the frames says whether it mints a nonce. `gatewayd` advertises
`tenant_nonce` in `REGISTERED_CAPABILITIES`, and a stub that asked to POOL this server
against a daemon that does not advertise it runs `fallback_exec` instead
(`stub.must_degrade_nonce_blind`, scoped by `mcp_caller.POOLING_REQUIRES_TENANT_NONCE`).
An exclusive backend is exactly the topology where `unresolved:<pid>` is right, so the
separation is restored rather than approximated — which is what lets
`_MANAGED_SERVERS_CALLER_AWARE` carry `kirocrew-computer` even though the classification
is a config WRITE via `seed.py`. A stub that reconnects gets a fresh nonce and therefore a
fresh namespace: its earlier snapshots become unreachable, which surfaces as "call
`computer_get_state` first" rather than as an action against a stale tree.

**The placeholder is never declared as `X-Session-Key`.** The header is an identity
claim: on the AF_UNIX leg `token_auth._verify_unix_peer` resolves the peer pid's
`session_pid_<pid>` ancestry and denies `403 peer_session_mismatch` when the recovered
key differs from the declared one, which is the same-uid impersonation case that check
exists to close. A placeholder names no session, so it can never equal a recovered key,
and declaring it would make every Computer Use call from a dashboard-launched kiro-cli
fail with a bare `Error: Forbidden` on macOS, where the ancestry file always resolves
(`kirocrew computer apps` is not affected because the CLI never takes that leg). The
shim therefore decides by the key's own prefix (`mcp_computer._declares_identity`):
a strictly-resolved key is declared in the header and kernel-verified as before; an
`unresolved:` key is carried in the body only, and the request has no `X-Session-Key`,
which the gate already treats as "nothing session-scoped is claimed, nothing to
verify". Nothing in `_verify_unix_peer` changes; a real key declared by the wrong
process is still denied. The body placeholder still scopes the `SnapshotIndex`
namespace and the audit line. Pinned by
`test_mcp_computer_sessions.py::TestUnresolvedKeysAreNeverDeclared`.

The prefix is deliberate: this is a namespace separator, not attribution, and an audit
reader must not mistake a pid — or a nonce — for a resolved identity. And it is a
namespacing fix
specifically **because** the alternative — refusing an empty key — is the line that
made the feature unusable on macOS; the security posture is unchanged, only the cache
key is.

### Why a separate MCP server rather than folding into `kirocrew-core`

`config/defaults.json` blanket-allowlists `@kirocrew-core` in `allowedTools`.
Riding inside it would inherit that blanket auto-approve for `computer_click`. A
separate slash-free server key also lets a fleet deny `@kirocrew-computer` with
one `mcp`-scope pattern. `@kirocrew-computer` is added to `tools` but
deliberately **not** to `allowedTools`, and the managed server spec carries **no
`autoApprove` key** — an autoApproved MCP tool is approved locally by kiro-cli,
emits no permission request, and never reaches `hooks.on_tool_call`.

### The backend seam and the shipped fake

`ComputerUseBackend` (`backend.py`) is a plain `abc.ABC` with a runtime-swappable
factory (`register_computer_use_backend` / `get_shared_backend` /
`reset_shared_backend`) — the shape `embeddings.register_embedding_backend`
already uses. It is deliberately **not** a `PlatformContext` extension point:
CPP is the *edition* seam (standalone vs companion) and its `CONTRACT_VERSION` is
pinned at 1, while computer use varies by *operating system*; a registry also
stays swappable inside a single pytest process. CPP still owns
`redact_via_context` (so a loaded companion's extra credential patterns apply to
computer-use output); the ABC owns **who acts**.

Contract every implementation honours: never raise (every failure becomes
`DriverResult(ok=False, text=…)`; the native drivers wrap every verb in
`backend.run_guarded`, one guard they share, so a refusal reads the same on every
platform), **never move the pointer unless the request
says to** (only a `ClickRequest`/`DragRequest` whose `moves_pointer` is True, which
the chokepoint only builds after both permits cleared — a driver must never
upgrade a method on its own), **report a focus take or a pointer move and never
phrase either** (`DriverResult.took_focus`, `DriverResult.moved_pointer`; see
[Pointer and focus after an action](#pointer-and-focus-after-an-action-every-driver)),
set `ElementRec.secure` from BOTH role and subrole,
stamp `Snapshot.captured_at` from `time.monotonic()`, be thread-safe, and look an
index up at the budget it was numbered at: every verb that takes an `ElementRec`
also takes the keyword `budget`, the `SnapshotRequest` the cached snapshot was
walked at (`None` when the caller has none, and the driver picks its own; see
[Index lifecycle](#index-lifecycle-and-its-honest-limit)). `UnsupportedBackend` is a concrete shared base whose every method
returns the same typed refusal, so a new unsupported platform is ~10 lines and
cannot accidentally implement half a driver (the fallback `select_default_backend` returns for an unknown OS or a driver that failed to import).
`session_refusal()` is the desktop-session check, a read: a concrete method whose
default answers `None`, that never starts or changes anything, so a caller that only
observes, such as the live view, asks it. `session_refusal_for_call()` is the same
check for the tool call about to run, and the only one the chokepoint asks, of every
backend for every tool but `computer_end_turn`, after the keystone enable and before
the app is resolved; its default is `session_refusal()`. Neither raises, and any other
answer than `None` is the whole refusal, returned as final model prose, so a session
with no desktop is refused by the backend that knows it rather than by a platform test
elsewhere. The native Windows driver answers it (see
[The Windows driver](#the-windows-driver)), and so does the native macOS driver (see
[The macOS desktop session](#the-macos-desktop-session)). The native Linux driver
answers it only while the keystone asks for the private desktop, and only its answer
for a call starts that desktop
([What the drivers ask of it](#what-the-drivers-ask-of-it)). Otherwise the native
Linux driver refuses a session it cannot drive inside each of its own calls, before it
lists a window (see
[The native Linux driver](#the-native-linux-driver)). The chokepoint asks
`service.session_refusal_for_call(state)`; under the native Linux driver, on a gateway
with no desktop session it can use, it answers the private desktop's offer before the
backend, as `service.session_refusal(state)` does. The live view asks
`service.live_block`.

**The seam carries data only.** Every argument and every result of a
`ComputerUseBackend` member is a scalar, a tuple, a frozenset, or a frozen
dataclass whose fields are data too, from `types.py` or from the package module
`backend.py` imports it from: `point_target` returns `point_click.PointHit`,
imported under `TYPE_CHECKING` so that loading the seam does not load
`point_click`. A driver never hands the gateway anything
that runs, the gateway hands a driver nothing it calls, and moving the drivers into
a child process later can carry each call as data. The one exception is
`launch_app`'s `permit` and `refuse_launched`: the caller's policy, which the driver
applies to the resolved identity before the spawn and to the window once it appears
(see [The policy is checked TWICE](#the-policy-is-checked-twice-and-the-second-one-is-the-real-gate)).
Both take and return data. A shipped driver's method keeps the ABC's parameters,
so no driver takes a parameter the others do not. No driver sets process-wide
state either: no `computer_use` module writes `os.environ` (a child gets an
environment of its own), and none calls a process-wide DPI setter
(`SetProcessDPIAware`, `SetProcessDpiAwareness`, `SetProcessDpiAwarenessContext`),
because DPI awareness is thread-scoped (`windows_ffi.dpi_awareness_scope`) and the
process-wide setter cannot be undone. Pinned by `test_computer_use_seam_data_only.py`,
whose scans also run against planted source so a scan that matched nothing fails.

`kiro_crew/testing/fake_computer_use.py` ships a `FakeComputerUseBackend` in the
runtime wheel (alongside `fake_acp_backend.py`), so a downstream suite can drive
the whole stack with no framework, no window, no application and no permission
grant. Its fixtures exist to make the security branches *reachable*: a node with
`role="AXTextField"` + `subrole="AXSecureTextField"` and a populated value, a
node whose title carries a credential-shaped literal and an exfil-shaped URL, a
blocked (terminal) app in the catalog, and a real decodable 1x1 JPEG. The suite
registers it process-wide; combined with the structural guarantee that no module
in the package calls `CDLL` at import scope, CI can never touch the native path.

Importing `kiro_crew.computer_use` is side-effect free: no framework load, no
file read, no platform branch until `get_shared_backend()` is called.
`select_default_backend()` is the ONLY platform branch in the package and it asks
`platform_compat.IS_MACOS` / `IS_WINDOWS` / `IS_LINUX`, never `sys.platform` —
which is also what lets a Linux runner exercise the Windows degradation path by
flipping one flag. A Linux-only part (the private desktop and the doctor's report on
it) asks the selector's own answer, `backend.platform_id_for_current_os()`, and reads
no flag itself. A POSIX call asks for the call itself (`getattr(select, "poll", None)`);
the sealed memfd's guard is the one `sys.platform` read, because mypy types the
Linux-only calls after it by that read.

---

## The 11-tool contract

Server `kirocrew-computer` (slash-free: kiro-cli splits an agent `@server`
reference on `/`). All tools prefixed `computer_` so the GUI plane is
namespace-distinct from every other server's tools.

| Tool | Required | Optional | Class |
|---|---|---|---|
| `computer_list_apps` | — | — | observe |
| `computer_launch_app` | `app` (≤128) | — | mutate |
| `computer_get_state` | `app` | `text_limit` (1..20000, d=500), `max_tree_nodes` (1..5000, d=1200), `max_tree_depth` (1..128, d=64), `screenshot` (bool, d from config) | observe |
| `computer_click` | `app` + **exactly one of** (`element_index` \| `x`+`y`) | `click_count` (1..3, d=1), `mouse_button` (`left`\|`right`\|`middle`, d=left), `click_method` (`auto`\|`accessibility`\|`app_post`\|`sky_click`\|`global`, d=auto) | mutate, pointer |
| `computer_drag` | `app`, `from_x`, `from_y`, `to_x`, `to_y` | `mouse_button`, `click_method`, `steps` (1..512, d=1), `path` (`straight`\|`curved`, d=straight) | mutate, pointer |
| `computer_type_text` | `app`, `text` (≤10000), `element_index` | — | mutate, keyboard, text_entry |
| `computer_press_key` | `app`, `key` (≤64), `element_index` | — | mutate, keyboard |
| `computer_set_value` | `app`, `element_index`, `value` (≤10000) | — | mutate, text_entry |
| `computer_scroll` | `app`, `element_index`, `direction` (`up`\|`down`\|`left`\|`right`) | `pages` (0.1..20, d=1.0) | mutate, pointer |
| `computer_perform_action` | `app`, `element_index`, `action` (≤64) | — | mutate, pointer |
| `computer_end_turn` | — | — | control |

`computer_click`'s "exactly one of" is a CROSS-FIELD rule, so it is **not** in the
schema (`validate_tool_args` checks fields independently and has no vocabulary for
it) — it is enforced at the dispatch chokepoint by `policy.check_click_target`,
which the in-process entry point also traverses. Both failure modes are refused
rather than resolved by precedence: silently preferring the index would make a
model that meant the coordinates act somewhere else entirely, in a live
application, with no signal that it happened.

**`element_index` is REQUIRED on both keyboard tools, and that is a security control
rather than an ergonomic choice.** There is no "type into whatever is focused" form:
an unnamed target has no role or subrole, so `policy.check_input_target`'s always-on
secure-field refusal has nothing to inspect, and an indexless keystroke would type
into a focused password box. `computer_press_key` is included for a second reason —
`press_key("tab")` can *move* focus onto a password field, and the following keystroke
would land there. `computer_click` is the only element-scoped tool that accepts an
alternative, and only because coordinates are a target it can check
(`policy.check_click_target`'s one-of). **Three layers have to agree, and all three
now do:** `MCP_COMPUTER_SCHEMAS` (the enforcement point), the advertised
`inputSchema` in `mcp_computer._list_tools`, and `_ELEMENT_REQUIRED_TOOLS` at the
chokepoint. The validator gave both keyboard tools the OPTIONAL field spec — the one
that exists for `computer_click`, which legitimately takes coordinates instead — so
an indexless call passed validation and was refused one step later, and the comments
on both sides then described the *other* layer's behaviour (the chokepoint's called
itself "unreachable through the MCP path"). Enforcement held throughout, because that
`ValidationError` is converted to a refusal by `dispatch_tool`, but the chokepoint
check is kept as the last line of defence rather than deleted as redundant.
`SKILL.md`'s tool table states the same thing, since an optional-looking argument
there would have the model discover the refusal by hitting it.

Every tool has a `MCP_COMPUTER_SCHEMAS` entry in `validation_parts/computer_use_schemas.py`. That is
mandatory, not tidiness: an unregistered tool's arguments pass RAW through
`_validate_args`, and a `ValidationError` raised inside a handler escapes the
stdio loop and kills the server.

**A call that left out a required argument is told how to resend it.** The validator
words that case `<field>: required`, and a model that reads only that may send the
same call again. Both exits that refuse it, `mcp_computer._validate_args` on the shim
and `dispatch_tool`'s `ValidationError` exit on the gateway, put the message through
`types.with_resend_note`, which adds one sentence when it starts with
`VALIDATION_REQUIRED`: `Send computer_type_text again with element_index, as its input
schema describes it.` It names the tool and the schema's own field, never a value the
caller sent, and every other validation refusal (a wrong type, a value out of range, an
unknown field) is unchanged. `test_mcp_computer.py::TestAMissingArgumentSaysHowToResend`
pins both exits and the refusals it leaves alone.

**A call that sent several unknown fields is told all of them in one refusal.** The
shared validator (`validation_parts/field_engine.validate_tool_args`, which every
`ToolSchema` server uses) names them all, since naming only the first would have a call
with three sent three times to learn the rest. The first unknown field is still the refusal's field and
leads its message, and `_accepted_fields_hint` lists the others before the accepted
fields: `button: unknown field for tool 'computer_click'; also unknown: times, mode;
accepted fields: app, element_index, ...`. Each list is cut at a name to
`_ACCEPTED_FIELDS_MAX_CHARS` (400) and ends with how many names it left out, and a call
with one unknown field reads as before. Tools checked against a JSON `inputSchema`
(`json_schema_args`, the app servers' path) still name the first unknown field only.
`test_mcp_computer.py::TestEveryUnknownFieldIsNamedInOneRefusal` pins both computer-use
exits and one `kirocrew-core` tool.

**A bool or a number sent as text is read on the MCP entry.** Some runtimes send every
argument as text, and refusing `screenshot: "false"` or `pages: "2"` as `expected bool,
got str` costs a resend. `mcp_computer._validate_args` runs
`coerce_mcp_tool_args(..., scalar_strings=True)` before validating: a field that takes no
string is read from the exact text its value prints as (`"true"` and `"false"` for a
bool, `"2"` for an int, `"2"` or `"2.5"` for an `(int, float)` field). Any other text
(`"False"`, `"02"`, `" 2"`, `"1_0"`, `"1e0"`, `"nan"`) and a number past `2**53` stay text
and are refused by the type check, a field that takes a string is never read, and a bool
is still refused where an int is expected. The shim forwards the decoded values, so the
gateway sees real types. The same call also gets the int-on-string-field repair the
gateway already applied. `dispatch_tool`'s own entry, which `kirocrew computer call`
reaches with values it has already JSON-decoded, keeps the strict types, as do the other
servers and the dashboard routes. `test_mcp_computer.py::TestAScalarSentAsTextIsReadOnTheMcpEntry`
pins the decoded and the refused spellings, the forwarded values and both strict entries.

**The advertised list is pinned three ways, so a later edit to it is a choice made in
review rather than a drift.**

- `test/fixtures/computer_use_tools_list.json` holds the eleven tools as `tools/list`
  advertises them on macOS, Linux and Windows. `test_computer_use_advertised_tools.py`
  compares the shape strictly: every key of every tool except the descriptions, in
  order, and the same on every platform. A change there is a change to this contract,
  and the same diff updates the fixture. The wording is pinned per group of platforms
  that share it (today macOS with Linux, and Windows, which names image names). A diff
  that changes a description replaces its entry and says why in one line, the way the
  size pins below do.
- The same module holds each advertised argument to its
  `MCP_COMPUTER_SCHEMAS` field: the same JSON type, the same enum (each value inside the
  field's length bound), the same minimum, maximum and `maxLength`, and every served
  field advertised. `app`'s length bound is the one the schema leaves out, named in the
  test with its reason. An advertised keyword the test does not compare fails it, so a
  new keyword is checked before it ships.
- `test_mcp_tool_schema_max_length.py` holds every server's schemas inside the subset
  every provider accepts, and these with no exception: a plain object at the top, one
  `type` name per schema, no keyword outside the set the servers use, and a description
  on every argument.

`computer_list_apps` and `computer_get_state` are the observation tools, which run with
no approval card on their host-stamped identity ([security](security.md));
`computer_end_turn` is control-plane (it drops Kiro Crew's *own* cached snapshots
and touches no other application, so it is neither observe nor mutate). The
class labels above are the code-owned `governance._CU_ACTION_CLASSES` table —
see [governance.md](governance.md).

All three spool writers (`service._persist_image`, `capture_macos.persist_jpeg`
and `capture_windows.persist_jpeg`) name their files with `tempfile.mkstemp`, not
a millisecond timestamp. `_shot_lock`
serializes writers within one service instance but cannot serialize a second
PROCESS — the gateway, the CLI and the permission-probe child all spool into the
same `tempfile.gettempdir()` directory — so a timestamp-only name let two captures
in the same millisecond resolve to one path, the second truncating the first and
leaving its caller holding a screenshot of an application it never asked about
(a cross-capture pixel leak, reviewer finding). `mkstemp` also creates the file
`0o600` from the outset, so there is no window in which it exists world-readable
before `restrict_to_owner` runs. The timestamp stays in the *prefix* because the
ring trim orders by name. If descriptor adoption or the write fails, each writer
removes its invocation-owned partial frame before degrading; it never sweeps a
neighbouring capture owned by another call or process.

**`computer_list_apps` omits only what the target policy refuses and what it cannot
name.** `policy.check_app` drops Kiro Crew, any window titled Kiro Crew (or titled
like the dashboard tab of a renamed bot), and the apps
the operator's `extra_denied_apps` and `allowed_apps` exclude. There is no per-app
governance axis, so `gate.app_is_disclosable` is a shape check: an app with neither a
bundle id nor a display name is dropped because there is nothing to show. Terminals
and password managers appear in the list like everything else. Every listing ends
with `UNLISTED_APPS_NOTE`, so neither a short list nor an empty one reads as every
app that is open; the note names no hidden app and counts none.

### Result shape: text only, by construction

Exactly what `validation.build_tool_response` emits:

```json
{"content": [{"type": "text", "text": "…"}]}
```

Text only, at most `render.REPLY_LIMIT` long. **There is no `isError` field and no
image block** — `build_tool_response` adds an image block only to an answer that
is a `validation.TextWithImage`, and no computer-use handler returns one (the one
producer is the browser `screenshot` op with `inline: true`), so "tree-first,
relay the screenshot as a path" holds for every computer-use result. An error is the literal string
`"Error: …"`; `mcp_shared.call_tool_with_logging` classifies that prefix as SEL
`outcome="failed"`, so the prefix is load-bearing.

Rendered body:

```
App=com.apple.finder (pid 1041)
Window: "Documents", App: Finder.

0 window "Documents"
  1 splitgroup
    2 scrollarea
      3 button "Back" [AXPress]
      7 textfield <secure>
[tree truncated at 1200 nodes: the max_tree_nodes budget is full. computer_get_state with a larger max_tree_nodes, up to 5000, shows more]

Screenshot: /var/folders/…/kirocrew-computer-shots/shot-1769472013411.jpeg
  (1280x604 jpeg, 24.2 KB, 0.667x the window's 1920x906) Open it only if the tree is not enough. Take coordinates from an element's frame; on a canvas, map or chart: screen_x = 220 + image_x / 0.667, screen_y = 118 + image_y / 0.667.
```

Every mutating tool returns the REFRESHED tree at the configured budgets, so the
model always acts against indices it has just been shown. Its response is
`"<detail>\n\nRefreshed state:\n<tree>"`, where `<detail>` ends with the one
[Effect line](#the-effect-line) on every ok mutation, and **the two halves are redacted
separately — deliberately, and neither is optional.**
When the refresh walk itself fails, `<tree>` is `REFRESH_UNAVAILABLE` with the reason
instead, and the call is not reported as failed; see
[Pointer and focus after an action](#pointer-and-focus-after-an-action-every-driver).
When the action closed the window it acted on, `<tree>` is `WINDOW_CLOSED` and no
refresh walk runs, and a window the action opened is named after `<detail>`; see
[An action that opens or closes a window](#an-action-that-opens-or-closes-a-window).
With `computer_use.refresh_diff` on and a backend that declares `diffs_refresh` (the
macOS and Windows drivers), a whole refreshed `<tree>`, after an action or a launch,
starts with `refresh_diff.REPLACED` ("This tree replaces every earlier one of this
window: act only on its indices."), and an action's can be the rows that changed
instead. With the key off, and on every other backend, `<tree>` is the whole tree with
no line ahead of it; see
[A refresh that lists only the changed rows](#a-refresh-that-lists-only-the-changed-rows).

The tree half is redacted inside `render_tree`; the header was concatenated *after*
that pass, and `detail` is not our prose — every driver confirmation interpolates
app-supplied text (`_click_text` embeds `app.name`, the process name macOS reports,
which is attacker-controlled). A process named `Notes key=ghp_…` therefore put a raw
credential directly in front of a fully redacted tree. Fixed by redacting `detail` at
the interpolation.

Redacting the *joined* string instead would put the image note through the redactor,
and `render_tree` appends that note after its own redaction on purpose: it is
machine-generated, and the model must receive the spool path byte-exact to open it or
hand it to the user; see `render._render_image_note`. Hence: header redacted on its own, already-redacted body
passed through untouched. Both halves of
that rule are pinned by tests, the second one structurally — a mutating tool's refresh
walk is `want_image=False`, so no behavioural test in that file would notice a
"just redact the whole response" simplification breaking the read path.

#### The Effect line

Every ok result of a mutating verb (click, drag, type_text, press_key, set_value,
scroll, perform_action) carries exactly one `Effect:` line, on every backend.
`service._act` puts it last in `<detail>`, after the driver's line and its pointer and
focus notes, so it sits right before `Refreshed state:`, or before the window lines
`with_named` adds after `<detail>` (see
[An action that opens or closes a window](#an-action-that-opens-or-closes-a-window)).
A note added after the driver returns, the one that says the target came to the front,
joins those notes ahead of it (`ActionDetail` keeps the two parts apart; see
[When the target comes to the front](#when-the-target-comes-to-the-front)). A launch carries none, and
neither does a refusal: an `Error:` result never has one. When the refresh walk fails,
the line still precedes `REFRESH_UNAVAILABLE`.

Its words have one owner, `computer_use/effect.py`. A driver never writes one: it puts
a `types.EffectFact` on `DriverResult.effect` (three scalar codes: what it read back,
whether it read through the element it wrote, and on which surface), or leaves `None`
when it read nothing back. `test_computer_use_effect.py` scans every computer-use
module and the shipped fake for an Effect phrase outside `effect.py`, so the seam stays
data only and the line cannot be written twice.

| Line | When |
|---|---|
| `Effect: confirmed (read back from the element).` | a readback through the element the driver wrote, on a native surface, shows the written state |
| `Effect: no change seen (the element reads back as before).` | the same kind of readback shows the state from before the action; advisory, never `Error:` |
| `Effect: could not confirm (<reason>); <next>.` | everything else, with one reason from the closed set below |

| Reason | When | `<next>` |
|---|---|---|
| `no readback for this action` | no fact, or a read through another handle | check the refreshed state below |
| `web content echoes writes` | the element sits under an `AXWebArea`, or on Linux is or sits under an AT-SPI `document web`: a web field's accessibility value echoes a write whether or not the page's script took it | the page can show a value it did not take, so look for its response in a screenshot |
| `the document edit is not registered` | the element's window holds an `AXDocument`: the readback shows whether the value changed, but an accessibility write leaves the edit outside the app's undo and save, and a toolbar box can drop it | the refreshed state below can show a value the app does not take or save, so type it with computer_type_text instead; select the old text first if yours replaces it. A font or size box changes only text you selected first |
| `the value cannot be read back` | a read failed, ran past its budget, or answered neither the old state nor the written one | check the refreshed state below |
| `the app did not answer in time; the action may have landed` | `timed_out`: the action itself got no answer before its timeout, so nothing was read back and the app may still have done it. On Windows, where the system's client supports it, a pattern call or `SetValue` that returns `UIA_E_TIMEOUT` (see [A call into a window that does not answer](#a-call-into-a-window-that-does-not-answer)); on macOS a click-ladder action the timeout classifier calls timed out (see "A macOS click that times out" below) | check the refreshed state below before you repeat it |

**A producer may only lower certainty, never raise it.** `effect.resolve` reads the
weakest part of a fact first (no fact, an action that timed out, a web surface, another
handle, an inconclusive read, a document window, a surface it does not know), so no
field can lift what another took away, and `confirmed` needs a readback bound to the
written handle on a native surface. The test pins the whole table over every code,
unknown ones included, and that weakening any one field never raises the value.

**A proven no-op is a refusal, not an Effect.** When a readback through the written
handle still shows the old value after the rereads, on a native or a document surface,
`effect.write_not_applied` is true and the driver returns `effect.ERR_WRITE_NOT_APPLIED`
with `ok=False`, so SEL records the call failed. It names the element and never the
value, and its next route is the app's own input: click the field with
`computer_click`, then enter the text with `computer_type_text`. A web area's old value
proves nothing either way, so it stays could not confirm.

**The macOS `set_value` readback** is `set_value_macos.write`, called inside
`macos_driver`'s `_addressed` scope so the element is live for every read:

1. The surface, from the element up its `AXParent` chain to the first `AXWindow`, at
   most `SURFACE_HOPS` parents, each one released. An `AXWebArea` on the way is web,
   and no value is read at all. A window whose `AXDocument` holds a non-empty value is
   a document. A window without one, an untitled document included, is native. An
   unreadable role, a missing parent or the bound leaves the fact inconclusive.
2. The value before the write, through the same element.
3. The write, which is never skipped.
4. The value after it, through `effect.reread`: up to `REREAD_COUNT` (3) more reads
   `REREAD_INTERVAL_SECS` (100 ms) apart, for an app that applies a write a moment
   after it answers, stopping at the written value or the first unreadable answer.

Every read stops at the first unreadable answer and at `READBACK_BUDGET_SECS` (1 s)
on the module's monotonic clock, and either stop leaves the fact inconclusive: a hung
app answers each read only after the messaging timeout, so one slow answer ends
the readback instead of starting a chain of them. No value is logged or carried; the
fact holds codes, not text. `test_computer_use_set_value_macos.py` drives all of it
through the fake frameworks on every host.

**The macOS row selection** is `ax_select_macos`. A single left click by element on
an `AXRow` or `AXCell` that offers no `AXPress` selects it, as a pointer click does,
instead of running the press ladder: the ladder's `AXOpen` opens a Finder row, which
launches the file. `routes` decides from the record alone (button, `count` 1, role,
actions), so no other click pays for a read. Inside `_addressed`, `select` reads
whether `AXSelected` is settable (`macos_ffi.ax_settable_opt`, which tells an
unsupported attribute from a failed read) and then asks `set_value_macos.surface_of`.
A row that accessibility says cannot be selected, or one on a web page, goes back to
the ladder with nothing sent; a settable state or a surface that cannot be read
refuses with `ERR_SELECT_UNREAD` and nothing sent, since the click may be a selection
and opening the item is not one. A row whose live `AXEnabled` is false is refused
through the driver's own `_reports_disabled` and `disabled_target`, as a press is,
before anything is written. It then reads `AXSelected`, writes it true through
`macos_ffi.ax_set_true_bounded` (the row's own messaging timeout, timed by the one
classifier), and rereads it through `effect.reread`, every read under
`READBACK_BUDGET_SECS`. A pointer click makes the row the whole selection, and a
write of `AXSelected` may add it to the selection instead, so the nearest table,
outline, list or browser at most `CONTAINER_HOPS` (2) parents up is read too, in
`AXSelectedRows` (`AXSelectedCells` for a cell). Selected after the write reports
`matched` only when that list holds the row alone; another element in it adds that
other items in its list are selected too to the text `selected element N` and makes
the fact `inconclusive`, and so does a container or a list that cannot be read. A
row that was already selected reports `unchanged` only when its container listed it
alone before the write as well: with other items selected, the write can narrow the
selection to the row (an `NSOutlineView` does, measured on macOS 26), so the list
read after the write decides, as it does for a row that was not selected. A write
error refuses with `ERR_SELECT_REFUSED` (nothing else was sent; it
read nothing back, so it does not say what the row holds) and a write that still
reads unselected with `ERR_SELECT_NOT_APPLIED` (nothing changed); neither sends
anything in its place, because opening the item would be a different action from the
click, and all three refusals name `click_count` 2 and `computer_perform_action` as
the routes that open it or run its own action. A write with no answer is the
`timed_out` fact, and an unreadable state before or after is `inconclusive`, both ok.
A double click, a right click, a row that offers `AXPress` and any other role keep
the ladder. `test_computer_use_macos_row_select.py` drives every branch through the
fake frameworks on every host.

**The macOS `scroll` readback** is the scroll bar's own position on the page-area
route, the one scroll route that reads anything (the scroll table under "The ctypes
layer" lists every route). The page area is part of the bar and a press moves the
bar, so the read goes through the handle the press acted on, and an AppKit scroll
bar's position is its own state. A position that moved toward the requested end
reports `matched` (`confirmed`), a bar already at the requested end reports
`unchanged` with nothing pressed (`no change seen`, an ok result), and a bar that
reports no position, before the press or after it, reports `inconclusive`; so does a
bar that moved the other way, after which no further page is pressed and the text
gives both positions. The bar is also read once before the accessibility scroll action
is tried, since a refused action can still move the view: a real `AXScrollArea`
answered `AXScrollDownByPage` with -25205 and reset itself to the top, so a press
that took it back to where it was read as a move. When the bar reads something other
than that first position before the first press, the fact is `inconclusive` whatever the
presses do, the text gives all three positions, and a bar the refusal left at the
requested end is not reported as already there. The accessibility scroll action and
the wheel event read nothing back, so they report no fact. The scroll's own text says
what was sent and where the bar went, never whether that is confirmed, so no result
states the same claim twice. `test_computer_use_macos_scroll_effect.py` pins each
route's fact and that no route's text repeats an Effect word.

**The Windows `scroll` readback** is the scroller's `ScrollPercent` on the scrolled
axis, read once after the pages through the element they were sent to
(`scroll_windows`), and a scroll position is that scroller's own state. A position
that moved toward the requested end reports `matched` (`confirmed`); one that stayed
reports `unchanged` (`no change seen`, an ok result), and the text says when that is
the requested end
(`sent 1 page(s) down to element 2, which is at the bottom (vertical position 100%)`)
or gives the position before and after when it is not; one that moved the other way
or cannot be read reports `inconclusive`, and the text gives both positions when
there are two. A page or a later read that times out reports `timed_out`
instead (see [A call into a window that does not answer](#a-call-into-a-window-that-does-not-answer)).
The text gives what was sent and the positions, never the verdict.
`test_computer_use_windows_scroll.py` pins each reading's fact and that no text
repeats an Effect word.

**The Linux readbacks** run over AT-SPI through the element the action addressed, on
the surface its walk recorded (`WalkRefs.surfaces`, from `snapshot_linux.build_snapshot`:
web when the node or an ancestor is a `document web`, native otherwise). A text
`set_value` that reads back exactly the text written reports `matched`; one that reads
back anything else already refuses. A numeric `set_value` reads `CurrentValue` back:
the number written reports `matched`, and any other number (an app that clamped or
rounded it) `inconclusive`, while the text still gives the number read. Typing through
`EditableText` reports `matched` when the field's character count grew by exactly the
typed text; a short or miscounted insert already refuses. A scroll-bar `scroll` reports
`matched` when the bar's value moved toward the requested end and `inconclusive` when it
moved the other way (`atspi_actions.ScrollResult.readback`), on a web surface when a
`document web` lies on the path from the element down to the bar it wrote
(`ScrollResult.web`). A named scroll action, a press, a posted or `global` click or
drag, XTest typing and a key press read nothing back and report no fact, so a posted
event's line is `could not confirm (no readback for this action)` and its note
(`POSTED_NOTE`) says only that the pointer did not move and that some apps ignore
posted clicks. `test_computer_use_linux_driver.py` pins each route's fact.

**A macOS click that times out.** Every action of the accessibility click ladder
(the press rungs `AXPress`, `AXConfirm` and `AXOpen`, the primary press sent blind
when nothing is advertised, `AXShowMenu` for a right click, and the enclosing-control
press of [the last rung](#the-click-ladders-last-rung-the-enclosing-control)) goes out
through `macos_ffi.ax_perform_bounded`. It sets `AX_MESSAGING_TIMEOUT_SECS` (2 s) on
the pressed element itself before the action, because the messaging timeout belongs
to the element object it is set on and an element read out of the tree does not carry
the one set on its application element: without it the press waits out the process
default. It then times the action on `macos_ffi_ax`'s monotonic clock and asks the one
classifier, `macos_ffi.ax_timed_out`: a `kAXErrorCannotComplete` (-25204) that came
back after at least `AX_TIMED_OUT_AFTER_SECS` (half the messaging timeout) is the
timeout firing. The code alone cannot tell, since an app that refuses the request, a
destroyed element and an Electron app before its opt-in all answer -25204 at once.

An action the classifier calls timed out was sent and may have landed: a press whose
control opens a modal alert is answered only once the alert closes. So the ladder ends
there with an ok result whose fact is `READBACK_TIMED_OUT`, and the Effect line reads
`could not confirm (the app did not answer in time; the action may have landed)`. No
later rung, no enclosing control and no pointer event is sent, since each would be a
second action to an app that may have taken the first, and SEL records the call
completed. The driver's line says what was sent (`sent AXPress to element N`, or for
the last rung that `AXPress` was sent to the enclosing control), never that it worked.
A -25204 that came back sooner, and every other error however long it took, keep the
click's failure text (`<action> on element N of '<app>' failed (...)`), and a fast
-25204 on an enclosing control lets the climb go on to the next ancestor. The keyboard
verbs' `AXFocused` write is not classified: one that times out still refuses the
keystrokes, so nothing is typed while it is unknown where focus went.
`computer_perform_action` sends its one action through plain `ax_perform`, so a
timeout there is still its failure. `test_computer_use_macos_press_timeout.py` drives
every rung through the fake frameworks on a manual clock installed through
`macos_ffi`.

The shipped fake reads its own model back after `set_value`, so the confirmed line
runs end to end on every host. Every other verb and driver reports no fact yet and
carries the default line.

**The size of a result is pinned.** `test_computer_use_token_budget.py` drives
modeled windows from `test/computer_use_token_fixtures.py` through
`tools.dispatch_tool`: TextEdit, both Calculators, Notepad, both Settings apps, and
two Chromium-like pages, each at 508 nodes and at the 1200-node default budget. One
page advertises AXShowMenu and AXScrollToVisible on every node, which rows leave out,
and has rows near 56 chars; the other has rows near 42. Each window's row pins, in characters, its
`computer_get_state` result, one mutating action's result, and what that refreshed
tree spends on frames, action lists and indent, each measured as how much shorter
the tree renders without it. A change that moves a number fails until the same diff
updates the row and says why in one line. Growth is not refused: the pin is there so
that a claimed saving, or a new cost, is a number CI checks. The lengths are what the
dispatcher returns. The windows are models, not recordings, so the numbers are
estimates; what a real session spends is in its usage records.

**A reply stays under what the engine passes on whole, and the cut keeps the
content.** KAS gives its model a tool result only while the joined text is under
30,000 UTF-16 units. From there on it saves the text to a file and gives the model the
first and last 500 characters, so a mail or notes window read as its title and one
line. `render.REPLY_LIMIT` (29,000, measured by `render.reply_length`: UTF-16 units
after the NFC normalization the transport applies) is the most any computer-use reply
takes, for every engine: none is known to cut sooner, and the transport's own
`MAX_RESPONSE_LEN` is far above it. The renderer does not know which engine asked.
`render.render_tree` renders the rows and, when the whole text is longer than
`TREE_RESPONSE_BUDGET` (`REPLY_LIMIT` less `RESPONSE_RESERVE`, the room the
dispatcher's action line and notes around the tree take), keeps the rows
`tree_cut.wanted` puts first. A walk lists a sidebar before the content beside it, so
the order is not the walk's: the focused record; everything above it, password fields
and selected rows; then what can be seen inside the window and the scroll areas and
lists around it; then the rest; and last the
records that say nothing (no text, trait or listed action). Within each, every list
gives `LIST_TURN` records, or `LIST_LENGTH` of text, before the next records of any list, so one long list cannot
take the room of the open message. A row's cells count as its list's, and a list is
counted among the records of the same step, so a scrolled list starts at its first
visible row. The titles, the selection and each row have a most of their own
(`TITLE_SHARE`, `SELECTION_SHARE`, `ROW_SHARE`), so no single text takes the reply: a
longer one is cut with `…`, and its row keeps its index, role and label. These apply
only to a tree that is over the budget, and when they are enough every row stays.
**Credentials go before anything is cut or placed.** The redactor knows a credential by
all of it and by what stands around it. `render.cleaned` runs once, where a walk comes in
(`service.snapshot`), and reads every text of the window (the app's name, the title, each
row's label and value, the selection) as the app gave it, uncut, in document order and as
one document (`credential_fields.clean_rows`). It takes the credentials out of the texts.
One that runs over several rows leaves its tag in the text of each row it touches, a
private key's first and last line included. The installed credential policy can know
more. When it still finds something, each text goes through it alone, and is shown only
when that is what the policy leaves of it among the others too. So a match over several
texts takes every one it touches.

A part of a credential can be selected alone, so the walk hands over the text the
selection lies in as well (`Snapshot.selected_from`, not kept): the focused element's
value on macOS, on Linux `READ_END` characters on each side. When that text, or the rows,
hold the selection fewer times once they are cleaned, the selection is withheld. Of a text
over twice `credential_fields.END` long only both ends are searched, and a selection in it
is withheld.

The tree, the structured rows and the cache all hold these cleaned texts, each at most
as long as the largest `text_limit` with its `…`. The app's and the window's own titles
stay as they are, since the window is recognised by them; `Snapshot.heading` holds them as
a reply shows them. Only texts change: an index, a role, the actions and a frame come from
the row's own record, never from the text of a reply. A tree that fits and one that does
not have cleaned texts only, and no cut falls inside a tag. The walks therefore hand over
whole texts with their line breaks. The Linux one asks for ranges (`atspi_text`):
`READ_PAST_LIMIT` characters past the limit, and the last `READ_END` of a longer text, for
a key that starts there and goes on in the next node. An unread part shows as `…` in the
text read.

What tells two elements apart is what the app gave, not what is shown:
`render.known_by` holds a key (a hash) of the original title and one of the value, which
`render.fingerprint`, `point_click.matches`, the structured call's checks and a drawing's
comparison use. An element read alone, as a native lookup or a hit test does, has nothing
around it that would tell a credential, so a refusal names it by its role: `was Button
"Save", now another Button`. The tree under a drift refusal shows it.

A rule of an installed policy can match only what a line of the tree writes, such as a
label with its value. `render.cleaned` therefore asks the policy about the whole tree as
it is written, too, and one pass (`_as_a_reply_shows`) owns every text of a snapshot that
can leave: the app, the window title, the selection, and a record's title, value, actions
and role. Of a line that changes as little goes as is enough, and when two lines join no
text is left. A selection or a window title that is part of a withheld text, or holds one,
goes with it. So the structured rows, the cache and a refusal say no more than the reply
does. `TestEveryTextThatLeaves` holds the list of these fields and fails for a new one.

The app list is cleaned the same way. The final pass over the finished text stays. If it
joins two lines after all, a row's index would stand before another row's frame, so
`_redacted_tree` then shows the tree without any of its texts. If no share fits, the reply is `HARD_CUT_NOTE` and no index is offered; what `render_tree`
returns is never over the budget. A note about a missing screenshot does
not call a cut tree complete. A row that does not fit is passed over and the
ones after it are still tried (`tree_cut.pack`); the focused row is always shown. The
rows shown keep the walk's order and their own
indices. A `… N more elements` line stands in each gap that held something, and
`RESPONSE_CUT_NOTE` after the last row says how many of the walked elements are shown,
that scrolling brings other rows into view and that a lower `text_limit` fits more. It
measures again after redaction, which can lengthen a row. It returns a `RenderedTree`,
a `str` whose `shown` names the indices of the rows it shows, and
`tools._render_snapshot` narrows the cached snapshot to those rows
(`SnapshotIndex.keep_shown`, which leaves the entry alone when a later walk has
replaced it), so an index left out is refused as not in the last state instead of
acting on an element the model was never shown. The entry keeps the whole walk as
`Snapshot.walked`, which only tells two elements apart (the ring of the desktop agent's
drawing). `render.render_apps` keeps the leading
apps that fit and counts the rest (`APPS_CUT_NOTE`, which also says that a name shared by
several windows takes the first of them). What a reply writes ahead of a
tree (a launch line, an action's line and its notes, or the refusal over
`Current state:`) is redacted, then cut by `render.fit_ahead` to `AHEAD_LIMIT`
characters by dropping its middle, so a window title or an app name that nothing else
bounds cannot push the reply past the limit; the start still names the call and the
end its next step. A refusal with no tree is cut the same way. Pinned by
`test_computer_use_reply_size.py` (six modeled windows, each reply measured whole) and
`test_computer_use_response_fit.py` (`::TestTheLinesAheadOfATreeFit` and
`::TestFitAhead` for the lines ahead of the tree).

---

## The keystone primary enable

The primary enable lives at **`~/.kiro/crew/computer_use.json`**, NOT in
`config.json`:

```json
{ "enabled": false, "allowed_apps": [], "extra_denied_apps": [] }
```

The same file holds `keep_screen_awake` and `desktop_agent_screenshots`, two owner
switches that only a JSON `true` turns on (see
[Keeping the display on during a run](#keeping-the-display-on-during-a-run) and
[The desktop agent](#the-desktop-agent-macos)).

Why not `config.json` — verified, and with a precedent in this repo:
`is_sensitive_write_path("~/.kiro/crew/config.json")` is `True` (the tool path is
protected) but `is_sensitive_bash_command("echo x > ~/.kiro/crew/config.json")` is
`None` and `is_denied(...)` is `None`. `security.py` states the governing
precedent outright: the denied-command opt-out is deliberately kept OFF
`config.json` **because it is a security ceiling**. A primary enable for full
desktop observation plus input synthesis is the same class of control, so
`computer_use.json` is added to `security._CREW_SECRET_LEAVES`, which gets
read+write protection on both the tool path (`is_sensitive_path`) and the shell
forms (`is_sensitive_bash_command`, including `cat`, `>`, `tee`, and
`tar -C`/`unzip -d` extraction into the trust root).

Mechanics:

- Every read fails soft to `{}` → **DISABLED**. Absent, unreadable, truncated or
  hand-mangled must never mean "enabled". One leading UTF-8 byte-order mark is not
  content (`user_json.loads_user_json`, as for `denied_commands.json`). A file that
  is present but unusable logs one WARNING per file version naming
  `computer_use.json` and the error type, never its contents, and
  `kirocrew computer doctor` lists the same sentence under errors from one read
  (`enable_state.load_state_for_report`).
- `is_enabled()` is strict identity against `True`: a hand-edited
  `"enabled": "false"` (a truthy string) or `"enabled": 1` does not enable
  desktop control.
- The opt-in is ANDed with the on/off governance key `capabilities.computer_use`
  ([rfc-crew-lts-edition](../../request-for-change/rfc-crew-lts-edition.md)
  appendix row "Desktop control"; `enable_state.locked_by_policy`, policy layer
  only, fail-closed). When the policy keeps it off, `is_enabled()` answers `False`,
  the config GET carries `locked_by_policy: true` (plus `locked_by_edition: true`
  when no policy term can turn the key on, `enable_state.locked_by_edition`, so the
  page names the edition instead of a policy), and a PUT with `enabled: true`
  answers 409 `locked_by_policy`. An LTS build is off until a policy turns
  the key on (D3: the baseline row is off). An `oss` build with no policy naming
  the key is unchanged. Nothing finer (apps, actions, approval) is governed.
- The only writer is the dashboard PUT handler, which does not route through the
  agent tool gate.
- `allowed_apps` is an optional narrowing (empty = everything not denied);
  `extra_denied_apps` can only ADD. There is deliberately no mechanism to remove
  a built-in denylist entry.
- `virtual_desktop` turns on the private desktop of a Linux gateway with no desktop
  session (`enable_state.virtual_desktop`, strict identity against `True`, off by
  default). The apps Computer Use opens there run outside the agent's sandbox, so it
  is a security key of the leaf (`loosening_provenance._SECURITY_KEYS`, listed first
  in the Settings review of a hand edit with its own line). Only the private
  desktop's Start and Stop setup actions write it. The PUT refuses the key in any
  value with 400 `virtual_desktop_read_only`, keeps it through its read-modify-write,
  and the review's Apply refuses a hand edit of it with the same reason
  (`keystone_patch`). It adds no governance scope, no capability row and no
  `computer_use.*` scope; `is_enabled()` does not read it. The desktop's files (the
  apps' X cookie copy, the bus sockets, the apps' home and temp directories) live
  under the crew-home leaf `computer-use-desktop`, which is HIDDEN in every sandbox
  mode, fenced from the file tools and made empty at 0700 before the first spawn
  ([security](security.md), "Private desktop").

`config.json`'s `computer_use` section carries **display and limits only** —
`max_tree_nodes`, `max_tree_depth`, `text_limit`, `attach_screenshot`,
`screenshot_max_px`, `screenshot_jpeg_quality`. The absence of an `enabled` field
there is deliberate; see [config.md](config.md).

---

## HTTP surface

Four routes in `dashboard/handlers/computer_use.py` and two in
`dashboard/handlers/computer_use_setup.py`, and the split in their auth models is
the point.

| Route | Auth | Caller |
|---|---|---|
| `GET /api/computer-use/config` | cookie (browser) | Settings panel |
| `PUT /api/computer-use/config` | cookie (browser), owner only; a teammate 403 `owner_only` (`computer_use.write`) | Settings panel |
| `GET /api/computer-use/setup` | cookie (browser), owner only | Settings setup card and dialog |
| `POST /api/computer-use/setup` | cookie (browser), owner only, CSRF | Settings setup dialog |
| `POST /api/computer-use/invoke` | loopback + `X-Internal-Secret` | the stdio shim ONLY |
| `POST /api/computer-use/frame` | loopback + `X-Internal-Secret` | this gateway's own capture thread ONLY |

`invoke` is in `server._STRICT_INTERNAL_API_PATHS`, and non-loopback is denied
outright. A loopback request with no `X-Internal-Secret` falls through to cookie
auth, where a dashboard session must be the owner's or a teammate's
(`require_owner_dashboard_request`; any other session gets 403 `owner_only`) and
an app token stays under its own scope (`token_auth.token_auth_middleware`). It is
the entry point to accessibility reads and input synthesis. It is registered in
`_register_mcp_routes` so the headless `--slack-only` server exposes it too (kiro-cli
spawns the shim on both entrypoints). The config pair is deliberately NOT in that
set: it is browser-called, like the browser-config pair.

**`GET /api/computer-use/config` fails SOFT on a malformed keystone, and that is a
deliberate inversion of the action path.** `load_policy_config` raises
`PolicyStateError` on a present-but-malformed `allowed_apps` because coercing it to
the empty tuple would silently convert an operator's restriction into no restriction —
right for a dispatch, wrong for a read. Letting it escape `_snapshot()` turned the GET
into an HTTP 500, so a hand-edited keystone made *the only UI that can repair the
file* unreachable; the page has to render precisely because the file is broken. The
handler therefore falls back to an empty `PolicyConfig` and publishes `policy_error`,
which the panel renders as a warning naming the file — an empty allow-list otherwise
reads as "no restriction configured", the opposite of what the operator wrote. **The
ceiling is unchanged:** every dispatch still calls `load_policy_config` itself and
still refuses on the same value, so only the *rendering* degrades. A test asserts both
halves (the GET renders; the action path still raises).

`frame` is in the strict set for the same reason and registered in the same block
(a `--slack-only` gateway drives the desktop too; it simply has no owner sockets
to deliver to). Like `invoke`, it re-asserts BOTH the loopback check and
`request["internal_auth"]` inside the handler: the strict listing does not prove
the secret was checked (an absent header falls through to cookie auth, and
`local_only=False` reclassifies every strict path as "mixed"), so without that
assertion a caller holding only a dashboard cookie or an app-scoped token could
inject arbitrary frames into every owner window's live view. See
[the live view](#the-live-view-in-the-chat) below.

**`GET /api/computer-use/config`** returns `{enabled, supported, platform, reason,
max_tree_nodes, max_tree_depth, text_limit, attach_screenshot, screenshot_max_px,
screenshot_jpeg_quality, cursor_motion, cursor_motion_supported, keep_screen_awake,
keep_screen_awake_locked_by_policy, allowed_apps, extra_denied_apps, policy_error, permissions{accessibility,
screen_recording, responsible{kind, name}, responsible_hint}, limits{field: [min, max]}}`.
`responsible_hint` is always the empty string: the responsible app is
`responsible` (see
[Permission probes are ADVISORY](#permission-probes-are-advisory-never-a-gate)).

- `permissions` comes from a short-lived child,
  `<gateway interpreter> [-s] -P -m kiro_crew.computer_use.permission_probe`
  (`asyncio.create_subprocess_exec`, fixed argv, 5s timeout, one
  `test_spawn_audit.BENIGN_SPAWNS` entry), which prints the driver's
  `probe_permissions()` block as one JSON object. It is not
  `kirocrew computer doctor --json`, which asks the same driver: the CLI's start-up
  plus the doctor's agent-spec projection measure 3.5s warm and over 11s on a cold
  file cache on macOS, so on a busy host that probe outlasts the timeout and both
  rows read "Could not check" while both grants are held. The child imports only the driver
  seam (about half a second), and `test_computer_use_permission_probe.py` fails if
  it loads `kiro_crew.cli` or `kiro_crew.agent`. Degrades to `unknown` on timeout,
  non-zero exit or unparseable output, and reports `unsupported` when the current
  platform has no probe; macOS and Windows both probe. A timed-out child is killed —
  on a supported Mac the panel polls every 5s while a grant reads `missing` or
  `unknown`, and a timeout is what reads `unknown`, so leaking one per poll would
  pile up.
- `limits` publishes the server's own ceilings so the panel's number inputs bound
  themselves rather than re-spelling them in TypeScript.

**`PUT /api/computer-use/config`** accepts any subset of `{enabled, keep_screen_awake,
allowed_apps, extra_denied_apps}` (→ keystone) and the seven display/budget fields (the five
`_INT_LIMITS` knobs plus `attach_screenshot` and `cursor_motion` → `config.json`), and
returns the refreshed GET payload. Everything is validated before anything is
written. A body naming `virtual_desktop` is refused whole (400
`virtual_desktop_read_only`); a save of other keys keeps it.

**It is dashboard-browser-only and owner-only, asserted in the handler** —
`request["app"]` must be empty, else `403` before the body is read, and then
`require_owner_dashboard_request(request, "computer_use.config_save")` refuses a
dashboard user who is not the owner with 403 `owner_only`. That gate is the write boundary the
keystone design rests on: `request["user"]` is truthy for an App-Kit token too, so
the cookie check cannot separate them, and an app whose manifest declares
`permissions.api: ["/api/computer-use"]` satisfies `app_token_path_allowed` (a bare
prefix matches on the path boundary). Since `enable_state.save_state` deliberately
bypasses `is_sensitive_path` — that is what lets the operator's own panel write a
file the agent cannot — an agent able to author an app manifest could otherwise read
its own `.app_secret`, mint a token, and flip `enabled: true` on its own desktop
automation. Same guard as `handlers/kiro_prerequisite.py` and `messaging_api/agent_push.py`'s
notification push; the two machine routes are covered instead by their
`request["internal_auth"]` assertion, which an app token can never satisfy.

**There is no scope-ceiling `409` and no `read_only` field**, because no
`computer_use*` row exists in `SCOPE_CATALOG`. Do not document either without
implementing it.

On `PUT`, a corrupt keystone or `config.json` is `500` and is left byte-identical
rather than clobbered (`StateCorruptError`, the `ConfigCorruptError` precedent). A limit
the PUT names that `config.local.json` also sets (a `live` sub-key counted on its own)
is `409 config_overlay_owned` and nothing is written, the keystone half of the same body
included, since the overlay merges over `config.json`. Every mutation
SEL-audits the decision (`enabled=…`, changed field names) — never the app patterns
themselves, and the app-token refusal is audited too.

**`POST /api/computer-use/invoke`** takes `{tool, args, session_key, agent, app}`
and returns `{"text": …}` with a 200 for BOTH success and refusal, because a
computer-use refusal is a tool result (`"Error: …"`, which the SEL layer classifies
as failed) rather than a transport failure the model cannot reason about. Only a
malformed request gets a 4xx. The shim uses a strictly resolved key when available,
in the body and in the `X-Session-Key` header; otherwise it sends an
`unresolved:<pid>[#<nonce>]` namespace in the body and no header. A request carries
ONE caller identity: the handler refuses with 403 `session_key_mismatch`, audited,
a body `session_key` that differs from the header and a body key other than an
`unresolved:` placeholder with no header, before anything is dispatched. The call
then runs under the header's key, else the body's. The key is **attested** when the
header carried it and the Unix-socket peer check verified it
(`request["peer_verified"] is True`); TCP loopback has no peer check, and the signed
session token alone does not count. Attestation decides the desktop agent's
treatment only (`desktop_agent.desktop_caller`, see "Which calls are the desktop
agent's"). Unresolved calls proceed because unattended surfaces are supported; for
everything outside the desktop agent the key scopes the audit and `SnapshotIndex`,
not authorization. The handler never infers an identity. The dispatch runs in a
worker thread (accessibility calls block for tens of milliseconds).

---

## What is enforced, and what is not

One operator opt-in, then the agent drives the desktop the way the operator would.
That is a deliberate product decision and it replaced a much larger governance
model — eight `SCOPE_CATALOG` rows, an unattended-surface refusal, an
interactive-approval floor, a per-app disclosure filter and a five-category app
denylist. Those are **gone**; this section is the honest replacement.

### The dispatch chokepoint, in order

`tools.py::_dispatch` is still the single funnel every tool passes through, and the
order still matters:

1. **Schema validation** — `validation.MCP_COMPUTER_SCHEMAS`.
2. **The keystone primary enable** — `enable_state.is_enabled()`; the same read also
   supplies the operator's target lists. Then `service.session_refusal_for_call(state)`,
   for every tool but `computer_end_turn`, from that same read: the private
   desktop's offer under the native Linux driver on a gateway with no desktop session
   it can use, else the backend's `session_refusal_for_call()`, so a session the native Windows driver
   finds no desktop in,
   or a macOS process the window server gives no session, refuses before a window
   is listed, and the native Linux driver starts the private desktop when the key
   asks for it. Otherwise the Linux drivers refuse a session they cannot drive
   inside their own calls (see
   [the backend seam](#the-backend-seam-and-the-shipped-fake)).
   For a desktop agent session, a mutating tool is then refused while its run is
   stopped or paused (`_dispatch`'s step 1c, see
   [The desktop agent](#the-desktop-agent-macos)).
3. **OS identity, cached-element lookup, and pointer-request shaping** — window-list
   resolution first, then an in-memory element lookup and concrete click method.
   For a desktop agent session, a pointer-moving request is then refused while the
   person uses the mouse or keyboard (`_dispatch`'s step 3e), and after the target policy a
   real-pointer click on an app behind is refused until `sky_click` was tried (step 5b).
4. **Audit-only gates** — `gate.require_computer_use` for every call and
   `gate.require_pointer_move` only for a named real-pointer gesture.
5. **The target policy** — `policy.check_app`, including the built-in self-window
   refusal and the operator's allow/deny lists.
6. **Freshness and input checks** — deferred missing/expired-state errors,
   then, for a coordinate `auto` click on a backend that names `point_click_roles`,
   the control its live hit test finds on top at the point, matched against the
   cached snapshot or refused (`point_click.resolve`, see
   [the Windows driver](#the-windows-driver)), then fingerprint verification
   against a fresh walk, then `policy.check_input_target` for secure fields and
   sensitive text.
7. **Driver and egress** — perform the operation, re-snapshot after mutations, apply
   the observation shim, and redact model-facing text.

`gate.require_computer_use` keeps the same signature at step 4, but it now only
**audits**: there is no governance decision left to make.
Keeping the call (rather than deleting it) is what keeps the audit trail complete
and gives a downstream edition one place to reintroduce a decision.

### What still refuses

| Refusal | Where | Why it survived |
|---|---|---|
| Feature off | `enable_state` + `tools` step 2 | The keystone is on `security._SENSITIVE_HOME_DIRS`, so the agent can neither read nor write it. This is the whole security model now. |
| Kiro Crew's own window | `policy.check_app` | Driving our own Settings UI would let the agent click the enable above — a self-escalation loop that would make the keystone pointless. Matched on bundle id, process name **and window title** — see below. |
| Password fields | `policy.check_input_target` + `render` + `capture_macos` | A privacy floor, not a policy knob: the value is never read, never rendered, and a window holding one is never photographed. |
| Operator's own app lists | `policy.check_app` | `allowed_apps` / `extra_denied_apps` on the keystone. The operator's choice, not a shipped ceiling. A deny entry matches the bundle id, name or window title, and on Windows also the program file's name. An allow entry matches the bundle id or name, never the title, and is honoured only when the driver vouches for the program behind it: on Windows, a program file installed for all users that this account cannot change. See [What an allowed-apps entry matches](#what-an-allowed-apps-entry-matches). |
| Stale / drifted element index | `index` + `service.verify_fingerprint`, or the backend's own lookup (`lookup_checks_drift`, mapped by `service.drift_refusal`) | Correctness, not authorization: acting on a stale index clicks the wrong control. |
| Credential-shaped output | `policy.redact_result` | The repo-wide egress control every other surface already runs. Applied to the action HEADER as well as the tree — the header interpolates app-supplied text (a process name), so it was an unredacted egress path on its own. |
| Indexless keyboard input | `tools._ELEMENT_REQUIRED_TOOLS` | `computer_type_text` / `computer_press_key` REQUIRE `element_index`. An unnamed target has no role or subrole, so the password-field check above has nothing to inspect and the keystroke would land in whatever the app happened to have focused. `press_key("tab")` is included because it can *move* focus onto a password box. An earlier draft of this document listed this under "no longer refuses"; that was never implemented, and the doc was the thing that was wrong. |
| A Windows chord that acts on the whole desktop | `policy.check_session_chord`, in `service.press_key` | On Windows a key press reaches the shell whichever window holds focus, so these chords act on the user's desktop, not in the target app. The closed set `policy.SESSION_CHORDS` refuses before any input, on every Windows driver, and the refusal names the effect: `win+d`, `win+m`, `win+shift+m`, `win+comma` and `win+home` hide or show every window; `alt+tab`, `alt+shift+tab`, `alt+esc`, `alt+shift+esc`, `ctrl+alt+tab`, `win+tab`, `win+t`, `win+b`, `win+<digit>` and `win+ctrl+<digit>` switch the user's front app; `win+ctrl+left`, `win+ctrl+right`, `win+ctrl+d` and `win+ctrl+f4` switch, add or close a virtual desktop; `win+shift+<digit>` and `win+ctrl+shift+<digit>` start a taskbar app; `ctrl+esc`, `ctrl+shift+esc`, `win+e`, `win+r`, `win+s`, `win+q`, `win+x`, `win+i`, `win+a`, `win+n`, `win+v`, `win+g`, `win+h`, `win+k`, `win+p`, `win+u`, `win+c`, `win+shift+s`, `win+space`, `win+period`, `win+ctrl+enter`, `win+alt+d` and `win+alt+<digit>` open a system surface over the user's app; `win+l` locks the session. A bad row refuses every Windows key press. A chord is matched as `keymap.parse_spec` returns it, so an alias (`option+tab`, `cmd+esc`) or an implied shift (`win+M`) is its row's chord, and a spec with a capital letter is also matched in lowercase, so `win+L` is refused as `win+l` is. `win` alone is not a key the grammar names, so the parser refuses it. Other `win` chords, and every chord on macOS and Linux, are unchanged. No setting turns it off. Pinned by `test_computer_use_session_chords.py`. |
| A macOS Cmd chord that is a menu shortcut of a background native app | `menu_bar_macos.background_item`, `why_not` and `refusal`, in `macos_driver.press_key` | Posted to an app without a key window, such a chord can do nothing while the result says it was sent, or act in another window of the app. A Cmd chord to an app that does not read as frontmost, is not a browser and is not an Electron app is matched against the app's menu shortcuts. A match is posted only while the window the call names is borrowed as the key window; without a borrow it refuses with nothing sent, naming the item. Quit, Close, Hide and Minimize refuse, and in an app that does not name its items everything but the usual editing chords. The rule and what keeps the key route are under [The ctypes layer](#the-ctypes-layer-four-findings-from-running-real-code). Pinned by `test_computer_use_menu_chords_macos.py`. |
| A macOS character key the current keyboard layout does not type | `macos_keyboard_layout.parse_key`, in `macos_driver.press_key` | A macOS key code is a key position on a US keyboard, so on a French layout `cmd+a` sent on the US code arrives as Cmd+Q, and on a German one `cmd+z` arrives as Cmd+Y. A character key goes on the key that types it on the current layout; a character no key of it types with or without Shift, or a layout that cannot be read, refuses with nothing sent and no menu or focus read, because the US code would press a different key. Named keys are not asked. See [The ctypes layer](#the-ctypes-layer-four-findings-from-running-real-code). Pinned by `test_computer_use_macos_keyboard_layout.py`. |
| Launch query that is not a name | `floors.check_launch_query`, in `service.launch_app` | A path, a flag or a URL would make `computer_launch_app` run an arbitrary program. Checked before any driver is called, so it holds for every driver, not only for the ones whose catalog happens to match no path. Shell syntax is not refused: every driver compares the query with its catalog's names, and an installed app's name can hold `&`. |
| A real-pointer gesture while another session's holds the pointer for longer than the lane's bound | `service._pointer_lane`, in `service.click` and `service.drag` | Two sessions' posted events interleaved on the one cursor, and a click could land in the other session's window. A pointer-moving gesture on a driver that sets `serializes_real_pointer` (macOS, Windows) holds one process-wide lane; a second one waits up to `POINTER_LANE_WAIT_SECS` and then refuses with nothing sent (`ERR_POINTER_LANE_BUSY`). See [Threading](#one-real-pointer-gesture-at-a-time-the-pointer-lane). |
| A coordinate gesture on a window that moved since it was read, or was never read | `service.check_point_frame` + `floors.check_window_unmoved`, in `tools._run` before the agent cursor is drawn and again in `service._aimed` once the call holds the pointer lane, right before the driver call | A screen point names a control only while the window stays where the snapshot recorded it, so a stale screenshot would click whatever is there now. On the native macOS and Windows drivers (`binds_points_to_snapshot`) a click at x/y, an `auto` point resolved to a control, or a drag needs this session's unexpired snapshot of the window and a live rect within 1 point of the one it recorded; nothing is drawn or sent otherwise. A live rect the backend cannot report refuses with the backend's own reason when it gives one (`window_bounds_refusal`: on macOS, an app-modal dialog, reached by `element_index`). A window that moved or a snapshot that expired while the gesture waited for another session's is refused too, with nothing sent, though the agent cursor may already have drawn its glide to the point. See [Image pixels to screen points](#image-pixels-to-screen-points). |
| A macOS `app_post` or `sky_click` point outside the target window | `point_refusals_macos.outside_target_window`, in `macos_driver.click` and `macos_driver.drag` | Both routes deliver to the target (its pid, or its window id) and never ask the window server what is drawn at the point, so another application cannot receive the click. The pid alone still takes a point anywhere on screen, so a point outside the window the call names reached the app somewhere no snapshot shows (another of its windows, or nothing) while the result said it was sent. The driver reads that window's live rect by window id, checked against the pid (`apps_macos.window_bounds`), and refuses any point outside it with nothing sent (`ERR_POINT_OUTSIDE_TARGET_WINDOW`); a drag counts every point `macos_ffi.drag_path` posts, so a curved path that bows out of the window refuses, and unknown bounds refuse as `floors.ERR_POINT_UNCONFINED`, or as `ERR_POINT_ON_MODAL_DIALOG` when the window is an app-modal dialog (`point_refusals_macos.modal_dialog`). A `sky_click` whose window is gone keeps its own refusal. `global` keeps its own question (does the pixel belong to the app, `point_verdict`). Pinned by `test_computer_use_app_post_confine_macos.py`. |
| A macOS `app_post` point under another window of the same app | `apps_macos.window_above_target` through `point_refusals_macos.under_own_window`, in `macos_driver.click` and `macos_driver.drag` | The app hands a click posted to its pid to its own topmost window at the point, so a popup it opened over the window the call names (an address-bar dropdown, a popover, a menu, a second document window) took the click while the result said it reached the target. The driver reads the on-screen window list front to back down to the target window and refuses a point that a window of the same pid above it contains, or whose bounds cannot be read, with nothing sent and the covering window named (`ERR_POINT_UNDER_OWN_WINDOW`). Another application's window there is passed over, because the event never reaches it, and a target missing from the list refuses unless it is on another Space ("A window on another Space"). A sheet or an attached panel is a window of the same pid above the target, so a point on one refuses too; press its controls by `element_index`. A drag counts every point it posts. `sky_click` is not asked: it names the window in the event. Pinned by `test_computer_use_app_post_confine_macos.py` and `test_computer_use_point_guard_macos.py`. |
| A macOS `app_post` or `sky_click` point into an app built with Tk, LibreOffice's VCL or GTK on the Quartz backend | `pointer_toolkit_macos.refusal`, in `macos_driver.click` and `macos_driver.drag` | These toolkits do not take a click delivered at a point without the real pointer: Tk acts where the real pointer is, VCL drops the event, and Quartz GDK brings its window to the front instead, while the result said the click was sent. Before either route sends a point, the driver reads which files the target process has mapped (`proc_pidinfo(PROC_PIDREGIONPATHINFO)` through `platform_compat`'s shared `libproc` handle, a same-user read with no task port and no entitlement) and refuses by name with nothing sent (`ERR_POINTER_TOOLKIT`), pointing at `element_index` or a named `global`. A file marks a toolkit by its base name (`TOOLKIT_FILES`: `libtk8`, `libtcl9tk`, `_tkinter.`, `libvclplug_osx`, `libgdk-3.`, `libgdk-quartz-`) or by a `/Tk.framework/` segment. The read stops at the first match and is bounded by `MAX_REGIONS` regions and `READ_BUDGET_SECS`; a process it cannot read, a walk it cannot finish, or a toolkit loaded only from the shared system cache answers `None` and keeps today's route. Element actions and `global` are never asked. Pinned by `test_computer_use_pointer_toolkit_macos.py`. |
| A desktop agent run the person stopped or paused, a run another desktop chat started, or no run at all | `desktop_agent.hold_refusal`, `tools` step 1c | The person at the machine pressed Stop or Pause, or took an app the run drove back; or no request from the panel is going for the caller's own desktop chat (its work ended, the turn did not start from the panel, or New started the next request in another chat), so nothing on screen could stop the call. Only mutating tools of a desktop session refuse; reads answer. See [The desktop agent](#the-desktop-agent-macos). |
| A desktop agent's pointer-moving call while the person uses the mouse or keyboard | `desktop_agent.pointer_refusal`, `tools` step 3e | The real pointer is the person's while they use it. Element actions, `app_post` and keys are not asked. |
| A desktop agent's single or double left `global` click on an app not known to be in front, before the request tried `sky_click` on that window | `desktop_agent.click_behind_refusal`, `tools` step 5b | It takes the person's mouse and brings the app over what they are doing. `sky_click` does neither. A drag, another button and a triple click are not asked, since `sky_click` has none of them. |
| Non-left `sky_click` | `policy.check_method_button` | The private recipe is a left-button sequence. Refused rather than downgraded, because synthesizing a left click for a right-click request performs a different gesture than the one asked for. |

### What an allowed-apps entry matches

An `allowed_apps` entry is a name: a substring of the window's bundle id or display
name, never its title. A name says nothing about which program file produced a window,
since any program saved under that file name in any folder carries it. So a driver that
can read where a window's program came from anchors the `AppRef` it lists
(`AppRef.anchor`, one of the `ANCHOR_*` kinds in `app_identity.py`, and
`AppRef.image_path`),
and `policy.check_app` honours an entry that matched by name only when the driver's
`ComputerUseBackend.verify_anchor` answers `None` for that ref.

- **One check per call, asked only after a match.** `tools._dispatch` builds the check
  once (`service.anchor_verifier`) and hands it to every `check_app` the call makes: the
  resolved target, the launch probe, the resolved launch identity, the launched window
  and the `computer_list_apps` filter. `app_identity.dispatch_verifier` asks the driver
  once per program file for that call alone and turns an exception or a malformed answer
  into a refusal. An empty list, or a name outside it, asks nothing. The built-in Linux
  driver's desktop check is not a tool call, so `desktop_check.run` builds its own the
  same way, from the backend, once per run.
- **Windows, built-in driver.** The program file is the one the kernel recorded when the
  process was created (`QueryFullProcessImageNameW`), not the module name the process
  reports about itself, and the entry must also match that file's name or stem. The
  path must still name itself: its long form (8.3 names expanded) must equal its strict
  resolution, so a junction, symlink or `subst` drive on it is refused, and only a
  plain drive-letter path on a local drive is accepted (no UNC path, network drive,
  device path or stream name; the drive type is read before the path is). The listing
  resolves only a path named like a window host; every other program file is read by
  this check, after an entry matched. The file must then pass the launch path's own question,
  `launch_windows.installed_program_verdict`: under Program Files, System32 or the
  Store package folder (`Program Files\WindowsApps`), or, for this check only, directly
  in the Windows folder (`GetSystemWindowsDirectoryW`), where File Explorer lives; every
  folder from the file's own up to and including the root one this account cannot
  change; and the file not owned by this account, with no right to write, append,
  delete, change the DACL or take ownership granted to this token by `AccessCheck`
  against the file's security descriptor (which counts a group that owns the file and
  ignores the read-only attribute). Each folder gets the file's two reads as well as the
  create probe: it is not owned by this account, and `AccessCheck` grants this token no
  right to add a file or a folder to it, remove or rename an entry in it, rename it, or
  change its DACL or owner (`_DIRECTORY_CHANGE_RIGHTS`). A folder that refuses creates
  can still be renamed aside or given a new ACL, and either changes the program at the
  end of the path, so the refusal names that folder. A folder or file whose security
  descriptor this account may not read is asked of the kernel instead
  (`windows_rights_by_open`): the Store package folder `Program Files\WindowsApps` does
  not let a standard user's desktop process read its security descriptor (measured), so
  its owner and rights reads answer access denied. The path is then opened once per right
  in its mask, plus write-attributes, each right alone; a denial for every right means it
  cannot be changed, and a successful open or a sharing violation means it can. Any other
  answer, or a token with the backup or restore privilege enabled, refuses, and so does
  any owner or rights read that fails any other way, for a folder as for the file. The
  folder above the root is not read: the walk stops at the root. Every path comparison folds
  ASCII letters only (`launch_windows.fold_path`), never `str.casefold`, which folds
  characters the file system keeps apart. `windows_program_identity` owns the reading
  and the reasons.
- **The gateway must be able to judge.** An elevated gateway can change every install
  folder and a 32-bit gateway on 64-bit Windows sees other system folders, so both are
  refused before any file is examined. Both facts are read once per process; an
  unreadable one refuses.
- **The Store package folder** is accepted as installed. A standard user can add a
  package there through the package installer, so a package's identity, not its folder,
  is what a later change will match.
- **Hosted windows** are still matched by their title, because a window fronted by the
  system window host has no other name, until package identity is read. A file named
  like a host counts as one only at the system folder path (see the Windows driver's
  host bullet). When an entry matches a hosted window, the host's own program file gets
  the same installed-program verdict, so a host whose system folder this account could
  change covers nothing. Its refusals name the host (`REASON_HOST_CHANGEABLE`,
  `REASON_HOST_UNCHECKED`) and never suggest reinstalling the app, which cannot change
  the host's file.
- **Launch.** The pre-spawn probe and the resolved identity are anchored as launch
  targets: on Windows they need only the gateway facts, because the launch resolver
  already refuses a target outside the protected roots. The launched window is then
  checked on its own program file.
- **macOS and Linux** keep the plain name match for now: the macOS driver will anchor a
  ref on its code signature, and Linux will anchor with the native Linux driver. The
  macOS bundle id is read from the `Info.plist` of the nearest `.app` above the program.
  A program with no `.app` above it, such as the administrator sign-in prompt's in
  `SecurityAgent.bundle`, keeps an empty `bundle_id`; the id of the nearest `.bundle`
  goes into `AppRef.program_bundle_id`, which only the deny paths read
  (`policy.denied_rule_for`, and the `extra_denied_apps` step of `check_app`). Name
  resolution, the launch lookup and the allow-list do not read it, and the app list
  shows such a program by its name; a program a deny refuses by that id is left out of
  the list, as any refused app is. So that id can only add a refusal. The
  `verify_anchor` default names those two platforms and refuses every other platform
  and every anchor kind it does not know. A backend with no driver
  (`UnsupportedBackend`, which is also what a built-in driver that fails to load leaves)
  keeps that answer but refuses with its own unsupported text, the one every verb of it
  returns, so a launch under a non-empty list never names another driver as the remedy.
- **The deny sides read more, never less.** Every subject a deny read before is still
  read; on Windows refs the bundle prefixes and name substrings also read the title,
  where a hosted window used to carry its identity, and an image-path ref adds its
  program file's name.

Every refusal is `REFUSAL_DENIED_APP` through `tools._refusal`, so it is redacted, and
each names what the operator can do: install the app for all users, fix a folder an
installer left writable, restore the default permissions of a system program that shows a
hosted window, start the app from its install folder rather than through a link, restart
an app whose file moved, run the gateway as a standard user on a 64-bit Python, use the
built-in driver, or empty `allowed_apps` and block apps with `extra_denied_apps`, which
every one of them names.

### What no longer refuses

Stated plainly, because these are behaviour changes a reader will otherwise trip
over:

* **unattended surfaces** — cron, subagent, taskrunner, webhook, workflow and
  channel sessions all drive the desktop. There is no `UNATTENDED_SURFACES` rule;
* **terminals, password managers, System Settings and system auth dialogs** — all
  readable and drivable. The shipped denylist that covered them was incomplete by
  construction (an IDE's embedded terminal was never matched) and got in the
  operator's way on their own machine;
* **the real-pointer path** — `click_method: "global"` needs no second opt-in and no
  governance permit. It still has to be NAMED by the model (`auto` never resolves to
  it), so the cursor is never warped by accident, and every use is audited under its
  own `tool_kind`;
* **paste** — `cmd+v` is allowed;
* **observation channels**: nothing is narrowed but one channel.
  `apply_observation_ceiling` and `permitted_observation_channels` withhold the
  screenshot channel from a desktop agent session while the keystone
  `desktop_agent_screenshots` leaf is not literally `true` (see
  [The desktop agent (macOS)](#the-desktop-agent-macos)). Window titles, element
  values and file paths are not narrowed;
* **interactive approval** — there is no `computer_use.approval` row, so nothing
  makes the feature observation-only.

### Accountability replaces authorization

With the ceiling gone, the SEL audit trail is what the operator has. Every call is
recorded (`gate._audit_allowed`), every refusal is recorded (`tools._refusal` /
`_static_refusal`), a real-pointer gesture gets its own `tool_kind`
(`computer_use_pointer`) so "did the agent ever take control of my mouse?" is one
filter over the log rather than a parse of every row, and a keyboard focus take
gets its own too (`computer_use_focus`, see
[Pointer and focus after an action](#pointer-and-focus-after-an-action-every-driver)).

## Launching an application (`computer_launch_app`)

The tool set drove windows that already existed, so the desktop the agent could
reach was whatever the operator happened to have open. `computer_launch_app` opens
one. It is the **only verb in this package that creates a process**, which is why
its target resolution is the narrowest thing here.

### The query is a name, for every driver

`service.launch_app` runs `floors.check_launch_query` before it calls any backend. A
query that is empty, starts with `-` or `.`, or holds `/`, `\`, `:` or a control
character is refused with `floors.ERR_LAUNCH_NOT_A_NAME` ("'X' is not an application
name: ..."). That covers every path, every URL and every flag. The native resolvers
would also find no catalog name for such a query, but only because none matches; the
floor does not depend on what a catalog holds. A name that reaches a driver is
resolved against that driver's catalog as below.

Shell syntax (any of `*?"<>|%$;&~`, or a backtick) is not refused here. A native
driver only compares the query with its catalog's names and runs the verified target
with no arguments, so the syntax reaches no shell, while an installed app's name can
hold one of these characters: the macOS bundle `Brother iPrint&Scan` launches by its
own name. A command line such as `notepad.exe; calc` matches no catalog name and is
refused by the resolver.

### The catalog is untrusted input; the verified target is the guarantee

The obvious design — "ask the OS what this app is, then run it" — is unsafe on
Windows, and the reason is four measurements rather than a theory:

| Resolution input | Writable by the agent's own user? |
|---|---|
| `HKCU\…\CurrentVersion\App Paths` | **yes** (verified: created a key aimed at another binary) |
| `%LOCALAPPDATA%\Microsoft\WindowsApps` — **and it is on `PATH`** | **yes** (34 execution aliases live there) |
| per-user Start Menu (`%APPDATA%\…\Start Menu`) | **yes** |
| `%ProgramFiles%` / `%SystemRoot%` — the *variables*, not the directories | **yes**, trivially: they are ordinary environment variables |
| `HKLM\…\App Paths`, `HKLM\…\CurrentVersion`, `C:\Windows`, `C:\Program Files`, `C:\Program Files\WindowsApps`, `%ProgramData%\…\AppRepository` | no |

So `shutil.which("mspaint")` resolves to
`%LOCALAPPDATA%\Microsoft\WindowsApps\mspaint.EXE` — an **agent-writable path**. A
launch verb resolving a name that way would run whatever the agent planted, and
because computer use is deliberately not governance-gated that binary would also
skip the `BUILTIN_DENIED_RULES` floor every `bash` call passes.

A "trusted catalog only" design does not work either: **no fully-protected source
enumerates a packaged app's AUMID.** `C:\Program Files\WindowsApps` is protected but
*not listable* (`os.listdir` → `WinError 5`), the machine-wide
`Windows.Launch\PackageId` key holds only system components, and the
`StateRepository` database is unreadable. Paint — the canonical drawing target — is
a packaged app, so a protected-catalog-only resolver reaches nothing worth reaching.

`launch_windows` therefore reads **every** catalog including the writable ones, and
then verifies what came back:

1. **the resolved executable must sit under a root this user cannot write, AND no folder
   from its own up to that root may be one this user can change**, tested after
   `os.path.realpath` so a junction cannot borrow a protected prefix.

   The second half is not redundant, and the reason is measured: **an unwritable root
   can contain writable descendants.** On one host `C:\Windows\Temp`,
   `C:\Windows\Tasks`, `C:\Windows\System32\spool\drivers\color` and
   `C:\Windows\System32\Microsoft\Crypto\RSA\MachineKeys` are all writable by an
   unprivileged user while their parents are not — so a prefix test accepted a planted
   `C:\Windows\Temp\Evil.exe`, named by an `App Paths` entry in the writable `HKCU`
   hive. `C:\Windows` is consequently not a root at all (`System32` comes from
   `platform_compat._windows_system_dirs()`, which names it specifically), and the
   file's directory is probed with a real create-and-delete rather than an ACL
   computation — an effective-permissions model has to account for group membership,
   inherited denies and elevation, and a subtly wrong one fails OPEN. Each folder's owner
   and the rights `AccessCheck` grants on it are read on top of the probe, never instead
   of it: that is the kernel's own evaluation, and it can only add a refusal. Where this
   account may not read a folder's descriptor, the same rights are asked by opening the
   folder with each one alone, which is the kernel's evaluation too. The
   reverse move — a junction *under* a protected root aimed at agent-writable
   content — was attempted and refused by the OS (`mklink /J` under
   `C:\Program Files` → "Access is denied"), which is what makes the prefix test
   meaningful in both directions.

   The refusal names the half that failed (`_protection_refusal`). Only a target
   outside every root, or one whose path cannot be resolved, is told it is outside the
   protected install directories. One inside a root whose directory this user can
   write, or whose file this user can replace, or where either could not be verified,
   names that directory or file instead, as the macOS refusal does. A gateway running
   with administrator rights can write every root, so every application inside one gets
   the second text there, where the first would send the user after a reinstall that
   cannot help.

   **The root LIST is read from `HKLM\SOFTWARE\Microsoft\Windows\CurrentVersion`, never
   from `os.environ`**, and that is the single most load-bearing line in the module. An
   earlier draft read `%ProgramFiles%`, which is an ordinary environment variable — so
   anyone able to set it could nominate a directory they can *write* as a "protected"
   root, and the verification then accepted a planted binary. Confirmed against that
   draft end to end: pointing `ProgramFiles` at a temp directory made
   `_under_protected()` answer True for a file written there, defeating checks 2 and 3
   below at the same time. `platform_compat._windows_system_dirs` already declines to
   trust `%SystemRoot%` for the same reason (it prefers `GetSystemDirectoryW`), and
   `System32` still comes from there. `test_the_protected_roots_do_NOT_come_from_the_environment`
   poisons all four candidate variables at once, so any one of them regaining influence
   is a red test;
2. **the basename must match the catalog key that found it.** An agent that rewrites
   a writable `App Paths` value can then only aim it at a file that already exists
   under a protected root *and* is named what the key claims — which reduces the
   rewrite to "start an app that is already installed under its own name". Measured
   over every real entry on one host: 46 of 47 resolvable entries satisfy it, the
   single exception being a deliberate Microsoft alias (`IEDIAG.EXE` →
   `IEDIAGCMD.EXE`), which is refused rather than special-cased;
3. **the argv is exactly `[executable]`.** No document, no flag, no URL — the MCP
   schema has one `app` field and nothing else. Any of those would turn "open an
   application" into "run a program with attacker-chosen input".

macOS needs less of this: an application is a `.app` bundle in a small set of
conventional directories and there is no `App Paths` analogue, so `launch_macos`
lists those roots and hands the verified bundle PATH to `/usr/bin/open -g -a` (pinned
absolute, never resolved from `PATH`). The path, not the name: `open -a <name>` asks
LaunchServices to resolve it again from its own database, which indexes bundles this
module deliberately excludes, so the bundle that was checked and the bundle that runs
need not be the same one.

macOS verifies its resolved bundle the same way, with the conditions that fit its
filesystem. The bundle must sit under one of the enumerated roots, and **`~/Applications`
is not one of them** — it is writable by the same user the agent runs as, so including
it would let a planted `~/Applications/Anything.app` be launched by name.

Then **every directory on the path to the code that will run is probed for writability**
(`_writable_component`): the bundle's parent, the bundle itself, `Contents`, and
`Contents/MacOS`. The parent alone was not enough, and the gap it left is the common case
rather than a corner. The parent probe and the bundle probes are independent: an unwritable
parent is not evidence of an unwritable bundle. A bundle installed by any user-space
installer — every drag-install, every Homebrew cask — is owned by the installing user, so
`Foo.app/Contents/MacOS/Foo` can be replaced without the parent ever being writable.
`_writable_component` returns the first path that would let this user change what runs,
and the refusal names it: a writable parent reads "is installed in a directory
(`<parent>`) this user can write"; the bundle or anything in it reads "has a component
(`<path>`) this user can write or that could not be verified", naming a replaceable
executable as the file rather than its directory.

**A stock `/Applications` is judged by the bundle, not the parent.** macOS ships it
`drwxrwxr-x root admin`, so every admin user (the default for a Mac's primary account) can
create there, and the parent probe would refuse every third-party bundle under it,
root-owned ones included. `_is_stock_applications` recognises exactly that directory with owner root,
group `admin` (gid 80, hardcoded because `grp` does not exist on Windows) and mode `0775`.
On it the parent probe is skipped, and the bundle, `Contents` and `Contents/MacOS` are each
judged by ownership as well as mode (`_file_is_replaceable`), because a directory's owner
can `chmod` it at will. A root-owned bundle there launches; one this user owns is still
refused. Any other parent, or a `stat` that fails, keeps the parent probe.

**The check and the launch are separate steps.** `spawn_detached` launches by the PATH
`resolve_target` verified, so on a stock `/Applications` an admin user can rename the verified
bundle aside and put another at the same path between the checks and LaunchServices reading
it; nothing re-checks the bundle at the spawn. This window is accepted and recorded as a
`shortcut:` in `spawn_detached`; closing it means launching by a file reference held from the
check to the spawn, not adding a refusal on top of the path launch.

**Every level, not just the endpoints.** Write access to any single directory on that path
is enough to control what executes, and `Contents` is the one an endpoints-only check
misses: its writability is independent of both neighbours, and owning it allows
`mv Contents/MacOS Contents/MacOS.bak && mkdir Contents/MacOS`, which yields an agent-owned
executable directory that every other probe then reports as unwritable. It also holds the
`Info.plist`, so the same access rewrites `CFBundleIdentifier` and defeats the pre-spawn
identity deny above.

**Two permissions, so two tests — on BOTH platforms.** Directory writability governs create,
unlink and rename; rewriting an existing file's bytes needs write on the file itself and no
directory permission at all. A create-probe therefore answers "unwritable" for the *ordinary*
drag-install and Homebrew-cask shape — root-owned directories that deny creates, holding an
executable owned by the installing user — while `open(exe, "r+b")` replaces the binary in
place. A target has to fail both questions to be trusted:

**Every directory up to the protected root is probed on both platforms, not just the
immediate parent.** Write access to any single level is enough to substitute the code that
runs: an agent owning an intermediate `C:\Program Files\Vendor` renames its `App` child aside
and recreates it with its own binary inside, and a parent-only probe then reports the leaf it
just created as unwritable. `_first_writable_directory` walks from the executable's directory
up to and including the root and stops there — everything above is off the caller's path by
construction, since the prefix test already placed the target inside it. On Windows each level
gets three questions, in order: can a file be created in it (the probe), does this account own
it, and does `AccessCheck` grant this token any of `_DIRECTORY_CHANGE_RIGHTS` on it (add a file
or a folder, remove or rename an entry, rename the folder, change its DACL or owner). The
second and third are `_directory_is_changeable`, the folder's half of `_file_is_replaceable`;
an answer either cannot read refuses. A level whose descriptor this account may not read
(`ERROR_ACCESS_DENIED`, which `WindowsApps` answers a standard user's desktop process) gets the
third question as opens instead: `windows_rights_by_open.rights_granted_by_open` opens it once
per right, plus `FILE_WRITE_ATTRIBUTES`, with `NtOpenFile` and that right alone, sharing
everything, with backup intent and without following a reparse point, and closes each handle at
once. `STATUS_ACCESS_DENIED` for every right is "cannot be changed"; a successful open or
`STATUS_SHARING_VIOLATION` (the access check runs before the share check) is a held right; any
other status is unknown and refuses. It reads the token's privileges first and refuses when
`SeBackupPrivilege` or `SeRestorePrivilege` is enabled, because backup intent would then answer
for the privilege rather than the ACL. The cost per level is one create attempt, one owner read
and one `AccessCheck`, or one open per right where the descriptor is refused. `launch_macos`'
`_writable_component` does the same for a bundle's four levels (three under a stock
`/Applications`).

**And the VERIFIED path is what gets spawned.** `resolve_target` resolves once and returns that
`realpath`, not the raw catalog value: the two differ in the last component whenever a link or
an 8.3 alias is involved, so returning the raw one would hand `spawn_detached` a string whose
final component the verification never examined. `launch_macos` returns its verified bundle
path for the same reason.

**Ownership is the durable question on both platforms, and the current permission is not.**
A mode or an ACL that denies write today can be revised by the file's owner tomorrow, with no
privilege — so "write is refused right now" says nothing about whether it will be refused a
moment later, while "someone else owns this" does, because taking ownership needs a privilege
an ordinary agent lacks. Both platforms therefore ask ownership first and treat an
unobtainable answer as owned, so an unverifiable target refuses:

- macOS `_any_executable_is_writable` checks every file under `Contents/MacOS`, not just the
  one `CFBundleExecutable` names (that value is inside the bundle, so it cannot say which file
  matters), and rejects on **`st_uid == geteuid()`**. The owner may `chmod` at will, so a
  read-only mode on a file this user owns is a fact the same user undoes between the check and
  the `exec`. The mode is still checked, for a file owned by someone else that is group- or
  world-writable.
- Windows `_file_is_replaceable` is the same second condition in `_under_protected`. The owner
  of a Windows object holds `WRITE_DAC` implicitly, so an agent that plants a binary and then
  denies itself write can revoke that deny ACE again — measured, `icacls /deny` then
  `icacls /remove:d`, both unprivileged. `_owned_by_current_user` compares the file's owner SID
  against the process token's with two read-only Win32 calls. An owner this account is
  refused (`ERROR_ACCESS_DENIED`) is the one unobtainable answer that is not counted as owned
  (`_OwnerRead.DENIED`): an owner holds `READ_CONTROL` unless the DACL replaces the owner's
  rights, so what this account could do as owner is in the DACL, and the rights question,
  asked by opening, answers it. It loads its libraries
  inside the function, as `winreg` is imported late, so the module still imports on a Linux
  runner. The one structure `AccessCheck` takes (`_GenericMapping`) is defined once at module
  level: ctypes keeps every pointer type it makes for the life of the process, so a structure
  defined per call would leave one more type alive for every check
  (`test_computer_use_windows_ctypes_types.py` pins that no changed Windows module defines a
  ctypes type inside a function, judging each base by what it names in the module, so an
  alias or a type from another module counts, and a base it cannot resolve counts too).
  The owner, rights, single-right open and Windows-folder reads, and the identity module's drive, long-name
  and gateway reads, are tested against a scripted Windows (`computer_use_scripted_win32`)
  on every host: each call that fails makes the read answer unknown, which refuses, after
  it releases what it opened. This still admits the real catalog: `System32` binaries
  are owned by `NT SERVICE\TrustedInstaller`, and 44 of the 47 resolvable entries on the measured host
  still resolve (the three refusals being the shells and the `IEDIAG` alias).
  For a file owned by someone else it then asks **`AccessCheck`** (`_change_rights_granted`)
  which rights the file's security descriptor grants this token: write or append data,
  delete, change the DACL or take ownership each count as replaceable, and a check that
  cannot run counts the same. `AccessCheck` asked for `MAXIMUM_ALLOWED` counts no privilege,
  so its answer comes from the descriptor and the token's groups alone: an enabled
  take-ownership, backup or restore privilege was measured to add no right to it, and
  Microsoft's `SeAccessCheck` reference checks no privilege unless `WRITE_OWNER` or
  `ACCESS_SYSTEM_SECURITY` is asked for by name. So `installed_program_verdict` reads the
  token's privileges (`windows_rights_by_open.held_privileges`) before any folder or file:
  a token that holds take-ownership, relabel or restore, enabled or not (a process may
  enable any privilege its token holds), can change every file and folder whatever its
  DACL says, so every program inside a root is changeable and its own folder is named, and
  an unreadable privilege list refuses the same way. Backup gives read rights only and
  counts nothing. A standard user's token holds none of the three. The file's own answer,
  which also decides how a hosted window is named, still counts its descriptor alone. It never uses
  `os.access(.., W_OK)`, which on Windows reports
  the read-only *attribute* and never consults the ACL, so it answers True for every
  `System32` binary and would refuse the whole catalog (measured from an unelevated shell:
  `os.access` says writable for `System32\notepad.exe` while its ACL grants no write). A
  write open is not used either: it is denied for a read-only file the ACL lets this account
  write, and fails with a sharing violation on a running program's file. Opens answer only
  where this account may not read the descriptor at all, and then one right at a time with
  `NtOpenFile`: `CreateFileW` adds `SYNCHRONIZE` and `FILE_READ_ATTRIBUTES` to every access
  it asks for (with no access asked for it is still denied on `WindowsApps`), so its denial
  cannot name the missing right: measured as a standard user, on a folder whose DACL grants
  that account `WRITE_DAC` and nothing else, `CreateFileW` asking `WRITE_DAC` is denied and
  `NtOpenFile` is not. It also reports other answers, such as a pending delete, as the same
  `ERROR_ACCESS_DENIED`. `FILE_WRITE_ATTRIBUTES` is asked as well there, because a read-only
  flag denies a write-data open the ACL allows (measured) and that right clears the flag.
  Backup intent was measured to change no answer for a token without `SeBackupPrivilege` or
  `SeRestorePrivilege` enabled, including one that holds both disabled; with
  `SeRestorePrivilege` enabled it grants write rights the DACL denies, which is why such a
  token refuses before any open.

On macOS the **`Info.plist` is checked the same way**, because it is a launch *input* rather
than description: it supplies the `CFBundleIdentifier` that `target_identity` hands the policy,
so a plist this user can rewrite means a forged bundle id passes the pre-spawn deny under a
name the operator never blocked — and the post-launch check re-reads the same forged string.
An unwritable `Contents` does not protect it, by the same create-versus-replace argument one
file over.

Neither probe modifies anything (no write, metadata and security-descriptor reads only), because both
run on a target the launch is about to ALLOW and must not damage a real installed application.
Both fail closed: a file that cannot be examined counts as writable.

Those three locations are **fixed, never read from the bundle**. Asking the bundle's own
`Info.plist` where its executable lives is the obvious refinement and it is the wrong one:
`CFBundleExecutable` sits inside the very directory whose trustworthiness is in question,
and an absolute or traversing value aims the probe outside the bundle (`/tmp/x` probes
`/tmp`; `../../..` walks up out of it), letting the target choose which directory gets
judged. `Contents/MacOS` is the location the OS itself requires, and any deeper nesting
sits under a directory already being probed.

The cost is real and is the right trade: an application installed only for the current
user cannot be launched by name. The refusal names the reason and tells the user to open
the application themselves, which is recoverable — where a launch verb that runs whatever
the agent wrote is not.

A **command interpreter is refused by name** on both platforms (`cmd`, `powershell`,
`wt`, Git for Windows' `git-bash`, `git-cmd` and `mintty`, `Terminal.app`, …). That list is explicitly *not* a security boundary and does
not claim completeness — an IDE with an embedded terminal defeats it. It exists
because a shell is the one target the no-arguments rule cannot bound: it takes its
work from a subsequent keystroke, so launching one and then using
`computer_type_text` would reach a shell with none of the command-deny floor.

### A launch is confirmed by finding the WINDOW

On the native Linux driver both window lookups in `run_launch` (already running,
and the post-spawn wait) go through `find_launched`
(`linux_driver_apps._find_launched`), which matches the RESOLVED identity the policy
just cleared (`LaunchIdentity.key` or the vetted program's basename, the Flatpak id,
or the script an interpreter runs, see **Launching** under the built-in Linux driver),
and the process's `/proc/<pid>/exe` must be a file only root can have written.
It never matches on the display name, `WM_CLASS` or the title. A window of another app
whose name or title equals "Calculator" is not taken for the launched one. The macOS
and Windows drivers keep their own lookup. On every driver the query reached this point with no path, flag
or URL in it: `service.launch_app` has already applied `floors.check_launch_query`.

`backend.await_launched_window` polls the windows `list_apps` reads; it does **not** read
the spawned process's exit status. That is not defensiveness — a launcher exits
before the application it started has a window. Measured on Windows,
`explorer.exe shell:AppsFolder\<AUMID>` returned `rc=1` after 2.9s while MS Paint's
window appeared at **9.9s**; `/usr/bin/open` returns as soon as LaunchServices accepts
the request. Either exit status read as the outcome would report a successful cold
start as a failure.

Three outcomes, and the third is the one that matters:

- **window found** → success, and the dispatcher **snapshots it in the same turn**. A
  fresh window has no cached indices, so without that snapshot the model's only
  possible next call is `computer_get_state` on the app it just launched;
- **already running** → *refused*, naming the window. A second copy of an editor is
  a second unsaved document, and the model's actual goal is already met, so the
  refusal also carries that window: `run_launch` returns
  `backend.running_refusal`'s `RunningResult` with the window its lookup found,
  `service.launch_app` raises `AlreadyRunning`, and `tools._already_running` reads
  it as `computer_get_state` would for this session. The target policy
  (`policy.check_app`, with the call's anchor check) runs on that window first, the
  read is audited as allowed with that window's label (the call's own row ran with
  no target, as a launch's does before the window it started is known), then
  `_refusal_with_state` walks it at the configured budgets without pixels, applies
  the floors, the ceiling and the redaction, and caches it: the `Error:` line, a
  blank line, `Current state:`, then the tree, and the model's next call can act on
  its indices. A window the policy refuses is not reported as already running: the
  reply is the refusal any verb gives for that window, with no read, and nothing is
  started. A walk that fails leaves the plain refusal ending in
  `Call computer_get_state to read it`;
- **already running, its only window parked (native Windows driver)** → *refused*,
  naming no window. The on-screen list leaves out a minimized window and a DWM-cloaked
  one (a window on another virtual desktop is cloaked), so the driver also hands
  `run_launch` a `running_unread` check: `apps_windows.find_parked_window_for` asks
  `windows_ffi.window_list(include_parked=True)` for such a window of the target,
  matched on its display name, executable or stem, never its title. The reply is
  `ERR_LAUNCH_RUNNING_PARKED`, a plain refusal with no window in it, since nothing may
  read or drive a window the operator cannot see; it tells the model to ask the user to
  bring the window forward, then call `computer_list_apps`. A window fronted by
  `ApplicationFrameHost` is passed over: DWM cloaks a suspended packaged app too,
  although nothing of it is open, and a launch of a running packaged app activates its
  own instance. `computer_list_apps` and every other verb still read the on-screen
  list only;
- **no window inside 30s** → **success with a caveat**, not a failure. The process
  really did start. Reporting failure is what makes a model launch again, and the
  second attempt is what produces two copies of the application.

**A launch asks for no foreground, but the app can still come in front of the
operator's window.** A macOS launch passes `-g` to `/usr/bin/open`, and a Windows launch
asks for its first window without activation (both below). On either OS the app can
still bring itself forward once it runs, and a Windows window still opens on top.
The launch result says so when the app came to the front
([When the target comes to the front](#when-the-target-comes-to-the-front)), and the
launch tool description, the skill, the MCP instructions and the user guide say it can.

### A window on another Space (macOS)

A person parks an app on a second desktop, or in full screen on a Space of its own.
`other_space_macos` finds its windows there, and the agent reads and drives them where they
are. No Space is switched, no app is activated and the pointer stays. Measured on macOS 26
with TextEdit, PowerPoint and Excel in full screen and another app in front; the tree was
also read for some twenty apps on ordinary desktops.

- **Which windows.** `macos_ffi.all_windows` lists every window of the session, minimized
  and hidden ones and helpers included. One counts as elsewhere when it is on layer 0, is
  drawn, has both edges of at least 40 pt, and `macos_skylight.on_other_spaces` puts it on
  a Space that is not the current one. That read is private (`SLSCopySpacesForWindows`,
  `SLSGetActiveSpace`, `SLSMainConnectionID`); a macOS without it lists on-screen windows
  only.
- **Listing.** An app with a window on the screen is represented by that one, and one with
  none there by a window elsewhere, after all the others and with `render.OTHER_SPACE_MARK`
  (`AppRef.other_space`). A window there with a denied title, by the
  built-in rule or by the operator's blocks (`policy.title_is_refused`), is left out by itself
  and is never a target; the app's other windows stay usable. Without the Screen Recording
  grant the window list has no titles, and it leaves out the middle of a long one. So
  `apps_macos.list_apps` asks accessibility for each such app, both titles have to pass, and the
  row is the window that accessibility hands out: the list, the setup check, `resolve_app` and a
  launch mean the same one. A shortened title that nobody can complete is not shown. An app the
  target policy refuses is asked nothing. All are asked at once and share one second
  (`apps_macos.ASK_SECS`), so apps that hang do not add up, each in the context of the call: the
  click on Run check, which may make macOS show its Accessibility question, is known by it. One that does not answer in time is
  left out, the reply to `computer_list_apps` says how many are (`NOTE_APPS_SILENT`), and a call
  that names it is refused with that reason (`ERR_APP_SILENT`). One whose windows all have a
  refused title is on no list, and a call that names it hears that (`ERR_APP_REFUSED`), without
  the title. `resolve_app` ranks all of them together, so that Notes is never answered with
  Goodnotes. It ranks by name before it asks, since no answer changes a name, and then asks only
  the apps of the closest match, or none when one of those is on the screen: an app that hangs
  on another desktop delays the calls that name it and the list, and no others. An app answers with the first allowed window, and nothing is read after it. On the screen such a window still stands for its whole process.
- **The title is read again where it counts.** A window keeps its id when it shows another
  tab. So `other_space_macos.may_drive` reads the title of the very window that is walked or
  gets the keys, on any Space: in `snapshot_macos._frontmost_window` before each walk (a
  snapshot, its retries, the lookup of an element, the read after an action) and once more
  when a snapshot's walk is done. A window with a refused title is not read
  (`ERR_WINDOW_NOW_REFUSED`), and an action that caused it keeps its own result.
- **What could not be read is no yes.** `title_now` tells a window without a title from a read
  that failed, and asks in a read scope of its own, so an earlier timeout of the call does not
  decide. An unread title refuses the walk, the keys and the gesture, each with that reason
  (`ERR_WINDOW_UNCONFIRMED`).
- **Keys go to the window of the call, or nowhere.** They go to the process, which gives them
  to its focused window. `has_keys` asks which that is right before text, a key or a chord, and
  before each character of a text (0.4 ms): `AXFocusedWindow` has to be the
  named window, or a sheet on it.
  A sheet has an id of its own and mostly no title, so `title_now` gives it the title of the
  window it is on, and its own when that is a refused one: a document with a refused title is
  not reached through its sheet, in the list, a read, a picture or for keys.
  An alert or a panel without a title belongs to the app and does not say to which document. It
  counts as part of a window with a refused title when the app has one, by accessibility or by the
  window list (`_refused_beside`). A title that cannot be read ends the look and is a no. So is a
  list of the app's windows that failed or is longer than `MAX_AX_WINDOWS`, and a window whose title
  nobody gives: the window list has none without the Screen Recording grant. For keys the window is
  matched by its id first and judged after it, for a sheet the very window it is on, and
  `AXFocusedWindow` is asked for once more at the end. The main window does not count, since it can stand behind a panel that has the
  keys. When another window has them, the named one is borrowed; when it is not confirmed after
  that, or the call names no element, nothing is sent (`ERR_KEYS_ELSEWHERE`), and a text ends
  there with the count of what went out. So does one that uses up the time of the call. A
  refusal after the focus was written says that the caret moved. It asks for the window and not for the element,
  because an app can move the focus inside its window at the first key, as Excel does to the
  editor in a cell. Some twenty apps were read on ordinary desktops, Office, Chrome and Electron
  apps among them: each names its focused window. Calendar and Thaw name none while they are on
  another desktop, where they hand out no window to read either.
- **A picture is of the window that was allowed.** `picture_checked` reads the title of every
  window right before and right after its capture, a native one too: another document leaves the
  id, the owner and the place as they were. A refused or unread title gets no picture
  (`OMITTED_TITLE`), for a read and for the live stream.
- **The last checks have one order**, for a click, a drag, `sky_click`, a key and each
  character: what accessibility answers comes first, since it can wait, then the place of the
  window (`apps_macos.window_changed`), and last whether the call may still act
  (`served_call`, `structured.may_type`), with nothing between that and the event.
- **Launching.** A running app is known by the bundle id of what the launch resolved to, and by
  its name only where one of the two has no id (`apps_macos.is_launched`). One that runs with
  only such windows is not launched again (`ERR_LAUNCH_RUNNING_UNUSABLE`, without the title),
  and one that comes up with only such windows is not said to have none
  (`ERR_LAUNCHED_UNUSABLE`). A miss is looked for once more, since a window that changes its
  desktop between the two lists is in neither.
- **Reading.** Many apps leave such a window out of `AXWindows` (Chrome, Finder, System
  Settings, PowerPoint, Excel) and still answer `AXFocusedWindow` and `AXMainWindow` with it,
  so `snapshot_macos` asks those two by window id. Of several windows there,
  `resolve_app` takes the one an app hands out. An app that hands out none is refused
  (`ERR_OTHER_SPACE_UNREADABLE`), and no other window is read in its place. An app that did not
  answer keeps its own error, so a missing grant and a cold Electron app are handled as on
  the screen. `AXFocusedWindow`, `AXMainWindow` and an element's `AXWindow` get the messaging
  timeout before their first read. `CGWindowListCreateImage` gives a live picture of a native
  window.
- **Acting.** Element actions, `set_value`, typing and keys (with the borrowed key window),
  `app_post` and `sky_click` work as they do for an app behind another one on the same
  desktop. `window_above_target` counts every other window of the app that is on the
  screen or on another Space as above such a target, whatever its layer, since macOS
  promises no order there.
- **A web page there is not redrawn.** Its app counts the page as hidden. Measured with
  Chromium: text, keys, `set_value` and `sky_click` reach the page at once, its picture does
  not change until the window is back on the screen, and its tree comes some seconds late. So
  that picture can show what the tree holds no more, for one a password form that is gone, and
  none is taken, for a read and for the live stream (`Snapshot.page_unseen`). The picture needs
  the window in the list of those on the screen, before the walk and at the end of it
  (`placed`) and on both sides of the capture (`picture_checked`). A page that was off the screen during the walk gets
  none later either: the tree is of that time, and can lack a password field. The header says of
  every window where it was at the end of the walk (`render.OTHER_SPACE_MARK`, which is true of
  a minimized one too). A window that is not in it and a list that cannot be read are
  two answers (`PAGE_OFF_SCREEN`, `PAGE_PLACE_UNKNOWN`), and both withhold it. A browser
  (`snapshot_macos.BROWSER_BUNDLE_IDS`) or an Electron app counts as a page even when the walk
  saw no page root. The read says why (`render.PAGE_ELSEWHERE_NOTE`, `PAGE_UNSEEN_NOTES`),
  whatever the node budget left out. A press by element lands
  there only when the page was on the screen once with the complete mode on: measured in
  Chrome and in Electron, a page switched while it is away keeps its basic tree, drops every
  press, and takes them again once it was drawn, also when it is away again. So the mode is
  turned on without a wait and the press refuses, naming `sky_click`
  (`_REFUSAL_PAGE_NEVER_DRAWN`). A control that reports disabled is refused as such before that,
  and the mode stays as it is.
- **The selected text** is one for the whole app. It is in a read only when the window that owns
  the element it comes from (`AXWindow`) can be told and has no refused title
  (`other_space_macos.owner_may_be_read`).
- **The real pointer is refused** (`ERR_POINTER_OTHER_SPACE`), no pointer motion is drawn,
  and `point_guard_macos.on_screen_windows` stays on-screen only: fed a window elsewhere,
  `point_verdict` would award it a point over what the person has there now. A drawing over
  such a window is refused too (`drawing.OTHER_DESKTOP`), and the desktop agent never takes
  such an app for the one in front of the person.
- **Not covered.** A window an action
  opens there is not named as opened, and when it takes the focus the reply says neither that
  the first one closed nor that it stayed; the next `computer_get_state` reads it, as the app's
  focused window. An app that makes no window while it is launched in the background is not
  helped to one.

`test_computer_use_other_space_macos.py` pins these.

### A hidden or minimized window (macOS)

A person hides an app (Cmd-H) or puts its window in the Dock, and for them it is still open.
`window_state_macos` finds such a window, and the agent works in it as it is where macOS
allows that. Measured on macOS 26 with TextEdit, PowerPoint, Chrome and Electron 44, Finder
in front, each result judged by the document or the page and not by the call's answer:

| | hidden app | minimized window |
|---|---|---|
| tree and values | complete | complete |
| `AXPress`, `AXValue` | arrive | arrive |
| keys | arrive in a text field and a page, lost on a slide | lost |
| `sky_click` | lost | lost |
| picture | none | none |

A lost click or key is answered as a success, so the driver never sends one there.

- **Listing.** `apps_macos.list_apps` adds, after every other app, one whose only windows
  are hidden or minimized (`AppRef.off_screen`, `render.OFF_SCREEN_MARKS`). The candidates
  are the app windows off the screen that belong to the current Space
  (`macos_skylight.on_current_space`), which leaves out the helpers most apps keep on none.
  The app then says itself that it is hidden (`AXHidden`) or that the window is minimized
  (`AXMinimized`); a window that is neither is not listed. An app with another window to
  show is represented by that one. A denied title, from the window list or from
  accessibility, leaves the window out in every state, and nothing is asked of an app the
  target policy refuses. A window without a title counts the titles of all windows of its
  app, the ones off the screen too, by accessibility and by the window list, which can differ
  (`other_space_macos.title_now`). One whose title is in neither makes the answer unknown,
  which is a no, unless macOS says that it is on no Space (`macos_skylight.on_no_space`): an
  app's helper. A hidden app whose window is on another Space reads as hidden,
  and a minimized window of a hidden app as minimized, which is the narrower state.
- **By its name.** A usable window on some desktop is taken first. Else a full name is
  looked for among all windows, hidden, minimized and refused ones included, then among the
  apps without a window, and only then a part of a name. A match that is refused is answered
  with the refusal (`ERR_APP_REFUSED_OFF_SCREEN`), never with another app. An app that has a
  denied window on another desktop is still reached by the window of it that is listed.
- **An app with no window at all** is listed by `computer_list_apps` alone, last
  (`OFF_NO_WINDOW`): an application of its own with a place in the Dock
  (`apps_macos.has_dock_icon`) that answers accessibility and hands out no window. Reading
  one is refused with what opens a window. A launch of it goes ahead. A launch of an app
  whose only window is hidden or minimized and refused is refused too (`runs_unusable`).
- **As it is.** A read, a press, `computer_set_value`, an accessibility action, a scroll
  through accessibility, and keys to a text field or a page of a hidden app leave the
  window where it is.
- **Shown for the work.** `as_it_was` puts the window on the screen for `app_post` and
  `sky_click`, for a drag with `app_post`, for keys to a minimized window or to something
  a hidden app draws itself, and once for the first press on
  a page whose app has not switched its accessibility on yet (`show_now`): the switch takes
  hold of a page only while it is drawn, and lasts when the app is hidden again. It writes
  `AXHidden` or `AXMinimized` false, waits until the window stands still on the screen, and
  writes the old state back when the work has ended. Neither write brings the app forward or
  switches the Space. Nothing is sent when the window does
  not come up, or, for a point, when it comes up in another place than the snapshot read.
  A window out of the Dock takes keys only as the key window, so it is borrowed for a web
  page too.
- **No window is shown for a picture** (`OMITTED_OFF_SCREEN`): most reads ask for one, and
  the window would come up on the person's desktop for each. The reply says so, and that
  the tree is complete. What is refused anyway shows nothing either: `global`
  (`ERR_POINTER_OFF_SCREEN`), a toolkit that takes no such point, a point outside the window
  (each one on the way of a drag),
  a changed element, a drawing.
- **Stop is asked last** (`served_call.check`): right before each native write and press, once
  the window is up and the waits for it and for a page are over.
- **Read before each write.** `AXHidden` false written to an app that is visible brings it
  to the front, so each write is sent only when the state read right before it asks for it.
- **Put back in every case**, after an error and after Stop too, and also when the app
  showed the window by itself: PowerPoint does on Save. When the action closed the window,
  the app is still hidden again, since its other windows came up with that one; of an app
  that quit with it nothing is said. A window counts as closed only when the app named
  all its windows and it is none of them: an app that is busy, or has more than are read, is
  asked again for
  `SHOW_WAIT_SECS`, and then the result says that the window is on the screen. It stays only when its app came to the front meanwhile, or does not say whether it
  did, since the person may have taken it.
- **The result says it**: that the window was shown and is hidden or minimized again, or
  that it is still on the screen and why.
- One call at a time does this, and an app is looked up once the window is back, so that no
  call takes a window from under another or trusts one that is shown for a moment.

Not covered: a window of a kind that was not measured (Catalyst, full screen and hidden); a
gateway that ends while a window is shown leaves it there. `test_computer_use_window_state_macos.py` pins the rest.

### A macOS launch does not ask to come forward

`launch_macos.spawn_detached` passes `-g` to `/usr/bin/open`, which starts the app
without activating it. Without the flag, LaunchServices brings the new app forward. That
moves the user's keyboard focus into it and puts its window over their work, so their
next keystrokes go to an app they did not pick. `-j` (launch hidden) is never used: a click
at a point and a picture would have to show the app first.
`test_computer_use_launch_behind.py` pins the argv.

What the flag does not do:

- **An app may still bring itself forward.** `-g` covers the launch request only. An app
  can activate itself as it finishes starting, and nothing here prevents that.
  Chrome, Electron apps, Safari and Calculator are reported to do so. The launch result says so when the app came to the front within
  `LAUNCH_ACTIVATION_SETTLE_SECS` of its window
  ([When the target comes to the front](#when-the-target-comes-to-the-front)).
- **No result claims that the app opened behind the user's.** `LAUNCH_RESULT` is
  unchanged; only a take is said.
- **A Cmd shortcut right after a launch meets a background app**, unless the app brought
  itself forward. The Cmd shortcut caveat under
  [The ctypes layer](#the-ctypes-layer-four-findings-from-running-real-code) applies:
  a chord that is one of a native app's menu shortcuts goes into the window the call names,
  and macOS may ignore any other, which the result says.
- **An app that waits to be activated before it opens its first window** reports no
  window, through the no-window success
### A Windows launch asks for its window without activation

`launch_windows.spawn_detached` passes `Popen` a `STARTUPINFO` with
`STARTF_USESHOWWINDOW` and `SW_SHOWNOACTIVATE` (4), so a launched program's window
does not take the user's foreground window or keyboard focus by its own request.
`_no_activate_startupinfo` builds it on each call and only on Windows: the class
exists nowhere else, and `Popen` refuses one off Windows. The Windows driver launches
through this function. macOS launches through `/usr/bin/open` and is not changed by it.

The request is narrower than "open behind the user's window", and the three limits
are Windows' own:

- **Only the first `ShowWindow` is covered.** Windows applies the startup show command
  to the program's first `ShowWindow` call. A window it shows later, or one it brings
  forward itself, can still take the foreground.
- **A launcher that hands off is not covered.** A packaged app's stub exits at once
  and the window comes from another process (the 9.9s measurement above), which never
  sees this `STARTUPINFO`.
- **The window still lands on top.** A window shown without activation opens above
  the user's window. Only the foreground and the keyboard focus stay where they were.

So `LAUNCH_RESULT` is unchanged, and no launch result says the app opened behind the
user's window.

### The policy is checked TWICE, and the second one is the real gate

`tools._dispatch` checks the caller's raw string before touching the catalog, and that
alone is not sufficient — **because a name resolves.** A prefix query reaches a different
application than the string that was checked: an operator who denied `notepad` was
bypassed by a request for `note`, since no rule matches `note` and the resolver then
returned Notepad. Verified end to end.

So the same predicate is handed to the driver as `permit=` and re-applied to the
**resolved** identity inside `backend.run_launch`, still before `spawn`. Two properties
make that the right shape rather than a patch:

- it is where the resolved identity first exists AND the last point before a process does,
  and a detached spawn cannot be undone;
- it fixes the defect without narrowing the resolver. Prefix matching is what makes the
  verb usable (`paint` → `mspaint`); the bug was never that a prefix resolves, it was that
  the policy was evaluated against a different string from the one that got launched.

Both checks build their `AppRef` through one helper (`tools._launch_probe`), because if
the two descriptions diverged a rule could fire on one and not the other — which is the
bypass again.

**The resolved check carries every spelling, not just the display name**, which is the
second half of the same defect. A launch is requested by display name (`notepad`) while
the identity the OS reports — and therefore the spelling every other computer-use refusal
prints, and the one an operator copies into `extra_denied_apps` — is `notepad.exe` or
`com.apple.TextEdit`. A check that knew only the display name matched neither, so
`extra_denied_apps: ["notepad.exe"]` let Notepad start and refused it only once it was
running. Each platform's resolver therefore supplies a `LaunchIdentity` (`launch_windows.
target_identity` → the verified executable's basename; `launch_macos.target_identity` →
`CFBundleIdentifier`), and `LaunchIdentity.as_app_ref()` puts both names in the fields
`check_app` reads them from.

The Windows key is the basename of the **resolved** path, never the raw catalog value. An
8.3 short name (present by default on the system volume) otherwise renames the target out of
the operator's rule: an agent-written `App Paths` value naming `…\SOMEVE~1.EXE` resolves and
is accepted — the basename rule compares `basename(realpath(…))` against the key — but
reporting the raw basename hands the policy `SOMEVE~1.EXE`, which `someverylongname.exe` does
not match. A file symlink does the same where one can be created.

`run_launch`'s `identity=` parameter defaults to `None`, and that default degrades to the
display-name-only check, so a driver that omits it silently restores the vulnerability with
nothing going red — measured: deleting it from both drivers left the whole launch suite
green, because every dispatch-level test runs through the fake, which supplies its own.
`test_EVERY_driver_forwards_its_platform_identity_supplier` pins both.

Every one of these checks, and `refuse_launched` below, also receives the call's
allowed-apps identity check (see
[What an allowed-apps entry matches](#what-an-allowed-apps-entry-matches)). The probe and
the resolved identity are anchored as launch targets, so a non-empty `allowed_apps` asks
the driver before anything starts, and the launched window is checked on its own program
file once it exists.

### A hosted app cannot be denied before it starts, only before it is driven

There is a third check — `run_launch`'s `refuse_launched`, applied to the `AppRef` the window
list reports once a window exists — and it covers what the pre-spawn one **structurally
cannot**. A packaged app's window is fronted by `ApplicationFrameHost`, so
`apps_windows._app_ref` publishes the window TITLE as both name and bundle id, because the
broker's image name identifies no application. That title is therefore the only spelling an
operator can write a rule against, and it does not exist until a window does: before the
spawn the catalog offers `store.exe` and nothing else. Measured on a real host,
`extra_denied_apps: ["Microsoft Store"]` matched neither pre-spawn identity.

The residual is stated rather than hidden: **a denied hosted app can be made to start once.**
What the check prevents is the launch reporting success — the driver returns a refusal
instead of an `AppRef`, so nothing snapshots or drives the window, and every subsequent verb
resolves the same title and refuses too. Closing it fully would need a pre-spawn map from
executable to package display name, and no protected source on the measured host enumerates
one (see `launch_windows`' module docstring on `WindowsApps` being unlistable).

**An operator's DENY pattern is matched against the window title too**, not only `name` and
`bundle_id` — `check_app` passes it and `_matches_operator_pattern` takes it as a fourth
argument. Without that, an app reporting its own executable while carrying a different title
(Snipping Tool → `SnippingTool.exe`) could not be denied at all: only the built-in floor read
`title_substrings`, so the operator had no spelling that matched. **The allow-list
deliberately does NOT read it.** A title is chosen by the application, and often by the
document it opened, so allowing on a title would let any app satisfy an allow-list by naming
itself after a permitted one — widening the one control an operator has for narrowing. The
asymmetry is the safe direction: a broadened deny refuses something recoverable, a broadened
allow does not.

Two limits remain, both worth knowing before relying on this:

- **it needs a window.** The no-window branch is a success with no `AppRef`, so there is
  nothing to check — a process that starts and shows nothing within the timeout is reported
  as started, whatever it turns out to be;
- **the pre-spawn check still only knows the catalog's spellings.** `extra_denied_apps:
  ["SnippingTool"]` refuses before any process exists; `["Snipping Tool"]`, with the space
  that only the *window* title carries, refuses after the window appears. Both refuse; they
  differ in whether a process was created first.

That is **one** `AppRef` rather than a check per name, and the allow-list is why: a
non-empty `allowed_apps` refuses any name absent from it, so refusing on each individual
miss would mean an operator who allow-listed one spelling was defeated by the other
failing the same list. Carrying both in one ref gives union-deny and either-matches-allow,
exactly as a running app is already evaluated.

### The denylist check is weaker here, and the spec says so

Every other verb resolves an `AppRef` from the window list first, so `policy.check_app`
sees a bundle id, a process name and a window title. A launch has only the name the
caller typed, so `tools._dispatch` synthesizes an `AppRef` from it. The self-target
rule — the one that keeps the agent out of Kiro Crew's own Settings — matches on name
**substrings**, so it does fire on a name-only ref; a hypothetical denylist entry
naming only a bundle prefix would not. What closes the rest is a **second**
`check_app` after the launch, against the identity the OS actually reported: an app
that got launched still cannot be read or driven.

The residual, stated rather than discovered: this lets the agent start an installed
application the operator did not ask for. That is the same posture as the rest of
computer use once the operator enables it (see [Known
limitations](#known-limitations)) — one opt-in, then the desktop — not a new plane.

## Coordinate clicking, drag and the real-pointer path

Element addressing is the preferred path and stays the default: `AXPress` activates
a control with no pointer at all, needs no pixel measurement, and is what `auto`
picks whenever an `element_index` is present. But some UI has no addressable
element — canvases, maps, timelines, custom-drawn controls — and some gestures have
no accessibility form at all. Hence a coordinate `computer_click` and a
`computer_drag`.

### Multi-point dragging: one `SendInput` call PER POINT

A drag used to send `[move(start), down, move(end)]` — exactly one intermediate
point — so it could express a slider sweep and a range selection but only ever drew a
**straight line**. `steps` (segments, d=1) and `path` (`straight` | `curved`) make a
stroke expressible; `cursor_motion.drag_points` computes the geometry, reusing the
Bezier + perpendicular arc the cosmetic overlay already uses so the drawn gesture and
the drawn cursor cannot diverge.

**On Windows, fidelity depends on the number of `SendInput` CALLS, not on the number
of records submitted.** Measured against MS Paint:

| Submission shape | Result |
|---|---|
| 65 move records in ONE `SendInput` batch | a coarse polyline, visibly flat-topped |
| 65 points as 65 separate `SendInput` calls | a smooth curve |
| the same, with 2ms / 8ms of inter-call sleep | identical to 0ms |

A `WH_MOUSE_LL` hook counted **65 of 65** `WM_MOUSEMOVE` in *every* shape, so nothing
is dropped at the queue. Windows synthesizes `WM_MOUSEMOVE` from queue **state** when
the target's message pump asks, rather than delivering one message per injected event
— so a single batch mutates the cursor position many times before the target samples
it once, while separate calls yield in between. There is deliberately **no sleep**: it
buys nothing measurable and costs wall-clock with the operator's mouse button held
(batched 0.046s, 0ms-paced 0.105s, 8ms-paced 0.656s for the same arc).

This reads as a contradiction of `windows_ffi._send`'s own docstring, which explains
why input is batched, so `test_each_path_POINT_is_its_own_SendInput_call` pins it: the
regression is invisible in code review because it produces a drag that still works and
no longer draws.

**macOS keeps its own interpolation for a default request.** `macos_ffi` already
synthesizes `DRAG_STEPS` (6) intermediate `MouseDragged` events, tuned live against
TextEdit — which needed them before it registered a selection at all. So the driver
passes a path only when the caller actually asked for one (`steps > 1` or a non-default
`path`); handing the FFI a two-point path unconditionally would have silently stopped
every existing macOS drag being recognised as a drag.

**Confinement covers every point a drag posts.** Two authorized endpoints do not
authorize the motion between them, even on a straight chord. The dragged events go to
the window that took the press (the routing the point guard's held-button refusal rests
on), but the pointer crosses whatever is under each point with the button down, and a
drag-and-drop session the gesture starts shows itself to each destination it crosses: a
window above the middle of the chord, or the Dock strip inside the app's own rectangle,
which magnifies and spring-loads under a drag. A `curved` path also bows away from the
chord by up to `CURVE_AMOUNT_MAX` (110px), so a stroke between two authorized points
near a window edge can travel *with the button held* over the window beside it. So both
drivers confine **every** point they post, macOS's default `DRAG_STEPS` interpolation
included. On macOS `macos_ffi.drag_path` is the one owner of that list (the press, each
motion point, the release): the driver passes it to one `apps_macos.point_verdict` call
over one window-list snapshot, read again once accessibility has answered at every
point, and `post_mouse_drag_global` posts the same list.

### Image pixels to screen points

`SCREENSHOT_NOTE` says that coordinates come from an element's own frame. That is the
right rule and it is unusable for the surface that most needs pixels: a canvas, a map
or a chart is a single element (or none), so no frame names the point the model wants
*inside* it. Without a conversion, "click the middle of that shape" is inexpressible,
which is what made drawing impossible rather than merely awkward.

`render._render_scale_note` therefore publishes the scale next to the image size, and
the arithmetic after the rule:

```
  (800x450 jpeg, 24.2 KB, 0.500x the window's 1600x900) Open it only if the tree is not enough. Take coordinates from an element's frame; on a canvas, map or chart: screen_x = 200 + image_x / 0.500, screen_y = 100 + image_y / 0.500.
```

The scale is the image's size against the window's as the origin line above it prints
it, so a capture at the window's size reads `1.000x` and a Retina capture of a small
window `2.000x`; no word says "downscaled", which was false for both. The whole note
is two lines, about 250 characters after the path, where it was about 690: it repeats
in the history of every later request. It names no read tool, since the tool's name
depends on the harness. Pinned by `TestTheScreenshotNote` in
`test_computer_use_drag_path.py`.

Stated as a recipe rather than a bare ratio, because a model handed "scale 0.66" still
has to be told which direction to apply it and that the window origin is added
afterwards — getting either backwards puts the click on the wrong half of the screen.
Three decimals, because a rounded 0.66 against a 1920px window is a ~7px error at the
far edge. One scale rather than one per axis: the encoder preserves aspect ratio (it
scales by the long edge), and the ratio is taken from the WIDTH because a window's
height includes its title bar while there is no such ambiguity horizontally.

Emitted **only** when the window bounds, the encoded width and the window width are
all present and positive. A wrong conversion is worse than none: a model applying a
bad ratio clicks confidently in the wrong place, where a model given nothing falls
back to an element frame. A secure window publishes neither the image nor the
conversion — otherwise the suppression would leak the geometry it was suppressing.

**A point is aimed from the window as the session last read it.** The recipe adds the
window's origin, so a point converted from a screenshot names the right control only
while the window stays at that origin and size. On a backend that sets
`binds_points_to_snapshot` (the native macOS and Windows drivers), the dispatcher
calls `service.check_point_frame` for every click at x/y and every drag, after
`point_click` and before anything is drawn or sent. The session must hold an
unexpired snapshot of the window (none, or an expired one, refuses with the ordinary
state text, `ERR_NO_STATE` or `ERR_STALE_STATE`), and `floors.check_window_unmoved`
compares the rect it recorded with the backend's live `window_bounds`: any side more
than `floors.WINDOW_MOVE_TOLERANCE` (1 point) apart refuses as `ERR_WINDOW_MOVED`,
and an unknown rect, live or recorded, refuses as `ERR_WINDOW_FRAME_UNKNOWN`. When the
live rect is the unknown one and the backend says why (`window_bounds_refusal`), its
reason is the refusal instead: the macOS driver names an app-modal dialog, which never
reports a rect, and sends the model to `element_index` (see "An app-modal dialog is the
app's window" under
[The ctypes layer](#the-ctypes-layer-four-findings-from-running-real-code)). A fresh
`computer_get_state` records the new rect, so the same gesture then goes through. The
tolerance is there because macOS reads the two rects from two sources (the snapshot's
from the window's accessibility element, the live one from the window list by window
id, checked against the pid), which may round apart.

That first call is an early refusal. The one that decides runs in `service._aimed`,
which `service.click` and `service.drag` enter for every coordinate verb and route:
it takes the pointer lane when the gesture moves the real pointer, then runs
`check_point_frame` and the bounds floor (`_confine`, for a backend that does not
confine points natively) against the session's snapshot and the window as they are
then, then lets the driver send. A gesture that waited for another session's is
therefore refused when the window moved, closed or outlived its snapshot during the
wait, and no wait sits between these checks and the driver call. A point `point_click`
resolved to a control (`ClickRequest.resolved_from`) is checked there too, after the
drift walk: `point_click` compares the rects itself, exactly, before that walk. An
element click carries no screen point and is left to the drift check. Linux and the
fake leave the flag off and keep today's behaviour. Pinned by
`test_computer_use_point_frame.py`.

The driver's own checks run inside that call, and each driver orders them so that no
wait follows the last of them. Where an event is sent at a screen point, those last
reads ask the window server or the OS, never an app:

- **macOS `global`.** `point_verdict` reads the window list, asks accessibility at every
  point the gesture posts (a call into the app under the point, which can take
  seconds), then reads the window list and the button state again: each point must
  still be awarded to the same window at the same bounds, or it refuses (a window that
  moved, resized or was covered meanwhile). Then the post. Pinned by
  `test_computer_use_point_guard_macos.py`.
- **macOS `app_post`.** The window rect, then the toolkit read (up to
  `pointer_toolkit_macos.READ_BUDGET_SECS`), then the rect again, refused as
  `floors.ERR_WINDOW_MOVED` when it changed, then the app's own windows above the
  target. Then the post.
- **macOS `sky_click`.** The window rect, from which the window-local point is derived,
  then the toolkit read. `macos_skylight.sky_click` then waits at most
  3 s for its dispatch lock, which another session's `sky_click` holds for its whole recipe
  and a keyboard call for its whole borrow, re-checks the window
  id against the pid, flips the synthetic focus and lets it settle, and reads the rect
  again right before its first event: any difference refuses with no mouse event sent
  and the focus released (`_REFUSAL_WINDOW_MOVED`). Both macOS routes are pinned by
  `test_computer_use_app_post_confine_macos.py`.
- **Windows `global`.** `hwnd_owns_point` at every point, then `SendInput`, in one DPI
  scope.
- **Windows press of a resolved point.** `hwnd_owns_point`, the UI Automation lookup of
  the element, its live `IsEnabled` read, then `point_hit_windows.confirm` runs the hit
  test once more, the last read before the pattern runs. The pattern acts on that
  element, not at a screen point, so the hit test that names it is the check that
  decides. Pinned by `test_computer_use_windows_point_click.py`.

A drag's points are all checked before its press, and its motion is then posted as one
gesture. The agent cursor's glide is scheduled before `service.click` or `service.drag`
is called, so a gesture refused after the lane wait may already have drawn it.

### The click methods

| Method | Delivery | Moves the cursor? | Buttons | Needs |
|---|---|---|---|---|
| `accessibility` | `AXUIElementPerformAction(elem, "AXPress")` + the ladder, then the enclosing control; a single left click on a row or cell that offers no `AXPress` writes `AXSelected` instead (see "The macOS row selection") | no | left (press ladder), right (`AXShowMenu` only) | `element_index` |
| `app_post` | `CGEventCreateMouseEvent` + `CGEventPostToPid` | **no** (verified live: the prototype's cursor position was identical before and after) | all | `x`+`y` inside the target window, an app not built with Tk, VCL or Quartz GDK |
| `sky_click` | private SkyLight recipe (see below) | **no** | **left only** | `x`+`y` inside the target window, a resolved window id, an app not built with Tk, VCL or Quartz GDK |
| `global` | `CGWarpMouseCursorPosition` + `CGEventPost(kCGHIDEventTap)` | **YES** | all | `x`+`y`, and the model must NAME the method |
| `auto` (default) | resolves to `accessibility` when an index was given, else `app_post` | no | all | — |

An ok left `app_post` click of one or two clicks on an app not known to be in front says
that some apps ignore it there and names `sky_click` (`macos_driver_texts._POSTED_BEHIND`).

**`auto` never resolves to `global` or to `sky_click`.** That is an invariant with
tests, not a preference: an implicit resolution onto the pointer-warping path would
let a model take the operator's mouse without ever naming the method, and an implicit
resolution onto the private path would put undocumented ABI on the default route of a
click, which has public ones. The keyboard verbs have no method to name and do use the
private module by default, for a native app that is not in front
([typing there](#the-ctypes-layer-four-findings-from-running-real-code)).

**`sky_click` is left-button only, and a non-left request is REFUSED rather than
downgraded** (`ERR_SKY_CLICK_BUTTON`, gated at the chokepoint by
`policy.check_method_button` and re-checked inside `macos_skylight`). The recipe was
reverse-engineered for a left click and the button number is one field among nine, so
a right-click variant would be invented rather than observed. Downgrading was the
actual bug an earlier revision shipped: the recipe took no button at all and built
left-button codes unconditionally, so a right-click request silently *activated the
control* instead of opening its context menu — on a background window the operator
cannot see. Same reasoning as `AX_MENU_LADDER` never falling back to `AXPress`:
performing a different gesture than the one requested is worse than performing none.

### `sky_click` — the private path, and why it IS shipped

`sky_click` clicks a window that is **behind other windows**, without raising it and
without moving the pointer. It is the only method built on undocumented Apple ABI,
and an earlier revision of this feature deliberately did NOT port it on the grounds
that a shipped product should not depend on an API Apple can remove.

**What reversed that.** The gap is real and reachable: a canvas window covered by
another app's overlay cannot be clicked by ANY public method. `accessibility` needs
an addressable element (a canvas has none), and `app_post` is delivered to the app
but ignored by Chromium- and Catalyst-based renderers, which hit-test against the
window server's idea of what is in front. Hit in practice on a Freeform canvas behind
a Zoom annotation overlay: every public method refused or silently did nothing.

**How the trade is contained**, rather than accepted wholesale:

- the symbol declarations and event recipe come from prior permissively-licensed
  open-source reverse-engineering work, attributed in `NOTICE` rather than in code
  comments (no third-party code is copied — the implementation is independent);
- each private Apple symbol is bound in ONE file, so a macOS point release that
  changes a byte offset or drops a symbol has one review boundary. The SkyLight
  framework and its recipe live in `macos_skylight.py`, the only module that loads a
  private framework. `macos_ffi.py` and its owners load none, which keeps them
  reviewable against Apple's documentation. Their two private-but-stable lookups,
  `_AXUIElementGetWindow` and libproc's `responsibility_get_pid_responsible_for_pid`,
  are optional rows of `_OPTIONAL_FN_SPECS` in `macos_ffi_bind.py`, each with a
  documented fallback, and their callers read the bound function through that file's
  `ax_get_window_function()` (`macos_ffi_ax.py`) and `responsible_pid_function()`
  (`macos_ffi_window.py`). Their one private dictionary key, the session dictionary's
  `CGSSessionScreenIsLocked`, is held and read in `macos_ffi_window.py` alone, and its
  absence reads as unlocked.
  `test_computer_use_skylight.py` pins each private symbol to its one file. It reads
  the code of every module in the computer-use package. Comments, docstrings and
  `if TYPE_CHECKING:` blocks are skipped, because they never run. A second file fails
  when it spells a symbol as a string or a name, or reads a name of the owner that
  holds one (`_SYM_POST_TO_PID`, `_SKYLIGHT_PATH`, `_OPTIONAL_FN_SPECS`). Two
  collectors find those names, and no list of them is kept by hand. One reads the
  owner's code in every branch, for each assignment and each table grown in place
  (`_ROWS.append(...)`). The other reads the owner's values once it is imported, so
  however a table was built is one rule. In each owner the two must find the same
  names, and at least one, so neither can go blind unseen. An owner name only one of
  them sees, such as an attribute of an object or a table filled in a branch for
  another platform, fails until it is bound in one plain statement. A new holder in
  an owner needs no edit to the test. The test also fails on a private symbol
  the map does not hold, found three ways: a string or name with a private export's
  shape anywhere in the package, a symbol the SkyLight bind pass loads, or a new
  optional row. A private shape is an Apple-prefixed C name behind leading
  underscores (`__CFRunLoopRun`), a `CGS` or `SL` export, or a selector behind a
  leading underscore (`_setFoo:`, `_setFoo_`, `_windowNumber`). A Python class name
  is CamelCase too, so a private class with an Apple prefix (`_CGEventTap`) has that
  shape and is renamed rather than mapped. A one-word, lower-case selector has a
  Python name's shape when it takes no argument (`_close`, like `_lock`) or is spelled
  the pyobjc way (`_close_`, like ctypes' `_fields_`). A symbol assembled from pieces
  at run time, or put in an owner's table by a function that runs after the import,
  is beyond both collectors. Review has to catch those;
- it **fails closed with a readable refusal.** `available()` reports which symbols
  are missing, and every entry point refuses in prose naming `app_post`. A future
  macOS that drops `SLEventPostToPid` costs the model one clear refusal, never a
  crash and never a mis-delivered click;
- the click is reachable **only by name.** `auto` never resolves onto it, exactly as with
  `global`. **The keyboard verbs are the exception to the rule that a model which did not
  ask for the private path never gets one.** They borrow a key window without being named,
  because their arguments are frozen and hold no method, every public route damages the
  text, and a second try comes after the damage. What contains it: this one module, records
  to the target process alone, given back inside the call, an audit record for each borrow,
  and the public post where a symbol is missing. Without the `key_window` call in
  `type_text_macos.aimed` the verbs are back on the public route alone;
- the **byte layout and event order are pinned by tests**, because they are the parts
  an edit can change without a linter or type checker noticing, and the failure mode
  is not an exception: it is a click delivered to the wrong window. The primer
  down/up pair at `(-1, -1)` is asserted present for the same reason — it is what
  routes the real click to the target rather than to whatever is frontmost.

Note the shape other shipped implementations of this technique have converged on: at
least one isolates the private surface in a **separate signed helper process** it can
update or revoke independently of the main binary. Quarantining to a module is the
same instinct one level less strict — worth revisiting if this surface grows, since a
process boundary also bounds a crash, not just a review.

### Audit

Every pointer-moving action emits a SEL record naming the METHOD —
`gate.audit_pointer_move`, `tool_kind="computer_use_pointer"`, with
`resources="click_method=<method> app=<label>"`, on the allow path as
well as the deny path, and *in addition to* the ordinary `tool_invocation`
record. The generic record cannot answer "did the agent ever take control of my
mouse?" because a pointer-moving click is indistinguishable from an `AXPress` in it,
and that is the one question this path exists to keep answerable.

### A macOS press is never posted before its release exists

`CGEventCreateMouseEvent`, `CGEventCreateKeyboardEvent` and
`CGEventCreateScrollWheelEvent` return NULL when an event cannot be built. Skipping a
NULL up after its down went out leaves a button held, and on the `global` path that
button is the operator's own mouse. So every macOS gesture builds all of its events
before it posts the first one (`macos_ffi._built`): a click or multi-click, a drag, a
key press, each typed character, and the `sky_click` recipe. A wheel scroll is one
event, and a NULL one refuses the scroll instead of reporting a wheel scroll that was
never sent.

- A click, a drag, a key press, a wheel scroll and `sky_click` are each one gesture,
  so one NULL refuses the call before anything is sent, and the `global` paths have
  not warped the pointer yet. A missing motion event refuses too, because a drag with
  a hole in its path draws a different stroke.
- `sky_click` builds and stamps its whole recipe (`macos_skylight._built_recipe`)
  before it flips the target window's synthetic focus, so a NULL event or a stamp that
  raises refuses the click before the window server is sent an activation record or a
  mouse event.
- Typing is one gesture per character, so it is the one call that can stop part way.
  It stops on a character boundary, and every refusal after the first character says
  how many characters were typed, so the model types only the rest: a NULL key event
  (`_ERR_TEXT_CUT_SHORT`) and a key-down that could not be posted (`_ERR_TEXT_NOT_SENT`)
  both mean the character was not sent, and a key-up that could not be posted
  (`_ERR_TEXT_KEY_HELD`) means it may have been typed. That last one asks nobody to
  press a key: every typed character is built on keycode 0, the A key, so pressing it
  would type into whatever window the user has focused. The Windows driver reports a
  short `SendInput` accept the same way (`windows_driver._ERR_TEXT_SHORT`). A character
  that cannot be encoded still refuses before anything is typed, because the whole
  string is encoded first.
- `macos_ffi._post_built` posts the plan's last event, which is always a release, as
  part of a gesture that runs to the end, and from a `finally` when the gesture stops
  part way while a press is out. Each plan step says what it does to the held control
  (press, release, or neither for a move), so a multi-click stopped right after an up,
  or a gesture whose first event never went out, posts no lone release. An event
  counts as sent once its deliver call returns, and every deliver raises only before
  its event is posted. A release that raises while its press is out fails the call,
  and the reason names the held control (the mouse button, or the key the model asked
  for) and says the gesture may have landed. On a `global` gesture the press reached
  the system-wide tap, so the reason (`_ERR_GLOBAL_RELEASE_NOT_POSTED`) asks for the
  button to be pressed and released. An app-scoped post reached only the target app,
  so its reason (`_ERR_RELEASE_NOT_POSTED`) says the user's own mouse and keyboard are
  not held and asks nobody to press anything: their press would land in the app they
  are using, where a chord such as `cmd+w` acts, and the model's would send the
  gesture again.
- Building early changes no timing. `CGEventGetTimestamp` reads 0 on a freshly built
  event, and the pacing sleeps still run between posts. The `global` drag warps the
  pointer onto each event's point immediately before posting that event.
- `_built` releases every event it holds when the gesture ends. An event whose setter
  raises before the builder returns it (`_key_event`, `_mouse_event`, the `sky_click`
  builder) is released by that builder, since nothing else holds it yet.
- Each refusal has a row in the computer-use skill's `references/refusals.md` saying
  what the model does next.

`test_computer_use_macos_release.py` pins each path.

### Pointer and focus after an action (every driver)

Some actions leave the operator's desktop changed: the real pointer, the window in
front, or keyboard focus. The rule is the same for every driver.

- **What a driver borrows for its own route goes back in the same call.** Today that
  is the synthetic focus of `sky_click` and of the macOS keyboard verbs
  (`macos_skylight.key_window`), released in a `finally` on a best-effort basis: a
  failed release never fails a click that already landed. Nothing is given back
  after the call returns.
- **Disclosed state stays where the action put it.** That is the real pointer after a
  model-named `global` click or drag, the window that gesture brought to the front
  with its keyboard focus, and keyboard focus after an element-addressed
  `type_text` or `press_key` that took it. On Windows those always take it, since
  `SendInput` has no per-process route, and so does the native Linux driver's
  XTEST route, since X11 sends keys only to the focused window. On macOS they take
  it only when the target app is frontmost: `AXFocused` in a background app moves
  that app's own focus and not the operator's. The native Linux driver also takes
  it on an element-addressed left click on a text field, on every route (`x`, `wx`
  and `wa`): AT-SPI has no press for a text field, so the click calls `GrabFocus`,
  and GTK 3 also raises and activates the field's window. A right click asks for
  the field's menu instead and a middle click is refused, so neither takes focus
  this way. That press is disclosed the
  same way, per call through `DriverResult.took_focus`: `NOTE_FOCUS_TAKEN` once a
  fresh read shows the field focused, `NOTE_FOCUS_MAY_HAVE_MOVED` on the refusal
  when it does not.
- **A take by the target is said every time the call sees it.** An app can bring
  itself to the front while it handles an action, or as it finishes starting, and
  the operator's keystrokes then go to it. That state stays too, and nothing gives
  it back after the call returns. See
  [When the target comes to the front](#when-the-target-comes-to-the-front).

Nothing gives disclosed state back. Putting the pointer back would close the hover UI
that `global` exists to reach before the refresh walk can show it. Giving focus back
after each keyboard call would close an in-page suggestion list or an inline editor
between `type_text` and the `press_key` that picks from it, and on Windows the tail
of the keystrokes could reach the operator's own window without an input drain.

So the result says it, from one place. `service._act` adds `NOTE_POINTER_MOVED` to
an ok result whose request `moves_pointer` and to a refusal whose driver set
`DriverResult.moved_pointer`, and a focus note to any result whose driver set
`DriverResult.took_focus`, a refusal included: `NOTE_FOCUS_TAKEN` for `True`,
`NOTE_FOCUS_MAY_HAVE_MOVED` for `None`. The strings live in `types.py` (the front-take
note in `focus_guard.py`), and no driver
writes pointer or focus wording of its own (`test_computer_use_pointer_focus_notes.py`
checks every driver module and the shipped fake). The focus notes name the app, never
the element, because the note goes on every key that took focus and Tab, Return or
Escape moves focus on by itself.

A keyboard verb sets `took_focus` on a refusal that came after its focus write,
because the keystrokes it did not send did not give the focus back: Windows
`type_text` whose input queue accepted only part of the text, a Windows chord it
cannot synthesize (one holding `fn`), or macOS text holding a character that cannot
be typed. The Windows refusal for an element that accepted `SetFocus` but does not
hold the focus afterwards reports `None`: the provider may have handed the focus to a
child or a dialog of the app, and Windows keyboard focus is the operator's. A refusal
before the request, or one whose `SetFocus` failed, reports `False`. The native Linux
driver reports `None` for every refusal after it asked the X server for focus and
before it saw the focus hold, and `True` after; its click on a text field, which asks
AT-SPI for the focus, reports the same.

A pointer gesture refused before it is sent moved nothing and gets no
pointer note. One the system accepted only part of gets it when the driver can count
that the accepted part moved the pointer: the Windows driver raises
`PartialPointerGesture` from `windows_ffi`, whose `pointer_moved` the shared `_guarded`
(`backend.run_guarded`) maps onto `moved_pointer`. A click counts it from the
accepted prefix, since the move is record 0. A drag gets it once its press batch's
move went out. A drag Windows accepted none of moved nothing, so it raises
`ComputerUseUnsupported` and gets no note. A drag whose press went out releases at the
last point the pointer reached, which is `end` only when the whole path went out (the
short-count rule in [The Windows driver](#the-windows-driver)). A refusal raised part
way through, a rejected release or a travel point that cannot be normalized, is a
`PartialPointerGesture` too.
It keeps its own message, and `pointer_moved` is set once a move landed: any record
of the click's batch, whose move is record 0, or any record of the drag, whose press,
travel calls and aimed release attempts each start with a move. The macOS
`global` click and drag refuse after the move in one case: a release that cannot be
posted while its press is out, which comes after the warp and the press went out to
the system-wide tap. `macos_ffi._post_moving` raises it as a `PartialPointerGesture`
with `pointer_moved` set and the release's own message. Every other macOS refusal
comes before the warp (an event it could not build) and moved nothing. Pinned by
`test_computer_use_macos_release.py::test_a_global_gesture_whose_release_cannot_be_posted_says_the_pointer_moved`.
The native Linux `global` click and drag set `moved_pointer` on a refusal that comes
after their first XTEST motion was sent, such as a release the server never showed
or a lost connection: `x11_input.xtest_click` and `xtest_drag` call their `moved`
hook right after that motion, and `linux_driver_keys._Moves` reports it on the
result. A refusal before it, such as a grab another client holds, moved nothing.
Pinned by
`test_computer_use_x11_release_settle.py::test_a_refused_global_gesture_after_its_motion_says_the_pointer_moved`.

The notes survive a failed refresh. When the walk after an action (or after a launch)
fails, `tools._refreshed` keeps the action's line with its notes and its Effect line,
puts `REFRESH_UNAVAILABLE` with the reason where the tree would be, and drops the
pre-action cache so the next indexed call needs a fresh `computer_get_state`. An `Error:` there
would tell the model that an action which happened did not, and a retried `global`
click is a second real click; a `global` click that closes a window, or reaches a
menu-bar extra or a Dock item, leaves nothing to walk. The reason quotes the desktop,
so `_shape_desktop_sentence` puts it through the same ceiling and redaction a refusal
sentence gets.

On macOS, "is the target frontmost" has one answer, `apps_macos.is_frontmost`: the
app's own `AXFrontmost`, or `None` when that cannot be read (any AX error, including
`kAXErrorCannotComplete` from a busy app past the 2 s messaging timeout, a missing or
non-boolean value, or an exception). Without the Accessibility grant it is `None`
with no accessibility request: its application element is `macos_ffi.AX_NOT_GRANTED`
(see "Permission probes are ADVISORY, never a gate"). It never reads the window
order, because the owner of the front layer-0 window is not always the active app. Click the desktop and
Finder becomes active with no normal window, so the last app's window stays first in
the list; Cmd-Tab to an app whose windows are all closed does the same. The other way
round, an active app can show a window owned by another process, such as a sandboxed
open panel. The operator's keystrokes and the Cmd shortcut routing both follow the
active app. The focus flag, the Cmd shortcut caveat and `sky_click`'s synthetic-focus
skip all ask it, and `None` never folds into either answer because each reader has
its own safe side. `sky_click` skips the synthetic focus, since its release would take
real focus from an app that may be the operator's; a background click it leaves
unnoticed shows in the refreshed tree. The keyboard verbs report `took_focus=None`, a
possible take. The Cmd caveat fires and says the app may not be frontmost, and the
menu-shortcut check reads the app as not frontmost. The keyboard verbs ask at most once, so one reply cannot say the app is in the background
and also that the key took the operator's focus. A Cmd chord asks before anything is
sent, because the answer chooses its route, and that one answer also serves its caveat
and its focus flag. Every other keyboard call asks after the call that posts the
keystrokes returns or refuses. A plain key with no element asks nothing.

The operator's record of a pointer move is `audit_pointer_move` (above), and of a
keyboard focus take `gate.audit_focus_take`: `tool_kind="computer_use_focus"`, with
`resources="focus=taken cause=action outcome=left app=<label>"` for `took_focus`
`True` and `focus=possible` for `None`, and no record for `False`. `cause` is
`action`, or `launch` for a take seen during a launch's settle, and `outcome` is
`left`, since nothing gives the focus back. The model's note and the operator's record
come from the same flag: `service._act` returns an `ActionDetail` (the confirmation
text, a `str`) or raises an `ActionRefused` (a `ComputerUseError`), each carrying
the driver's flag as `focus_take`, and `tools._run` records the take from it after
the driver call returns or refuses. A refused call is recorded too, since the
keystrokes it did not send did not give the focus back. Pinned by
`test_computer_use_focus_take_audit.py`.

#### When the target comes to the front

An app can bring itself to the front while it handles an action that asked for no
foreground (a press that opens a window, a browser that activates on a page event),
or as it finishes starting after a launch that asked for none. `focus_guard.py` holds
the rule for seeing that and does no I/O; each backend supplies the probe,
`ComputerUseBackend.frontmost(app)`, which must never raise. The default answers
`None`. The macOS driver answers from `apps_macos.is_frontmost`, the package's one
frontmost probe, so the keyboard verbs' focus flag, the Cmd caveat and this read
cannot disagree in one reply. The Windows driver answers whether
`windows_foreground.foreground_root()`, the `GA_ROOT` ancestor of
`GetForegroundWindow()`, is the target's `AppRef.window_id`: a window, never a pid,
since one broker process fronts many packaged apps. A ref with no handle, and a
NULL foreground or root, read `None`. The native Linux driver keeps the default, so
on it nothing below is said.

- **Identity is positive.** A take is the target reading `False` before and `True`
  after (`focus_guard.took_front`). Another app coming forward is not this call's
  take and is never named.
- **When it reads.** For a mutating verb, `tools._run` reads `svc.frontmost(target)`
  once before the driver call, and `service.front_take` reads it again after
  `POST_ACTION_SETTLE_SECS` and before the refresh walk, so no sleep is added. A
  launch is read when its window appears and then on each `LAUNCH_POLL_INTERVAL_SECS`
  poll through `focus_guard.LAUNCH_ACTIVATION_SETTLE_SECS` (0.5 s), stopping at the
  first `True` (`focus_guard.watch_launch`). A launch with no window and a read verb
  are not read after. A refusal is read after the same settle only when the driver
  gave it (`ActionRefused`, so the driver ran), by `service.refused_take`, and its
  take is recorded with `cause=action`; a refusal from before the driver ran sent
  nothing and is not read.
- **When it applies.** Only when the target was behind at the start: a target
  already in front is the operator's own state or a disclosed result. A take the
  driver already reported (`took_focus` `True`) is not read again, so one take is
  said once.
- **Unknown claims nothing.** A `None` on either read, or a probe that raises
  (`service.frontmost` turns that into `None`), turns the guard off for that call.
- **What it says.** `service` adds `focus_guard.NOTE_CAME_TO_FRONT`, which names
  only the target, as "this app", after the result's other notes and ahead of its
  Effect line, which stays last, and carries the take on the `ActionDetail` with
  `focus_take=True` and its cause, so the audit record above says `focus=taken` with
  `cause=action` or `cause=launch`.
- **The cause is the call's own.** No input read relabels a take as the user's. On a
  Windows test host, the session's last-input tick (GetLastInputInfo) moved inside
  about half of the element presses made while a user typed in another window, with no
  input from the call, and it moves for any typing in the session, so a user who types
  during a call would make every take read as theirs. On macOS a keystroke posted to a
  pid resets the HID idle counter, so the call's own keys and the user's look the
  same.
- **Nothing gives it back.** The background-operation RFC's two give-back rows (macOS,
  and Windows when the user is idle) drop out on their measurements. The macOS row
  needed input reads that the call's own posted keys leave alone, and they do not. The
  Windows row tries only once the session has been idle for the foreground lock
  timeout, which read 2147483647 ms on the test host, so it would never run; there,
  one SetForegroundWindow call from a background process did bring the user's window
  back. A take stays `left`, and the result says so.

Pinned by `test_computer_use_front_take.py`.

### An action that opens or closes a window

The refresh walks only the window the action addressed, so two outcomes did not show.
An action that closed that window (OK, Save or Cancel in a dialog, a close shortcut) got
`REFRESH_UNAVAILABLE`, whose reason names a window that is no longer on screen. An
action that opened another window of the app (a dialog, an inspector, a second
document) got the old window's tree, as if nothing happened. Measured on Windows:
`ctrl+s` in Notepad opened Save As and the reply showed only `*Untitled - Notepad`;
Cancel in Save As answered "unavailable. ... The refresh walk failed: the window for
'notepad.exe' is no longer on screen".

`tools._run` reads the app's windows before the action and again after the settle
(`ComputerUseBackend.app_windows` through `window_change.read`, which never raises), and
`window_change.compare` says what changed:

- **Closed.** The window acted on was listed before and is not listed after. `<tree>` is
  `WINDOW_CLOSED`: the window is no longer on screen, the action closed, minimized or hid
  it, the line above did happen, and `computer_get_state` reads what the app shows now.
  No refresh walk runs, and the window's cached state is dropped for the session, as
  after a failed walk. The reply has no `Error:`, so the SEL row records completed.
- **Opened.** Each window listed after whose id was not listed before is named on its
  own line after `<detail>` (`NEW_WINDOW`), at most `MAX_NAMED` by title and the rest
  counted, `in front of` or `behind` the window acted on, then `NOT_READ`: the tree
  below is still the window acted on. The new window is not walked, so none of its
  content, values or pixels is read and the secure floor has nothing to apply to. A
  window `policy.check_app` refuses is not named, as `computer_list_apps` leaves it out.
  A title is collapsed to one line (so it cannot add a line to the reply), clipped at
  `TITLE_LIMIT`, and redacted with `<detail>`. The lines follow `<detail>`'s pointer and
  focus notes and its Effect line.
- **Unknown.** A backend that does not list windows (the default answers `ok=False`, and
  the native Linux driver and the fake keep it), a read that
  fails, a window with no id and a window not listed before compare nothing, and the
  reply is as it was. With no first read there is no second. A refused action keeps its
  refusal and reads no second list.

Whose windows they are is the backend's answer. On Windows, `apps_windows.windows_of`
keeps the on-screen windows of the same program, never of the same pid: a window
anchored on its program file matches another on the same reported file, and a hosted
window, whose only identity is its title, matches only a hosted window of that title in
the same process, so a Settings action never names another packaged app's window under
`ApplicationFrameHost`. The window acted on is listed while it is on screen, whatever its
title says now. The order is `list_apps`' front to back, and that list leaves out
minimized and cloaked windows, which is why the closed words include minimized or hid.
On macOS, `snapshot_macos.app_windows` reads the pid's own `AXWindows` inside an
`ax_read_scope`, with each window's `_AXUIElementGetWindow` id. Which windows exist is
AX's answer, because the CoreGraphics list keeps naming a closed window for about
255 ms, longer than the settle. The order is the CoreGraphics on-screen list's, front to
back: an AX window that list does not show (minimized, on another Space) is left out,
except the window acted on, which is kept last. One on another Space that `AXWindows`
leaves out is looked for as the app's focused or main window before it reads as closed. It answers unknown on an AX error, a
timed-out read, a list as long as `MAX_WINDOWS_TO_INSPECT`, or no window id; an empty
list is an app with no window. Panels another process draws for the app (the system open
and save panels) are not the pid's windows, so they are neither named nor counted. That
gap is recorded, not closed.

The cost is two window reads per mutating action on macOS and Windows: an AX window
list and one CoreGraphics list on macOS, one top-level window enumeration on Windows. No
request is saved, since the model still reads a new window with `computer_get_state`.
Pinned by `test_computer_use_window_change.py`.

**A window held by its dialog is named on Windows.** A modal dialog of the app (Save As,
a message box) disables the window that owns it until it closes, and the Windows walk
leaves the dialog out ([the walk reads only the window it
names](#the-windows-walk-reads-only-the-window-it-names)), so a tree alone showed a
window whose clicks are refused. Measured on Windows Server 2025: with Save As open, a
click by index on Notepad's editor and one on a WinForms form's button behind its message
box answered `0x80040200` (disabled), while `computer_type_text` by index still wrote
Notepad's editor through `ValuePattern`. On `computer_get_state` (`window_change.held_notes`,
a note that does not mark the screenshot withheld) and after a mutating action
(`with_named`), `window_change.blocker` asks the backend (`ComputerUseBackend.blocking_window`,
whose default answers unknown) and `blocked_line` adds `BLOCKED_BY`: the dialog's title,
that a click on the window is refused until it closes, and that `computer_get_state`
with the title as app reads the dialog. The dialog is named, never read, and the target
is not switched: accepting an owned window as a target stays open (#39766). A dialog
`policy.check_app` refuses is not named, the window itself never is, the title is one
line, clipped and redacted, and an action that opened the dialog names it once, as a new
window. On Windows `apps_windows.blocking_window` answers when the target's window
carries `WS_DISABLED`: the first window `list_apps` lists of the same pid whose
`GA_ROOTOWNER` is the target and that is enabled itself, the front one of a chain of
dialogs. A read that fails answers unknown, and every other backend answers unknown, so
the reply is as it was. The cost is one window style read per `computer_get_state` and
per mutating action, and one window enumeration only while the window is disabled.
Pinned by `test_computer_use_window_change.py::TestADialogThatHoldsTheInputIsNamed`
and `::TestWindowsFindsTheDialogThatHoldsTheInput`.

How long a new window takes to appear decides whether it is named. On Windows Server
2025, Notepad's Save As was on the window list 110 to 115 ms after `ctrl+s` in 99 of 100
presses, inside the settle, and each of those replies named it. The first press after
Notepad started drew it at 420 ms, after the second list, and that reply did not name
it; the next `computer_get_state` read the dialog. No longer wait is added for a window
still opening: one late window in 100 does not pay for a wait on every action.

### A refresh that lists only the changed rows

`refresh_diff.REPLACED` heads a whole refreshed tree only while a changed-rows reply
can follow: with `computer_use.refresh_diff` on and a backend that declares
`ComputerUseBackend.diffs_refresh` (`refresh_diff.on`), every whole refreshed tree,
after an action and after a launch, starts with it, so a model that kept an older tree
of the window, or changed rows of one, in its context is told that its indices may now
name other rows. With the key off, and always on the Linux driver,
`refresh_diff.refreshed` returns the whole tree with no line ahead of it. A
`computer_get_state` tree and a refusal's `Current state:` tree never carry the line.
Pinned by
`test_computer_use_refresh_diff.py::TestAWholeTreeSaysItReplacesTheLastOne`.

With `computer_use.refresh_diff` on (default `false`, [config](config.md#computer_userefresh_diff-a-reply-shape-not-a-capability))
and a backend that declares `ComputerUseBackend.diffs_refresh` (the macOS and Windows
drivers, whose walks read the window the key names and number rows in containment
order, so a row keeps its index while the window does not change), a mutating
action's refresh can instead be:

```
Only the rows that changed since this window's last state follow (~ changed, + added). Every other row and index is as shown before; if you are unsure what a row holds, call computer_get_state.
~   1 textarea "Body" = "hello" <focused> @ x=0,y=30 600x370
+   13 button "Done" [AXPress] @ x=560,y=4 40x20
Focus: element 1 (AXTextArea "Body").
```

Rows are only added or only gone in one reply; gone rows read `Rows 11 to 12 are gone;
their indices are refused.` (`GONE_ROWS`, or `GONE_ROW` for one).

`render.render_tree` gives a complete tree its `TreeLines` (the head, one line per row
and the three trailer slots: window origin, focus, selection), cut from the redacted
text it returns. A tree has none when the walk was cut by its node or depth budget,
when the response cut it, when it has no records, and when redaction changed its line
count (a credential match spanning a line break joins lines). `refresh_diff.keep`,
called by `tools._render_snapshot` for every tree it renders, narrows the cache to a
cut tree's rows as before, and with the key on keeps a whole tree's lines on the
window's cache entry as `refresh_diff.Shown` (with the walk's node, depth and text
budgets and each row's index, role, subrole and depth). `tools._refreshed` reads the
lines this session was shown of the window before its walk replaces the entry, and
`refresh_diff.refreshed` sends the changed rows only when every rule holds:

- the walked window is the shown tree's window (`Snapshot.key`), with the same three
  budgets and the same head lines (an app or window title change sends the whole tree);
- both trees have `TreeLines`;
- every index in both keeps its role, subrole and depth, and rows are only added after
  the last row or removed from the end; a frame change is a changed row;
- no trailer line went away; each changed one is sent, and the focus line always is;
- at least one row changed: a refresh with nothing changed sends the whole tree, never
  a "nothing changed" line;
- the reply, the screenshot line and notes included, is at most `MAX_SHARE` (60%) of
  the whole tree's length;
- at most `MAX_IN_A_ROW` (5) changed-rows replies in a row; the next is whole.

The changed and added rows are the new tree's own redacted lines, so no text reaches
the model that the whole tree would not carry. The cache holds the whole new walk
either way, so every index the reply leaves out is the one shown before. The lines
live and go with the snapshot: the TTL, `end_turn`, a drift drop, a closed window,
a failed walk and a backend reset drop them, and a new walk of the window starts
without them. When Kiro Crew compacts a session (threshold or idle, in place or by a
recycle), `SessionManager._fire_compact_callback` calls `index.forget_shown`, so each
window's next refresh is whole; see
[session](session.md). A compaction inside the agent engine is not visible to the
gateway; there the five-in-a-row bound and the qualifier's "call computer_get_state"
are what is left. `computer_get_state` and `computer_launch_app` always answer with
the whole tree. The Linux driver does not declare `diffs_refresh`.

Pinned by `test_computer_use_refresh_diff.py`.

### FFI notes (each cost a debugging cycle)

- `CGEventCreateMouseEvent` takes a `CGPoint` **by value**. Two bare doubles have
  the same total size but a different AArch64 register layout, so the *button*
  argument lands in the wrong register.
- There is **no generic "mouse down"** — the event type is PER-BUTTON. A right-click
  posted as `kCGEventLeftMouseDown` with `button=1` is delivered as a LEFT click.
  `macos_ffi.MOUSE_EVENT_TYPES` carries a distinct down/up/dragged triple per button.
- A multi-click is one down/up pair per click, and the Nth pair's events carry
  `kCGMouseEventClickState` N (`macos_ffi._click_plan`, shared by `app_post` and
  `global`), which is where AppKit reads `NSEvent.clickCount` from. A double click
  is two pairs with click states 1 and 2, `CLICK_PAIR_DELAY_SECS` apart.
- A drag needs the intermediate `MouseDragged` events (`DRAG_STEPS = 6`) and a small
  per-step delay. A bare down/up pair is not a drag to most apps — the gesture is
  recognized from the motion, and identical timestamps let the recognizer coalesce
  the sequence. TextEdit selected nothing without both.
- Mouse events use the same PRIVATE event source and the same explicit
  `CGEventSetFlags(event, 0)` as keystrokes: the modifier hygiene is about the source
  of the event, not about whether it is a keystroke.
- `CGEventPost` and `CGWarpMouseCursorPosition` are called from exactly two
  functions (`post_mouse_global`, `post_mouse_drag_global`), and a test pins that
  call-site set — a new caller would be a new ungated path to the operator's mouse.

---

## What one accessibility walk reads (and why each field is worth its round-trip)

The tree is the primary channel, so every field it omits is a turn the model spends
recovering the information some other way — usually by guessing a coordinate and
reading back a screenshot. These are the reads that pay for themselves.

**Text** (`ElementRec.title`, `ElementRec.value`). On macOS `AXTitle` is read once per
node, into `title`, and the value is the first non-empty of `AXValue` and
`AXDescription` (`snapshot_macos._first_text`). So a node never shows its title twice,
and an untitled node, which is most of a tree, does not pay a second round trip for
the title it already found empty. `AXDescription` comes last because an icon-only
button carries its meaning only there. A secure field's value is not read at all.
An untitled form control (a role in `snapshot_macos.LABELLED_ROLES`: text fields and
areas, pop-up and menu buttons, check boxes, sliders and the like) takes its title
from `AXTitleUIElement`, the label a form lays out beside it (`Name:` before a text
field), so the row reads `textfield "Name:" = "Ada"` instead of a bare `textfield`
the model can only tell apart by a screenshot. `macos_ffi.ax_label_text` reads it:
the label element is type-checked, gets its messaging timeout before its first read,
and answers with its `AXValue`. Its role is not trusted to say it is a label (AppKit
answers a `NSTextField(labelWithString:)` label with role `AXUnknown`), but a secure
label element answers nothing, so no secure value is read here either. A titled
control, any other role and a secure field read nothing extra. The lookup walks through the same code, so its record
carries the same title and the drift check (`render.fingerprint`, which includes the
title) compares like with like. Pinned by `test_computer_use_macos_title_once.py`,
which counts the reads.

**Element frames** (`ElementRec.frame`, from `AXPosition` + `AXSize`). Both come
back as **`AXValue` boxes**, not plain numbers, so each is type-checked with
`AXValueGetType` before `AXValueGetValue` unboxes it into the matching struct — a
`CGPoint` read into a `CGSize` would transpose `y` into `width` and produce a
plausible-looking rect pointing somewhere else, which is strictly worse than no
rect. A half-read (position without size) yields `None` rather than a partial
rectangle for the same reason.

Frames are **window-local**, and `Snapshot.window_bounds` publishes the origin they
are relative to. Three reasons, in order of how badly the alternative fails:

1. the screenshot the model may also be reading is a **crop of the window**, so a
   screen-absolute rect could not be related to any pixel it can see;
2. a window-local frame survives the user dragging the window between turns;
3. an unlabelled coordinate is unusable — a consumer cannot tell window-local
   `(12, 40)` from screen-absolute, and the difference is the window's position.

Because `computer_click(x, y)` takes SCREEN coordinates, the rendered origin line
states the conversion explicitly rather than leaving the model to infer that two
coordinate systems are in play. Without the origin, a frame passed straight to a
coordinate click lands off by the window's position — and on a maximised window it
would appear to work, which is the worst way for this to fail.

**Traits** (`selected`, `expanded`, `editable`). Read as a **tri-state**: only a
definite `True` renders a word, because `AXSelected` is unsupported on the great
majority of elements and collapsing absent into `False` would attach a trait to
every node in the tree. `editable` is the load-bearing one and comes from
`AXUIElementIsAttributeSettable(AXValue)`, not from `AXEnabled` — those answer
different questions. A read-only text field (a disabled form input, a log pane, a
computed cell) reports `AXEnabled=true` with a readable value, so it is
indistinguishable from a writable one in the tree: the model types into it, gets an
`ok` result, and the text silently goes nowhere. Settability is the only signal that
separates them, and it turns that dead end into something visible *before* acting.

**Focus and selection** (`ElementRec.focused`, `Snapshot.selected_text`). Both are
read ONCE per walk off the **application** element, not per node and not
system-wide. Per-node would add a round-trip to each of up to ~1,400 nodes to answer
a question with one answer. System-wide focus follows whatever the *operator* is
working in, so it would mark a background app's element whenever the target happened
to be frontmost and report nothing the rest of the time; the app-scoped attribute
answers "where is this app's caret", including for a background app. Identity is
compared with `CFEqual`, never pointer equality: `AXFocusedUIElement` is a
Copy-Rule read returning a fresh reference to a node the walk reaches under a
different one, so an address comparison would answer "not focused" for every element
and the marker would silently never appear. A walk hands over the selection
whole, like every text of a record. `render.cleaned` takes credentials out of it, and the
renderer puts it on one line and clips it to `text_limit`.

**Alternate child collections** (`AXRows`, `AXVisibleChildren`, merged with
`AXChildren`). `AXChildren` alone is not the whole tree: a table, outline or list
routinely exposes its rows ONLY through `AXRows`, and a scrolled list only the
on-screen ones through `AXVisibleChildren`, reporting an empty or scaffolding-only
`AXChildren`. A children-only walk therefore rendered a spreadsheet, a Finder list or
a mail inbox as a container with nothing in it — which reads as "this app has no
content" rather than "you looked through the wrong attribute". For a row-bearing role
the alternates are read FIRST so the rows take the low indices a model actually
addresses. Merged results are deduplicated by element **identity** (`CFEqual`), since
a row is commonly in both collections and each read mints a distinct reference: a
duplicated row is worse than a missing one, because the model would address two
indices believing they are two different rows. `MAX_CHILDREN_PER_NODE` bounds the
**merged** list, so three collections cannot together exceed what one was allowed to.

**A container's later children keep rows** (`SIBLING_ROWS_HELD`). The macOS walk is
depth-first, so a window whose first child is a deep subtree (a long sidebar, a table)
would spend the whole `max_tree_nodes` budget on it, leaving the toolbar buttons and
the status label after it with no row the model could address. While the walk lists one child's
subtree it holds a row for each of that container's next 16 children, rolling forward
one child at a time. A node the held rows leave no room for takes the cheap branch a
full budget takes, so the secure-field scan still covers it and `truncated` is set.
Rows are held only once a container's first child is listed, so that child never
gives up its row to its siblings, and never among a row-bearing container's rows, so a
table's rows keep their cells. Every held child within `max_tree_depth` takes a row
itself or hands it to a descendant (an elided container always has a child), so a
tree that fits `max_tree_nodes` reads exactly as it did with no hold. The limit is
the other side of that guarantee: a held child gets one row, so a later container (a
toolbar, a row of buttons in a stack) is sure of a row for itself or its first
control, and its other children take what room is left when the walk reaches them. A
larger hold would have to guess how many rows a later child needs, and every row it
held and did not use would be one a tree that fits had lost. `resolve_element`
numbers through the same `_walk` at the same budget, so an index names the same
element in both walks. Pinned by `test_computer_use_macos_sibling_rows.py`.

**Secure elements disclose only their existence.** No title, no value, no traits and
no frame. `editable` would confirm the password box accepts input and a rect would
locate it precisely enough for a coordinate click, so both are withheld for the same
reason the value is. The selection read is gated on the **focused** element
specifically rather than the window's `has_secure`, because a window may hold a
password field while the caret sits in an ordinary search box — refusing there would
withhold something that is not sensitive.

**A row leaves out two macOS actions and an empty frame; the record keeps them.**
`render._render_record` lists every action but `render.UNLISTED_ACTIONS`
(`AXShowMenu` and `AXScrollToVisible`), and prints no frame that rounds to `0x0`,
which has no point to click. A web page in Chromium or WebKit advertises both actions
on nearly every node, so listing them repeated the same 31 characters on most rows: on
the 508-node long-row page model a refresh goes from 44,569 to 28,528 characters, and
the 1200-node one now fits one response. The record behind the row keeps its whole
list, so the press and menu ladders, the walk's elision and `computer_perform_action`
are unchanged: either name still runs by name, and an element that lacks it refuses
(`-25206`). Every other name is listed verbatim, `AX` prefix included, and the skill
names the two once. Pinned by `test_computer_use_row_actions.py`.

**A window that lists nothing past its own frame says how to act on it.** Both walks
list a window's frame: on macOS the window row, its title-bar buttons by subrole
(`AXCloseButton`, `AXMinimizeButton`, `AXZoomButton`, `AXFullScreenButton`, each with
its subtree) and the title text; on Windows the `TitleBar` and its subtree. A window
whose content is drawn without accessibility (a canvas, a game, a WebGL page, a remote
screen) therefore never printed the empty-tree line, and read as a working window with
no controls: a canvas-only test window walks as 6 frame rows on macOS, and a Win32
window's title bar as 6 on Windows. `render._frame_only` recognizes a whole walk that
lists only those rows, and the tree then ends with `render.DRAWN_CONTENT_NOTE`, which
names those causes and a tree that is not ready yet, asks for one more read, and names a
click by screen coordinates from the screenshot. An empty walk ends with the same note.
A walk cut by its budget, depth or deadline keeps its own note instead, since its
content may lie past the cut, and the note leaves the tree without one line per row, so
a changed-rows refresh sends such a tree whole. Pinned by
`TestADrawnWindowNamesTheWayIn` in `test_computer_use_walk_stop.py` and the
`mac-canvas` and `win-canvas` rows of the token pins.

**A layered tool window is walked as any other.** A `WS_EX_LAYERED | WS_EX_TOOLWINDOW |
WS_EX_NOACTIVATE` window (a Win32 test window at alpha 200, shown without activation)
answered five reads in 31 to 88 ms with all 8 of its records on Windows Server 2025,
and its process kept running, so the Windows walk does not refuse one.

**The secure flag is read live on every Windows row.** `snapshot_windows._secure_for_role`
asks each element for `IsPassword` with `GetCurrentPropertyValueEx`, a call into the
provider, rather than from the walk's cache request. Measured at the defaults on Windows
Server 2025: Notepad's 26 rows spend 1.9 ms of a 22 ms walk on it (9 percent), and the
1200-node Edge page 163 ms of a 452 ms walk (36 percent). Reading it from the cache
request for roles that hold no text would pay off on a large web page only, so it is
not done until a second kind of window spends a quarter of its walk there.

### The click ladder's last rung: the enclosing control

`AXPress` → `AXConfirm` → `AXOpen` recovers most element clicks. What it does not
recover is web content, which renders a clickable row as a plain `AXStaticText`
inside a pressable wrapper: the text node advertises no actions and refuses every
verb, so an element click reported failure for a row a human clicks without
thinking — leaving coordinates as the only move, which is what the element path
exists to avoid.

So a failed ladder tries the nearest ancestor that plausibly IS the control. An
unguarded version of this is a wrong-click generator (climb far enough and something
is always pressable — eventually the page), so it is bounded twice:

- **hops** (`MAX_ANCESTOR_PRESS_HOPS = 3`) — beyond that the ancestor is more likely
  the page than the row;
- **area** (`MAX_ANCESTOR_AREA_RATIO = 8.0`) — the real signal that an ancestor is
  "the same control" is that it is roughly the same SIZE. A row wrapping a text node
  is a small multiple of its area; a scroll area or page body is orders of magnitude
  larger. **Without the target's own frame there is nothing to compare against, so
  the fallback declines rather than guessing** — and declines before spending any AX
  round-trips on a climb it could not judge.

It also stops at any ancestor it climbs through whose live `AXEnabled` is false,
including one with no frame that the area guard would climb past: that ancestor
encloses the control the model meant, and it is disabled, so neither it nor a larger
one further up is pressed (see the disabled-press rule in
[The ctypes layer](#the-ctypes-layer-four-findings-from-running-real-code)). The click
then returns that rule's refusal, naming the `AXPress` the rung held back, not the
generic failure, which would send the model on to a parent or to coordinates. A press
on an ancestor that runs out its messaging timeout stops the climb as well: that
ancestor may have taken it, so the click ends ok with the `timed_out` Effect (see
[The Effect line](#the-effect-line)).

Only `AXPress` is attempted (not the full ladder): `AXOpen` on a container can mean
something quite different from activating the row inside it. It never applies to a
right click, for the same reason the menu ladder never falls back to a press — a
context menu on the wrapper is a different menu. And the result **says** it pressed
the enclosing control, because the model has to be able to tell "my click worked"
from "something near my click worked".

---

## Index lifecycle (and its honest limit)

Element indices address a LIVE user interface, so the snapshot cache
(`index.py::SnapshotIndex`) is a correctness control, not an optimization.

**Entries are keyed by `(session_key, window_key)`** — and both halves of that key
came from a review finding.

*The window half.* Element indices address one WINDOW's accessibility tree, so
keying by application alone aliased distinct windows of the same app: snapshot
document A, focus document B, and the follow-up action — which re-resolves to B —
retrieved A's cached tree. The fingerprint check cannot catch that, because two
documents of the same app routinely have identically-shaped toolbars, so
`role|subrole|title` at a given index matches and the action mutates the wrong
document. `AppRef.window_key` is the app identity plus **pid and window id** (a
window id is only unique within a session, and a relaunched app can reuse one).
`AppRef.key` deliberately stays window-agnostic — it is the denylist and
allow/deny-pattern identity, where "block Terminal" must mean every Terminal window.

*The walk reads only the window the key names.* On macOS
`snapshot_macos._frontmost_window` matches `AXWindows` to the key's CoreGraphics
window through `_AXUIElementGetWindow`. When a listed window reports an id and none
is the key's (the window is closing, minimized, past the 16
windows inspected, or on another Space with an app that hands it out nowhere, "A window
on another Space"), it chooses nothing, and the snapshot and the element lookup an
action makes both refuse with `the window computer use resolved for 'TextEdit'
(pid N) is not among the windows accessibility lists for it, so it may be closing,
minimized or on another Space. Call computer_list_apps again`. The title-prefix,
`AXMain` and `AXWindows[0]` fallbacks run only when no listed window reports an id
(a macOS without the private symbol) or the ref carries no window id. Otherwise
they would walk another window and file its tree under the first one's key: after
`cmd+w` on "Untitled", the stem "Untitled" is a prefix of "Untitled 2". The refusal pays no Electron opt-in wait, since a window that is not
listed is not an app warming up. Windows already refuses a window that is gone
(`snapshot_windows._ERR_WINDOW_GONE`). Pinned by
`test_computer_use_macos_window_key.py`.

*The session half.* The gateway is
one process serving every surface — dashboard tabs, Slack threads, cron jobs — so an
app-only key made the cache shared mutable state across concurrent sessions: session
A walks Preview and is shown indices, session B then walks Preview after the UI
moved and its snapshot REPLACES A's, and A's next action resolves *and*
fingerprint-verifies against B's tree. Both sessions look internally consistent and
the wrong control is activated. Lifecycle is per-session too: `computer_end_turn`
drops only the calling session's entries (a process-wide clear would let any surface
turn another's next action into a spurious "call `computer_get_state` first"), and
`MAX_INDEXED_APPS` is a per-session cap so a chatty surface cannot evict another's
live indices. `SnapshotIndex.clear()` remains the process-wide reset, reachable only
from lifecycle callers (a backend swap), never from a tool. Namespacing removes the
CROSS-session race entirely; it does not remove the within-session one below, which
is inherent to driving a live UI.

Three mechanisms bound a single session's validity, none of which needs a
turn-boundary signal kiro-cli does not have:

1. **Hard fail, never lazy re-snapshot.** Acting on an app with no cached
   snapshot is refused: `Error: no state for 'Finder'. Call computer_get_state
   first.` A lazy re-walk would let the model act on a tree it was never shown,
   which is exactly the failure indices exist to prevent.
2. **TTL** — `SNAPSHOT_TTL_SECS = 90`, `time.monotonic()` throughout so a clock
   adjustment cannot make a stale snapshot look fresh. An element action on a
   snapshot this session held that has expired is refused with the window read
   again (below): `Error: state for 'Finder' is 214s old. Nothing was done. The
   window as it is now follows; act on its indices.` A session that held no snapshot
   of the window gets `no state for 'Finder'. Call computer_get_state first.`, with
   no tree.
   `MAX_INDEXED_APPS = 8` bounds RSS (each snapshot holds its encoded JPEG).
3. **Fingerprint drift** — the real guard, run unconditionally before every
   mutating action against a FRESH walk (measured 40-70ms: Finder 145 nodes /
   0.04s, Chrome 1431 / 0.07s). On drift: `Error: element_index 7 changed since
   the last computer_get_state (was AXButton "Save", now AXButton "Delete").
   Nothing was done. The window as it is now follows; act on its indices.` The
   session's cached snapshot of the window is dropped; caching the walk that found
   the drift would hand the model indices from a tree it was never shown.

   **A drift or stale refusal shows the window as it is now.** Both raise
   `index.ReadAgain`, a `StaleIndex` carrying the refused snapshot's walk budget.
   `tools._refusal_with_state`, the second refusal exit, refuses the call through
   `_refusal` (its audit, ceiling and redaction), then walks the window in full at
   that budget without pixels, as the refresh after an action is, caches the walk for
   the session and renders it through `_render_snapshot`: the `Error:` line, a blank
   line, `Current state:`, then the tree. The tree never travels in the refusal's
   flat sentence. The model's next call can act on an index from that tree without
   reading the window first. The read is audited before the walk, once, as an allowed
   call naming the window (`_audit_allowed` with its label): a drift's row is the
   call's own, written before `_run`, and an expired snapshot's refusal, deferred past
   the gate to step 6, writes it there (pinned by
   `TestTheReadIsAuditedWithTheWindowItReads`). The walk is its own, made after the
   refusal, not the walk that found the drift. If it fails, the reply is the plain
   refusal ending in
   `Call computer_get_state again.` An index past the snapshot and a session with
   no snapshot get no tree.
   The fingerprint is `role|subrole|title`; `value` is deliberately
   excluded, because a text field's value changes as the user types without the
   control's identity changing, and folding it in would refuse almost every
   legitimate action. A secure record contributes only role/subrole/title, so
   fingerprinting never reads credential bytes.

   **A backend whose lookup checks drift makes no walk for it.** The native macOS
   and Windows drivers declare `lookup_checks_drift`. On macOS every element verb
   finds its element through `macos_driver._addressed`, which walks at the model's
   budget (`snapshot_macos.resolve_element`, stopping at the index); on Windows
   through `snapshot_windows.addressed` (and `addressed_chain` for a scroll), which
   walks at the driver's cached ceiling to the element's `walk_position` and stops
   there. Either compares `render.fingerprint` of the record it found with the
   addressed one before anything is pressed, focused, typed, set or scrolled, so
   the check is made on the element the action would reach. On a mismatch, or no
   element at the index or position (or a Windows record with no position, -1), it
   performs nothing and returns `lookup_drift.refused`, a `DriftResult` carrying
   `DriftFact(index, now)` (`now` is `None` when the element is gone; on Windows a
   control now there that masks its value is named by its role, as a snapshot
   names it, read live for the refusal only).
   `service._act` raises it as `lookup_drift.Drifted`, and `service.drift_refusal`,
   which `tools._run` wraps around `_perform`, turns that into the same
   `index.ReadAgain` refusal through `index.drift_message`, drops the cache as above,
   and the refusal reaches SEL like any other. `service.verify_fingerprint` returns
   without a walk for such a backend, so an element action on macOS and Windows
   walks the window twice (the lookup and the refresh), not three times. A macOS
   window the lookup cannot read refuses with the snapshot's own text
   (`snapshot_macos._no_window`), and a lookup cut short of the index by time (a macOS
   read timeout, or the walk's `MAX_WALK_SECS` on either platform) refuses as not
   responding, not as drift (see "Every accessibility read is bounded" below). A
   Windows scroll whose element matched but whose
   listed containers changed is refused as the path having changed, with nothing
   scrolled.
   Because the check now runs inside the action, the input-target policy runs
   first: an element that drifted and that the policy also refuses gets the policy
   refusal. Nothing acts in either case. Every other backend keeps the service's
   walk: the default is `False`, so a backend that makes no such check is still
   checked.

**Every walk a mutating action makes re-uses the budget the CACHED snapshot was
walked at**: the drift check, the driver's element lookup and the post-action
refresh. It is carried on `Snapshot.walk_budget` (stamped by `service.snapshot`, read
back by `tools._mutation_walk_budget`), and `tools._perform` hands the same request
to every verb that resolves an index as `budget`. A mutating tool takes no `max_tree_nodes` /
`max_tree_depth` / `text_limit` arguments — the model set those on the
`computer_get_state` that produced the indices — so building either walk from the
`config.json` default silently shrinks the tree: an element the model was
legitimately shown at `max_tree_nodes=2001` resolves to *"no element at that index"*
in the drift check, and the post-action refresh it is handed next is truncated
identically, so calling `computer_get_state` again reproduces the same refusal
forever. That is a documented happy path (the MCP schema advertises up to 5000 and
the Settings copy says to raise it for dense apps), which is what made the loop
worth a stamped field rather than a comment. `want_image` is still forced off for
both — the verification compares structure, and spooling a screenshot nobody asked
for would double the cost of every action. Pinned by
`test_mcp_computer_actions.py::TestTheDriftWalkHonoursTheSnapshotBudget`, which asserts the
budget off the driver's own call journal (a behavioural assertion passed while the
refresh walk was still using the default).

**The element lookup needs that budget for its numbering, not only its reach.** The
macOS walk is depth-first and gives no record to a node deeper than `max_depth`, so
the same tree walked at the schema ceiling (depth 128) gains a record for every node
between the model's depth and 128, and every index after them moves. A drift check
at the model's budget would pass, and the fingerprint (role, subrole and title)
cannot tell two identical "Delete" buttons apart. So a lookup at the ceiling, behind a branch one level past the
default depth of 64, presses the button before the one the model was shown.
`snapshot_macos.resolve_element` therefore walks at `budget`, and at
`ADDRESSING_REQUEST` (the ceiling) only when a caller passes none. The Windows lookup
walks to the position the model's walk reached the element at
(`ElementRec.walk_position`), and that walk is breadth-first, so a wider budget only
appends nodes after every position a narrower one reached: its lookup keeps the
ceiling's node cap and takes `budget.max_depth`. The depth
matters because an empty wrapper spends no level (below), so one breadth-first round
holds elements at different levels, and a deeper cap reads, in the middle of a round,
children the model's walk left out, moving every later position onto another
element. The text limit does not: the lookup compares whole names, since a record's
title is the name as UI Automation gave it. Pinned by
`test_computer_use_macos_lookup_budget.py`, which drives every element tool through
the dispatch chokepoint onto ten identical buttons behind such a branch, and checks
every backend accepts the keyword, and for Windows by
`test_computer_use_windows_lookup_stop.py::TestTheLookupStopsAtItsIndex::test_a_long_name_is_compared_whole`.

Plus `computer_end_turn` for explicit early release, and `reset_shared_backend()`
drops the cache too (indices from one driver's walk are meaningless against
another's). Neither the skill nor the server instructions ask for `computer_end_turn`
at the end of a task, since the TTL drops the state anyway and the call costs a
request; its description says it only releases that state early, or ends the Keep
the screen awake hold at once instead of `display_awake.LEASE_SECS` after the last
call.

**The shared index sweeps itself.** A lookup drops an expired entry, so a session that
stops without `computer_end_turn` and never reads that window again would otherwise
hold its trees and screenshots for the life of the gateway. The shared index
(`index.get_shared_index`) starts its own daemon thread, `computer-use-index-sweep`,
on its first entry; never a dispatch pool worker, and a plain `SnapshotIndex` starts
none. Every `SWEEP_INTERVAL_SECS = 30` it replaces each expired entry with one that
keeps only the snapshot's window, age and `walk_budget`, dropping the elements, the
encoded JPEG, the selection and the shown lines, so an action on that window is still
told `state for 'Finder' is 214s old` and gets the window read again at the expired
walk's budget. `EXPIRED_KEEP_SECS = 900` past the TTL the sweep drops the entry, and
the action gets `no state for 'Finder'. Call computer_get_state first.` A live entry is
untouched, whichever session holds it. The thread ends once the index is empty, the
next entry starts it again, and `reset_shared_index` closes it. Pinned by
`test_computer_use_refusal_state.py::TestAnIdleSessionsSnapshotsAreSwept` and
`::TestTheSweepRunsOnItsOwnThread`.

**Honest limit — fingerprinting narrows the race, it does not eliminate it.** A
tree can still change between the verifying walk and the action microseconds
later. It converts a silent wrong-click into a loud refusal in the overwhelming
majority of cases; it is **not** a transactional guarantee, and the spec says so
rather than overclaiming. Every mutator re-snapshots, and every mutator is
interactively approved by default so a human sees the prompt.

Indices are also *dense*: elidable containers (`AXGroup`, `AXUnknown`,
`AXSplitGroup`) with no title or value are dropped WITHOUT consuming an index,
and `index.resolve()` looks an element up by its own `index` field rather than by
list position — position and index are not interchangeable.

**Both trees are listed in containment order.** The macOS walk is depth-first. The
Windows walk is breadth-first, so a cut tree keeps the controls nearest the window,
but `snapshot_windows.build_snapshot` lists what it read depth first over the parent
links the walk records (`_containment_order`): each element under its container and
before that container's next child, with a depth of one more than the containers
listed above it, so an elided wrapper takes neither an index nor a level. The
indentation is then containment on both, as the skill says. An index in that order
is not a prefix of a larger walk's numbering, so each Windows record also carries
`walk_position`, where the breadth-first walk reached it with elided wrappers
counted, which the lookup walks to and makes the drift check at, and `containers`,
the indices of the listed containers above it, nearest first, which
`addressed_chain` hands out along the path. Pinned by
`test_computer_use_windows_containment.py` and
`test_computer_use_windows_lookup_drift.py`.

**An empty wrapper spends no level of `max_depth`, on both.** The macOS walk passes an
elided node's children up at its own depth. The Windows walk does the same through
`walk_bounded`'s `spends_depth` predicate, `snapshot_windows._WalkReads.spends_depth`: an
`ELIDABLE_WINDOWS_ROLES` element with no name reads its children at its own level, so
a web page that nests its buttons under dozens of plain `div`s lists them at the
default depth of 64 instead of cutting the walk above them. The predicate reads only
the cached role and name, never the value, and answers that an element it cannot
read spends a level, as every element did before. Both walks pass it, so the lookup
reaches each element at the position the model's walk did. The role `keeps` reads is
handed to `spends_depth`, and the role and name `spends_depth` reads are the ones the
record, the lookup's drift check and `addressed_chain`'s path use (`_WalkReads.named`),
so each cached property of an element is read once per walk. Read three times and
twice, the role and name cost a plain Edge read about 9% (527.9 against 484.0 ms
median). Pinned by
`test_computer_use_windows_containment.py::TestEachPropertyIsReadOncePerElement`.
The depth cut is judged per element: the walk stops below each element past the cap and goes on with the
rest of the round, and `depth_truncated` is set only when one of the elements it
stopped at has children. Rounds stay bounded by the node cap, since each round's
frontier is the elements the round before appended. Pinned by
`test_computer_use_windows_containment.py::TestEmptyWrappersSpendNoDepth`.

### The Windows walk reads only the window it names

UIA lists a window's owned top-level windows among its children. Measured on Windows
Server 2025: with Save As open, Notepad's own walk listed 104 records against its 25
(6,549 characters against 1,666), the dialog first, so each of Notepad's own controls
moved to a new index; and a WinForms message box whose title is in `extra_denied_apps`
was read in full through the form that owns it. `walk_bounded`'s `keeps` predicate,
`snapshot_windows._WalkReads(window_id).keeps`, leaves out, with its whole subtree and spending
no budget, a `Window` element whose `NativeWindowHandle` is another top-level window,
one that is its own `GA_ROOT` (`windows_ffi.window_top_level`, 0 when `GetAncestor` fails,
which `window_root` would answer as the handle itself). The handle is read live (`windows_ffi.element_window_handle`)
and only on a `Window` element, so no other element pays for it, and compared on its 32
bits, since a `VT_I4` reads a handle with its top bit set as negative. A window inside
this one (an MDI child), an element with no handle and an element whose handle or root
it cannot read are kept, as every element was: leaving one out would hide what it holds from the
secure-field scan of a window that may show it. A window left out is not in the
screenshot either, which is `PrintWindow` of the target alone. Both walks pass the
predicate, so the lookup reaches each element at the position the model's walk did. A
popup menu (`#32768`, `Menu`) is a top-level window UIA lists under the desktop, not
under its owner, so no menu is lost: Notepad's `shift+F10` menu left its tree at 25
records on base and head. The dialog is named instead ([A window held by its
dialog](#an-action-that-opens-or-closes-a-window)) and read by its title. Pinned by
`test_computer_use_windows_containment.py::TestAWindowsWalkReadsOnlyTheWindowItNames`
and `::TestTheWindowHandleRead`.

---

## The ctypes layer: four findings from running real code

All in-gateway macOS native work is confined to `macos_ffi.py` and its owners; the separate
cursor-overlay children (`overlay_proc.py`, `overlay_win_proc.py`) own their explicitly
documented ctypes exception. `import ctypes`
is a top-level import statement (AUTOSDE `top-level-imports`), but **no `CDLL`/`find_library`
runs at module scope** — the four frameworks (CoreFoundation,
ApplicationServices, CoreGraphics, ImageIO) load inside `_frameworks()`, cached
in a module global, raising `ComputerUseUnsupported` off macOS. A module-level
`CDLL` would raise `OSError` on the Linux CI fleet at import time and break
collection of every test that transitively imports the package.

**1. A missing `argtypes` is a SIGSEGV, not a TypeError.** ctypes marshals a
Python int as a 32-bit C int and TRUNCATES the 64-bit pointer. This produced a
real `EXIT=139` on the first prototype run; adding explicit
`CFGetTypeID.argtypes` / `CFStringGetLength.argtypes` / `CFRelease.argtypes`
fixed it. Therefore: one declarative `_FN_SPECS` table, one bind pass at first
`_frameworks()` call so no function can be reached un-bound, and `_bind` RAISES
when `argtypes is None`. `CGPoint`/`CGSize`/`CGRect` are real `ctypes.Structure`s
— passing two doubles where a struct is expected mis-marshals the call. A test
asserts every row has both a non-None `argtypes` and a `restype`, and that
`CGEventPost(` appears nowhere in the module while `CGEventPostToPid` does.

Related hygiene: `_cf_string()` is a context manager that `CFRelease`s on exit (a
tree walk creates thousands of CFStrings; leaking them is a real RSS bug the
watchdog would eventually recycle the session over), and `ax_attr()`/`ax_str()`
type-check `CFGetTypeID(v)` against `CFStringGetTypeID()`/`CFArrayGetTypeID()`
**before** using a value — a wrong-type read is another segfault, not an
exception.

**Every accessibility read is bounded, and the first timeout ends the call.** A
messaging timeout belongs to the element object it is set on: an element read out of
the tree does not inherit the application element's and answers on the process
default (about 1.5 s per read on a proof app whose main thread was blocked). So
`macos_ffi.ax_bound` gives every element that enters the process the fixed
`AX_MESSAGING_TIMEOUT_SECS` (2 s) before its first read: each window and child that
`ax_retained_elements` returns, `ax_parent`'s result and the app's focused element.
The value is never the time a walk has left, and it is never set on the system-wide
element. One classifier, `macos_ffi.ax_timed_out`, decides what a timeout is: a
`-25204` that took at least `AX_TIMED_OUT_AFTER_SECS` (half the timeout); a faster
`-25204` is the app's own answer. `build_snapshot` and `resolve_element` each run
inside `macos_ffi.ax_read_scope()`, a `ContextVar` set and reset per call (so each
thread and each call sees only its own): once one read in it times out, every later
read (`ax_attr` and the helpers on it, `ax_actions`, `ax_is_settable`) answers as
unreadable without an AX call. The walk then stops with `time_truncated` and
`truncated` set and the `walk_stop.TIME` note, so no screenshot is allowed; the node
being read when the timeout fired is not recorded (a half-read row could name a
password field as an ordinary one) and counts among the unread branches. No Electron
or Chromium opt-in runs after it, and a window list that timed out refuses with "did
not answer accessibility within 2 seconds". An element lookup the timeout cut refuses
with `stuck_windows.ERR_NOT_RESPONDING`, the Windows wording, and keeps the snapshot:
the walk stopped short of the index, or left the row there half read, so it says
nothing about which element is there. Read as drift, it would drop a snapshot that may
still be right and send the model to read a window that is not answering. A lookup
that `MAX_WALK_SECS` ended before the index refuses the same way, though every read
answered. On a proof app whose main thread blocks
for 15 s on one read, the snapshot that met it took 15.0 s before this rule (one walk
cut by its time limit) and 2.0 s after it, with the same truncation note, and each
further snapshot while the app stayed blocked refused in 2.0 s.
An app whose single healthy read takes 2 s or more now gets a cut tree with no
screenshot where it used to be waited for; the longest single read measured on the
healthy proof windows was under 10 ms.

**2. Electron apps need an explicit opt-in.** A cold-started Chrome once returned
`kAXErrorCannotComplete = -25204` for every attribute read. Setting
`AXManualAccessibility = kCFBooleanTrue` on the app element and waiting ~2s
unlocked **1431 nodes in 0.07s**. Without this, Slack, VS Code, Obsidian and
Kiro Crew's own desktop app appear permanently empty. Order of operations:
create the app element, immediately
`AXUIElementSetMessagingTimeout(app_elem, AX_MESSAGING_TIMEOUT_SECS)` —
mandatory, because ctypes releases the GIL around the C call and a genuinely hung
target app would otherwise park the worker thread indefinitely — read
`AXWindows`, and on `-25204` set the opt-in, poll for up to
`ELECTRON_OPT_IN_WAIT_SECS` in 0.25s steps, retry **once** (the largest walk is kept,
but a secure field that any walk saw still sets `has_secure`), then raise naming the
raw AX code so a support thread is diagnosable. The first `computer_get_state`
on an Electron app is inherently slow; the skill says so, so a model does not
read it as a hang. A small window pays the stub wait at most once a minute: when the
wait ends with the kept walk no larger than the walk before it, that process (pid
plus start identity, `_ELECTRON_STUB_RETRY_AT`) skips the stub trigger for
`ELECTRON_STUB_RETRY_SECS` (60s), so an alert or a small panel does not pay it again
on each snapshot and refresh. A wait that grew the tree records nothing,
since the app is still building it. The record's sweep of expired entries and its
write run under `_ELECTRON_STUB_LOCK`, since two workers can snapshot two apps at once;
a lookup is one `get`. The stub trigger counts only for an app that may
be Electron (`snapshot_macos._may_be_electron`): one whose executable's bundle holds
`Contents/` `ELECTRON_FRAMEWORK_PATH` (`Frameworks/Electron Framework.framework`,
where every Electron app carries its runtime), or one whose executable the OS does not
give, which keeps the opt-in it had before the check. A known native app's small window
(an alert, a panel, a plain binary's window) reads with no opt-in and no wait: on a
native proof window of 15 records the first two reads fell from 2.46 s and 2.21 s to
262 ms (one-time loading included) and 13 ms with the same tree, while a stand-in
bundle holding that framework still waited. The error trigger waits for every app. The write's return code is only logged, as for the
Chromium opt-in below: what the polls found decides. A window read that failed
without timing out (no tree to show instead) waits every time. A walk that visited
fewer than `ELECTRON_STUB_NODE_THRESHOLD` nodes because its time limit ran out is not taken for a stub: on a proof app whose
one stalled read blocked it for 15 s, the opt-in's wait and second walk returned the
recovered window's whole tree after 15.2 s, so the time cut never reached the model.

Chromium browsers need a second attribute. On macOS 14+ a client that just reads
from Chrome gets the browser's tabs, toolbar and bookmarks with no page in the tree.
That window is far above the stub threshold, so the `AXManualAccessibility` retry
never runs. Chrome's own `accessibilitySetValue:forAttribute:` handles
`AXEnhancedUserInterface`, so for a bundle id in `CHROMIUM_BROWSER_BUNDLE_IDS` a
walk with no `AXWebArea` sets `AXEnhancedUserInterface`, waits out Chrome's 2s
debounce, and re-walks for up to `CHROMIUM_OPT_IN_WAIT_SECS`. If the page never
appears, the browser-UI walk stands. Once the write is accepted or a page appears,
the opt-in never runs again for that browser process (pid plus start time), so a window that has no page (Task
Manager, picture-in-picture) does not pay the wait on every snapshot and every
pre-action fingerprint walk. A refused write that shows no page is retried after
`CHROMIUM_OPT_IN_RETRY_SECS`, and a walk cut short by its time budget does not trigger
the opt-in. Chrome keeps the mode on until the attribute is set back
to false or VoiceOver toggles, so only the first snapshot after an accepted opt-in
pays the wait; after a VoiceOver toggle the page stays out until the browser restarts.
Nothing sets it back to false: once opted in, that Chrome process stays in enhanced
accessibility mode for the rest of its life, as it would with a screen reader running.
The cost is Chrome's, not Computer Use's: every renderer in that process builds and
updates its accessibility tree on each page change, which uses more CPU and memory
and can slow heavy pages, until the browser quits.

**A page drops a press until the complete mode is on.** A page that is in the tree need
not take an action. In the basic mode Chromium turns on for any client that reads, no
element has a default action (`AXObject::Serialize` leaves it out without
`kExtendedProperties`), so `AXPress` returns at once and macOS still answers success.
Measured on macOS 26 with Chrome 159 and Electron 44, on a button, a check box and a
link: no press reached the page, in front or behind, and all did once
`AXEnhancedUserInterface` was set and four seconds had passed. Safari needs none of this.
So `chromium_page_macos.ready` runs before a press, by `computer_click` or by
`computer_perform_action`, on an element that answers `ChromeAXNodeId`, which only
Chromium's pages do:

- **The live element says whether its page takes a press** (`takes_presses`). It answers
  `AXLanguage` in the complete mode only, in Chrome and in Electron, also on a page that
  names no language: Chromium writes it under the same `kExtendedProperties`. In Chrome a
  control also lists `AXPress` in that mode only; Electron lists it in both, so its list
  proves nothing. When the page takes none, the attribute is set and the call waits for up
  to `SWITCH_SECS`. The write answers an error (-25208) and works all the same, so its answer
  is not read. A second press in the same app meanwhile waits for the same switch; another
  app does not. A disabled control is refused before anything is switched.
- **After the wait the element is looked up again and must be the same one**, by `CFEqual`
  with the one held from before, which holds across the switch in both apps. The fingerprint
  alone is not enough: when a page takes a row out, the next row's Delete button has the same
  index and looks the same. Another element, or one that is gone, gets the drift refusal, and
  `AXEnabled` counts as it is then.
- A press is sent only when the live element lists it. Else the enclosing control that
  lists one is pressed, or the call refuses with nothing sent and names `sky_click`. No
  second route is tried by itself: a page that is only slow would then be pressed twice.
- An app that never confirms it is pressed, and the result says that the delivery is not
  confirmed and to check before anything is tried again. Its wait is not repeated while the
  switch reads as on (`MAX_PROCESSES` app processes are remembered). An element that does not answer `ChromeAXNodeId` in time refuses as not
  responding; only one without that attribute is no page of Chromium's.
- **The mode stays on until the app quits**, or until something sets the attribute back
  or toggles VoiceOver, and then the next press turns it on again. Setting it back after each
  press would cost the wait again every time, and could take the mode from a screen reader
  that asked for it too. While it is on, the browser keeps every open page's tree up to date,
  which costs it CPU and memory on heavy pages. Reading a page that is in the tree does not
  turn it on. Reading a Chrome window without one does, as described above.

Measured in both modes, typed text, `computer_set_value` and `AXScrollToVisible` reach a page.
`test_computer_use_chromium_page_macos.py` pins this.

**3. `pgrep` is the wrong way to resolve an app to a pid.**
`pgrep -n "Google Chrome"` returned 47492 — a short-lived helper that vanished
seconds later and answered `-25204` to everything — while the real browser was
637. `pgrep -n Slack` gave 1614 (helper) against the window list's 942 (real).
Resolution is therefore ALWAYS from `CGWindowListCopyWindowInfo` with
`kCGWindowListOptionOnScreenOnly | kCGWindowListExcludeDesktopElements`, keeping
`kCGWindowLayer == 0` entries and taking `kCGWindowOwnerPID`. `list_apps()` is
built from the same window list and nothing else. A test asserts the source text
contains no `pgrep`.

**An app-modal dialog is the app's window, for element actions only.** While an app
runs an alert or a dialog modally, that window sits on the modal-panel layer
(`kCGWindowLayer` 8, `macos_ffi.CG_WINDOW_LAYER_MODAL_PANEL`) and the app's other
windows take no input. `apps_macos.list_apps` keeps such a window and puts it first
for its app, ahead of the titled ones, so `computer_get_state` walks the dialog
(matched by `_AXUIElementGetWindow` to its accessibility window) and its screenshot
is the dialog. It is kept only when it is drawn (`kCGWindowAlpha` read and above 0),
at least `apps_macos.MIN_MODAL_PANEL_EDGE` points on each edge, and owned by a pid
that also owns a layer-0 window. The last rule keeps out a panel another process
draws for the app (the open and save panel service of a sandboxed app, whose pid
owns no normal window) and an app that shows nothing else. The dashboard floor still
runs over every window of the process, so a dialog in front never hides a denied
title behind it. Clicks, typing, values and actions by `element_index` reach the
dialog. No gesture at a screen point does, whatever its `click_method`: a click at x/y
(`app_post`, `auto`, which resolves to `app_post` with a point, `sky_click` or
`global`) and every drag are refused with nothing sent, an `app_post` point too,
though the app's pid alone would take it. `apps_macos.window_bounds` reads only a
layer-0 window, so the dialog's id has no live rect, and `service.check_point_frame`
refuses before the agent cursor is drawn or the driver is called. Its refusal is the
dialog's own, `point_refusals_macos.ERR_POINT_ON_MODAL_DIALOG` (the driver's
`window_bounds_refusal`, decided by `apps_macos.is_modal_dialog` with the admission
rule above), which names `element_index`, since another `computer_get_state` hands
back the same dialog; a window that is gone keeps `ERR_WINDOW_FRAME_UNKNOWN`. The
driver's own checks hold the same line: `point_guard_macos.point_verdict` awards a
point only to a layer-0 window, so a `global` click or drag over the dialog is refused,
an `app_post` point whose rect cannot be read gets the same dialog refusal
(`point_refusals_macos.outside_target_window`), and `sky_click` refuses the dialog's id
with `_REASON_SKY_WINDOW_GONE`, which names the element route. Pinned by
`test_computer_use_app_post_confine_macos.py` (`TestAnAppModalDialog`) and
`test_computer_use_apps.py`. A sandboxed app's open panel stays out of
reach, since another process draws it. So does a dialog of an app in the background:
measured on macOS 26, an `NSAlert` run modally sits on layer 8 only while its app is
frontmost, and with the app in the background it is an untitled layer-0 window, which
the titled-first rule ranks behind the app's titled window, so `computer_get_state`
walks that window as before. The rule reads the layer, not whether the app
runs the window modally: a window an app floats on that layer while its other windows
still take input (an always-on-top panel set to the modal-panel level) is taken for a
dialog, so `computer_get_state` walks it and the app's titled window is out of reach
by element until it closes. Reading `AXModal` instead would add an accessibility call
per such window to every `computer_list_apps`, and how real alerts answer it is not
measured, so the layer stays the rule.

**4. Synthesized key events inherit the user's LIVE modifier state.** Typing
`"a","b","c"` into TextEdit produced **`' I Abc'`**. Three rules, all
load-bearing and all verified to then produce exactly `'abc'`:

```python
src = cg.CGEventSourceCreate(kCGEventSourceStatePrivate)  # 1: PRIVATE, never None
ev  = cg.CGEventCreateKeyboardEvent(src, keycode, is_down)
cg.CGEventSetFlags(ev, flags)   # 2: ALWAYS called, even when flags == 0
cg.CGEventPostToPid(pid, ev)    # 3: app-targeted, never the global tap
```

`flags` is built from ZERO and OR-ed with only the caller's parsed modifiers.
`CGEventPost` (global tap, hits whatever is frontmost — i.e. whatever the user is
actually doing) appears nowhere.

`post_key`'s key-up carries the key-down's flags without Command
(`macos_ffi._KEY_UP_CLEARED_FLAGS`). A Mac Catalyst app that is not in front ignores a
key-up sent to its pid with Command still set, so UIKit treats the key as held and
repeats the shortcut until another key event arrives. Command matters only on the
key-down, where the app matches its key commands, so the down keeps every flag, and
the up still sets its flags explicitly (an explicit zero for a Command-only chord).
`test_post_key_sends_the_mask_on_the_down_and_drops_command_on_the_up` pins both
halves.

**A macOS key code names a key position, not a character.** A `kVK_*` code is
the key in that place on a US keyboard, and the character it types is whatever the
current keyboard layout puts there. Read from the installed layout data with Command
held, the French layout types `q` on code 0 and `a` on code 12, so `cmd+a` sent on the
US code arrives as Cmd+Q; on the German layout `cmd+z` arrives as Cmd+Y. So
`macos_keyboard_layout.parse_key` sends a character key (a letter, a digit, one of the
punctuation keys `keymap.KEY_CHARACTERS` names, or a shifted glyph) on the key that
types that character on the current layout. The layout is read with
`TISCopyCurrentKeyboardLayoutInputSource`, falling back to
`TISCopyCurrentASCIICapableKeyboardLayoutInputSource` for an input method with no
layout data of its own, then `TISGetInputSourceProperty` with
`kTISPropertyUnicodeKeyLayoutData` and `UCKeyTranslate` under `LMGetKbdType()`, as
Apple's Text Input Sources and `UCKeyTranslate` references describe.

- **With Command or Control a character is looked up in the layout's Command map
  first**: what each key types with Command held, unshifted. Then come what the key
  types plain and with Shift. AppKit matches a key equivalent against the event's
  characters with Command held, or against its characters without modifiers, so a
  layout whose Command map is QWERTY (Dvorak - QWERTY Command) sends `cmd+c` on the
  QWERTY C key, and a layout with no Latin letters (Russian) gets its shortcuts from
  its Command map. Without Command or Control the plain map comes first, then Shift.
  Control takes the Command map because the layout data does: read from all 249
  layouts installed on a Mac, the Command map and the plain map put a letter on
  different keys only on Dvorak - QWERTY Command (24 letters), Lao (1) and Anjal
  (1), and on each of those `UCKeyTranslate` with Control held types the letter's
  control character on the Command map's key (U+0003 on the QWERTY C key for
  `ctrl+c`) and not on the plain map's (U+0009 on the Dvorak C key).
- **A capital letter in a chord is Shift and its letter's Command key**, so `cmd+Z`
  goes as `cmd+shift+z` does, as `keymap.parse_spec` already makes them one spec.
  The Command map is read without Shift and holds no capital, so the capital is not
  looked up in the plain map, where Dvorak - QWERTY Command puts `Z` on the key that
  types `/` with Command and a layout with no Latin letters (Russian) has no `Z` at
  all. Without Command or Control a capital is what the layout types with Shift.
- **A glyph's implied Shift is dropped before the lookup** (`@` is `shift+2` only on
  a US layout), and Shift is added only when the layout's key needs it. A `shift+`
  the caller wrote stays.
- **A named key keeps its fixed code.** Return, Tab, Space, Escape, the arrows and
  the function keys sit in the same place on every layout, so no layout is read for
  them.
- **It fails closed.** A character no key of the layout types with or without Shift
  (it may need Option, which is not added), or a layout that cannot be read, refuses
  with nothing sent and points at `computer_type_text` and the element routes:
  guessing the US code is the bug itself. A key with no modifier refuses on the same
  rule.
- **One table per input source.** The table is built once per input source id and
  kept (at most `TABLE_CACHE_LIMIT`), so a layout switch is read on the next key
  press that names a character. `TextInputSources.h` says the API is not thread safe
  and that a process with no user interface must not call it from more than one
  thread at once; the gateway has no AppKit main loop, so every call runs under one
  module lock. Whether a process with no run loop sees a switch made after its first
  read is not yet measured.
- **The layout bytes are checked before `UCKeyTranslate` reads them**: format
  `0x1002`, every offset inside the data, and at most 1 MiB. Any fault while
  binding, reading or translating gives no table, which refuses.
- `computer_type_text` is unchanged: `post_text` sends the text as Unicode, not as
  key codes. `menu_bar_macos.item_chord` turns a menu item's character into a chord
  through the same table, so the menu-shortcut check below compares like with like.

Pinned by `test_computer_use_macos_keyboard_layout.py`.

**An app that is not in front is typed into through a borrowed key window.** Posted to an
app none of whose windows is the key window, characters are dropped or damaged. Measured
on macOS 26 with another app in front: PowerPoint took no character of a text, and Excel
lost the first one, so `=SUM(B2:B4)` became the text `SUM(B2:B4)`, while both results said
the text was typed. `type_text_macos` has one rule for every app and no list of names:

- `macos_skylight.key_window` makes the target the key window of its own app for the
  call: the activation record `sky_click` uses, then the two key-window records. They
  reach the target's process alone, so the app in front stays in front and the user's
  keys still go to it (measured: keys sent to the system-wide tap during a borrow all
  arrived in the front app). Nothing is raised. An app in front, a window neither on
  the screen nor on another Space and a macOS without the symbols borrow nothing, and the text is posted as
  it is. A window that is gone, a borrow macOS refuses, or a window server that does not
  say which app is in front (`GetFrontProcess`) refuses with nothing sent. Each borrow
  leaves an audit record before the first key: `gate.audit_focus_borrow`,
  `tool_kind="computer_use_focus"`, `focus=borrowed cause=action outcome=in-call
  app=<label>`, never the text.
- The window is borrowed before anything is sent, not after a look at what went wrong:
  a formula without its first character is already in the sheet by then.
- The window is kept until the app has the text. Seen means one thing: the text stands
  in the reading once more than before, as it was typed, the reading grew by its length,
  since a part of a repeated text looks like the whole, and it then stood still for
  `QUIET_SECS` (1 s), since an editor that closes a bracket or indents a line by itself
  shows a text before it has the last key. Standing still alone is no proof: a slide may
  not show an edit at all, and a quick accessibility answer does not mean that the keys
  are done (PowerPoint lost the end of a title that way). So the wait then lasts 1 s and
  0.05 s for each character, at most 5 s more while something changes, and the result
  says to check (`NOTE_NOT_VERIFIED`). An element that is gone ends the wait at once;
  only a read that timed out is tried again. The window is given back only while the
  window server says clearly that the app is not in front: if the user brought it
  forward meanwhile, the focus is theirs.
- A long text goes out in parts of `PART_CHARS` (200) characters inside the one borrow,
  cut between two whole written characters (`messaging.graphemes.joins_previous`). Each
  is waited for before the next, and before the next the target is looked at again: when
  its window is gone or not the app's focused one, the focus went to another element, or
  the user brought the app to the front, the rest is not sent and the result says so.
  The element that had the focus at the first part is kept and compared. An app can move
  the focus by itself at the first key (Excel does, from the sheet to the editor in the
  cell), so an element that shows the part just typed counts as the same one. A text that
  starts with one written character too long for the time of a call is refused.
  When the next part would end after `TYPING_BUDGET_SECS` (45 s), the call returns with
  how many characters it typed and where to go on, since the tool server's caller gives
  up after 90 s. An error part way waits for what was sent, and one before the first key
  waits for nothing.
- The reading is the element's own `AXValue`, or for an element without one, such as a
  sheet or a slide, the text of its whole window. When it is the same as before, the
  result says that the app may not have taken the text, or not all of it, in front or
  not (`NOTE_NOTHING_CHANGED`). A difference claims nothing, and the Effect line stays
  `no readback for this action`. A reading keeps a digest, a length and a count, never
  the text. The first one is taken before anything is borrowed.
- The focus is written after the window is borrowed and right before the keys
  (`aimed`): becoming key can move an app's focus, and so can a click of another session
  that held the window until then.
- A named key of `computer_press_key` without Command borrows the window too
  for `KEY_WAIT_SECS` (0.5 s): giving the window back after a cell name in Excel's name box left
  the Return without effect. A character key is posted as it is, since an active input
  method would take it as the start of a word.
- `AXFocused` is not written to an element that holds the app's focus already, or to
  a combo box whose text field holds it: a second write took the focus out of Excel's name box.
  `took_focus` is set only when it was written.
- A web page, and an element whose surface cannot be told, keeps the plain route
  (`is_native`, asked once for each call). A page takes keys in the background, and
  giving a window back would close the list of suggestions the next key picks from.
- A password field that has the app's focus once the window is key refuses, with nothing
  sent, and so does an app that names no focused element or no role of it.
- The keyboard verbs take turns (`TURN`), from the borrow to the last key: a second call
  would move the focus under the first. One that waits longer than `TURN_WAIT_SECS` (3
  s) refuses with nothing sent. `sky_click` waits for a borrow in the same way. Turns
  are kept for each process: a `kirocrew computer call` in a terminal does not wait for
  the gateway's calls. Right before a borrow, a `sky_click`, a key and each part of a
  text the driver asks the desktop agent's hold again (`served_call.check`), since it
  reads and waits first: a call does nothing more once the person pressed Stop, and a
  new request in the same chat does not let an old call through (`admitted_refusal`).
- While its window is borrowed, or `sky_click` gives it a click, an app calls itself
  frontmost, so
  `apps_macos.is_frontmost` asks the window server for it and not the app
  (`borrowed_fronts`), from before the first record until the app itself says that it is
  not in front any more, or is gone. The takeover check of a desktop run reads that
  probe: a person who types in another app meanwhile does not pause the run, and one who
  brings the target forward does.

Pinned by `test_computer_use_type_text_macos.py` and `test_computer_use_skylight.py`.

Two smaller findings encoded the same way: **the advertised action list lies** —
an `AXScrollArea` advertising `AXScrollDownByPage` returned
`-25205 (kAXErrorActionUnsupported)`, so `scroll` attempts the AX action and
checks the error code; and **the tree walk is ITERATIVE** (an explicit stack), so
a pathological deep tree cannot `RecursionError` inside ctypes.

**When the AX scroll action is refused, `scroll` goes through the scroll bar.**
The fallback chain, in order, starts only when the app refuses the first page. A page
refused after an accepted one ends the scroll on the action's own route: the bar would
be read from wherever the accepted pages left it, so its readback could not say what
the call did, and pressing on would scroll more pages than were asked for.

| Step | Taken when | Result text | Effect |
|---|---|---|---|
| `AXScrollDownByPage` and siblings on the element | always first | `scrolled element N down P page(s)`, or `K of P page(s)` when a later page is refused | could not confirm (no readback for this action) |
| Press the bar's page area (`AXButton` with subrole `AXIncrementPage` / `AXDecrementPage`) once per page | the element, or one of up to three ancestors, names an `AXVerticalScrollBar` / `AXHorizontalScrollBar` that has the page area | `scrolled element N down K of P page(s) with its scroll bar` plus the bar's `AXValue` before and after | confirmed |
| The same press | the bar's `AXValue` cannot be read before the first press or after a press | `pressed the down page area of element N's scroll bar K time(s)` | could not confirm (the value cannot be read back) |
| The same press | the refused action itself changed what the bar reads (read before the action and again before the first press) | `pressed the down page area of element N's scroll bar K time(s) after the refused accessibility action had changed its scroll position (...)`, with the three positions | could not confirm (the value cannot be read back) |
| No press | the bar is disabled (`AXEnabled` false: the content fits) | refused: nothing to scroll | none (a refusal) |
| No press | the bar's `AXValue` is already at the requested end, and read the same before the refused action | `element N is already at the bottom` | no change seen |
| `CGEventCreateScrollWheelEvent` posted with `CGEventPostToPid`, located at the element's centre | no bar or page area, a press refused, or a readable press that moved nothing | `sent a down wheel scroll of P page(s) to element N of 'App' (...)`; refused outright when the element has no frame, or when macOS cannot build the wheel event | could not confirm (no readback for this action) |

A page-area press animates the scroll, so the bar's `AXValue` still reads the old
position right after the press: on TextEdit it read `1.0` at once, `0.85` after
50 ms and `0.0` after 250 ms. Each press is therefore followed by polling until
the position has moved and two reads agree, for at most 20 x 50 ms. The wheel
event is last because nothing confirms it: a pid-targeted wheel event is routed
by the app to the view under the event's location, and TextEdit dropped one aimed
at its own scroll area while the window was not under the pointer.

**Secure fields are a subrole, not a role.** A real macOS password box reports:

```
AXRole    = 'AXTextField'        <- looks like an ordinary text field
AXSubrole = 'AXSecureTextField'  <- the ONLY reliable signal
AXValue   = readable
```

Checking `AXRole == "AXSecureTextField"` — the intuitive check — **misses every
password field**. The driver sets `secure = (role == SECURE_SUBROLE or subrole ==
SECURE_SUBROLE)`, and three protections key off that one flag: `render` emits
`<secure>` for the value (and for the title, which is sometimes the account
name), `policy.check_input_target` refuses `set_value`/`type_text`/`press_key` at
a secure target, and a window containing ANY secure node gets **no screenshot at
all**. Whole-window suppression rather than a blanked rectangle: there is no
reliable way to blank a sub-rectangle of an already-encoded JPEG, and a partial
redaction that missed would be worse than none.

**Every walk cutoff sets a flag, and the capture gate treats "unknown" as
"present".** `MAX_CHILDREN_PER_NODE = 512` bounds one pathological container (a
table with 100k rows) before the global node budget notices. Dropping the tail
silently would leave `saw_secure` reflecting only the first 512 children with
`truncated` False, so `capture_snapshot_image` would have nothing to refuse on and a
password field at child 513 would leave the whole window's pixels capturable. A
capped read therefore sets `truncated`, which already means "there is more of this tree than you were
shown". Detected as `len(children) >= limit` rather than by re-reading the array for
a real count (that would reintroduce the cost the cap exists to avoid), so a node
with exactly the cap many children is treated as truncated too — a false positive
costs one suppressed screenshot, a false negative is the disclosure.

**The truncation note says what stopped the walk** (`walk_stop.py`). The macOS and
Windows walks record one code on `Snapshot.walk_stop` through `walk_stop.reason`, by
what lifts the cut first: a full node budget (`nodes`); the walk's `MAX_WALK_SECS`
time limit before the budget was full (`time`, with `Snapshot.walk_pending`, the
branches of the tree it had not read: macOS stack entries, or Windows elements whose
children it had not read); a child list at `MAX_CHILDREN_PER_NODE` (`children`); on
Windows, a provider that did not list an element's children (`unread`); and on
Windows the depth limit alone (`depth`, which `DEPTH_NOTE` already explains, so no
truncation line is added). A full budget comes first because the rows shown end there
even when the macOS walk's secure-field scan past it then runs out of time. A Windows
time cut between two parents ends the walk there, so its count stands. Only a budget
cut names a remedy argument: `computer_get_state` with a larger `max_tree_nodes`, and
only below `MAX_TREE_NODES_LIMIT`. When the rows were also cut to the response size it
says what a larger budget does then: the reply keeps its size, but the walk can reach
the focus or content that is shown ahead of these rows. A time cut says to read
again once the app is idle and that a larger budget does not help, because a larger
budget only makes the next walk longer. For the cuts a budget does not lift,
`walk_stop.window_note` replaces `TRUNCATED_WINDOW_NOTE`, which asks for a higher
budget, with `CUT_WINDOW_NOTE`, which points at the tree's own note. A walk that
records no code (the Linux driver, a backend-built snapshot) keeps the plain
`[tree truncated at N nodes]`. The element lookup's early stop records none, since
its walk is never shown. Pinned by `test_computer_use_walk_stop.py`, which also runs
each walk's reason through its snapshot builder.

**And that suppression ANNOUNCES itself** (`TRUNCATED_WINDOW_NOTE`, emitted by
`render._render_image_note`). Truncation is the NORMAL state for a Chromium/Electron
window at the shipped 1200-node default (Chrome measured 1475 nodes), so without the
note `screenshot: true` on Chrome, Slack or VS Code would silently return nothing —
the retry loop `SECURE_WINDOW_NOTE` and `OBS_SUPPRESSED_NOTE` exist to prevent.
The note names the remedy (raise `max_tree_nodes` / `max_tree_depth`), because
unlike the secure case this one is fixable by the caller, and it is checked AFTER
`has_secure` so a window that is both keeps the more specific reason. The shipped
`FakeComputerUseBackend` mirrors the refusal too, so deleting the production branch
turns the suite red.

**It fires only when an image was actually REQUESTED** (`walk_budget.want_image`;
`None` — an unstamped, backend-built snapshot — still announces, since there the
request is unknown and a spurious note is cheaper than a silent omission). Without
that condition the note inverts into the same defect: every mutating action's refresh
walk forces `want_image=False` by design, so a successful click on a browser window
would come back announcing the suppression of an image nobody asked for and telling the
model to "re-run with a higher `max_tree_nodes`" — an argument mutating tools do not
accept. Both directions are
pinned by `test_computer_use_snapshot.py::TestASuppressedScreenshotAlwaysSaysSoWhy`,
including one case through the real `dispatch_tool` path, because neither is visible
to a `render_tree` unit test on its own.

**A capture that RAN and attached nothing says why too** (`Snapshot.image_omitted`,
read by `render._render_image_note`). The two notes above are refusals decided before
any capture. After them a capture can still attach nothing: on every platform the one
blank-frame check (`blank_frame.has_content`, below) drops a frame that drew no distinct
pixels as `OMITTED_BLANK_FRAME`, kept apart from a failed capture (on Windows
`_capture_window_bitmap` raises `BlankFrame` for a `PrintWindow` frame of a swapchain
window such as WindowsTerminal, where a failed GDI call returns `None`; on macOS
`capture_window_jpeg` raises it for a frame in one colour or fully transparent, before
it is encoded); on Windows a minimized window is
refused up front, a layered window is never asked to paint, and a capture that misses
its deadline is given up; on macOS a window that moved, changed size, closed, changed
owner or could not be read around its capture, in both tries, is dropped (`capture_identity`, below); wherever a backend captures, a native call, the encoder or the spool can fail
(`capture_macos`'s empty-encode and failed-persist exits, the driver-runtime backend's
missing or unconvertible PNG, `service._persist_image`'s spool failure). A snapshot
returned unchanged from any of them renders as the tree, no screenshot and no reason —
the retry loop again. The exits that know why stamp a specific `OMITTED_*` code
(`OMITTED_BLANK_FRAME`, `OMITTED_MINIMIZED`, `OMITTED_OFF_SCREEN`, `OMITTED_LAYERED`, `OMITTED_CAPTURE_FAILED`, `OMITTED_WINDOW_CHANGED`) on the snapshot
they return, and `service.snapshot` fills in `OMITTED_CAPTURE_FAILED` at the seam every
backend passes when a requested, permitted capture arrives with no image and no code,
so a backend that stamps nothing cannot produce the silent shape for a permitted
capture (a frame withheld for `WITHHELD_NO_WINDOW` is still unannounced). The renderer
maps
the code through
`IMAGE_OMITTED_NOTES` to `BLANK_FRAME_NOTE`, `MINIMIZED_WINDOW_NOTE`,
`LAYERED_WINDOW_NOTE`, `CAPTURE_FAILED_NOTE` or `WINDOW_CHANGED_NOTE` where the other
notes go. One code is stamped where no capture
ran: routes `wa` and `wx` of the native Linux driver have no verified capture route,
so every snapshot there carries `OMITTED_NO_CAPTURE_ROUTE`, whatever the window
holds and whether an image was asked for (`linux_wayland.snapshot` for a frame on
route `wa` or `wx`, `LinuxBackend.snapshot`'s X lane for an X client on route `wx`),
rendered as `NO_CAPTURE_ROUTE_NOTE`. The field carries a code and never the
text: the note is appended after the redaction pass, so every line that can appear there
must be one `render` owns, and an unrecognised code falls back to the generic failure
note rather than to silence or to the stamped string. The note appears after the secure
and truncated notes (which keep precedence, so each note's "the tree above is complete"
holds by construction), only when the walk requested an image, and only when no image is
attached. `OMITTED_NO_CAPTURE_ROUTE` is the exception and comes before both: no capture
runs on that session whatever the window holds, so neither a password field (an
unproven GTK 4 or Qt text field counts as one) nor a larger tree budget is the reason,
and naming either would send the model to close a dialog or re-walk for a picture that
never comes. A walk that asked for no image (`screenshot: false`, or a refresh walk)
gets no image note, except that the secure note shows whatever was asked: on a
session with no capture route the no-capture note takes its place there too, so
routes `wa` and `wx` (X clients and frames alike) say the same thing with and
without `screenshot: false`. Route `x` has a capture route and stamps no code, so a
secure field there keeps the secure note, which is the reason no picture would come.
After a cut-off walk it is `NO_CAPTURE_ROUTE_CUT_NOTE`, which leaves out
that the tree is complete. The blank-frame note states only what the gate measured, not a diagnosis: a
uniform frame is what a swapchain surface produces, and also what an unprobed minimized
window or an empty window produces. The notes carry no path and no pixel data, and there
is still no `BitBlt` fallback. Pinned by
`test_computer_use_snapshot.py::TestADroppedCaptureSaysWhy` (render, including the
unknown-code fallback, and the no-capture note in the secure note's place with no
image asked for), the unproven-field cases of `test_computer_use_linux_wayland.py` and
`test_computer_use_linux_xwayland.py` (routes `wa`, `wx` and `x`, each with and
without `screenshot: false`), `test_computer_use_capture_windows.py::TestCaptureSnapshotImageEndToEnd`
(each Windows exit), `test_computer_use_capture_windows_guards.py` (the layered
refusal and the deadline), the degradation cases in `test_computer_use_capture.py` and
`test_computer_use_capture_identity.py` (macOS), `test_computer_use_blank_frame.py`
(the blank check and the macOS blank exit),
`TestScreenshotSpoolNamesAreUnique::test_a_spool_failure_still_degrades_to_a_tree_only_result`
(the spool) and `test_computer_use_floors.py::TestCaptureFloor` (the seam stamp, a
backend's own code kept, and no stamp for an unwanted or withheld image).

**Every refusal is audited, including exits before the audit-only gate.** There are
two audited exits and no third: `_refusal` handles failures that can quote the
desktop (stale indices, target-policy and driver failures) and applies the observation
shim plus redaction; `_static_refusal` handles package-owned prose about the caller's
request (an unknown tool, a disabled feature, a missing `element_index`, or a malformed
pointer request). Both emit a `refused` `log_tool_invocation` with the tool name and
**no resources**, so the audit line records the attempt but never copies desktop text.
An AST test asserts no other function in the module constructs the `Error: ` prefix.

**Keyboard input refuses when the target will not take focus.** Both keyboard
tools require `element_index` precisely so the addressed element can be inspected
for that flag — and the macOS driver sets `AXFocused` on it before typing so the
keystrokes land there. That focus attempt used to be best-effort: on failure it
logged at debug and typed anyway, which delivered the input to whatever the app
focused LAST — an element no check ever saw, and possibly the password box the
refusal above exists to protect (reviewer finding). `type_text` and `press_key` now
return a failed `DriverResult` naming what did *not* happen ("the keystrokes were
NOT sent"), because a model told only "focus failed" would assume the input landed
and go verify a change that never occurred.

**A background Cmd chord that is a menu shortcut goes into the named window on macOS, and
any other is sent with a caveat.** An app looks a chord up in its menus while it has a key
window. Without one, Cmd+A posted to a background TextEdit left the selection unchanged.
Posted while its window was borrowed (`macos_skylight.key_window`), measured on macOS 26
with another app in front: Select All, Copy and Undo acted in TextEdit, Word and
PowerPoint, Save wrote the file in Word and PowerPoint, Select All and Copy acted in
Preview, and with two TextEdit documents open Undo changed the one that was borrowed. The
app in front and the pointer stayed. So for a key carrying the Cmd modifier the macOS
driver asks `apps_macos.is_frontmost` before anything is sent, and when the app does not
read as frontmost it asks `menu_bar_macos.background_item`:

- **A browser or an Electron app keeps the key route**, since its Cmd chords reach the
  page or the app's own handlers as well as the menu: a bundle id in
  `menu_bar_macos.BROWSER_BUNDLE_IDS`, or a bundle that ships
  `Contents/Frameworks/Electron Framework.framework`, read fresh through
  `apps_macos.bundle_of`.
- **Otherwise the app's menu bar is read**, skipping its first item, the Apple menu,
  which belongs to the system. An item's shortcut is its `AXMenuItemCmdChar` with
  `AXMenuItemCmdModifiers`, turned by `menu_bar_macos.item_chord` into the
  `(keycode, flags)` pair `macos_keyboard_layout.parse_key` gives a chord on the same
  table of the current keyboard layout, so `cmd+shift+s` and an item drawn as
  Shift-Cmd-S compare equal, and a letter's case never adds Shift. The
  chord's Fn and Caps Lock bits are left out of the comparison. The first item that
  matches, in menu order, is the chord's item.
- **The chord is posted into the borrowed window**, after the focus write when the call
  names an element. When the window cannot be borrowed, the chord refuses with nothing sent
  and the focus as it was (`WHY_NO_WINDOW`). The app acts in the window that has its keys, so
  an Undo sent while the person turned to a second document would change that one: the keys
  have to go to the window of the call (`other_space_macos.has_keys`), as for text. The result
  names the item and says that it was sent. What it did there is for the next
  `computer_get_state`: a copy or a save changes no text, so no reading would prove it.
- **No item is pressed in its place.** `AXPress` on Select All, Copy, Undo and Save
  answered success and did nothing in TextEdit and Preview. An item also reads as it was
  when its menu was last open: a Copy that worked read as disabled. So the item's enabled
  state is not asked.
- **Quit, Close, Hide and Minimize refuse** (`menu_bar_macos.why_not`), since the window the
  agent works in would be gone. The item is known by its `AXIdentifier`, its action's name,
  which no language and no changed shortcut alters: AppKit's (`performClose:`, `terminate:`)
  and those Word and Excel give (`QuitApplication_MenuItem`). Any other named item is sent.
  Finder and TextEdit number theirs (`_NS:428`), which says nothing, so in such an app only the
  usual editing chords are sent (Save, Undo, Redo, Select All, Copy, Cut, Paste, Find, Bold,
  Italic, Underline). The rest refuses with that reason (`WHY_UNNAMED`): it could be a Close
  that a person put there. Known limit: a Close that a person put on one of these very chords
  is sent. Titles are translated, and nothing else in the menu tells it apart.
- **A walk names nothing past its bounds**: `MAX_MENU_ITEMS` items, `MAX_MENU_DEPTH`
  menu levels below a bar item, or `MENU_READ_BUDGET_SECS` of reading. An item whose
  character no key of the current layout types (an arrow, a function key, Delete) is
  never matched. A menu bar that cannot be read names nothing too. In each of these cases
  the key is sent as below.

A chord that is not refused is posted, and when the app is not frontmost the result
keeps `ok=True` but says macOS may have ignored it and names the element routes, the
arrow keys, `home` and `end`, and `sky_click`. The
caveat is the probe read before the post, so it says the app "was not the frontmost app
when the shortcut was sent": the app can still come to the front afterwards, which the
same result then reports. An unreadable `AXFrontmost` gets the caveat too, worded as
"may not have been the frontmost app", and reaches the menu check as not frontmost.
Plain keys get no caveat and read no menu.
The `computer_get_state` tree stays window-scoped: `menu_bar_macos` is the one reader
of `AXMenuBar`, so a menu item is never an `element_index` target.

**An action that operates a control refuses on macOS when the control reports
disabled right now.** The walk renders `(disabled)` from `AXEnabled`, but that value
is as old as the snapshot, and a control can turn disabled before the action arrives.
Acting anyway is worse than refusing, because AX answers success for a press that a
disabled control ignores, and the model then reports a change that never happened.
Measured on macOS 26.7 with a throwaway AppKit window: `AXPress` on a disabled
`NSButton` returned success and its action never ran, and so did a press on a button
that turned disabled after the walk. `AXPress` on a disabled WebKit button returned
success and its click handler never ran. `AXIncrement` on a disabled `NSSlider`
returned success and the value did not move. In Script Editor, `AXPress` on the
disabled Stop button returned success both in the background and frontmost. So the
macOS driver reads `AXEnabled` on the live element right before the accessibility
click's press ladder and before a governed `computer_perform_action`, and refuses with
`disabled_target.ERR_TARGET_DISABLED`, which says nothing was sent. The governed
actions are `types.AX_ENABLED_GOVERNED_ACTIONS`, the ones that operate the control:
the press ladder (`AXPress`, `AXConfirm`, `AXOpen`), `AXPick`, `AXIncrement` and
`AXDecrement`. The left-button click names the verb its ladder would have sent first
(the first of `AXPress`, `AXConfirm` and `AXOpen` the element advertises, else
`AXPress`). The read is live, not `ElementRec.enabled`, so a control that turned
enabled after the walk is pressed, not refused.

**Every other action goes ahead on a disabled control,** because its enabled state
does not govern them. Measured: a disabled WebKit button below the fold honoured
`AXScrollToVisible` and scrolled into view, so refusing it would refuse work that
succeeds. A right click (`AXShowMenu`) is a different gesture from a press. The probe
could not show a context menu opening through `AXShowMenu` in a background AppKit
window, enabled or disabled, so there is no evidence to refuse it on, and it goes
ahead.

**It fails open on purpose: only an explicit `AXEnabled` false refuses.** Many elements
carry no `AXEnabled` at all (a window answers `-25205`), and an unreadable or
non-boolean value says nothing about the control, so all of those go ahead, as the walk
renders them enabled. `macos_driver._reports_disabled` makes that read, and
`_refuses_while_disabled` adds the action rule on top of it. The click ladder's last
rung applies the same rule to every ancestor it climbs through, framed or not, so it
stops at a disabled enclosing control instead of pressing it or a larger container,
and the click returns the same refusal. The page-area scroll uses the read alone to
refuse on a disabled scroll bar, and sends its page-area `AXPress` with no read of its
own, because its result rests on the bar's position read before and after the press,
not on the press's answer. A governed action through the click or
`computer_perform_action` costs one AX read, plus one for each ancestor the last rung
climbs through, and any other action costs none.
The other direction is an app that reports a stale `false` for a control that would
work. Measured in Script Editor: every one of the 30 elements in a document window
read the same `AXEnabled` in the background and frontmost, so none would be refused
only for being in the background. Other apps were not measured. The refusal
still names that case and asks for the app to be brought to the front, because the
driver never raises a window on its own. The wording lives in `disabled_target.py`, so
another driver that makes the same check refuses in the same words.

### Threading

The gateway is async and the native work is blocking, so every dispatch is
offloaded once, onto computer use's own pool:
`await run_dispatch(fn, refuse)` (`computer_use/dispatch_pool.py`) submits `fn` to
`dispatch_executor()`. Both `tools.dispatch` and the gateway handler's
`_dispatch_off_loop` use it, with `tools.refuse_while_stopping` as `refuse`. The
setup handler's `verify` (the desktop check) uses it too, with its own refusal
(`computer_use_setup.STOPPING_TEXT` in a `temporarily_unavailable` document): a
check is not a tool call, so it writes no tool-invocation row.

A native call into another program cannot be cancelled once it starts, so a hung
target holds its worker until it answers. On macOS each accessibility call waits at most
`AX_MESSAGING_TIMEOUT_SECS`: every element that enters the process gets it before its
first read (`macos_ffi.ax_bound`), a click-ladder action sets it on the pressed element
itself (see [The Effect line](#the-effect-line)), and the first call that runs it out
ends the snapshot or lookup it is part of. On Windows,
where the system's client supports it, each UI Automation call is bounded by the
client's transaction timeout (`UIA_TRANSACTION_TIMEOUT_MS`, 5 s), and
a call into a window that does not answer is refused before it starts (see
[A call into a window that does not answer](#a-call-into-a-window-that-does-not-answer)).
A `PrintWindow` capture, which asks the window to paint itself, is not bounded by the
OS, so it runs on a capture pool of its own and the dispatch waits for it at most
`CAPTURE_DEADLINE_SECS` (see [A Windows capture never waits on a hung window](#a-windows-capture-never-waits-on-a-hung-window)).
That is why the pool is computer use's own:

* **Not the default pool.** A few wedged desktop calls there would starve every
  other `run_in_executor(None, ...)` user in the gateway and the loop's own
  `getaddrinfo`. (The handler's *config* reads and writes do use the default pool:
  short, bounded filesystem work.)
* **Not `subprocess_executor()`.** That pool runs the gateway's teardown: the last
  save of open chats, the SEL and `gateway.log` flushes before exit, and on Windows
  every process kill (`kill_pid_async`, `kill_process_tree_async`). Enough wedged
  computer-use calls there would hold every worker and stall all of them. On their own
  pool they can stall only computer use.

What the pool promises:

* **At most `MAX_DISPATCH_WORKERS` (4) calls run at once**, the concurrency proved
  below. A later call queues behind them. While all four are stuck, the shim gives up
  after its 90 s `INVOKE_TIMEOUT_SECS` and reports the gateway as unreachable.
* **A stop starts no queued call.** Once the process-wide `kiro_crew.shutdown_event`
  is set (a signal, the dashboard's stop and every watchdog that stops the gateway set
  it before the graceful shutdown starts), a call made after that, and a call still
  queued then, never reaches its driver. Each is answered at once with `Error: ` +
  `tools.ERR_STOPPING` ("Kiro Crew is stopping, so this call was not started and
  nothing was sent to the app ...") and a `refused` SEL tool-invocation row. A worker
  can take a queued call after the stop is set and before the event loop cancels it,
  so the worker reads the stop again right before it starts the call and the call is
  refused the same way. A call already running cannot be cancelled, so it finishes and
  returns its own answer. The
  graceful shutdown waits for the dashboard's in-flight requests, so it waits only for
  those running calls, under its `GRACEFUL_SHUTDOWN_SECS` (10 s) budget. Without the
  refusal, a call queued behind four stuck ones would start its own wait when they
  return, the stop would run out its whole budget, and the queued callers would be
  cut off with no answer and no SEL outcome row.
* **A stuck call never holds an exit.** The workers are left out of the interpreter's
  exit join (`join_at_exit=False`, see
  [platform-compat](../common/platform-compat.md)), and the pool's `atexit` handler
  cancels queued calls and waits for none. The gateway itself leaves through
  `os._exit`.
* **Per-thread native state is bounded too.** On Windows each worker keeps its own COM
  apartment and UI Automation client (`windows_ffi_com`), so the pool size caps how
  many exist. A backend swap releases every client from its own thread, so a call
  uses its client through `held_automation()`, which takes a reference of its own
  under the lock the swap claims the clients with: the swap drops only the cache's
  reference, and a running snapshot walk or hit test keeps a live client until it
  returns.
* **A capture never holds a dispatch worker past its deadline.** The capture runs on
  `capture_bound.capture_executor()` (four `mc-capture` workers, also left out of the
  exit join), never on this pool, so a dispatch never waits on a worker of its own
  pool. A capture given up on keeps its capture worker until the window answers.

Pinned by `test/test_computer_use_dispatch_pool.py`: both call sites run on the pool,
teardown still gets a `subprocess_executor()` worker while every dispatch worker is
wedged, the pool runs no more than its cap, a stop refuses a queued call at once with
its SEL row while the running calls finish, a call made once the gateway is stopping
is never handed to the pool, a process whose call never returns still exits, and no
computer-use module names `subprocess_executor()`.

Verified safe:
4 concurrent AX walks in threads returned identical node counts (146, with no CF
thread-safety corruption) while an asyncio heartbeat logged **40/40** ticks, so
the loop never stalled. The AX messaging timeout above is what bounds the
worst case of a hung target app holding a worker on macOS.

The `global` point guard's hit test runs without that cap too.
`macos_ffi.ax_system_wide` sets no timeout on the system-wide element, because a
timeout set there becomes the default for every element in the process and would
change every snapshot read. So `AXUIElementCopyElementAtPosition`, and the window read
on the element it returns, run under the process default, which the header does not
state and which has not been measured here. The hit test asks the app under the pixel,
which need not be the target. A hit test that times out answers an AX error, which
refuses the point and so ends the gesture there; the window read on an element of the
target can add its own wait, and an app that answers slowly but inside the default
costs that wait at every point the walk grants. The bounded executor is what contains
it.

#### One real-pointer gesture at a time (the pointer lane)

Every session in the gateway drives the same real cursor. A `global` click or drag is a
sequence of events posted to the system with no window in it (`SendInput` on Windows,
the HID tap on macOS), so two sessions posting at once interleaved their events on the
one cursor, and one session's click could land in the other's window.
`service._pointer_lane` holds one process-wide lock (`_POINTER_LANE`) around
`backend.click` and `backend.drag` for a request whose `moves_pointer` is true, on a
driver that sets `serializes_real_pointer` (the native macOS and Windows drivers).
`service._aimed` takes it first, then checks the gesture's points against this
session's snapshot and the window as they are now (`check_point_frame`, and the bounds
floor on a backend that does not confine natively), then calls the driver, which runs
its whole gesture inside the lane, from its confinement check (`hwnd_owns_point` on
Windows; on macOS `point_verdict`, with the look-past, over a window list it reads
before and after its hit tests) to its last posted event. So each gesture is checked against the screen it
is posted to, after any wait for the lane.
A second gesture waits for the lane up to `POINTER_LANE_WAIT_SECS` (15 s, past the
slowest drag a driver posts) and then raises `ERR_POINTER_LANE_BUSY` with nothing sent.
The lane is released when the driver returns or raises.

This is not the single-flight gate the wedged-call decision rejects. The lane holds
only the gesture, which reads the window list and posts input, so a hung app cannot
keep it. Every route that calls into an app (an element action, a UIA pattern, an
`app_post` or `sky_click` point) never enters and is never delayed, and so does every
gesture on a driver without the flag. The one app call inside is the macOS guard's
accessibility hit test, which runs under the process's default messaging timeout and
ends the gesture at its first error, so a hung app under the pixel holds the lane for at most that one
wait. Pinned by
`test/test_computer_use_pointer_lane.py`: which drivers set the flag, the bound, a
refusal with nothing sent, a release after a driver refusal or exception, the routes
that never enter (on macOS `app_post` and `sky_click` too), a macOS gesture's window
read, one verdict and posts inside the lane, a window rect that left the point while
the gesture waited, and a second session's gesture that starts only after the first
one ends; and by `test_computer_use_point_frame.py` for a window that moved, closed or
outlived its snapshot while the gesture waited.

### A call into a window that does not answer

A Windows app that has stopped answering would hold every call sent into it, and a
retry would only park a second worker behind the first: calls into one window's thread
are served one at a time. Measured on a Windows host with the `CUIAutomation8` client:
UI Automation timeouts into one hung window serialize, the k-th waiting about k times
the connection timeout, and two walks into one app never overlap. Three checks keep a
stuck app from costing more than the calls already inside it. Each runs before its
call sends anything, so the refusal they share can say nothing was sent.

* **The client bounds every call, where the system's client supports it.**
  `windows_ffi_com.automation` first builds `CUIAutomation8` asked directly for
  `IUIAutomation2`, then sets `put_ConnectionTimeout` to `UIA_CONNECTION_TIMEOUT_MS`
  (2 s, the default) and `put_TransactionTimeout` to `UIA_TRANSACTION_TIMEOUT_MS` (5 s,
  down from the default 20 s), vtable slots 61 and 63, after the last `IUIAutomation`
  slot (57). Microsoft documents `IUIAutomation2` and `CUIAutomation8` from Windows 8.
  An earlier note recorded `E_NOINTERFACE` for that pair on a Windows 11 host.
  Measured on a Windows Server 2025 host (build 26100.33674, the build Windows 11 24H2
  shares, `UIAutomationCore` 7.2.26100.1): `CoCreateInstance` for the pair answers
  `S_OK`, the connection timeout reads 2000 ms and the transaction timeout 20000 ms
  before the puts, both puts answer `S_OK` and read back 2000 and 5000, the setting
  holds for the whole process, and `ElementFromHandle` into a hung window returned
  `UIA_E_TIMEOUT` (0x80131505) about 1 s after a 1000 ms connection bound, where the
  older `CUIAutomation` class ignored the setting and waited on. A put that fails is
  logged and the client kept, with the interface's defaults. Where the pair does not
  answer (a failing HRESULT, or `S_OK` with no object), the client is the one computer
  use built before the timeouts: `CUIAutomation` as `IUIAutomation`, with UI
  Automation's own defaults and no timeout put, and the fallback is logged once per
  process at warning with the HRESULT. `vcall` resolves an `IUIAutomation2` slot only
  on a client created as that interface (`_is_iuiautomation2`), so no slot past the end
  of the older table is read. On that client a provider that never answers holds one
  pooled worker until it does, as before, and no call returns `UIA_E_TIMEOUT`, so the
  timed-out Effect line is not available there; the probe and the gate below still
  refuse new calls into that window. When neither client answers, `automation` raises
  `ComputerUseUnsupported` naming both HRESULTs. A burst of calls into a hung window was
  also measured answering `E_FAIL`, which reads as an ordinary provider failure.
* **The window must answer one `WM_NULL`.** Before every walk and lookup
  (`snapshot_windows._answering`, used by `build_snapshot` and `addressed`) and before
  `PrintWindow`, `windows_ffi.window_responds` sends
  `SendMessageTimeoutW(root, WM_NULL, 0, 0, SMTO_ABORTIFHUNG | SMTO_BLOCK,
  RESPONSE_PROBE_MS)`. `RESPONSE_PROBE_MS` is `UIA_CONNECTION_TIMEOUT_MS` (2 s), so
  the probe refuses no window that answers within the connection timeout, except one
  the system already counts as hung (no message read for five seconds), for which
  `SMTO_ABORTIFHUNG` returns at once. The last error is reset before the send, and a
  zero return counts as not answering when its last error is `ERROR_TIMEOUT` (1460, a
  send that waited out the bound) or still 0 (the send that `SMTO_ABORTIFHUNG` cut
  short): the walk is refused with no UI Automation call, and a capture reports
  `CAPTURE_FAILED_NOTE`. Measured on a Windows Server 2025 host against a window whose
  thread stopped reading messages: one second in, the send returned 0 after 2 s with
  1460; from about five seconds in, once `IsHungAppWindow` read True, it returned 0
  within a few milliseconds and left the last error at 0. Let through, such a window
  goes on to `ElementFromHandle`. Where the system's client supports it, that call
  fails after the 2 s connection timeout with `HRESULT_FROM_WIN32(ERROR_TIMEOUT)`
  (0x800705B4) rather than the not-responding text, and concurrent calls into it wait
  2 s each in turn; on the `CUIAutomation` client each waits until the window answers.
  Any other zero return (5 when UIPI blocks the send, 1400 for a handle that died after
  the liveness check) is logged at debug and the call goes on, bounded by the
  client timeouts where the system's client supports them, or by the capture deadline
  and the gate, so it fails with its own text rather than as not responding. A Windows-only
  test sends the probe through the real `user32` to a message-only window whose thread
  read its queue once and then reads no message, and expects a refusal no sooner than
  the bound and within the bound plus a slack, and an answer once the thread pumps.
  `IsHungAppWindow` is not used: it reports only a thread silent for five seconds, and
  Microsoft documents it as not intended for general use. The probe asks the thread
  that owns the root window. For
  a packaged app hosted in `ApplicationFrameHost` that is the frame's thread, so a hang
  inside the hosted app is left to the client timeouts, where the system's client
  supports them, and the gate. How the probe answers for a window of a higher-integrity
  process, where UIPI filters window messages, has not been measured. The probe is a
  check before a call only: a reply says the thread read one message, not that an
  earlier call did anything, so it never produces an Effect and is never evidence that
  an action landed. `_answering`, `capture_windows._capture_in_scope` and the live
  stream's check before a frame (`live_capture_windows.live_frame`, which passes
  `timeout_ms=LIVE_RESPONSE_TIMEOUT_MS`, 250 ms; the other two keep the default) are its
  only callers, which `test_computer_use_windows_responsive.py` pins by a source scan.
* **One gate per window.** `stuck_windows` is keyed by the root HWND
  (`AppRef.window_id`, the `GA_ROOT` of the listed window), never by pid, backend,
  process or session. Every walk, every lookup with the pattern call it yields to, and
  every capture holds an entry from its start until its native call returns. A new call
  into that window is refused at once when an earlier entry was given up at its deadline
  (the capture's) or has been held for `STUCK_AFTER_SECS` (5 s, the transaction timeout
  where the client has one, and the capture deadline). A concurrent call into a window
  whose earlier entries are younger than that is admitted, and nothing is kept once an
  entry leaves, so there is no cooldown. An entry spans a whole walk or lookup, which is many UI Automation calls:
  a healthy walk of a large or slow window can run past `STUCK_AFTER_SECS` (the walk
  alone may take `MAX_WALK_SECS`, 10 s, before each element's secure flag is read live),
  and a concurrent call into that window is then refused as not responding until the
  walk returns. The gate is the one owner of "stuck": `capture_bound` keeps no set of
  its own.

A UI Automation read that returns `UIA_E_TIMEOUT` (resolving the window, a cache
refresh, a live property such as the secure flag, a pattern lookup, the read-only,
enabled, expand-state and scroll-position pre-reads, and a coordinate click's hit test,
its climb and its `CompareElements` check) raises `windows_ffi.UiaTimedOut`, which
`_answering` turns into the same refusal. `point_hit_windows.hit` runs inside
`_answering` itself, and `confirm` inside the driver's lookup. The enabled pre-read,
which passes every other failed read over, raises a timeout too, so a window that does
not answer is not sent the call. A timed-out pattern lookup is never read as
"unsupported", which would send the ladder on to a different gesture. The refusal is
`stuck_windows.ERR_NOT_RESPONDING`: "`<app>` is not responding: its window did not
answer, so nothing was sent to it. Wait a few seconds and try again, or tell the user
the app is stuck". It names no other click route: a pointer click lands on whatever is
on screen there, and the stuck app would not answer it either.

An action that returns `UIA_E_TIMEOUT` (`Invoke`, `Toggle`, `Select`,
`DoDefaultAction`, `Expand` or `Collapse`, `SetValue`, `Scroll`), which only a client
with the timeouts returns, was sent and may have landed. It ends the ladder with an ok
result whose fact is `READBACK_TIMED_OUT`, so the Effect line reads `could not confirm
(the app did not answer in time; the action may have landed)`. A scroll that stops
answering after a page says how many pages were sent, and a read that times out before
a later page, or the position read after the last one, is that same case, never the
refusal. A `SetFocus` that times out still
refuses the keystrokes, with `took_focus` unknown because the provider may have moved
focus, and the focus readback after a `SetFocus` answers "not focused" rather than
raising. Whether the transaction timeout
ends a pattern call whose provider pumps a modal inside `Invoke` has not been measured.

Where the system's client has no timeouts, the probe and the gate still refuse a new
call into a window that does not answer, or that an earlier call has held for
`STUCK_AFTER_SECS`, but a call already inside it holds its worker until the app answers.
A strict hold, refusing every second call into a window while one call into it is in
flight, is not built.

Pinned by `test_computer_use_stuck_windows.py` (the gate on a manual clock),
`test_computer_use_windows_responsive.py` (the probe, every public entry that reaches a
window, the hit test included, refused before its first UI Automation call, a retry into
a stuck call refused at once and a concurrent one admitted),
`test_computer_use_uia_timeouts.py` (the client and its fallback, every read that raises
and every action that reports `timed_out`) and `test_computer_use_windows_point_hit.py`
(the hit test, its climb and its comparison timing out).

---

## Screenshot pipeline (measured, not guessed)

Capture and encode are **100% in-process ctypes** —
`CGWindowListCreateImage` → ImageIO `CGImageDestinationCreateWithData` /
`AddImage` / `Finalize` with exactly two option keys
(`kCGImageDestinationImageMaxPixelSize`, `kCGImageDestinationLossyCompressionQuality`).
No subprocess on the observation or input path, and therefore no Pillow
dependency (Pillow is declared in neither `setup.cfg` nor `pyproject.toml`). Every
spawn site in the package has a
`test_spawn_audit.py::BENIGN_SPAWNS` entry and is structurally bounded: `overlay.py`
launches the cursor renderer (`sys.executable -m <module>`, no agent-supplied
argument), the three `launch_*.py::spawn_detached` sites (Windows, macOS and
Linux) are `computer_launch_app`'s whole purpose, because opening an application IS
creating a process, `private_desktop.py` starts the private desktop's programs, and
`ax_trust_probe.py` runs the send gate's fresh Accessibility read
(`sys.executable -P -m <module>`, no argument). None of them carries an agent-supplied
argv: `test_computer_use_unsupported.py` pins the exemptions, the overlay's and the
grant read's argv, and the Windows and macOS argv by source, and
`test_computer_use_launch_linux.py` pins the Linux argv, the Exec line of a
root-owned desktop entry. All of
`img`/`data`/`dest`/`opts` and every CFNumber/CFString are released in a
`finally`, including when `Finalize` returns `False` (which degrades to a
tree-only result rather than raising).

Compression defaults are computer use's **own** 1280px / q55 — deliberately NOT
browse's 1920/q70 — because the accessibility tree is the primary channel and
the image is corroboration. Measured on a real 1840x872 window:

| Width | Quality | Bytes | ~Tokens as base64 | ~Vision tokens (w x h / 750) | Note |
|---:|---:|---:|---:|---:|---|
| 1840 (orig PNG) | n/a | 123,343 | 41,115 | 2,139 | unusable |
| 1920 | 70 | 48,889 | 16,297 | 2,139 | browse's defaults, only 60% off |
| **1280** | **55** | **24,766** | **8,256** | **1,036** | **shipped default**, visually verified fully legible |
| 1024 | 55 | 17,918 | 5,973 | 662 | still readable, tighter |
| 800 | 40 | 10,781 | 3,594 | 404 | small text starts to soften |

The base64 column is what the bytes cost as text. A model that reads the file as an
image is billed by area instead, about width x height / 750 tokens (1280 x 607 here),
so a read costs about 1,000 to 2,000 tokens. That cost is not paid once: the image
stays in the conversation history, so every later request carries it again, and the
read itself is one more request. The skill and the server instructions state it that
way. The 1920 row is the window at its own 1840 x 872 size. The Windows encoder only
scales a frame down. The macOS one also scales a smaller frame up to the edge it is
given: a 320 x 184 point window (640 x 368 pixels on a Retina display) encodes at 1280
x 736, and at 2000 x 1150 under a 2000 limit.

**A frame keeps to the pixel budget a vision model reads.** A model reads an image
past about 1.15 megapixels only after scaling it down, so a larger frame costs more
than the model reads and the scale the screenshot note prints does not match the image
it reads: a point taken off a 1280 x 960 frame shrunk to 1.15 megapixels lands 3
percent short, 26 points at the far edge of an 800 x 600 window. On macOS and Windows
the driver encodes at `capture_macos.budget_long_edge(window_bounds,
screenshot_max_px)`, the longest edge whose frame of the window's shape stays inside
`SCREENSHOT_PIXEL_BUDGET` (1,150,000) with the two pixels the capture and the encoder
add to the short side by rounding. A window as wide as the 1840 x 872 one keeps 1280;
a 4:3 window takes 1236 instead (1236 x 927), a square one 1071, at the default and at
the 2000 ceiling alike, so raising `screenshot_max_px` widens only wide windows. Only
the shape counts, so the edge is the same in points and in pixels, and a window with
no size keeps `screenshot_max_px`. The Linux driver is unchanged.
`test_computer_use_token_budget.py::TestTheFrameKeepsToThePixelBudget` pins the edges,
that every shape stays inside and takes the whole budget, and that both drivers hand
the edge to the capture.

The 1280/q55 output was decoded and inspected: every sidebar label, filename,
toolbar icon and the selected-item highlight are clearly readable. For contrast,
the reference runtime attached a native-resolution PNG unconditionally and no
parameter capped it — a Slack window measured **~437KB base64 ≈ 109K tokens** on
one call.

Files land in `os.path.join(tempfile.gettempdir(), "kirocrew-computer-shots")`
(the idiom its test pins by source text), created `mode=0o700`, each file passed
through `platform_compat.restrict_to_owner`, ring-trimmed to
`SCREENSHOT_KEEP = 200`. Only the **path** is ever relayed; the bytes never enter
a result.

On Linux that folder is used only when `os.lstat` shows a real directory this account owns
(`service._own_spool`, through `platform_compat.stat_owned_by_current_user`), and the
mode is re-asserted only on such a folder. The name is fixed and the Linux temp folder
is shared, so another account (an attacker, or a second Kiro Crew user) can hold it
first. The spool then moves to `$XDG_RUNTIME_DIR/kirocrew-computer-shots` when the
runtime folder is a directory this account owns that no other account can write into;
otherwise the capture degrades to the tree-only `capture_failed` result. Known limits
of that fallback: the ring sits in the RAM-backed runtime tmpfs; with linger off, a
sandboxed runtime started before logind remade `/run/user/<uid>` may not see the
folder; and a filesystem that reports another owner for this account's folders
(vfat, exFAT, a squashed share) always takes it.

**The window is re-read around the capture** (`capture_identity.py`, platform-free, with
the macOS read in `macos_ffi_window.window_identity`). The capture reads one window's
pixels by id after the walk, and in that time a drag in progress moves the window, an
opening app animates it, or it is resized or closed; the frame would then not show the
window the tree describes, beside frames the model converts into points. So
`capture_macos` reads the window's owner pid, layer and bounds just before and just
after `CGWindowListCreateImage`, through `CGWindowListCreateDescriptionFromArray` on a
CFArray of the one raw window id (no callbacks; both arrays are released). The frame is
kept only when the read before names a window owned by the snapshot's app and the read
after equals it. Otherwise the round runs once more (`CAPTURE_ATTEMPTS = 2`), and a
second change, a window owned by another process, or a window that cannot be read
omits the frame as `OMITTED_WINDOW_CHANGED`; it is never spooled. A read that raises
counts as unreadable, so the capture still never raises. A changed window costs at most
one extra capture and a steady one two window-server reads. The compare is not checked
against the tree's own `window_bounds`, which come from accessibility rather than the
window server, so only a change across the capture itself drops a frame. The module
imports nothing platform-specific, so a Windows capture can use the same compare. Pinned by `test_computer_use_capture_identity.py`
(the compare, the retry, the owner check and the macOS exits) and
`test_computer_use_macos_capture_ffi.py` (the read over the fake frameworks, and one
real read of a listed window on a Mac).

**A frame that shows nothing is dropped** (`blank_frame.py`, platform-free, the one
check the Windows, X11 and macOS captures share). Each driver describes its buffer with
a `PixelLayout` (width, height, stride, bytes per pixel, where the colour bytes sit and
which byte, if any, says how much of a pixel shows), and `has_content` samples about
`PROBES = 4096` whole pixels across every row, on a step that shares no factor with the
width, comparing colour bytes only; fewer than `MIN_DISTINCT_PIXELS = 2` distinct
colours is blank, and so is a buffer shorter than its layout. A pixel whose alpha is 0
shows nothing and is skipped, so a fully transparent frame is blank and a translucent
one is still compared on its colour; GDI's alpha and X11's pad byte say nothing, so
those layouts name no alpha byte. On macOS `capture_window_jpeg` reads the captured
image's layout (`CGImageGetBytesPerRow`, `CGImageGetBitsPerComponent`,
`CGImageGetBitsPerPixel`, `CGImageGetBitmapInfo`) and copies its pixels once
(`CGImageGetDataProvider`, then `CGDataProviderCopyData`, released in a `finally`)
before ImageIO runs. Only 8-bit components in a 32-bit pixel, in the default or a 32-bit
byte order, with an alpha or spare byte first or last, are read; any other layout is
not guessed at. A frame whose pixels cannot be read (that layout, no pixel copy, or a
copy shorter than its layout) is encoded and attached unchecked, with a debug line,
because the check drops a frame only on evidence that it shows nothing. A blank frame
raises `BlankFrame` before
anything is encoded and is stamped `OMITTED_BLANK_FRAME`; it is never spooled. Residual: an anti-aliased edge or a shadow
can give an otherwise uniform window a second colour, so the check drops a frame that is
truly one colour, not every frame a person would call empty. Pinned by
`test_computer_use_blank_frame.py` (the rule for each driver's layout, one owner across
the drivers, the macOS layout table and exits over the fake frameworks, and real
CoreGraphics images built offscreen on a Mac), with each driver's layout at its call
site pinned in `test_computer_use_capture_windows.py` (colour bytes, never alpha) and
`test_computer_use_x11_capture.py` (an XRGB frame whose pad byte alone varies).

---

## The live view in the chat

`computer_use/screencast.py` + `website/src/pages/chat/ComputerUseLiveCard.tsx`.
The machine being driven is often not the machine the operator is looking at (a
cloud Mac, a session reached over the reverse SSH tunnel, or another Space), so a
card in the chat transcript shows what the agent sees, in the place and the shell of
the browser's live card. It rides an
existing capture rather than opening a new one: `emit_snapshot_frame` POSTs the
already-encoded JPEG to the loopback `/api/computer-use/frame` ingress, which
rebroadcasts it to OWNER websockets as a `computer_use_frame` event, with the time it
relayed it (`ts`, epoch seconds) and, for a sub-agent's call, its run (`run`). The
agent's browser follows the same shape in its own module: the live card's
frames are binary `browser_frame` messages to OWNER websockets from the
gateway's CDP relay ([browser module spec](browser.md)).

**It is a RELAY, not a capture.** `service.snapshot` hands the JPEG the driver just
encoded and spooled for the model to `emit_snapshot_frame`, through
`floors.emit_live_frame`, from one place for every backend. There is no timer, no
second `CGWindowListCreateImage`, no full-screen grab, and no way for the card to ask
for a frame — so opening it cannot make the agent screenshot anything, and it can
never show a window the model did not already read. Frames are therefore sparse
(one per `computer_get_state` with `attach_screenshot`) and are always the
already-downscaled 1280px/q55 bytes. The owner's live stream below is the one
exception, and only while `computer_use.live` is on.

**Three suppressions, all evaluated before anything leaves the process** (the
ingress handler is NOT the boundary and is not relied on as one):

1. **No published surface scope → no frame.** The capture layer has no session
   identity of its own (`SnapshotRequest` carries budgets), so
   `api_computer_use_invoke` wraps its one blocking dispatch in
   `screencast.frame_scope(...)`, publishing `(session_key, agent, app)` on the
   worker thread. It is `threading.local` — not a contextvar, which would not
   survive the executor hop, and not a module global, which would leak one
   surface's identity into the next dispatch on the same pooled thread — and it
   restores the previous value on exit. A capture reached any other way (a CLI
   probe, a future caller that skipped the handler) emits nothing rather than
   guessing an identity, matching the gate's fail-closed treatment of an empty key.
2. **A secure window is never mirrored**, read from `Snapshot.has_secure` — the
   driver's own predicate, the one `capture_snapshot_image` already refuses on — so
   there is exactly one definition of "this window holds a password field".
3. **A withheld `screenshot` channel emits nothing**, via
   `gate.permitted_observation_channels`: the same evaluator the tool path and the
   Settings snapshot use. It withholds the screenshot channel from a desktop agent
   session while the keystone `desktop_agent_screenshots` leaf is not literally
   `true`, so no frame of such a session is relayed; it narrows nothing else (see
   [The desktop agent (macOS)](#the-desktop-agent-macos)).

**Wire.** `POST /api/computer-use/frame` (loopback + `X-Internal-Secret`, strict,
both re-asserted in the handler) carries
`{data, format:"jpeg", width, height, session_key, app}`.
`build_frame_payload` bounds every field: base64 charset (which structurally
excludes `:`, whitespace and `<`/`>`, so no URL and no markup) plus a
`MAX_FRAME_B64_CHARS` cap, `format` restricted to the single value `"jpeg"` (a
frame claiming PNG or WebP is **refused, not relabelled** — that is what makes
"never a full-resolution PNG" structural), the dimensions to positive ints within
`MAX_SCREENSHOT_MAX_PX` with `bool` excluded, and the two text fields to explicit
charsets. `app` is the resolved application's display NAME, never the window title
(titles are their own observation channel and can carry document names and paths).

The rebroadcast is `deliver_ws_owners`, **not** `broadcast_ws`: an App Kit
credential can open `/api/ws` and lands in the all-clients set, and a live view of
the operator's desktop must not cross that boundary. One SEL line per frame
records only the delivery count — never the pixels or the mirrored app, so the
audit log does not itself become a record of what was on screen.

The POST runs on a daemon thread (the capture runs in a worker thread, and
`broadcast`/`deliver` are event-loop objects — `ensure_future` off-loop raises) and
swallows every failure; `floors.emit_live_frame` additionally wraps the call so
`service.snapshot` cannot be failed by a decorative mirror.

**The card.** `TurnBlock` draws one card for each turn that holds a Computer Use call
(`isComputerUseToolMessage`, the desktop agent's `stepFromRow`, so a turn with only
`computer_end_turn` draws none; the row's stamped name, or with none its whole title,
must be the tool's name in a form a backend writes, `computerToolNamed`, so a shell
command that mentions a tool draws none). The card is keyed on the turn's first such call and
placed after its last one, the width of the message column, as the browser card is
(`livePlacement`). It shares the browser card's shell (`pages/chat/liveCardShell.tsx`:
the row, the frame, the spring and the live badge) and its fit (`browserLiveFit`). The
chat page names the session through `browserLiveSessionKey`; a chat pane (a split view,
the session grid) names it through `ChatMessageList`'s `liveSessionKey`, which
`TurnBlock` reads as `desktopLiveSessionKey` and which draws the Computer Use card alone,
so each of those panes whose session drives a window shows its card; and a crewmate's
chat carries it through `components/chat/crewmateLiveCards.tsx`. The other hosts of
`ChatMessageList` (`SideChat`, `ChatEmbed`, `CrewChatWindow`) name no `liveSessionKey`
and draw no card. Two more facts reach a turn from outside its rows
(`pages/chat/turnLiveCards.ts`, `useTurnLive`, on every one of those lists): a sub-agent's
window ([below](#the-window-a-sub-agent-drives)), and a message sent into the running
turn. Such a steer ends the display turn above it while the work goes on, so the newest
display turn of the running work that holds a call keeps its card running (`heldBy`; the
browser card is not part of this, and ends with its display turn): the walk goes up from the end of the list, row by
row, and stops at the row that opened the work (`opensRunTurn`) and at the row an earlier
turn ended with (`endsRunTurn`). The end is `final` at the row the gateway marked
(`meta.turn_end`), whatever its kind, and at a Stop that ended the turn:
`queue_drain._mark_turn_end` puts the mark on the newest row as a turn ends, but not while the
turn's own recovery heads the queue, also when it is held there for a sign-in: the mark then
comes with the turn that takes over. An open page reads it in the refresh that `chat_done`
starts; when another turn follows with no `chat_done` (a waiting queue, the sub-agents'
synthesis), the gateway sends it as a `chat_message_update`. A reply the page built from
chunks has no id until a refresh, so such a patch that finds no row goes to the page's
newest row, past the messages that wait, if that is a reply without one
(`sseChatMessagePatchByTs`). It marks the end there and gives no id: the named row may be
another one, such as an error this page never got. A reply with
its footer and no mark is `resumable`: a `recovery` below it took that turn up again, so the
walk passes it, and a crewmate's chat gives the turn its card back. A `recovery` in a later
turn passes no `final` end, so it never wakes a finished turn's card. An error row alone is
no end: one is also written while a turn goes on (a call the host declined), before the
gateway takes the same turn up again, and by the page itself (a message that was not sent).
A message parked behind a turn opens no
work in its row, so that end is what parts the two turns. The last turn on screen follows
the same rule for its Computer Use card (`turnHoldsCall`): the card runs while the turn is
the running work, not because the slot runs, which it also does for a turn that has shown no
row yet. A turn whose message was parked behind the one before
shares a display turn with that one's last rows: each has its own card there (`placeCards`),
under its own last call, with the picture since its own first one, and only the newest can
run. A message leaves a card in each part of the work. A card is known by its first row's
own id (`desktopLiveAnchor`), since an engine that starts over can give a call id out again.
A full-screen view belongs to its card: it settles when that card ends, and keeps its picture.
A reply that draws nothing (`isHiddenInvisibleAssistantRow`) keeps its row for the card of a
sub-agent that was started from it.
`turnLiveCards.test.tsx` checks all of this for every order of rows a gateway can write, up
to seven, against a model that knows each row's turn. The main chat's rows come from a deferred
render, which React may throw away: what `useTurnLive` returns answers for the rows of its
own render, and it keeps nothing before the commit, so a render that never lands changes no
card on screen (`turnLiveCards.interrupted.test.tsx`). The grouping itself does not change. The card keeps its element, its canvas
and its watch across the steer, and the next call below the message has the next card, as
the one above ends. A crewmate's chat keeps one card for the whole work
(`filterCrewmateChatWithLiveCards` reads `opensRunTurn` and the same turn end,
`endsRunTurn`; its browser card ends at a reply with a footer, `isTurnEnd`). It has
three faces. Live shows the badge, the app and Expand. The header names the picture's
`app` alone (`appLabel`), or "Agent's window"
(`components.computerUseLiveView.agents_window`) when the picture names none: one
window shows, never the whole desktop, so no word for the desktop is in the header. The
canvas and the sheet keep the accessible name "Live desktop view"
(`components.computerUseLiveView.live_desktop_view`). Paused or waiting keeps the last
picture and the line under it says why; a card the stream cap left out (`busy`) with no
picture yet shows that one line ("Live view starts when another one ends.") in the picture's
place, with no caption line, in the card and in its sheet. While the turn
runs the header (badge, app, Expand) is `position: sticky` in the chat's scroller, at
`top` = how far the transcript's top overlay (the title row and the pinned prompt,
`browserLiveClearance.overlayInset` with no gap; in a split view the card's own pane's
alone, `overlayScope`) reaches into it past the scroller's own top padding, since sticky
counts from inside that padding. A crewmate's chat has no such overlay: its padding
(`ChatPane`'s `topInset`) clears the name row, and the header stops there. The frame's
height cap leaves out the larger of the two. `browserLiveFit.useFrameFit` measures both
on every scroll and resize; the card clips with `overflow: clip` (`liveCardClass(…, 'clip')`)
so it is not the header's scroll container. The card asks that hook with `fitBelow`, so
the height cap also leaves room for what the scroller holds under the card
(`browserLiveFit.contentBelow`: the rows after it and the scroller's bottom padding for
the composer), re-fit as those rows come, grow and go, and read from layout, never from the card's
own rect, which its layout spring transforms. The frame shrinks as the rows take the
room, a pixel for a pixel, and while it does the whole card shows with the chat at the
turn's tail and the sticky header covers none of the frame. It stops at a size that can
be read: `MIN_FRAME_SHARE` (60%) of the height it has with nothing under the card, and
never under `MIN_FRAME_PX` (160 px, what a short stacked pane gets). From there the card
keeps its size, however long the reply grows, and scrolls away with the transcript under
its header. The cap has no term for where the chat is scrolled or whether it follows its
tail; only the overlay's own reach moves it. The header sticks within a box it shares with
the frame, so it leaves with the frame and never covers the caption, and it paints the
card's surface above itself, so no strip of the frame shows between a crewmate's name row
and the header. The CSS fallback height is for a scroller that is not laid out alone, never for one with no
room left (`fitFrame` decides from one `FitReading`; the states are tabled in
`browserLiveFit.contract.test.tsx`). The browser card asks without `fitBelow`, so
rows under it never shrink it. Ended, once the turn is over, is the
browser card's done row: the last picture as its thumbnail, "Ended", the picture's
time and View full screen. An ended turn with no picture (a past turn of a reopened
chat, or one the cap left out to its end) draws nothing; an open sheet stays until it
closes. Expand and View full screen move the picture to a full-screen sheet (a
dialog); its close and Escape bring the picture back to the card. The canvas keeps one
place in the card's tree through every face, so the picture never blanks. A card
shows only the screenshots relayed during its own turn (`useTurnRelayedPicture`: the
relay's `ts`, which `api_computer_use_frame` stamps, is not before the anchor row's `ts`,
both the gateway's clock; with either missing, not before the card first saw the turn
run, on the browser's), so a card that mounts mid-turn shows the screenshot that came
before it, a
new turn's card never shows an earlier turn's picture and an ended card never takes a
later one. The card of a sub-agent's run goes by no time: a screenshot names the run that
took it (`run`), and the card shows only its own, since a follow-up has the same session. A relayed screenshot's `session_key` and the card's slot key meet under
`relaySessionKey`, the dashboard slot fold (`dashboardAutomationSlotKey`, the
gateway's `_normalize_slot_key` for every key the relay's charset admits), so a chat a
channel started (`slack:<ts>`, slot `slack_<ts>`) shows its own screenshots. A sub-agent's frame keeps its own key. Read-only: no
click-through, no input relay, no control channel. The empty state says "No picture yet."
and names one reason in the info tip beside it, the password-field rule
([below](#the-owners-live-stream-computer_uselive)).

### The window a sub-agent drives

A sub-agent drives a window under its own session (`subagent:<id>`), and its calls write no
row in any chat. Its card shows in the chat that shows its other activity, and the gateway
makes that match (`dashboard/computer_use_live_runs.py`), never the page:

- **The chat** is the tab of the session the run's spawn tree started from
  (`SubagentInfo.root_session_key`, else its parent), through
  `chat_utils_slots.subagent_event_slot`: the rule every `subagent_*` frame follows
  ([subagent spec](subagent.md)). So a nested run meets the nearest session above it that a
  person can open. A run whose root has no open tab, or no known parent, shows nowhere.
- **The announcement.** When a call of the run that reached a window returns,
  `api_computer_use_invoke` stamps the run once (`computer_use_since`, when that call began)
  and broadcasts `subagent_computer_use` `{id, slot, child_session, computer_use: {since,
  started, row, top}}`.
  `ws_event_scope` lists it with the other `subagent_*` frames, so its readers
  are theirs. A refused call and a list of apps reach no window and announce nothing, also
  when an earlier run on the same session reached one: the run began with none. A call is
  the run's that was active as the gateway accepted it (`active_run`), so one of the earlier
  run that returns late announces nothing, and a clock that steps back hides nothing. The
  reconnect snapshot (`build_subagent_snapshot`) carries the same `computer_use`.
- **The place** is a row of that chat, and no clock takes part. As the spawn is
  accepted, the gateway reads the newest row the transcript keeps, mostly the call that made
  it (`spawn_place`: `mid`, `ts`), and carries it with the spawn through the queue
  (`_live_place`, then `computer_use_row`), so a run that waits for a free place keeps it. A nested run takes the row of the
  run above it, and names the one the chat started (`top`); a follow-up spawns under its first
  run's session, so the run above is the newest one on it. A follow-up that waits for its run to end
  keeps the place it was asked at (`QueuedFollowUp.live_place`), and when several go out as
  one, that of the last. A job's tab is shared
  by sessions, so a scheduled run gives a row only from a running turn of its own session. The page draws the card in the
  turn whose launch row names the run or its `top`, below that row, which also holds for a run
  that waited for a free place, else below the stamped row (`rowOfRun`), also when that row is
  a prompt or a lone reply outside any turn (`RowLiveCards`, which also shows while the pinned
  prompt stands in for the row's bubble). The card stays there when a turn begins below, so its
  open full screen stays open. A prompt that waits in the queue is no place (its
  `queuedEntryId` is an entry of the queue); once its turn took it, it is. With neither row in
  the loaded transcript there is no card: the turn is on an older page, or an edit or a
  Regenerate removed it, on this page or in another tab, and a refused edit brings the rows
  and the card back. A crewmate's chat draws no launch row, so the same rule runs over its
  unfiltered rows, and the card's row is put in before the filter (`withAgentCardRows`, then
  `filterCrewmateChatWithLiveCards`): a run whose own rows are all hidden, with nothing drawn
  above them, keeps its card. A run that ended with nothing to show (no kept screenshot, no
  picture on a card on screen, no open full-screen view: `showsTurn`) gets no row, so each row
  of that chat is something a person sees. Only a crewmate on an agent of its own starts sub-agents there,
  as one on the built-in conductor hands its work to worker sessions.
- **The card** is the same one, with the run's name in its header, its ended row and its
  sheet: "Sub-agent: <name>", the name its row in the sub-agents list has (`subagentName`).
  It runs while the run does, also past the chat's turn, takes the relayed screenshots that
  name the run, and has a stream of its own under the shared cap
  of three, whose frames name the run too (`run`): a card paints and acknowledges only those,
  since a follow-up streams under the same session. In a header narrower than 28rem the name has a line of its own, so neither it
  nor the app is cut to nothing; the ended row gives the name up to two.
- **The record.** An ended run keeps its card and last picture when its row leaves the
  sub-agents list: "Dismiss done", or a reconnect replay that no longer names it. The store
  keeps those runs' names and times per chat (`drivenRuns`), which no list reads, until
  neither a loaded row places the card nor a screenshot of it is kept (`useForgetGoneRuns`). The page keeps
  the last screenshot of each run as it arrives, whether or not its chat is on screen, so a run
  that ended meanwhile has its card when a person opens that chat. As with a
  chat's own card, a reload keeps no picture, and an ended run with none draws no card.
- **The watch** goes through the chat: the card posts the chat's `session_key` and the run's
  id as `run`, and `live_session` answers only for the tab above, else 404 `unknown_run`.
  To start a watch the run must still run, asked again after the settings are read. A watch
  belongs to its run, not to the session, which a follow-up shares: `subagent_done` ends the
  run's stream and drops its watches (`run_ended`, `LiveSource.run_over`), so a tab that
  went away without saying so never has a follow-up's window captured; a follow-up that
  starts before that end is told drops them itself (`run_started`). What a follow-up
  that has started drives, and who watches it, stay.

Who sees it, by caller and by the session whose card asks. "Its chat" is the tab above;
every other pairing of tab and run is refused, so a crewmate's own chat, an incognito chat,
an app's chat and a channel's chat each show their own runs and are shown in no other:

| Caller | The run's window through its chat | Through any other chat |
|---|---|---|
| The machine owner's dashboard | stream and relayed screenshots | refused, `unknown_run` |
| A Shared Crew teammate | relayed screenshots alone, as for a chat's own window; the stream `owner_only` | no card; the stream `owner_only` |
| An app's token | nothing of the picture (`owner_only`); the announcement for its own chats, or as `subagent:*` and `slots:*` allow | nothing |
| Another dashboard session, or none | nothing, `owner_only` | nothing |
| The agent (internal secret) | nothing, `internal_secret_required` | nothing |

A sub-agent that the harness itself runs inside the chat's turn (a `native:` card) calls the
tools under the chat's own session, so the gateway cannot tell its window from the chat's
and no card names it. While a scheduled run goes on, its chat shows no rows of it, so
there is no turn to hold a card, for its own window or its sub-agents'.
A scheduled job's tab (`cron-<job>`) is named apart from its session (`cron:<job>`), so the
card of a turn a person starts there gets no picture of the chat's own window.

### The owner's live stream (`computer_use.live`)

The relay above is a slideshow of the model's screenshots. With
`computer_use.live.enabled` on (off by default, [config spec](config.md)), the owner's
card shows the driven window live instead, under the accepted
[live-stream RFC](../../request-for-change/rfc-computer-use-live-stream.md). That
reverses "it is a relay, not a capture" for the stream only: the relay is unchanged,
stays the fallback whenever the stream does not run, and is what teammates get.

**The rules** live in `computer_use/live_source.py`, platform-free: an injected clock,
an injected sink and the facts its caller reads; no I/O, no thread, no dashboard
import, and no public method raises.

- **Who drives what.** `DrivingRegistry` is fed from the dispatch path:
  `screencast.frame_scope` marks a dispatch in flight on entry and done on exit;
  `service.snapshot` publishes the target `AppRef`, the walk budget it used and whether
  the model's own capture returned an image (`live_source.publish_target`, beside
  `emit_live_frame`, keyed by the active scope; a walk with no scope publishes
  nothing); `service.end_turn` (`computer_end_turn`) ends the session's turn. A session
  drives while a dispatch runs, or for `LIVE_IDLE_STOP_SECS` (10 s) after the last one
  returned, until its turn ends: `computer_end_turn`, or the chat turn's own end
  (`chat_turn/queue_cycle._end_computer_use_live_turn`, beside the browser card's).
  **A turn has a number, and only its own records use it.** `DrivingRegistry.turn_began`
  makes it, once, where the turn starts, rising across all sessions, and drops the last
  turn's window there, however that turn ended:
  - a prompt starts one under the write lock, after its gate passed and right before its
    frame goes out (`PromptStart`, from `session_handle_turn._run_turn` and
    `client_turn._send_prompt`), so a prompt that is refused or still being built starts
    none;
  - a turn the engine or the agent starts by itself starts as its first frame is taken from
    the wire (`wake_began`), whatever the session's reader does then, since its calls may run
    before anybody reads it. KAS sends a start frame (`note_engine_turn`). Claude sends none,
    so `WireTurns` is told each frame once, by the shared session's queue and by
    `client_transport._read_message`, and knows which turn is open: a prompt from its write
    to its answer, an error included, a wake from its first activity to its closing
    `usage_update`. A reader that leaves closes the turn it read and no other. The frame
    keeps the number (`JsonRpcMessage.live_turn`), also when it is put back and read again,
    until the runner opened for that wake takes it (`own_turn`). A runner that wrote a prompt
    takes no frame's number.

  The chat runner's `_TurnExit.live_turn` holds the number of the turn it ran: `track_turn`
  puts the record in the runner's context, where the prompt is written and the frames are
  read, under the session's key (`effective_session_key`). At its end the runner ends that
  turn alone (`turn_ended(turn=..., final=True)`), so a wake that started meanwhile goes on;
  a runner that started no turn ends none. That end uses the number up, so a call accepted
  before it opens nothing after it; after `computer_end_turn` the turn's next call opens it
  again. A call belongs to the turn the gateway accepted it in
  (`FrameScope.turn`, `screencast.active_turn`), also when it waited for a worker past the
  next prompt. A sub-agent's run is a turn of its own session and its follow-up the next one,
  so a call of a stopped run that returns late gives the follow-up no window and no stream.
  The snapshots and the screen's hold each remember the latest turn that used or released
  them (`TurnFence`), asked under their own lock: a late call of an earlier turn stores,
  reads and drops no snapshot, extends no hold and ends neither, also once the later turn
  released its own. A walk that returns once its turn is over is not kept either, also when
  the next turn has read nothing yet. A
  stream shows one turn. A tick takes a target from that turn alone, and its picture is
  dropped when the turn is over as the capture returns. A relayed screenshot names its turn
  (`turn`) and the ingress asks the same, right before it stamps the time by which a card
  takes it for its own. One already handed to a socket can still arrive. A call outside a
  gateway (`kirocrew computer call`) has no number, and its end clears its session.
  The registry keeps at most `MAX_TRACKED_SESSIONS` sessions and drops the one whose turn is
  the oldest first, never one whose runner goes on, and remembers a model image for at most as many windows. It keeps each
  session under a folded key (`set_key_fold`; the hub installs
  `computer_use_live_runs.live_key`: the slot directory's `_normalize_slot_key`, with a
  sub-agent's key kept as it is, so it never reads as a tab named `subagent_<id>`), so a
  dispatch that names
  `dashboard:<slot>` and the card that names `<slot>` meet, and each tick still
  carries the key the dispatch named (`Tick.scope_key`), which governs the frame.
- **A stream per watched session, at most three.** `LiveSource` starts a stream for
  each watched session that drives a target, in the order the sessions were first
  watched, up to `MAX_LIVE_STREAMS` (3) at once. A watched, driving session past the cap
  is told `busy` once, and its stream starts when one of the others ends. The cap is
  `dispatch_pool.MAX_DISPATCH_WORKERS` (4) less one, and the capture pool has as many
  workers (`capture_bound.MAX_CAPTURE_WORKERS`): a Windows capture of a window that
  stopped answering keeps its capture worker until the window answers, so the streams
  together never name more windows than leave a worker for a model call. The cap is
  written in `live_source.py`, so the rules load none of the pool's code, and a test
  pins it to the pool. Each stream keeps its own picture rung, frame in flight, JPEG
  digest, walk fingerprint, pause, audit records and state events, so a pause, a
  stall, a late ack or a closed card changes that stream only; a stop of the gateway
  (`close`) ends them all. A stream ENDS on a condition that needs no capture:
  `disabled` (Computer Use off), `not_allowed` (a policy or this edition keeps it off
  whatever its switch says), `live_off`, `unsupported` (the backend has no
  `live_frame` of its own, or its `live_streams_here` answers False: no stream starts,
  no start or stop record is written, and each watching card is told so once),
  `not_watched` (every card that watched the session posted `visible: false`, or 25 s
  passed without a heartbeat from any), `not_driving`, `consent_pending` or `stalled`.
  Each card watches under
  its own client id (its tab's `TAB_ID` and a number of its own), so one closing leaves
  another watching, also another card of the same session in the same tab,
  and a card that joins, or comes back after it hid, is told the session's current state
  again and gets the next frame that passes the floors even when the window has not
  changed (the unchanged-frame skip below starts over for it). `stalled` holds
  until a model capture of that window returns an image, also when the stream ended
  while the tick was held. A tick that answers `disabled` (Computer Use turned off
  under it) or `unsupported` ends the stream until the session's next dispatch, or, for
  `disabled`, until a card's post passes with Computer Use on again. A frame held by the floor or
  the desktop PAUSES the stream instead (`secure_field`, `walk_incomplete`,
  `window_unavailable`, `minimized`, `blank`, `denied_app`, `observation_withheld`,
  `no_desktop_session`, `screen_locked`, `not_responding`): no frame leaves, ticks drop
  to the idle rate,
  and the first passing frame resumes it. Only the Windows source names
  `not_responding`, and only the Windows and Linux sources name `minimized`; on macOS a
  minimized or hidden window is not on screen, so its frame is held
  `window_unavailable`. A reason outside `LIVE_REASONS` is never
  sent; the source reads it as `window_unavailable`.
- **Rate and flow.** The streams share one duty budget and take turns. A tick of any
  stream starts no sooner than `(walk + capture) / LIVE_TARGET_DUTY` (0.25) after the
  gateway's last tick started, whichever stream that was, so all the streams together
  hold the windows' threads for at most a quarter of the time and each gets a smaller
  share. Among the streams that are due, the one whose last tick is oldest goes next,
  and a new stream goes first. Each stream also keeps its own ceiling: no tick sooner
  than `1 / max_fps` after its own last one, and the idle step-down below counts from
  its own last tick too. A new stream's first tick waits for the shared duty gap alone,
  so it is due by the end of the gap after the gateway's last tick however often the
  other streams tick, and a stream that starts again right after it ended keeps that
  gap. A stalled tick leaves
  at most the gap of one that did not stall (`LIVE_SLOW_CALL_SECS / LIVE_TARGET_DUTY`,
  6 s), because the stall holds the stream until the window answers a model capture.
  One tick runs at a time: until the hub reports a tick done, no tick of any stream
  starts, so a model call waits for one live tick at most. A window that hangs inside a
  tick holds the hub's one thread, so the other streams wait until that tick returns;
  that stream then ends `stalled` and the others go on. After
  `LIVE_IDLE_STEP_DOWN_SECS` (2 s) with an unchanged walk fingerprint
  (`walk_fingerprint`), or while paused, it runs at `LIVE_IDLE_FPS` (1); a changed
  fingerprint, a dispatch starting or ending, or a card starting to watch returns it to the
  full rate. The end of a dispatch brings the next tick to the full rate also while
  paused or idle, still within both limits.
  A tick is skipped, never queued, while a dispatch for the session is in flight, and
  the other streams keep their turns. When that stream's last tick is older than that of
  the stream due next, the next tick waits up to `LIVE_TURN_HOLD_SECS` (1 s) for its
  dispatch to end and goes to it; past that, the other stream takes it. Without the wait,
  a stream whose calls run each time the shared gap ends loses every tick to one whose
  calls do not. One
  frame is in flight per stream: the card acks `(stream, seq)` after it paints, and
  an ack later than `LIVE_ACK_TIMEOUT_SECS` (the card bound every live view shares,
  `live_frames.CARD_ACK_TIMEOUT_S`, 2 s), or none, steps the picture down one rung of
  `LIVE_RUNGS` (1280 at quality 55, 960 at 45, 800 at 40, 640 at 30). A frame whose
  JPEG digest equals the last one sent is not sent. A tick held longer than
  `LIVE_SLOW_CALL_SECS` (1.5 s), counted from the step that handed it out, ends the
  stream `stalled`. While a tick is held that long, the session whose tick it is is told
  `stalled`, and every other running stream is told `paused` with `another_window`: its window is not the slow one, but its picture does not change
  until its own next tick, which waits for the held tick and then for the shared duty gap.
  The source says so on any card's beat and on `held_check`, which the hub schedules on
  the event loop `HELD_CHECK_SECS` (1.6 s) after it hands each tick out, so a card hears
  it without waiting for its next beat. It also says so from the tick's own result when
  a tick returns past the bound: the Linux tick ends at its deadline, the bound itself,
  so it can return before `held_check` runs, and the duty gap after it holds every other
  stream all the same. A tick that yields to a model call (`TICK_YIELDED`) tells its own
  stream `paused` with `another_window`, unless that stream's own chat has a call in
  flight. Each waiting stream is told its own state again (`live`, or its own pause)
  when its own next tick returns a frame or a reason of its own, never when the held
  tick returns. A tick that sends a frame, finds the picture unchanged or holds its frame
  ends the wait; a tick that yields keeps it. A tick held past the bound ends the stream
  `stalled`. `another_window` is never a frame's reason: a frame that names it reads as
  `window_unavailable`.
- **Audit and states.** The sink gets one audit record at a stream's start and one at
  its stop (stream id, frames sent, duration, stop reason; never pixels, app or
  title), and one state event per change for each session (`live`, `paused` or
  `ended`, with its reason).

**The seam.** `ComputerUseBackend.live_frame(app, req)` is one in-memory capture of
the target window at the rung's size and quality between two walks of it at the
session's budget (`floors.capture_between_walks`). The capture is refused before
encoding when the walk before it holds a secure element, was truncated or names an
unknown window. Whenever it attached a JPEG, a fresh walk follows and the frame leaves
on that walk: a secure element, a truncated walk or another window in it holds the
frame with that walk's reason, so a password field that appeared before the capture
never leaves in a frame. The walk after one frame's capture is kept
(`floors.LiveWalks`, one per backend, which keeps one walk per window for at most
`MAX_LIVE_STREAMS` windows, drops the oldest first, and gives each walk out once) and
serves as the walk before the next frame's of that window when it read the same window
at the same budget (the picture rung aside) less than `floors.LIVE_WALK_REUSE_SECS` ago
and permits a screenshot. That bound is `LIVE_SLOW_CALL_SECS / LIVE_TARGET_DUTY`, 6 s,
the longest gap the duty cap leaves after a tick that has not stalled, so a stream that
runs alone walks once per frame; when the other streams' turns put more than the bound
between two of its ticks, it walks its window again. A fresh walk comes before the capture when the kept walk withheld the window or
read another one, the last capture attached no image, the window or budget changed, or
the kept walk is older than that bound. A pause decided before the walk pair (a locked
screen, a window that does not answer, the service's checks, the hub's own) leaves the
kept walk in place, and so does a frame the service holds after the pair (a denied
title, a frame that is not a JPEG): the next capture within the bound runs on it, and
the walk after that capture still decides whether its frame leaves.
Its refusal text is a reason code, never prose,
because it never reaches the model. The base class answers `unsupported`, so
`UnsupportedBackend` and any remote executor refuse by inheritance. `ComputerUseBackend.live_streams_here` is read with the start facts
(`LiveFacts.backend_streams`, once a recheck): it opens and sends nothing, never raises
(the hub reads a raise as False), and answers True by default; the native Linux driver
answers False on routes other than `x` (see the Linux source below); `select_default_backend` stays the only platform branch. `ComputerUseService.live_frame` asks, in order, the keystone
(`enable_state.is_enabled`, read on every frame: Computer Use off
holds it `disabled`, kept off by a policy `not_allowed`), `service.live_block` (the
desktop session, then the screenshot channel; a read, so a
frame never starts the private desktop nor takes the stop notice the next call is
owed), and the target policy on the published target; then calls the backend once, applies
`floors.harden_snapshot`, maps the screenshot floor and the omitted-image code through
`floors.live_hold_reason` (which also refuses a frame that is not a JPEG), and checks
the target policy again on the title that walk read. It never writes the index, never
spools and never relays; any failure holds the frame as `window_unavailable`.

**The macOS source** (`computer_use/live_capture_macos.py`: `MacOSLiveFrame.live_frame`,
which `MacOSBackend` inherits, under `run_guarded`). Each tick reads the screen lock first
(`session_macos.screen_locked`, fresh, a definite yes only) and refuses
`screen_locked` before any read of the window; a process outside the desktop session
was already held `no_desktop_session` by the service. It then walks the window again
with `snapshot_macos.build_snapshot` at the session's budget, so the floor judges what
the window holds now rather than at the model's last read, and captures it through
`capture_macos.capture_window_frame`: the half of `capture_snapshot_image` before the
spool. That is the screenshot floor (a secure element, a truncated or depth-truncated
walk or an unknown window: nothing is encoded), then the window's owner, layer and
bounds read before and after the capture (`capture_identity.capture_unchanged`), so a
window that moved, resized, closed or changed owner in between drops the frame
(`window_unavailable`), and a NULL image is `window_unavailable` too. A frame the capture
attached leaves on the walk after it (`floors.capture_between_walks`), so a password
field that appeared before the capture pauses the stream `secure_field` with that frame
unsent, and that walk is kept as the walk before the next frame's capture. The JPEG stays in memory: no file, no index entry, no relay. Nothing on the path sends input or moves the
pointer, and a fault in the walk or the read is a held frame, not an exception.
Without the Accessibility grant the walk sends no request (its application element is
`macos_ffi.AX_NOT_GRANTED`) and fails as a refused read did, so the frame is held
`window_unavailable`.
`MacOSBackend.live_capture_needs_consent` (from `MacOSLiveFrame`) is true, because a window capture can be the
first one that raises the system's screen-capture question; the hub waits
(`consent_pending`) until a model capture in this gateway run returned an image.

**The Windows source** (`computer_use/live_capture_windows.py`, `WindowsBackend.live_frame`
under `run_guarded`). Each tick asks `windows_desktop.input_desktop_reachable` first: a
definite no, the measured answer while the session is locked or disconnected, refuses
`screen_locked` before any read of the window, because UI Automation and `PrintWindow`
keep working behind the lock screen; an unreadable answer refuses nothing. Session 0 was
already held `no_desktop_session` by the service. It then asks
`windows_ffi.window_responds`, the probe the walk and the capture also ask (see "The
window must answer one `WM_NULL`"), with the stream's own bound,
`timeout_ms=LIVE_RESPONSE_TIMEOUT_MS` (250 ms) rather than the 2 s default: a send that
waits out the bound, or one `SMTO_ABORTIFHUNG` returns at once for a thread Windows
already counts as hung, refuses `not_responding` before any walk, from the first tick of
the hang to its end. The walk's own check would wait 2 s, past `LIVE_SLOW_CALL_SECS`,
and its refusal names no stream reason. A send that fails any other way (UIPI, a handle
that died) refuses nothing. It then walks the window again with
`snapshot_windows.build_snapshot` at the session's budget (or uses the walk kept from
the last frame, as on macOS) and, when the screenshot floor
permits, captures it through `capture_windows.capture_window_frame`, the half of the
model's `capture_snapshot_image` before the spool: `PrintWindow` into a DIB, never
`BitBlt`, DXGI or the display, with a minimized window (`minimized`) and a uniform frame
(`blank`) named. That capture runs between two reads of the window's owner pid and bounds
(`window_is_live`, `window_bounds`, `window_pid`, through
`capture_identity.capture_unchanged`), so a window that moved, resized, closed or
changed owner in between drops the frame (`window_unavailable`), and a frame the capture
attached leaves on the walk after it (`floors.capture_between_walks`), as on macOS. The
JPEG stays in memory, nothing sends input, and a fault is a held frame. The walk runs on the hub's
thread, which enters the MTA and builds its own UI Automation client as dispatch
threads do; `live_capture_needs_consent` stays false, since Windows asks no capture
question. Each tick encodes, an unchanged window included: the source's JPEG digest
check keeps an unchanged frame off the wire, and the encode cost is what the proof
measures. A target that stops answering after the response check holds the tick until
the call under way gives up: the capture's own probe refuses it, `PrintWindow` holds its
capture worker for at most the capture deadline (`capture_bound.CAPTURE_DEADLINE_SECS`,
5 s), and a walk waits as long as its UI Automation calls do (see
[A call into a window that does not answer](#a-call-into-a-window-that-does-not-answer)).
The frame is held, and a tick that took longer than `LIVE_SLOW_CALL_SECS` ends the stream
`stalled`, which holds until a model capture of the window returns an image. So a hang
that begins inside a tick stops the stream rather than pausing it `not_responding`
(measured on a Windows host: a 12 s hang that began inside a tick held that tick for the
whole hang).

**The Linux source** (`computer_use/live_capture_linux.py`, `LinuxBackend.live_frame`
under `run_guarded`). Route `x` alone streams: a real X11 session, and the private
desktop's Xvfb, which is one. Routes `wa` and `wx` answer `unsupported` before any read:
the environment shows them first (`_raw_input_off`), and Xwayland that only its server
shows is caught once the tick's own X connection is open, before the window is read. The
model's snapshot on those routes carries no image (`OMITTED_NO_CAPTURE_ROUTE`), and the
stream reads no pixel either. `LinuxBackend.live_streams_here`
(`live_capture_linux.streams_here`) reads the same answers before a stream opens, so no
stream opens there and the card is told `unsupported` once, with no start and stop
record per dispatch: False on a route the environment shows as `wa` or `wx`, and on the
`DISPLAY` a tick last found was not route `x`, for `LIVE_REFUSED_DISPLAY_SECS` (60 s)
after it found it. It reads the environment once and opens no session of its own, so
Xwayland shown only by its server costs that `DISPLAY` one stream, the first, once a
minute at most; a different `DISPLAY` is asked again by its own first tick, and the same
one past the bound by the next tick, so an X11 session that later opens on that
`DISPLAY` streams with no restart. When the
gateway's environment names no display server, reading it runs the search for the
desktop's display (`x11_discovery.session_env`), bounded here by one tick's deadline
(`LIVE_TICK_DEADLINE_SECS`) instead of `CLASSIFY_DEADLINE_SECS`. Each tick opens its own X session and, before any read of
the window, asks whether the screen is locked (`computer_use/linux_screen_lock.py`,
`screen_locked`). The probe asks everyone who may know, and one of them saying locked is
enough:

- **xscreensaver**, through its `_SCREENSAVER_STATUS` property on the root window of the
  display the tick opened, always that of screen 0. Its first word is the atom `LOCK` or `BLANK`, or 0 while the
  screen is open (read from 6.08 and 6.09 on a real X server); a blanked screen counts as
  locked, as it does in `GetActive`. A property left behind by one that was killed keeps
  reading locked.
- **Each screen saver on each session bus** the environment names
  (`dbus_client.session_bus_addresses`): `org.freedesktop.ScreenSaver`,
  `org.gnome.ScreenSaver`, `org.mate.ScreenSaver`, `org.cinnamon.ScreenSaver` and
  `org.xfce.ScreenSaver`, `NameHasOwner` and then `GetActive` on every owned name
  (xfce4-screensaver 4.18 owns only its own name, and answers on `/org/xfce/ScreenSaver`).
  An address that lists several sockets (`;`) is asked at each of them, once (`_endpoints`):
  `connect` would take the first that answers, and a lock another one reports is a lock too.
  The system bus address is read the same way.
  A session bus that is another user's is passed over, such as one from a
  `DBUS_SESSION_BUS_ADDRESS` taken from their environment: it says nothing about this
  user's screen. One session bus of this user's own (`DBusConnection.owner`)
  must still have answered, else the screen reads as locked: the system bus, which lets
  everybody in, does not count where a session address names it, by that path or a link. An owner whose `GetActive` is not
  there (`SAVER_HAS_NO_QUESTION`, as GNOME's and xscreensaver's idle-inhibit owners of the
  freedesktop name answer) says nothing, as long as another owner on that bus does, or
  xscreensaver's own name (`org.jwz.XScreenSaver`) is owned there and its property says
  the screen is open.
- **The login manager** on the system bus: `LockedHint` of each of this user's sessions.
  GNOME sets it, and xss-lock does around the lockers it starts (i3lock, slock). Only a
  true hint counts, since a locker that never sets it leaves it false; no login manager,
  and a session with no such property, say nothing. Nor does a session whose `State` is
  `closing`: one that ended stays listed, with the hint it had, while a program it left
  behind runs (seen with systemd 255). A state that cannot be read keeps the lock.
  An xss-lock killed while the screen is locked leaves the hint set, and neither starting it
  again nor `loginctl unlock-session` clears it; one more lock and unlock under it does (seen
  with xss-lock 0.3.0).
  `DBUS_SYSTEM_BUS_ADDRESS` in the gateway's environment names the system bus to ask;
  without it that is `/run/dbus/system_bus_socket`. Whose the system bus is excuses
  nothing: the login manager on it speaks for every user.

A source is passed over only where it is proven to say nothing about this screen. This is
the whole list, and every other outcome is `screen_locked`:

| Source | Passed over when |
|---|---|
| any bus | nothing listens there: `ENOENT`, `ENOTDIR` or `ECONNREFUSED` for every candidate (`dbus_client.DBusNoListener`) |
| a session bus | it is another user's (`_is_anothers`): the kernel names a mapped uid other than this one behind the socket (`DBusForeignBus.owner`), or the socket cannot be reached and lies in `/run/user/<another uid>`, outside a user namespace that renumbers uids |
| a screen saver, the login manager | the bus says that nobody owns the name |
| a screen saver that owns its name | it has no `GetActive` (`SAVER_HAS_NO_QUESTION`), and another on that bus answers |
| a login session | another user's, gone or with no hint (`LOGIN_HAS_NO_HINT`), or `closing` |
| xscreensaver | screen 0 of the display, where it keeps its property, has none |

`dbus_client.connect` raises `DBusNoListener`, a `DBusConnectError`, only for a proven
absence, so its other callers see what they saw; any other errno, such as `EACCES` or
`EMFILE`, stays a plain `DBusConnectError`, also in a list whose other entries are absent.
An address this client cannot use (`tcp:`, `unixexec:`, `autolaunch:`, a malformed entry)
names a bus nobody asked, so it is a lock too. The system bus counts as root's
whatever account its daemon runs as: the kernel names the uid that began to listen.

A confined gateway therefore stays paused, and the card says "screen locked" whatever the
screen does: one that AppArmor, SELinux or a file mode keeps from the system bus socket
(`EACCES`), and one in a user namespace that does not map root, such as a rootless
container with the host's socket mounted, where the socket's owner reads as the overflow
uid and the client refuses it before it sends anything. The login manager there may hold a
lock that nobody else reports, and the gateway cannot rule it out. Two views cannot be told
from the real thing: a mount that hides the socket altogether reads as a host with no
system bus, and a filtering bus proxy that hides a name reads as a name nobody owns.

On the private desktop only the bus its environment names is asked (`own_bus_only`), and
its own display: never the per-user `/run/user/<uid>/bus` nor the login manager, which
speak for the real desktop, so a private bus that does not connect reads as locked. The
probe fails closed: no session bus of this user's at all, one that is busy or refuses us,
any other error, a reply of another shape, a call past the probe's bound, and a bus with
an owner and no answer are all `screen_locked`. A desktop where nobody has anything to
say streams, as the private desktop does. So does one whose locker tells no one, such as
i3lock or slock started without xss-lock: only the capture's obscured check below holds
the frame while its lock window covers the app's. A user with two desktops on one
computer is paused on both while either is locked, unless only xscreensaver's property says
so, which each display has of its own. Every call carries `NO_AUTO_START`, the connection is
closed before the probe returns, and the probe is bounded by `LIVE_LOCK_PROBE_SECS`
(0.5 s) inside the tick's deadline, so a screen saver that does not answer pauses the
stream instead of stalling it. `LiveLockReads` keeps one answer for
`LIVE_LOCK_REUSE_SECS`, one tick at the highest rate (0.2 s), so the bus is asked at most
once a tick across every stream. The tick then lists the window, and walks it with
AT-SPI at the session's budget through `LinuxBackend._walk_window`, the
one walk `LinuxBackend.snapshot` also takes (or uses the walk kept from the last frame,
as on macOS). The live walk writes no index and keeps no refs: `_remember` is never
called, so an element action of the model resolves against the model's own walks only.
When the screenshot floor permits, the tick lists the window again and captures it with
`x11_capture.capture_window`, the model's own `GetImage` capture: a minimized or hidden
window (`minimized`) and a uniform frame (`blank`) are named, and a size other than the
listing's, a window another one covers or that moved while its pixels were read, and a
window that closed are `window_unavailable`. The frame leaves on the walk after it
(`floors.capture_between_walks`). The model and the stream share one AT-SPI connection
under one lock. A tick waits for it at most `LIVE_ATSPI_LOCK_WAIT_SECS` (0.1 s; a model
call waits `ATSPI_LOCK_WAIT_SECS`, 25 s), and when a model call holds it the backend
answers `live_source.TICK_YIELDED`, which the service turns into a yielded `LiveFrame`:
nothing is sent, the stream is told `paused` with `another_window` (unless its own chat's
call is the one in flight), and the next tick asks again. A
tick that yields at its first walk has read nothing from the tree; a model call that
takes the lock between the capture and the walk after it drops that capture unsent.
Every read of a tick shares one deadline, `LIVE_TICK_DEADLINE_SECS`, which is
`LIVE_SLOW_CALL_SECS` (1.5 s): a tick past it ends the stream `stalled` anyway, so a walk
cut there loses nothing, and a slow app holds the shared connection about 1.5 s a tick
instead of a model walk's 20 s. The tick reads its environment once, under that
deadline, for its route, its X session and its lock probe; a walk that opens the shared
AT-SPI connection reads it under the same deadline. A locker that maps a
window over the screen is also caught by the capture's obscured check, made before and
after `GetImage`, which refuses the window beneath it (`window_unavailable`). The JPEG
stays in memory, nothing sends input
or moves the pointer, a fault is a held frame, and `live_capture_needs_consent` stays
false, since X11 asks no capture question.

**The hub.** `dashboard/computer_use_live_hub.py` runs the rules on one daemon thread,
`computer-use-live`, never the subprocess pool or the dispatch pool, so a capture that
does not return holds only that thread. Every stream's ticks run on it, one at a time, so
such a capture also holds the other streams until it returns. The thread starts when a card first posts
`visible: true` and ends itself once nobody watches and no stream runs; as it ends, on
any path, it calls the backend's `live_thread_done`, which frees what the ticks built on
it (the Windows driver releases the UI Automation clients through
`windows_ffi.release_all_clients`, the release that is safe from any thread, so each
dispatch thread builds a fresh client on its next call). Each tick calls
`ComputerUseService.live_frame` under the tick's `scope_key`. The hub holds the one
cache of the facts, read again once a second; the source asks it on every step and the
routes share it, so no fact is older than a second: `enable_state.is_enabled`,
`computer_use.live` from the live config snapshot (unreadable reads as off), whether the
backend streams (its class has its own `live_frame`), and the capture consent, which is
ready unless the backend sets `live_capture_needs_consent` (the macOS driver does) and no
model capture in this gateway run has returned an image. Each frame reads the keystone
again in the service, so no frame is captured once Computer Use is off. Frames and state events reach the
event loop through `loop.call_soon_threadsafe`.

- **Frames** go as one binary message through the shared `live_frames` codec, header
  `{type: "computer_use_live_frame", session_key, stream, seq, w, h, app}`, where `app`
  is the display name bounded by the relay's charset (`screencast.app_label`) and
  never the window title.
- **State** goes as the `computer_use_live` event, `{session_key, stream, state,
  reason}`.
- **Audience.** Both go through `deliver_ws_host_owners_bytes` and
  `deliver_ws_host_owners` (`websocket_hub`), which send to the owner sockets that
  `redaction_audience.socket_reads_as_owner` passes: never a socket a Shared Crew
  teammate opened, and never an app token's. The relay's `deliver_ws_owners` reaches
  teammates as before.
- **Audit.** The SEL gets `computer_use_live_start` (`stream=<id>`) and
  `computer_use_live_stop` (`duration_s`, `frames`, `reason`, `stream`), caller
  `dashboard`. Never pixels, the app, a title or the session.

**The routes** (`dashboard/handlers/computer_use_live.py`, registered in
`routes/system.py`, labels `computer_use.live.visibility` and `computer_use.live.ack`,
tier `UNSTABLE`, deny-other for the pane relay): `POST /api/computer-use/live/visibility
{session_key, visible, client, run}`, where `client` is the tab's own id (at most 64
characters, empty when absent) and `run` a sub-agent's id
([above](#the-window-a-sub-agent-drives), empty when absent), answered with `heartbeat_s`
(`LIVE_HEARTBEAT_SECS`, 10 s) and the `session_key` that window's frames and states carry,
and
`POST /api/computer-use/live/ack {session_key, stream, seq, run}`, which names the chat
too. Each checks, in order: the
internal secret, 403 `internal_secret_required`; `require_owner_dashboard_request`, 403
`owner_only` for an app token, an anonymous caller or a non-owner session; a teammate,
403 `owner_only` by the `desktop.watch` row of `teammate_rules.OWNER_RULES`
([shared-crew spec](shared-crew.md#what-a-teammate-may-do)); a 4 KiB body cap; a slot
this dashboard owns, else 404 `unknown_session`; well-formed fields, else 400
`invalid_visible`, `invalid_client`, `invalid_run`, `invalid_seq` or `invalid_stream`; a
`run` of that slot, else 404 `unknown_run`; Computer Use
on, else 403 `computer_use_disabled`, or `computer_use_not_allowed` when a policy or this
edition keeps it off; the setting on, else 403 `live_off`. A
`visible: false` post skips the last two: it only drops that tab's watch, which starts
nothing, and a watch the gateway kept because the view was off would start a capture
for a card that is gone if the view were turned on again inside
`LIVE_WATCH_TIMEOUT_SECS` (25 s). A `visible: true` post and an ack keep both. No
listener is added: remote viewing goes through an SSH or SSM port forward to the
loopback dashboard.

**The card's stream** (`website/src/hooks/useComputerUseLive.ts`, used by
`ComputerUseLiveCard`). The card watches while its turn runs and it is on screen (an
`IntersectionObserver`, as the browser card's) or expanded, in a visible tab. It then
posts `visible: true` for the chat's session under its own client id (the tab's
`TAB_ID`, a colon and a number of its own, so two cards of one session in one tab, such
as the chat page and a pane, watch apart), again every
`heartbeat_s` the answer carries, and `visible: false` when it scrolls off, its turn
ends or the tab is hidden, also while its beats are refused, so the gateway drops its
watch with the view off. A session's posts go one at a time, in the order they were
made, so a `false` never reaches the gateway before a `true` sent earlier. A socket that
opens after the first counts as the card coming back: the store drops what the earlier
socket said (`opened`, which also covers a replaced socket whose close the page never
saw), and a watching card posts `false` and then `true`, so the gateway tells it the
state again. A refused post (403 or 404) comes back with its code (the view's
`refusal`), is not journaled as an error, and the card keeps showing the relay; it keeps
beating, so turning the view on needs no reload, except after `owner_only`,
`internal_secret_required` or `unknown_run`, which no beat can change: a run that is over does
not start again, and a follow-up is another run with a card of its own.
`useWebSocket` hands each binary message to `computerUseLiveStore` first, which takes
only `computer_use_live_frame` headers (the shared `live/liveFrame.ts` decoder) and lets
any other frame through to the browser card's store; the `computer_use_live` event goes
to the same store. Frames for the session key the visibility answer named paint on one
canvas through `live/livePaint.ts` (one bitmap, newest wins, no ring), and each painted
frame is acked. The canvas is the card's, or the sheet's while it is open: the sheet
takes the card's picture as it opens and gives the newest back as it closes. The gateway
may send a frame as soon as a `visible: true` post reaches it, and sends a frame of an
unchanged window only once, so a frame that arrives before the card listens (it scrolls
back in, shows again in a tab that was hidden, follows another session, or joins again
after another socket opened, and the moment between the answer and the listener) waits
in the store: the newest one for each session key, handed to the first listener of that
key and to no later one. The store keeps one only while a card of the page watches, and
drops it when its stream ends or another stream of that session is named, and when the
socket closes or another opens. The page keeps it rather than the gateway holding the
frame back, because only the page knows when it listens: it reads the answer, renders
and only then listens, all after the gateway has answered. A frame still decoding when
the card stops watching or follows another session is dropped unpainted and unacked. The
hook keeps no copy of a painted frame: it records whose frame is on the canvas (its
session, stream, `app`, size and paint time), and a painted frame never shows under
another session. A card that stops watching keeps that record and its canvas, so the
last frame stays when it scrolls off and back and when its turn ends; a card that
unmounts drops both, and mounted again shows its turn's relayed screenshot until the
next live frame paints. The end of a turn does not unmount the card: a row that lands
above a turn the reader follows, such as its prompt reaching a page that did not send
it, leaves the turn's rows mounted (the history spec's tail-append mount). No frame is painted or acked twice. A frame reads as its stream
being live even when the state event was lost, and a closed socket clears the store, so
a stale `live` does not outlive it.

The card's JSX reads the picture and every caption (the app, the line under the picture
and its time) from one pure function, `cardCaption`
(`pages/chat/computerUseLiveCaption.ts`), over which picture is shown and the live
frame painted, so no caption names a picture the card does not show. The canvas shows
the painted live frame until a relayed frame newer than it arrives, and while its stream
is live it stays over any relayed one; when the stream pauses or ends, or the socket
closes, that frame stays with the time it was painted, also while the tab is hidden.
While the canvas shows it, the card names its `app`, so a stream that follows another
app the agent read without a screenshot never sits under the app of the last
screenshot. The live badge says "Live" and shows only while the stream is live, so a
relayed screenshot is never called live, and the line beside it then says "Read-only"
alone. A live frame that no longer updates reads "Last live picture
<time>" (`components.computerUseLive.last_live_picture`), after the reason from the catalog
(`components.computerUseLive.*`, text nodes only) when there is one, or after "Live view
stopped: turned off in Settings" once the gateway turned the watch away as `live_off` (a
frame painted, so a stream ran). It stands alone when the card stopped watching, the
socket closed, or a new stream has painted nothing yet. A relayed screenshot is no live
frame that stopped: it reads "Agent's screenshot <time>"
(`components.computerUseLive.agent_screenshot`) in the same place, and the app is its
own. A reason names the live view, not the work, and its verb says what comes next:
"paused", "waits" and "starts" end by themselves, "stopped" and "off" need the
person. What ends each reason, read from the code that raises it:

| Reason | Words | Said by | Stream needed | In the first seconds | What ends it |
|---|---|---|---|---|---|
| `secure_field` | Live view paused: password field | a tick | yes | from the first tick | a walk of the window finds no password field |
| `walk_incomplete` | Live view paused: window too large | a tick | yes | from the first tick | a walk that fits the budget, of this window or the next one the agent drives |
| `window_unavailable` | Live view paused: window unavailable | a tick | yes | from the first tick | the window can be found, uncovered and captured again |
| `minimized` | Live view paused: window minimized | a tick | yes | from the first tick | the window is shown again, by the agent or the person |
| `blank` | Live view paused: window looks blank | a tick | yes | from the first tick | the window draws something |
| `denied_app` | Live view paused: app not allowed | a tick | yes | from the first tick | the agent drives an app the policy allows |
| `screen_locked` | Live view paused: screen locked | a tick | yes | from the first tick | the screen is unlocked, and on Linux every lock source can be asked |
| `not_responding` | Live view paused: window not responding | a tick | yes | from the first tick | the window answers its check again |
| `not_driving` | Live view paused: agent idle | the source, 10 s after the last call | it ended one, or a block that is over | no | the agent's next Computer Use call |
| `stalled` | Live view paused: capture too slow | the source, from a slow tick | it ended one | no | the agent's next screenshot of that window |
| `consent_pending` | Live view waits for the agent's first screenshot | the source | no | yes, once a call reached a window | that screenshot (macOS) |
| `busy` | Live view starts when another one ends. | the source | no | yes, once a call reached a window | one of the three other streams ends |
| `another_window` | Live view paused: another window is busy. Resumes by itself. | the source | yes | from the first wait | this stream's own next tick |
| `observation_withheld` | Live view stopped: screenshots denied | the source, between calls (`LiveSource._read_blocks`); a tick at most once | no | yes | the owner lets the desktop agent see screenshots (`desktop_agent_screenshots`) |
| `no_desktop_session` | Live view stopped: can't reach a desktop | the same | no | yes, also when every call is refused | the person runs Kiro Crew inside a signed-in desktop, or starts the private desktop (one that stopped three times or left a program behind, or that this computer cannot run). The words do not say that nobody is signed in: a gateway started over SSH or as a service gives this code while somebody is |
| `disabled` | Live view stopped: Computer Use off | the source or a tick, then each refused post (`computer_use_disabled`) | no | yes | the owner turns Computer Use on |
| `not_allowed` | Live view stopped: Computer Use not allowed here | the same, as `computer_use_not_allowed` | no | yes | the policy or the edition allows it; no link, since the switch is locked |
| `live_off` | Live view stopped: turned off in Settings | the source, then each refused post (`live_off`) | no | yes, as "Live view is off" | the owner turns the live view on |
| `unsupported` | Live view not available here | the source or a tick | no | yes, once a call reached a window | another desktop session or driver |
| `not_watched` | none, the picture alone | the source | it ended one | no | the card watches again |

The first two reasons that need the person are not left to a tick. `LiveSource` asks
`service.live_block` (is there a desktop session, may this caller see screenshots) for each
watched session that acts in its turn, as each call starts and returns and again each
`LIVE_RECHECK_SECS`. "No desktop session" counts only once no call runs, since that call may
be what starts the private desktop. Under the native Linux driver
`private_desktop.no_desktop_here` answers it, a read that makes no owner, thread or file.
With the private desktop on, only the states no call ends count (`latched`, `stuck`,
`unavailable`), and a program it needs that is missing (`Snapshot.missing`); one that is
idle, starting or failed for another cause starts with a call, so nothing is said
and a tick meanwhile is held `window_unavailable` by the driver. With it off, a look for a
desktop session (reused for 30 s, or until the driver reads a window, `window_seen`) answers, also where no private desktop can be offered, and
a display forwarded over the network counts as none, since the driver keeps to it and cannot
use it. Under every other driver it is `backend.session_refusal`. While Computer Use or the
live view is off, neither question is asked: the switch is the reason. A call whose
screenshots are withheld gets no `FrameScope`, but its session is recorded as acting, with no
window to stream (`frame_scope(withheld=True)`). It starts no stream, so nothing is captured and no audit record is
written, and a running stream ends with that reason. The reason holds for as long as the
turn is open and it is true, however long the agent does other work. When it is over, a
driving session gets its stream and any other card hears `not_driving`; a card that leaves
before that hears `not_watched`, since its page keeps what it was told.

The stream resumes by itself in every case once that has happened. When the gateway refused the watch as `live_off` and no stream exists, the line
says "Live view is off" (`components.computerUseLive.live_view_off`: no stream ever
ran), with or without a relayed frame, and a link, "Turn on in Settings"
(`components.computerUseLive.turn_on_in_settings`), opens Settings > Computer Use at the
live view switch, flashed as a Settings search hit is
(`highlight=computer-use.live-view-of-the-agent-s-window`). The same link stands beside
"Live view stopped: turned off in Settings", and beside "Live view stopped: Computer Use
off", where it reads "Turn on Computer Use in Settings"
(`components.computerUseLive.turn_on_computer_use_in_settings`, since that switch allows more
than a live view) and opens the Computer Use switch (`highlight=computer-use.enable-computer-use`):
`cardCaption` names the switch (`link`). "Live view stopped: screenshots denied" links, as
"Allow screenshots in Settings" (`components.computerUseLive.allow_screenshots_in_settings`),
to the row "Screenshots from Ask Kiro Crew requests" of the desktop agent's setup, not to the
page's "Attach screenshots", and only in the Mac app that shows that setup
(`useDesktopAgentOffered`). Settings search does not index that card, so the link names the
row by its `data-setting-key` (`highlight=key:desktop-agent-screenshots`), which
`useSettingHighlight` waits for (`LATE_MOUNT_ANCHORS`).
The chat never turns a setting on itself.

The two switches outlive the stream: once Computer Use or the live view is off, every
visibility post is refused (`computer_use_disabled`, `computer_use_not_allowed`, `live_off`), the stream's own state is
gone, and the card reads the refusal as the reason it stands for. So the line and its link
stay after the next heartbeat, and a card that mounts later shows them from its first post,
over every picture and with none.

What undoes such a line is an answered visible post, which the gateway gives only while both
switches are on. It is all the page hears while the agent is idle: the source has news
only for a session that drives. So on that answer the hook drops the refusal and a stored end
whose reason is `live_off`, `disabled` or `not_allowed` (`ComputerUseLiveStore.switchesOn`), unless that end
came after the post was sent, and the picture
speaks alone, "Last live picture <time>" or "Agent's screenshot <time>", until the agent acts.
The source does the same with what it would tell a card that joins, and with a tick's own
`disabled` (`LiveSource._forget_switch_off`). A card that does not watch reports no refusal: a
turn that ended asks no more, so its full-screen view never asks for a switch. The gateway
keeps the answer true: a tick that finds Computer Use off drops the cached facts
(`ComputerUseLiveHub._facts_are_older`), so a post after it is judged on a new read, and two
reads never overlap, so an older one never replaces a newer one.

Every other reason comes with posts that are answered, and
the gateway tells it again to a card that joins. Every other refusal (`owner_only`,
`internal_secret_required`, `unknown_session`, and the malformed-request codes) says nothing
about the live view, so the picture speaks alone. `computerUseLive.test.tsx` reads the codes
from the handlers and holds a row for each. "Live view stopped: turned off in Settings", the `live_off` stream
reason, is kept for a stream that ran and then ended because the setting went off. With
no reason and no picture at all the line says "Read-only", so a face with no picture
never names one. The table of states and words is in `computerUseLiveCaption.ts` and is
held by `computerUseLive.test.tsx`. That face says "No picture yet."
(`components.computerUseLiveView.no_picture_yet`) in the picture's place, with the
shared `InfoTip` beside it that says "Windows with a password field are never shown."
(`components.computerUseLiveView.password_windows_never_shown`), so the line reads as
waiting, not as a block; the `busy` line in that place has no tip. A
reason outside the closed set reads as a plain "Live view paused", and a raw code never renders.
A live frame's `app` counts only as a string, whose charset and length the gateway
bounds (`screencast.app_label`); any other names no app, and the frame still paints and
is acked, since an unacked frame would lower the picture.

**Settings.** The More section of `ComputerUsePanel` holds the switch
(`computer_use.live.enabled`) and, while it is on, the frame-rate select over
`max_fps_choices`. The optimistic save merges `live` key by key, as the PUT does
(`optimisticConfig`).

---

## Cursor Motion: a real desktop overlay, cosmetic only

`computer_use/cursor_motion.py` (geometry) + `overlay.py` (gateway supervisor) +
`overlay_proc.py` (the AppKit child) + `overlay_win_proc.py` (the Win32 child). A
**fake cursor drawn on the operator's real desktop**, animated along the path of a
`global` click or drag. It exists for one
reason: an unattended desktop action is otherwise unreviewable in real time — a
human glancing at the screen sees a window change with no indication of what
caused it. The overlay makes "the agent is about to press *that*" visible.

It is **purely cosmetic and never on the success path of a tool.** Nothing it does
can make a call fail, and nothing it draws can make a call succeed. Three
structural properties enforce that:

- **It is not the pointer.** The overlay is a drawn image; the physical cursor is
  untouched, and the pointer path works with the overlay off. It draws only before
  a `click_method: "global"` click or drag (see *Where it is invoked*), so an
  `accessibility`, `app_post` or `sky_click` click shows nothing. Turning Cursor
  Motion on grants no new capability, which is why it is an ordinary `config.json`
  preference (the typed `ComputerUseConfig.cursor_motion` field, **default OFF**)
  rather than a keystone flag.

**Where it is invoked.** `overlay.show_pointer_motion(x, y, count, window_id=...)` is
the sync seam the blocking dispatcher calls from `tools._perform`, with the target's
window id, immediately before a
gesture whose `moves_pointer` is true — i.e. only `click_method: "global"` clicks
and drags. The app-scoped and accessibility paths never move the physical cursor,
so animating one there would show a gesture that is not happening. The dispatcher
runs on a worker thread, so the seam schedules the animation onto the gateway loop
with `run_coroutine_threadsafe` (bound per request by the invoke handler, which
runs *on* that loop) and does **not** await it: waiting would add the glide's
duration to every pointer click. Ordering is therefore best-effort — the click may
land a few milliseconds before the drawn cursor finishes arriving — which is the
deliberate trade against putting an animation on the critical path.

The Settings row appears only on macOS and Windows, the two platforms with a child
that draws, and only once computer use itself is enabled, because until then there
is no click for the cursor to show.
- **It never raises and never blocks the loop.** Every `CursorOverlay` method
  swallows every exception (a dead child, an unavailable AppKit, a full pipe all
  degrade to "no visual cursor") and the animation is fire-and-forget: the command
  is written and the coroutine returns rather than awaiting ~1.4s of decoration on
  the latency path of a real action. Spawn is `asyncio.create_subprocess_exec` with
  one bounded `wait_for` on the readiness line.
- **It is screenshot-invisible BY DESIGN.** The macOS child sets
  `NSWindowSharingNone` (`setSharingType: 0`), verified A/B: the overlay renders on
  the desktop and does not appear in `screencapture` output. The Windows child sets
  `WDA_EXCLUDEFROMCAPTURE` (`SetWindowDisplayAffinity`) and reports not ready when
  that fails, so a window a capture could show is never drawn; the Windows capture
  is `PrintWindow` of the target alone, which never holds another window's pixels
  either. That is a correctness
  requirement, not a nicety — the agent screenshots the same screen it is drawing
  on, and a fake cursor in the pixels the model reads would be an artifact the model
  reasons about as if it were part of the application.

### Where the cursor sits (macOS)

The child draws a tinted arrow of its own (a `CAShapeLayer` edged in white), not the
system arrow, so it cannot pass for the user's pointer, and its tip is the point the
action names. Its window is at the normal window level, ordered with
`orderWindow:relativeTo:` (`NSWindowAbove`) directly above the window the action
addresses, which every command names. Every window the user keeps above that one,
their front app included, covers the cursor. Before every order and on every frame
the child checks that the number is among the visible window numbers of every app
(`windowNumbersWithOptions:`, numbers only, inside its own autorelease pool), and
hides when it is not, when the check fails, or when a command names no window. It
never orders relative to a number it has not seen on screen, because AppKit puts a
window ordered relative to an unknown number above every window of its level, over
the user's front app. A shown cursor is re-checked and re-ordered between commands
too, so a window raised over the target covers it and a target that closes hides it.

`NSWindowSharingNone` keeps the cursor out of captures, but the window list still
names its window, a layer-0 window directly above the target at the very point a
click aims at. So the child reports its own window number on its ready line
(`KIROCREW_OVERLAY_READY 1 <number>`; a line without a positive number is a failed
start), and `point_guard_macos.on_screen_windows()` leaves out exactly that window,
only while the supervised child is alive and its pid owns the window
(`overlay.overlay_window()`, which never spawns and never raises). A number the
window server hands to another app's window after the child is gone is seen again.
`point_verdict` and `apps_macos.list_apps` read that list.
The by-id lookups (`apps_macos.window_bounds`, `sky_click`'s re-check) read the raw
list, because the cursor's number never names a target.

### Where the cursor sits (Windows)

`overlay_win_proc.py` draws the same glyph (rasterized once, at the system DPI, into a
premultiplied bitmap) in a layered, click-through, no-activate tool window
(`WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW`), never
`WS_EX_TOPMOST`. Its one thread is made per-monitor DPI aware with the thread setter,
never the process-wide one, so its coordinates are the physical pixels the Windows
driver measures every point in; a setter that exists and fails means no cursor rather
than one drawn at a differently scaled point. Before every placement and
on every frame it reads the window the command names, and hides when that window is
gone, hidden, minimized (`IsIconic`), cloaked (`DWMWA_CLOAKED`), itself topmost, or
cannot be read. Otherwise `SetWindowPos` with `SWP_NOACTIVATE` puts the cursor
directly beneath the window just above the target (`GetWindow(target,
GW_HWNDPREV)`), which is directly above the target, so every window the user keeps
above that one, their front app included, covers it. A cursor already directly above
the target keeps its rank. `HWND_TOP` is used only when nothing, or only topmost
windows, sits above the target, because the target is then the top of the band
itself; `HWND_TOPMOST` is never asked for. A shown cursor is re-checked between
commands, as on macOS.

The child reports its window handle on the ready line. `WindowFromPoint` passes over a
layered click-through window, so the hit test should never name it; if it does,
`apps_windows.hwnd_owns_point` takes the window beneath it at the point instead
(`windows_ffi.root_window_beneath`: the first live, on-screen top-level window below it
whose rect holds the point, 0 when none does), and only for the handle the live child
reported while that child's pid owns it. `list_apps` never lists the window: it has
no title.

### Why a separate process

AppKit needs a main-thread run loop, a Win32 window needs its messages pumped on
the thread that made it, and the gateway's main thread **is** the asyncio loop, so
the overlay cannot live in the gateway at all. `overlay_proc.py` is therefore its
own process (`python -m kiro_crew.computer_use.overlay_proc`, fixed argv, nothing
agent-supplied in it) driven by newline-delimited JSON on stdin, and so is
`overlay_win_proc.py` on Windows (`-m kiro_crew.computer_use.overlay_win_proc`,
started with no console so a console-less gateway opens no window for it). Both
children read stdin, print the ready line and exit through one loop
(`overlay_proc.serve`), and pace the glide and the pulse through one base class
(`overlay_proc.GlideWindow`); each supplies only its window's primitives. It has its **own ctypes surface**, a documented exception to "`macos_ffi.py`
and its owners are the only modules that touch ctypes". That invariant keeps the FFI
hazards of the AX and CoreGraphics surface in one audited module family inside the
gateway. It does not stop a native fault there from taking the gateway down (see
[Known limitations](#known-limitations)). The overlay's own address space is what
bounds its faults: a fault in this separate short-lived child costs one animation.
The child's docstring says so.

`overlay.py` serializes on one `asyncio.Lock` — the child's stdin is an ordered
byte stream and two concurrent writers would interleave half-lines — and the lock
is created lazily, because an `asyncio.Lock` built outside a running loop is the
cross-loop hazard `kiro_crew/__init__.py` documents.

Off macOS and Windows, and whenever the opt-in is off, `cursor_motion_enabled()` returns False
before anything else in every method, so a Linux CI shard exercises these bodies
and observes that no child is spawned. `show_pointer_motion` additionally no-ops
when no gateway loop is bound — a coroutine scheduled onto a loop nobody runs would
never execute, and a closed loop (a gateway restart) is treated the same way. The
config read stays `getattr`-based even though the field is now declared, and fails
to OFF: an unreadable setting can only ever mean "no decoration", never "start
drawing on the user's screen".

### The path model is pure geometry

`cursor_motion.py` has **no ctypes, no subprocess, no AppKit, no config read** —
given a start and an end point it returns sampled screen points plus a duration,
and every function is total in its arguments. That is what makes the *feel* of the
animation unit-testable on a display-less CI shard: a regression in how the cursor
moves fails an assertion on numbers rather than requiring somebody to watch a
screen. The shape is one cubic Bezier bowed by a perpendicular arc
(`clamp(distance * 0.22, 28, 110) * curve_scale`), asymmetric control points so the
cursor leaves fast and arrives settling, driven by a velocity-Verlet spring on
**progress** (not position) at a fixed 1/240s step — so the spring's slight
numerical overshoot past 1.0 is clamped before sampling and the drawn cursor can
never overshoot the point it is advertising.

Coordinates are **top-left** everywhere in this module, matching the AX/CG
surfaces and `screencapture -R`. The bottom-left flip AppKit's `NSWindow` origin
needs (`y_bottom = H - y - h`) happens in `overlay_proc` alone, at the one place
that actually talks to AppKit.

---

## Always-on floors (no policy key, and none will be added)

These are the protections that survive the governance removal, and they survive
BECAUSE they were never governance keys. Each is unconditional code — no policy
file, no profile, no toggle — which is exactly why removing the ceiling did not
touch them. They sit with `_SENSITIVE_HOME_DIRS` and the credential redaction:

- **Secure-field value redaction** — `render` emits `<secure>`; the value bytes
  are never rendered, not truncated, not masked-with-a-hint.
- **Whole-window screenshot suppression** when any node is secure.
- **Credential / exfil redaction** — every renderer ENDS with
  `policy.redact_result`, which routes through `platform.redact_via_context` (so
  a loaded companion's extra credential and cookie patterns apply). This is the
  primary egress control for tree text, not belt-and-suspenders: live probes
  observed real filesystem paths, mounted volume names, bundle ids and document
  names in accessibility trees and window titles.
- **Refusals go through the SAME exit as results** (`tools._refusal`). A refusal is
  prose about the desktop: a fingerprint-drift message embeds
  `render.describe_record` for the cached AND the fresh element (two accessibility
  titles, each clipped to `DESCRIBE_TITLE_LIMIT` on one line, so no title line can
  pass for a tree line; `render.fit_ahead` keeps any refusal inside
  `RESPONSE_RESERVE`), a driver failure quotes the app label, `check_app` names
  the resolved bundle id. So `_refusal` applies both controls in the same order the
  result path does — `gate.apply_observation_ceiling` over the sentence as the
  `text` channel, then `policy.redact_result` — and when `element_values` is denied
  it replaces every quoted fragment with `<redacted:policy>`, keeping only the
  actionable half. Without this, provoking a drift would be the one path around both
  the redaction pass and the observation ceiling. The tree a drift or stale refusal
  carries goes through `_render_snapshot` like any tree, after that sentence
  (`tools._refusal_with_state`), never inside it.
  Refusals that are 100% Kiro Crew's own static prose (the primary-enable refusal, the
  generic governance denials, the "pass an `element_index`" hint) skip it by
  construction: no desktop text to leak, and redaction could only mangle them.
- **Per-call SEL audit** — every permitted call emits `log_tool_invocation`, every
  denial `log_governance_decision`. The redaction inside those writers is
  load-bearing: a denied `set_value` reason can carry the text the agent tried to
  type, and an `item` can be a path-bearing window title.

**Refuse any future request for a policy key that re-enables secure-field
values.**

---

## Platform support

| Platform | State |
|---|---|
| macOS | Supported. ApplicationServices AX + CoreGraphics + ImageIO via ctypes. A `driver` key an older release wrote is not read, so a keystone that holds `driver: upstream` runs this driver too. |
| Windows | **Full tool set.** UIAutomationCore over raw ctypes COM (no `comtypes`) + `PrintWindow`/GDI+. Element-addressed actions go through UIA control patterns: the pointer does not move, no keystroke is sent and the driver writes no focus, but the app can still take keyboard focus and the foreground in response (an `Invoke` on a background Edge window did), and the result says so: the foreground window is read before and after the call ([When the target comes to the front](#when-the-target-comes-to-the-front)); the pointer and keyboard routes exist but are opt-in by name, because Windows has no per-process input delivery. A right or middle click by element refuses and names `global`. A left single or double `auto` click at a point presses the control UI Automation's hit test finds on top there, once the cached snapshot confirms it by role, title and frame, or refuses, and never moves the pointer. A scroll on an element that does not scroll moves its nearest scrolling container and names it. See [The Windows driver](#the-windows-driver). This is the only Windows driver: a keystone that holds `driver: upstream` from an older release runs it too ([The retired `driver` key](#the-retired-driver-key)). |
| Linux | **Native driver** (`linux_driver.LinuxBackend`, see [The native Linux driver](#the-native-linux-driver)): X11, and a Wayland desktop observed only: the accessibility tree of native Wayland windows with no `DISPLAY` (route `wa`), and of X clients and native Wayland windows listed together on Xwayland or with a local `DISPLAY` (route `wx`), each with `observe_tree` only, no capture and no raw input. It is the only Linux driver. A keystone that holds `driver: upstream` from an older release runs it too, and the files that release downloaded are removed once at the next gateway start ([Removing the downloaded driver's files](#removing-the-downloaded-drivers-files)). |

**What the Linux proof hosts cannot show.** The Linux default is proven under Xvfb
with openbox on Ubuntu 24.04, and under Xvfb with no window manager on Amazon Linux
2023 and Amazon Linux 2, each with an AT-SPI bus. Those hosts leave these unproven:
`/dev/uinput` hotplug as X input; capture of an obscured window, since no compositor
runs; a real input seat, the keyboard and pointer of a signed-in user; a window
manager, and any desktop service other than `dbus-daemon`, on Amazon Linux; any
depth other than 24, since every fixture is depth 24; and a desktop shell's
accessibility switch, since no desktop shell runs. A GNOME Shell 46 desktop on Xorg
on Ubuntu 24.04 covers part of that list: setup read the shell's accessibility
switch as off and said so. It runs a compositor but captured no obscured window,
and it has no physical keyboard or pointer.

Every unimplemented path **refuses rather than raises**, mirroring how
`dashboard/handlers/terminal.py` handles the Windows PTY, and names what is
missing so a user learns something and a maintainer finds the next step. When
`supported` is false the Settings panel renders the reason and no toggle.

### The macOS desktop session

`computer_use/session_macos.py` owns the macOS session facts; it has no ctypes and
reads through `macos_ffi`. Two inputs, both read fresh on every call:

- **The owner of `/dev/console`** (`console_owner()`, `-1` when it cannot be read).
  `root` owns it at the login window, another uid owns it while another user is at
  the Mac (fast user switching), and this process's uid owns it when its user is.
- **Whether CoreGraphics gives this process a GUI session dictionary**
  (`macos_ffi.session_dictionary_present()`). `CGSessionCopyCurrentDictionary` returns
  NULL for a caller outside a Quartz GUI session (`CGSession.h`): a gateway started
  over SSH sees no window and reaches none. It is an optional row of
  `macos_ffi_bind._OPTIONAL_FN_SPECS`, read through `cg_session_dictionary_function()`;
  the dictionary is released at once. A macOS without the symbol, frameworks that
  will not load, or a read that raises all read as unknown, and unknown refuses
  nothing. A process inside a GUI session still gets its dictionary while its user is
  switched out (`CGSession.h` gives it `kCGSessionOnConsoleKey`, whether the session
  is on the console), so a NULL one is a process outside every GUI session, which
  switching users does not change. Measured on macOS 26.7.3: a shell at the desktop
  and a launchd job in the `user/<uid>` domain both get a dictionary; fast user
  switching is not measured here.

The answers are a closed set of cause codes, `nobody_signed_in`,
`other_user_at_console` and `outside_window_server`, each with one sentence in
`CAUSE_TEXT`; none names Settings, and the `outside_window_server` sentence names both
fixes (start Kiro Crew from Terminal at the Mac's desktop, or run `kirocrew service
install` again while signed in at the Mac, for the login service). Two readers:

- **Setup**, through `desktop_session.detect_macos`, which delegates: either
  input refuses (`refusal_cause`), so the console rule that keeps fast user switching
  out of `ready` is kept and a process outside the window server is `KIND_NONE` too.
  Nobody signed in comes first, then a window server that answers no session, then
  another user at the console; setup reads `temporarily_unavailable` /
  `no_desktop_session` with the cause's sentence. The code itself travels as the setup
  document's `session.cause` (`SessionInfo.cause`, empty for every session that was not
  refused and on every other platform); the handler keeps it only from its own copy of
  the set (`_SESSION_CAUSES`, pinned equal to the keys of `CAUSE_TEXT`) and sends `""`
  for anything else, and the dialog picks its body from it (see Setup). It reads the
  session of the process that asks, so `kirocrew computer setup` answers for its own
  shell (its usage text says so).
- **The dispatch chokepoint**, through `MacOSBackend.session_refusal()`
  (`REFUSAL_UNSUPPORTED` with the cause's sentence). It refuses only when the window
  server answers no session (`dispatch_cause`): with no session nothing lists, walks,
  captures or sends. The cause is then `outside_window_server` unless nobody is signed
  in: another user at the console is not what keeps this process out, so switching
  back would not help. Another user at the console with a session still answered
  refuses no verb, because what a verb does then has not been measured. `kirocrew
  computer call` over SSH refuses the same way, because it dispatches in its own
  process.

`status()` and `kirocrew computer doctor` are unchanged: they report whether the
frameworks load. Pinned by `test_computer_use_session_macos.py` (both facts, both
readers, through the dispatcher) and the setup cases in `test_computer_use_setup.py`.

**The screen lock** is a third fact, and it explains an empty read rather than
refusing anything. While the Mac's screen is locked, macOS is reported to show an
accessibility client no app's windows, so `AXWindows` reads empty for every app, and
from macOS 14 the screen saver and display sleep are reported to lock the session too,
even with no password set (both observations are credited in `NOTICE`; a locked run is
still to be measured here).
`macos_ffi.session_screen_locked()` reads `CGSSessionScreenIsLocked` from
the same session dictionary on every call, as a CFBoolean or a CFNumber: true or
nonzero is locked, false, zero or an absent key is unlocked, and no dictionary or a
value of another type is unknown. The key is not in Apple's public headers, so
`test_computer_use_skylight.py` pins it to `macos_ffi_window.py` like a private symbol.
`session_macos.screen_locked()` counts only a definite yes and never raises. Its one
reader is `snapshot_macos._no_window`, which the snapshot and the element lookup share:
when the window read comes back empty and the screen is locked, the error keeps the
raw AX code, names the lock (`SCREEN_LOCKED_TEXT`) and drops the Electron launch hint,
which would send the agent after a cause that is not there. A walk that finds a window never reads the lock, and
an unknown read keeps today's message. No verb refuses while the screen is locked: a
refusal waits for a base run that shows a verb's input lost or misdirected there.
Measured on macOS 26.7.3 unlocked: a dictionary without the key, read as unlocked.
Pinned by `test_computer_use_screen_lock_macos.py` (each stored shape, the release,
the fresh read, the message both ways, no read when a window is found), and the
lookup's message by `test_computer_use_macos_lookup_drift.py`.
A locked Mac was then measured (macOS 26.7.5, locked for five hours with the display
asleep, the app started under the lock) to answer `AXWindows` with the application
element alone, not with an empty list. `_frontmost_window` reports that read as
`AX_SELF_REFERENCE_ONLY`, and `_no_window` asks the lock for it too: while the screen is
locked the error names the lock, carries what was listed where the AX code would be, and
drops the advice to restart the app or log out, which would not help. Unlocked or
unknown, it keeps the malformed-state sentence. A read the app did not answer and a
window accessibility does not list keep their own sentences, locked or not. A window
that was open before the lock is not measured. Pinned by `TestAnAppThatListsOnlyItself`
and `TestTheDispatcherNamesTheLock` in `test_computer_use_screen_lock_macos.py`, and for
the lookup by `test_computer_use_macos_lookup_drift.py`.

### The retired `driver` key

Each OS has one driver, Kiro Crew's own, and nothing is downloaded.
`backend.select_default_backend` builds `MacOSBackend`, `WindowsBackend` or the X11
`LinuxBackend` and reads no keystone key to choose. Earlier releases wrote a `driver`
key (`auto`, `native` or `upstream`) into the owner-only `computer_use.json`, and
`upstream` selected the downloaded driver on Linux and Windows. That name is retired:

- **Old files may hold it; nothing reads it.** No module reads `driver`, whatever it
  holds (`upstream`, a stale `native`, or a value no release wrote such as `"x"`, `3`
  or `null`), so every keystone runs the built-in driver of its OS.
- **PUT and Apply keep it.** The Settings PUT and a pending edit's Apply rewrite the
  keystone with the key left as it was, byte for byte, so a downgrade reads the value
  the owner set.
- **macOS `upstream`** was refused with a typed reason. It now runs the native driver,
  so it works when `enabled` is true.
- **Windows `upstream`** ran the downloaded driver, which delivered in the background
  only. The built-in driver keeps the tool set and names what differs: a key press
  takes focus and says so, a coordinate click resolves to the control under
  the point or refuses naming `element_index` and `global`, and a drag needs `global`
  ([The Windows driver](#the-windows-driver)).
- **Linux `upstream`** runs the native driver and setup shows its desktop check. The
  Linux session texts no longer offer `driver: upstream` as a way back
  ([The native Linux driver](#the-native-linux-driver)), and the private desktop's
  Start writes no `driver` key.
- **A stale setup action** (`install`, `restart_driver`, `use_builtin_driver`, from an
  old tab or a script) answers HTTP `400 unknown_action`.
- **An older gateway's document** is the dialog's error view with Check again alone,
  whatever its state (`namesRetiredDriver`): the page's other actions would turn on, run
  or remove the old driver there. It is one whose `driver.kind` is neither `native` nor
  `none`, or is `none` beside a `progress` key: every release that had the driver sends
  that key in every document, and no later one does. The card's badge still reads Off
  while Computer Use is off, and its switch opens the dialog instead of turning it on.
  An older gateway that names its built-in driver keeps every step.

### Removing the downloaded driver's files

An older release could leave the downloaded driver's tree under
`<data-home>/computer-use/`. `computer_use/driver_removal_migration.py` removes it.
Every gateway start kicks one pass on a worker thread, a dashboard's once its saved
chats are back (`dashboard/server_runtime/maintenance.py`, `_kick_driver_removal`, called
from `dashboard/server_runtime/start_around_tabs.py` and
`dashboard/server_runtime/api_entrypoint.py`); `run` never raises an `OSError`, and the
kick logs any other failure as a warning, so a leftover file never fails the gateway. There is no marker: a pass with nothing to
remove costs a few `lstat` calls.

- **A closed list.** Only what the installer wrote is removed, by exact name directly
  under the leaf. `driver/` goes while it holds nothing but a directory per pinned version
  (`VERSIONS`; every release pinned the same one, `0.47.8`) and the `.staging-*`
  directories; with anything else in it, a link included, it is left whole. Then the
  driver's private `home/`, and the `FILES` `install.json`, `install.tmp`,
  `setup-state.json` and `setup-state.tmp`. Nothing else in the leaf is touched, and the
  leaf itself stays.
- **Never under an older gateway.** Every release that could download the driver holds
  `<data-home>/gateway.lock` for the gateway's whole life. A pass removes something only
  while this very process holds that lock (`gateway_lock.held_by_this_process`, set by
  `GatewayLock.acquire` and cleared by `release`); otherwise every file stays for the next
  start. It asks no lock probe: on Windows the lock hides the pid stamp from every other
  handle. An older install's `kirocrew computer call` takes no lock: beside this gateway,
  its next call answers that the driver is not installed.
- **Never the keystone or the check record.** `computer_use.json` is outside the leaf
  and `desktop-check.json` is not on the list, so both stay byte-identical.
- **Links are refused.** Every segment below the data home is read with `lstat`
  first. A symlink or a Windows junction at the leaf or at a listed entry, and an
  entry of another kind than the installer wrote (a file where `driver/` should be),
  is refused and left in place, never followed.
- **Read-only trees.** The installer sealed its version directories read-only. A tree goes
  through `platform_compat.rmtree_force`, which adds the owner's write bit back
  without following a link and, on POSIX, refuses a tree that is no longer the
  directory this pass read.
- **One WARNING line.** A pass that finds anything logs one line naming what it
  removed, left in place and left for the next start (`Removal.summary`), at the
  gateway's default log level.
- **Retry at the next start.** An entry the OS will not remove now (a file another
  process holds open on Windows) is left, and the next gateway start tries again. The
  leaf stays sealed in the sandbox meanwhile, so a leftover file is never a write path.

RFC phase Y removes this migration again.

### The `computer-use` leaf in the sandbox

`<data-home>/computer-use/` (`check_record.LEAF`, `check_record.leaf_dir`) is a
READONLY crew-home leaf and a protected path, like the keystone and the Browser
Harness prefix. The six rows that name it keep their dispositions:
`security/paths_lists._CREW_SECRET_LEAVES`, `sandbox_leaves._CREW_READONLY_LEAVES`,
`sandbox_leaves._CREW_CHILD_WITHHELD_LEAVES`,
`sandbox_precreate._CREW_PRECREATE_READONLY_DIR_LEAVES`,
`sandbox_precreate._CREW_NOFOLLOW_READONLY_DIR_LEAVES` and
`sandbox_precreate._DELEGATED_OVERLAP_LEAF_REASONS`. They now guard the built-in Linux
and macOS drivers' desktop check record (`desktop-check.json`), so a sandboxed process
cannot write a pass, and, until the cleanup above has run, the files an older build
left there.

The floors in `computer_use/floors.py` run from `service.py` for every backend:
screenshot suppression (secure element, truncated walk, unknown window), secure
values dropped, the live-view frame emitted once after the spool, pointer
confinement to the window bounds (fail closed when unknown; native drivers keep
their own checks via `confines_points_natively`: the macOS driver holds its
pid-routed points to the target window's rect and its `global` points to what is
drawn there, and the native Linux driver sets it on route `wa`, and on `wx` under
a Wayland variable, where it refuses every point itself), keystrokes only to an
addressed element, and name-only launch queries (`floors.check_launch_query`, in
`service.launch_app` before any backend is called). The self-window title
preference (`floors.representative_window`) is the one rule the drivers apply,
because only a driver knows whether its input goes to a process or to one window:
the macOS driver and the native Linux driver call it for each process they list (both
read the dashboard's name once per listing and pass it as `bot_name`), and the Windows driver lists every window and keeps a denied title per
window handle.

### The Windows driver

Reading and input both work through real UI Automation, and the whole layer above
the driver (the keystone, schema validation, the snapshot index, fingerprint
drift, redaction, the SEL audit) runs unchanged. Files: `windows_ffi.py` and its owners (the Windows-native surface),
`apps_windows.py`, `snapshot_windows.py`, `capture_windows.py`, `windows_driver.py`,
`windows_desktop.py`, `windows_foreground.py`, `point_click_windows.py`, `point_hit_windows.py`,
`scroll_windows.py`, `disabled_windows.py`.

**No call runs outside a signed-in desktop session.** A service, or a process
started over SSH, runs in Session 0, which has no desktop: its window list is empty
and nothing sent there reaches a screen anyone sees. `windows_desktop.py` is the
one owner of that fact. `session_id()` reads
`ProcessIdToSessionId(GetCurrentProcessId())` through a `kernel32` loaded on each
call with `argtypes` and `restype` set, and answers `None` off Windows, on a FALSE
return or on any exception. It is not memoized: the session never changes for the
life of the process, and a memo would be one more process cache for every test to
reset. `refusal_reason()` answers `None` for session 1 and above, the Session 0
sentence for 0 and an unreadable-id sentence for `None`, so an id that cannot be
read fails closed instead of reading as a desktop.

- `WindowsBackend.session_refusal()` turns a reason into `REFUSAL_UNSUPPORTED`
  (`computer use is not supported on this platform (windows): <reason>`), guarded so a
  fault in the read refuses with the unreadable-id reason. Through the
  [backend seam](#the-backend-seam-and-the-shipped-fake), every tool but
  `computer_end_turn` refuses at the chokepoint before any UIA, capture or `SendInput`
  call, and `kirocrew computer call` run over SSH or from a service refuses the same
  way, because it dispatches through the same chokepoint.
- `status()` stays `supported=True` and carries the same reason: a session with no desktop is a setup state, and `kirocrew computer
  doctor` names it (`Supported: yes, but no call runs until this is fixed: <reason>`,
  for any backend that reports supported with a reason) instead of a bare yes.
- `desktop_session.detect_windows` reads the same fact and sentence: Session 0
  is `KIND_SESSION0` and an unreadable id is `KIND_NONE`, both unsupported, so setup
  reads `temporarily_unavailable` / `no_desktop_session`.
- Outside computer use, `platform_compat_trust.desktop_launcher_available` (whether the
  dashboard offers "Show in file manager") and `cli_open.open_url` (`kirocrew open`)
  ask `refusal_reason()` too: a Session 0 gateway offers no file manager, and
  `kirocrew open` exits 1 with the reason instead of calling `os.startfile`.
- **A signed-in session can still take no input.** While the screen is locked, the
  session is disconnected, or a sign-in or elevation prompt holds the secure desktop,
  `OpenInputDesktop` was measured failing with error 5 and `SendInput` inserting none
  of its records with error 5, while UI Automation and capture kept working, so this
  never refuses at the chokepoint and never changes `status()`.
  `input_desktop_reachable()` clears the last error, opens the input desktop with
  `OpenInputDesktop(0, FALSE, DESKTOP_READOBJECTS)` and compares its `UOI_NAME` with
  that of `GetThreadDesktop(GetCurrentThreadId())`, closing only the handle it opened
  (the thread's desktop handle belongs to the thread). It reads False on error 5 or on
  differing names, True when they match, and `None` off Windows, on any other error,
  on a name it cannot read and on any exception; `user32` is loaded on each call, as
  `kernel32` is for the session id. It is asked only where a focus write or an effect
  the agent could not undo comes first, or where the answer picks what a refusal names.
  A call that sends no input is not asked: pressing and selecting by element, setting a
  value, reading the tree and capturing were measured working while locked; a scroll
  moved Explorer's file list one page (0% to 1.9%) locked, disconnected and behind the
  prompt; and an `auto` point click at a point the window still owned works there too,
  because that route presses by pattern (`SelectionItem.Select` on a list item) and
  sends no pointer input. Locked, disconnected and behind the prompt it moved the
  selection from another item to the item it named (`pressed element N (ListItem ...)
  via SelectionItem.Select`). Toggling and expanding were not measured there:
  - The focus write of `type_text` and `press_key` by element (`WindowsBackend._focus`)
    asks before it writes. Measured locked, disconnected and behind the elevation
    prompt without the check, both waited about 2 s and were then refused as the
    element not taking keyboard focus (`_ERR_FOCUS_NOT_HELD`, or `_ERR_FOCUS_FAILED`
    with 0x80004005 under the prompt), which names the wrong cause and a recovery that
    cannot work; no keystroke was sent. A False answer refuses at once with focus
    untouched (`took_focus` False): "no keystrokes were sent and keyboard focus was not
    moved: " and `INPUT_DESKTOP_REASON`, and for `type_text` then that
    `computer_set_value` can still write the field, measured writing a field while
    locked. True or `None` writes focus as before. A focus refusal past the check asks
    again (`_unless_input_lost`), so a session that stopped taking input meanwhile is
    named ("no keystrokes were sent: " and the reason) instead of the element, with the
    refusal's own `took_focus`. The focused-element route and every pointer gesture
    send first and name the cause after.
  - A point `hwnd_owns_point` refused (`_point_refusal`: a `global` click or drag, and
    an `auto` point click as it is resolved and as it is pressed). In those states a
    point inside the window can read as not the window's, where "bring the window to
    the front" cannot help: measured disconnected for a `global` click and drag on
    Notepad, and locked, disconnected and behind the prompt for one point click on
    Explorer, while another Explorer point read as the window's, and its press moved
    the selection to the item it named, locked, disconnected and behind the prompt. A
    False answer names the session instead (`_REFUSE_POINT_NO_INPUT`) and says an
    element click still works,
    measured pressing a control in all three states, but only for a point the window
    could own (`_could_own`): inside its frame and on the virtual screen, both read
    live (the frame through `apps_windows.window_bounds`, the screen through
    `windows_ffi.virtual_screen` in a DPI scope, because `_press_point` asks after
    leaving its own, and both because a maximized window's frame starts at (-9, -9) and
    runs past the screen). A point off either keeps `_ERR_POINT_NOT_OWNED`, as does any
    failed read. The points measured were off both: on an 800x600 screen, with the
    window's frame ending at the screen's right edge, (881, 175) and (881, 263) were
    refused by the check unlocked, after an unlock, disconnected and after
    reconnecting, and (881, 207) got `_ERR_POINT_NOT_OWNED` unlocked, locked, after an
    unlock, disconnected and after reconnecting for an `auto` point click, and
    unlocked, locked and disconnected for a `global` click. A point inside the frame
    but off the screen, such as a maximized window's border, was not measured, so what
    the check answers there is not known. Two residuals, each at most one extra turn
    that cannot loop: a point inside the frame but under another window gets the
    session text while locked and the ownership text after unlocking; and the virtual
    screen is read as one bounding rectangle (`GetSystemMetrics` `SM_XVIRTUALSCREEN` to
    `SM_CYVIRTUALSCREEN`), so with monitors of unequal size or offset, a point inside
    the window's frame and that rectangle but on no monitor gets the session text while
    locked too, then whatever the ownership check answers once input is back. Asked
    only once the point was refused, so a point the window owns goes on to send.
  - `refused_input_reason()` runs after Windows accepted none of a `SendInput`
    gesture (see the short-count rule below) and picks `INPUT_DESKTOP_REASON` on False
    and the UIPI clause otherwise: UIPI leaves the input desktop as it was.

**The session claims what the driver does.** `desktop_session.detect_windows`
describes the built-in driver: an interactive session reports
`capabilities.background_input` false, because a key press goes to the operator's
keyboard focus, taken first for an addressed element (`WindowsBackend._focus`). The
other four capabilities are true. It lists no limitation: `limitations` is backend
English the Settings card's Diagnostics list renders as-is, so the localized
capability row (`cap_background_input`, No) carries the fact. The keystone-off and
policy-locked documents read the same session; the Session 0 and unreadable-id
documents carry no capabilities and the reason in `problem`.

Five things differ from macOS in ways that are load-bearing rather than
incidental. Each was measured on Windows 11:

- **A host process's name is not an app identity either, so a hosted window is
  named by its TITLE.** `ApplicationFrameHost.exe` fronts every packaged/UWP app, and
  `policy.check_app` matches `bundle_id` and `name` — so taking the host's name gave
  an operator two bad options and no good one: a deny rule on the real app matched
  NOTHING, and the only pattern that did match (the host) blocked every packaged app
  at once. Measured with *Settings* and *HP Audio Control* both reporting the host.
  Both policy-matched fields therefore carry the window title, which is the only
  identity such a window has that an operator would write down. Its instability
  across documents is the accepted cost; the alternative is an action in an app they
  excluded.

  A file named like a host is a host only at `<system folder>\<name>` (the
  `GetSystemDirectoryW` answer) whose program path names itself, and only when this
  account cannot change the file (`windows_program_identity.is_system_window_host`). That
  test reads the file alone, so a listing writes nothing and walks no folder; it decides
  how a window is named. A program saved under a host's name anywhere else is an ordinary
  app, named and matched by its own file. On a 32-bit gateway on 64-bit Windows no window
  is treated as hosted. A hosted window still matches an `allowed_apps` entry by its title
  until the package identity behind it is read, and only once the host's file passes
  `installed_program_verdict`, which also judges the system folder that holds it.
- **Re-addressing an element compares role AND name.** A toolbar that swapped Save
  for Delete leaves both as `Button` at the same index, so a role-only check accepts
  Delete and the action presses it — the model's "click Save" deletes the user's
  work. The name is already computed for the elision test, so this costs nothing.
- **A pid is not an app identity, so confinement keys on the HWND.**
  `apps_macos.point_verdict` is sound because macOS delivers input per-process
  (it looks past exactly two windows, each at most once: the Dock's full-display
  layer-20 backing window and the layer-21 window macOS 26 keeps for Notification Center
  all the time. Each is identified live by its program's executable path on the system
  volume, its layer and bounds equal to the display under the point, and only while it is
  that program's only on-screen window; the Dock's also by its title "Dock", while
  macOS translates the other's. A banner or an open Notification Center is named by the
  accessibility hit test and refuses. Every grant also requires
  `AXUIElementCopyElementAtPosition` to name the same pid and one of that app's
  layer-0 windows in the same window-list snapshot. When the call targets a window
  (`point_verdict`'s `window_id`, the snapshot's window), the walk must award the
  point to it and accessibility must name it, so a popup the app opened over it, such
  as a browser's address-bar dropdown, refuses and is named, and so does another of
  the app's windows whose resize margin reaches over it. The window-sharing indicator macOS lists as a
  layer-0 window of a captured app is never awarded a point, and `list_apps` puts it
  after the app's other windows (`sharing_indicator_ids`: 32 to 200 by 12 to 40 points,
  enclosing a window of another pid that runs AppKit's `ThemeWidgetControlViewService`
  from the system volume). That refuses the Dock strip, its
  edge band, a magnified Dock, a neighbouring window's resize margin outside its
  frame, the menu bar and hosted menu extras. It also refuses while a mouse button is
  held (`CGEventSourceButtonState` on the HID system state, which shows the operator's
  own press; whether it shows a press another `global` gesture posted has not been
  measured) and within 4 pt of a display corner. The snapshot leaves out the agent
  cursor's own window, by the number its live child reported and only while that
  child's pid owns it ([Cursor Motion](#where-the-cursor-sits-macos)). Once every point
  is granted, the window list and the button state are read again, and a point no longer
  awarded to the same window at the same bounds refuses, so a window that moved while
  the app answered the hit tests is not clicked. Measured on macOS 26.7.3: 0 unsafe
  grants over 865 points, and one physical click passed through the backing window to
  TextEdit. On macOS 26.7.3 with Notification Center's window on the screen every `global`
  click was refused as covered before it was looked past);
  Windows delivers none per-process, and one broker fronts many apps —
  `ApplicationFrameHost.exe` was observed hosting *Settings* and *HP Audio
  Control* simultaneously under a single pid. `apps_windows.hwnd_owns_point`
  therefore requires `GetAncestor(WindowFromPoint(p), GA_ROOT)` to equal the
  app's own top-level handle, and `list_apps` emits one entry per WINDOW so two
  frame-host siblings cannot share a grant. Every pointer gesture calls it — the
  `global` click and EVERY point of a drag's path — before any event is sent. Every
  point rather than the two endpoints, because a `curved` path bows away from the chord
  (see § Multi-point dragging) and a stroke between two authorized points near an edge
  can otherwise travel over the window beside it with the button held.
  `GA_ROOT` stops at an owned popup (a menu, a drop-down list), so a point inside one
  is refused too. The refusal does not then say another window is on top:
  `apps_windows.point_in_owned_popup` compares the root's `GA_ROOTOWNER` with the
  app's handle to choose the wording only, and then each window of the owner chain
  (`windows_ffi.window_is_owned_by`), as the app's window can be an owned dialog that
  `GA_ROOTOWNER` runs past. A native menu's window (class `#32768`) has
  no owner, so for it the root of its thread's `hwndMenuOwner` (`GetGUIThreadInfo`, in
  `windows_ffi.window_menu_owner`) is compared instead. A drop-down control's list (class
  `ComboLBox`) is a child of the desktop, so for it the root of its thread's `hwndActive`
  (`windows_ffi.window_thread_active`) is compared. For both, that window's owner chain is
  walked too, as a dialog of the app can have opened it. The text offers `element_index` for a left click
  only if `computer_get_state` lists the item (a native menu is listed under the desktop,
  not the app's window), and otherwise (another button, a drag) says to close or avoid it.
  `_point_refusal` asks it only when it does not name the session as the cause.

  `window_list()` raises rather than returning a short list. CPython cannot raise out
  of a ctypes callback — it prints "Exception ignored" to stderr and returns 0 — so an
  unguarded failure inside the `EnumWindows` callback dropped that window and every
  one after it while `EnumWindows` still reported success: raising in every second
  callback yielded 135 of 270 windows with nothing reaching Python. The callback
  records failures and the caller re-raises, because "no applications on screen" must
  never be the answer to a read that could not be performed.
- **The bounded walk is mandatory, not an optimization.**
  `FindAllBuildCache(Subtree)` ignores a node budget entirely: it built 2966
  nodes in **13.7s** on a real Chromium window, where `windows_ffi.walk_bounded`
  reached the shipped 1200-node budget in **630ms**. A mutating action walks
  twice, so that is ~27s against ~1.3s per click. Cached property reads are what
  make even that viable — 176 reads in 1.4ms against roughly 0.6–1.5ms *each*
  live, because every live read is a cross-process RPC. Per-node cost ranges from
  ~2ms (UWP) to ~20ms (WPF).
- **The element lookup stops at the element's position.** An element action
  re-walks the window to find the element it names (`snapshot_windows.addressed`),
  at the driver's ceiling of 5000 nodes and depth 128
  (`WindowsBackend._action_budget`), not at the node and depth budget the model's
  tree was walked at, with the model's text limit. It walks to `rec.walk_position`,
  and that position still names the same element: the walk is breadth-first, so a
  larger budget only adds nodes after every node a smaller one reached. The lookup
  counts each element as `walk_bounded` appends it, through the walk's `stop`
  callback, and ends the walk at that position. No later parent has its children
  read, and only the element found has its role and name read, and its secure flag
  live only for a write (and for a scroll's path), so a click on the first button of
  a large window no longer pays for the rest of it; a position the walk never
  reaches still walks to the ceiling and refuses as drift, as does a record with no
  position (-1). A walk that `MAX_WALK_SECS` ended before the position refuses as not
  responding instead, as a UI Automation timeout does, and keeps the snapshot: it says
  nothing about which element is there. This walk is the drift check
  (`lookup_checks_drift`), so the service makes none before it. The walk stays
  eager, and a stopped walk sets `truncated`, so no caller can read one as a whole
  tree.
- **Both walks read the control view.** No tree filter is set on the cache
  request, and Microsoft's caching guidance says caching by default covers only
  elements in the control view; `BuildUpdatedCache` and `GetCachedChildren` follow
  the cache request's filter. A switch to the control view would change nothing,
  and a raw-view fallback would widen what a sparse window shows rather than speed
  up the walk.
- **The secure flag is read LIVE and decided fail-closed.**
  `UIA_IsPasswordPropertyId` is **30019**; 30097 is `LegacyIAccessibleHelp` and
  returns a `VT_BSTR` that is empty — hence falsy — for a real password box with
  no placeholder, so it fails OPEN exactly where the floor must hold. The read
  uses `GetCurrentPropertyValueEx(ignoreDefaultValue=TRUE)`, because the plain
  form folds "the provider does not implement this" into the property's default
  of `False`: a password box in such a framework would read as safe. Only an
  explicit, supported, live `VARIANT_BOOL` False is treated as plain. The flag is
  deliberately absent from the cached walk — a field can flip plain to password on
  the application's own timer, and a cached verdict then reports `False` while the
  cache holds the cleartext.

  One narrowing, measured: the strict rule applies to text-bearing roles only.
  Explorer's tree provider implements the property for nothing, so 13 of 87 nodes
  came back inconclusive and suppressed the screenshot of an ordinary file-manager
  window. Across ten real windows every inconclusive read landed on a NON-text
  control while every text-bearing control answered definitively, so the floor
  still covers everything that could leak.
- **`BoundingRectangle` is a SAFEARRAY of `[left, top, WIDTH, HEIGHT]`**, not
  `[left, top, right, bottom]` — verified against `GetWindowRect`. It arrives as
  `VT_ARRAY | VT_R8`, so `variant_value` decodes the SAFEARRAY and `_local_frame`
  reads width/height directly; subtracting as right/bottom gave a negative
  (silently dropped) height on any child below its parent's origin and a wrong
  size on the rest, which is the "worse than no rect" failure because a model acts
  on it.
- **One DPI awareness scope must cover walk, capture, confinement and click.**
  UIA rectangles follow the *caller's* awareness rather than always being physical
  pixels (one window measured `(614,223,1424,750)` aware against
  `(491,178,1139,600)` unaware on a 125% display), and a mismatch does not fail
  closed: feeding the unaware coordinate to `WindowFromPoint` resolved a
  **different application**. `windows_ffi.dpi_awareness_scope` is thread-scoped,
  never the irreversible process-wide setter.
- **`PW_RENDERFULLCONTENT` into a 32bpp buffer is the only capture path, and the
  two halves are one mechanism.** The flag renders through DWM, whose surfaces are
  32bpp BGRA, so against a 24bpp DIB it returns 1 and writes **nothing** — the flag
  is silently disabled and every capture falls through. Measured across depth × flag
  on two windows: a WinForms window yielded 1 distinct byte value at 24bpp against
  180 at 32bpp, and a Chromium window yielded 1 distinct value for *every* other
  combination and a full frame only at 32bpp with this flag. Neither half is a
  pixel-format preference, and a code reading shows nothing wrong with either.

- **There is deliberately no `BitBlt` fallback.** A window DC is a view onto the
  **screen**, not onto the window's backing store, so `BitBlt` from it copies
  whatever occupies those pixels — including an overlapping window belonging to an
  application the caller was never authorized for. That is the same confinement
  `apps_windows.hwnd_owns_point` enforces for the pointer, broken on the
  *observation* path where the secure-field floor cannot help: that floor walks the
  TARGET's tree, so a password box owned by the window on top is not something it
  can see, let alone suppress. A blank frame is a degradation; a frame containing a
  third party is a disclosure, so the two are not interchangeable fallbacks.

- **The buffer is sized to what the window RENDERS, not to its DPI-aware rect.**
  `PrintWindow` asks the window to draw itself in *its own* coordinate space, so a
  DPI-unaware window renders at its logical size no matter what the caller's
  awareness is: one drew 620×392 into both a 620×400 buffer and a 775×500 one,
  leaving the aware-sized buffer with a black L-shaped margin and an image that no
  longer maps linearly onto the window rect the element frames are expressed in. A
  DPI-aware window fills whichever buffer it is given (1296 unaware, 1620 aware).
  `windows_ffi.window_render_scale` is the ratio — the window's DPI over the
  monitor's, **both read inside the same awareness scope**, since `GetDpiForMonitor`
  is itself virtualized and reading it unaware collapses the ratio to 1.0.

- **A capture that reports success can still be blank.** `PrintWindow` returned
  success over a uniform buffer on WindowsTerminal, whose swapchain surface is not
  in the DC being copied. The pixels are validated and a uniform frame is a failed
  capture, never relayed — a blank rectangle is worse than no image, because the
  model would reason about it as if it were the application.

  The check (`blank_frame.has_content`, shared with the X11 and macOS captures)
  compares whole **pixels**, not individual bytes, and that is
  load-bearing at 32bpp: opaque grey is `20 20 20 FF`, so ONE repeated pixel yields
  two distinct byte values and a byte-wise threshold of two passes a blank window on
  its **alpha lane alone**. Comparing pixels also dissolves the channel question —
  every channel is part of the compared value, rather than depending on a probe step
  landing on the one that differs.

  **Alpha is excluded from the comparison.** GDI leaves it undefined on the
  `PrintWindow` path (a fresh DIB section is zeroed and what DWM writes there is
  unspecified), so a verdict that reads it depends on a byte no renderer promises —
  in both directions: uniform alpha over varied colour is real content, and varying
  alpha over uniform colour is not.

  The layout's width and stride locate each pixel and exclude scanline padding.
  At 24bpp each row pads to a DWORD and those pad bytes are `0x00`
  while the pixels are uniform, so a raw distinct-byte count passed a genuinely blank
  frame on **694 of the 1245** padded widths in 300..1959, including a real 1005×733
  window. A 32bpp row is inherently aligned, so there is nothing to skip at the
  current depth; the exclusion stays because it is what makes the function correct for
  any depth rather than only this one.

- **The encoded frame is MIRRORED to the dashboard live view**, as on macOS —
  `screencast.emit_snapshot_frame` is platform-agnostic and owns all three
  suppressions (no published surface scope, a secure window, a withheld screenshot
  channel), so without the call the panel is simply blank on Windows. It relays the
  already-downscaled bytes rather than capturing again, does not block (the POST runs
  on a daemon thread), and is wrapped anyway: a decorative mirror must not be able to
  turn a successful observation into a failed tool call.

- **`max_px` and `quality` are clamped at the encode**, matching
  `capture_macos._encode_window`. The MCP schemas validate agent input, but this path
  is also reachable from config, where a zero or negative budget yields a degenerate
  image and an unbounded one yields a frame far larger than any consumer expects.

  Screenshots are locked down in BOTH layers. The directory grant is now
  **inheritable** (`platform_compat.make_owner_only_dir` routes through
  `restrict_dir_to_owner`, which emits `(OI)(CI)`), so a newly created frame does
  inherit the owner-only DACL — but inheritance governs only what is CREATED from
  that point on, and Windows grants Bypass Traverse Checking to Everyone by
  default, so a frame that already exists keeps its own DACL and stays reachable
  through the tightened parent. The directory is created through
  `platform_compat.make_owner_only_dir` (a bare `mkdir(mode=0o700)` is inert on
  Windows, where access comes from the DACL) and each frame is still tightened as
  it is written, which is what covers the already-exists case.

- **The `press_key` grammar is a platform-free seam, and both halves canonicalize.**
  `keymap.parse_spec()` returns a `KeySpec` of abstract names, which `tools._perform`
  validates in the dispatch chokepoint so an unknown key or modifier is refused
  before any driver synthesizes it. A Windows `VK_*` table is keyed on canonical
  names — `KEY_ALIASES` for keys, `MODIFIER_ALIASES` for modifiers — and both
  mappings exist because **the failure mode is a wrong keystroke that succeeds**,
  not a refusal. Two traps are pinned by tests:
  **`cmd`/`command`/`super`/`meta` canonicalize to `ctrl`, not to the logo key** —
  the mapping follows the caller's INTENT rather than the key's name. What a model
  means by `cmd+s` is Save, and on Windows that is Ctrl+S; sending Win+S opens
  Search, leaves the document unsaved, and the close that follows loses the edits.
  `win` is the one spelling that names the physical logo key and stays itself, so
  `win+d` still parses as the logo key with D; on Windows that chord is refused
  before any input (see the session-wide chords row in
  [What still refuses](#what-still-refuses)). macOS is unaffected: `parse_key` reads
  `MODIFIERS`, where all five are `FLAG_COMMAND`.
  `KEYCODES` is a macOS table, and macOS shares one `kVK_*` code between
  `delete`/`backspace` and between `help`/`insert`, so canonicalizing by keycode
  identity alone folded `delete` onto `backspace` — a Windows table built on that
  would send `VK_BACK` for `press_key("delete")` and leave `VK_DELETE` unreachable;
  and a spec's modifiers must be normalized too, or a table testing
  `"ctrl" in spec.modifiers` silently drops the modifier from `control+c` and sends
  a bare `c`. An implied shift (`$`, `A`) is folded into `modifiers`, so
  `parse_spec("A") == parse_spec("shift+a")`. The folded key of a glyph is its US
  base key, the keystroke only on a US layout, so a driver that reads the live
  layout takes the glyph from `keymap.shifted_glyph` (the native Linux and macOS
  drivers do; macOS reads every character key through `keymap.key_character`). What `win` MEANS stays a per-platform
  decision — it is canonical rather than folded onto `cmd`, since macOS's shared
  `FLAG_COMMAND` is that platform's answer and not a cross-platform fact.
- **Frames are window-local or absent, never unlabelled.** `_local_frame` returns
  `None` when the window origin is unavailable, matching `snapshot_macos`: a
  consumer cannot tell a window-local `(12, 40)` from a screen-absolute one, and the
  screenshot the model may also be reading is a crop of that window.
- **`selected` is `SelectionItem.IsSelected` (30079), not `HasKeyboardFocus`.**
  Focus is already published as `ElementRec.focused` plus the `<focused>` marker, so
  sourcing the trait from focus reported one signal twice while a genuinely selected
  but unfocused row carried no trait — making "which row is selected?" always name
  the caret's element.
- **Every COM call carries a duration bound where the system's client supports it: the
  client's own timeouts.** ctypes releases the GIL for the duration of a C call, so an
  unresponsive target parks the calling worker with no interruption path, not even a
  signal handler. `macos_ffi` caps every AX call on the application element, and every
  click-ladder action, at `AX_MESSAGING_TIMEOUT_SECS` (2.0s) for that reason (the point
  guard's system-wide hit test runs under the process default, see
  [Threading](#threading)), and where
  the system's client supports it the Windows client is `CUIAutomation8` as
  `IUIAutomation2` with its connection and transaction timeouts set, so a provider that
  stops answering gives the worker back with `UIA_E_TIMEOUT`. Where that pair does not
  answer (an earlier note recorded `E_NOINTERFACE` for it on Windows 11), the client is
  `CUIAutomation` as `IUIAutomation` with no timeouts, and a provider that never answers
  holds its worker until it does (see [A call into a window that does not answer](#a-call-into-a-window-that-does-not-answer)).
  Computer use's own pool (see [Threading](#threading)) still contains whatever no
  timeout ends: a wedged provider costs one of that pool's workers, never the loop or
  the pool the gateway's teardown runs on. A watchdog that abandons the call would be
  worse than nothing: an abandoned COM call still holds its apartment, so the thread
  never returns and the "timeout" only hides the leak.

- **The window list is ON-SCREEN, not merely `IsWindowVisible`.** That flag means "not
  explicitly hidden", so a minimized window (parked at -32000,-32000) and a
  **DWM-cloaked** one (a suspended packaged app, or a window on another virtual
  desktop) both pass it. Measured on one desktop: 4 of 12 enumerated windows were
  invisible to the operator, and the consequences were not cosmetic — the renderer and
  the tool descriptions both promise "on-screen windows", a cloaked window's published
  origin overlaps other applications' real pixels, and the capture returned a full
  bitmap of a window nobody could see. `windows_ffi.window_is_on_screen` adds
  `IsIconic` + `DWMWA_CLOAKED` + a zero-area check, the equivalent of the macOS list's
  `kCGWindowListOptionOnScreenOnly` (which excludes other Spaces the same way). It
  fails **open** on an unreadable cloak attribute, since `DwmGetWindowAttribute` is
  absent without DWM composition and treating "cannot ask" as "not on screen" would
  report an empty desktop.

- **A secure node is never elided**, even when its role is otherwise droppable.
  `secure` flips `has_secure`, which suppresses the screenshot; eliding the node too
  left a window with no tree AND no pixels, explained as "this window contains a secure
  (password) field". That is reachable with no password at all — `Custom` is both an
  elidable role and one where an inconclusive secure read fails closed, so a
  bridge-less Java/Qt app or a game canvas produces exactly it (reproduced:
  `elements=0`, `has_secure=True`). The floor is unchanged; the node stays visible so
  the suppression has a stated cause. **Both walks must pass `secure=`** — the
  numbering `build_snapshot` publishes and the one `addressed` re-derives have to
  match, or an index resolves to a different control.

- **`ElementRec.actions` publishes the DRIVER's vocabulary**, sourced from the cached
  `Is<Pattern>PatternAvailable` properties. The shipped computer-use skill tells the
  model to read this list before choosing a call, so leaving it empty made that
  channel dead on Windows while it worked on macOS — the model had to attempt a verb
  to learn whether the element supports it, and a refusal is indistinguishable from
  having addressed the wrong element. Cached rather than probed: `GetCurrentPattern`
  is a cross-process round trip PER element, exactly the cost the cached walk exists
  to avoid, while these ride along in the walk that already happened. The names are
  `perform_action`'s own (`press`, `toggle`, …), never UIA's pattern names, and
  `WINDOWS_SUPPORTED_ACTIONS` (`types_tools.py`) is the single tuple both ends read: a
  name published but not served is a refusal the model was invited to trigger.
  Verified against `GetCurrentPattern` on real controls: a `Button` reported Invoke, a
  `CheckBox` Invoke + Toggle, a `ListItem` Invoke + SelectionItem. An element whose
  cached `ExpandCollapseState` is `LeafNode` (a tree item with no children) lists
  neither `expand` nor `collapse` although it has the pattern, because
  `perform_action` refuses both on it.
- **`expanded` is `ExpandCollapseState` (30070)**, the counterpart of the macOS
  walk's `AXDisclosing` read: without it a model cannot tell an open tree node from a
  closed one and spends a turn expanding what is already open. Read TRI-STATE — only
  an explicit `Expanded` publishes the trait, because `PartiallyExpanded` is not open
  and `LeafNode` means the control cannot expand at all, so either would misdescribe
  what a collapse would do. Verified on a real `TreeView`: two nodes read `Collapsed`
  and `Expanded` while every non-expandable element in the same window (buttons, the
  title bar, an `Edit`) answered the not-supported sentinel.
- **A check box or toggle switch shows its state as its value**, `1` on and `0` off,
  from `Toggle.ToggleState` (30086) in the walk's cache request
  (`snapshot_windows._toggle_value`). The macOS walk shows `AXValue` on a check box
  the same way. Without it a model had to toggle a control and read it back to learn
  its state, and a second toggle undid the first. Read TRI-STATE: an `Indeterminate`
  tri-state check box and the not-supported sentinel show no value, a value the
  provider gives is kept, and a secure row's state is never read. The value is not in
  the drift fingerprint, so a row that flipped after a toggle is the same control.
  Pinned by `TestToggleState` in `test_computer_use_snapshot_windows.py`.

**Input works, and its shape is dictated by one platform fact: Windows has no
per-process input delivery at all.** `SendInput` carries no hwnd and no pid, so
unlike `CGEventPostToPid` there is no way to give one application a mouse event
without moving the operator's cursor, or a keystroke without taking their focus.
Every asymmetry below follows from that:

- **Element-addressed actions are the safe form, and the only one `auto` resolves
  to.** A UIA pattern method needs neither the pointer nor focus (the provider
  performs it inside the target), so a press, toggle, select, expand or `SetValue`
  moves no pointer, sends no keystroke and writes no focus. The app can still act on
  its own: on a Windows host an `Invoke` on a background Edge window brought it to the
  front with keyboard focus, the pointer unmoved. The Windows sources of trycua/cua
  record XAML, WinUI and UWP hosts doing it during `Invoke`, `Toggle`, `Select`
  and `Expand`, Chromium hosts during `Invoke`, and WPF, XAML and Chromium hosts during
  `SetValue`; a classic Win32 app (Notepad) was not seen doing it. `SetValue` still
  sends no keystroke, which is why it is the preferred text route. The result reports
  that take ([When the target comes to the front](#when-the-target-comes-to-the-front)).
  The ladder is by SPECIFICITY:
  `Invoke`, then `Toggle` / `Select`, then `LegacyIAccessiblePattern.DoDefaultAction`
  last, because that one performs whatever the provider nominated. **A rung is
  tried only when the previous pattern is ABSENT, never when it was present and
  FAILED** — falling onward from a failure performs a different gesture than the
  one requested, and on a checkbox that is a state flip nobody asked for.

  **A control that reads disabled right now is refused before the call**
  (`disabled_windows.py`), as on macOS, and the provider's own "disabled" answer after a
  call is named as an answer, never as nothing sent. UI Automation answers
  `UIA_E_ELEMENTNOTENABLED` (0x80040200) to an action on a control that is disabled,
  and a Windows host measured it as the answer of `Invoke` on a WinForms `Button` and on
  a Win32 button disabled with `EnableWindow(FALSE)`, `Toggle` on a disabled Settings
  switch, and `ExpandCollapse.Expand` and `Collapse` on disabled WPF expanders and a
  combo box. That answer does not say nothing happened: a disabled WinForms
  `RadioButton` answered `SelectionItem.Select` with it after it had checked itself, and
  the refused WinForms calls left the disabled control with keyboard focus. So
  `_element_action` reads the live `IsEnabled` (`disabled_windows.before`, with
  `prop_value_ex`, never the walk's cached value) on the element right before every call
  that changes the control's state: the press ladder (named `a press`, since no rung is
  chosen yet; a point press of a list or tree item names `SelectionItem.Select`), the
  `perform_action` methods (`Toggle`, `SelectionItem.Select`, `ExpandCollapse.Expand`,
  `ExpandCollapse.Collapse`) and `Value.SetValue`, after the lookup and before any
  `confirm`, so a point press's hit test stays the last read before its pattern. A scroll reads it on the scroller the first page goes to
  (`scroll_windows`), naming `Scroll` and the scroller as the scroll's own result does
  (`element 2 (List, the nearest container of element 4 that scrolls vertically)`), so
  a container that reads disabled is the control named. An explicit False
  refuses with `disabled_target.ERR_TARGET_DISABLED`, the macOS words, which say nothing
  was sent, and no pattern is called. The read fails open as macOS's does: only a live,
  supported `VT_BOOL` False refuses, and a read that fails or raises, the not-supported
  sentinel or another type sends the call. A read that times out is the exception: the
  window is not answering, so the call is refused as not responding (see
  [A call into a window that does not answer](#a-call-into-a-window-that-does-not-answer)).
  The read is live, so a control that turned enabled after the walk is sent the call. It costs one cross-process property read per
  call.

  0x80040200 from the call itself (the read failed, or answered enabled for a control
  the provider then calls disabled) has one reader, `disabled_windows.refusal`, reached
  by every pattern call the driver sends before its own failure text: each press-ladder
  rung (the text names the rung, and the ladder stops there as at any failed rung), the
  `perform_action` methods, `Value.SetValue` and the first `ScrollPattern.Scroll` page.
  Its text is `disabled_windows.ERR_ANSWERED_DISABLED`: the
  call was sent, the control answered that it is disabled, some apps act on such a call
  anyway or move keyboard focus to the control, so read `computer_get_state` again
  before trying again. An `auto`
  + x/y click also reads the enabled state of the control on top from the hit test and
  refuses a disabled one ("a click") before any call (see the point bullet below).
  `SetFocus`, the keyboard verbs' focus step, is neither read nor mapped: it is no
  pattern call, and no host has measured its answer on a disabled control. Without the
  read, a scroll on a disabled WPF `ListBox` was sent and answered 0x80040200 with the
  list unmoved (0% before and after); with it, the same scroll is refused before the
  call.

  **The winning rung is NAMED in the result** (`pressed element 3 via Toggle`), as
  macOS names the AX action that succeeded. "pressed element 3" alone hides what the
  call did — a press that landed on `Toggle` flipped a checkbox — and naming it also
  tells the model which pattern this element answers, so the next turn does not
  re-derive it. Measured usefulness: a WinForms `CheckBox` answers `Invoke`, not
  `Toggle`, which nothing in the tree advertises.

  **`capslock` is refused as a modifier here**, though it stays in the platform-free
  vocabulary because macOS serves it. macOS models it as `FLAG_ALPHA_SHIFT`, a
  per-event flag that changes no machine state; `VK_CAPITAL` down/up **toggles a
  machine-wide lock** whose flip OUTLIVES the call, so `capslock+a` would capitalize
  everything the operator types next — and unlike every other modifier, releasing the
  key does not undo it. The refusal names `shift+<key>` as the alternative.

  Every rung is a LEFT-button activation, so **a non-left button on the element path
  refuses** (`_REFUSE_ELEMENT_BUTTON`, at any `click_count`), naming `global`. A single
  right click, the one click whose purpose is to open a context menu, also names the
  command the menu would carry if `computer_get_state` already lists it
  (`_ELEMENT_BUTTON_MENU`); a middle click or a repeated right click is not a request
  for a menu, so its text names only `global`. The ladder could only activate the control, which is a different action
  than "open the context menu". This is the same rule as macOS's right-button ladder
  (`AXShowMenu` only, never falling back to a press).

  Windows does offer an element route to the menu,
  `IUIAutomationElement3::ShowContextMenu` (Windows 8.1 and later), and it leaves the
  pointer alone. It is not used, because of what a Windows host measured on it: on each
  framework where it opened a menu (`Win32` in regedit's list, `DirectUI` in File
  Explorer's file list, `Chrome` on an Edge page link), a key-up with the unassigned
  virtual key 0xB9 and no key-down before it reached a key-receipt window in front, on
  the raw call (5 of 5 raw calls on `Chrome`) as well as through the driver (1 of 22 on
  `Chrome`). Its origin was not isolated, and nothing in this package sends it. A key
  that reaches the user's focused window is input the agent did not ask for. `DirectUI`
  also took 1.365 s and 1.46 s to return, and `WinForm` and `WPF` opened no menu whose
  entries the next `computer_get_state` listed. Narrowing the route to a target that
  already holds the foreground was not taken: no row measured it, the user can move the
  foreground during the call, an element action is meant to work on a background
  window, and the call may open the menu of the element's UI Automation parent
  instead, which no row bounded. A route measured to send no key is a new decision.

  The button IS honoured on the coordinate path, where a real click with it is what
  `global` already means.
- **The pointer path is opt-in by name, and `auto` at a point presses a control
  instead.** The only coordinate route here moves the real cursor, and `auto` must
  never resolve onto a pointer-moving method. So the chokepoint resolves a coordinate
  `auto` click with the left button and a click count of 1 or 2 to the indexed control
  on top at the point, in `tools._run` before the drift check (`point_click.py`,
  platform-free; the Windows roles, rung and wording are `point_click_windows.py`, the
  hit test `point_hit_windows.py`). The seams are `ComputerUseBackend.point_click_roles`,
  which only this driver sets, and `ComputerUseBackend.point_target`, whose default
  refuses every point, so a backend that names roles without answering fails closed.
  The role set is empty on macOS, Linux and the fake, so each
  keeps its own `auto` handling and their results are unchanged.

  * **Only the cached, unexpired snapshot** (`service.cached`) is matched, so the point
    names a control the model was shown. No state, or an expired one, refuses with the
    ordinary "call computer_get_state" text; a fresh walk here would let the model press
    a control it never saw.
  * **The window must not have moved.** Element frames are window-local, so the point is
    offset by the window origin. `WindowsBackend.window_bounds` reads `GetWindowRect`
    live in the DPI scope the walk read `Snapshot.window_bounds` in; when the two differ
    (`point_click.ERR_POINT_WINDOW_MOVED`) or either is missing
    (`ERR_POINT_BOUNDS_UNKNOWN`), the click refuses.
  * **The control is the one UI Automation's hit test finds ON TOP at the point**, never
    one chosen from the snapshot's rectangles: a walk carries no z-order, so an area rule
    would press a control hidden under a navigation flyout, which on a Settings window is
    a link that raises an elevation prompt. `WindowsBackend.point_target` runs
    `hwnd_owns_point` in the DPI scope first (another window on top refuses with
    `_ERR_POINT_NOT_OWNED`, or the session's cause, see `_point_refusal` above), then `point_hit_windows.hit`: `ElementFromPointBuildCache`
    at the floor pixel with one
    element-scope cache request (`HIT_PROPERTIES`), then a climb up the control view
    (`get_ControlViewWalker`, `GetParentElementBuildCache`), the view the walk numbers,
    to the NEAREST control whose role is in `POINT_CLICK_ROLES` (Button, CheckBox,
    RadioButton, MenuItem, ListItem, TreeItem, TabItem, Hyperlink, SplitButton: the
    coordinate-independent control types, where any point in the rect means the same
    action). The element at the point is often not one (Explorer's name cell is an
    `Edit` inside the row's `ListItem`, a label sits inside its button), so the climb
    passes over it, and an element whose cached `IsControlElement` is False is passed
    over too, because the control-view walk cannot have indexed it. Only an explicit
    False passes, since the property's default is True.
  * **The stop set refuses.** At a `Slider`, `ScrollBar`, `Thumb`, `Spinner` or
    `Document` (`point_hit_windows.STOP_ROLES`) the point itself is the input (a value, a
    scroll position, a place in a page), so the climb refuses there
    (`ERR_POINT_POSITIONAL`) rather than pressing the row or the pane around it. `Edit`
    is not in the set, for the name cell above. Reaching the root refuses as no control
    there (`ERR_NO_CONTROL_AT_POINT`). The climb is bounded by `MAX_TREE_DEPTH_LIMIT`
    levels and the walk's `MAX_WALK_SECS` deadline on the monotonic clock. Each UIA call
    in it is bounded by the client's timeouts where the system's client supports them,
    as every UIA call this driver makes is, and the hit test runs inside the checks a
    walk runs first (`_answering`): a hit
    test, parent read or `CompareElements` that times out refuses as not responding
    (see [A call into a window that does not answer](#a-call-into-a-window-that-does-not-answer)).
    Any other native failure (the walker, the hit test, a parent read) refuses with
    `ERR_POINT_HIT_FAILED`, naming the HRESULT.
    On a WinForms window every hit test also raises a first-chance exception, 0x8001010D
    (`RPC_E_CANTCALLOUT_ININPUTSYNCCALL`), that Windows handles inside the call, which
    still answers; it is why the gateway's faulthandler dumps the current thread only on
    Windows ([slack-gateway: Fatal-error dump](slack-gateway.md#event-loop-stall-watchdog--blocking-work-executors)).
  * **The snapshot confirms the hit by role, title and live frame.** `hit` converts the
    name and the rectangle exactly as `snapshot_windows.build_snapshot` does (`_text`,
    `_local_frame` against `Snapshot.window_bounds`), so
    `point_click.matches` compares them field by field. The live frame must hold the
    window-local point first: a climb can end at a control whose rect does not hold it
    (a tab item around the content panel the point is on), and that refuses as no
    control there (`ERR_NO_CONTROL_AT_POINT`), as does a hit with no usable frame.
    Exactly one record must then match. None refuses as not indexed
    (`ERR_POINT_NOT_INDEXED`: the control appeared, moved or changed since the walk), or,
    when the walk was cut off by `max_tree_nodes` or `max_tree_depth`, as truncated
    (`ERR_POINT_TRUNCATED`, naming the control and both budgets, then `global`). Several
    refuse as ambiguous (`ERR_POINT_AMBIGUOUS`, naming their indices), because a
    look-alike in the same place cannot be told apart from the record. The live frame is
    what the drift check lacks, so a control that moved since the walk refuses instead
    of matching. A disabled hit refuses with the disabled text (`disabled_target`, "a
    click"), and the control around it is never pressed in its place, because a disabled
    button in a list row would otherwise select or open the row. A secure record is
    never pressed from a point: it has no frame here, so it never matches, and a match
    refuses as no control there. Every refusal names `element_index` and `global` as the
    routes.
  * **The request becomes an element click**: `method` `accessibility`, `point` None and
    `ClickRequest.resolved_from` the point, so `moves_pointer` stays False and no pointer
    audit or overlay runs. The verified element path then runs as for an
    `element_index`: the drift check on the matched element against a fresh walk, then
    the driver.
  * **The driver re-checks the point before it acts.** Another window may have come on
    top since the walk, so `_press_point` runs `hwnd_owns_point` on `resolved_from` in
    the DPI scope first, and a point the window does not own refuses with
    `_point_refusal`'s text and no pattern call. Then, on the live element
    `snapshot_windows.addressed` resolved for the record, `point_hit_windows.confirm`
    runs the hit test again and asks `CompareElements` whether the control on top is
    that element: UIA itself decides identity, at the moment it matters. A different
    control refuses with its own text (`point_hit_windows.ERR_POINT_NOW_ANOTHER`), which
    names the control now on top by its role and the
    record the point matched, gives both causes (the window changed, or the app's hit
    test first answered another control) and names clicking the same point again as the
    first recovery; no retry here turns a mismatch into a press, because a hit test that
    answered link, then button, then link would otherwise press the hidden link. A
    failed comparison refuses
    (`ERR_POINT_HIT_FAILED`), and no pattern runs on either (`_element_action`'s
    `confirm`). Then a single click on a ListItem or TreeItem runs
    `SelectionItem.Select` only, never `Invoke`: an item's Invoke is commonly its open
    action, so the ladder would turn a single click into an open, and an item without
    the pattern refuses (`point_click_windows.ERR_NO_SELECT`). A double click, and any
    click on another role, runs the ladder above. The result names the index, the
    control, the rung and the point (`pressed element 12 (Button 'Save') via Invoke, the
    control under (310, 204)`).
  * **What a point click costs.** Each click runs two hit tests and climbs (one to
    resolve the point, one at the press) and a `CompareElements`, and the live enabled
    read before the pattern call adds one property read. Measured on a Windows host as
    the wall time of one coordinate `auto` click, median of 5: the hit test in place of
    an area rule (the smallest snapshot rectangle holding the point, no live read) took
    Calculator's `1` button from 0.517 s to 0.543 s and a Settings navigation button
    from 0.366 s to 0.383 s; adding the enabled read then measured
    0.574 s against 0.612 s on Calculator and 0.388 s against 0.369 s on Settings. Each
    difference is smaller than the spread of the five clicks in either run of its pair
    (one Calculator run spanned 0.493 s to 0.666 s).

  A non-left button or a click count of 3 under `auto` keeps the coordinate refusal
  (`_REFUSE_AUTO_POINT`): no pattern call at a point reproduces either, and
  `post_mouse_click` is reachable only from `global`.
  `app_post` and `sky_click` refuse BY NAME rather than downgrading onto the cursor
  route. Limits: the hit test answers what the provider
  reports at the point, which is not always what is drawn there, so a provider whose
  hit test is wrong (a custom-drawn surface that answers its own pane for every point)
  refuses as no control there rather than being second-guessed from the walk. In a
  Chromium page the first hit test at a point covered by an overlay button answers the
  link beneath it: a raw `ElementFromPoint` on a fresh Edge window did. The first
  point click there is refused at the press: on 10 of 10 fresh Edge windows with no
  raw hit test before it, it got `ERR_POINT_NOW_ANOTHER`, which only `confirm`
  produces, naming the overlay button and the link's record (the first hit's rect is
  the link's record frame at the window's origin, so it matched the link, and the
  second hit answered the button). None of those 10, nor 13 earlier first clicks
  there, pressed the hidden link, and the same click again pressed the button in 3 of
  3. So a point click in a browser page is as right as the provider's answer, the
  check at the press refuses when two answers differ, and the result names the
  control it pressed; a control under the point that the
  walk did not reach refuses as truncated rather than being guessed; and the match
  needs the control's live frame to equal the walk's, so a control that animates or
  reflows between the walk and the click refuses until the next `computer_get_state`.
  The check at the press and the pattern call are two calls, so a window that changes
  between them is not caught. `hwnd_owns_point` covers another top-level window, and
  the hit test what the provider reports inside this one.
- **A drag must name `global` explicitly.** `DragRequest.method` defaults to
  `app_post`, the macOS app-scoped route — and `moves_pointer` is `False` for it, so
  the SEL audit and the cursor-motion overlay both skip a call carrying that default.
  Windows has only the real-cursor route, so accepting the default would warp the
  operator's pointer on a gesture nothing recorded as pointer-moving. Refusing keeps
  `moves_pointer` a true statement about what actually happens, which is what every
  gate upstream reads.
- **A short `SendInput` count is input Windows refused, and each text says only what
  went out.** `SendInput` inserts a prefix of its batch, returns how many records it
  inserted, and returns **normally**, so nothing raises and a discarded count is
  invisible. A low-level hook that swallows an injected event still lets `SendInput`
  count it, so a short count means Windows itself refused the rest (UIPI, or a session
  taking no input, measured as `(0, 5)` while locked or disconnected), and no text names
  a hook. `_send` returns `(accepted, error)`: it clears the thread's last error before
  the call and keeps the error only when the count is short. Three cases, and the rule
  across them: "may still be held" is said only of a control whose press went out and
  whose release did not, and "may have landed" only when the gesture's action record
  (a button-down, the chord's key-down) went out.

  * **Nothing went out.** The first batch inserted none, so the pointer did not move
    and nothing is held. No release follows: an up for a press that never went out
    would release the operator's own physical hold of that button. The click, the drag
    and the chord raise `ComputerUseUnsupported` (never `PartialPointerGesture`) with
    `windows_ffi._ERR_NOTHING_SENT` ("nothing was sent: Windows accepted none of the
    click's input (SendInput inserted 0 of 3 records, error 5), so the pointer did not
    move and no key or button is held."), followed by the cause, read once Windows has
    refused: `windows_desktop.refused_input_reason()` gives `INPUT_DESKTOP_REASON` when
    `input_desktop_reachable()` reads False and the UIPI clause otherwise. Typing whose
    batch inserted none of its records raises `ComputerUseUnsupported` from
    `windows_ffi.send_text`, decided on the record count as for the others, with
    `_ERR_TEXT_NONE`: nothing was typed and no key is held, with the same cause.
  * **Part went out.** Only what went down is released. The chord releases the inserted
    prefix of its key-downs, in reverse, and says the key itself was not pressed. The
    click releases only when the last record in is a press (an even count, the move
    being record 0); its text says the button was pressed and released "so the click
    may have landed", or, with only the move in, that nothing was clicked. The drag
    stops at the first short batch: a press batch cut after its move pressed nothing,
    and a move refused mid-travel releases at the last point the pointer reached ("so
    the left mouse button was released at (x, y), the last point the pointer reached,
    and the drop may have landed there"). Every path point already passed
    `hwnd_owns_point`, so that release adds no motion the travel did not make. These
    raise `PartialPointerGesture`, whose `pointer_moved` (the move record went out) lets
    the refusal still say the real pointer moved. `type_text`'s partial count keeps
    "may hold a partial value", even when the records that went out hold no whole
    character: a key-down that went out alone may still type its character, and so may
    the first half of a surrogate pair.
  * **A press went out and its release did not.** The release batch is verified, via
    `_send_release`. Submitting a release in a `finally` covers an *exception* and not
    a *truncation*, so a rejected modifier key-up left Ctrl held while the call
    reported success, which alters every keystroke the operator types next. It
    resubmits the unaccepted tail (`SendInput` accepts a prefix, so the tail is exactly
    `records[accepted:]`), and raises after a bounded `_RELEASE_ATTEMPTS` rather than
    looping forever against input Windows keeps refusing. Every release site (the
    chord, the click, the drag) routes through it.

    Each site passes the control every record releases and the gesture it ends, and the
    refusal (`windows_ffi._ERR_RELEASE_REJECTED`) names only the controls still
    unreleased, with the last attempt's error. It says the gesture may have landed only
    when the action record went out, and otherwise that the gesture itself was not
    sent (a chord whose key never went down). `SendInput` reaches the whole desktop,
    as a macOS `global` gesture's tap does, so it reads as macOS's
    `_ERR_GLOBAL_RELEASE_NOT_POSTED` ("the left mouse button may still be held: its
    release could not be posted (Windows rejected it 3 times, error 5). The click may
    have landed. Press and release it to clear it."), so one refusal row and one step
    for the user cover both platforms. A chord names the key and each modifier still
    held ("the key 'a' and the ctrl key ... their release"); a drag names the button
    and never its aiming move.

    The drag passes **`atomic=True`**, and must. Its release batch is
    `[move(point), button_up]`, aimed at the last point the pointer reached, whose
    records are not independent: the move is what AIMS the up. A tail-only retry after
    a partial acceptance resends the bare `button_up`, which carries no coordinate and
    so releases wherever the cursor has got to; the drop lands outside the window
    `hwnd_owns_point` authorized, which is the exact defect the aimed release exists to
    prevent. `atomic` resends the whole batch instead; re-sending the move is
    idempotent, because a cursor position is state rather than an edge.

  A raise from `_send` itself leaves the count unknown, so the click, the chord and the
  drag's press release as if everything went down, then re-raise. In the drag, once the
  press went out, the release runs in `finally`, so a failed release raises from there
  and supersedes a travel refusal. That precedence is deliberate: a held button is
  worse than a failed drag and is the condition the operator has to act on. The
  held-button message reaches the model as a `PartialPointerGesture` in both gestures,
  so it still says the pointer moved.
- **Every pointer gesture is confined before it is sent**, and a drag confines BOTH
  endpoints — the release is where a drop lands. A partly-confined drag sends
  nothing at all: a press that already happened is a stuck button, and any later
  motion becomes an unintended drag.
- **The keyboard verbs take focus and report it** (`took_focus`, which the service
  turns into its focus note), and a focus failure REFUSES rather
  than typing anyway. The policy check cleared the element the model ADDRESSED, so
  keystrokes delivered to a focus that did not move can reach the password field
  that check just refused. The refusal for an `S_OK` `SetFocus` the element does not
  hold reports `took_focus=None`, so it also says the operator's focus may have moved.
- **`perform_action` takes a CLOSED vocabulary** (`press`, `toggle`, `select`,
  `expand`, `collapse`), each mapped to one specific pattern method. Forwarding the
  caller's string to `LegacyIAccessiblePattern` would be an un-gated write path:
  that interface also exposes `SetValue` and sits on nearly every node of a real
  Win32 tree. **Its `SetValue` slot is deliberately not bound anywhere in the
  package**, which is the durable half of the control — the vocabulary can be
  widened by a later edit, an unbound vtable slot cannot be reached at all. Only
  `press` runs the ladder, so only its missing pattern names every rung
  (`_ERR_NO_PATTERN`); the other four call one pattern each and, when the element
  lacks it, refuse naming the action and that pattern (`Toggle`, `SelectionItem`,
  `ExpandCollapse`) with nothing sent (`_ERR_NO_ACTION_PATTERN`). `_element_action`
  takes *absent* with no default, so a new caller has to say which it is.
- **A scroll goes through the nearest scroller** (`scroll_windows.py`). The element a
  model addresses is often not the one that scrolls: a file is a `ListItem` inside the
  `List` that scrolls, and a line of Settings text sits inside a scroll viewer. So the
  scroller is the addressed element when its cached `IsScrollPatternAvailable` (30034)
  is True and its `ScrollPercent` on the requested axis is not
  `UIA_ScrollPatternNoScroll`, otherwise the nearest container on its path that
  scrolls on that axis. The choice is per axis: a scroll down passes a nearer
  container that scrolls only sideways.

  * **The path comes from the lookup's own walk.** `walk_bounded` records each
    element's parent position (`WalkResult.parents`) as it reads children, and
    `snapshot_windows.addressed_chain` follows it from the addressed element up to the
    window. The position and the role and name check are `addressed`'s. Each
    container the snapshot would list takes the next index in `rec.containers`, so it
    carries the index the model was shown, and a wrapper the snapshot elides takes
    none (it has no name either, so its role names it). When the listed containers
    are not as many as the model's walk listed, the window changed above the element
    and the path is empty, refused as an element that is gone. Each container's role
    and name are cached reads, and its secure flag is read live.
  * **Only a cached True makes a candidate**, so a container that cannot scroll costs
    no live call. A candidate's position read (`windows_ffi.scroll_percent`) is both
    the axis check and the reading before the scroll. A read that fails refuses, a
    failed pattern fetch included, and no container further out is scrolled in its
    place, as the press ladder never falls onward from a failed rung. A secure scroller
    refuses rather than being passed over, for the chokepoint's reason for refusing a
    scroll on a secure field (scrolling it can show what it masks), judged on the
    verdict the lookup read live. A candidate that caches True but answers live that it
    has no pattern is passed over, since nothing was attempted on it.
  * **What moved is read back.** One `LargeIncrement` or `LargeDecrement`
    (`ScrollAmount` 3 or 0) per whole unit of `pages` (at least one) goes through
    `scroll_element` until the first that does not answer `S_OK`, and the position is
    read again. That is a page in the provider's own terms, what Page Down or a click
    in the scroll bar's track moves, so how far a page goes is the provider's choice,
    and the result reports the `ScrollPercent` before and after for the model to read
    the distance from. It names what scrolled (`element N`, or
    `an unnamed Pane with no index`, with the container's relation to the addressed
    element), the pages sent and the position before and after:
    `scrolled element 4 down 2 page(s): vertical position 0% -> 50%`. A `pages` that
    is not a whole number also names what was asked for
    (`3 page(s) for pages=3.7`). A position that did not move is named with the end it
    is at (`sent 1 page(s) down to element 2, which is at the bottom (vertical position
    100%)`) or as the same before and after (`sent 2 page(s) up to element 0 (vertical
    position 40% before and after)`), and the read is the scroll's Effect fact (see
    "The Windows `scroll` readback"). A scroller whose live `IsEnabled` is
    False is sent no page and refuses in the shared disabled words, naming the
    scroller as the result does, so a disabled container is named and not the enabled
    element inside it. A failed first page refuses, with `ERR_ANSWERED_DISABLED` (the
    page was sent, the scroller named the same way) when the scroller answers
    `UIA_E_ELEMENTNOTENABLED`; a later one keeps the pages that landed
    and says the rest were not sent. When
    nothing on the path scrolls on that axis, `_ERR_NO_SCROLL` says so and names the
    element and keyboard routes. No pointer moves, no keystroke is sent and no focus
    is written, and the scroll-item pattern's bring-into-view call is not bound: it
    moves the view to an element rather than by pages, a different gesture than the
    one asked for.
  * **The extra cached property is paid by every cached walk.** It sits in
    `CACHED_WALK_PROPERTIES`, so `computer_get_state`, the drift refresh before each
    action and each lookup fetch it per node. Measured on a Windows host with
    `computer_get_state`, median of 5 after a warm-up, base against head: a long Edge
    page (1,186 element lines, the result truncated there) went from 0.507 s to
    0.512 s, and Explorer at `System32` (about 145 element lines) from 0.198 s to
    0.196 s. Both differences are inside the spread between runs (the five base runs
    on Edge spanned 0.498 s to 0.510 s). An earlier, coarser bound: five ids that
    nothing read measured 399ms against 298ms on a real WPF window, about 20ms each.
- **The secure-field floor is re-read LIVE at the driver**, not inherited from the
  snapshot the model was shown: a field can flip plain to password on the
  application's own timer in between, and the driver is reachable without the
  dispatch chokepoint (`kirocrew computer call`). `tools._SECURE_TARGET_TOOLS` also
  widens the chokepoint's own check to `perform_action` and `scroll`, so the floor
  holds for every backend rather than only this one.

**Pattern vtable slots were measured, not transcribed — and a plausible value is
not enough.** Each interface's layout was fixed by probing a read-only getter in a
subprocess (a wrong slot is an access violation, so a crash is data) and requiring
TWO independent signals: a value whose SHAPE could only come from the method named,
and a neighbouring slot that answers `E_INVALIDARG`/`E_FAIL`.

That rigour is not ceremony. **A wrong action slot does not necessarily fault** — it
can land on a neighbour that returns `S_OK` while doing something else, which no
return-code check catches. Two interfaces here did exactly that:

- `ScrollPattern.Scroll` at slot 4 is `SetScrollPercent`. It answered `S_OK` for
  every call while the panel never moved, so the driver reported "scrolled 2
  page(s)" over an unchanged window and a model would scroll forever. Found only by
  reading the panel's own scroll percentage back and seeing it pinned; the correct
  slot is 3, anchored by slot 8 returning `20.13` (a ViewSize FRACTION, so not a
  percent) and slot 10 returning `1` for `VerticallyScrollable` (a `VARIANT_BOOL`,
  so not a double).
- `LegacyIAccessiblePattern.DoDefaultAction` at slot 3 is `Select`, which needs a
  `SELFLAG` argument the call never passes, so it answers `E_INVALIDARG` and presses
  nothing. The correct slot is 4: the interface's order is `Select` (3),
  `DoDefaultAction` (4), `SetValue` (5), then the getters from `get_CurrentChildId`
  (6). `get_CurrentRole` (slot 10, `ROLE_SYSTEM_PUSHBUTTON` on a real Button) and
  `get_CurrentDefaultAction` (slot 15, `'Press'`) sit after the action slots, so they
  anchor the getters only. Measured on a real push button: slot 3 returned
  `0x80070057` with no click, slot 4 returned `S_OK` and raised `BN_CLICKED`.

`test_computer_use_windows_input.py` pins both as numbers, and checks every bound
`LegacyIAccessible` slot against the declared member order.

**Enum values and ids come from the type library, not from memory.** A wrong value
answers `S_OK` just as a wrong slot can. `ScrollAmount_LargeIncrement` is 3, and 4 is
`SmallIncrement`, the arrow-key step, so a page down or right sent as 4 moved about a
line while a page up or left moved a page. Measured with `pages` 1: sent as 4, one page
down moved an Explorer list from 9.199% to 9.212% and Notepad from 7.792% to 8.052%,
where one page up moved them 3.955 and 3.896 points; sent as 3, the same page down
moved them from 9.199% to 13.799% and from 7.792% to 11.688%.
`test_computer_use_windows_sdk_values.py` pins every `ScrollAmount`,
`ExpandCollapseState`, `TreeScope` and `AutomationElementMode` value, pattern id and
control type the driver defines to the values `UIAutomationCore.dll`'s own type
library declares on a Windows host (`test_computer_use_snapshot_windows.py` pins the
property ids the same way), and the Win32, GDI and GDI+ constants to Microsoft's
documented values.

A minimized window is refused up front with its own reason. It is still `IsWindow`
and still `IsWindowVisible` (that flag means "not explicitly hidden"), and its rect
is parked off-screen at `-32000, -32000`, so the capture SUCCEEDS over a uniform
buffer and the blank-frame gate would reject it as a blank frame rather than for the
real cause. The tree is still returned — the UIA tree of a minimized window reads
perfectly well — and the result carries `MINIMIZED_WINDOW_NOTE` so the model is told
why there is no image.

A layered window is never captured. `PrintWindow` asks a window to paint itself, and
asked of a window with the `WS_EX_LAYERED` extended style (an overlay, a floating
widget, a see-through or fading window) that request can end the process that owns
it. So `capture_snapshot_image` reads the style first (`windows_ffi.window_is_layered`,
`GetWindowLongW(GWL_EXSTYLE)`) and refuses with `OMITTED_LAYERED`, whose
`LAYERED_WINDOW_NOTE` says the tree is complete. There is no other capture route to
fall back to: `BitBlt` reads the screen, which is the disclosure described above. The
probe fails closed, unlike the minimized one: `GetWindowLongW` answers 0 for a failed
read as well as for no style, `GetLastError` tells them apart, and an unreadable style
refuses with `CAPTURE_FAILED_NOTE`, because a wrong "not layered" costs the user their
app while a wrong "minimized" costs only a wasted capture. The UIA walk of a layered
window is unchanged.

The gateway reads the Settings permission rows from a short-lived child,
`python -m kiro_crew.computer_use.permission_probe`, deliberately NOT an
in-gateway ctypes call, so a native fault cannot take the gateway (and with it
cron, Slack and the dashboard WS) down. `kirocrew computer doctor --json` reports
the same `probe_permissions()` answer, but is too slow to start for that budget.

### A Windows capture never waits on a hung window

`PrintWindow` waits for the target to paint, and a window whose thread has stopped
answering holds it for as long as it stays stuck. Nothing in the OS bounds that call.
Unbounded, such a capture would hold the whole observation, and with it a dispatch
worker, so a model that asked for a screenshot of a hung app would get no tree either.

`capture_bound.run_bounded` runs the whole GDI sequence (window DC, `PrintWindow`,
pixel check, GDI+ wrap, DC release, on one thread, because a window DC must be released
by the thread that took it) on a worker of its own pool and waits at most
`CAPTURE_DEADLINE_SECS` (5 s). That worker enters `dpi_awareness_scope` itself, since
the awareness is per thread and the capture must measure in the walk's space. The JPEG
encode stays on the dispatch thread. Past the deadline the tree is returned with
`CAPTURE_FAILED_NOTE` and the late capture is left to finish:

* **Its result is never used.** When it returns, its worker disposes of the GDI+
  bitmap, because no one else will ever see it.
* **A retry does not ask the window again.** The capture holds the window's
  `stuck_windows` entry from submit until `PrintWindow` returns, and its deadline marks
  that entry given up. Until it returns, every new call into that window is refused at
  once: a capture with the same note, and the retry's walk or action with the
  not-responding refusal before its first UI Automation call (see
  [A call into a window that does not answer](#a-call-into-a-window-that-does-not-answer)).
  Without that, the walk waited on the UI thread still inside the late `PrintWindow`
  (measured on a Windows host: no answer in 30 s). A model that retries a hung window
  therefore holds one capture worker, not all four, and other windows still capture.
* **A window that does not answer is not asked to paint.** The capture worker sends the
  `WM_NULL` probe first, and a window that does not answer it (the send waits out
  `RESPONSE_PROBE_MS`, the UI Automation connection timeout, or returns at once for a
  thread the system counts as hung) reports `CAPTURE_FAILED_NOTE` with no
  `PrintWindow`. A probe send that fails any other way goes on to `PrintWindow`,
  bounded by the capture deadline and the gate.
* **The late result is named in the log.** When a given-up capture returns, a WARNING
  names the window and says its result was discarded, so an operator sees the window
  recover.
* **A capture given up while still queued never runs.** With every capture worker
  held, a new capture waits in the queue; at its deadline it is cancelled and asks
  nothing of the window.
* **The deadline fits inside the shim's.** A walk at its `MAX_WALK_SECS` plus a capture
  at its deadline still answers well before the shim's 90 s `INVOKE_TIMEOUT_SECS`.

Pinned by `test_computer_use_capture_bound.py` (the deadline, the late dispose and its
log line, the retry refusal, a walk refused while a capture is stuck, the queued cancel
and the pool) and `test_computer_use_capture_windows_guards.py` (through
`capture_snapshot_image`, the probe included).

### An app's own popups are not addressable surfaces

A modern Windows app publishes transient popups — a tooltip, a flyout, a menu surface —
as top-level windows carrying its own image name (WinUI spells them
`Microsoft.UI.Content.PopupWindowSiteBridge`). They pass every other filter, so they
become a second `list_apps` entry indistinguishable by name from the real window, and
`resolve_app` returns the first match.

Measured on MS Paint: a 97x52 `PopupHost` was listed beside the real 1536x960 document
window, so `resolve_app("mspaint")` resolved to the popup. Every coordinate gesture
aimed at the document was then refused by `hwnd_owns_point` — correctly, since the point
really was outside the 97x52 rect it had resolved to — and the refusal points at bounds
that never change, so the retry cannot terminate. `_TRANSIENT_CLASS_PREFIXES` drops
them, with one exception: **a popup whose title trips the denylist is still listed**, so
it can be refused. Dropping it earlier would let an innocuous same-handle sibling take
its slot, which is the overwrite the denied-title guard exists to prevent.

`find_window_for` — the launch verb's lookup — matches the executable stem first and the
window TITLE second, and the second tier is not redundant: `_app_ref` deliberately puts
the title in both `name` and `bundle_id` for a window fronted by `ApplicationFrameHost`,
so for a packaged app the catalog's stem and the published identity never agree. Without
the title tier the already-running check never fires (the model opens a second copy) and
the post-launch poll burns its whole timeout reporting "no window appeared" for a window
that is on screen.

### The native Linux driver

`linux_driver.LinuxBackend` is Kiro Crew's own Linux driver: X11 for windows, input
and capture, AT-SPI for controls, and a Wayland desktop observed only: AT-SPI for the
windows too with no `DISPLAY` (route `wa`), and X clients listed through the X server
beside those windows on Xwayland or with a local `DISPLAY` (route `wx`), in plain
Python over `struct` and sockets (no ctypes, no libX11, no libdbus; the one library it
uses is Pillow, for the JPEG).

- **Selection.** It is the only Linux driver. Whatever `driver` key an older
  release left in the keystone, and a keystone that cannot be read, select it
  ([The retired `driver` key](#the-retired-driver-key)), and
  `policy.resolve_click_method` is unchanged.
  A `linux_driver` that will not import degrades to an `UnsupportedBackend` with
  `DRIVER_IMPORT_REASON`, as on macOS and Windows.
- **Sessions** (`linux_session`). The session's kind (its `DISPLAY` and whether
  it is Wayland) comes from `desktop_session.env_facts`, the one place that reads
  it from the environment. `linux_session` reads no variable itself; it hands the
  environment on only to the X transport, which connects to `DISPLAY` with the
  `XAUTHORITY` cookie, and to the bus probe. For a gateway started as a service
  that environment carries the display and cookie `x11_discovery` found (see
  below). The checks run cheapest first and
  the environment checks never connect: a missing `DISPLAY` (route `wa` under
  W, else `no_desktop_session`), then a malformed, TCP or socket path `DISPLAY`,
  then `WAYLAND_DISPLAY` or `XDG_SESSION_TYPE=wayland`, which proves route `wx` at
  once, then a running `Xwayland` of this user that names the display, then the
  connection, the `XWAYLAND` extension, the `Xwayland` scan again, and the owner
  proof, which every X connection runs, a `wx` one too. A network display, a path
  display, an unprovable owner and a missing AT-SPI bus are `unsupported_session`;
  a missing, malformed or unreachable display,
  a refused cookie and a timeout are `no_desktop_session`. The `Xwayland` scan
  reads each process's kernel name first and its command line only when that
  name is `Xwayland` or unreadable, since a command-line read waits on the
  process's memory lock. It looks at each entry's owner first
  and counts only this user's processes, so other users' processes never use up the
  cap. It stops at the connect deadline, which covers every entry, or past
  `MAX_PROC_SCAN` processes of this user, and a scan that stopped proves nothing, so
  the display is `unsupported_session` (`R_PROC_SCAN`). The two codes equal
  `setup.PROBLEM_UNSUPPORTED_SESSION` and `setup.PROBLEM_NO_DESKTOP_SESSION`, and a
  pin test holds them equal.
- **Routes** (the route classifier, `SessionVerdict.route`). Two signals decide the
  route, and each only ever turns a route off. W is `WAYLAND_DISPLAY` set or
  `XDG_SESSION_TYPE=wayland`. XW is a `DISPLAY` served by Xwayland, shown by the
  `/proc` scan above or by a bounded `QueryExtension("XWAYLAND")`; the query runs
  only when W is false, so a status read on a Wayland session never connects to
  the X socket, where a connect can start an on-demand Xwayland. A scan that
  stopped at its cap or deadline is no verdict: route `none`. Capabilities come
  from `linux_session.capabilities`, which claims raw input on route `x` alone:

  | Route | When | What the built-in driver does |
  |---|---|---|
  | `x` | a local `DISPLAY`, no W, no XW | Supported once the owner proof holds and the live `org.a11y.Bus` probe answers. The tree, capture, posted input, and `foreground_input` when the server has XTEST (each focus take is disclosed in the result, and setup lists `LIMIT_FOREGROUND_INPUT`) |
  | `wx` | W or XW, with a local `DISPLAY` | Supported once the live `org.a11y.Bus` probe answers, else `unsupported_session` (`R_ATSPI`); under XW the owner proof holds first. `observe_tree` alone: X clients come from the X server and other windows are AT-SPI frames, elements act through accessibility, and nothing captures or sends raw input (see route `wx` below) |
  | `wa` | W, no `DISPLAY` | Supported once the live `org.a11y.Bus` probe answers, else `unsupported_session` (`R_ATSPI`). `observe_tree` alone: windows are AT-SPI frames, elements act through accessibility, and nothing captures or sends raw input (see route `wa` below) |
  | `none` | no display, a display Kiro Crew does not use, a check that did not finish | The typed refusal of that check, every capability false |

  A `DISPLAY` in a network, socket path or malformed form gets the same typed
  refusal with or without W (`R_TCP`, `R_PATH`, `R_MALFORMED`) and route `none`,
  with the session's kind (`wayland` under W): Kiro Crew uses no such server on
  either, so the nested-X sentence, which says to restart without the Wayland
  variables, would lead only to that same refusal. Each names only its cause and
  the step that lifts it: `R_TCP` says to run Kiro Crew on the computer whose desktop
  it should control, with a local `DISPLAY` such as `:0`, `R_PATH` says to run it
  inside an X11 desktop session with such a `DISPLAY`, and `R_MALFORMED` says to
  start it from inside the graphical session.

  Every text of route `wa` or `wx` starts with one limitation sentence, the same
  on every compositor (`LIMIT_WAYLAND`). `R_WAYLAND`, the text of route `wa`, adds
  the one step that lifts it, logging in with an X11 session, which the guide's
  Wayland troubleshooting entry names too (a pin reads both); a supported `wa`
  session lists `R_WAYLAND` first among its limitations, and `connect` refuses with it,
  since there is no X server to connect to. A supported `wx` session lists one text
  first: under W, `R_WAYLAND_DISPLAY` adds the nested-X sentence (a `DISPLAY`
  that is not Xwayland, such as a nested Xvfb, gains input once Kiro Crew starts
  without the Wayland variables; an Xwayland one is still caught by XW), and under
  XW alone `R_XWAYLAND` names the display as Xwayland and ends with the same X11
  login step as `R_WAYLAND`. `R_WAYLAND_DISPLAY` ends after the nested-X sentence.
  No text names another driver, and none offers a setting that makes the built-in
  driver send raw input or capture on a Wayland desktop.

  Every `R_*` and `LIMIT_*` text of `linux_session` can reach a setup document, and
  the setup handler cuts a string past its `MAX_TEXT` with no mark, so each fits
  that cap with the longest value each placeholder takes: a `DISPLAY` or an
  exception's name cut by `_shown`, which every text that repeats one goes through,
  and a server's text cut by `x11_wire`. `test_every_setup_text_fits_the_dashboard_cap`
  formats them all that way, reads the owner-proof texts from `x11_windows`, and
  fails on a placeholder it has no longest value for. `_shown` keeps printable
  ASCII, writes every other character and a backslash as its Python escape, and
  ends a value it cuts at 64 characters with `...`, never inside an escape, so a
  refusal names the value it judged: a `DISPLAY` of `:0` and a carriage return is
  refused as `:0\r`, never as the `:0` the same text asks for.
- **Route `wa`** (`linux_wayland`). A Wayland session with no `DISPLAY` has no X
  server, and nothing asks the compositor anything: the AT-SPI bus is the whole
  view. `LinuxBackend` picks this lane by route (`linux_session.env_route`, which
  reads the environment alone and opens nothing), so
  `backend.select_default_backend` stays the one platform branch. A window is a
  showing top-level child (`atspi_tree.TOPLEVEL_ROLES`: a frame, window, dialog,
  alert or file chooser, or a filler, which is how Qt reports a plain top-level
  `QWidget` that is neither a main window nor a dialog) of an
  application on the registry, read through the walk API
  (`AtspiClient.registry`, `top_levels`, `walk`), at most 32 per application
  (`MAX_FRAMES_PER_APP`). `top_levels` reads an application's top-level children
  by index in rounds of `TOPLEVEL_PAGE` (32), up to `MAX_CHILDREN_PER_NODE` (400)
  of them, so hidden and defunct children never use up the 32: a window listed
  after many hidden ones is still found. Each child's role and state are read
  first, and only one that may be a showing window gets the other reads, so a
  hidden child costs two calls. Each application gets `APP_LIST_SECS` (two
  per-call bounds, 6 s) of the listing's time, so one that answers every call, only
  slowly, is cut there and leaves the rest of the time to the applications after
  it. What a listing could not read is counted (`linux_wayland.Listing.cut`), and
  each application among it is named by pid (`Listing.cut_pids`): registry
  entries past `MAX_APPLICATIONS` (512), malformed or with an unanswered pid; an
  application that did not answer in its time; one whose children went past the
  bound, past its 32 windows, or had a role or a read of a window unanswered; one
  the window-id table had no room for; and one the listing reached past its
  deadline, which is not read at all. A cut listing's `list_apps` carries
  `_NOTE_WINDOWS_CUT` as its text, which `computer_list_apps` shows as a note under
  the list and a failed app lookup (so `computer_get_state` too) adds to
  `ERR_APP_NOT_FOUND`, so an app a bound left out never reads as one that is
  closed. A window id whose frame is not among the children read, when some went
  unread, refuses with `atspi_tree.ERR_FRAMES_CUT` instead of calling the window
  gone, and route `x`'s and `wx`'s frame match (`find_frame`) gives the same
  refusal when registry entries or the app's children went unread, or a
  candidate's role, name or extents, or its application's toolkit, went
  unanswered, and no frame matched. A launch on routes `wa` and `wx` whose
  program no listed window runs, while an application the listing could not read
  in full runs it (`Listing.cut_pids`, judged as a listed window is, by the
  program file and a root-owned executable), refuses with `_ERR_LAUNCH_UNREAD`
  and the cut note instead of starting a second copy
  (`backend.run_launch`'s `running_unread`); a launch that goes ahead and sees no
  window adds the cut note to `LAUNCH_RESULT_NO_WINDOW` when its last listing was
  cut. Until the first accessible application starts the
  registry, the bus answers its name with `NameHasNoOwner` (this client never starts
  it), and `applications` reads that as no application, so the listing is empty on
  `wa` and holds the X windows on `wx` instead of failing, and an X window's snapshot
  gets its route's no-tree reason. A desktop shell's own process is not read, by the program
  file `launch_linux.exe_name` reads (`DESKTOP_SHELL_PROGRAMS`: `gnome-shell`, whose
  stage is a showing `ROLE_WINDOW` holding the top bar and the overview,
  `mutter-x11-frames`, the GTK 4 process that draws each X client's title bar as a
  frame titled like the client, `plasmashell`, whose panels and desktop Qt reports
  as frames, and `kwin_wayland`). Those surfaces are the session's furniture, which
  route `x` never lists either (override-redirect, dock, desktop and window-manager
  frame windows), and the desktop check would otherwise read the shell instead of
  an app. Another shell's surfaces are listed, and GNOME and KDE on Wayland are
  proof rows no host has run yet. An application that hangs or whose root is
  defunct is left out and the rest are listed; a listing that reaches its deadline
  lists what it read and counts every application it did not reach, so it never
  comes back short in silence. The
  title is the frame's
  name (at most 512 characters), so the built-in title denial and the self-window
  rule refuse a Kiro Crew tab by the words the frame shows; a process is shown by
  its active frame, then a titled one, and a denied title wins as everywhere. The
  app's name is its accessible application's name, or its program file
  (`launch_linux.exe_name`) when that is empty, and its bundle id is its Flatpak id
  or that program file. The Flatpak id is read only from a regular `.flatpak-info`,
  since a FIFO in a process's own root would park the listing under the shared
  AT-SPI lock. No D-Bus name or object path reaches the model: each frame gets a
  positive integer from `WindowIds`, one table per backend, shared with route
  `wx`'s X windows, that keeps at most `MAX_WINDOW_IDS` (1,024) windows, each by
  refs whose paths `MAX_REF_PATH_CHARS` bounds, drops the
  one listed longest ago, and never issues an id twice, so a dropped or stale id
  names nothing. A call re-reads the frame its
  id names under the same pid and refuses when it is gone (`_ERR_NO_WINDOW`).
  Element frames are measured from the frame's own extents, which Mutter reports at
  (0, 0); with none, no element gets a frame. The snapshot claims no window origin
  (`window_bounds` is `None`), and every snapshot carries
  `OMITTED_NO_CAPTURE_ROUTE`, a screenshot asked for or not. Element verbs act as on X11 through `atspi_actions`: a
  press, `set_value`, `scroll`, `perform_action`, and typing into a text field
  through `InsertText`. Every verb that needs raw input (a coordinate click or drag,
  a `global` click, an element click only the pointer could deliver (a middle click,
  or a right click on an element with no menu action), a key press, and typing with
  no element or into a control without `EditableText`) gets the one refusal
  `_ERR_NO_RAW_INPUT`, which names `element_index` and never sends the model back to
  `computer_get_state`. `confines_points_natively` is true on this route, and on
  `wx` under a Wayland variable, so the service never asks for window bounds the
  session cannot give. A launch finds the new frame by its program file as on X11
  and waits for no tree, since a listed frame is one.
- **Route `wx`** (`linux_wayland.list_observed`, `LinuxBackend._input_session`).
  Xwayland, or a Wayland session with a local `DISPLAY`, runs the X11 lane observed
  only. Each call opens its X connection through `linux_session.connect`, which
  proves the owner as on route `x` and gives the connection its route
  (`X11Session.route`); under W the environment proves `wx` and neither Xwayland
  check runs. The listing is every X window the owner proof admits, topmost first,
  then the AT-SPI frames of every application whose pid owns none (`skip_pids`) and
  that is no desktop shell, as on route `wa`, so one process is listed once: an X
  client is its X window, and its own frames are that window's tree. An X client
  with no application on the bus (Tk, Java without its accessibility bridge, Wine)
  is still listed by its X window. Both kinds take
  their ids from the one `WindowIds` table (`XWindowKey` for an X window,
  `FrameKey` for a frame), so no xid reaches the model, and a call resolves its id
  back to that window under the same pid (`linux_wayland.x_window_of`) or refuses.
  One listing issues at most `MAX_WINDOW_IDS`, and each process whose X windows
  fall past it is counted in the listing's cut. A frame's id snapshots as on route
  `wa`. An X window's snapshot finds and walks its frame as on route `x`, and every
  snapshot carries `OMITTED_NO_CAPTURE_ROUTE`, an image asked for or not: no
  `GetImage` is sent.
  A window with no frame refuses with `_ERR_NO_TREE_OBSERVED`, or for a Flatpak app
  `_ERR_FLATPAK_OBSERVED`, which say that nothing else reaches the window there
  instead of offering the coordinate clicks route `x` posts; one whose process
  switched its bridge off names the switch, as on route `x` (see "An app that
  switched its bridge off" below). Element verbs act
  through AT-SPI as on route `x`. Every verb that sends raw input opens its X
  connection through `_input_session`, which closes it and refuses with
  `_ERR_NO_RAW_INPUT` on any route but `x` before anything is sent, so no
  `SendEvent`, XTEST or uinput input reaches an Xwayland client; under W the same
  refusal comes before any connection, as on route `wa`. A launch matches the new
  window by its program file in the same listing and waits for the tree of an X
  window only. `window_bounds` reads an X window's bounds; a frame has none.

  **Capture waits for the pixel check.** No real machine has shown that `GetImage`
  on Xwayland returns only the named client's pixels: a rootless Xwayland can hand
  back black, stale or another window's content where a Wayland window overlaps
  the client. So no capture path runs on `wx`, and `screenshot` and
  `window_capture` stay false there. Turning capture on needs the pixel-check proof
  row: on headless Mutter, headless Weston and `xwfb-run`, an `xterm` or `xeyes` X
  client overlapped by a GTK 4 Wayland window is captured, the PNG is saved and
  compared against a solid fill colour, and only a capture holding the client's own
  pixels on every one of them lifts the gate. Until then the honest answer is
  `no_capture_route`.

  Residuals of this route. With XW and no Wayland variable the environment cannot
  show `wx`, so a middle click, a right click with no menu action, and typing with
  no element, and a key press with no element, get the route `x` texts, and the
  follow-up they suggest gets
  `_ERR_NO_RAW_INPUT`; there `confines_points_natively` is false, so a coordinate
  gesture on a frame's window refuses as unconfined, since a frame has no bounds. A
  call under W connects to the X server, which can start an on-demand Xwayland; a
  status read never does, so under W an X server that does not answer, or an owner it
  cannot prove, shows only as the first call's refusal, and that refusal holds for
  every listing, launch and snapshot, a native Wayland window's too, since each one
  opens the X connection first. A Flatpak app's frames carry the proxy's pid, so a
  Flatpak X client can be listed both by its X window and as a frame under that
  pid. The pid join for Tk, Java without its bridge, Wine and Flatpak apps, and the
  frame extents of an X client on Xwayland, are proof rows no host has run yet.
- **Connections.** One X connection per dispatch, opened by the call and closed
  before it returns; no X state outlives it. The socket is the abstract
  `\0/tmp/.X11-unix/X<n>` name, then the path, as libxcb tries them; the cookie is
  the one libxcb would pick from the session's authority file (for a gateway started
  as a service, the file the search below chose), and it is never logged or put in
  an error. Any local user can bind an abstract name the X server
  has not, so the abstract socket is kept only when `SO_PEERCRED`
  (`platform_compat.unix_socket_peer_uid`) says its listener runs as this uid or
  root and, for this uid, `desktop_peer.socket_refusal` finds nothing against it
  (a process the agent's sandbox started can bind the name too). Both checks run in
  `x11_wire.connect_socket` on the socket the session then uses, before its first
  byte. Any other listener, or one whose uid cannot be read, is closed before a
  byte is sent, so the cookie never reaches it, and the path is tried; when nothing
  listens there either, the refusal says the abstract socket belongs to another user
  (`x11_wire.X11ForeignSocket`, `linux_session.R_FOREIGN_SOCKET`), or why it was not
  used (`x11_wire.X11RefusedSocket`, `linux_session.R_REFUSED_SOCKET`). The path is
  not checked here: the root-owned sticky `/tmp/.X11-unix` keeps another user from
  replacing a running display's socket, and a server another account runs, or one a
  container's backend cannot read the namespace of, stays reachable there. A Flatpak
  launch on an X11 session checks it before the app starts (**Launching** below).
  A display with a peer guard (`x11_wire.register_peer_guard`, which only the
  [private desktop](#private-desktop-linux-no-desktop-session) registers) is decided by
  its guard alone: each socket that connects for it goes to the guard before its
  first byte, a refusal, a non-`True` answer or a raise closes it and raises
  `X11ForeignSocket` at once without trying the next candidate, and a pass is used
  as it is. The returned unregister removes only its own guard. Displays with no
  guard connect as above.
  `dbus_client.connect` reads the same uid and refuses a bus socket of another user
  before its SASL line, failing that address rather than trying its next entry. Each request is bounded by 2 s inside a 30 s dispatch deadline, and a
  timed-out or dropped connection is closed with nothing re-sent. The AT-SPI
  connection is one shared client behind one lock (a call waits at most 25 s for
  it, then refuses, and a driver close that cannot wait leaves the call holding it
  to close it as it ends); `org.a11y.Status.IsEnabled` is only read, and a dropped
  bus fails the call and is reopened by the next one. Under it, no auto-start, no
  `Properties.GetAll`, no re-send and a reply bounded before it is built are
  [The D-Bus client](#the-d-bus-client)'s guarantees.
- **A gateway started as a service** (`x11_discovery`). A gateway the desktop
  login did not start (a systemd unit, the installed Linux service) inherits no
  `DISPLAY` or `XAUTHORITY`. When the gateway's own environment names no display
  server (no `DISPLAY` and no `WAYLAND_DISPLAY`), `x11_discovery.session_env` puts
  a small overlay on top of it: `DISPLAY`, `XAUTHORITY`, and `WAYLAND_DISPLAY` when
  the user's login exported one. Beside an X display that variable makes the route
  `wx`, which only turns raw input off; with no X display it is the Wayland desktop
  itself, route `wa`. That name is a socket in the runtime directory, the
  environment's `XDG_RUNTIME_DIR`, else `/run/user/<uid>`
  (`service.common.session_runtime_dir`), so when the environment names no
  `XDG_RUNTIME_DIR` the overlay carries the directory the compositor was checked in,
  and an app launched with the overlay reaches that compositor; one the environment
  names is kept. With the user manager's own display or compositor the overlay also
  carries the desktop's name it exported (`XDG_CURRENT_DESKTOP`), unless the
  environment names one, so a gateway started as a service keeps one desktop check
  per desktop as a gateway the login started does (see "On the built-in Linux driver
  `ready` means" below), and an app it launches sees the name an app the login starts
  sees; a display the /proc scan found takes no name from the manager. With that name
  comes the manager's `KDE_SESSION_VERSION`, unless the environment names one:
  `xdg-open` in a launched app takes its KDE branch on a KDE name, and with no version
  there runs Konqueror's `kfmclient`, which Plasma does not install, so a link opened
  from that app would open nothing.
  `LinuxBackend._environ` and `linux_session.setup_session_info` hand that
  mapping to `classify`, `connect`, the bus probe and launched apps; nothing writes
  `os.environ`, and an injected environment is used as it is. While the keystone asks
  for the private desktop, nothing is discovered: the session is the private
  desktop's alone ([What the drivers ask of it](#what-the-drivers-ask-of-it)). The display is the
  session `platform_compat._user_manager_desktop_session` reads from the user's
  systemd manager (checked values, and a display only while its socket exists),
  else an X server of this uid: a process whose program, and its kernel name when
  that can be read, are in `X_SERVER_NAMES` (X.Org, Xwayland, Xvfb, Xvnc,
  Xtigervnc, Xdcv, Xephyr) and whose command line names `:N`, with
  `/tmp/.X11-unix/X<N>` present. A socket counts only
  through such a process, so a second user's X server is never chosen, and a server
  started with `-displayfd` alone (GDM's Xorg) names no display and is found only
  through the user manager. `:1` comes before `:0`, then the rest by number, since
  a virtual desktop (DCV, VNC) usually takes `:1` beside a console session's `:0`.
  The cookie follows a fixed order: the first file that holds an MIT-MAGIC-COOKIE-1 for
  that display among `XAUTHORITY` from the gateway's environment, the user
  manager's `XAUTHORITY`, a DCV session's `/run/user/<uid>/dcv/*.xauth` (at most 64
  directory entries read), `~/.Xauthority`, and the absolute `-auth` file on the
  command line of this user's X server for that display. When none holds one the
  overlay has no `XAUTHORITY` and the connection goes ahead with no auth. A cookie
  is read only to see that a file holds one; it is never kept or logged, and the
  overlay names only the file. A found display is classified like any other: a
  network display gets `R_TCP`, and an Xwayland one route `wx`, observed with no
  raw input. The /proc scan is `linux_session.server_argvs`, the Xwayland check's
  scan too, bounded by `MAX_PROC_SCAN` of this user's processes and the classify
  deadline (`CLASSIFY_DEADLINE_SECS`), and a scan that stopped finds nothing. Beside a
  compositor it did use the scan gets half of the time left, so the compositor can
  still be tried. When it found
  no display and its scan stopped, the environment comes back as a
  `desktop_session.DiscoveredEnv` with `search_cut`, and the refusal is
  `R_DISPLAY_SEARCH_CUT`, which says the search did not finish, instead of
  `R_NO_DISPLAY`. Beside a compositor it did use, the same flag rides on the
  overlay, and a supported route `wa` adds `LIMIT_X_SEARCH_CUT`: an Xwayland the
  scan never reached would list the X apps that publish no controls. When it found
  a display but no file holding its cookie, and the scan or the DCV directory
  listing stopped first, the overlay comes back with `cookie_search_cut`, and a
  connection the server refuses gets `R_AUTH_SEARCH_CUT`, which says the search for
  the authority file did not finish, instead of `R_AUTH`. A search that fails
  leaves the environment as it was, so the refusal is `R_NO_DISPLAY`. The
  search runs on each read of the environment, so one call can scan /proc more
  than once; the user manager's answer is kept for 30 s. No host has run GDM's
  rootless Xorg or a DCV session yet, so those two sources are proof rows.
  Every local display from either source is used only when
  `desktop_peer.x_display_refusal` finds nothing against its X server (see "Never
  a display or bus the sandbox started" below), and the user manager's
  `WAYLAND_DISPLAY` only when `desktop_peer.wayland_display_refusal` finds nothing
  against the compositor at `<runtime dir>/<name>`. A refused user-manager
  display gives way to the /proc scan, and a refused display there to the next in
  the order above; each number is asked once per search. A display that accepts no
  connection leaves the environment as it was, so the refusal is `R_NO_DISPLAY`.
  When a display or compositor was found and refused for where its server was
  started, and none was used, `session_env` returns the environment as a
  `desktop_session.DiscoveredEnv` holding the first such reason, and the refusal is
  `R_DISPLAY_REFUSED`, which names it instead of an unset `DISPLAY` and says no
  desktop display was used, since the server refused may be the compositor alone.
- **Finding the AT-SPI bus** (`atspi_bus`). `open_client` finds the a11y bus and
  connects to it; `bus_state` tells `classify` and setup whether it answers. Both
  walk the same candidates in the same order. `AT_SPI_BUS_ADDRESS` in the
  environment is used as it is. Otherwise the first candidate that answers wins.
  First come the session buses `dbus_client.session_bus_addresses` names
  (`DBUS_SESSION_BUS_ADDRESS`, `$XDG_RUNTIME_DIR/bus`, `/run/user/<uid>/bus`),
  each asked `org.a11y.Bus.GetAddress` only once `NameHasOwner` says the name has
  an owner, so the bus launcher is never started. Then come the buses named in the
  exec-time environment of this user's own processes, for a gateway started over
  ssh or as a unit with none of those, such as one whose desktop's user bus listens
  at a private path. Last comes the X root window's `AT_SPI_BUS` property, which
  names the a11y bus itself. The /proc scan ranks at most `MAX_PROC_SCAN`
  processes of this uid, not counting other users', and stops at half of the time
  left (`linux_session.candidate_deadline`), so those it ranked are still tried. It
  reads a process only while its entry belongs to this uid, checked again once the read is done, so a pid another user took over in
  between is dropped. It asks
  `at-spi-bus-launcher` first (`launch_linux.exe_name`), then the session leaders,
  then the rest, each oldest first (`platform_compat.read_proc_stat`), so the
  desktop's own processes come before any started after them. Each environment is
  read through `bounded_read` up to 128 KiB (`MAX_ENVIRON_BYTES`), and a variable
  the cap cuts is not taken. A read of another process's environment waits on that
  process's memory lock, which a busy process can hold, so it runs on a thread of
  its own (`_read_environ`): a caller waits for it at most 0.5 s
  (`ENVIRON_READ_SECS`) and never past its deadline, then takes that environment as
  unreadable and goes on to the next process; a caller asking for a file whose read
  is still running waits on that read; and while 4 reads (`MAX_ENVIRON_READS`)
  still run, no other environment is read, so a stuck process costs at most that
  many threads, and neither a status read nor a driver call waits on it. Only `AT_SPI_BUS_ADDRESS`, which comes first, and
  `DBUS_SESSION_BUS_ADDRESS` are kept, the first entry of each deciding, and only a
  printable ASCII value of at most 1,024 bytes (`MAX_ADDRESS_BYTES`). The root
  property is read only through the X connection the call already holds: a
  snapshot of an X window, route `wx`'s listing, a launch waiting for its tree, and
  a status read that connected to the X server pass theirs, so asking never
  connects to an X server, and a status read under W never reads it. Its
  atom is looked up, never created, and the value is taken only as an 8-bit
  `STRING` that fits in 1,024 bytes. A candidate that does not connect, or a
  session bus where `org.a11y.Bus` has no owner, gives way to the next; a session
  bus that connects and then times out or drops ends the search (`bus_state`
  reports it as not answering). When no bus is found and a bound stopped the
  process search first (the entry cap, the deadline, an environment read that
  did not finish or could not start, or an environment past its cap before a bus
  variable was found), and the first candidate that answered said no more than
  "not running", the error is `ERR_ATSPI_SEARCH_CUT` and `bus_state` is
  `BUS_SEARCH_CUT` with the detail `SEARCH_CUT_DETAIL`, and setup says
  `linux_session.R_ATSPI_SEARCH_CUT`, the same sentence, instead of calling the bus
  not running; a refused listener still names its refusal, and a session bus whose
  a11y bus starts on first use still says that, in the error and the status alike,
  since `open_client` asks an unowned bus `ListActivatableNames` as `bus_state`
  does. Every address is handed to `dbus_client.connect`
  as an argument, which checks the peer's uid. Both also hand it
  `desktop_peer.socket_refusal`, which `dbus_client.connect` asks about the
  connected socket before its first byte, for the a11y bus whatever named it (a
  process's environment, the root window and the owner of `org.a11y.Bus` on a
  session bus are all other processes) and for a session bus a process's
  environment named. `bus_state` walks the candidates as `open_client` does, so a
  session bus whose `org.a11y.Bus` has an owner is reachable only once the a11y bus
  its `GetAddress` names connects and is not refused; that connection is closed
  with no call sent. A refused bus is closed with nothing sent and gives way to the
  next candidate, as one that does not connect (see "Never a display or bus the
  sandbox started" below). The first candidate that answered decides what a
  failure says: when it was refused, the call's error is
  `atspi_bus.ERR_ATSPI_REFUSED`, `bus_state` is `BUS_REFUSED` and setup says
  `linux_session.R_ATSPI_REFUSED`, each naming why; when it was a session bus
  with no running a11y bus, they say that. Nothing writes `os.environ`, and no address or
  other environment content is logged, kept, or put in an error or a status
  detail. Residuals: any process of this uid outside the sandbox can name a bus in
  its own environment or set the root property. A planted
  address is reached only once the environment, the runtime path, the launcher
  and every process ranked before it have failed, and a process that calls
  `setsid` ranks with the session leaders; a client opened with no X connection (an
  element verb on a client a snapshot did not open) skips the root property; and
  an app the driver launches gets only the bus addresses the gateway's own
  environment names (`launch_linux.spawn_env`), not the bus found here. A gateway
  over ssh, a dbus-broker user bus and the launcher's root property are proof
  rows no host has run yet.
- **Never a display or bus the sandbox started** (`desktop_peer`). The backend
  runs in the gateway: the agent's MCP server only forwards each call
  (`mcp_computer`), and `dashboard.handlers.computer_use` runs
  `tools.dispatch_tool` on computer use's own dispatch threads (`dispatch_pool`);
  `kirocrew computer` runs the same dispatch in its own process
  (`computer_use.cli`). The user namespace of that process is ours. The agent's
  sandbox is a user namespace the launcher nests below the gateway's, mapping the
  one uid to itself (`sandbox_launcher_program`), so a server the agent starts
  there runs as this uid and passes every uid check above. A server reached
  through what another process names is therefore judged by its listener: the
  kernel's `SO_PEERCRED` on the connected socket
  (`platform_compat.unix_socket_peer_credentials`) gives the listener's pid and
  uid. A listener of another uid is used with no namespace read: the sandbox maps
  no other uid, and each connection's own uid check stands. For this uid,
  `desktop_peer.socket_refusal` reads the listener's namespace through the socket
  (`unix_listener.namespace_relation`), never by its pid number alone: the kernel
  keeps reporting the number after the listener has ended, while a child it handed
  the socket to keeps it open, and another process can then be given the number.
  Where the kernel has `SO_PEERPIDFD` (Linux 6.5), the socket hands out a pidfd for
  the listener (`platform_compat.unix_socket_peer_pidfd`) and the namespace is read
  pinned by it, so an ended listener reads as unknown and so does a number another
  process took. On an older kernel the process at the number must show that it is
  the listener: it holds the listening socket the connection reached, or a child of
  it in our namespace does (a launcher that hands its socket to the bus it starts
  and closes its own copy, as `at-spi-bus-launcher` does for dbus-broker). The
  listening socket is found through the kernel's socket diagnostics
  (`NETLINK_SOCK_DIAG`): the listener whose queue holds the connection, or, once it
  is accepted, the one listener with the server end's name and socket file. That
  proof is asked inside the pin of the read. `platform_compat.user_namespace_relation`
  opens `/proc/<pid>/ns/user` with the process pinned (that pidfd, or one
  `pidfd_open` gives where the kernel has it, and its start time from
  `/proc/<pid>/stat` either way) and walks the namespace's parents with
  `NS_GET_PARENT`, at most `USER_NAMESPACE_WALK_LIMIT` (32) levels: ours is `SAME`
  and used, one whose walk reaches ours is `DESCENDANT` and refused, and one where
  the kernel ends the walk with `EPERM` (an ancestor of ours, or another branch)
  is `OUTSIDE` and used. The kernel opens another process's namespace only for a
  caller allowed to ptrace it (`proc_ns_get_link` in `fs/proc/namespaces.c` asks
  `ptrace_may_access`, and fails with `EACCES`). For a process of the caller's uid
  that needs `CAP_SYS_PTRACE` over the namespace its memory belongs to when it is
  not dumpable (`__ptrace_may_access` in `kernel/ptrace.c`), and over its
  credentials' namespace unless that is the caller's own and the process holds no
  capability the caller lacks (`cap_ptrace_access_check` in
  `security/commoncap.c`). An unprivileged backend holds every capability in each
  namespace its uid made below its own (user_namespaces(7), `cap_capable`), so a
  process whose memory belongs to a namespace the sandbox made, as a process the
  sandbox runs has once its exec there, is always opened. Where the open fails with
  `EACCES` or `EPERM`, `user_namespace_relation` reads `/proc/<pid>/uid_map` inside
  the same pin instead: the kernel opens it with no ptrace check of its own
  (`proc_id_map_open` in `fs/proc/base.c`; a `/proc` mounted with `hidepid=` puts
  every entry of a process behind that check for a reader outside the mount's `gid=`
  group, `proc_pid_permission`, so there the map is not read and the listener is
  refused) and shows the map of the process's credentials' namespace, each lower id
  as the reader's namespace numbers it, or as that namespace's parent does when the
  map is of the reader's own namespace and it has a parent, which is how
  `/proc/self/uid_map` reads below the initial namespace (`uid_m_show` in
  `kernel/user_namespace.c`). A map byte-identical to our own `/proc/self/uid_map`
  is `SAME_MAP` and used: a listener in our namespace that is not dumpable or holds
  file capabilities, such as `gnome-shell` installed with `cap_sys_nice`, which on
  Mutter also listens on the Xwayland sockets it hands the X server with
  `-listenfd`. On Plasma the listener of the Wayland socket and of the Xwayland
  sockets is `kwin_wayland_wrapper`, which creates them and hands their descriptors
  to `kwin_wayland`. A map of exactly one extent counting
  4294967295 uids is `OUTSIDE` and used: the initial namespace, as a backend inside
  a rootless container that shares the host's desktop and session bus (toolbox,
  distrobox) reads the host's servers. Every other map, an unreadable one and any
  other errno are refused, since a failed open alone proves nothing: a process
  whose namespace is below ours becomes unreadable once its memory belongs to a
  namespace above it, as an exec of a binary it cannot read leaves it
  (`would_dump` in `fs/exec.c`), or as a process that entered a namespace with no
  exec and then stopped being dumpable is. A namespace below ours shows neither
  shape unless ours maps one uid to itself, or a writer holding `CAP_SETUID` over
  ours gave it, or a namespace between it and ours, more than one of our uids:
  without that capability a map is one uid with count 1 (`new_idmap_permitted` in
  `kernel/user_namespace.c`), which is all the sandbox writes; a namespace maps only
  ids its parent maps; and a count of 4294967295 needs a parent that maps every uid
  in one extent (`map_id_range_down`). Two shapes cannot be told apart, and a
  listener there that the kernel will not open reads as `SAME_MAP` and is used: a
  backend that itself runs in a namespace mapping its one uid to itself, as the
  sandbox maps it, reads one below its own that maps the uid the same way; and a
  writer holding `CAP_SETUID` over ours, such as root in a container the backend
  runs in, can copy our map into a namespace below ours, as it could start a server
  of this uid in ours. A walk past the limit, a listener that
  ended, a pid number another process holds, a listener that cannot be told from
  that process, and a socket the kernel gives no credentials for are refused. On a
  kernel without `SO_PEERPIDFD` the proof reads the process's descriptors, which
  the kernel shows only to a reader allowed to ptrace it (`proc_fd_access_allowed`
  in `fs/proc/base.c`), and those of a process that is not dumpable belong to the
  root of the namespace its memory belongs to (`task_dump_owner` in
  `fs/proc/base.c`), which the sandbox does not map. So there a listener whose
  namespace cannot be opened is never proven the listener and is refused, and a
  sandboxed one that is not dumpable is refused as one whose origin cannot be
  read: both map shapes are used only from Linux 6.5, or where a child of the
  listener in our namespace holds the socket (`test_desktop_peer_real_userns.py`
  shows each shape on a real kernel). The
  checks cover both
  `x11_discovery` sources, the user manager's `WAYLAND_DISPLAY`, and the bus
  candidates above. Nothing is sent to a refused X server, compositor or bus: each
  check runs on the connected socket before its first byte, in
  `x11_wire.connect_socket` for an X server's abstract name, in
  `dbus_client.connect` for a bus, and in `desktop_peer` for a probe. Off Linux
  nothing is checked. Why a server was skipped is logged at debug level, with no
  environment content, and a refusal a user sees names why (`R_REFUSED_SOCKET`,
  `R_DISPLAY_REFUSED`, `R_ATSPI_REFUSED`).
  Residuals: on a kernel without `SO_PEERPIDFD`, a backend inside a rootless
  container that shares the host's desktop and session bus refuses a host display,
  a host compositor and the host's a11y bus of its uid, the last even when its own
  environment's session bus names it, and a listener of this uid in our namespace
  that is not dumpable or holds file capabilities is refused too unless a child of
  it here holds the socket, so the user manager's `WAYLAND_DISPLAY` is left out
  there; on a `/proc` mounted with `hidepid=` that the backend's groups do not
  exempt, a listener the kernel will not open is refused on any kernel, its uid map
  unread; a backend inside a container whose host servers run in a namespace other
  than the initial one refuses them on any kernel; and the two shapes above that
  read as ours are used. An X display's path socket is not judged in the session's
  own connection, only by the discovery probe, which is a connection of its own: a
  process of this uid that replaced the socket file of a server with no abstract
  name, or of one whose abstract name was refused, is reached unjudged by the
  gateway's own `DISPLAY`, and for a found display when it did so between the probe
  and the session's connection. On a kernel without `SO_PEERPIDFD`, a process in
  our namespace given an ended listener's number that holds the listening socket
  too (one the listener passed it to) is taken for the listener. A
  server the agent asks a host service to start (`systemd-run --user` over the
  session bus) runs in the host's namespace and is used; the session buses this
  process's own environment and runtime path name are not checked;
  `kirocrew computer` run inside the sandbox takes the sandbox's namespace as its
  own, and a server there is one that command could reach anyway; and under a Wayland
  variable the X check connects to the X socket, which can start an on-demand
  Xwayland. Pinned by `test_computer_use_desktop_peer.py` (the rule, its named
  places, and real sockets of this process), `test_computer_use_unix_listener.py`
  (the diagnostics reply, the search for the listening socket and the proof, built
  byte by byte, and real sockets and a child holding one on Linux),
  `test_platform_compat_user_namespace.py` (the walk, each uid map shape and errno
  of a refused open, the pin around the map read, a held pidfd, the proof and the
  credentials), the sandbox cases of `test_computer_use_x11_discovery.py`,
  `test_computer_use_atspi_bus.py`, `test_computer_use_x11_wire.py` and
  `test_dbus_client.py` (a refused socket gets no byte), and
  `test_desktop_peer_real_userns.py` (a listener inside the real sandbox refused
  through both discovery sources, dumpable or not; a namespace two levels down
  refused; a listener of ours that is not dumpable used by its map, and one that
  hands its socket to a dumpable child here used on any kernel; one below ours
  whose memory stayed in ours refused by its map; ours read as the initial
  namespace, and a sibling's as the asker's own map, from a namespace of its own
  with one uid; the one-uid shape the map cannot tell apart; and, as pid 1 of a
  pid namespace of its own, a listener that ended refused while its number is free
  and once a process in ours took it, with and without `SO_PEERPIDFD`; run by the
  namespace-sandbox CI job).
- **Owner proof** (`x11_windows`). X-Resource 1.2 must report this process's own
  pid for its own connection before any other pid is trusted. A window is listed
  only when X-Resource names exactly one pid for its client, never for resource
  base 0, the pid exists in `/proc`, `WM_CLIENT_MACHINE` (when set) is this host,
  and `_NET_WM_PID` (when set) equals that pid or its innermost `NSpid`. A window
  that fails any of these is left out, never guessed.
- **Tree and index.** `snapshot` finds the AT-SPI frame of the X window: the
  frames of the window's pid, then a unique title, then the frame whose rectangle
  and the window's overlap by at least half of their union
  (`atspi_tree.MIN_FRAME_MATCH`), measured against both the X window and its drawn
  bounds. A GTK 4 frame carries no screen position, so it is matched on size.
  Two frames that match equally refuse with `ERR_FRAME_AMBIGUOUS`; neither the
  active one nor the first is guessed, so a dialog never gets its main window's
  tree. It then walks the frame (`atspi_tree.AtspiClient.walk`) and shapes it with
  `snapshot_linux.build_snapshot`: wrappers with nothing of their own are dropped,
  indices are dense, frames are window-local. The walk's refs are kept per thread
  (`WalkRefs`, at most 32 windows, 30 s); every action re-reads its element live
  and refuses when the role number or the name changed, or the element is gone.
  Each node keeps only what the app cannot inflate: a `GetState` reply longer than
  the two words of an `AtspiStateSet` (`atspi_tree.STATE_WORDS`) is unreadable, as
  a failed read is, and of the interface names only those the driver tests for
  (`atspi_tree.KNOWN_INTERFACES`) are kept. A ref is made only from an object path
  of at most 1,024 characters (`atspi_tree.MAX_REF_PATH_CHARS`), the bus name being
  at most 255 by the D-Bus grammar, so the remembered walks and the window-id
  table hold bounded refs; a longer path is left out as a malformed one is: a
  walk that met one is truncated, and a listing leaves out the app or frame.
- **An app that switched its bridge off** (`atspi_bus.bridge_switched_off`). When
  no application on the bus has the window's pid (`atspi_tree.AtspiNoApplication`,
  an `AtspiNoFrame` that `find_frame` raises before any frame is read), the
  snapshot reads that one process's exec-time environment for `NO_AT_BRIDGE`
  alone, through the bus scan's reader: up to 128 KiB (a variable the cap cuts is
  not taken, and the first entry decides), only while the entry belongs to this
  uid (checked before the read and again after it), and only before the call's
  deadline. When the value reads as 1 the way the ATK bridge reads it (C `atoi`:
  `1`, `01` and `+1` do; `0`, `10` and an empty value do not), the route's no-tree
  reason (`ERR_NO_FRAME` on `x`, `_ERR_NO_TREE_OBSERVED` on `wx`) is followed by
  `_ERR_BRIDGE_OFF`'s sentence: the app was started with `NO_AT_BRIDGE` set, which
  turns an app's accessibility bridge off, and reading it needs the app closed and
  started again, with `computer_launch_app` or with the variable unset. It says
  what the switch does and never claims it is the cause. Every other window keeps
  its reason, and nothing is read for it: an app on the bus with no matching
  frame, a Flatpak window (whose pid the proxy hides), and a GTK 4 app, which
  reads no such switch and publishes its tree. Another user's process, a value
  that leaves the bridge on and an unreadable environment keep the route's reason
  too. No environment content is logged, kept or returned. An app
  `computer_launch_app` starts never carries the switch (see Launching), so that
  call is a way to read such an app once it is closed. The read runs under the
  shared AT-SPI lock, through the bus scan's time-bounded reader, so a process that
  holds its memory lock keeps the lock for at most `ENVIRON_READ_SECS` and its
  window keeps the route's reason. Residual: gedit and a GTK 4 app started with the
  switch are proof rows no host has run yet.
- **GTK 4 geometry.** GTK 4 answers a screen-relative `GetExtents` with (0, 0)
  from 4.10 and with its window coordinates before, so a GTK 4 walk
  (`atspi_tree.extents_are_window_relative`) reads `COORD_WINDOW`. Those measure
  from the window widget's origin, and the frame's own extents `(fx, fy)` are the
  X window's corner there, negated: the frame sits at the shadow's `(left, top)`
  from `_GTK_FRAME_EXTENTS` (`x11_windows.gtk_frame_extents`, zero when absent)
  and a descendant at `x - 2*fx + left`. The frame's size must be the X window's
  less the shadow, within 2 px (`snapshot_linux.FRAME_SIZE_SLACK_PX`), or every
  frame of that snapshot is withheld rather than guessed.
- **Launching.** `launch_app` resolves only through the root-owned `.desktop`
  catalog and passes the launched app `launch_linux.spawn_env`: the desktop
  allowlist of `desktop_env.desktop_env` (display, a gateway started as a
  service's found one included, session bus, locale, the desktop's name with
  `KDE_SESSION_VERSION`, which `xdg-open`'s KDE opener needs beside it, accessibility
  switches and `GSK_RENDERER`, without which a GTK 4 app on a server with no
  OpenGL aborts before it maps), with `PATH` set to the system path, and that
  environment alone (`spawn_detached` has no inherited default). `NO_AT_BRIDGE`
  is never in it: it only ever turns an app's accessibility bridge off, and a
  host built on Chromium sets it for itself, so a gateway such a host starts
  carries it. `GTK_A11Y` and `GNOME_ACCESSIBILITY` are in it only as `atspi` and
  `1` (`desktop_env.BRIDGE_ON_VALUES`): GTK 4 reads `none` as no backend and
  `test` as one on no bus, and Firefox reads `0` as accessibility off, so any
  other value is left out and the app keeps its own default. Residual: a gateway
  started with the switch set, from a shell or from the desktop app, is a proof
  row no host has run yet. **What the app loads from the home directory.** On the
  user's own desktop session the app runs outside the agent's sandbox with the
  gateway's home directory as its working directory (`spawn_detached`), and the
  allowlist passes the gateway's `HOME`, `TMPDIR` and `XDG_DATA_DIRS` but not
  `XDG_CONFIG_HOME` or `XDG_DATA_HOME`, so the app uses `~/.config` and
  `~/.local/share`. The launch itself hands it no variable that points a program
  at extra code to load (`LD_PRELOAD`, `LD_LIBRARY_PATH`, `GTK_MODULES`,
  `GTK_PATH`, `PYTHONPATH` and the like are outside the allowlist), no program
  but the root-owned one a system desktop entry names, and no entry from a
  user-writable applications folder. The app then reads the home as it does when the user starts it, for
  example the GTK 3 modules `~/.config/gtk-3.0/settings.ini` names, the GIO
  handlers in `~/.local/share/applications`, `~/.config/mimeapps.list` and any
  home folder `XDG_DATA_DIRS` lists, and a Python app's user site under
  `~/.local/lib`. No sandbox tier seals those files (they are not run-later
  folders, [security](security.md)), so the agent can write them and what such an
  app loads can follow an agent write. The Computer Use opt-in accepts this as a
  stated limit: `allowed_apps` and `extra_denied_apps` say which apps the agent may
  drive, not what those apps load. An operator who wants those folders kept can
  list them in `agent.sandbox_readonly_paths`. On the private desktop each app
  gets that desktop's own home and XDG folders instead (`private_desktop_spawn.app_env`).
  Pinned by `test_computer_use_launch_linux.py`
  (`test_a_launched_app_starts_in_the_home_folder_with_no_variable_that_loads_code`). The launched
  window is matched on its executable name AND a program file only root can have
  written (`linux_driver_apps.exe_is_trusted`, through `/proc/<pid>/exe`). The name is
  the one the entry calls the program by or, for an entry that starts its program
  directly, the vetted file's own name (`launch_linux.executed_name`): an
  alternatives link such as gvim runs as vim.gtk3, and `/proc` reports that. A script's
  process reports its interpreter, so `launch_linux.runs_script` matches a process whose
  program is that interpreter and whose `/proc/<pid>/cmdline` names the script
  (`LaunchIdentity.script`) as its first word that is no option. A `#!` program matches
  by its own name or this way; an entry that starts an interpreter (`_INTERPRETERS`) only
  this way. A module, inline code, a class, a relative path or a word that may be an unlisted
  `--option`'s value identifies no app, so such an entry matches no window. The downloaded
  driver applies the same rule. Limits: a process can rewrite its command line and so pose as
  the script, and a shell wrapper that execs a program of another name is not found. A copy of
  another program saved under the launch name is neither taken for the launched
  app nor reported as "already running". After the window appears, the launch
  waits up to 5 s (`LAUNCH_TREE_WAIT_SECS`) for its accessibility frame, because
  a GTK 4 app maps its window before it publishes its tree; the result is the
  same either way. Flatpak hands its app the display's socket file in
  `/tmp/.X11-unix`, not the abstract name every other X client reaches first, so a
  Flatpak target on an X11 session (not Wayland, by `desktop_session.env_facts`) is
  checked before `spawn_detached` starts it (`launch_linux._flatpak_display_refusal`):
  when the abstract name answers and something listens at the file, that listener's
  `SO_PEERCRED` pid and uid must be the abstract name's, or the launch refuses with
  `ERR_FLATPAK_DISPLAY`. Each connect sends nothing and never waits. The file is asked
  first, so with nothing listening there the abstract name is not connected to: an X
  server with no other client resets when that connection closes. Both pids are the
  kernel's record of each `listen()`, so another process's matches only if the number
  was reused between the two; a pid the kernel does not give (a server outside this
  pid namespace) and any other failed connect, such as to a listener whose queue is
  full, refuse as one that cannot be identified. With no abstract name every client
  reaches the file, and with nothing listening at the file the app reaches no one
  through it, so both launches go ahead as before; a Wayland session is not checked.
  The check covers a file that is not the X server's when the launch starts, not one
  replaced between the check and Flatpak's start.
- **The secure rule** (`atspi_tree.secure_verdict`). Role `PASSWORD_TEXT` is
  `password text`. `unproven text` is an unreadable role, or a text-bearing node
  (a text-input role, an editable combo box or spin button, or an editable role
  the table does not know) that nothing proves is not a password field. GTK 3 or
  older, Chromium and Gecko prove it, because their password widgets report
  `PASSWORD_TEXT`, and so does a copy or cut action on the node. A secure node
  shows only its kind, is never written, and withholds the window's screenshot.
  A click on a secure node, with either button, is refused before anything is
  sent, so it is never focused and its context menu (which offers Paste) never
  opens.
- **The addressed window.** A call acts on the X window its `AppRef` names, with
  the same xid and the same pid. When that window is gone the call refuses; it
  never moves to another window of the app.
- **Input.** An element click presses through the AT-SPI action ladder (a right
  click opens the context menu or refuses, a middle click refuses). A text field
  takes keyboard focus instead, which can also raise its window, and the result
  says so. A point click or drag is a posted `SendEvent` to the app's own window,
  or to a menu or popup its client put over it (an override-redirect window),
  inside its bounds, and the result says the pointer did not move and that some
  apps ignore posted clicks; its Effect line says it could not be confirmed. A
  point outside the X coordinate range (signed 16 bits), or not a finite number,
  refuses (`_ERR_POINT_RANGE`). A drag has no accessibility action,
  so `click_method: "accessibility"` refuses it by name. Only `global`
  (`moves_pointer`) moves the real pointer through XTEST, and only onto a point
  the X server's own hit test (`TranslateCoordinates`, which honours input shapes
  and InputOnly windows) gives to the window, its own child or such a popup,
  inside its drawn bounds and on the root window: the server clamps a motion past
  the screen's edge, so a point there would be pressed on whatever sits at the
  edge, and `x11_windows.owns_point` refuses it. After the aiming motion the
  pointer must read back at that exact point on the same X screen (`QueryPointer`,
  which also catches a point in a gap between monitors the server keeps the
  pointer out of), else no button goes down (`x11_input.ERR_POINTER_NOT_THERE`).
  Then the motion is sent again with the first press right behind it, with no read
  between them, so a move during that read back is undone before the press. Another
  program that moves the pointer between the motion and the press can still move
  where the press lands, and the result cannot see it. Another normal window of the same client is listed and
  judged by the policy on its own, so `global` refuses a point on it and a posted
  event goes to the named window instead (`x11_windows._own_popup`); with no
  reparenting window manager it is a child of the root just as a popup is. In the
  drawn bounds, `_GTK_FRAME_EXTENTS` takes the shadow band GTK draws round a
  window off its X window (`x11_windows.drawn_bounds`). Typing inserts through `EditableText`
  with a read-back (a partial insert is reported, never retyped, and never falls
  back to XTEST). As a key press would, it replaces a selection: `DeleteText` removes
  the first selection and the text goes in at its start, else at the caret
  (`atspi_actions.insert_text`); a selection that cannot be read types nothing. Once
  the selection is removed the field has changed, so every outcome short of the
  whole text (refused, unanswered, a dropped bus, uncounted, none, short or
  miscounted) says how many selected characters were removed and tells the model
  to read the field with `computer_get_state` before retrying
  (`ERR_SELECTION_REMOVED`, `short_insert_refusal`). It is a plain refusal, with no
  refreshed tree, and the removed text is not put back. With nothing selected, only
  an insert that shows no change says the field did not change (`ERR_NOT_TYPED`);
  a short or miscounted one is `ERR_PARTIAL` or `ERR_COUNT_MISMATCH`. A control without it, and every key press, takes X and AT-SPI
  focus first and refuses Caps Lock (typing only), a held modifier, a hidden or
  unmapped window, or a window holding a viewable window another client embedded
  in it (`x11_windows.has_foreign_child`; the server sends a key to the window
  under the pointer when it is inside the focus window), all before focus is
  asked. Once the focus holds, right before the keys, the held-modifier check,
  the grab probe below, the X focus read-back (`x11_input.require_focus`) and the
  embedded-window check run again, because the app answers `GrabFocus` as late as
  the call's deadline and the element's AT-SPI focus can take up to
  `atspi_actions.FOCUS_SETTLE_SECS` more to show. Every AT-SPI focus grab, a click
  on a text field's included, keeps the element's selection
  (`atspi_actions.grab_focus`): a GTK entry selects all its text on each `GrabFocus`
  while `gtk-entry-select-on-focus` is on, its default, even when its window does not
  take focus, so where the element has Text its caret and selection are read before
  the grab and again when the wait for FOCUSED ends, whether or not it showed. A
  selection the grab made or changed, or whose caret end it moved, is put back with
  one `SetSelection` (caret end last) or `SetCaretOffset` and read again, and marks
  that still differ or cannot be read refuse before any key or text
  (`ERR_FOCUS_SELECTED_TEXT`, `ERR_FOCUS_MARKS_UNREAD`), with the focus note. A
  caret that moved with nothing selected is left where it is: it replaces no text,
  and it is what a terminal's cursor does as output arrives, which VTE will not let
  `SetCaretOffset` move. An element that vanished or turned secure is not written.
  XTEST input goes to whichever client holds a grab, whatever the focus says, so the
  keys, a `global` click and a `global` drag first take and at once release a grab
  on the root (`x11_input.require_keyboard_free`, `require_pointer_free`). A grab
  another client holds, which is a password prompt, a screen locker or an open menu,
  refuses with nothing sent. After the last release the core state must show
  every button and modifier the call pressed as up again, or the call reports
  which may still be held (`x11_input.ERR_NOT_RELEASED`). A window manager that
  focuses on click grabs the button synchronously and freezes the pointer until
  it replays the press, so the release behind it lands a moment later (on
  Openbox the next read, about 20 ms): the state is read again on the driver's
  clock for up to `x11_input.RELEASE_SETTLE_SECS` before anything is reported.
  The driver reports the focus take and never words it (`DriverResult.took_focus`,
  see [Pointer and focus after an action](#pointer-and-focus-after-an-action-every-driver)):
  once focus has been asked for, every later refusal or error of that call reports
  `None`, including the refusal for a focus the window did not keep
  (`x11_input.ERR_WINDOW_FOCUS`), and once the focus is seen to hold it reports
  `True`, on a success too (`linux_driver_keys._Moves`). A left click on a text
  field by its element reports it the same way, and its result says only that the
  field's window may have come to the front. A `global` click or drag reports
  `moved_pointer` on a refusal once its first XTEST motion is out, and no result
  words a pointer move itself. Each verb runs in the shared `backend.run_guarded`;
  `linux_driver_texts._named` first raises an X11 or D-Bus failure as the refusal
  `failure_text` words, which never repeats the exception's message and is not
  logged, since a D-Bus error can carry an app's reply. Any other exception reaches
  the shared guard as it was, which logs it with its traceback and tells the model
  only the verb and the exception's type. `set_value`, `scroll` and
  `perform_action` run over AT-SPI. A `scroll` whose `pages` is outside 0.1 to 20,
  or not a finite number, refuses before anything is read (`_ERR_SCROLL_PAGES`):
  a NaN passes the schema's range check, and on a scroll bar it works out to the
  bar's start whichever way the scroll goes. A refused background route never
  falls back to one that moves the pointer or focus.
- **Keys** (`x11_input.send_chord`, `type_chars`). Every key and typed character
  is looked up in the server's own keyboard map, levels 1 and 2 of the active
  group, and the map is never changed. Layouts list Cyrillic, Greek, Czech and
  other letters, and signs such as the bullet, by legacy keysyms (`Cyrillic_ef`),
  so the lookup reads each as the Unicode keysym of its character
  (`x11_input._LEGACY_KEYSYMS`) and finds it under either number. A named key is
  the keysym of its name (`x11_input.KEYSYMS`), so `slash` on a German
  layout is Shift+7. A shifted glyph (one of `keymap.SHIFTED_CHARS`, or an
  uppercase letter) is pressed as the live layout types it: `parse_spec` folds `@` into Shift and the US `2`, which types
  `"` on a UK layout, and `I` into Shift and `i`, which types a dotted capital on
  a Turkish one, so `press_key` passes the glyph its key token names
  (`keymap.shifted_glyph`), the lookup reads the glyph's own keysym, and Shift is
  held only when the map puts the glyph on level 2 (`@` is Shift and the
  apostrophe key on a UK layout, `#` its own key). A glyph neither level holds,
  such as the AltGr `@` of a German layout, refuses with nothing sent
  (`x11_input.ERR_UNMAPPED_GLYPH`), never as Shift and the US key. A written
  `shift+2` names the `2` key and stays Shift+2 on every layout, as `shift+i`
  stays Shift and the `i` key. A chord that holds Ctrl, Alt or Super and whose key
  the active layout does not have, such as `ctrl+s` while the Russian layout of a
  `us,ru` keyboard is active, takes the key from the other layout and leaves the
  active one as it is (`x11_input.Keymap.shortcut_lookup`), because an app matches
  a shortcut against every layout of the pressed key. It does so only when the
  active layout types a non-Latin letter or vowel sign on that key. Where it types a
  Latin letter, a digit, a sign or a tone mark (`q` is `;` on a Greek layout, `[` is
  `ğ` on a Turkish one), the app could read another chord
  than the one named, so the chord refuses. Bare keys, shifted keys and typed text
  follow the active layout alone.
- **Capture** (`x11_capture`, route `x` alone). In order: a hidden or unmapped window is
  `minimized`, a window any other toplevel overlaps is `obscured` (GetImage would
  return that window's pixels). So is a window that another one stacked above it
  inside its own child of the root overlaps, which is where a window manager with
  a virtual root keeps every app; an X error on that walk counts as overlapped
  (`x11_windows.is_obscured`). That includes the app's own dialogs and menus: a
  dialog can show what the main window must not, so the screenshot waits until
  it closes. A window holding a viewable window another client embedded in it
  is `obscured` too, because GetImage returns that client's pixels; the walk
  stops at 512 windows (`x11_windows.MAX_SUBTREE_WINDOWS`) and then counts as
  holding one. The listing is as old as the walk that ran after it, so every
  check reads the window's geometry at capture time (`x11_windows.client_bounds`):
  a window gone since, or of another size than the tree was read at, is
  `capture_failed`. Both checks run again once the pixels are back, so a window
  that mapped in between drops them, and a window that moved while GetImage ran
  is `capture_failed`; one that mapped and went away again while GetImage ran is
  a residual. An oversized or off-screen one is `capture_failed`, a single-colour
  frame is `blank_frame` (by the check every driver shares); otherwise the pixels are encoded with Pillow.
- **Residuals.** GTK 4 and Qt text fields fail closed as `unproven text`. Posted
  clicks are unconfirmed, and GTK 3, GTK 4 and Qt 5 and 6, which read XI2 events,
  may ignore them. Keypad keys depend on Num Lock. GTK 4 floors each ancestor's
  bounds, so a nested control's frame can sit a few pixels off, and the shadow
  term of the GTK 4 geometry is derived from GTK's source, not measured: no proof
  host ran a compositor, and `test_computer_use_gtk4_extents.py` checks that
  arithmetic against the same derivation, so it proves consistency, not GTK. A
  scaled desktop (`GDK_SCALE`, `QT_SCALE_FACTOR` above 1) is not handled:
  AT-SPI reports logical pixels where X reports device pixels, so frames are off
  by the scale and a GTK 4 snapshot withholds them; no proof host ran one. Two
  GTK 4 frames of one size are told apart by title only, and otherwise refuse as
  ambiguous. A Flatpak app reaches the accessibility bus through
  `xdg-dbus-proxy`, so its bus pid is the proxy's and its tree is never paired
  with its window (`_ERR_FLATPAK_NO_FRAME`, and on route `wx`
  `_ERR_FLATPAK_OBSERVED`); on route `x` its coordinate clicks still work.
  The launch catalog reads only system Flatpak installs, and `flatpak run`
  prefers a user install of the same id, whose program is the user's own file,
  so that launch is not confirmed. With `fs.protected_hardlinks=0`, which is not
  the kernel default, a user can hard-link a root-owned program under a launch
  name and `exe_is_trusted` accepts it. The grab probe sends the focused window a `FocusOut` and `FocusIn` of mode
  `NotifyGrab`, and a grab taken between the second probe and the input still
  gets the input. An app's own open menu holds the grab, so keys refuse while it is open
  (pick the item by `element_index`), and its screenshot is withheld.
  WebKitGTK publishes its tree only to a client that registered for events.
  Chromium and Electron publish nothing until desktop accessibility is on. An
  app's tree is not read while another call holds the AT-SPI lock.

### The D-Bus client

`dbus_wire` is a D-Bus codec and `dbus_client` a blocking client over a unix-domain
socket, both plain Python over `struct` and sockets (no ctypes, no libdbus). They
are the bus layer the [native Linux driver](#the-native-linux-driver)'s AT-SPI
reads are built on. What they guarantee to that caller:

- **Nothing starts or is reached that the operator did not set up.** An address
  yields only its `unix:path=` and `unix:abstract=` entries; `autolaunch`, `tcp`
  and every other transport are skipped, so connecting never spawns a bus or
  touches the network. Authentication is SASL EXTERNAL then `Hello`, with no unix
  fd negotiation. Every call carries `NO_AUTO_START`. `Properties.GetAll` is never
  sent and `org.a11y.Status` is never written, and a call with an empty interface,
  which the application would run on whichever interface has that member, raises
  `ValueError` before anything is sent, so neither refusal can be stepped around.
- **Another user's bus socket is not spoken to.** Any local user can bind an
  abstract name, so on Linux `dbus_client.connect` reads the listener's uid
  (`platform_compat.unix_socket_peer_uid`) and refuses a bus socket of another
  user, neither this uid nor root, before its SASL line, failing that address
  rather than trying its next entry. A socket whose uid cannot be read is kept.
- **Every wait is bounded and nothing is sent twice.** Each connect, send and
  receive waits at most until `min(deadline, now + call_timeout)`, and a bound
  already past raises `DBusTimeout` before anything is sent. A unix-socket connect
  does not wait on Linux or macOS: a bus whose accept queue is full answers at
  once. Linux answers `EAGAIN`, and when no later address entry connects that is
  `DBusTimeout`, because the bus is there; macOS refuses a full queue exactly as
  it refuses a socket file nobody listens on, so there both are
  `DBusConnectError`. After a timeout the connection stays usable and a late
  reply is dropped by its serial. A dropped connection, a 16-byte fixed header
  that does not parse, or a reply body that does not decode closes the
  connection for good. The fixed header alone sizes a message, so one whose
  header fields do not decode is dropped whole and the stream stays in step.
- **A reply is bounded before it is built.** Every bus peer is some app of the
  operator's, so a header over 64 KiB is not read, a header decodes at most 1,024
  values, the body of a message over 1 MiB is discarded unread, a body decodes at
  most 16,384 values, one `call_many` batch at most 262,144 in all, and a message
  no pending call waits for is discarded without its body being decoded. A reply
  over the size cap or its body's element budget fails only its own call
  (`DBusReplyTooLarge`). A reply whose header is over either header cap, or does
  not decode, cannot be matched to a call, so it is dropped and that call times
  out (`DBusTimeout`).
  Either way the connection stays open. The one piece of a message body kept is
  an ERROR reply's first string, on `DBusRemoteError.text` and clipped to 200
  characters; no log line, exception message, exception argument or chained
  exception carries any. A string that is not UTF-8, in a reply or in a call's
  arguments, is refused with a `DBusWireError` raised outside the codec's own
  handler, because a chained `UnicodeError` would keep the whole string on its
  `object`.

### Private desktop (Linux, no desktop session)

A Linux gateway with no desktop session (a Remote Crew, or any gateway started over
SSH or as a service with no X server of its user) can run a private desktop for
Computer Use: an X server, a session bus and an accessibility bus the gateway starts
and owns, which the [native Linux driver](#the-native-linux-driver) then drives. It
ships off; the operator turns it on with the keystone key `virtual_desktop`
([The keystone primary enable](#the-keystone-primary-enable)), and its files live
under the HIDDEN crew-home leaf `computer-use-desktop`.

#### What the host must have (`private_desktop_host`)

The apps on the private desktop run outside the agent's sandbox, so it starts only
where `private_desktop_host.availability()` passes. Every call reads the host again
(nothing is cached), never raises and starts no process. The checks, in order, and
the refusal each one gives:

- Linux at all (`not_linux`), then a gateway that is not root and whose uid can be
  read (`root`; the text says to start the gateway as a regular user), then a
  process-group supervisor that can pin a member before it signals one, which is
  `supervised_tree.can_stop_a_tree()` (`no_pidfd`, kernel 5.3 or later).
- The agent sandbox in effect (`no_sandbox`): Kiro Crew's own hidden-directory mask
  applies to the next spawn (`sandbox_spawn.credential_mask_applies` of the
  configured `agent.sandbox` tier), masking is not delegated to the harness, and
  `agent.sandbox_allow_unsandboxed_exec` is off. A probe that raises counts as not
  in effect.
- `Xvfb` and `dbus-daemon` through `platform_compat.trusted_system_bin_quiet`, the
  accessibility bus launcher from a fixed list of distribution paths, and the
  compiled GSettings schemas the launcher aborts without. Each one present must
  resolve to a root-owned regular file on a root-owned chain
  (`launch_linux.secure_chain`, the same walk the launch path uses), or the start is
  refused (`unsafe_program`) naming the file.
- Each accessibility bus config the stock launcher may read (`/etc/at-spi2/` first,
  then `/usr/share/defaults/at-spi2/`) is scanned whenever present, not only the one
  the launcher would pick (`unsafe_a11y_config`): a bounded read (64 KiB) of a
  root-owned file on a root-owned chain, parsed with `defusedxml` (an entity
  declaration does not parse), whose root is `busconfig`, with no `include`, `includedir` or `standard_session_servicedirs`
  anywhere, and every `servicedir` (a relative one is read beside the file) a
  directory on a root-owned chain.
- No launcher this process found keeping its bus outside the folder
  (`a11y_bus_outside`): the owner passes the `file_identity` (device, inode, size and
  mtime) of a launcher one of its starts refused, that file is refused from then on,
  and a launcher replaced since is checked again.
- The longest socket path below the leaf, the accessibility bus of display 65535 in
  one start's `g<8 hex>` directory, fits 100 bytes (`path_too_long`, which names
  the length and says to use a shorter `KIROCREW_HOME`); `sun_path` holds 108.
- Nothing required missing (`missing`), then no live agent process the caller names
  running unconfined (`unconfined_session`: a session started while the sandbox was
  off keeps running so; a read that fails counts as unconfined, and an empty list
  asks nothing), then the leaf still the directory recorded when the desktop was
  registered in this process, read with `lstat` as this account's own directory
  with no group or other bits, compared by `(st_dev, st_ino)` (`folder_changed`).

`not_linux`, `root`, `no_pidfd`, `no_sandbox`, `unsafe_program`,
`unsafe_a11y_config`, `a11y_bus_outside` and `path_too_long` are permanent
(`Availability.permanent`): only a change to the host or the gateway clears them.
`missing` clears after an install; `unconfined_session` and `folder_changed` clear
after a restart of the gateway. A restart of the chat sessions (`POST
/api/sessions/restart`) does not clear `unconfined_session`: the agent processes it
counts include the gateway's shared background runtime (chat suggestions, auto
titles), which that restart leaves running, while the gateway's restart closes it with
every other session before it execs.

The package table lives once, in `private_desktop_host.REQUIRED` (`Xvfb`,
`dbus-daemon`, the accessibility bus launcher and the GSettings schemas) and
`RECOMMENDED` (the GTK 3 accessibility bridge and a DejaVu font), with the dnf and
apt names of each. Every result carries `missing` and `install_hint` whatever the
refusal, so a status can name what to install while another check refuses. The hint
reads `/etc/os-release` (bounded, no regex): `ID` or `ID_LIKE` naming debian or
ubuntu gives `sudo apt install -y ...`, fedora, rhel, centos or amzn gives
`sudo dnf install -y ...`, and any other system, Amazon Linux 2 included, gets the
program names to install with its own package manager. Nothing here installs
anything.

#### How its programs start (`private_desktop_spawn`)

`private_desktop_spawn` builds what each program of the private desktop starts with
and reads what each one answers; it starts no process itself. One start's files live
in `<leaf>/g<8 hex>/` (`Generation`): `run/` (the runtime folder holding the session
bus socket `bus` and the accessibility bus folder), `home/`, `tmp/`, `session.conf`
and the apps' cookie copy `Xauthority`.

- **Xvfb.** The whole argv is `-displayfd <w> -auth /proc/self/fd/<n> -nolisten tcp
  -noreset -s 0 -dpms -extension MIT-SHM -screen 0 3200x2000x24`. It names no `:N`,
  because another gateway's discovery adopts only a server whose command line names
  one, and never `-ac`, `-listen tcp` or a host access. MIT-SHM stays off: the agent's
  sandbox shares the host's IPC namespace, so shared-memory pixels would be readable
  from it.
- **The cookie.** 16 bytes from `secrets`. Xvfb reads it from a memfd sealed with
  SHRINK, GROW, WRITE and SEAL (`sealed_cookie_fd`, Linux only), never from a file: a
  server re-reads its authority file, and one with no entries lets every local client
  in. A Python built against older headers may lack `os.memfd_create` or name no seal
  or memfd flag: the memfd then comes from libc's own `memfd_create` (an `OSError`
  with `ENOTSUP` when libc has none or cannot be loaded), and each name this one lacks
  takes the kernel's fixed value. The apps' copy is one FamilyWild entry for the
  display, created new (`O_EXCL`, no-follow) at 0600 once Xvfb has answered with its
  number. The cookie is in no argument,
  environment value, error or log; only the paths that hold it are.
- **The session bus.** `dbus-daemon --nofork --nopidfile --config-file=<gen>/session.conf
  --print-address=<w>`. The config is a `session` bus listening only on
  `unix:path=<gen>/run/bus`, EXTERNAL auth, a policy that allows every send, receive
  and name but no eavesdropping (with no receive rule the daemon drops every reply to
  its clients, `Hello`'s included), and no `servicedir` or
  `standard_session_servicedirs`, so it activates nothing. The path is D-Bus-escaped
  (`dbus_client.escape_address_value`), which leaves nothing XML reads as markup. The
  printed address, up to its first `,`, must be exactly that one (`read_bus_address`).
- **The accessibility bus.** The stock launcher with `--launch-immediately`. The
  address it answers must be one `unix:path=` whose plain path lies below `<gen>/run/`
  (`a11y_address`): a list, another transport or an abstract name fails the start
  with `A11yBusOutside`. The launcher chose that address, not the start: an older
  at-spi2-core launcher ignores `XDG_RUNTIME_DIR` and listens where its bus config
  says (Amazon Linux 2's on an abstract name), so the owner refuses that launcher
  file for good and the desktop reads `unavailable` with `a11y_bus_outside`'s text,
  which no retry clears.
- **Environments** are allowlists built here, never a copy of the gateway's own:
  - every helper and app gets `HOME=<gen>/home`, the XDG base directories under it,
    `TMPDIR=<gen>/tmp` and `XDG_RUNTIME_DIR=<gen>/run`, and `PATH`, `XDG_DATA_DIRS`
    and `XDG_CONFIG_DIRS` reduced to the system folders on a root-owned chain
    (`pinned_paths`; none at all fails the start). So no helper and no app reads a
    module, a handler or a settings file the agent's sandbox can write in the real
    home;
  - Xvfb and the session bus (`helper_env`) keep only `USER`, `LOGNAME`, `LANG`,
    `LANGUAGE`, `TZ` and `LC_*` besides; the launcher (`launcher_env`) adds the overlay
    and `GSETTINGS_BACKEND=memory`;
  - an app (`app_env`) gets the launch allowlist (`launch_linux.spawn_env`) over the
    gateway's environment with its session dropped (`without_session`: `DISPLAY`,
    `WAYLAND_DISPLAY`, `XAUTHORITY`, both bus addresses, the compositor sockets and
    every `XDG_*` name), then the overlay (`DISPLAY`, `XAUTHORITY` naming the apps'
    copy, `DBUS_SESSION_BUS_ADDRESS`, the checked `AT_SPI_BUS_ADDRESS`,
    `XDG_RUNTIME_DIR`, `XDG_SESSION_TYPE=x11`, `GSK_RENDERER=cairo`,
    `QT_LINUX_ACCESSIBILITY_ALWAYS_ON=1`), the pinned paths and
    `GSETTINGS_BACKEND=memory`.
- **Readers.** `read_line` waits with `poll`, so neither the pipe nor a watched pidfd
  is limited to descriptors below 1024 (the gateway raises its own limit far past
  that). A watched pidfd turning readable first, end of file, an answer longer than
  its bound or a passed deadline fails the start (`StartFailed`, a fixed phrase).
  `-displayfd` answers at most 8 bytes, digits and a newline, up to 65535.
- **The X requests it adds.** `x11_wire.admits_without_auth` connects through
  `connect_socket` (so the guard holds) and sends a setup with no cookie: Failed or
  Authenticate is `False`, a completed setup is `True`, and anything else raises. An
  X server that could not read its authority keeps running and lets every local
  client in, so a start whose server admits this setup fails before the display is
  published. `X11Connection.move_window` is a ConfigureWindow carrying only x and y
  (16-bit), so a placed window changes no size, border or stacking order and nothing
  about the pointer.
- **The group census** (`census`) is one `/proc` pass listing the processes a
  supervisor stands for: its process group, its session, and everything whose parent
  chain reaches it, because the accessibility registry re-parents to pid 1 but keeps
  the launcher's group and session. `strays` are the members whose group or session is
  not the supervisor's, which a group stop would not reach. A zombie (state `Z`, `X`
  or `x`) is left out, as the supervisor leaves it out of its group: it runs nothing
  and holds no file, and a PID 1 that does not reap keeps it for good. A pass that
  cannot list `/proc` or stops at its entry cap is unknown (`None`).

#### Who starts and stops it (`private_desktop`)

`private_desktop.get_shared()` is the one `Owner` of the gateway process.
`lifecycle_hooks.register(app)`, which both entrypoints call once and which also
registers the display hold's release, adds the private desktop's hooks on Linux only, and
they are in-memory wiring that never imports `private_desktop`: startup marks the process
as the gateway (`lifecycle_hooks.in_gateway()`) and adds the pre-exec stop, the keystone
save listener and the sandbox config subscription, each of which reaches an owner only
once one was made. The owner opens the leaf, records its identity and starts its thread
on its first use in the gateway (`Owner.ensure`, `request_start`, `availability`, or an
offer read where no desktop session is found), so a gateway that never uses the private
desktop makes no folder and no thread for it. In any other process, and once the gateway
stops (the pre-exec stop and the cleanup both end the mark first), no owner thread
starts. Only the owner's own thread starts, stops or changes the desktop; any other
thread posts a request or waits for an answer, and a read never raises.

- **Who starts it.** An owner action, a dispatch or the desktop check (`STARTERS`). A
  status read, a keystone save and the monitor never start it, and each may stop it.
  Requests made while a start is pending join that start, so calls at once make one.
  `ensure(deadline, trigger)` waits at most 10 s and past that answers that it is still
  starting.
- **The running predicate.** Each start, each save of `computer_use.json`
  (`enable_state.add_save_listener`), each change of `agent.sandbox` or
  `agent.sandbox_allow_unsandboxed_exec` (a live config subscription,
  `SANDBOX_CONFIG_PATHS`) and a monitor tick every 5 s read `wanted()`
  (Computer Use on and `virtual_desktop` strictly `true`) and
  `private_desktop_host.availability()` again, given the agent runtimes this gateway recorded
  (`session_pid_tracking.recorded_session_pids`; a ledger that cannot be read refuses as
  an unconfined session). Either failing stops the desktop. The tick also takes each
  helper's census, and a stray fails it.
- **The state it reports** (`Owner.status`) is never `off`, which is the saved key's
  alone (see "In Settings"). While `wanted()` fails and nothing runs it is `idle`,
  with "Computer Use is off." as its reason while Computer Use itself is off
  (`Ports.computer_use_on`), read at each status read and never kept: a start refused
  because nothing asks for it is kept as `idle` with no reason, so turning Computer
  Use on leaves no stale state, and the next call or the check starts it.
- **A start.** Any earlier start's folder whose lock it can take is removed, then a new
  `g<8 hex>/` is made through a descriptor of the leaf (`O_EXCL`, 0700) and locked before
  anything is put in it; the leaf is never removed or
  renamed, and one whose identity changed since the owner first ran refuses the start. Xvfb, the
  session bus and the launcher each run under their own process-group supervisor tied
  to the gateway (`spawn_supervised(..., parent_death=True, cwd="/")`). The supervisor
  runs as `python -I -S -c`, so no `.pth` file of the gateway's site folders runs outside
  the sandbox when a call starts the desktop, and its `python` is `/proc/self/exe`
  (`supervised_tree.supervisor_interpreter`): the program the gateway runs, never the
  path the gateway was started from, which in a virtual environment is that
  environment's `bin/python`, writable to the sandbox, so nothing put at that path runs
  as the supervisor, and no environment's `pyvenv.cfg`, writable too, names the
  standard library it reads. A Python runtime the account owns (a standalone or
  uv-managed one) keeps its standard library and shared library writable to the
  sandbox, as for every start of the gateway (`sandbox_tiers.install_root_targets_for`).
  Each one's main process is pinned by a pidfd opened between two reads of its `/proc`
  stat. Every pidfd the owner holds is opened by the supervisor's own opener
  (`_process_group_supervisor._pidfd_open`), the one the host check tries, so an interpreter without `os.pidfd_open` makes the raw
  call in both, and a host the check accepts can pin. The
  display gets its peer guard (the pinned Xvfb, while it runs), then the start check: a
  setup with no cookie is refused, the root visual is 24-bit TrueColor, XTEST is there,
  and the owner channel can be proved. The accessibility bus daemon must read the
  config the host check scanned, and the registry is started on the accessibility
  bus, the only one with its service folder. The desktop is published, and `start` recorded, only if
  the key is still on and the gateway is not stopping.
- **Whose folder it is** (`private_desktop_host.lock_folder`). The owner holds an
  exclusive `flock` on each start folder it keeps, taken without waiting through a
  close-on-exec descriptor of the folder itself (`platform_compat.try_acquire_lock`),
  from the moment it makes the folder until it has removed it. The kernel drops the lock
  when the gateway ends, `kill -9` included, and no program of the desktop holds it. A
  start removes an earlier folder only when it can take that lock and the name still
  names the folder it locked, so a second gateway on the same data home
  ([instances](instances.md)) never removes the folder of a desktop the first one runs
  or keeps stuck; a folder this owner kept is removed under the lock it already holds,
  and a folder whose lock cannot be taken is left as it is. A new folder it cannot lock
  (another start's sweep locked it first) is given up for a new name, three tries in all.
- **Removing a start's folder** (`_remove_folder`, at the next start and at a stop) goes
  through the leaf's descriptor and follows no link. An entry refused because an app
  left its folder without the owner's write bit (a Go module cache is 0555) gets that
  bit on its parent inside the start folder and is tried once more. What still stays is
  logged as a warning and left, and never stops a start.
- **A stop** first publishes its state (idle with its reason, or failed for a crash),
  so no call, status read or launch reads the desktop as running while it ends. It
  then unregisters the guard, closes every control pipe, waits each supervisor
  out for its grace plus 3 s (`STOP_EXTRA_SECS`), removes the folder through the leaf's
  descriptor and resets the shared index. A supervisor still there makes the desktop
  `stuck`, and so does one that exited while its group or session still has a process,
  or cannot be read (`census`): a supervisor ended by parent death or a signal takes
  only its own command, so what that command started can outlive it. A failed start
  ends its programs the same way. A stuck stop keeps the start folder, and its lock,
  which such a process may still use, and nothing starts while a session it recorded has members;
  the start after they empty removes it. The record is in memory, so a gateway that
  restarts removes an earlier folder at its first start. The owner never
  signals a process ([runtime-ownership](runtime-ownership.md)); an in-place restart
  stops it first (`pre_exec_stops`), and the gateway exiting closes every pipe.
- **Deaths.** A helper's supervisor or main process ending fails the desktop and a full
  stop runs. An app whose supervisor exits leaves it running; one ended by a signal
  fails it. Either way the owner takes that supervisor's census, and a session that
  still has a process, or cannot be read, is recorded as stuck, so the stop that
  follows ends `stuck` until it empties.
- **The latch.** Three starts in 10 minutes that no owner action began latch it, and
  only the owner's Start clears it; owner starts never count.
- **Apps.** `spawn_app(target, env)` runs on the owner thread. It refuses an `env` made
  for another start (`owns` compares `DISPLAY` and `XAUTHORITY`), a Flatpak or Snap
  target (`launch_linux.runs_own_sandbox`: either reaches the display and the bus by a
  socket path another program of this account could take; the program, `argv[0]` and
  the program an `env` wrapper runs are each judged by name and by a `/snap/` path, as
  Snap's exported entries run their `/snap/bin` link through `env`), a thirteenth
  app, and a
  display whose guarded connect fails, which also stops the desktop. A caller that
  waited 10 s withdraws its request, and a request the owner thread had not taken
  then never runs, so the call's "still starting" answer is true. The app runs in
  `<gen>/home` with `app_env` under its own tied supervisor, and the call returns the
  emptiest of four 1600 by 1000 cells for its first window. `session_env(base)` is
  *base* without its session plus the overlay while the desktop runs; nothing writes
  `os.environ`.
- **SEL.** One `computer_use.private_desktop` record for each `start`, `stop`, `crash`
  and `stuck`, naming its trigger and the start's folder token.
- **Against the real programs.** The last rows of
  `test_computer_use_private_desktop_wiring.py` run the owner with Xvfb, the session
  bus and the launcher, as a user other than root: a setup with the apps' cookie is
  accepted and one with none is refused, a stop leaves none of the programs and no
  start folder, and a process that owns a desktop and is killed with SIGKILL leaves
  none of its programs running, each shown by a bounded wait on its pidfd. A start in
  a second process on the same leaf leaves the first one's start folder whole, cookie
  copy, bus socket and home included, until that process is killed, and its next start
  then removes it. They skip
  where the required programs are missing; no CI job installs them yet.

#### What the drivers ask of it

- **The session.** While `wanted()`, `LinuxBackend._environ()` and
  `linux_session.setup_session_info()` use only `Owner.session_env(os.environ)`:
  `x11_discovery` is never called, so no other X server or bus of this account is
  adopted, and before a start the session names no display at all. An injected
  environment is used as it is.
- **The start a call makes.** `LinuxBackend.session_refusal_for_call()` calls
  `dispatch_refusal()` while the key is on: `ensure` with the dispatch trigger,
  answering `None` once the desktop runs, else the fixed text of its state (still
  starting, latched, stuck) or why it cannot start. The first dispatch after a stop
  of a start that a dispatch ran on answers the stopped text and starts nothing, so
  the agent learns its apps closed; the next one starts it. With the key off it
  answers `None`, as before. Only `tools._dispatch` asks it. The read,
  `LinuxBackend.session_refusal()`, answers from `Owner.status()` (`None` while the
  desktop runs, else its state's text or the not-started one, and the not-running text
  when the owner cannot be read), as the live view's own read does
  (`private_desktop.no_desktop_here`), so a poll never starts the desktop, never counts toward the three starts that latch it, and never takes the stop notice
  from the agent's next call. Only a gateway's owner starts its thread
  (`Ports.gateway`, `lifecycle_hooks.in_gateway`), so in
  any other process, such as `kirocrew computer call` and `apps`, the call is
  refused with "The private desktop belongs to the gateway; run this call through
  the gateway." and nothing starts there.
- **The offer.** `Owner.offer()` is open when no desktop session is found here and
  the host is not refused for good (`Availability.permanent`). No desktop means the
  environment's display and discovery both find none: classify's verdict is
  unsupported with kind `none`. That read is the native driver's: a display forwarded
  over the network (`localhost:10.0`) names no desktop it can use on this computer, so
  discovery then runs as if none were named; a local desktop with a problem is not
  offered. One read serves 30 s (`OFFER_CACHE_SECS`), on the owner's clock.
  `service.session_refusal(state)` returns the offer's text before the backend's own
  refusal while the key in that same keystone read is off
  (`private_desktop.offer_refusal`): "No screen is attached to this
  computer. The owner can start a private desktop in Settings > Computer Use.", or,
  with programs missing, that it needs programs the owner can install first. A
  keystone that holds `driver: upstream` from an older release is offered the private
  desktop like any other, since nothing reads that key.
- **Status.** When classify finds no desktop, `LinuxBackend.status()` asks
  `status_answer()`: supported while the key is on, in any state, with the state's
  text as the reason until it runs; supported while the offer is open, with its text;
  unsupported with the host's reason when no desktop is found and the host is refused
  for good; otherwise classify's verdict stands. It never starts anything.
- **Launches.** While the key is on, or when the owner `owns` the launch's
  environment, the app is started by `Owner.spawn_app` instead of a detached spawn,
  so its refusals (not running, an earlier start) are the launch's answer and
  nothing starts detached, and once `run_launch` finds the app's first window it is moved to the cell
  the owner named (`move_window`, x and y only); a move that fails leaves the window
  where it opened and the launch a success.
- **The AT-SPI client** is reopened when the owner's start number
  (`Owner.start_number`) differs from the one it was opened on, so a client of a bus
  that ended is never reused.
- **What the model reads.** The computer-use skill's `references/linux.md` says what
  the private desktop is and that only the owner starts and stops it, and
  `references/refusals.md` quotes each answer a call can get from it (the offer, still
  starting, stopped, latched, stuck, the 12-app cap, Flatpak and Snap, an earlier start,
  Kiro Crew stopping, the gateway-only text) with the model's next step;
  `test_the_skill_quotes_every_answer_a_call_gets_from_the_private_desktop` holds each
  quote to the constant it names.
- **The desktop check.** The private desktop's `check_identity` names nothing only a
  running desktop can say, so setup names it while the desktop waits too: no display
  number, which may change with each start, and no X server vendor, which the Xvfb
  file fixes. It is `private=1`, the screen, the Xvfb file's
  `(st_dev, st_ino, st_size, st_mtime_ns)` and the uid
  (`private_desktop.check_identity`). A passed check holds across starts and lapses
  when Xvfb is replaced. While the key is on, `verify` starts the desktop first
  (`ensure` with the verify trigger, at most 10 s), and an empty desktop fails the
  check with its own text, "Nothing is open on the private desktop yet. Ask the agent
  to open an app, then run the check." (problem `private_desktop_no_apps`), never a
  pass. When the listing could not read every app, its note follows that text, as it
  follows any check's, and the problem is `verify_failed`: an app may be open there.
  The start's own checks gate only the start.

#### In Settings (`private_desktop_setup`)

- **The block.** On a Linux gateway the setup document carries `private_desktop`:
  `offered` (the owner can press Start now), `state` (`off` exactly while the key is
  off, set by `view` alone; else the owner's, never `off`: `unavailable`, `idle`,
  `starting`, `running`, `failed`, `latched`, `stuck`), `display` and `size` while it
  runs, `missing` (at most 6 programs), `install_hint`, `apps` (the count), `reason`
  and `restart`, the restart the host check's refusal waits on
  (`private_desktop_setup.RESTART_GATEWAY`): `gateway` for `unconfined_session` and
  `folder_changed`, else `""`. Both name one verdict: while the host check refuses,
  `reason` is that refusal's, so the line beside Restart Kiro Crew is the refusal the
  restart clears and never what an earlier stop was for; only while it does not refuse
  is `reason`, with the key on, the owner's own (a failed start's, a stop's, three
  stops), else the host check's. There is no block off
  Linux, in a process that is not the gateway (the CLI; `private_desktop.gateway_owner()`
  is `None` there), or while the key is off on a computer where a desktop session the
  native driver can use is found. With the
  key off the block reads the offer again on every status read
  (`Owner.offer(fresh=True)`), so Check again sees
  programs installed a moment ago; with the key on it never looks for a desktop and
  reads only the owner's state and `Owner.availability()`.
- **The state.** Until the desktop runs, the block decides the
  document's state over the steps `verify`, `ready`: the offer is `not_configured`
  with "Start the private desktop."; missing programs are `error`
  (`private_desktop_missing`) with the install hint as the next step; a host refused
  for good is `unsupported` (`private_desktop_unavailable`, the one that cannot be
  recovered here), whose message is its reason except for a Linux too old (an
  accessibility bus launcher that keeps its bus outside the folder, or no pidfd),
  which Settings shows as "This Linux version is too old for a private desktop."
  (`TEXT_TOO_OLD`, `private_desktop_setup.shown_reason`, which a refused Start's text
  follows too) while the reason stays the `user_action` and the block's `reason`; a refusal that can clear, and a failed start, are `error`
  (`private_desktop_failed`); latched is `private_desktop_crash_loop` and stuck is
  `private_desktop_stuck`; idle is `not_configured` with the state's text, since the
  next call or the check starts it, unless a check on this version passed for the
  private desktop's identity (`setup._native_check` names it by
  `private_desktop_setup.check_identity` while no session does), which holds across
  starts: idle is then `ready` with the same text, and an earlier failed check is not
  shown again. Starting is `not_configured` with no next step,
  and the page reads the document again until it ends: the owner reports starting
  from the moment a start is asked for, before its thread takes it, and a start that
  raises ends `failed`. Each problem says one next step:
  a reason that names its own (a host refused for good, a refusal that can clear,
  stuck) is also the `user_action`; stuck's is its own text (`TEXT_STUCK`) even while
  the host check refuses, since its view offers the restart that text names; latched
  names its state alone as the message,
  "The private desktop stopped three times in ten minutes and no longer starts by
  itself." (`TEXT_LATCHED_STOPS`, without the agent's pointer to Settings), and leaves
  the step to the Start beside it
  (`user_action` "Start the private desktop."); a desktop that runs while the session check refuses
  it is `private_desktop_failed` with its own reason (`ERR_SESSION_FAILED`), since the
  session's reason advises a desktop session, and that reason stays in `limitations`. The organization's policy answers
  before the block. The keystone enable answers once the key is on (`disabled`, Turn
  on Computer Use); while the key is off, the offer and the host check's refusals come
  first and Turn on comes after Start, as a missing desktop comes before it on native
  Linux. While a desktop check runs, a document the block decides is `validating` with
  the verify step current instead, so the dialog shows the check and offers no Start
  until it ends. Once it runs, the desktop check decides as on any desktop, and `ready`
  needs a passed check for the private desktop's identity. The offer, every problem
  (a host refused for good included) and a desktop that waits or starts sit on
  `verify` (current, or failed for a problem), the step a start leaves current, so
  the steps never go back after Start and every problem marks the same step.
- **Start and Stop.** `start_private_desktop` and `stop_private_desktop` are setup
  actions, refused for an app token and a non-owner like every other one and audited
  under `computer_use.setup_action`. Start reads the offer again and refuses unless no
  desktop session is found and the host check passes; then one keystone save writes
  `{virtual_desktop: true}`, keeping every other key (a `driver` key an older release
  wrote included), and the owner is asked for a start with the owner trigger, which
  also clears a latch. While the key is already on it only asks for that start. During
  a running check it writes nothing and answers the document as it is, which is the
  check's. Stop writes `virtual_desktop: false` and runs under the
  organization's policy as `reset` does; the owner's save listener then
  stops the desktop. A keystone that cannot be read is never overwritten
  (`keystone_unreadable`). While a hand edit of `computer_use.json` is pending, both are
  refused with the shared pending-edit sentence (`PendingEditBlocksSave`) and write
  nothing, as every other save of that file is, so the desktop keeps running until the
  owner applies or discards the edit. A refusal, or a save that fails, replaces only
  the text of a problem the private desktop decided (`OUTCOME_PROBLEMS`) and keeps its
  code; over any other document it is `action_failed` (`keystone_unreadable` for that
  file). That text is the whole answer, its next step included, so the document then
  carries no `user_action`.
- **The page.** The dialog gives the offer and the five problems above their own view
  (in `ComputerUseSetupDialog.tsx`), never the error view, whose Reset cannot start the
  desktop, and the offer keeps that view under a refused Start's problem. Its copy follows the setup copy rule (short titles and buttons, no text
  explaining a button): the offer is the title "Start a private desktop", with what
  it is in the title's tip ("A hidden screen on this computer where the agent opens
  apps."), one line, the consequence, that only this computer account can reach it
  and that the apps the agent opens there can use this account's files and network
  until the owner turns off Private desktop in Settings › Computer Use, which names
  the way back, the card's switch and where it is, by the labels the page shows,
  inside that one sentence rather than in a line or tip of its own, and Start private
  desktop. Every catalog's line names its own Settings, Computer Use tab and switch
  labels (`ComputerUsePrivateDesktop.test.tsx`).
  The dialog opens on that title, not on the tip's glyph, so the tip stays closed
  until it is asked for. Each problem has a short title over the document's own reason (missing programs "Install the missing programs", stuck
  "Restart Kiro Crew"; latched shares a failed start's "Private desktop is not running",
  since its reason already leads with Start again). The dialog never adds the
  document's `user_action` (`problemText`), so missing programs show the block's
  `install_hint` under the reason that names them.
  A Linux too old shows that one plain line and no tip: what is too old (the
  launcher's path, the kernel feature) stays the document's `user_action` and the
  block's `reason`, for support, and is not shown.
  Missing programs and a refusal with the key off have Check again, a host refused
  for good has Close, and a failed start with the key on and latched have Start
  alone: a stopped desktop stays stopped until Start, which checks the host itself,
  so a read would show the same view. A `private_desktop_failed` whose block names a
  `restart` (`gateway`) offers, before that action, the restart its reason asks for:
  the same Restart Kiro Crew a stuck desktop has, a route the dashboard already
  serves. It is never the chat sessions' Apply & Restart, which leaves the gateway's
  shared background runtime running. The restart is then the one primary, and Start
  beside it is not: Start is refused again until the restart ran. Stuck has the
  restart its title names, the
  About tab's two-step `RestartGatewayButton` posting `POST /api/restart`, beside
  Check again, since it also clears once its programs end; a restart that fails says
  so on the dialog's error line.
  An empty private desktop keeps the error view, whose Run check posts `verify`.
  Wherever the document carries the block, key on or off, the card shows the
  setting's own switch, "Private desktop", at the saved setting. With the key on, the
  state is its line: "Running." while it runs, "Starts on the agent's next Computer
  Use action." while it waits, "Starting." while it starts, and "On, but not
  running." for a desktop that failed, stopped three times, could not stop its
  programs or cannot run here, with the cause in the card's problem line under the
  row (a failed start's reason, three stops, a program that did not stop). While
  Computer Use is off (the document `disabled`), a waiting desktop reads "Starts once
  Computer Use is on.", since no call can start it until then, and so does a start
  the owner took just before, which it stops rather than runs (`Owner.status` reports
  idle with Computer Use off unless a desktop is still set up); neither is a fault,
  so neither reads as one. The switch stays on, so the owner can still switch it off
  there. With the
  key off the row has no line and the switch no `aria-describedby`, since the switch
  already says off.
  Switching it on posts nothing: it opens the setup dialog (`onOpenSetup`) on the
  private desktop's own view, where the consequence line sits above Start, and the
  switch stays off until a Start goes through and the shared document reads on.
  Switching it off posts `stop_private_desktop` in every state, which closes the apps
  of a running desktop and cancels a start; the switch holds (`busy`) until that
  answers, and the document it answers with is what the card shows next, so a refused
  stop keeps the switch on, and a stop that went through leaves the row, off. Off, the
  switch turns on only where the block offers Start (`offered`) and the
  organization's policy does not lock Computer Use. Settings search finds the row as
  `computer-use.private-desktop` (`ComputerUseSetupStatus.tsx` in `PANEL_TAB_MAP`),
  which opens the Computer Use tab, where the row is drawn only on such a host.
  While it starts (`privateDesktopStarting`), the card
  shows no Continue setup and no Run check, so the switch is the only control that
  acts on the private desktop. The
  dialog's verify view then offers no Run check, only Check again once the wait
  outlasts its bound, and its private desktop view offers Check again in place of
  Start, so nothing races the start that runs. The
  private desktop's starting and stuck states change with no user action, so while
  one holds both the dialog and the card read the document again on the dialog's
  bound (`privateDesktopPollInterval`): every 2 s for at most 2 minutes from when
  that state began, after which the dialog says it is taking longer than expected
  and the card stops reading; latched never ends on its own and is not read again. Where
  the private desktop stands in for the session (its block, not running yet, not
  refused for good), the card's diagnostics list no limitation, so nothing says to
  start Kiro Crew inside a desktop session.
  With the key off there is a block only where no desktop session is found, a display
  forwarded over the network included, whose session still reads `x11`; with the key
  on the session is the private desktop's own once it runs. A host refused for good
  and a running private desktop list them.

### Setup: the setup document and the first-use dialog

`GET /api/computer-use/setup` returns the setup document; `POST` with
`{"action": "verify" | "reset" | "start_private_desktop" | "stop_private_desktop"}`
runs one step and returns the document that step left behind. Any other action,
such as an older release's `install`, `restart_driver` or `use_builtin_driver` from
a stale tab or a script, is `400 unknown_action`, audited as denied, and runs
nothing; `setup.run_setup_action` called directly answers the document with an
`action_failed` problem ("unknown setup action"). The work is `kiro_crew.computer_use.setup`
(`get_setup_status()`, `run_setup_action(action)`); the handler owns only three
things:

- **Who.** An app token is refused `403 dashboard_user_required` before anything
  else (the PUT's order), then a non-owner gets the shared `owner_only` refusal.
  The POST is a mutating method, so the dashboard CSRF barrier applies to it like
  every other one; it is not in `CSRF_EXEMPT_EXACT_METHODS`.
- **How long.** Each call runs on a bounded pool under a deadline
  (`STATUS_TIMEOUT_SECS`, `ACTION_TIMEOUT_SECS`). `verify`, the desktop check,
  reads the desktop through a driver, so it runs on computer use's own dispatch
  pool through `run_dispatch` (see Threading), and once Kiro Crew is stopping it
  starts none: the answer is `temporarily_unavailable` with the problem
  `action_failed` and `STOPPING_TEXT` ("Kiro Crew is stopping, so the desktop
  check was not started ..."), and nothing is checked or recorded. Every other
  call runs on the bounded subprocess pool. Past an action's deadline the
  response is the current status (a check that outlasts its 25 s reads
  `validating`, and the dialog polls from there). A pool thread cannot be
  cancelled, so the handler keeps the running action in one slot and a second
  POST while it runs reads status instead of starting another check. The keystone
  actions (the private desktop's Start and Stop) run under the shared config lock
  and are awaited to the end. Start and Stop only save and post
  to the owner, so they take no slot: a running action never holds Stop back, and a
  Start during a running check gets the setup module's answer for that. A wedged
  status read becomes `temporarily_unavailable`.
- **What leaves.** `shape_document` keeps only the documented keys, maps every
  enumeration outside its vocabulary to a neutral value (an invented `state`
  becomes `error`), whitespace-collapses and caps every string, and keeps a step
  as its `id` and `status` only. The session leaves as `kind`, `detail` and
  `cause` (a key of `session_macos.CAUSE_TEXT`, else `""`). The `private_desktop`
  block, present only when the setup module sent one, keeps its nine fields: its
  `state` within the owner's vocabulary, `display` only as `:<digits>`, `size` only
  as `<digits>x<digits>`, `missing` at most 6 names of at most 32 characters,
  `install_hint` at most 300 characters, `apps` an integer from 0 to 12, `offered`
  true only for a JSON `true`, and `restart` within `""` and `gateway`. A raised exception, including a missing setup module, becomes a
  shaped `error` document whose sentence is the handler's own, never the
  exception text.

**The document is smaller than an older release's.** Its states are
`setup.STATES`: `disabled`, `not_configured`, `validating`, `ready`,
`temporarily_unavailable`, `unsupported` and `error`. `driver` is `{kind, installed}`
with `kind` `native` or `none`, and the steps are `verify` and `ready`. It carries
no `blocked`, no `progress`, no `choice`, no `driver.version` and no
`driver.healthy`, and the handler's vocabularies (`SETUP_STATES`, `_DRIVER_KINDS`,
`_STEP_IDS`, `_PROBLEM_CODES`) hold only these values, so a value an older setup
module sent leaves as the neutral one.

**Failure reasons travel in `problem`, never in `limitations`.** Every state in `setup.FAILURE_STATES`
(`temporarily_unavailable`, `unsupported`, `error`) carries
`problem: {code, message, recoverable}`; every other state carries
`problem: null`. `code` is one of `setup.PROBLEM_CODES` (the handler allowlists
the same set and pins it with a parity test), `message` is the specific reason
(the check's detail, the session limit that blocks it) or, without one, the
state's sentence, and `recoverable`
is false only where no action here can help (no native driver, no desktop
driver for this OS, a session the driver cannot use, a host the private desktop is
refused on for good). `user_action` stays the
next step. `limitations` holds standing platform limits only (no uinput), and a
session limit that is itself the failure is moved out of it so it is shown once. The card and the dialog render the problem's own
reason through `ErrorNotice` (`problemText`); neither renders `user_action`, the
next step `kirocrew computer setup` and the agent read, because each view's
heading and buttons already say it.
Native Linux walks `verify`, `ready` (its desktop check, see below), and its
session comes from `linux_session.setup_session_info`: once the bus answers, a
plain X11 session (route `x`) lists `LIMIT_FOREGROUND_INPUT` when its server has
XTEST, saying that keys go to the focused window and so move keyboard focus into
the app, and that a model-named `global` click or drag moves the real pointer,
and `LIMIT_NO_XTEST` in its place when it has none; a
Wayland session with no `DISPLAY` (route `wa`) is supported with `observe_tree`
alone and `R_WAYLAND` as its limitation, and Xwayland or a Wayland session with a
local `DISPLAY` (route `wx`) is supported with `observe_tree` alone and
`R_WAYLAND_DISPLAY` under W, or `R_XWAYLAND` under XW alone, as its limitation; a
network or socket path `DISPLAY`
with or without W reads `unsupported` (`unsupported_session`) with every capability
false, a missing
`DISPLAY` with no Wayland signal or a malformed one reads
`temporarily_unavailable` (`no_desktop_session`), and the document shows
`linux_session.capabilities` as they are.

The setup document carries no grant readings at all: the native macOS driver's
walk is `verify`, `ready` (see below), and nothing in the setup read calls
`permissions.probe()` in the gateway, where a ctypes fault cannot be caught. The
Settings card's two advisory grant rows, the responsible-app line and the
**Open System Settings** button read the config payload's `permissions` (the out-of-process probe of
`GET /api/computer-use/config`), and so do the card's Needs permission badge and the
dialog's permission steps (below);
on macOS the panel's config query re-polls that probe every 5 s, never starting a
poll read while one is in flight, while either grant reads anything but `granted` or
`unsupported`, so a grant made in System Settings shows on its row without a
reload. `unknown` (a probe that timed out or could not run) is retried, not
final. The poll stops after 3 minutes, and each **Open System Settings** click starts
those 3 minutes again without a read of its own. Windows and Linux never poll:
the Windows probe answers `granted`, `unsupported`, or `unknown` after a
timeout, and a retried `unknown` would spawn a probe child every 5 s for
nothing. Nor does a Mac whose payload says `supported: false`: that view shows
no grant row, and a Mac whose frameworks did not load reads `unknown` on every
probe (`ComputerUsePanel.poll.test.tsx`). `kirocrew computer setup` prints the same
document, so it has no `permissions` key either; `kirocrew computer doctor`
keeps its own report.
The panel's **More** section adds one sentence under its shared paragraph on
Windows and Linux, about the built-in driver. On Windows a key press takes the
keyboard focus, a click at a point presses the control under it or is refused,
and the real cursor moves only for a click or drag the agent names as a
real-cursor one. On Linux one short line says the agent's key presses take the
keyboard focus; the guide explains the rest (`ComputerUsePanel.test.tsx`).
Check again in the dialog re-reads the document (every read re-detects the
session and the driver). After a desktop check that did not pass (`verify_failed`,
`verify_waiting`, or `private_desktop_no_apps` on an empty private desktop,
`retriesCheck`) the same button posts `verify` and is named Run check, so one action
keeps one name.

None of the actions turns the feature on. The intro's Turn on Computer Use is the existing
keystone PUT (`{"enabled": true}`), and `ready` is the setup module's verdict.
On the built-in Linux and macOS drivers it requires both the keystone and a passed
desktop check.

**On the built-in Linux driver `ready` means a passed desktop check for this
desktop on this version of Kiro Crew.** There `verify` runs
`desktop_check.run` over the shared backend and the keystone's
`load_policy_config()`, and `check_record` keeps the outcome:

- The check lists the apps with a window (`list_apps`) and takes, in the
  listing's order, the first `MAX_CHECK_WINDOWS` (4) that `policy.check_app`
  permits (`pick_targets`), so an app the floor or the operator's lists deny,
  and Kiro Crew's own window (the self-window rule, `dashboard.bot_name`
  included), are skipped, and on routes `wa` and `wx` a desktop shell is never
  listed. It hands `check_app` the same identity check a tool call does, built
  from the backend's `verify_anchor`, so an `allowed_apps` entry that matched by
  name counts only when the driver vouches for the window. It reads them in turn,
  and the first whose tree reads with at least one control decides the check: a
  window with no tree, or an empty one, says nothing about the desktop (an X client
  with no accessibility bridge, such as Tk, Java, Wine or `xeyes`, publishes none),
  so the next one is read, and when none of them reads the first one's failure is
  the outcome. Each read is one bounded `snapshot`, so the cap bounds the check's
  time. It reads a window's
  tree with one `snapshot` that also asks for the capture at
  `MIN_SCREENSHOT_MAX_PX`, runs `floors.harden_snapshot` over it as for an agent's
  read, and only measures the capture: an encoded image with both sides above
  zero, which the driver's blank-frame gate (`OMITTED_BLANK_FRAME`) already
  refused when the frame had no distinct pixels.
  The image is never stored or returned, nothing is clicked, typed or pointed at,
  and the record is the only file written. A session whose `capabilities` claim no
  `screenshot` (routes `wa` and `wx`) asks for no capture (`capture=False`,
  `TREE_REQUEST`): the check passes on the tree, so a window the capture floor
  would withhold (a password field, a truncated tree) does not fail it there, and
  its detail says no capture was taken; a driver that answers a requested capture
  with `no_capture_route` counts the same. A listing that failed, no permitted
  window, no readable tree among the windows read, and every other capture that
  brought no image on the window that decided fail it, with a detail naming which (`CAPTURE_REASONS` names each
  `OMITTED_*` code `x11_capture` and `capture_macos` stamp and each floor that withheld
  the image; a code only the Windows capture stamps never reaches the check). On route `x` the
  listing runs from the top of the stack, and a window another one covers, Kiro
  Crew's own included, fails as `OMITTED_OBSCURED`. The app's name and the driver's own
  sentence pass `policy.redact_result` (the sentence is also capped at
  `MAX_REASON_CHARS`, ending in `check_record.CUT_MARK` when cut) before a detail
  repeats them. When no window decided, the detail also says when windows were
  listed past the ones read (`NOTE_MORE_WINDOWS`), and a listing's own note
  (`_NOTE_WINDOWS_CUT`) follows both a failure and an empty pick, with the
  failure shortened so the note fits the record.
- The record is `<data-home>/computer-use/desktop-check.json` in the
  `computer-use` leaf (`check_record.LEAF`, `check_record.leaf_dir`), which is
  READONLY in the agent's sandbox
  ([The `computer-use` leaf in the sandbox](#the-computer-use-leaf-in-the-sandbox)),
  so the agent can read it and cannot write a pass. It is a bounded map (`MAX_ENTRIES`, 8; past it the oldest entry is
  dropped), each entry keyed by the platform's identity and Kiro Crew's version
  (`kiro_crew.__version__`) and holding `passed`, the time and a short `detail`
  (`MAX_DETAIL_CHARS`; a longer one is cut and ends in `CUT_MARK`). An entry
  recorded before its check ended also holds `"waiting": true` (stored only then;
  a non-boolean value makes the entry malformed). The identity is
  `SessionInfo.check_identity`, which `linux_session.setup_session_info` fills for a
  supported session (`_check_identity`) with the route, the X server's vendor, the
  display, the uid, `WAYLAND_DISPLAY`, the program name of the compositor listening
  on that socket and `XDG_CURRENT_DESKTOP`, each `""` where the session has none and
  each cut to `MAX_FIELD_CHARS` by `check_record`; `desktop_session.detect_macos`
  fills it for a supported session with `macos_check_identity()` (see the macOS
  check below); Windows supplies none.
  Each field names which desktop, never which run of it (no pid, socket inode,
  cookie or path that changes per login), so the same desktop after a new login or a
  compositor restart keeps its check. The compositor's name is the kernel's name for
  the listener (`/proc/<pid>/comm`, read bounded by `desktop_peer.MAX_COMM_BYTES`),
  which shows for a compositor whose executable link the kernel hides, such as one
  installed with `cap_sys_nice`. It names the process that listens on the socket,
  so on Plasma it is `kwin_wayland_wr`, the kernel's 15-character cut of
  `kwin_wayland_wrapper`, which holds the socket for `kwin_wayland`.
  The socket is `WAYLAND_DISPLAY` joined under `XDG_RUNTIME_DIR` with `posixpath`
  on every host (`x11_discovery` joins the user manager's name the same way), so a
  host whose path rules differ, as Windows' do, names the same socket and computes
  the same document. `desktop_peer.wayland_compositor` connects to the
  socket by the classify deadline, sends no byte, and reads the name inside the pin
  `unix_listener.namespace_relation` places the listener with (its `inside`
  callback), so never by the pid number alone; a listener in a place `desktop_peer`
  does not use has no name. An Xwayland server reports one vendor under every
  compositor, so on routes `wa` and `wx` the compositor's name is what tells two
  Wayland desktops apart, and where it is not read (no `WAYLAND_DISPLAY`, a name that
  resolves to no absolute path, a socket that accepts no connection, a listener that
  cannot be placed or whose name cannot be read) the identity is `()`, which no
  record matches: the session's limitations end with
  `linux_session.LIMIT_UNNAMED_DESKTOP`, and `verify` runs no check and records
  nothing. `build_status` reports such a supported Linux session as `error`, with `verify`
  failed and the problem `unnamed_desktop` (recoverable) whose message and
  `user_action` are that limitation, ahead of the keystone, a check in flight and any
  record it is handed. So setup never says `ready` there, never asks for the check,
  and neither the dialog nor the card offers Run check: the dialog's error view
  offers Check again, which re-reads the session. Computer use itself works the same,
  since no tool reads the record. Route `x` has no compositor; with no `XDG_CURRENT_DESKTOP`
  (a bare window manager, a plain Xvfb) its desktop is the X server's vendor, the
  display and the uid.
  It is written atomically (a temp file, then a replace) and read through
  `bounded_read` (`MAX_RECORD_BYTES`); a missing, unreadable, corrupt or oversized
  file, and any malformed entry, reads as no record.
- `build_status` gets the record for the current identity and version (`check`).
  A supported session with no identity is `error` (`unnamed_desktop`, above). With
  no record the state is `not_configured` with `verify` current ("Run the desktop
  check."); while the check runs it is `validating`; a failed one is `error` with
  `verify` failed and the problem `verify_failed` carrying the detail (or
  `verify_waiting` for an entry recorded `waiting`, below); a passed one
  goes on to the keystone (`disabled` with `ready` current while it is off,
  otherwise `ready`). A record for another desktop or
  another version does not count, so a new display, X server, route, user, Wayland
  socket name, compositor or `XDG_CURRENT_DESKTOP`, or an upgrade of Kiro Crew, asks
  for the check again. A record whose identity names only the route, vendor, display
  and uid matches no desktop.
- `reset` forgets the record and nothing else (`check_record.forget`), so setup
  asks for the check again. It stays allowed while the organization's policy keeps
  Computer Use off. A check that did not pass is replaced by the next one, so the dialog's error view
  offers Reset only on a document that names no driver (`driver.kind` `none`), and
  on the built-in driver it offers Run check, which posts `verify`.
  A macOS check still waiting on a question macOS shows then records nothing when it
  ends (`_MacosCheck.dropped`), unless the owner presses Run check again meanwhile.

**On the built-in macOS driver `ready` means a passed desktop check for this
install on this version of Kiro Crew.** `verify` runs the same `desktop_check.run`,
with three differences, all in `setup._macos_verify`:

- **The capture is measured in memory.** The macOS backend's `snapshot` spools its
  frame to a file (`persist_jpeg`), so the check passes
  `measure=capture_macos.measure_snapshot_image`: `desktop_check` asks the driver
  for the tree alone (`TREE_REQUEST`), runs `floors.harden_snapshot`, and only then
  hands the snapshot to the callable, which applies `floors.screenshot_permitted`
  and encodes the one window at `MIN_SCREENSHOT_MAX_PX` through
  `capture_window_frame`, the same re-checked in-memory capture an agent's screenshot
  and the owner's live stream take (`capture_identity`, then
  `_encode_window` with the blank-frame check). So a blank frame fails the check
  as `OMITTED_BLANK_FRAME` and a window that changed across the capture as
  `OMITTED_WINDOW_CHANGED`, each named in the detail (`CAPTURE_REASONS`).
  The frame stays in memory and is only measured; nothing is spooled. A callable
  that raises counts as `OMITTED_CAPTURE_FAILED`, and with no capture route
  (`capture=False`) it is never called.
- **The identity is the install and its holder.** macOS grants belong to the app it
  holds responsible, so `desktop_session.macos_check_identity()` keys the record by
  whether the desktop app hosts the gateway (`hosted_by_desktop()`, the
  `KIROCREW_DESKTOP_GATEWAY` flag), the interpreter's real path
  (`realpath(sys.executable)`), the macOS major version, and the holder:
  `permissions.holder_identity(os.getpid())` as `holder` and `holder_path`. That is
  the record and the first rules `responsible_app` reads, without the reads that only
  choose its words (the parent, the process-table pass), so a status read pays two
  libproc reads for it: `self` with no path, `app` with the bundle's path, `program`
  with the executable's path, or `unknown` with no path when macOS names no holder
  (no record, an unreadable holder, any failure). A gateway started from a terminal,
  the same install under another terminal, an editor's terminal or as a service macOS
  holds responsible for itself (`self`), another app copy or a macOS upgrade asks for
  the check again, so a pass recorded while Terminal held the grants never makes setup
  Ready under iTerm. `unknown` is its own value: it never matches a pass recorded under
  a named holder or `self`, and a pass recorded under it counts only while macOS still
  names none (a macOS without the lookup reads `unknown` every time). An entry
  recorded before the holder was part of the identity has three fields, so it never
  matches and the check is asked for again. Every writer and reader builds it the same
  way: `_macos_verify` records under the session `detect_macos()` reads at the click,
  and `_native_check` looks up under the session the status read detects, both through
  `macos_check_identity()`; `kirocrew computer doctor` reads no record. Only a
  supported session carries it; a refused one (`session_macos.refusal_cause`) records
  nothing.
- **The check is bounded.** On macOS 15 and later a direct capture can make macOS
  ask whether the responsible app may capture the screen, and the capture waits
  for the answer. The check runs on its own daemon worker
  (`cu-macos-desktop-check`), and the action waits `MACOS_CHECK_TIMEOUT_SECS` (20 s,
  under the handler's 25 s `verify` deadline). Past it the action records
  `ERR_MACOS_CHECK_TIMED_OUT` with `waiting`, so the card leaves Validating with the
  problem `verify_waiting`, not `verify_failed`: the grants may be on, and the way
  on is to answer macOS, then run the check. The worker records its own outcome
  when it ends, however late, so a late answer replaces the timeout and its
  `waiting`; both writes run under one lock, and
  the timeout is written only when the worker has not finished, so it never
  overwrites the worker's outcome. A click while the earlier worker still waits
  starts no second check and records `ERR_MACOS_CHECK_STILL_WAITING`, also with
  `waiting` (so `verify_waiting`), under that
  worker's lock and only while it has not finished, so a click after its outcome
  is in starts a new check, even while its thread is still ending. A record the
  worker could not write, when it finished in time, is the action's failure
  (`action_failed`).

The check runs only on the owner's `verify` POST; a status read never captures,
so a macOS question appears only after that click. On the built-in macOS driver
the verify view adds one line (`verify_allow_macos`): stay at the Mac and choose
Allow if macOS asks. A check on the built-in macOS driver that did not pass reads
as one step (`checkFailedKey`). A failed one (`verify_failed`) is
`verify_failed_macos`, which names what the check needs: open a window in another
app for the check to read, then run the check. A grant that still reads missing
shows as its own step, so the line names no grant. It names no app: the check reads whichever permitted app has a window,
and an operator's allowed apps can leave out any one app. One that had not ended
(`verify_waiting`) is `verify_waiting_macos`: answer the question macOS shows, then
run the check. A waiting check is no grant step, whatever the probe reads (see the
permission steps below). That line replaces the check's own
reason in the dialog's `ErrorNotice` and in the card's notice; the reason itself,
which names the app and what the check found, stays in the card's folded
Diagnostics list (`diag_problem`), and the agent and the CLI read it unchanged.

**The built-in Windows driver runs no desktop check yet, and setup never claims
one.** There `ready` means only that the keystone is on and the desktop session is
supported. So:

- its walk keeps the `verify` id with the status `not_applicable` in
  every outcome (`ready` and `disabled` included), and the `ready` pass in
  `build_status` never marks a `not_applicable` step done;
- a native failure (no built-in driver on this OS, no desktop session, a session
  it cannot use) marks `ready` failed, on Linux too;
- `verify` on Windows runs nothing and returns the document. The card offers no
  Run check on Windows, and the dialog's rail hides a `not_applicable` step, so the
  Windows rail shows Ready alone.

The UI is three pieces under `website/src/pages/settings/`:

- `computerUseSetup.ts`, pure: `grantStep(doc, permissions, screenRecordingTurnedOn)`
  is the one readiness derivation for the macOS grants. On the built-in macOS
  driver at its desktop check (`not_configured` with `verify` current, or a
  `verify_failed` error: no check runs and none passed), a grant that reads
  `missing` is the step, Accessibility before Screen Recording. A plain Ready is
  never a step: a passed check proves the grants for this install, and the probe's
  reading is advisory (a grant can read `missing` and still work), so after a pass
  the badge reads Ready and the dialog shows Ready whatever the reading. At the
  check only, a Screen Recording grant the dialog saw turn from `missing` to
  `granted` gives the `restart` step, because macOS applies that grant only to an
  app started after it. `watchScreenRecording` keeps that observation for one
  gateway: a new start time after a known one clears it and records the config
  query's `dataUpdatedAt` at that moment, and only a reading that arrived later can
  read `missing` for it again, so a reading from before the restart, cached or
  handed out again, never asks for a second one (`sawScreenRecordingTurnOn` is the
  cue `grantStep` takes). `unknown` and `unsupported` are never a step. `viewFor(doc,
  permissions, screenRecordingTurnedOn)` shows the `permission` view for any step
  and `readinessFor(doc, permissions)` reads Needs permission for the same call
  without the dialog's observation, so the badge and the view cannot disagree
  (`computerUseSetup.test.ts` pins it over every state and reading); the restart
  step is the dialog's alone, and the badge reads Needs setup there.
  `viewFor` otherwise maps every contract state to one
  view (Session 0 and a missing desktop on macOS, Windows or Linux, both reported
  as `temporarily_unavailable`, get their own views; the no-desktop view's body
  replaces the backend's sentence in the problem notice on macOS, by
  `session.cause` (`MAC_NO_DESKTOP_BODY`, one catalog body per cause; with no cause
  the notice carries the sentence), and on Windows, with one catalog body; on Linux
  the notice is the body, because its sentence names the cause (no `DISPLAY`, the
  accessibility bus off). The Session 0 view's heading is the
  fix, so its notice is not shown; one line names the session kind;
  `unsupported` always reads as unsupported),
  `readinessFor(doc, permissions)` derives the card's badge, `runsDesktopCheck(doc)`
  says whether the driver has a desktop check to run (the built-in Linux and macOS
  drivers), `stepsFor` keeps only the `verify` and `ready` steps, so a step an older
  gateway sends is not shown, and falls back to the walk when the document carries
  none (verify, ready on Linux and macOS, and ready alone on Windows, where there is
  no desktop check yet; no walk has an install or a permission step),
  `setupPollInterval` / `waitExpired` bound every wait,
  `privateDesktopAsks(doc)` sends the private desktop's offer and its problems to
  their own view before the state decides (the offer is a `not_configured` document
  with the key off, the one the backend answers with Start), `waitingState(doc)` and
  `privateDesktopPollInterval` add its starting and stuck states to those waits,
  `grantPollInterval` bounds
  the dialog's grant re-read (`GRANT_POLL_MS` and `GRANT_POLL_MAX_MS`, pinned equal
  to the card's poll), and `openSystemSettings` is the only opener of the two panes
  (used by the card and the dialog).
- `ComputerUseSetupDialog.tsx`: the progressive dialog. Progress is the server's
  document, so closing it loses nothing and reopening lands on the same step,
  except the restart step below, which only the open dialog knows of: reopened,
  it shows the check.
  Rules, each pinned in `ComputerUseSetupDialog.test.tsx`: a moving state
  (`validating`) polls every 2 s for at most 2 minutes, then shows "taking longer than expected" with Check again, so no
  spinner runs forever; the Ready view renders only for `state == "ready"`.
  The permission view renders one table, `permissionStep(step, responsible,
  askOffered)` in `computerUseSetup.ts`, which the card renders too: the step's
  heading (`title`), the one line under it (`line`), the InfoTip beside the heading
  (`hint`) and its buttons (`primary` on the right, `secondary`), each labelled
  from `STEP_ACTION_LABEL`, so Run check is the only label that runs the check. Its
  `need` is `start_again` on every step of a `self` answer, named or not (no app
  takes the grant then, and a name there would be a program such as Python, which
  nobody quits), `reopen` on the restart step for any other answer, and `grant`
  otherwise. A `grant` step
  names its grant and, where macOS named a holder (`holderName`: a `this_app`,
  `terminal`, `other_app` or `program` answer with a name), that app, with the hint
  that macOS gives the permission to the app that started Kiro Crew
  (`holder_hint`), which the desktop app itself, being Kiro Crew's own, does not
  get; with no holder named it names the grant alone and its hint adds that the app
  may be Terminal or the desktop app (`holder_hint_unknown`). Its two buttons: on
  the Accessibility step with a named holder, where a click can have macOS ask,
  **Open System Settings**, which opens the step's pane, and **Ask macOS for
  Accessibility**, until the app answers a click with anything but `no_click`
  (`offered` from `useAccessibilityAsk`, which the card reads too), since no later
  click can have macOS ask then; else Run check and **Open System Settings**. A
  `reopen` step's heading says to quit and reopen the holder, else the app that
  started Kiro Crew, with `holder_hint`; a `start_again` step's says to start Kiro
  Crew from the desktop app or a terminal you keep open. For a `self` answer, where
  no app can take the grant, that fix is the heading of every step. Either kind offers **Close** alone, under a line on
  what the restart does: open chats restart and messages stay (`restart_cost`).
  Only the person can quit that app, so the step offers no grant button and no Run
  check, which would run before the restart, polls nothing, and shows no failed
  check's notice, since its heading is that check's fix. A click can
  ask only where the desktop app's bridge exists and the app started the gateway
  this window shows (`canAskForGrant`: `window.gatewayRestartAPI.available`, the
  check About's Restart gateway uses, read once per window
  through one query the card shares). On a gateway the app adopted (one started
  from a terminal) the app answers every click `not_owner`, so no Ask button is
  offered there, before or after the read, and no error shows; the `not_owner`
  answer still covers a gateway that changed hands after the read. Run check
  stays on every `grant` step without the ask because a reading can be wrong: it runs the check and
  re-reads the grants beside it, the verify view with its Allow line shows while
  the check runs, and the outcome picks the view again (a pass shows Ready; a
  failure while a grant still reads missing returns to the step under
  `verify_failed_macos`; a check that had not ended shows the error view under
  `verify_waiting_macos`, with Run check, since a grant reading says nothing about
  a question macOS still shows). The dialog re-reads the config query (seeded
  from the panel's payload, never fetched on open) every 5 s while a grant is
  missing, for at most 3 minutes from its last click or step change; both
  observers read one query, so their reads land together. That query never goes
  stale, so a window that regains focus reads nothing, and Run check stays
  reachable after the 3 minutes. The restart step ends when the status
  push reports a new gateway start time (`start_time`, the one the uptime reads;
  the first one the dialog learns of is the gateway already running, and the
  reading it opened with counts as that gateway's), that is once Kiro Crew
  started again: the verify view and its Run check follow. A reading that arrived
  before that push starts no new restart step, however often the cache hands it
  out; a later one from the gateway that started again that reads Screen
  Recording missing does, so turning it on then asks for the restart again.
  Focus moves to the new
  view's heading on every view change, a permission step change included, and
  to the heading when the dialog opens on a step with a hint, so the InfoTip's
  glyph never takes the first focus and opens its tip; the step rail marks the current step
  with `aria-current="step"`. The verify view adds one line where the check's
  picture can raise a question: the built-in macOS driver's (`verify_allow_macos`).
  The built-in Linux driver captures no window on Wayland, so it gets none. The dialog shows no session
  detail and no `limitations` list: those are reference, in the card's folded
  diagnostics.
  Every view is a short heading that says what to do, followed by its buttons,
  with no paragraph explaining a button or saying the dialog moves on by itself;
  one short line more appears only where the person cannot act without it (the
  intro's one line, its line that turning the feature on restarts open chats
  (`intro_body_restart`, a consequence to know before the click) and its policy
  lock, the line on what a restart does to open chats under every heading that
  asks for one, on the card too (`restart_cost`), a no-desktop body or the Session 0 kind, the check's Allow line, a
  click's answer, a problem's reason). A description a step needs once, why macOS
  wants the grant on that app, sits in the InfoTip beside its heading
  (`holder_hint`, `holder_hint_unknown`), not in the body. A click's
  answer names the button it means (`grant_no_click` takes the surface's own
  label; `grant_not_owner` and `grant_unsupported` name Open System Settings, and
  `grant_not_owner` then the app that started the product, which is the app macOS
  reads the grant for when the desktop app did not start the gateway, never the
  desktop app itself). The why lives in the guide
  ([decision](../../decisions/2026-12-13-computer-use-setup-says-only-what-to-do.md)).
  The backend's own texts (`user_action`, `problem.message`, `limitations`) keep
  their detail, since `kirocrew computer setup` and the agent read them too; the
  dialog renders `problem.message` only as a reason no catalog line replaces, and
  never `user_action` or `limitations`.
- `ComputerUseSetupStatus.tsx`: the Settings card. Readiness, OS support, the
  driver, the two permissions (macOS, from the config payload's `permissions` prop, until
  the check passed), the
  desktop session (Windows, Linux), and, under the row of the first grant that
  reads missing on the built-in driver, Accessibility before Screen Recording, that
  grant's `permissionStep` (one element with a Framer `layoutId`, so it moves from
  one row to the other instead of being replaced): the dialog's heading for the
  step, with its hint and, where the heading asks for a restart, its restart line,
  and of its buttons only the grant ones, two at most in one group: **Open System
  Settings** for its pane and, for Accessibility in the macOS desktop app with a
  named holder, on a gateway that app started (`canAskForGrant`), **Ask macOS for
  Accessibility** until the app answers a click with anything but `no_click`. A
  step that asks for a restart gets no button there. The card also shows
  the problem's reason (`verify_failed_macos` for a failed check on the built-in
  macOS driver, `verify_waiting_macos` for one that had not ended), one primary action
  (Set up / Continue setup, the latter for Needs permission too, which opens the
  dialog on its permission step; none while the page is locked by policy, where every
  setup step is refused), Run check (once ready or after a check
  that did not pass, where `runsDesktopCheck` holds, read from the document alone,
  so no grant reading hides it), neither primary action nor Run check while the
  private desktop starts, and a folded diagnostics list of wire values: the state,
  the platform, the problem's code and message (`diag_problem`) and the backend's
  `limitations` (none where the private desktop stands in for the session).
  No line explains a button
  or a reading: the card has no advisory note under the grant rows and no
  `user_action` line. Once the built-in macOS
  driver's check passed (`macosCheckPassed`: its Ready) the card shows no grant
  row: no reading badge, no step line and no grant button, so a `missing` the
  probe child reads never sits beside Ready, which is the card's one status. Run
  check stays the plain re-run every Ready card with a check has.

The chat entry point is `pages/chat/ComputerUseSetupLink.tsx`: a finished
`computer_*` row (identified by the trusted `mcp_server` / `tool_name` fields,
never the title) whose output starts with `Error:` and names
`Settings -> Computer Use` gets a Set up Computer Use button that routes to
`/settings/computer-use?setup=1`; the panel opens the dialog for that parameter
once and drops it with a replace navigation. A backend refusal that setup can
clear therefore has to name that page, as `REFUSAL_DISABLED` does.

### Permission probes are ADVISORY, never a gate

`AXIsProcessTrusted()` + `CGPreflightScreenCaptureAccess()` only. Never
`CGRequestScreenCaptureAccess` or `AXIsProcessTrustedWithOptions`: each pops a
system dialog from a background process. `test_computer_use_ffi_argtypes.py`
refuses both in the binding table and as a call in any Computer Use module.

**No AX request leaves a process while its grant read says it does not hold the
Accessibility grant, except the setup step's Run check.** A read that cannot answer
counts as the grant held (below). A process reaches macOS's Accessibility alert
service once, at its first trust check, whatever that check is (measured on macOS 26
from the unified log). When that first check is an accessibility request from a
process without the grant, macOS shows its "Accessibility Access" alert; when it is a
plain `AXIsProcessTrusted()` read, macOS shows nothing and lists the app in System
Settings > Accessibility, switched off. No later check in that process shows anything.
So an ungated request is a prompt source of its own, and only the person's click on a
setup step may raise that alert. The trust read answers for the process that would send (the gateway, or
`kirocrew computer call`, which runs its tools in its own process; the MCP server
sends none), never the probe child's reading on the card. `macos_ffi_ax` holds the
one gate, at the two functions that make a root element: `ax_app_element` (and
`ax_application` over it) and `ax_system_wide`. Each reads `accessibility_trusted()`
once per element it makes, and without the grant each creates nothing and hands out
`AX_NOT_GRANTED`. All AX traffic starts at a root element, and every
`macos_ffi_ax` function answers that element `kAXErrorAPIDisabled` (`-25211`) with no
call, the answer macOS gives each request from such a process, so every reader answers
what it answered a refused request. A snapshot or an element action says the window
exposed no accessible window (`AX error -25211`); `find_menu_item` and the hit test
find nothing, so the point guard refuses; `is_frontmost` is `None`, so the desktop
agent's summon names the first app in window order that is not Kiro Crew from the
window list alone and its takeover poll reads the target as unknown; the live stream
holds its frame `window_unavailable`. It adds no refusal, scope or capability, and no
tool reply changes.

`accessibility_trusted()` never asks and never raises. It reads `AXIsProcessTrusted()`
in the process that would send first, and a true reading is the answer: HIServices
asks TCC with this process's own audit token, which answers for the responsible app
macOS checks each request against. A false reading is not the answer. HIServices keeps
its first answer, true or false, for the life of the process, and clears it only when
its `com.apple.accessibility.api` distributed notification arrives, which macOS
delivers only while the process's main run loop runs. The gateway's main thread runs
asyncio, never a CF run loop, so a gateway that read false before the grant would read
false until it restarts. On a false reading, or when the read fails,
`ax_trust_probe.fresh_reading()` asks a child spawned as the permission probe child is
(this interpreter, `-P`, no sandbox, no disclaim), which runs only
`AXIsProcessTrusted()` and prints one token (`granted`, `missing` or `unknown`). A
plain child running its parent's interpreter keeps its parent's responsible process,
so the child answers for the app macOS checks the sender's requests against, without
the answer the sender kept (measured below). A `granted` stands for the life of the
process, as an in-process true does; any other answer stands for 2 s. At most one
child runs at a time, and a caller that arrives while it runs waits for that answer, at
most 4 s. The child is stopped after 3 s, and a ctypes fault ends the child and not the
gateway. A child result that cannot be read (a spawn error, a timeout, `unknown` or any
other output) falls back to the behaviour before the gate existed: the gate sends for
2 s, then asks again. So does a caller past its 4 s wait, for the root element it
asked for. Failing closed would leave a gateway that holds the grant but kept a stale
false refusing every request whenever the child cannot answer, until it restarts.
So a grant made while the gateway runs opens the gate at the first root element made
2 s or more after the last child read, and that child is the last one; without the
grant, at most one child runs per 2 s while root elements are made; granted at start,
no child runs.
One in-process read costs about 0.4 µs (median, 0.6 µs p99, measured on macOS 26),
one per root element: one per snapshot. The residual: after a revoke while the
gateway runs, a true reading, in-process or a child's `granted`, stays until the gateway
restarts, so its requests go out and macOS refuses them (`-25211`) with no alert,
because that true reading was the gateway's first trust check. Measured on macOS 26, the in-process read
and the answer to a real request agreed for the gateway under a terminal app and for
one a disclaiming launcher made responsible for itself, and the in-process read and a
direct TCC read agreed in the packaged app's own tree. Measured on macOS 26.7.3 with
`AXIsProcessTrusted()` and `responsibility_get_pid_responsible_for_pid` alone: the
reading follows the responsible process, not the program (Apple's developer Python
read false as its own responsible process and true as a plain child of a terminal app
holding the grant), and a plain child running its parent's interpreter kept the
parent's responsible pid and read what the parent read, under that terminal app (true,
true) and in a tree a disclaiming launcher made responsible for itself (false, false),
and a reader in the other tree read the other answer.

The Run check is the exception: `setup._macos_verify` runs `desktop_check.run` inside
`macos_ffi.ax_setup_click()`, a scope local to the check's worker, so its requests go
out whatever the grant reads, while a tool call on another thread stays gated. macOS
shows its alert after that click only when the check's request is the gateway
process's first trust check. Once the gate has read the grant in that process (at its
first root element: a summon, a poll or a tool call), the app is already listed in
System Settings > Accessibility, switched off, so the check fails `-25211` with no
alert, and the person turns the switch on from Open System Settings. Measured on
macOS 26 with a build never granted: the gate's first read came at a summon, and a Run
check five minutes later sent a real request, which the target app's accessibility
server checked and refused (`-25211`), with no alert. The desktop app's **Ask macOS
for Accessibility** asks from the desktop app's own process and is not affected. The State read, the facts read,
`backend.status()`, the doctor checks, the probe child, the window list (`list_apps`)
and the setup status read send no accessibility request at all. Pinned by
`test_computer_use_no_accessibility_prompt.py` (the read, the two creators, every
`macos_ffi_ax` function against `AX_NOT_GRANTED`, the Run check, and a scan that fails
an element creator outside the gate or an `AXUIElement*` call outside `macos_ffi_ax`)
and `test_computer_use_no_accessibility_prompt_paths.py` (each tool path answers
without the grant as it answered a refused request).

Only the macOS desktop app asks, for Accessibility and Screen Recording
(`website/electron/computer-use-grant.js`); the gateway asks for nothing, and the
binding-table pin above is unchanged. The one other place macOS may show a
question is its own reaction to a capture: the owner's Run check on the built-in
macOS driver takes one direct capture (see Setup), and macOS may then ask for
Screen Recording or whether the app may capture the screen. That capture runs only
from the owner's `verify` POST (the handler refuses an app token and every other
user), never from a status read or a probe. The card's **Ask macOS for
Accessibility** button and each **Allow** on the Permissions card call
`window.computerUseGrantAPI.ask(grant)` from their click handler (`requestGrant`
in `computerUseSetup.ts`), and the one IPC channel `computer-use:ask-grant`
answers the first check that fails, in order:

1. The sender is the local dashboard's top document: `assertLocalDashboard`, then
   the main-frame check. Either refusal throws.
2. A press (`mouseDown`, `mouseUp`, `rawKeyDown`, `keyDown`, `keyUp`) reached
   that WebContents in the 2 s before the call arrived, read from its
   `input-event`, which page script cannot produce, and timed on the monotonic
   clock (`performance.now()`), so a wall-clock step cannot widen it: else
   `no_click`.
3. `getGatewayOwnership()` is `spawned` and `ownsLocalListener()` names this
   app's child as the launch port's listener: else `not_owner`. Only then does
   the gateway run under this app's grant.
4. macOS and the word `accessibility` or `screen_recording`: else
   `unsupported`.
5. Accessibility: `isTrustedAccessibilityClient(false)` true: `already_granted`;
   asked once this run: `already_asked`; else `isTrustedAccessibilityClient(true)`
   raises macOS's prompt: `asked`. Screen Recording:
   `getMediaAccessStatus("screen")` reads `granted`: `already_granted`; asked once
   this run: `already_asked`; else one `desktopCapturer.getSources({ types:
   ["screen"], thumbnailSize: { width: 0, height: 0 } })`, whose result is dropped
   unread, is the ask: `asked`. No pixels are requested.
6. On `asked` and `already_asked`, main opens the grant's pane (the allowlisted
   URL in `external-scheme.js`) and shows the permission guide for that grant
   ([The permissions card and the guide](#the-permissions-card-and-the-guide)).
   Neither changes the answer.

The answer set is closed on both sides; the card maps each word to a catalog
line, and anything else, a refusal included, reads as `unsupported`. The card
and the dialog render the line with one component (`GrantAnswerLine`). An ask
the app refused or could not make (`not_owner`, `no_click`, `unsupported`:
`grantAnswerFailed`) shows through `ErrorNotice`, with the agent hand-off in the
dialog, which holds no draft, and without it on the card, whose More holds the
limit drafts. `asked`, `already_granted` and `already_asked` are status lines. The bridge
exists only in the macOS app on a local gateway, so a plain browser, a remote
window, a terminal or service launch and an adopted gateway keep the pane button
alone (**Open System Settings** on the card and in the dialog), which
stays beside the ask in every mode.
The reading before the ask is the asker's own, never the probe child's, so a
wrong "missing" reading there cannot prompt for a grant already held. The same
readings reach the Permissions card through `computer-use:grant-state`, behind
the same top-document gate, with no argument and no prompt: `{accessibility,
screen_recording}`, each `granted`, `missing` or `unknown`, and Screen Recording
`restart` once it reads granted after a reading in this run said otherwise,
since macOS applies that grant only to an app started after it. Pinned
by `website/electron/test/computer-use-grant.test.js`,
`ComputerUseSetupStatus.grant.test.tsx` and `PermissionsCard.test.tsx`.

macOS attributes a TCC grant to the process it holds **responsible**
for the tree, and each probe answers for the responsible process of the process that
reads it. The live observation this rule rests on, both probes reading `missing` while
a full-fidelity capture succeeded, was recorded with the native driver (#644), when the
probe was `kirocrew computer doctor --json`, a command a person also runs by hand. The
doctor reads both grants in its own process, so run from a terminal it answers for that
terminal's app, while a gateway another app started reads and captures under that app's
grant. The record does not name the layout it was seen in, and the mechanism it names
gives that answer only to a reader whose responsible process is not the sender's. The
probes stay advisory: the feature is **never** gated on them, and the guide says the
readings are advisory. The send gate above consults none of them, neither the probe
child's answer, the card's rows nor the doctor's: it reads the grant in the process that
sends and, on a false, in its own child, which keeps that process's responsible
process.

The app a user should actually grant is `permissions.responsible_app(pid)`, sent
as `responsible: {kind, name}`. It reads macOS's own responsibility record
(`responsibility_get_pid_responsible_for_pid`, an optional libproc row) rather
than walking the process tree. The walk it replaced named `python3` under every
terminal: a non-root caller cannot read the full BSD info of the root `login` a
terminal tab runs under, so it stopped there. The subject is the gateway: the
probe child passes its parent, and `kirocrew computer doctor` passes the running
gateway's pid from `gateway.lock`, or its own when none runs (`subject` in its
JSON). The kinds, in rule order, over the record, executable paths and a
process's parent and flags (no file is read):

| Kind | When | Name |
|---|---|---|
| `unknown` | No record (the lookup is missing, the pid is unreadable, or this is not a Mac) | empty |
| `self` | The record names the subject itself: a launchd child, or a tree whose starting app quit. macOS answers the same for both, so no holder is named | empty: no app holds the grants, and a live parent there is a program such as the Python that started the gateway, which nobody quits |
| `program` | The holder is not an app's main executable (`Foo.app/Contents/MacOS/<file>`) | its file name |
| `this_app` | The holder is the subject's parent and the subject's program lies inside the holder's app | the app |
| `terminal` | A process the holder is responsible for has a controlling terminal (`PROC_FLAG_CONTROLT`, from one pass over the process table with `PROC_PIDT_SHORTBSDINFO`, which also answers for the root `login`) | the app |
| `other_app` | Anything else | the app |

An app's name is its bundle's file name without `.app`, with control and format
characters dropped and capped at 64 characters; no path, bundle id or icon crosses
HTTP. The config route re-checks the probe child's `responsible` against the
closed kind set (`responsible.py`). The CLI renders English from the kind; the
HTTP and `doctor --json` `responsible_hint` field stays, always empty, for one
release, and the page never reads it. The Settings card renders the dialog's
heading for the first missing grant's step under the native driver's grant rows
while a grant reads missing, and none while neither does, with a glyph per kind
(`holderIcon` in `ComputerUseSetupStatus.tsx`; the words come from `permissionStep`
over `holderName` in `computerUseSetup.ts`): a named holder's says to turn the grant
on for that app, with the hint that macOS gives it to the app that started Kiro
Crew except for `this_app`; `self`, named or not, gives the start-from-the-desktop-app
remedy (`kirocrew computer doctor` says the same), with the line that open chats restart
and messages stay (`restart_cost`) and no grant button; a kind outside the set, a
missing block, or a holder kind with no name reads as `unknown`, which names the
grant alone, with the hint that the app that started Kiro Crew may be Terminal or
the desktop app. Ad-hoc
re-signing anything in the chain can void a grant — the same mechanism that
permanently broke the reference bundle's Accessibility 3/3 times — so
`packaging/resign-macos-libs.sh` is a known hazard for this feature.

### The grant shortcuts MUST use `window.open`, not `location.href`

The first missing macOS grant on the Settings card offers an **Open System Settings** button that
targets a macOS System Settings deep link (`PANE_URL` in
`pages/settings/computerUseSetup.ts`; the backend publishes none). It must be handed off with
`window.open(pane, '_blank', 'noopener,noreferrer')`, through
`openSystemSettings()` in `pages/settings/computerUseSetup.ts`, never by
assigning `window.location.href`.

The reason is CSP, and it is invisible in a browser tab: the dashboard renders
inside an **instance `<iframe>`** (`InstancesViewport`), and a *frame* navigation
is governed by the `frame-src` directive — declared explicitly in `_BASE_CSP`
(`dashboard/server.py`) as `frame-src 'self' blob: https://*.cloudfront.net …`,
a loopback/cloudfront allowlist that names no custom scheme.
Assigning `location.href` to an
`x-apple.systempreferences:` URL is therefore refused with
`ERR_BLOCKED_BY_CSP` before it ever reaches LaunchServices, so the button is a
**dead click in the packaged desktop app** while working fine from a top-level
page. `window.open` is a new top-level request instead, which is not subject to
`frame-src`.

In Electron that `window.open` arrives at the main process's
`setWindowOpenHandler`. That handler used to allow any **same-origin** URL in-app,
forward cross-origin `http:`/`https:` to the browser, and silently deny
everything else — so the deep link died there too.
`electron/external-scheme.js` owns that decision now:
`classifyNavigation()` returns `allow` (same-origin, in-app), `external`
(cross-origin web + an **allowlisted** non-web URL → `shell.openExternal`), or
`block`.

The non-web allowlist (`EXTERNAL_URLS`) matches **whole URLs, exactly** (the two
`PANE_URL` panes), not the `x-apple.systempreferences:` scheme. A
scheme-granular rule would admit unbounded attacker-chosen payloads into
LaunchServices, and that is reachable rather than theoretical: LLM-authored widget
and artifact content renders in `sandbox="allow-scripts"` iframes whose links the
dashboard opens through its link bridge with `window.open` (`useFrameLinkBridge`,
http(s) only), other frames such as the browser preview still grant
`allow-popups`, no CSP directive constrains a `window.open` target's scheme, and
remote-instance frames share this same handler — so model-generated JS could otherwise pop *any* pane
(Sharing → Remote Login, Configuration Profiles) beside agent-authored text
telling the user to enable it. Exact matching also removes a parser-differential
class: the verdict is computed from `new URL(...)` (WHATWG lowercases the scheme,
strips tabs/newlines inside it, resolves `..`) while the **raw** string is what
`shell.openExternal` re-parses with NSURL/CFURL; requiring raw equality means the
validated and forwarded values cannot diverge. Because it is exact-match, the
constant must stay byte-identical to `PANE_URL` in `computerUseSetup.ts`, the
only sender: `external-scheme.test.js` reads that real file and asserts agreement,
since a drift is a silent dead button.

`file:` is excluded by construction (handing an arbitrary local path to the OS is
a disclosure/execution vector, not a navigation), an unparseable URL fails closed
to `block`, and an unusable app origin never *promotes* a cross-origin URL to
same-origin — including an **opaque** one, where `new URL()` succeeds and reports
the literal origin `"null"` that would otherwise compare equal to a foreign
opaque origin. `shell.openExternal` returns a **rejecting** Promise when the OS
has no handler, so the hand-off swallows the throw, the rejection, *and* a
throwing log sink; the handler body is guarded end-to-end and fails closed to
`deny`, because a dead grant shortcut must never take the main process down.

That handler is the single gate for **every** `window.open` in the dashboard, not
just this button, so it checks **same-origin before protocol** — the ordering the
inline handler it replaced used. This matters for `blob:`, which *inherits* the
creating page's origin: `WidgetFrame`'s "Open in new tab" opens a
`URL.createObjectURL` wrapper document and needs a real window object, so a
same-origin blob must classify as `allow`. A protocol-first ordering demoted it to
`block` and turned that button into a dead click — the same silent-failure shape
as the bug above. Origin-inheriting schemes are checked for same-origin ONLY and
never appear in the external allowlist, so `blob:` can never reach
`shell.openExternal`. `external-scheme.test.js` pins this with a parity table
asserting that every pre-existing URL shape keeps its old verdict and that the
System Settings deep link is the *only* changed one.

Both halves are pinned by tests (`ComputerUseSetupDialog.test.tsx`,
`electron/test/external-scheme.test.js`) because the failure mode is a silent
dead button that only reproduces in a packaged build.

The desktop agent's panel window never navigates, and its own handler
(`runtime/desktop-agent/panel-window.js`) hands `http:`/`https:` links and the same
`EXTERNAL_URLS`, matched on the raw string, to `shell.openExternal` and opens nothing
else. It reads
that one list, so the Permissions card's **Open System Settings** works in the panel
and no second allowlist can drift (`desktop-agent-panel.test.js`).

The window the handler creates for such a same-origin `blob:` loads it through
the dashboard's navigation guard (`createNavigationGuard`, attached on `did-create-window` in
`window-lifecycle.js`), which admits only `http:` and `https:`. So a window
opened on a `blob:` URL gets the guard with `allowOwnBlob`, which also admits a
`blob:` the app origin minted; every other window, the dashboard's own
included, refuses every `blob:` navigation. `window-lifecycle.test.js` pins
both.

Editor links that name a file get a fourth verdict, `confirm`:
`vscode://file/<path>`, `vscode://file/<drive>:/<path>` (a Windows drive letter,
local files only) and `vscode://vscode-remote/ssh-remote+<host>/<path>`
(and `vscode-insiders://`), with an optional `:line[:col]`. The handler shows a
native dialog with the full URL and hands it to the OS only if the user picks
Open, one dialog at a time. Its "Don't ask again" box skips the dialog for
later links to the same editor and machine (one SSH host, or local files) until
the app quits; the choice is held in memory only. A local link whose decoded
path starts with two slashes and has no drive letter
(`vscode://file//<host>/<share>/<path>`) names a share on another machine, so it
is remembered for that one path and no other choice covers it. The handler hands
the dialog what `editorLinkTarget` read from the link, and for a share the dialog
(`runtime/window/contents.js`) says so: it asks about a file on the network share
`\\<host>\<share>`, says that on Windows opening it signs in to that host, and
its box reads "Don't ask again for this path". The host and the share are named
only when both are plain names of at most 80 characters (ASCII letters, digits,
`.`, `_`, `-`, and `$` in the share). Any other spelling, such as a device
prefix (`//./UNC/…`), an empty segment, a space or a non-ASCII character, gets
the same warning without a name, so the question never shows a name that hides
the host the link reaches or reads as another one. The full URL, the buttons and
the default button are the same for every link. `isEditorLink`
checks the raw string, requires the host to pass `HOSTNAME_RE`, and refuses a
`..` segment after decoding. Every
other editor URL, such as an extension URI handler
(`vscode://<extension-id>/…`), stays `block`.

---

## The CLI (`kirocrew computer`) — and what is deliberately not ported

`computer_use/cli.py`. Three verbs, hand-rolled dispatch rather than argparse
subparsers (the parent CLI forwards `REMAINDER`). Full command reference in
[cli.md](cli.md).

| Verb | For | Gated on the primary enable? |
|---|---|---|
| `doctor [--json]` | platform support + enable state + the advisory TCC probe, with the feature on, whether the configured chat backend loads the tools, and on Linux the private desktop's setting and missing programs | no: it *reports* the enable, and returns no desktop content |
| `apps` | the on-screen application list | **yes** — see below |
| `call <tool> [k=v …]` / `call --calls '[…]'` / `call --calls-file <path>` | run one tool, or a sequence in ONE process | **yes**, and everything else too |

`apps` is gated, and used not to be. The original reasoning — "this is the operator
running a diagnostic in their own terminal, and the enable exists to stop the
*agent*" — does not hold, because **the agent can run this command with bash**. As
written it was an ungated read of every window TITLE (document names, paths, and
whatever a terminal put in its title) that worked with the feature disabled, in an
unattended cron session, and under a policy banning computer use outright. It now
runs `computer_list_apps` through `dispatch_tool` like everything else, so the app
denylist and the observation ceiling apply. `doctor` remains the ungated way to find
out *why* the feature is off: it reads the keystone, the TCC state and (with the
feature on) the configured backend's projection of the agent spec, never the window
list.

With the feature on, `doctor` also says when chats on the configured
`agent.acp_backend` will not load these tools: a `Chat backend:` line naming the
backend and a remedy, and the same name under `withheld_on_backend` in `--json`.
Both are absent when the tools load. The answer is the backend's own projection of
the default `kirocrew` spec, read through `agent_sdk.drivers.acp.agent_spec_mcp_refs`
(the seam behind `kirocrew doctor`'s `mcp tool refs` rows) for that one backend: it
is named when `@kirocrew-computer` resolves to no server there. Codex withholds
Crew's identity-bound servers from the spec half of its array, so a default codex
chat has no computer-use tools even though the Settings toggle is on. Reading that
spec is the same read `kirocrew doctor` makes, so on a home with no managed agent
spec yet it writes the managed specs first.

On Linux, while the `virtual_desktop` key is on, or while it is off under the native
driver and no desktop session that driver can use is found, `doctor` prints `Private desktop: on` or `off`, the
missing programs and the install command from the host check
(`private_desktop_setup.host_check`, the read Settings makes), and "The gateway owns
the private desktop; its state is in Settings > Computer Use."; `--json` carries the
same under `private_desktop` (`on`, `missing`, `install_hint`). The CLI process is
not the gateway, so its owner never starts: it shows no running state and starts
nothing, and its `call` and `apps` are refused while the key is on (see "The start a
call makes"). Beside a desktop session, and off Linux, the line and the key are absent.

That seam does not model the MCP gateway's broker stub. Codex is the one backend
whose projection is measured to admit the stub for this server
(`is_session_bound_crew_stub`); the single-binary harnesses withhold it as well. So
on codex the line names two remedies (route `kirocrew-computer` in MCP Management
and restart, or use the Kiro CLI backend), and it is absent once the running gateway
routes the server: `gateway_routed_names()`, the saved routing and a stub in the
overlay built at the gateway's start, the answer the MCP tab gives. On every other
backend the line names only the Kiro CLI backend, routed or not. The projection's
own withhold warnings are silenced for this one question: no session runs in it.

### `call` is a harness, not an eleventh tool

`call` runs the existing tools through `tools.dispatch_tool` — **the same ordered
chokepoint an agent call traverses**. The fail-closed primary enable, the
audit-only `gate.require_computer_use`, the app denylist, index freshness, the
secure-target refusals and the observation ceiling all apply, so `call` cannot see
or do anything the agent could not. That is precisely what makes it a faithful
reproduction tool rather than a debug backdoor, and it is why the implementation
goes through `tools` rather than reaching into `service` (a test asserts that over
the AST — a future "skip the overhead" edit would otherwise stay green while
dropping governance on the floor).

One consequence, stated rather than left to be discovered: the session key is
always the attended `cli_chat` surface (`sel._infer_source` → `cli`), used for the
SEL audit record. There is no identity proof and no separate diagnostics opt-in —
both existed only to satisfy the unattended-surface refusal, which is gone. `doctor`
remains the diagnostic that works regardless of the enable, because it reads the
keystone, the TCC state and the agent spec's backend projection, and returns no
desktop content.

**Why a whole array in one process.** `element_index` values only mean anything
relative to the `computer_get_state` that produced them, and that mapping lives in
a per-process `SnapshotIndex` with a 90s TTL. Two separate `kirocrew computer call`
invocations therefore cannot share indices at all — the second refuses with "no
state for …". `--calls '[{"tool": …, "args": {…}}, …]'` exists so a
snapshot-then-act sequence is reproducible from one command line;
`--calls-file <path>` (`-` for standard input) reads the same array from a file, for
a Windows shell that strips the JSON's inner quotes. It runs
sequentially and does **not** abort at the first error: a reproduction is more
useful whole, since "step 2 was refused and step 3 then hit a stale index" is the
actual story. `--json` emits `[{tool, text}, …]`; the exit code is non-zero if any
reply carries the `Error: ` prefix.

`call` has **no MCP twin**, and that is the MCP-first rule being followed rather
than bent: the rule exists so the model gets a structured tool instead of being
told to shell out, and the model already has all eleven tools. A tool that runs other
tools would let a model launder one per-call gate decision into many.

### Deliberately not ported from the reference implementation

| Reference surface | Why not |
|---|---|
| ~~`sky_click` (a fifth `click_method`)~~ | **Now ported** — see "`sky_click` — the private path, and why it IS shipped" above. Kept in this table as a pointer, because the reasoning that once excluded it (do not depend on private ABI) still governs how it is contained: quarantined in `macos_skylight.py`, a click never reachable from `auto`, and fully degrading when a symbol is missing. |
| `install-codex-mcp`, `install-claude-mcp`, `install-gemini-mcp`, `install-opencode-mcp`, `install-codex-plugin` | N/A by design. Kiro Crew **self-registers**: `kirocrew-computer` is a managed server in `agent.py:_MANAGED_MCP_SERVERS`, auto-written into the agent config and refreshed while preserving user customizations. There is no external host to install into, so an install verb would have nothing to do. |
| `snapshot <app>` | covered by `apps` + `computer_get_state`, and a CLI spelling of an LLM-facing capability is exactly what the MCP-first rule asks us not to add. |
| `turn-ended [--previous-notify]` (a host notify hook) | same intent, different shape: `computer_end_turn` is an MCP tool, so the model drops its own snapshot cache rather than relying on a host lifecycle hook Kiro Crew does not have. |

---

## Enabling restarts the chat sessions (on purpose)

A kiro-cli session caches its MCP `tools/list` for its whole life, which is why `PUT /api/computer-use/config` calls
`_reset_all_sessions` whenever the enable **flips**. ACP has no
`tools/list_changed` notification, so a session that started while the feature was
off keeps an empty computer-use tool set for its whole life: the operator enables
it, asks the agent to look at a window, and is told there are no tools. Restarting
is the same remedy `POST /api/mcp/sync` already applies when MCP routing changes,
and for the same reason.

**The spec is rebuilt BEFORE the reset, under the config lock, and both of those are
load-bearing.** The enable is also a spec-emission gate ([above](#the-shim-is-not-spawned-at-all-unless-it-can-be-used)),
so while it was off the server was not in `mcpServers` at all. A reset alone would
restart every session into the *same* spec that omits it, and the tools would not
appear until the next gateway start; a rebuild *after* the reset would be equally
broken, restarting sessions into the old spec. Rebuilding first keeps the
user-visible contract — enable, sessions restart, the tools are there — exactly as
it was before the gate existed.

The lock matters because the rebuild READS the keystone and WRITES the spec. Outside
it, two overlapping PUTs interleave: an enable's slower rebuild can land its spec
*after* a later disable's, leaving a spec that mounts — and therefore spawns — the
server the keystone now forbids. Holding `_get_config_lock()` makes read-decide-write
atomic against every keystone writer in the gateway, so whichever rebuild finishes last
is the one that read the final state. It is a plain reacquisition: the write block has
already exited its own, and `rebuild_agent_config` never takes this lock.
`kirocrew config pending` writes the keystone from another process and asks for a
restart instead of rebuilding. The PUT's write (`_write_state`) refuses a pending
keystone before it reads it, so it cannot publish a stale copy over that command's
Apply; what remains is the window `refuse_save_if_pending` documents, an outside edit
and its Apply both landing inside one save.

App agents are rewritten in the same step, after the host rebuild and before the
reset. An app agent that references `@kirocrew-computer` gets the entry in its
materialized config (`<app>--<agent>.json`) only while the gate is open, so the
handler re-materializes every enabled app's agents through
`apps.bridges.refresh_app_agents_if_enabled`, one app at a time under that app's
`app_lifecycle_lock`. That lock keeps an update, disable or uninstall in flight from
interleaving with the rewrite; it is taken outside the config lock, because other
paths take the config lock inside it. The keystone is read live under each app's
lock and every flip runs its own pass, so overlapping saves still end on the final
setting. A CLI disable runs in another process, so each app's enablement is also
re-read after its rewrite, as `backend_runtime.registration` does: an app disabled
meanwhile has its agents removed again, and an unreadable state writes nothing
before the rewrite and deletes nothing after it. A failure is logged, does not fail
the save, and leaves that app's agents on their old server set until the next
gateway start.


Deliberately narrow, so a restart is never gratuitous:

- only on the `enabled` key, and only when the value actually CHANGED — a no-op
  re-save must not tear down the operator's session;
- never for the budget knobs (`max_tree_nodes`, `screenshot_max_px`, …), which are
  read per call;
- neither a rebuild failure nor a restart failure fails the SAVE. The write already
  landed and was audited; reporting failure would be a lie, and the fallback is simply
  the old behaviour (the new tool surface appears on the next cold session).

The response carries `sessions_reset` so the panel can EXPLAIN the restart — an
unexplained session reset reads as a crash. The setup dialog's intro says it before
the click too (`intro_body_restart`: open chats restart, messages stay). Pinned by
`test_computer_use_api_keystone.py::TestEnableRestartsSessions`.
Applying a pending `computer_use.json` edit in Settings > Security that changes whether
computer use is on runs the same rebuild and reset (`apply_enable_change`, shared with the PUT).

## Known limitations

Stated plainly. Each one is real; none is papered over.

### The keystone is the whole security boundary

There is no second plane any more. `hooks.on_tool_call` still classifies a
computer-use title for the ordinary tool/mcp scopes, but it makes no computer-use
decision, and `gate.require_computer_use` only audits. Everything rests on one
fact: **the keystone `computer_use.json` is on `security._SENSITIVE_HOME_DIRS`, so
the agent can neither read nor write it.**

That is a real boundary — it is the same mechanism that protects
`security_policy.json` and the SEL HMAC key, and it is what makes "the agent cannot
turn on its own desktop automation" true rather than aspirational. But it is the
ONLY one, and the consequences should be stated rather than discovered:

* once the operator enables the feature, prompt injection that reaches the agent
  reaches the desktop. There is no per-app, per-action or per-surface ceiling left
  to contain it;
* the one structural defence is that the agent cannot drive Kiro Crew's own window
  (`policy.check_app`), so it cannot click the enable itself. If that entry is ever
  removed, the keystone stops meaning anything. It matches THREE signals, and the
  third is load-bearing: the dashboard is also reachable as a **browser tab**, where
  the app identity is Chrome's or Safari's and a bundle/name rule cannot fire at all
  (reviewer finding). `DeniedApp.title_substrings` matches the resolved window title,
  as a substring — the tab title takes a badge prefix (`(3) Kiro Crew`) and popouts a
  `… — Kiro Crew` suffix. The main tab shows `dashboard.bot_name` instead once the
  operator renames the bot, so the same rule also matches that name where the tab puts
  it: after the ` — ` every catalog's `app.tab_title` places before the product (ending
  the title or followed by a space), or, on a title with no page label (after the
  badge), as the whole title or followed by ` - `, ` — ` or ` and `. Not as a bare
  substring, so "Atlas notes - Notepad" stays drivable under a bot named Atlas. Name
  and title are compared lowercased, with whitespace collapsed and invisible format
  characters (the direction marks a right-to-left browser adds) dropped.
  `load_policy_config` carries the name on `PolicyConfig.bot_name`, and the
  enumeration layer reads it through the same `enable_state.dashboard_bot_name`. And
  because input is delivered per-PID
  (`CGEventPostToPid`), `apps_macos.list_apps` prefers a DENIED title over an
  innocuous one when one process owns several windows: a dashboard in a background
  tab must refuse the whole browser, not just that window.

  Accepted false positive, stated rather than discovered: any window whose title
  merely contains "kiro crew" is refused — an editor with this repo open, a browser
  reading its source — and, with a renamed bot, any window titled `… — <bot name>` or
  holding `— <bot name> `, and, after an optional `(N) ` badge, titled `<bot name>` or
  starting `<bot name> - `, `<bot name> — ` or `<bot name> and `, and a
  `computer_launch_app` of an app with that name (the launch probe carries the name as
  its title). The failure directions are not symmetric. Refusing an unrelated
  window is visible and recoverable (the refusal names the target); failing to refuse
  our own dashboard silently hands the agent its own security settings. A title is
  also the only signal available: the driver reads no page URL, and `AXURL` is not
  bound anywhere in the package;
* an agent that can write `~/.kiro/agents/*.json` can stop kiro-cli sending
  permission requests, so the interactive prompt is not a guarantee either. That is
  a gap affecting every capability, not hardened here;
* **typing into a terminal window reaches a shell without passing the command deny
  floor.** The `BUILTIN_DENIED_RULES` table's rules are matched against a `bash` tool call's
  command string; a `computer_type_text` into Terminal.app is not one, so
  `security.py` sees none of it. There is no per-app terminal denylist entry: one
  is incomplete by construction (an IDE's embedded terminal never matches it) and
  blocks legitimate use on the operator's own machine. The sensitive-text scan still inspects what is typed, but
  it is a credential/secret filter, not the command floor. Stated here because it is
  the sharpest edge of the one-opt-in posture.

This is a single-user-machine posture: the operator is trusted with their own
desktop, and the product optimises for the feature being usable rather than for
containing a compromised agent. A deployment that needs the latter should not enable
computer use.

### Other accepted residuals

- **The screenshot directory stays agent-readable.** Persisted JPEGs live in a
  `0o700` temp dir the agent can reach with `fs_read` — the same posture browse
  already ships. Computer use widens WHAT can be in frame (any window, not one
  browser tab). Mitigations: per-window capture only (never full-screen),
  whole-window suppression when any node is secure, and ring-trim to 200. This
  design does not widen the posture and does not claim to close it.
- **"No screenshots" is not "no disclosure."** The accessibility tree itself
  leaked real paths, window titles and bundle ids in live probes, and a document
  path inside an `AXTitle` is not a credential so redaction will not catch it.
  `window_titles`, `file_paths` and `element_values` are **not** separately
  governable. There is no `observations` scope, and `apply_observation_ceiling`
  and `permitted_observation_channels` narrow only the screenshot channel, for a
  desktop agent session while its keystone switch is off
  ([The desktop agent (macOS)](#the-desktop-agent-macos)), so there is no
  `computer_use.apps` (or any other) row left to narrow. A deployment
  that needs a real bound on what the tree may disclose should not enable the
  feature.
- **Nothing bounds the blast radius, and there is no undo.** Every mutating tool is
  irreversible in the real world: a click that sends an email, a `set_value` that
  changes production config in an authenticated tab. There is no
  `effective = POLICY ∩ PROFILE` evaluation on this path — no module under
  `computer_use/` consults a profile — so `enabled: true` grants **unbounded**
  desktop automation by construction, not as the default of a tunable model.
- **Element-index addressing is inherently racy** — see the honest limit under
  [Index lifecycle](#index-lifecycle-and-its-honest-limit).
- **A ctypes fault can terminate the gateway process.** Computer-use native calls
  run in gateway worker threads, so `_guarded` and the dispatch pool contain
  Python failures and stalls, not a native process crash. Mitigation is prevention
  (the argtypes tripwire tests); the service supervisor may restart a managed gateway.
- **A wedged native call keeps its dispatch worker until it returns.** Python cannot
  cancel it, so the thread stays until the target answers or the gateway restarts.
  With all four workers stuck, later computer-use calls wait behind them and the shim
  reports the gateway as unreachable after 90 s. The rest of the gateway, its teardown
  included, is not held up. A stop refuses the queued calls and waits only for the
  running ones, within its graceful budget. See [Threading](#threading). On Windows a
  hung app holds only the calls already inside it: where the system's client supports
  it, each UI Automation call ends at the client's transaction timeout, and a new call
  into a window that does not answer is refused within the probe's bound, and one into
  a window an earlier call is stuck in at once, with nothing sent (see
  [A call into a window that does not answer](#a-call-into-a-window-that-does-not-answer)).
  A Windows capture gives the dispatch worker back at its deadline and keeps only a
  capture worker, so four hung windows leave every later capture without a worker until
  one of them answers, and those captures report `CAPTURE_FAILED_NOTE`. What no timeout
  ends, such as a provider that pumps a modal inside `Invoke` if the transaction timeout
  does not cover it, or any call into a provider that never answers on a client without
  the timeouts, still keeps its worker until it returns.

- **The live mirror is SPARSE unless the owner turns the stream on.**
  [The live view in the chat](#the-live-view-in-the-chat) is a relay over the screenshots the model
  already read, so by default the card updates once per `computer_get_state` with
  `attach_screenshot` and shows nothing at all during a run of pure actions. With
  `computer_use.live` on, the owner's card streams the driven window instead
  ([the owner's live stream](#the-owners-live-stream-computer_uselive)), on a backend
  that implements `live_frame` (the macOS, Windows and Linux X11 drivers); every other backend, and
  every teammate, keeps the relay. The stream is still not a recording of the screen: it
  shows one window, only while the agent drives it, and pauses on every floor.
- **Coordinate clicking has no pixel→element verification.** Unlike element
  addressing — where the fingerprint check turns an index into a real assertion —
  a coordinate names a point the OS delivers to whatever is there *now*. There is
  no drift check possible for it, so a coordinate click can land on a control that
  moved after the screenshot. Mitigation is the model's own: prefer
  `element_index`, and re-`computer_get_state` after anything that reflows a
  window.
- **Background delivery does not keep a window behind the operator's.** No click,
  scroll or value change asks for the target window to come forward, but a window
  can still come forward. On macOS and on the built-in Windows driver the result
  says so when it is the target app
  ([When the target comes to the front](#when-the-target-comes-to-the-front)); on
  Linux no result says so yet. A launched app can come forward as
  it starts: on Windows the launch can bring it forward, and on macOS the app can
  bring itself forward although the launch does not ask it to (see
  [A launch is confirmed by finding the WINDOW](#a-launch-is-confirmed-by-finding-the-window)).
  An app can bring itself forward while it handles an action; on Windows that is
  recorded for XAML and Chromium hosts during pattern calls and for WPF, XAML and
  Chromium hosts during `SetValue`, which still sends no keystroke (see
  [The Windows driver](#the-windows-driver)). The operator's next keystrokes then
  go to that app. The skill, the MCP instructions, the launch tool description and
  the user guide say so, and the skill prefers `computer_set_value` for a field
  whose whole value is meant.
- **`click_method: "global"` inverts the "the pointer never moves" property.** The
  model has to name it (`auto` never resolves onto it) and every use is audited under
  its own `tool_kind`, but when it does, the agent can aim the operator's physical
  cursor at anything on screen — including UI the app-scoped path deliberately cannot
  reach. That reach is the point of the path; there is no longer a separate opt-in
  gating it.
- **A drag cannot be verified either, and it is coordinate-only.** No accessibility
  action expresses a sweep between two points, so `click_method: "accessibility"` is
  refused for it rather than approximated.
- **`_CU_ACTION_CLASSES` must stay in sync with the tool list.** A tool added
  without a table row falls back to `("mutate",)`, so `hooks._cu_read_only_auto_approve`
  never auto-approves it: a *read* tool added without a row needlessly prompts, which is
  the safe direction. Computer use is not governed by scope rules, so no matcher expands
  an action class; the table is read only for that observe auto-approve. The coverage tests enumerate the registered tool set; the
  next author adds the row.
- **The shell plane is a separate plane.** `osascript` / `cliclick` / `xdotool` /
  `screencapture` typed into a Bash tool are `commands`-scope items, never
  re-parsed into GUI sub-effects, and the **web terminal PTY**
  (`dashboard/handlers/terminal.py` and its `terminal_*` owners) contains no
  deny-floor or governance call at all — it is an operator-only, ungoverned plane today. The `browser`
  tool's `screenshot` op is a second pixel channel on a different plane: it sits
  behind `capabilities.browse`, not behind computer-use governance. None of these are covered by any
  `computer_use.*` scope, and the spec says so rather than implying coverage.

---

## Keeping the display on during a run

Most of the agent's actions (accessibility presses, value sets, background posts)
are not user input, so they do not reset the idle timer, and a display that sleeps
mid-run takes the apps it drives out of reach. When the owner turns on **Keep the
screen awake while Computer Use runs** (the keystone's `keep_screen_awake`, default
off), `tools._run` takes a lease on `display_awake.DisplayAwakeHold` for the
calling session on every authorized call except `computer_end_turn`, and
`computer_end_turn` releases that session's lease, unless a later turn took it. With it off, no call takes a
lease. Turning it off mid-run lets a live lease run out on its own. A call refused
before `_run` (Computer Use off, an unknown tool, bad arguments, a denied running app, a stale index) holds nothing. A call refused
inside `_run` (a launch the target policy denies, a password-field or
sensitive-text refusal, a drift refusal) still takes its session's lease, like any
other call of a live run. While any lease is live, one
thread holds `power.SleepInhibitor(keep_display_on=True)`: `caffeinate -d -i -w
<gateway pid>` on macOS, `ES_CONTINUOUS | ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED`
on Windows (from that thread, because the request is thread-scoped), and the
`systemd-inhibit --what=idle:sleep` pid watch on Linux, where whether the screen
blanker honours the idle lock is up to the desktop environment. All three also
block idle system sleep. For as long as the hold lasts it also keeps the screen
saver from starting, and with it the lock that follows it. On macOS that includes
a device-management idle time. On Windows `ES_DISPLAY_REQUIRED` holds off a
password-protected screen saver too, although the `SetThreadExecutionState`
reference says the call does not stop the screen saver; whether the "Interactive
logon: Machine inactivity limit" policy's own lock still fires is not established.
On Linux it is up to the desktop environment. `dashboard.prevent_sleep` and
`dashboard.tailscale.keep_awake` hold only the system awake, not the display, so
neither keeps the macOS lock away. When the Mac does lock, a window read says so
([The macOS desktop session](#the-macos-desktop-session)).

The hold cannot outlive its run:

- a run that ends without `computer_end_turn` (it failed, its turn was cancelled)
  lets its lease expire `display_awake.LEASE_SECS` (300 s) after its last call;
- a gateway that dies takes the helper with it (`-w`, the pid watch, the process
  exit on Windows);
- `lifecycle_hooks.py` calls `display_awake.stop_shared()` on cleanup and, through
  its `pre_exec_stops` entry (`DISPLAY_HOLD_PRE_EXEC_NAME`, "Computer Use display
  hold"), before an in-place restart's exec, because the exec skips every cleanup
  hook and keeps the pid the helper follows. The stop releases and refuses every
  later lease. The cleanup hook unregisters the pre-exec entry.

`kirocrew computer call` and `kirocrew computer apps` run `_run` in the CLI's own
process, so there the helper follows the CLI's pid and ends with it.

The switch lives in the keystone `computer_use.json`, not in `config.json`,
because holding off the screen lock is the owner's call and every config writer
(the config PATCH, `kirocrew config set`) reaches `config.json` without an owner
gate. `keystone_patch` validates it as a boolean, and only a
JSON `true` turns it on (`enable_state.keep_screen_awake`). A policy that pins
`capabilities.keep_screen_awake` off keeps it off whatever the keystone says: the GET
reports `keep_screen_awake_locked_by_policy: true` and `keep_screen_awake: false`, the
Settings toggle is shown locked, and the PUT refuses `keep_screen_awake: true` with `409
locked_by_policy` (turning it off stays allowed). The LTS baseline keeps the key off. The hold lasts only
while Computer Use acts and at most `LEASE_SECS` after its last call. The suite
gives every test a hold over
`testing.fake_computer_use.FakeSleepInhibitor`, so a fake call never holds a
runner's display.

---

## The desktop agent (macOS)

The desktop agent is a chat the owner starts from a small panel over the app they are
using on a Mac. The agent runs the same eleven tools through the same chokepoint; the
desktop agent adds a hold on its own run, a screenshot switch, a hands-free voice
session, ten owner-only routes, three session tools for its own chat
([Sessions and places in Kiro Crew](#sessions-and-places-in-kiro-crew)), and
[fast runs](#fast-runs) for short tasks. Its two decision points are `voice.addressed`,
on the strict `desktop_text` scope
([The hands-free voice session](#the-hands-free-voice-session)), and `computer.task`, on
the strict `desktop_app_text` scope.

**A feature preview, off by default.** The switch is
`dashboard.feature_previews.ask_kiro_crew` (Settings > Developer > Feature Previews >
Ask Kiro Crew). The gateway answers for it
(`computer_use_desktop_agent.preview_on`, over `edition_locks.preview_on`): a value that
is not `true` is off, and an LTS build reads it off. While `config.json`,
`config.local.json` or its dashboard section cannot be read it is off too, whatever was
read before, since what cannot be read may hold the owner's `false`
(`FEATURE_PREVIEW_NEEDS_WHOLE_CONFIG`, `edition_locks.effective_previews`), and it returns
when the file is repaired. Settings draws the same answer from its next read of the config.
Neither moves the stored switch, so nothing that follows the previews in the config runs
(`dashboard/server_runtime/config_watch.py` stops the turns of installed Apps on such a change), and the
desktop app hears it at its own next read. `_gate` checks it, and the ask once more right before its run starts: while it is off, summon, ask and addressed answer 409 `desktop_agent_off`, so
no run starts, and the desktop chat has no session tools
([Sessions and places in Kiro Crew](#sessions-and-places-in-kiro-crew)). The other routes still answer, so a run that was going when the switch
went off keeps Pause, Resume and Stop until it ends. The `State` carries the switch as
`preview`, and the shell's `readOffered` (`runtime/desktop-agent/index.js`) counts the
agent as offered only while this app runs the gateway and that read says `preview` is
`true`; a read that fails is off. Not offered, the shell registers no chord,
shows no Ask in the tray and never shows the panel, whatever `desktopAgent.*` the
electron-store holds; those stored settings are kept, a stored chord stays reserved
from apps as on any gateway this app does not offer the agent on, and all of it applies
again with the switch. The tray's Stop asks only that this app runs the gateway, so a live run keeps
it. The page's one test is `useDesktopAgentOffered`: the shell's `offered` and the
page's copy of the switch. It hides the setup section in Settings > Computer Use and
the row in Settings > Shortcuts, and it draws the link to Settings > Computer Use under
the switch, where setup is. The switch itself works only in the Mac desktop app on its own
gateway (the config's `owned`, not an adopted one) and, until the app has answered, cannot
be turned on; anywhere else it says **Mac desktop app only**, or **On in the Mac desktop
app** while it is on, and can be turned off, not on. The panel's page goes by the `State`'s `preview`, as the shell does, so the
two never leave an empty window: with it off and no run going it mounts nothing
(`DesktopAgentRoute.tsx`), and only the first read of a `State` and one that failed leave it
to the page's copy. A panel that goes so parks its words, with New when they were for a new chat
(`UNSENT_NEW_CHAT_STORAGE_KEY`), stops a reply being read, and no microphone answer that
comes later starts a recording. `usePreviewFlagServerSync` has the shell read the
switch again whenever the value the gateway answers is first seen or changes, and each config
`refresh` frame, sent once the gateway acts on a new value, has the page read the `State` and the
shell's config, so a flip applies with no restart. The page reads the `State` each time the shell shows or
hides the panel too (`onPanelShown`, `onPanelHidden`), and has a panel shown with nothing to
draw hidden again, so no empty window keeps the keys. The shell also reads the switch by itself,
every `PREVIEW_READ_MS` (30 s) after an answer and from `PREVIEW_RETRY_MS` (2 s) on, doubled
each time, after a read that got none, while this app runs the gateway and the agent is turned
on or a run is live, whose lost panel's stop is tried again then: what nobody told it of (a config file the dashboard saw before the gateway did, a reload
that failed, a slow answer) is heard then, and nothing is touched while the answer
stays, but for a stored chord another program held, which is asked for again. That read signs
in once and keeps the session cookie in memory, until the gateway refuses it, this app no
longer runs the gateway or its gateway no longer holds every listener the address can reach
(the check a mint makes), since each token exchange writes to the gateway's files.
Without the app's bridge, as in a browser, the page never mounts the panel. Computer Use
itself, its live view and its defaults do not read the switch.

**The chat.** `POST /api/computer-use/desktop-agent/ask` makes or reuses a slot of
origin `SlotOrigin.DESKTOP_AGENT` (`"desktop_agent"`), the newest one unless the body
says `{"new": true}`. The generic slot create cannot set that origin: it derives the
origin from the request (`request_slot_origin`), never from the body. The ask does
not send the person's words. It names the id they will be sent under (`send_id`), checks what
may be checked now, and keeps itself on the chat (`slot._desktop_ask`, one for each chat, the
newest): it holds nothing and starts nothing, so words that never come leave nothing to take
back. The panel then sends the words with the same `POST /api/chat` the composer uses, so
streaming, approvals and History work as for any chat.

The turn that those words start takes the ask, once, and starts the run before it reads them
as a command (`desktop_run.begin`, `DesktopAgent.begin`). Another message, a message in another
chat and one that is not the owner's own find no ask. A request of the panel never waits in the
chat: wherever `api_chat` would queue them (a turn runs or is about to, a queued card's editor
is open, a Stop still goes on, a crew is paused, a conversation reset or a sign-in is due,
messages wait there already), it keeps nothing and answers 409 `desktop_agent_not_taken`
(`desktop_run.refused`). `why` names what the person can end (`editor`, `stopping`, `paused`,
`sign_in`), and the words are back in the field. A request that waits would start at a moment
nobody chose, also after a Stop. The panel's guidance for a running turn is no request: it is
a steer as from any composer, and what the turn did not read becomes a waiting message of the
chat by the chat's own rules, with its mark where it may have been delivered. It starts an
ordinary turn, which starts no run. So with the run over that turn has no desktop
(`REFUSAL_NOT_RUNNING`), after a Stop neither, and while sub-agents keep the run going it is
under that run's Stop and pause like any turn of the chat. The send ids tell a request
(`desktop-`) from every other message. Whether Computer Use and the preview are on, and whether screenshots
reach the agent, is read then and not taken from the ask; from the ask comes only which app
was in front, which says what the words are about and permits nothing. In one step the run
starts and one pending-context entry is seated, source
`desktop agent`, ephemeral, ten minutes old at most, that starts with
`[Desktop agent request]` and names the front app from the newest summon, its window
title (redacted, one line, 120 characters at most, dropped when the credential screen
refuses it) and `Screen: on-screen text only` or `Screen: screenshots on`. A stop or a pause that came
since the ask arrived wins (`RunState.stops`, bumped by every Stop and by Computer Use turned off, and `pauses`,
against the counts the ask read before its first await): the ask answers 409
`desktop_agent_stopped`, or, once it was answered, the words' turn ends with a line that says
that the request was not started, and no command and no agent gets them. So do they when
another chat's turn has the run by then, and when their ask is gone, replaced by a second
client's or lost with a restart: the panel's send ids start with `desktop-`, so the words are
never an ordinary message of the chat. The ask of an older panel, whose
id does not start with `desktop-`, starts the run itself as it did, and that run ends with its
turn: such a panel shows no Stop for longer.

An ask while the desktop chat's turn runs
answers 409 `desktop_agent_busy`; with Computer Use off, 409 `computer_use_off`. With
that turn over and sub-agents of the run still at work, an ask joins their run ("The
run and its helpers" below), and one for a new chat is refused with
`desktop_agent_busy`, since they would be left with no run to act in. So is the ask of an
older panel, since it stops the run when its words are not sent. So is every ask
until a Stop has ended all that it stops. The entry also tells the
agent to give a separate job, asked for while it works, to a sub-agent: words sent
during a turn steer that turn. `DesktopAgent.start` is the only caller of `start_run`.

**The chat in use is started as the panel is summoned** (`_start_ahead`). Summon also
starts the session of the current desktop chat, through `schedule_eager_spawn` with no
debounce and at the owner's start priority, so the engine and its MCP servers start while
the person speaks: the saved session is resumed, else (after a reset, or when no turn used
the last start before it expired) a fresh one is started. That is the case of a person who
stays in one chat and comes back after `session.timeout_secs`. It is the chat's own session under its own key, never a pooled one,
so its first tool list holds the desktop agent's tools. It sends no prompt, seats no
context, starts no run and opens no chat: a first ask and New open theirs at the ask, and it starts there. A summon with
`{"new": true}`, which the panel sends while New is chosen, starts nothing. The start runs
in the background, so the summon's answer never waits for it. Nothing starts
while Computer Use or the preview is off, once a newer summon arrived, or while the chat's
session is live or starting or its turn runs, and the eager start's own limits hold (the
host's memory, the memory-pressure hold, the back-off, and the 10-minute end of a resumed
session nobody used). On kiro-cli with Tool Search on a saved session is not resumed ahead
(`resume_takes_tool_search_replay`). A request that a fast run finishes ("Fast runs" below)
claims no session: one started ahead stays idle for the next request, or ends as above.

**The chat that New leaves is given up soon.** A new chat has an engine and servers of its
own, and the old ones would wait for `session.timeout_secs`. So the ask that opens it marks
the old chat's live session (`SessionManager.supersede`): its idle timeout is then the
shorter of the one it has and five minutes, counted from its last use. The next ordinary
idle sweep after that, one tick (at most 300 s) later, ends it. A shorter
`session.timeout_secs` stays the limit, and with 0 no idle session ends, this one
included. Everything that keeps an idle session keeps this
one (its running work, a waiting question, an exempt key). The chat stays in the list, a
message to it before then puts it back on the ordinary timeout, and one after resumes it.
A chat whose session is still starting as New is used keeps the ordinary timeout.

**Its tools are loaded from the first turn.** On KAS a desktop chat's process keeps the
`computer_*` tools and the five tools only this chat is given out of Tool Search's deferral
(`DESKTOP_CHAT_TOOLS`, [mcp](../../architecture/mcp.md)), so no model turn goes to loading
them. kiro-cli exempts whole servers only, so there they stay behind its loader.

**Which calls are the desktop agent's** (`desktop_agent/identity.py`). A session is
a desktop session when it is the run's session, when its dashboard slot (named
`dashboard:<slot>` or bare) has origin `desktop_agent`, or when a sub-agent lineage of
at most 16 parents reaches one. The dashboard installs the two lookups (a slot's
origin and a sub-agent's parent) at gateway start, so `computer_use` imports nothing
from the dashboard. An `unresolved:` key, an empty key, a lookup that fails or answers
unknown, and no lookups at all read as a desktop session while a desktop turn is
live, and as not one otherwise. The check never raises. A desktop session's **root**
(`desktop_root`) is the session it belongs to: the run's session when its lineage
reaches it first, else the nearest slot of origin `desktop_agent` on its lineage
(the slot itself, or a sub-agent's nearest desktop ancestor). An `unresolved:` or
empty key, a failed or unknown lookup, no lookups, a lineage that ends without a
desktop slot and one past 16 parents or in a cycle have no root that can be named.
`desktop_root` never raises.

Those answers take the caller's key on its word, so every desktop decision (step 1c,
the pointer rule, the target note, the screenshot switch in the observation ceiling
and the invoke leg's frame scope) reads them through one helper,
`desktop_caller(key, attested=...)`, that is also told whether the transport attested
the key. An attested key gets `is_desktop_session` and `desktop_root` as above. A key
no transport attested is never given a root, in any state of the run, so its mutating
verbs get `REFUSAL_NOT_RUNNING`. While a desktop turn is live (the hold's `turn_open`,
read as live when the hold cannot be read, the same reading `is_desktop_session` uses
for "cannot tell") it is a desktop caller, so its screenshots are withheld whenever
the switch is off; outside a live turn it gets `is_desktop_session` like any key. That
loses nothing: the hold lets a mutating verb through only while the run is `running`,
and a running run always has its turn open (an ask sets both, the turn's end takes a
running run to `idle` with the turn closed, and Resume goes back to `running` only
while the turn is open), so outside a live turn every desktop caller's mutating verb
is refused anyway. Withholding the root in every state also refuses an unattested
caller when a run starts between its reading and the hold's own. So while no desktop
turn is live, a GUI-launched kiro-cli shim that sends an `unresolved:` key with no
header, or a Computer Use server whose peer check sets no `peer_verified`, drives the
desktop as an ordinary chat does, also after the desktop agent was used on this
gateway. `dispatch_tool` takes `attested` (default `False`): the invoke leg passes the
peer check's answer, and the CLI and an app backend pass nothing, since neither can
attest the key it names. The
observation ceiling is asked by key alone, so `dispatch_tool` records the call's key
and answer for its thread (`desktop_agent.calling`), and the ceiling reads it
(`call_attested`): the record's answer for its own key, unattested for any other key,
and attested outside a dispatch. Only the live view's re-check asks there, for a
window whose frame scope a dispatch already opened, and its frames go to the owner's
sockets only, never to the model. The chat runner's approval check names a session
the gateway chose itself, so it reads that key as attested. Measured on macOS 26
with a real model turn: a desktop chat's and an ordinary chat's Computer Use calls
both arrive over the Unix socket with `peer_verified` set.

**The hold** (`desktop_agent/hold.py`). One process-wide `Hold` keeps a frozen
`RunState` (`idle`, `running`, `paused`, `stopped`, with a reason `person`,
`takeover`, `computer_use_off`, `done` or `activity_unreadable`, the target app, every
app the run has driven, whether only its helpers still work, and the session key of the
desktop chat the run was started for) swapped under a lock and read without one. A
run is that one chat's alone: a New request starts the next run for a new chat, and
nothing the last chat or its sub-agents do acts under it. The routes move it: ask
starts a run, Pause and Resume toggle it,
Stop latches it until the next ask and also ends all that the run started, and turning
Computer Use off stops a run that is going or paused. The end of the run's work makes a
running run `idle`/`done` and leaves a paused or stopped one as it is. A turn that left its own retry at the
head of the queue (a throttle or a transient error before it answered requeues it;
`queue_drain._is_own_recovery`) does not end it there: the retry is the same request,
so the run stays running into it. The queue cycle's end (`_finish_queue_cycle`, while
the ending turn still holds the slot) ends the run as well, which is where a retry
that did not start leaves it.

**The run and its helpers** (`dashboard/desktop_run_end.py`). A run lasts as long as its
work. At each end of the desktop chat's turn (`queue_cycle._end_desktop_agent_turn`)
`turn_over` asks whether a sub-agent of the chat, at any depth, still runs, waits to
start, waits on a card or has to report, or a report of theirs
is on its way into the chat, queued there or being summed up. While one is, the run stays
as it is, its `State` carries `run.helpers: true`, and its sub-agents keep the desktop. A
watch looks once a second and ends the run after two looks in a row that found nothing,
so it also ends where no turn follows, as after a stop of one sub-agent. Computer Use turned
off closes the run with that turn or at the next look, whatever still works. Every turn the
chat has meanwhile is the run's, whoever started it: Stop is on screen and the takeover
poll runs. The answer comes from one read of the truth (`subagent_manager/spawn_tree.py`,
`tree_at_work`): the registered runs, their reports and follow-ups still out, the admission
window, the starts in flight and the task store's waiting rows, each by the root session it
carries, so a sub-agent's own queued sub-agent counts too. The published queue depth is not
read. A read that fails, or a task store that cannot be read,
ends the run with the reason `activity_unreadable`, a paused one too, and the panel says so
in one line. So
no run outlives what the gateway knows of it: the hold is in memory, and after a restart
nothing of the chat acts until the person asks again. A Stop on the chat page keeps its
own meaning (the turn ends, sub-agents work on, their reports wait) and ends the run, so
they lose the desktop. Workflow runs, monitor loops, scheduled jobs and background jobs do not keep a run, and the
panel's Stop does not end them.

Words of an ask on the same chat while `helpers` is set join: they keep
the run's number (`RunState.run_id`), its sub-agents and its driven apps, and a paused run
goes on.

The person's Stop (`desktop_run_end.RunStop`) owns a set that is taken in the moment of the
press. The target is the chat of the hold's run (`RunState.session_key`), also when another
one is current; when it is closed, only its sub-agents are left to end. The set is:

- the turn that runs in the chat at the press;
- the chat's reports that wait there, the notices of those that could not be delivered and the
  summary they armed: they are settled and removed at once (`stop_report_hold.discard`);
- the ids of the sub-agents of the whole tree (`spawn_tree.TreeStop`): queued, running,
  waiting on a spawn card, done with a report still to come or held for its batch, or with a
  process whose end is not confirmed. A root that work was filed with decides whose it is; its
  parent does only without one, since another chat can go on with a sub-agent of this one. A
start in flight that nothing places yet is waited for, and stopped once it is this chat's.

While the Stop goes on it keeps the chat (`slot._desktop_stopping`, read with a crew's pause in
`crew_pause.holds_slot`): a message of the chat page waits in the queue and
starts when the Stop is done, a steer of it too (`steer_into_running_turn`), so all that is found in the chat meanwhile is the stopped run's.
After `STOP_KEEP_SECS` (30 s) the chat is let go also when the Stop is not done, as with a
store nobody can read; from then on it ends only the ids it has. A waiting row that only a
store unreadable all that time knows is then not the Stop's: it starts later, and has no
desktop, since the run is over.

A Stop with no run open ends an ask whose words have not started, and the turn that the panel
shows in its current chat, as before. It owns no sub-agent: what a chat did after its run is
not the panel's.

The hold is stopped first, then the turn and, with no wait for it, every owned sub-agent.
Each is marked in the manager's `_teardown_cancelled_ids`, the gate that a parent's end uses,
so a report of it is dropped whenever it comes, also one that already waits for the chat's
turn, and the follow-ups accepted for it go. A waiting row is cancelled through the store's
own thread. The Stop looks again until a look finds nothing left, at most
`STOP_RETRY_MAX_SECS` apart: a cancel that failed, a process that outlived its kill and a
store that could not be read are tried again. A process that cannot be shown to be the run's
own is never signalled; the Stop waits for as long as its pid lives, or, with no record of a
pid, for as long as it keeps the chat. The stop of the turn is
the chat's own Stop (`stop_slot_turn_for_person`), so one press and a second one do there what
they do in the chat, but a message the chat took after the first press stays queued. When it failed, or a compaction declined it, it is tried again, never as
a second press (`escalate=False`). The answer waits `STOP_WAIT_SECS`; past it the `State` says
`stopped` with `helpers: true`, which the panel shows as Stopping and the app's tray keeps its
Stop for, and every ask answers `desktop_agent_busy`. A second press joins the same work. The
hold refuses all desktop acts from the first moment.

- **Step 1c of the chokepoint.** For a desktop caller a mutating tool
  (`MUTATING_TOOLS`) runs only while the run is `running` and the caller's root is
  the run's own session. A caller with an unattested key has no root, and is a
  desktop caller while a desktop turn is live. A session whose root is another
  chat's (an earlier desktop chat and its sub-agents, after New started the next
  one) or cannot be named is
  refused as `REFUSAL_NOT_RUNNING` in every state of the run, without waiting on or
  deciding the run's settling input, so starting a request never gives an ended
  one's work permission back. For the run's own root it is refused in band
  while the run is stopped (`Stopped by the person.`) or paused (`Paused by the
  person.`), and while it is `idle` (`REFUSAL_NOT_RUNNING`, which carries the code
  `desktop_agent_not_running` and tells the model the person can ask again from the
  Ask Kiro Crew panel). Idle is every desktop session acting outside a run the person
  started from the panel, with no Stop on screen and no takeover poll: a turn the chat
  page, a channel or an injected event (`[Cron notification]`, `[auto-nudge cycle N]`)
  ran on the desktop chat after the run's work ended, and any desktop session after the
  gateway restarted. Reads still answer, the screenshot switch still applies to them (it keys on
  the broad classification, not the root), and every other session is untouched.
  Only a call step 1c let through names the run's target, a launch's included.
- **Approvals** (`desktop_agent.approval_declined`, read by the chat runner's
  `_on_permission_prompt`). An approval request from a desktop session is put to the
  person only while the run is `running` or `paused` for the session's own root; a
  pause keeps it, since the person can Resume and answer. Once the run is stopped or
  has ended (`idle`, which includes a turn the chat page ran on the desktop chat), or
  the run is another chat's, the request is declined at once, as a Stop declines the
  prompts already pending: its row is born declined, so it plays no prompt sound and
  is not mirrored to Slack, and the decision is the host's (`by: host`), never the
  person's. A run stopped for the session's own root (the person's Stop, Computer
  Use turned off) gives the decline no cause, as the Stop's own rejections have
  none. Every other decline (the run ended, there is none, it is another chat's, or
  the hold cannot be read; `desktop_agent.approval_declined_as_ended`) has the cause
  `desktop_run_ended` (`deny_notice.DENY_CAUSE_DESKTOP_RUN_ENDED`): the model is told
  in band, before the reject, that the request had ended and nobody refused the call
  ([injected-messages](../common/injected-messages.md)), and the tool row reads
  `(declined: the desktop request had already ended)`. A hold that cannot be read
  declines a desktop session's request, and every other session is untouched. The runner reads the answer before
  the row and again right after it registers the prompt, with no await between the
  two. The Stop route stops the hold, then the turn: `stop_slot_turn` rejects every
  pending prompt (`_unblock_pending_waits`) before it waits up to 10 s for the agent
  to answer the cancel. A request still on its way to its row then is registered
  after the run stopped and declined by the second read. Without it the request
  would wait the whole approval window, the agent, waiting on its own request,
  could not answer the cancel, and the stop would fall to the hard reset about
  11 s after the press.
- **Takeover.** While the run is running, a daemon thread polls every 75 ms
  `CGEventSourceSecondsSinceLastEventType` (the HID system state) for a key down,
  a mouse button down or a scroll. Input newer than the run's start, its last
  Resume, the moment the first app it drove was named and every input already decided is
  noticed at a poll and decided once
  `PANEL_INPUT_SETTLE_SECS` (0.3 s) have passed since then. It pauses the whole run with
  reason `takeover` when any app the run has driven, and named before that input
  (`RunState.driven`, on the hold's clock), is frontmost, or its frontmost read fails,
  and no panel mark explains it; the pause names that app, one known to be in front before
  one whose read failed. Input decided while another app
  is frontmost is passed over. An app that has quit is in front of nothing, though its read
  answers nothing for good (`_probe_frontmost`). The target is the app of the last mutating call, or the app a
  desktop session's `computer_launch_app` just started (launch is the one mutating
  verb with no target before it runs). Without the Accessibility grant the frontmost
  read is `None` with no accessibility request, the answer a refused read gave.
  Nothing pauses before a target is named, and
  input made before it was named never does: a click from before the first mutating
  call is not the target taken back. A call that names an app the run had not driven
  adds it from that naming; naming one again changes nothing, so two sub-agents that take
  turns re-arm nothing, and input still settling on an app is decided as before. The pause is sticky: only Resume ends it. A failed read
  counts as input now.
- **The panel's own input.** Showing the panel (the shortcut, the tray's Ask) does
  not activate Kiro Crew, so the target stays frontmost and a key down typed into
  the panel shows in the same idle times as the person's own. A click in the panel
  does activate Kiro Crew as a rule (seen on macOS 26 with the dev bundle): the
  target is then not frontmost, so the click is passed over as input made
  while another app is in front. A click on a panel that was not the key window can
  leave the target frontmost, and the marks cover that case and every key down. The
  panel fires `POST .../panel-input` from window capture-phase
  `pointerdown` and `keydown` listeners, and `Hold.note_panel_input` records the
  receipt time on the injected clock. Input is the panel's, and passed over, when a
  mark is no older than `newest - PANEL_INPUT_SETTLE_SECS`; no mark, a lost mark or
  one that arrives after the settle time means a pause, so a missing mark fails
  closed. Input on the target within 0.3 s of a panel mark reads as the panel's,
  because an idle time names only the newest event of its type. Step 1c never lets
  a mutating call through while input is settling: `refusal_for` notices new input
  itself, waits at most the rest of the settle time for the poll to decide it, then
  decides it itself; a decision that raises pauses the run. A mark and pending
  input never outlive their run.
- **The gateway's own input.** A `global` click or drag posts real events to the HID
  event tap, and they show in the same idle times as the person's (measured on
  macOS 26: a posted event's idle time names the moment it was posted, 0.04 to 7 ms
  after `CGEventPost` was called, not the moment it was built). An idle time carries
  no field that says who made its event, so the poster says it: the two global
  gestures (`macos_ffi.post_mouse_global`, `post_mouse_drag_global`) post each event
  through `hid_witness.Gesture`, which tells the witness of the current context just
  before the event goes out and just after (a `ContextVar`, so it reaches the poster
  through the synchronous driver call). A pointer-moving call of any session runs
  inside `Hold.own_input`, which is that witness; the block itself claims nothing.
  Only an event of a type the gateway posted (a button down or a drag) whose time
  falls between the moment just before that post and the moment it returned, give or
  take `OWN_POST_TOLERANCE_SECS` (0.05 s), is the agent's. So the person's click
  while the call checks its target, between two of its events, while it reads the
  window again after posting, or after it ended, is the person's and pauses the run.
  Just before each post the hold also reads the newest event of that type, and one
  that is not the agent's is kept as the person's, because the post is about to hide
  it from the idle time. A post nobody listens for (outside `own_input`) is claimed by
  no one, so it reads as the person's. A witness that raises is logged and ignored,
  so a gesture never stops part way with a button held. A key down, a scroll or a
  mouse move is always the person's. A post and a kept input stay while a read can
  still need them (under a second old, or after the running run's start or last
  Resume), never cut by count, because an idle time names the last event of its type
  however old.
- **Step 3e, the pointer rule.** For a desktop session a pointer-moving call
  (`request.moves_pointer`) is refused with nothing sent while the person used the
  mouse or keyboard in the last second, moves and drags included, and while another
  pointer-moving call of any session is in flight (`REFUSAL_POINTER_BUSY`), because
  two calls would move the one pointer at once. An element action,
  `app_post` and a key press are never asked.
- **Step 5b, the click behind.** A desktop session's single or double left `global`
  click on an app whose `AXFrontmost` is not a known `True` is refused with
  `REFUSAL_CLICK_BEHIND` (`REFUSAL_CLICK_UNSURE` when the app does not say) until the ask
  has tried a single or double left `sky_click` on that window
  (`RunState.sky_clicked`, by `window_key`; a Resume keeps it, every ask starts empty).
  Tried means that the driver answered, with a refusal too: where `sky_click` is
  unavailable or the app's toolkit takes none, `global` is what is left. A call stopped
  before the driver (the window moved) does not count, and neither does a `sky_click` with
  another button or three clicks, which it has no form of. The app is asked once, before
  the click: one that loses the front during the call is still clicked.

**Screenshots** (the keystone's `desktop_agent_screenshots`, default off). Only a
literal JSON `true` turns it on (`enable_state.desktop_agent_screenshots`), and
`keystone_patch` accepts only a JSON bool. While it is off a desktop caller's
permitted channels lack `OBS_SCREENSHOT` (`gate.permitted_observation_channels`), so
`computer_get_state` and a launch refresh capture nothing, `apply_observation_ceiling`
drops any image and its metadata from a payload, the result says
`OBS_SUPPRESSED_DESKTOP_NOTE`, and `api_computer_use_invoke` opens no `frame_scope`,
so no capture reaches a live view. A failed read withholds.

**The state and its frame.** Every route answers the `State`
(`available`, `reason` of `""`, `not_macos` or `computer_use_off`, `screenshots`,
`speak_replies`, `preview`, `duplex_voice`, `voice_input`, `slot`, `session_key`, `run`), with its disk reads off the
loop. Each change of the run or its session pushes
`{"type": "desktop_agent_state", "data": State}` to the host owner's sockets only
(`deliver_ws_host_owners`, the envelope every owner frame uses); a teammate's socket
gets none. The frame carries no pixels and no window text beyond the app name.

**The panel** (`website/src/pages/desktop-agent/`) shows one of four faces
(`useIslandView`): the icon, the input row, a run's one-row face and the
opened run, on a transparent window that takes the size of what it shows.

**The icon, and when a face shows.** While the person does not attend to the panel it is
one round icon of 36 pt and nothing else, in every state: no words, no field, no button
and no card. The repository owner decided this; it takes the place of the Stop that
was in view through a whole run. One hook rules it (`useAttention`, `attended`), and
every other rule reads that. The person attends while
- the pointer is over the panel: from `REVEAL_IN_MS` (120 ms) after it came until
  `REVEAL_OUT_MS` (450 ms) after it left, over the still copy of a face too, since the
  handlers sit on the frame around the surface. A touch is a press, not a hover. On an older shell, whose
  window keeps its center (no `pinsPanelOrigin`), a hover opens nothing, since the face would bring Stop
  under a pointer that aims at the ghost: there a press does;
- they hold it (`held`): a summons for the field, a press on the icon or on a run's face, a
  focus they moved there with Tab, or a field they press or type in (a field also takes the
  focus by itself as it comes back, which is no attention). It is let go once the keys
  left the window for `KEYS_BACK_MS` (100 ms, in which the shell brings back those a Tab past
  the last stop took out), as a request goes on its way, and `KEYS_WAIT_MS` (2.5 s) after a summons whose
  keys never came. A press on a button holds nothing, so the panel closes behind a pointer
  that pressed Stop and left. A focus the panel moves (`focusIsCarried`) or the window gives
  back (`focusIsReturned`) holds nothing.

Hidden, or behind a locked screen, nobody attends, and a pointer or a focus counts only as it
comes anew. A summons for the field holds at once, since the shell sends it
before `desktop-agent:panel-shown` and gives the window the keys: the field is there for the first
words, out of view until the window took its size. A blocked microphone, or a voice that is not set
up, holds the panel open when that is first known, never because a run ended: nobody asked for the
panel then, and the ending would count as seen. No face comes under a button held down, so a quick click on
the icon stays a click on it. The hook never moves the focus and never asks the shell for the keys. As the
attention ends the panel closes to the icon, an opened run and a field with words included;
the words stay in the field and are back with the next hover, press or summons.

What the icon says it says by its shape (`orbRuling.ts`), each state by the ring around the
ghost, by the ghost's pose and motion, or by a small mark at its lower right (`iconMark`, the
first that applies):

| The mark | What it says |
|---|---|
| a bell | an approval or a question waits, until it is answered or a Stop is on its way, or a run left a step to the person (`needs-you`), until it was seen; the ghost waves and the ring beats, both again every 1.8 s |
| a microphone, or a speaker | the panel listens, or reads a reply aloud; while the microphone is on it comes before an ending nobody read, which shows once the listening is over |
| two bars | the run is paused |
| a check, a square, a red triangle | the run is done, stopped or not done |
| an amber triangle | something is wrong, or a permission is off: a send that was refused, a voice that failed, Computer Use turned off, a blocked microphone, an answer to a question that could not be handed back, an answer that failed (for as long as its notice stands). There is one approval notice, the chat's own (`useToolApproval`): the latest wins, and another chat starts with none. Its 8 s run only while a face that can show it is on screen (`noticeWaits`), so what came while only the icon showed is there when the person points at it. That a request went another way (approved, rejected or answered by somebody else, or no longer pending) waits the same way, as a status and with no mark, and so does an answer put back in the field. The receipt of the person's own answer waits for nobody. A screen reader hears a notice once, as it comes. The words are on the face |
| a dot | the field keeps words that were not sent |

A run that works, a send on its way and a Stop on its way have their ring alone. A done or not
done ending, or one that left a step to the person, stays until its face or the opened run was on screen, so nobody misses it; once it was
read and left, the icon rests. A stop is the person's own act, before the first step too: its mark goes after `STOPPED_MS`
(4 s). The panel never hides by itself.

A press, Space or Enter on the icon opens the face of its state: the run, the card, else the
field. A card is thus never under a key or a click before the person asked to see it, and no
focus goes to a button of it. Stop is reachable in every live state, a card and a pause included:

| The way | When it is there |
|---|---|
| Point at the icon: the row or the card comes with Stop first | always, but on an older shell without `pinsPanelOrigin` |
| Press the icon: the opened run comes with Stop in its head row | always |
| Tab onto the icon, then to Stop | while the panel has the keyboard |
| The shortcut, pressed again: it stops the run itself | while a shortcut is set and registered |
| Stop in the menu bar item's menu: it stops the run itself | while the menu bar icon is on |

 Tab onto the icon opens
the run's row with the keys still on its orb, and Stop is the next stop: the keys never go to it by themselves. A screen reader loses nothing to the icon: the
status, each new step, a card's question, how a run ended, what a warning is about and an answer that did not land are read from live regions of the page
that no face carries (`DesktopAgentPage.tsx`), and the icon is a button with a name, whose description says that the microphone is on, during a run too.

The icon is alive (`DesktopAgentGhost.tsx`): at rest it stirs for 1.5 s, then nothing moves and no
frame is drawn for 6 to 8 s (`useStir`). In a stir the ghost leans to each side, lifts and blinks, every third time
it looks the other way, and the light around the edge swells while a glint goes round once, all drawn in 20
steps a second. Nothing loops at rest: one endless animation, even one that holds still, has the screen drawn at its full rate, which
cost 8 % of a processor core. Under a mark of its own (a refused send, a run that stopped) the ghost stands still
and only the light stirs. At work it leans into a quicker
move behind which a light follows the arc; done, it jumps once. Every move is one
`transform` or `opacity` of an HTML element, which the compositor plays, so the page's own thread
rests. Nothing moves while the panel is hidden or behind a locked screen, and nothing moves under
reduced motion, where every state still differs by its ring, pose and mark.

**Hiding the panel.** The person takes it off the screen in three ways, each only
while nothing is live: its own button (`HideButton`, a small cross named `Hide Ask Kiro
Crew`), Escape while the panel has the keyboard, and the menu bar's item, which reads
`Hide Ask Kiro Crew` while the panel is on screen with nothing live
("The menu bar item", below). An orb at rest has not got the keys and hears no
Escape, so the pointer needs a way of its own. `faceRuling` says which faces have the
button (`hide`): the orb with no run, every form of the input row, and a run that did not get
done. A live run has none, since its Stop has
that place, and neither has a card, which waits for its answer, an ending whose face goes as the attention does, or the opened run, which closes to one of the others. With no run it stands in the
slot beside the icon, where a run has its Stop, and shows while the person attends to the
panel; else it is `sr-only`, after the
orb in the order, so Tab and a screen reader reach it. An older app whose window keeps its
center (no `pinsPanelOrigin`) has none at rest: the face would grow both ways there and
bring it under a pointer that rests on the ghost. The face grows right for it, from
36 to 70 pt, inside room the window took first, like any other change of size, so the
ghost never moves. On the other faces it ends the first row in a group of its own, always in view. The click that
activates the panel, while another app has the keys, does nothing on the page but on this
button: a person may click only to get to the panel, and Send, a choice or Allow under the
pointer would act. macOS hands the window that click (`acceptFirstMouse`), and
`panel-window.js` stops its press (`before-mouse-event`), one each time the panel gets the
keys by a click, heard without them or within 200 ms after them; keys the shell gave itself
(`show`) stop none. Both the contents and the window tell of the keys, since either can stay
silent on macOS, and no event is trusted to come: once a press was stopped every later one
goes on, until the keys are seen to go, so the panel always answers a second click. The page hears where that
press went down and came up (`desktop-agent:first-click`). It marks the press as input on the
panel, or the takeover check would pause a run for it, and presses the button if both places
are on it (`useFirstClick`), on the still copy too while that covers a face that waits. An older page hears nothing and an older app sends nothing,
so there such a click only activates the panel. While a recording the shortcut sent is still
written down its request goes by itself, so the panel counts as live to the shell, has no
button (`sendsHeard`) and stays at an Escape, and a Stop from the menu bar takes the send back.
What it does and one way back stand in one line (`DesktopAgentHide.tsx`): `Hide.`, or `Stop and
hide.` while the panel listens or reads aloud, then `Open it again with` the shortcut the app
holds now, else `Open it again from the menu bar.` while its icon is shown, else no second
sentence. The app's config answer says both (`registered`, `menuBarIcon`): the stored shortcut
may be another program's, and the icon can be turned off. The page reads it as the panel shows
and again as the pointer or the focus comes onto the button, and names no way back until that
read answers. The line is the
button's accessible description, and the face's last row once the pointer or a keyboard's
focus was on the button for 500 ms (`HIDE_TIP_MS`). It is a row and not a tooltip: a bubble
of the page is cut at the small window's edge, and macOS shows a native one only for the
active app, which Kiro Crew is not while the panel rests over another. It is no wider than
its face, so the button stays under the pointer. At rest it widens the face to 240 CSS pixels
at most, and never past the display's right edge at the page's zoom, where the shell would
move the window left. Beside the voice's stop, and beside any two other
buttons (New or Send, and the switch; a failed voice's two ways out), a hairline sets the button apart, so it stands in a
group of its own.

A click on the panel makes Kiro Crew the active app, whatever it lands on. macOS lets a click
pass without that only on a real `NSPanel`, whose own start sets the window server's bit for
it; Electron's `type: 'panel'` is an `NSWindow` with that style read back, and nothing Electron
offers sets the bit. So the front is given back as the panel hides (`front-return.js`): the shell
reads at that click which app was in front before (`lsappinfo`'s list, front first) and at the
hide opens its bundle, as a click on its Dock tile would. It does so only for a click on the
panel that made Kiro Crew active, while no other app and no other window of Kiro Crew had the
keys since, when the panel hides with the keys, is not asked for again meanwhile, and that app
still runs. Known limits: until the panel hides, Kiro Crew stays in front after a
click, also after Send or Allow, since the keys followed the click and the next words may be for
the panel; and Finder is not brought back, since opened with no window it makes one.

The button
and the Escape that hides are one act (`useDesktopAgentPanel.ts` `hidePanel`): listening,
or a start of it still out, ends as Stop listening ends it, the field keeps its draft and
the window hides. The button also stops a reply read with no session open, which Escape
leaves playing (`closePanel`). They differ in a hands-free session too: there two Escapes end the listening
and a third hides, since a key can be a stray one, while one press on the button does
both, since a click on it is meant. A hidden panel comes back only by a summons (the
shortcut, the menu bar's Ask, the Ask link): no wake, unlock, display change, reload of
its document, gateway restart or settings change shows it, and there is no timer that
hides the orb (`desktop-agent-hide.test.js`, `DesktopAgentPage.hide.test.tsx`).

The document paints nothing from its first frame: on the panel's own path a script in
`index.html`'s head marks `<html>` (`data-desktop-agent-island`) before the body
exists, and a head style outside every cascade layer clears the page's and the body's
background and its ambient wash for that mark. Marked only when the page mounted, the
window would first show the body's background and then fade it out. The
four faces are one surface (`DesktopAgentSurface`): the surface element stays
mounted from face to face, its width and height move from one face's to the
next, and a still copy of the face it leaves (no
ids, test ids, live regions or roles, `inert`, and no pointer events on any of its
nodes) fades out over the new face as the new face fades in. The surface's edge follows
what it shows: a change of face, or of a face's size (a step's words that come or go,
the words of a send that leave, a reply), is one motion (`desktopAgentMotion.ts`
`FACE_CHANGE`, 0.32 s, easing out without overshoot) for the move and both fades, all
started in the same frame and clipped by the moving edge. Words that come grow the
surface as they fade in; words that go fade out with the face's look before the change
as the surface shrinks to what stays, so no frame shows the surface wider than what
it holds. The copy adds up with the face under it (`mix-blend-mode: plus-lighter`, in an
isolated group of the two), so what both show, such as the slot's Stop, stays steady
through the fades. Every fade names where it starts (a face from nothing, a copy from
what it draws), as framer-motion keeps each element's last value and would start a
fade from there. A change while the motion is under way puts the face's look over it,
as a frame last drew it (two changes in one frame keep the look the person saw, and a
frame drew a change only once its paint is past, so a size the window's observer reads
as that frame lays out keeps the look the frame before drew) and at the opacity it
drew, and the move and every fade start again from where they stand, so they still
end together; a new box alone starts the fades again with its move too.
A face that changed and kept its size swaps at once. A fade the surface takes back is cancelled, never stopped
(`DesktopAgentSurface` `Fade`): framer-motion's `stop` writes the opacity it sampled
back to the element on the next frame, after the surface set its own, so a face put
out of view would show again at that value; `cancel` returns a face to out of view
and a copy to full view. The ghost and the surface's edge sit on the surface, not on a
face, so the ghost stays in the same spot the whole way. The surface sits at the
window's top left with one corner radius for every face, 18 pt (half the orb), so a
one-row face is a capsule and the orb a circle. Every face
keeps three columns: column A (0 to 36 pt) is the orb, the ghost's 22 pt art in its
36 pt spot with its ring; column B (40 to 64 pt) is the slot, 24 pt tall, that
holds the one stop for what is live (Stop, or Stop listening or Stop reading, each
a button that widens past 24 pt where it shows its name) or the glyph that says how
something ended (a check, a warning triangle, a quiet square, a slashed microphone, each in a
tinted 24 pt circle with no edge); column C (from 72 pt) holds the words. Every first row is 36 pt tall.
The orb's ring, the slot and the menu bar item's face read one ruling
(`orbRuling.ts` `orbRing`, `orbSlot`, the glyph where no stop stands, and `trayFace`), so they never disagree. The
ring is a 2 pt circle of radius 14.5 pt around the ghost, 1.5 pt inside the face's
edge, with its own shape for each state, so no state rests on color: a full ring that
breathes while the panel listens and one whose width follows the voice's level while
speech comes in, a filled one while a reply is read aloud, a quarter arc that turns
while a send is on its way and a three-quarter arc while the run works, a dashed amber
ring while it is paused, a dashed muted one that turns while a Stop is on its way, a
full muted one once stopped, a green one that draws closed once done, a red one when
not done or when the voice failed, and a 3 pt ring that beats twice, again and again, while a card,
or a step a fast run left to the person, waits. It is lucide's `Circle` drawn at 36 pt (`DesktopAgentGhost.tsx` `OrbRing`), so
each length in `desktopAgentIsland.css` is in its 1.5 pt units. Under reduced motion
each ring rests in a still form. The ghost's pose
(`desktopAgentIsland.ts` `GHOST_POSE`) is pose-2 at rest, pose-6 while listening,
pose-1 while a reply is read aloud, pose-5 at work, pose-4 paused, pose-7 stopped or not done,
pose-3 done, and pose-8 while a card, or a step a fast run left, waits on the person. A new pose dissolves in over
the one it replaces (`DesktopAgentGhost.tsx` `Pose`, 0.18 s, from .85 of its size): the
two add up (`plus-lighter`, in the art's own group) until the old one has faded out,
and a pose that comes back while it still fades out comes in as a new one,
so the orb never shows no ghost, and the box the art bobs in stays mounted when the
work starts or ends, so the art is never drawn anew. Under reduced motion the poses
swap at once. The ring, the ghost and the
slot's glyphs are `aria-hidden`; every state also has words or a control. Under
reduced motion the surface takes each size at once and the faces swap without a
fade; it is still the one surface. Each summons brings the orb's ghost and ring in
from under the menu bar, 6 pt down and from .6 of their size about the orb's center,
in 180 ms (`desktopAgentMotion.ts` `useSummonEntrance`), while the surface takes the
face's size. The move is on the ghost's spot alone, which nothing measures, so the
window is never told a scaled size; under reduced motion it stands still. A summons
(the shortcut, the tray's Ask) shows the typing face: the ghost, the field, Send once there are words, and the input switch,
plus New while the field is empty and there is a last chat to leave; in voice mode it shows a listening face
([The hands-free voice session](#the-hands-free-voice-session)). The typing face is
272 pt wide, and the first time its words pass the field's width it takes the widest
face, 340 pt, and then scrolls; its left edge stays, so the text never slides. The
field's width is read after each layout, with what shares its row (Send comes with
the first word), so words typed, pasted, heard or given back by a refused send all
take the wide face the same way (`DesktopAgentFieldRow.tsx` `FieldRow`). As the keys
leave the panel it folds to the icon with its words kept (above), unless the pointer is over it. The icon (`RestOrb`) is named
`Ask Kiro Crew`, or `Steps` while a run is live or just ended, and a press, Space or Enter on it
never opens the microphone. The field takes the keys with no scroll
(`preventScroll`), and so does every control the keys are carried to; the surface and
the page around it clip and never scroll (`overflow: clip`), so no focus and no
`scrollIntoView` in a face slides the ghost or Stop out of view while a face is larger
than the surface or the window. Only a face's own boxes scroll (a card's body, the step
list). The typing face, the listening faces and a failed voice's are one row with one
field (`FieldRow`): the field stays the same element through a change between them, so
the keys, the caret and a word being composed stay in it. Where other words stand in its
place (a reply read aloud, a failed voice) it is off the screen (`sr-only`, marked
`OUT_OF_VIEW`) and still takes what is typed. The field's focus cue is the surface's own
edge (the ring color, its halo inside the edge), drawn only while the field holds a
keyboard-style focus (`:has([data-desktop-agent-field]:focus-visible)`,
`desktopAgentIsland.css`); any other control inside keeps its own ring, for the
keyboard alone, so a press on a card's answer or on Stop draws no ring around the
panel. When the control that holds the keys leaves the screen or turns off, with its
own press, with the change that press makes, with a change in the run or with the
face it was on, the keys stay in the panel (`useFocusCarry.ts`), moved by
`carryFocus` (`lib/quietFocusReturn.ts`): with the ring only when the person's last
input was a key, never after a press or a shortcut from outside the page. The focus
events that move fires are the panel's, not the person's (`focusIsCarried`), and so
are those of a window that gets the keys back: the browser tells the window, then the
element that has the focus, before the shortcut the shell sent is heard
(`focusIsReturned`), so the control that had the keys has them still and nothing was
looked at. Each
control says where they go (`carryAs`). Pause and Resume
give them to the one in their place now, else the face's orb. The input switch and the
voice's stop (`VoiceStop`), which take each other's place as listening starts and ends,
give them to the one on the face now, else the orb; Send what you said and Retry on a
failed voice do the same and take none, since their presses send and listen; only the
Send of the same words, drawn anew on the next face, takes back its own. The
field and its Send give them to the field of the next face, else to its orb, which
gives them back to the next field there is unless the person pressed something since.
A key still held when its press moved the keys presses nothing on the control that
took them: its repeats are dropped until it comes up. On a face whose orb is no button
(below) the face itself takes the keys an orb would, where only the face's own key does
anything. Any other control
gives them to the answer that commits nothing in a card that stays (`CARD_FOCUS`: the
approval's Deny, a question's choices), else to the face's orb, else to the field.
They never go to Stop, Allow, Submit or another's Send what you said, and a card that comes
takes none, so a stray Enter commits nothing; with nowhere to go yet (a card's face
has no orb and no field) they wait for the next face, or for the control itself to turn
on again: Allow, off while its answer is out, has them back when that answer did not go
through, unless the person pressed elsewhere meanwhile. A blur that leaves its control
on screen and on moves nothing, and a control that turns off loses the keys as one
that left does, since the browser takes them off it. So the keys never fall to the
page (`DesktopAgentPage.keys.test.tsx`).
The switch shows and names what a press does, the input it switches to (a mic and
`Switch to voice` while typing, a keyboard and `Type instead` while voice), and is
never a pressed toggle; its tooltip is the native one (`title`, the same words as its
name), which the system draws outside the panel's small window, where the in-page
hint would be cut by the window's edge. New shows its word beside its icon on the
typing face and in the opened run's head row.
A send closes it to the icon, whose ring turns. Attended, a run shows its one-row face
(`DesktopAgentOrb.tsx` `Mark`): the orb with
its ring, Stop in the slot for the whole live span, a send still on its way included
(its words stay beside Stop until the send is answered, then leave in the surface's
one motion as it shrinks to what stays), and in column C the
newest step's words, one line with an ellipsis, or the status words before the first.
Each step is heard as it lands, on the icon too (`desktop-agent-step-said`, `aria-live=polite`), and never a step of the run before: from a send until
`ask` has readied the chat the feed is still that run's (`useIslandView` `stale`), so
until then no step shows as the new run's, is announced or spins in its list. Every face of a run, live or ended, says that a press
on its orb opens the run: a small chevron after its words (`DesktopAgentGhost.tsx`
`OpenCue`, `aria-hidden`, since the orb's name and `aria-expanded` say the same), and at the first line's end when a done run's reply shows.
It is no control, so the row keeps its one control beside Stop. A paused run shows Stop with its word, `Paused · {step}`, and Resume, a text button, at the far
end, the step only in full: the dot and the step are one box that does not break,
and one that would start a line of its own is left out before the paint
(`PausedWords`), so the face says `Paused` alone, as wide as that word, never a step
cut short of its object (the chevron opens the run, where the step is in full); and a Stop on its way shows `Stopping` with Stop busy (a small spinner,
lucide's `Loader2`, in the slot, which keeps its box). Stop comes first in the DOM and the
orb last, so Stop is the first tab stop; the orb (`Steps`, `aria-expanded=false`)
sits at the face's top left by position. A Tab past the last stop, or a
Shift+Tab before the first, takes the focus out of the page, and the shell brings it
back to the other end (Stop, or the orb) in a later task; that Tab counts until its
key comes up, so the face stays through it, and the order stays
Stop, the orb. Pause is on the opened run's head row. A press anywhere on the face but its controls (Stop, Resume,
Stop listening and the Send control for kept words: each takes its own press), that
is the orb, the words or the room between them, or on its
still copy while the face changes (below), opens the island on its release
wherever the release lands (`DesktopAgentOrb.tsx` `useCapsulePress`): the document
hears the release in its capture phase, so the press still opens when the words under
the pointer left or the face changed to another before the release; a
cancelled press (`pointercancel`) opens nothing, and a newer press replaces one still
held. Not on `click`, which the browser drops when what is under the pointer changed
between the press and the release; the orb is the face's keyboard control, and
the ghost's art takes no pointer events.
A face that waits for room lies under a layer that takes the presses meant for it. A press
already held as it comes ends on the control it began on, as when a step's words grow the
face under a press on Stop, and a press on the copy of Stop is Stop's, which has one place
on every face of a live run (`DesktopAgentSurface` `takePresses`, `stopUnder`). The words
of a run's face take no pointer events, so the pointer is on the face, which stays, and
its leave is always told; a control that goes with the pointer on it counts as a leave.
What each face says and which controls it holds is one pure function of the panel's
state and the face, `faceRuling` (`faceRuling.ts`); every face renders from it and none
has an order of its own. What a run's row says is the first that applies: a Stop on its
way (`Stopping`), a pause (`Paused`), the person's words on their way, the newest step, or how the run
ended. Kept words are not in that order: they have a row of their own under all the
others (`KeptRow`), on every face but the orb, and change none of them. Four rules hold on
every face. A live run has its Stop. A microphone that is on, or a reply being read
aloud, has a stop of its own (`VoiceStop`: two buttons, so a press begun on one never does the other's, as Pause and Resume are: Stop reading while a reply is read, then Stop
listening), never the run's. Kept words show `Not sent` and their Send. And a row holds
two buttons at most, the orb counted where it is one, but for two rows that hold
three: a paused run's (Stop, Resume and the orb), the opened run's head row while it is
live (Stop, Pause or Resume, and the orb). The request's holds Send while the field holds
words, else New once a run left steps or a reply, and the switch or, in its place, the
voice's stop. With the button that hides the panel no row holds more than three.

The voice's stop stands in a live run's own row: both stops keep their whole word, the
level bars stand between the two while they fit,
and the ghost is no button. While the run is paused and once it is
over, the voice has a row under the run's (`VoiceBar`, `desktop-agent-voice-bar`), and
the orb stays a button. Under a card, an approval and a question alike, that row is the
card's last, below a hairline, so the microphone can be turned off
while the run waits. The opened run has the voice's stop on its field row and kept words
in their row under its head. A run's face opens by a press anywhere on it that is no
control, by its orb where that is a button, and by the Down Arrow (`OPEN_RUN`,
`aria-keyshortcuts` on the face and its Stop), in or out of a session.
`faceRuling.test.tsx` holds the rules over every face, run state, voice state, kept
words and card, checks that the faces draw what the ruling says, and lists each control
the panel had before that a face no longer has.
The island, the opened run, is 340 pt wide. Its head row holds Stop in the slot (once
the run is over, the glyph of how it ended and New), the status words in `--muted`,
and the orb (`Steps`, `aria-expanded=true`), which closes it. The chevron ends the row,
pointing up (`OpenCue` `open`), and the orb's button is that whole row under its other
controls (`OrbButton` `wide`), so a press anywhere on it closes the run; the second click
of a double-click, whose first changed the face, is no press on an orb. Then come the steps in 26 pt
rows, their glyphs in column B and their words in column C, with the current step
shown once, with its spinner, and no control in a step row; then, under a hairline, the field, whose words
steer into the running turn so the person can guide the run. The orb or Escape close
it back to the one-row face, and Escape never stops a run. An approval or question
card is a face of its own (`data-card`) that opens from the calling icon as the person attends, under the
unmoved head row with Stop in the slot, and holds until it is answered; a card taller
than the room scrolls only its body under that head row, so Stop stays in view. One card at a
time, the approval first; the ghost waves (pose-8) and the ring beats. Once it
is answered, the panel goes back to the run's face, or to the opened run if the
person had it open. An error during a run, or an approval's notice, opens the island once while the person attends. A Pause or Resume that did not go through is
an error of the live run alone (`controlFailed`): once the run is over nothing is left to
pause, so the line goes and the run ends as it ended. A run that ends done
or stopped by the person shows the one-row face with the done or stopped pose and a
check or a quiet square in the slot, and for a done run the reply's plain words in
column C, three lines at most
(`stripMd` over the reply the feed carries, which is the words the chat shows for its
row: `desktopAgentSteps` `replyWords` runs the parsers `AssistantMessage` runs, in its
order, so inline thinking, a choice marker such as `[OPTIONS: a | b]`, a discussion
card's marker and steering acknowledgments never show in the caption or the island's
reply) for as long as the person attends; one that ended
not done (the run's own error, its last step failed with no Stop from the person,
a fast run whose end line says so, Computer Use turned off) keeps the stopped pose, a warning triangle in the slot (the
menu bar's `notdone` art, since a cross in a disc reads as a close button), `Not done` and
then the step that failed in `--muted`, in full up to three lines as a reply is. One that left a step to the person as it should
(`needs-you`, from the end line's `meta.ending`) is no failure: it has the ring and the pose of a waiting card, a bell in the slot, `Needs you`
and the line that names the step, whole and not cut at three lines (a very long one scrolls in the opened run), the bell on the icon until it was seen, and it stays in the same way (`endingStays`). The opened run's head row shows the same glyph and
word while the microphone is on too, where the status line says Listening. The caption is the reply, or the failed step's
words when no reply came after that step (`replyLast`), never an error (`useIslandView`): an error shown as a run ends (the
run's own, as a chat that could not be read, or a capture's, the voice's
or the listening that stopped) is the ended face's error line under its words, an
inline `ErrorNotice` at the words column (`Mark`, `desktop-agent-ending-error`), at
most three lines, as the reply over it (`line-clamp-3`), with the whole text as its tooltip and in the page
for a screen reader, and in full in the opened run. A capture's error
leaves the ending as the run made it. An ending is unread (`useIslandView`
`unread`) from when it comes until its one-row face or the opened run (its steps and reply, not a card's own face, `cardFace`) was
on screen; under a person who attends it is read as it comes. All of it goes by one rule (`seen`):
the panel is in view and its surface shows that very face, which it says in every commit (`DesktopAgentSurface`
`onShow`), so a face that waits for the window's room reads nothing, and a run closed
before it showed stays unread; a badge comes to the menu bar item only with that word too. An unread one stays so until then, or until a summons, a new run or a way out of that run, and the icon keeps its mark and the menu bar item its badge meanwhile.
An ending is of the run on screen only: New, another chat, another request or a chat whose rows went takes the badge
with it, and a run that starts takes the one before with it, so each of several runs in one chat is judged by itself (`endedRun`), and the next summons shows the input; a read of the history that stamps the same request anew does not.
A summons while an ending is unread opens the ended run with its field; any other
summons shows the input. How a run ended (`islandEnding`) is also what the status line and the opened
island's row say and the pose its ghost takes, whatever reason the State gives: a turn
that ended on a refused step reads `Not done`, never `Done`, and a run the person
stopped reads `Stopped` even when its last step failed, since the Stop refuses the
card that step waited on. The page fits the window to the surface
(`useIslandFit`) so the surface never draws past the window's edge. A panel document
shows nothing and takes no press until the window took a size it told
(`IslandFit.placed`: any answer but `false`), or gave no answer within
`WINDOW_GROW_WAIT_MS` of the mount: the frame is at no opacity and takes no pointer
events, still in the document and not hidden, so a field that holds the focus keeps
what is typed. A document that replaced one (its renderer died, it reloaded, it
navigated) starts in the window at the size the one before left it, so it never draws
into a window of another face's size. Its room is the
size the window last answered `true` for, narrowed at once by any smaller size the
window is told since; a size asked for and not answered yet is not room. No face is
in view past the room, and none past the surface but on the surface's way to a box
that holds it, as it fades in. A face that
needs more room first asks the window for the union of the new size and the sizes the
surface was given and reached (`desktopAgentAPI.setPanelSize`, an `invoke` the shell
answers `true` once the window has that size, `false` on a refusal or when a newer
size replaced it). Until the window answers, the new face is held (`IslandFit.held`):
it waits out of view (`data-away`, at no opacity, still in the document, so its field
keeps the focus and the words typed), and what the last frame showed stays over it,
still, on a layer that takes the presses meant for the face: each copy over the face
where its fade stood (paused, so nothing is written), and the face's own look as that
frame drew it, at the opacity it drew. On `true` the surface gets its new box and the
face comes back in view: the surface grows to it as the copies fade out from where
they stand and the face fades in, in the one motion. What the copies show stays the
whole time the face is away, so the surface is never empty and never shows a look no
frame drew: a face held just as it began to fade in, with a copy of the words it left
still in full over it, keeps those words, not its own look in full. A face put out of
view again while it fades in is covered the same way, and comes in the same way once
the window has the room. A press on the layer is a whole click, down and up on one thing
(`DesktopAgentSurface` `pressCopy`): dragged away or cancelled it does nothing. Each
control of a face has one name for what it does (`desktopAgentActs.ts` `actAs`: Stop,
the voice's stops, Pause, Resume, New, both sends with the words they send, the input
switch, Retry, Open settings and the orb), and a click on a copied one is its live one's
of that name, wherever the face under it has it, or nothing when it has none, as when a
Send's words went. A card's answers have no name and take no press through a copy. The keyboard goes by the same rule while a face
waits, or before the window took its first size: Tab stays where it is, words typed still land in the field, and a
key's click, or a screen reader's, does only what the copy shows a control for (`DesktopAgentSurface`). The
background of a copy of a run's one-row face opens the island (`coverPress`); any other
copy's does nothing, so no press lands on a control nobody sees. A `false`, or no answer
within `WINDOW_GROW_WAIT_MS` (2 s),
shows the new face anyway, kept to the room (`IslandFit.clamp`, `roomStyle`): the face
lays out no wider or taller than the room, the width and height caps of the island, a
card's face and the input row, and the typing field's width, read the room
(`--da-room-w`, `--da-room-h`), so the words wrap inside it (the island's step list
gives up its height first and scrolls), and anything still larger scrolls inside the face;
the window's edge never cuts a glyph. A face kept to the room is measured with its
limits lifted, so it still asks for its own size, and a `true` that comes after the
wait grows it. A face that needs less room shows and gets its box at once, and the
window takes the smaller size once the surface has settled at it; a larger size asked
for before then wins, and the smaller one is never told. A newer size replaces an
older one in the page and in the shell: a size from the panel's own top document takes
the place of the one waiting for its turn in the panel's queue, and of the one at the
gate on its turn (the newer takes the gate's answer for the same document, with no probe of its own), and the older answers `false` and
is never set, so a burst costs one resize and a shrink told just before a grow is
never drawn. Under reduced motion the same holds with no fades. The shell clamps
each size (`panel-window.js` `clampPanelSize`, width 36 to 480, height 36 to 360,
rounded up); its first size, before the page told one, is the 36 by 36 orb
(`PANEL_ORB_SIZE`). Those are CSS pixels, and the page has the dashboard's zoom, which
Chromium keeps for the whole origin, so the shell turns them into points at the page's
zoom in one place (`inPoints`), the orb it centers too, and the page tells its size again
when its zoom changes, or when the room its window has of that size is not the one
the shell answered (a display that got smaller or larger). A display that holds less than the size at that zoom answers the
room the page has in CSS pixels in `true`'s place, and the face keeps to it as to a room
after a `false`. It keeps the window's top-left corner where it placed it, so a
face grows right and down and the orb never moves, and sets the bounds at once: the
window never animates. The preload says so with a literal flag
(`desktopAgentAPI.pinsPanelOrigin: true`, as `linuxAppMenu` does for the Linux menu),
and the page pins its frame at the window's left edge only when the flag is there
(`DesktopAgentPage.tsx`). An older shell, which keeps the window's top edge and
horizontal center on a new size and has no flag, gets a frame centered in the window,
so its faces grow both ways around the orb as before, and the orb does not jump. The corner is the orb's spot (`panel-placement.js`
`placeOrigin`, pure). Its left edge is the display's center minus half the orb, so the
orb is centered on the display's `bounds`, not its work area, because a notched Mac's
camera housing is centered on the display; the edge stays 8 pt inside the work area's
sides. Its top is the display's top plus the menu bar's height plus 8 pt. The menu
bar's height is the one the display shows now (`workArea.y - bounds.y`) when it is
above 0, which `rememberInset` keeps by display id. With the menu bar hidden (a
full-screen app, or the menu bar set to hide) the remembered height is used, and a
display never seen with its menu bar takes 38 pt when it is built in (taller than any
camera housing) or 25 pt otherwise. So the orb is never behind the housing, and a menu
bar that slides down never covers it. No face is wider than the work area or taller than its room under the menu bar,
and one wider than the room right of the orb moves left only as far as the work area's
edge needs. A display added, removed or changed while the panel shows places it again
on its display while that display is there (by id, from `screen.getAllDisplays`), and
on the display under the pointer once it is gone, so an undocked display never keeps
it. The page is told so as at a show (`desktop-agent:panel-shown`), and a card's buttons wait their time where they are now. On macOS it draws the window's shadow again after every fit, a size the window
already has included, because the surface changes shape inside it. The window has no corners of its
own (`roundedCorners: false`): with them macOS draws the shadow and the rim around it for a rounded
square, not for the page's circle and bars. The corners around those are clear, and macOS gives a click
there to the window all the same. So while the pointer is over one the page says so
(`useClearCorners`, `desktopAgentAPI.passClicks`) and the window lets clicks through to the app under
it (`setIgnoreMouseEvents` with `forward`), and the moves still reach the page, which takes the clicks
back as the pointer comes onto the face, leaves the window, or the face grows under it. The page asks the
browser what is under the pointer, on each move and each change of size, with no timer; a button held
down changes nothing until it comes up. Such a corner is no part of the panel for the hover either. Kiro Crew keeps its Dock tile, which a
person clicks to show the main window, and stays the active app while the panel shows
and after it hides: on macOS the call that puts the panel on every Space and over
full-screen apps (`setVisibleOnAllWorkspaces` with `visibleOnFullScreen`) would make
Electron turn the app into an accessory, which takes its tile out of the Dock and makes
an active app hand activation to the next one, so a panel summoned from the main window
would lose the keys. The panel passes `skipTransformProcessType`, so the process type
never changes; the `type: "panel"` style alone keeps it over full-screen apps. The
desktop window host's overlays and anchored panels pass it too (app-kit-platform.md §35).
The colors are the theme's tokens in light and dark,
and a theme or mode picked in the main window repaints the panel at once (themes.md,
*The desktop agent's panel follows the main window's pick*); the poses are `GhostPoses`. Every send receipt status has its own ruling, an
exhaustive switch: `dispatched` confirms the row and shows the run as
on its way until the gateway says more, `queued` (which this gateway does not answer to the
panel) drops it for the chat's queue row, `unknown` changes nothing, `refused` and `transport-error` give the words
back with the error, or with the reason the chat did not take them, and read the State again: no run started, so there is none to stop. `response-late` with `unsent` (a Stop cancelled the POST)
gives the words back and nothing else. Any other `response-late` shows the line "Not
confirmed yet" and reads the chat's echo, its turn, the State and
`GET /api/chat/slots`. The field's words come back at once; other words (an
utterance's, a question card's answer), and the field's while a hands-free session is
open, come back only once that read has nothing to say. Words count as taken when their row
shows in the chat, or when a turn runs there: the run is kept and the field's
words leave it again. Nothing says that words were not taken, since they can still be on
their way: the words, the line and Stop stay, and the run reads as on its way, until the row
shows or the gateway has taken a Stop since the ask (`run.stops` of the `State` against
`stops` in the ask's answer). A Stop that failed, the menu bar's too, moves no count. Stop is
on screen while a run goes on or is being ended, and for such a request
(`DesktopAgentPage.helpers.test.tsx` holds the table). A steer (the field's words while the
turn runs, an utterance meant for the agent during a live run, a native question
card's answer) carries a minted `sendId`, and its receipt follows chat-core's one
steer policy (`applySteerReceipt`), as the chat's own steers do: the panel decides no
steer's outcome itself. A `response-late` or `transport-error` whose echo with that
`sendId` already reached the chat (`selectSendConfirmed`) stays sent, with nothing
handed back and no line; otherwise `refused` and `transport-error` give the words back
with the error and `response-late` gives them back with the line. The turn a steer
goes into holds the run, so no Stop releases a hold for it. Nothing is ever sent again on
its own; words a send or steer did not deliver come back into a focused field. A send
that hands its words back is no run's ending, so once nothing runs they show on the
typing face, never on a run's face with an earlier run's steps and reply: `useIslandView` takes a live span's
ending only from a feed that is not the one the span started on (the request it follows,
`DesktopAgentFeed.request`, its steps and its reply), in whatever render the span ends. The field's words are held in a ref its one writer sets, never from a render,
so a render that skipped a pending update cannot hand back words the field already
let go of. They outlive the panel's document: on `pagehide` (a quit, a relaunch such
as the Permissions card's **Restart Kiro Crew** or an update's **Restart now**, a
reload) words that are not blank are parked in `localStorage`
(`UNSENT_WORDS_STORAGE_KEY`), and the next panel document starts with them in its
field and removes the parked copy, so they come back once. With a hands-free session
open the session says which words those are (`useHandsFreeSession` `draft`, a read
with no effect): the field its `restoreField` check would leave, which is the field
from before the utterance while the field holds exactly the voice's last write, and
the field as it stands otherwise, with words a send handed back joined to either. So
an utterance in progress, which no check has judged, is never parked. With no
session open the field is parked as it is, push-to-talk dictation included, since
only the person speaks to the field then. A page shown again from
the back/forward cache removes it too, since its field still holds them. A send while the panel has no State yet (its first read still out or
failed, and no frame since) keeps the chat `ask` readied and the run it set going in
the panel itself until the first State arrives: the chat's rows show, the status
reads `Working`, and the run keeps its Stop in the panel, the tray and the shortcut. A
`response-late` send no turn took then counts that run as held and releases it.

The step feed is the request the person sent last: what follows the newest user row
that is not a steer (`meta.steer`), since a steer guides the running turn and starts
no request; a steer the gateway took as a new turn starts one. Its step feed shows a check
only for a call whose row the gateway marked done and that did what it asked; the
step running now has a spinner and a call that did not return an open circle. A call
that was not done has a cross with the word `Not done` for a screen reader, whatever
`meta.done` says (`desktopAgentSteps.notDoneCalls`, by `tool_call_id`): a `Refused:`
sibling row (a denial or a refusal before the call ran), a permission row resolved
as a rejection or `expired`, a tool-log entry marked rejected, or an answer that
starts with `Error: ` (`ERROR_PREFIX`, the hold's refusals and every failed call), in
the row's `meta.output` or the live tool log. The last step of a paused run has a
pause glyph and of a stopped run a stop glyph, each with its word (`Paused`,
`Stopped`) for a screen reader. Consecutive steps that read the same (the same tool,
app and key, and the same mark) are one row with a count such as `×6`
(`desktopAgentSteps.stepRows`), which keeps its first step's id, so six clicks in
one app take one row; a step still out is its own row until it returns. The feed
keeps its newest row in view as steps, the
reply and the run's end arrive (a reply already finished when the island opens shows from its top instead), unless the person scrolled up more than 24 px from
the bottom; it then stays put until they scroll back down, and an empty feed follows
again. The reply, about three lines and then it scrolls (the end line of a fast run that is not done shows whole while the opened run has the room), follows its newest words the
same way. Both hide their scrollbars at rest and fade the edge that hides more of
them, as the cards do (`useScrollEdgesY` with `edgeMask`, marking `data-more-above`
and `data-more-below`), measured again each time they follow: at the newest row the
top, where the start is out of view, and the foot once scrolled up. A running run reads as done once the chat's turn ended with its reply in
and no sub-agent of it works, by the State's `run.helpers` or their own frames, whichever comes first (a send that is out keeps the panel live by itself): the gateway ends a running run right there (`hold.turn_ended`),
but the State frame that says so can come after the chat's own end, so the head row
then drops `Working in`, the step's spinner, Pause and Stop without waiting for it. While
the turn still runs or the reply still streams the run stays live, so Stop stays; a
paused or stopped run stays as the State says. The status reads `Stopping` from a Stop until the run is no longer live, and
so does a live run the State says was stopped for any reason but Computer Use turned
off (`panelStatusKey`), whoever sent the stop (this panel, the shell, or a panel
document before this one): while its chat's turn still winds down it reads
`Stopping`, never `Working`, and keeps its Stop. A capture, or an open hands-free
session, reads `Listening` only while no run is live: while one is, the status, the
ghost and the one-row face's words are the run's (`Working`, `Paused`, `Stopping`),
though the microphone stays open. While it listens and a reply is read aloud
(`chat.voicePlaying` or `chat.voicePreparing`, from the request of its first sentence
until it ends or is stopped, also while its next sentence loads), the status reads
`Reading aloud` instead, the words of the chat's own playback bar, and the ghost takes
its reading-aloud pose (pose-1) under the speaking ring; the listening face then shows
a waveform glyph and `Reading aloud`, then the chevron
that says its orb opens the run the reply answers, and the opened
run's field says `Reading aloud` as its placeholder.
Stop is the danger button, not the primary one, named `Stop` throughout: the
chat's danger-edged button (`Btn` `danger`) in the slot, 24 pt tall, with a small
square and the word `Stop` beside it, on every row that has it: the opened run's head
row, a card's head row and a run's one-row face, beside Stop listening too. No slot glyph has an edge or Stop's classes
(`DesktopAgentOrb.test.tsx`), so Stop never reads as how something ended. The chat's own slot-scoped cards render in the
panel in compact faces on the panel's columns, answered as in the chat. A question an
approval took the face of comes back at the first question still open, its answers kept
(`useQuestionCard` `resumes`). The approval
(`DesktopAgentApproval.tsx`) shows the request in `--text-strong`, in full and never
cut, under a head row that holds the run's Stop and what the card is, `Needs your OK`
(`card_needs_ok`; `Stopping` once a Stop is on its way), so a request long enough to hide its answers below still says that one is wanted; then Deny and Allow at the last row's right end. The request and its
answers are one body that scrolls, so Stop stays in view. A card taller than the room
keeps Deny in view as well, in a row under the body, and Allow (or `Choose how to
allow`) at the end of what is scrolled; until that end is in view, two short lines beside
Deny say so (`allow_at_end`: `To allow, scroll to the end`), in Deny's own height, so the person passes the whole request on the
way to it (`useTooTall`, which reads the body's height with Deny's row counted as room,
and puts the two side by side again only once the body got shorter and fits). The card is 248 pt wide and growing to
340 for a longer request; Allow lands well clear of Stop, to its right and on the
row below. The card spans its face, so a notice under it that widens the face (a
decision that did not land) keeps Deny and Allow at the face's right end. An approval that would override a security rule takes the 340 pt card,
titled by the rule family's line in the warning's color (`approvalTitle`, which the
page also says as the card comes), since its request is the command. Under the
title is the chat's own warning (`DenyOverrideDropdown.tsx` `DenyOverrideWarning`,
`compact`, `role=alert`): `It has not run.`, the command in mono, the one place it
shows, capped at 96 pt with its own scroll and never cut (a region named `Command
waiting for your choice`), and the rule's Details, collapsed (`Technical details`:
the rule's own description and `Rule: {id}`); `compact` leaves out the family line
and the command's visible label, which the chat's card shows. Then Deny and `Choose
how to allow` in one row. That control only shows the two scopes, Allow once and Allow for
this session (named for the rule's family, as in the chat's menu), and hides them
again (`aria-expanded`); they come under the row, in the card's own flow, full width
with their words wrapping, so the panel's own sizing grows the window to hold them.
Nothing covers the command, each scope reads in full, and a card taller than the
room scrolls its body to bring them into view. The refused command runs only from a
scope picked there, one deliberate step away. When the server takes one answer only
(`approvalDenyOnly`), that answer is the button, under the same arm, on a line of its own
when it names the scopes a yes covers (`denyOverrideSessionScope`). An ordinary card's
Allow says the same when a yes covers more than this call (`sessionAllowLabel`). A cloud
command that cannot be undone says so over the answers with the catalog's reason, as an
alert (`HighRiskLine`), and its Allow is outlined, not filled, in every approval mode, as in
the chat: outside Trust by the gateway's mark on the call (`soft_confirm`,
`soft_confirm_why`), under Trust by the scopes a yes covers (`coversIrreversible`). Outside
Trust that Allow reads `Allow once`, as its line names it. A shell call whose title is not
the command itself shows it in the same box, and its other arguments, a working
directory say, in one of their own (`approvalBoxes`, `callPayload`), never the agent's
own reason for the call (`isToolPurposeKey`); two boxes each show their name, a first-use AWS card
shows the gateway's text there, which names the account and role, a call titled in the
agent's own words names what the tool says it does under them (`approvalCall`), and a
sub-agent's spawn says why it asks. The body and the
command's box hide their scrollbars at rest, so each fades
the edge that hides more of it (`useScrollEdgesY` with `edgeMask`, the chat's
command cue, marking `data-more-below` and `data-more-above`): the foot while more
lies below, the top once scrolled, so a cut never reads as the card's end. Only the
compact card's command box has the cue (`CompactCommandBox`): the chat's override
card keeps main's box. The question is
`PendingQuestionCard`'s `compact` variant (`CompactQuestionCard.tsx`, 340 pt): a head
row of controls (Stop in the slot, then `Has a question` (`card_has_question`), or `Stopping` once a Stop is on its
way, as on the run's face, and, on several questions, the pages),
then the body that scrolls under it: the question, the agent's header as a quiet
uppercase prefix before it, at most 96 pt of it with its own scroll, so the first choices show under a long one, then its choices as pills with a
check on the chosen one (boxes for `multiSelect`, one under the other, any number on). When a choice says
more (`description`), the choices stand one under the other, each description under its
label in `--muted`, in full, as the chat's card shows it; the body scrolls past them.
The label is the choice's name and the description its `aria-describedby`. The body and the
question each cued by the same fades. Under the body, pinned as main's panel pins its
Dismiss and Submit, one answer row with Custom answer (also its placeholder), Dismiss
and Submit, or Next until the last page, so they are in view whatever the question's
length; in a room too short for the answer row and 48 pt of the body, the two scroll (the edge that hides more fades)
together under the head row, so every answer stays in reach. The harness reaches each
answer of the longest cards with the wheel and with Tab, in every shipped language and
at four heights (`desktop-agent-reach-scenes.mjs`). Several questions page in the head (`1/2` between Previous question and Next
question), and the last page says `{n} still unanswered` under the answer row; `{n}
characters left` shows only in the answer's last 20 characters. Under the answer row
a quiet note says what Dismiss does, since the agent's question tool reads a
dismissed card, every question on it, and carries on: on one question
`dismiss_hint_short`, `Dismiss: the agent goes on without your answer.`, and on
several `dismiss_hint_short_all` in the catalog's plural forms, `Dismiss: the agent
skips all {n} questions and goes on.`; the selection rule is said to
assistive technology only.
Without `compact` it is the chat's full card; both answer through the chat card's
rules (`useQuestionCard`). Nothing on a card takes the focus when it comes, so a stray Enter
answers nothing. The controls that commit an answer (Allow, the override card's Allow
once and Allow for this session, Submit, Next, and Enter in the custom answer) take no press for `ARM_MS`
(500 ms) after one of them appears, moves, comes into view or changes what it does, whatever
the card's outer box does (`pressArm.tsx` `usePressArm`,
which holds that time and the attribute it waits on, `AWAY_ATTR`, as its own, for every
card, the panel's permissions card with its Allow and Restart included; each such control is
marked `COMMITS`, and the place of each on the screen as it is laid out (`laidOut`: its parent's box and its own place in it, which its own shrink while it is held down does not change, so a press of any length counts), the part of it in view and its words are
read on every render, on a scroll by a wheel, a key or a script, on a resize of any box
from the control up to the face and of the window, and again at the press. So the scopes that
open inside a card at its full height, Details that open or close, a line or a row that comes
or goes, a page, another card in the same place and a move the shell made
(`setBounds`, which fires no resize and renders nothing) all start the time
over. A press counts only on
a control all of which shows, or that fills its room when it is larger (`inView`): one on
the edge of a control that is cut off commits nothing and brings it into view. A press counts from where it
went down: one begun while the time ran, by the pointer or by Space, commits nothing. The second click of a double-click never commits, however slow the two are, and no click
of a run that began on another control does; a run that began on the control and committed
nothing gets through from its third click. The harness clicks each control after each of these
in a real layout, below the card's cap and at it (`desktop-agent-arm-scenes.mjs`), holds every press as a person does, and
presses each control for up to a second by mouse, touch and key (`desktop-agent-press-scenes.mjs`). Strict Mode, which runs a new card's effects twice, starts the time again
rather than leave it cancelled): they stay focusable and in the tab order, `aria-disabled`, drawn at 45 % opacity
and fading in over that time (`ArmFade`), and the time waits while the surface holds the card out of
view or moves to a new size, which clips it (`MOVING_ATTR`), so the two scopes wait out the time again once they show, as the card grows. A
restart that the person's own press found changes nothing on screen: the control keeps
its look and its state, so a refused press never reads as one that went through and
waits, and the press is still ignored for that time. A page that turned starts the time over
too. The rest of a run of clicks picks nothing on a page or a card it did not begin on,
however slow it is (`carried`, by the click's `detail`), and is no Deny and no Dismiss on a
new card, so the second click of a double-click never answers the next question or request.
The repeats of Enter and Space held down press no button of a card and answer nothing in its
answer box; Tab and the arrows repeat as they do. Enter there goes by the rule of a press on Submit:
in a box that is cut off it answers nothing, and the box comes into view (`ready`). Each question opens at its first line, whatever the one before was scrolled to. A
question nothing waits on that takes another's place is a new card (`questionKeyOf`), so its
Submit waits its own time. The answer box
takes every Enter as its own, one that answers nothing included, so an answer that takes
the card off the screen leaves no key to press the control that has the focus then
(`useQuestionCard` `ownsEnter`; the chat's card does not ask for it). Deny, Dismiss and `Choose how to allow`
always take a press, but for one case: the rest of a double-click that began on a control
that waits is no Deny and no Dismiss (`beside`), since an answer that did not go through
brings a line that can move them under the pointer. While an answer is on its way the question's
box is read-only and its choices ignore a press, dimmed, with the focus where it was, so nothing is typed into a card about to go; a failed one takes changes again. A failed answer shows an inline `ErrorNotice` under the card while it stays
pending. A question's request and its failure are held by the page, by the question's identity
(`useQuestionRequest`), so a question an approval covered comes back with its request still
out or with its error. An approval's is the panel's own sentence (`answer_not_sent`: the answer did not go
through, answer again; it names no button, since a security rule's card has no Allow), since
the chat's names a console this window does not have; it reads in full in every shipped language (the harness's `check-answer-not-sent`). A
question's is at most two lines (`line-clamp-2`), so a long error never takes the room of the card's body and its answers, with the whole text as its tooltip and in the page for a screen reader. From the person's Stop (the panel's, or one the shell sent and told the
panel of) until the run is no longer live, every card is locked, an approval and a
question alike: Allow, Deny, Submit, Dismiss, a question's choices and its answer box
are disabled and dimmed alike, the note that a dismissal lets the agent go on is gone, and a press or an Enter
that lands before that render sends nothing (`cardsOpen`, a ref set at the press,
which `PendingQuestionCard` reads through its optional `canAnswer` and the panel's
`answerQuestion` reads again before it steers or sends), because the stop request is
still on its way and an Allow or an answer that reached the gateway first would let
the run act or resume. On the chat page neither lock prop is set and the question
card answers as before. A stop request that failed opens
the card again, and a stop while nothing is live locks nothing. The card is the chat's own (`selectSlotPendingApproval`), so a card the
gateway resolved (`approval_resolved`) goes as it does in the chat, and the panel
never shows one the gateway no longer holds: a run stopped by the person settles its
native card as `rejected` (the stop rejected the call it waited on), and a run that is
`idle` with no turn running settles it as `stale` (`resolveNativeApprovalRows`). A
paused run keeps its card, and so does a stop for Computer Use turned off, which
leaves the turn waiting; a coordinator card is never settled by the run. Once a stop
other than Computer Use turned off has ended the run, the panel shows none of the
cards it raised, a coordinator's and a question included (`cardsEnded`), and the
opened run closes back to its one-row face; the chat keeps a coordinator card until
its registry resolves it. An answer
that resolves no wait steers into a native card's running turn or is sent like the
field's words; one whose wait is gone comes back into the field. The panel's notices
carry no agent hand-off, because it would load the chat page over the panel and lose
the field's unsent words. Under a one-row face they take at least the typing face's
width, and a notice line (a send's error, this link) widens the face up to its widest,
340 pt, before it wraps (`DesktopAgentPage.tsx`, `desktop-agent-notes`). When a voice start could not record (voice input off or
unable to run), the panel shows the link "Set up voice input in Settings", which
opens Settings > Voice in the main window over the pop-out channel, never by
navigating the panel. In the setup card the Computer Use step reads "Let Kiro Crew
click and type in your apps", with one hint line under it, "Stop it anytime, or click
or type in the app it uses to pause it" (Stop is the panel's, the tray's and the
shortcut's; a key or mouse button pressed in the target app while it is frontmost is a
takeover, which pauses the run). Its **Turn on** saves `{ enabled: true }` through the
same handler as the Computer Use switch; once the step is on, the row shows
**Turn off** in its place, which saves `{ enabled: false }` through that handler. Each
is disabled while that save runs or while a policy locks the setting; the shortcut
step shows a check once the shortcut is on, `Off` and **Turn on shortcut** otherwise
(the shortcut row in Settings > Shortcuts uses the same label), the Permissions card
holds the two grants ([The permissions card and the guide](#the-permissions-card-and-the-guide)),
and the screenshot switch reads
"Screenshots from Ask Kiro Crew requests" with the tip "Ask Kiro Crew
sends no screenshots while this is off, even with Attach screenshots on", which
names the page's other screenshot switch by its label in every locale. A State read
that failed through its retries leaves the screenshot and spoken-reply switches off
and greyed out, so the card says so beside them ("Could not load the switches
below", an inline `ErrorNotice` with no agent hand-off, because the limit fields
under More on the same page hold drafts) with a Retry that reads the State again.
Every
step mark sits in one box of the same size, so each step's words start at the same
edge. A card's face takes the height it needs, up to the 360 pt window, and scrolls
only past that or past the room the window keeps to (`--da-room-h`). After
the voice link the panel steps aside unless a run is live. With no main window to
claim the request it falls back to `window.open`, which the panel window denies and
hands to the system browser, so the panel itself never navigates.

**One Stop is one stop request.** Each Stop the person makes sends exactly one `POST
/api/computer-use/desktop-agent/stop`, from where the Stop was made. The panel's Stop
button is the renderer's one request. The tray's Stop, the shortcut pressed while the
panel reports a live run, the panel going away during a run and quitting are the
Electron shell's (`runtime/desktop-agent/index.js` `shellStop`, sent by
`run-stop.js`). The shell sends `desktop-agent:shell-stop` to the panel, which then
only ends its own listening, its unanswered sends and the reply being read aloud
(`stopLocally`). The shell keeps one stop in flight: a press while it is out joins it,
and a quit while it is out sends none. A press after it answered is another Stop; a
second stop while the first is pending is `stop_slot_turn`'s hard kill, which only a
second press reaches, as in the chat. A shortcut that reaches the panel while its run
is live raced the panel's report and is the panel's stop. Escape never stops a run,
and Computer Use turned off moves the hold itself and sends none. A send the chat
refused stops the run `ask` set going only when no Stop was pressed since the send. A
Stop pressed while `ask` is out is the one request: the ask answers
`desktop_agent_stopped` when the stop reached it first, the stop ends the run the ask
set going otherwise, and nothing is sent either way. One residual: a stop the gateway
finished before an earlier ask reached it leaves that ask's run going with no turn;
Stop and `Stopping` stay on screen, and the next press ends it.

**The panel pays the gate once per document** (`runtime/desktop-agent/ipc.js`,
`panel-window.js` `panelDocument`). Every desktop agent channel is behind the
registrar's local-dashboard gate (`assertLocalDashboard`: the sender frame's origin,
the window's local gateway, then a probe of who holds the gateway's port, about 180 to
400 ms a call on a real Mac). The panel's own calls (its state, its size, its hide,
its mic claim) run one at a time in arrival order, so a probe on each put up to half a
second in front of every send and every grow. The panel window numbers its documents:
one more for each new window (a renderer that died is replaced by one) and for each
navigation of its top frame to another document, as it starts (`did-start-navigation`,
not in place) and as it commits (`did-navigate`). A number is never given out again,
and any webContents but the panel's own has none. Each panel call carries the number
read as it arrived. The first call from a document goes through the gate. Once the
gate admitted it, a later call takes that answer without a probe when it comes from
the panel's top frame and the panel still shows the document the call arrived from. A
yes is kept for the document its call arrived from, so neither a call the old document
sent before a navigation nor a navigation while the gate ran lets the next document's
calls skip the gate. A refusal is never kept, and every call is still checked for the
top frame and for the panel's own contents. The panel's other channels (its settings,
the mic status and the mic ask) and every other window still go through the gate on
every call. This is sound because nothing the gate checks can change inside one
document without the number changing. The document's origin changes only by a
navigation, which starts a new number, and the panel window refuses a navigation or
redirect to another origin (`will-navigate`, `will-redirect`). The window and its
gateway are the same for the window's life. And the calls that skip the probe come
from the document the gate already admitted. The residual: a change of who holds the
gateway's port after a document's first call is not seen by that document's state,
size, hide and mic claim until the document changes (a reload, a navigation, a new
window). Those four only move and hide the panel window, set whether the tray shows
Stop, and stop voice input in the other dashboard windows; every other channel still
probes.

**The shell holds a run before it starts.** The panel reports what it does (`live`,
`listening`) to the shell on every change (`desktopAgentAPI.reportState`, the
`desktop-agent:state` invoke), which the shell answers `true` once it applied the
report and `false` when the gate refused it or no panel was there by its turn. A send
reports live itself first and asks for the run (`POST .../ask`) only once that report
answered `true` (`useDesktopAgentPanel.ts` `shellTookLive`), so every run the panel
sets going is one the shell already holds: the panel going away right after the ask
gets the shell's stop, and the shortcut, the tray's Stop and quit are the shell's
stop for it. A `false`, a rejection, any answer but `true`, no answer within
`LIVE_ACK_TIMEOUT_MS` (5 s) or no shell bridge sends nothing: the words stay in the
field with "Could not send. Try again.". A Stop pressed while that report is out is
the one stop request, and the send asks for nothing. Then the send waits for the
newest summon the panel posted (`summonRef`): the ask seats the app the gateway kept,
and two requests are not ordered at the gateway, so an ask posted while a summon is
out would seat the app from before it. A summon that failed, or did not answer within
`SUMMON_WAIT_TIMEOUT_MS` (10 s), sends nothing: the words stay in the field with the
same line. The next send then posts a summon of its own and waits for that one,
so a retry does not fail on the same summon again. A send uses the newest summon only
while that one still names the app in front (`summonForAsk`, `frontKnown`): the
panel's window had the keys as it was made and kept them since (no `blur`, and `document.hasFocus()` now), and no
turn ran in the chat since, which may have brought another app forward. Else it posts one
first. So the field a person comes back to through the orb, with or without words in it, a
follow-up to a run, a question's answer sent as a request, words heard while the keys are
in another app and a panel no summon opened each name the app in front as they are asked;
a person who stays in the panel has the summon that opened it, with no second read. That summon
still names the person's app: showing the panel never activates Kiro Crew (a
`type: 'panel'` window shown inactive), and although a click in it can, the summon's
read passes over Kiro Crew and takes the first other app in window order. An older
summon's answer does not matter once a newer one is out, and a
Stop pressed during the wait is the one stop request. Only the panel posts a summon:
the shortcut and the tray's Ask reach it as `desktop-agent:shortcut`, the Ask app's
click as `desktop-agent:summon`. The words leave
the field only once the ask answered: while the send waits they stay in it, and the
island shows them once the run's face is opened. Words typed there during the wait are not
sent, and stay once the send goes (`afterSentWords`): what follows the words that went,
or the whole field when it no longer starts with them. One residual: a
`live: false` report the gate refused leaves the shell's `live` as it was, so Stop
stays in the tray and the shortcut stays a stop request until the next report lands;
it fails toward a stop.

**The menu bar item.** The tray's item shows what must not be missed as a
face, a second channel beside a panel that has no words until the person attends to it
(`runtime/desktop-agent/tray-face.js` `createTrayFace`): a card that waits, a microphone
that is on, and an ending not seen yet. A live run and reading aloud have no face of their
own: the panel cannot hide while a run is live, so the icon's ring shows it. Each badged face is the crew mark
with one small badge in place of its top-right head, and the badges have their
own outlines, so the faces differ by shape and never by color alone: `rest` (no
badge), `done` (a check), `notdone` (a triangle with `!`), `needs` (a bell) and `mic` (a microphone). Each is a template image
(`agent-<face>Template.png` beside `main.js`), so macOS draws it in the menu bar's
own color, and the tooltip names it: `Kiro Crew`, then `Kiro Crew: Done`, `Not
done`, `Needs you` or `Microphone on`, after `app.name`; `rest` is the item's own `trayTemplate.png`. An image that did not load changes nothing and
is not counted as shown, so the next report tries it again (`tray-face.js` `apply`).
The item keeps its menu, its click and its width; off macOS nothing changes. The page
rules the face (`orbRuling.ts` `trayFace`): `needs` while a card is
up, after the run too, else `mic` while the panel listens, beside a run too, else `rest` while a run is
live, else an unread ending, a done one as `done`, a not done one as `notdone` and one that left a step to the person as `needs`,
and else `rest`. The triangle means only an unread ending that did not finish: a voice
failure (`voiceFailed`) shows `rest`, and the panel's icon alone shows it, with its red ring
and warning mark. A stopped ending and reading aloud with no microphone on show `rest` too. Every state report carries the face
(`desktop-agent:state`'s `tray`, a closed list, `reportedTrayFace`): a missing or
unknown one reads as `rest`. The shell keeps the last one and puts it on the item each time the
tray rebuilds, so a tray made again gets it back (`index.js` `faceNow`). While the
agent cannot show the panel and nothing is live the face is `rest`, while a lost
panel's run waits for the shell's stop it is `rest` too, and a panel document that
goes away takes its face with it. An ending stays unread, and keeps its badge, until
the face that shows it or the opened run was on screen, or until a summons, a new run or a way out of that run (New, another chat, its rows gone). One
that comes while the opened run shows its steps and reply is read as it comes, and so is
one under a card's own face once that face gives way to the opened run.
The tray's Ask shows the panel and, with nothing live, acts as the shortcut does;
during a run the tray's own Stop is the stop. While the panel is on screen with nothing
live the same item reads `Hide Ask Kiro Crew`, with no chord beside it, and hides the
window, whose `hide` ends the listening as every hide does (below). The menu is built
again as the panel comes on screen or leaves it (`index.js` `noteOnScreen`), and not at a
change that leaves it there. Hide takes its turn behind the panel's calls that already
arrived (`ipc.js` `inTurn`) and reads `live` then, so a run whose live report still waits
at the gate, or that started under an open menu, keeps its panel.

**When the panel goes away.** When the panel's document goes away during a run (its
renderer died, it closed, or its main frame navigated), or the app quits, the
Electron shell stops the run itself (`runtime/desktop-agent/run-stop.js`) with `POST
/api/computer-use/desktop-agent/stop`, and reads `GET /api/computer-use/desktop-agent`
when that does not return a stopped run. The shortcut and the tray's Stop take the same
way. The stop is signed in with the session that the shell keeps for its read of the
preview (`preview` in the `State`). Before each request with it the shell makes sure of
what a mint makes sure of: the gateway it started still runs and is what listens on the
port (`ownsLocalListener`), and holds every loopback family the URL can reach. Without
that proof or a session, or when the gateway refuses it (401 or 403), a freshly minted local
token signs the stop in: each such request mints its own, which on a new connection waits for
the gateway to look up the process (`GET /api/token/local`). Only a refused stop is sent
again. One with no answer, or with any other, is not: a second stop counts as the person's
second press and ends a turn the hard way (`desktop_run_end.RunStop.press_again`), so the
shell only reads the state. The tray keeps Stop until one of those answers says the run is `idle` or
`stopped`; any other answer, a failure or no token keeps it. The tray's Stop always
reaches the stop route itself, and stays while a run is live even with the agent
turned off.

**When the panel window hides.** The panel never listens while its window is hidden.
Whatever hides it (the agent turned off, which Settings' Clear shortcut does, the
gateway no longer this app's, a run that ends with either, the panel's own hide, or
macOS), the window's own `hide` event has the shell send `desktop-agent:panel-hidden`
to the document it shows then (`panel-window.js` `onHidden` and `notify`, never kept
for a document that loads later). A screen lock, which leaves the window on screen
behind it, sends the same notice (`powerMonitor`'s `lock-screen`, emitted on macOS
and Windows only, as for the dashboard's relay in `session-lock.js`, which reaches
only dashboard views), and until `unlock-screen` a press or the tray's Ask starts
nothing; a press during a run still stops it. The Ask app's Quit sends it too
(`askAppQuit`, above), and changes nothing else. The way back is
`desktop-agent:panel-shown`, sent when the window's own `show` event fires (after a summons
that showed it), at an unlock and after that Quit, while the window shows and no lock
covers it (`tellShown`). Chromium's own visibility cannot say it: with the window's
`backgroundThrottling` off, `visibilityState` stays `visible` through a hide. Between the
two the page marks itself out of view (`AWAY_ATTR` on its root, `inView`): every card's
buttons wait their half second again once it is back, whatever brought it, and an ending
that comes meanwhile stays unread. Nothing the person left there acts for them: a pointer or
a focus on the panel opens no face, and a press still down is let go; each counts again only as it comes anew. A page that loads meanwhile is told
on its first report, and before the window took its first size it is out of view too, so
Enter sends no restored draft nobody saw. An app that says it was hidden and has no `onPanelShown` (the 0.17.0
previews from rc.4 on, which can run on under an updated gateway) is in view again from the person's first press, move of the pointer or
key, which itself still counts as unseen; one that says neither counts as in view. Each notice also drops a press still
waiting for the document to load (`panel-window.js` `drop`), and the preload drops a
press it kept for the page's first subscriber when the notice arrives first. The panel ends its listening on it
(`onPanelHidden`, which is `stopListening`) as Stop listening ends it: the session closes as
two Escapes close it, a plain capture stops as a draft, a start still waiting for the
microphone status opens nothing, and one whose microphone or audio is still opening
records nothing (`wanted`, below). A reply read aloud stops with it while a hands-free session
listens or a start that opens one is out (`handsFreeListening`), also while its next
sentence loads or is still on its way. With no session a reply
plays on. A
document that reports listening while the window is hidden or the screen is locked
(a press it heard only after either) is told the same. Short of hiding, the panel
is the icon while nobody attends to it (above), and no timer hides it.

**The Ask app** (`website/electron/native/ask-app/`). No build ships it now: the owner
decided on 2026-12-22 that Kiro Crew must not install a second app that the person was
not told about, so `package.json` neither builds nor copies it, and Settings draws Open
only in an app whose bundle holds one (`getConfig().askApp`). The source, its build
script and its signing checks stay for the day it is offered with the person's consent;
what follows describes it as built. A small Mac app, Ask Kiro Crew
(Ask Kiro Crew Nightly, Ask Kiro Crew LTS), nested at
`Contents/Applications/Ask <display name>.app` in the desktop app, with the bundle id
of the app it sits in plus `.ask`. It is a launcher on Foundation and AppKit only: it
never captures, sends input, asks for a permission or starts a process, so every
grant stays Kiro Crew's, and the build refuses any import outside
`allowed-symbols.txt` (see [desktop-app](../../build/desktop-app.md)). On launch, a
Dock click or Cmd-Tab it hides itself and gives activation back to the app the person
was in: the last other app that was active, never its containing app, through
`yieldActivationToApplication:` and `activateFromApplication:options:` on macOS 14 and
later. At launch that is the app in front before the Ask app checked in with
LaunchServices, which `main()` reads before it creates `NSApplication`: a launch that
LaunchServices started (the Dock, Finder, Spotlight, `open`, Settings' Open) brings the
Ask app to the front as `NSApplication` checks it in, so by
`applicationWillFinishLaunching:` the front app is the Ask app itself and the person's
app's deactivation was posted before its workspace observers existed. The front app
read there still wins when it is another app, as on a launch nothing brought forward
(`AskFrontAtLaunch`). It reads no window list, since `CGWindowList*` is a refused
import. When no such app is known it calls `[NSApp deactivate]`, which hands the front
to no one: macOS can keep the hidden, windowless Ask app the active app, and the link
then opens on the fallback below. That is the case when Settings' Open starts it, since
the app in front then is its containing app. After the hand-back it opens
`kirocrew://ask` at its containing bundle with `activates = NO`, on resigning active or
after a 0.5 s fallback, whichever comes first and once per activation, so that app
stays in front and the panel's summon names it. The summon's front-app read passes over
the Ask app even while it is still active: it has no window, so the window list does not
name it, and its id is a Kiro Crew one (`_is_kiro_crew`). What it does on each event is
decided in `handoff.h`, plain C that `ask-app-handoff.test.js` drives without AppKit.
The containing bundle is the nearest `.app` above its own path, found by path alone, and
its id is the one the build stamped into the Ask app's own Info.plist
(`AskContainerBundleIdentifier`), taken only when it is the Ask app's id minus `.ask`.
The Ask app reads no file outside its own bundle, so a copy in Downloads, Desktop or
Documents raises no folder prompt, and a running app is the container only when its
resolved path and its id both match. The link is never resolved by the scheme or a
bundle id, which two copies of a channel share, and no Apple Event is sent, which would
raise an Automation prompt. It quits as soon as that app exits: once the app runs (at
launch, once the hand-off started it, or at the check below), a dispatch source watches
its pid for the kernel's exit event, beside the workspace's termination notification,
which can arrive late or not at all for a hidden app. A hand-off before the app runs
arms a 60 s check: the app still absent then, the Ask app quits; running, its pid is
watched. No path leaves the Ask app running without its containing app. The person's
Quit (the Dock's, Cmd-Q, a quit Apple Event, a logout) quits it and first tells its
containing app (`AskQuitAsked`): while that app runs (`runningContainer`, by its path and
id), `applicationShouldTerminate:` opens `kirocrew://ask/quit` at it with
`activates = NO` and answers `NSTerminateLater`, and the quit goes on once that open
answered or after `kQuitLinkWaitSeconds` (1 s), whichever comes first, once
(`AskQuitTold`). AppKit runs the main run loop in its modal panel mode while a quit
waits, so that wait is scheduled in the common modes (`NSRunLoopCommonModes`, in
`allowed-symbols.txt` for it). With the containing app not running nothing is opened,
since the link would start it, and the Ask app's own quit once that app is gone opens
nothing either. LaunchServices has no open that only reaches a running app except an
Apple Event, which would raise an Automation prompt, so a containing app that exits
between that read and the open is started by the link. A crash of the Ask app runs no
quit and sends nothing. The panel keeps its own Stop and hide. The ids in its Info.plist are
the ones the build uses: the `beforePack` hook `scripts/ask-app-stage.js` stages the Ask
app at the start of every macOS pack with electron-builder's own app id
(`packager.appInfo.id`, so a `-c.appId=` override counts).

The shell takes exactly those two links (`deep-link.js`) and hands them to the owner,
never to the dashboard (`deep-link-handler.js`). It compares the string it was handed
with each link character by character, ignoring only ASCII case in the scheme and host,
and never a parsed URL, whose normalization would turn a dot segment, an escape, a tab
or newline, an empty user or port, or a trailing slash into one: every other spelling
and every other path under `ask` is refused. `kirocrew://ask/quit` is `askAppQuit()`:
the owner sends the panel's document `desktop-agent:panel-hidden`, as a screen lock
does (below), whether or not the agent is usable, so a hands-free session closes, the
reply it reads aloud stops, its capture lets the microphone go and its socket to
`/api/ws/stt` closes, which ends the stream at the gateway as any client's close does
([stt-streaming](stt-streaming.md)). Nothing shows, hides, opens or stops: any program
on the Mac can open the link, and the most it does is end the listening, which a screen
lock any program can start also ends. A run goes on, with its Stop in the panel and the
tray. The handler applies it at once, whether or not the agent is ready, never holds
it, opens no route and leaves a held link as it is; a launch it started is no Ask
launch, so its window is built shown. `kirocrew://ask` is `ask()`: while the agent is usable it
shows the panel as the tray's Ask does, and the panel hears `desktop-agent:summon`.
It takes the keys only while the app in front as the link arrived is still in front
when the panel shows (`runtime/desktop-agent/front-app.js`, `lsappinfo front` read
at both points); a cold launch can show it many seconds later, so after a switch, or
a read that fails, it shows without key focus and a click focuses it. The second
read comes after the panel's window exists; making that window never changes the
process type, so it never moves the front. The keys go only to the panel the latest ask showed, still on screen, and never while the panel
reports it is listening: a check that answers after Escape, after a newer ask or
once dictation started gives none, and a panel window that went away takes its
listening report with it. The shortcut and the tray's Ask take the keys at once.
Any program on the Mac can open the link, so the panel answers it by recording the
summon and focusing its field, in voice and typing mode alike: it never opens the
microphone, sends or stops. While the panel listens or a run is live a click only
shows it. The shortcut and the tray's Ask still listen in voice mode; main sends them
on `desktop-agent:shortcut`, a channel the link never reaches. Otherwise the link
has the gateway asked again and opens Settings > Computer Use in the dashboard window, or,
while this app runs the gateway and the feature preview is off, the Ask Kiro Crew switch under Settings >
Developer > Feature Previews (`DESKTOP_AGENT_PREVIEW_ROUTE`; an LTS build has no such
switch and keeps Settings > Computer Use). A launch the link started
(macOS hands it to `open-url` before `ready`; on Windows and Linux it is in the launch
arguments) builds the dashboard window hidden (`createWindow({ show: false })`; a
saved maximized or fullscreen frame waits for its first show), connects without
revealing it (`connect(..., { hidden: true })`, so only a state that needs the person
shows it), and saves no window state until it has shown, so a quit before then keeps
the person's frame; the connection windows a relaunch left come back at that first
show, not behind the person's back (`restoreConnectionWindows`). That launch
registers the `activate` handler as soon as the window exists, so a Dock click or a reopen shows it during the boot too; every other launch
keeps the late registration. Before the window exists (the boot first waits on an
update apply and the move-to-Applications dialog) a Dock click (`activate`) or a
relaunch without a link (`second-instance`) reaches no window, so the window owner
notes it (`noteShowRequest`) and builds the window shown, an Ask launch's included.
A bare `kirocrew://` asks for that window too: after one the launch is no longer an
Ask launch (`askLaunch()` is false), so a window not built yet is built shown, and a
later ask does not hide it again. A link after `ready` never hides a window. The link is held until
the gateway serves and the owner has read whether it is offered (`desktopAgentReady`),
so the panel shows rather than the setup page or the preview's switch. A later ordinary link drops a held
one.

Settings > Computer Use shows **Open** at the right end of the Ask Kiro Crew
section's heading (`DesktopAgentAskAppOpen.tsx`, through `SettingsSection`'s `action`),
the section that sets the desktop agent up, so one heading names both the panel and
the app that opens it. It shows in the desktop app only, once the app's config is
read, while the desktop agent is offered and on (its on/off is the shortcut's,
`desktopAgent.enabled`, which the shortcut step in the same section turns on). Like
that section's other steps it does not follow Computer Use: Open is disabled only
while a click is in flight, and with Computer Use off the panel it shows says to turn
Computer Use on (`desktopAgent.panel.computer_use_off`). A no or a failure shows one
line under the heading that names the app (`desktopAgent.open_ask_app_failed`). Open sends
`desktop-agent:open-ask-app` with no argument, behind the same gate as every desktop
agent channel; the shell checks that the desktop agent is offered and on (not the
Computer Use switch, which the gateway owns) and opens the Ask app from its own
bundle with `shell.openPath`, as a Dock click opens it. The Ask app is the one entry
of `<appBundlePath>/Contents/Applications` whose name ends in `.app`, the rule both
signing lanes sign and verify it by (`runtime/desktop-agent/ask-app.js`
`findAskApp`), so a pack whose display name differs from `app.getName()` opens it
too; no such entry, more than one, or a shell that runs from no `.app` refuses, with
a log line. The answer is whether it opened; a no, or a failed call, shows one short
line under the row (`desktopAgent.open_ask_app_failed`), which the next click clears.

**The routes** (`dashboard/handlers/computer_use_desktop_agent.py`): `GET
/api/computer-use/desktop-agent` (`desktop_agent.read`) and `POST .../summon`,
`.../ask`, `.../stop`, `.../pause`, `.../resume`, `.../panel-input`, `.../addressed`,
`.../opened` (in `dashboard/handlers/desktop_agent_sessions_routes.py`, the panel's
answer to an open), and `.../voice` and `.../voice-provider` ("A duplex voice
provider"), each `unstable`. Every refusal body is `{"error": code, "code": code}` with a
lower_snake `code`. The order: 403
`internal_secret_required` for the internal secret, 403 `dashboard_user_required`
for an app token, then `require_owner_for_dashboard_caller` (a Shared Crew teammate
is refused by the `desktop.watch` row of `teammate_rules.OWNER_RULES`), then 404 off macOS,
then, for summon, ask and addressed, 409 `desktop_agent_off` while the feature preview
is off.
Summon reads, off the loop, the frontmost app in window order that is not Kiro Crew,
else the first other app, and answers `{"front_app": {"name", "bundle_id"}}` or
`null` while Computer Use is off, the session cannot be driven, or the target policy
refuses the app. Without the Accessibility grant every frontmost probe answers
unknown with no accessibility request, so the summon names the first app in window
order that is not Kiro Crew from the window list alone and never makes macOS show
its Accessibility alert. It keeps the app for the next ask. Two summons can read at once (the
dispatch pool runs four calls) and the older read can finish last, so a summon drops
the app it replaces before its read and keeps its own only while no newer summon has
arrived (`DesktopAgent.summons`, read and written on the loop only): an ask never
seats an app older than the newest summon that reached the gateway, and one that lands
during a read names no app. Its body is `{"new": bool}` at most (400 `invalid_new`; a
refused summon replaces no app). It also starts the current chat's session
("The chat in use is started as the panel is summoned").

Panel-input answers `{"ok": true}` and is not audited when it succeeds: it moves
nothing, and the gate audits a refusal.

Addressed takes `{"text", "last_line", "spoke_recently"}` (each optional; 400
`invalid_text`, `invalid_last_line` or `invalid_spoke_recently` for a wrong type, and
the 4 KiB body cap), answers 409 `computer_use_off` while Computer Use is off, and
otherwise `{"answer": "act" | "reply" | "none"}` from
`computer_use/desktop_agent/addressed.py` `judge`. Nothing of the text is logged, and
a judged utterance is not audited: one judged none may be other people's talk.

`GET /api/computer-use/desktop-agent/settings-window`
(`desktop_agent.settings_window`, `unstable`, in
`dashboard/handlers/computer_use_settings_window.py`) has the same gate and the same
refusal order, so it is owner only, refuses an app token and the internal secret, and
answers 404 off macOS. It answers `{"frame": null}` unless the Computer Use keystone
is on, else `{"frame": {"x", "y", "width", "height"}}`, in top-left screen points, for
System Settings' largest on-screen layer-0 window, or `{"frame": null}` with none.
The read (`computer_use/settings_window_macos.py`, on the dispatch pool) is one
`CGWindowListCopyWindowInfo` pass with the on-screen-only and exclude-desktop options
that takes each window's owner pid, layer and bounds and nothing else: never a window
name or owner name, never the accessibility tree, never pixels, and it sends no
input. An owner is System Settings only when the `.app` that holds its executable
(`apps_macos.bundle_of`, from `proc_pidpath`, which opens no file) is one of
`SETTINGS_BUNDLE_PATHS`, System Settings' own bundle on the sealed system volume
(`/System/Applications/System Settings.app`, and `System Preferences.app` before
macOS 13). Only for that bundle is its `Info.plist` read, through
`apps_macos.read_bundle_plist`, to confirm `com.apple.systempreferences`, once per pid.
No other app's bundle is opened, so an app kept in a folder macOS guards raises no
prompt. An unreadable keystone answers a null frame. A window list that could not be
read (a framework that did not load, a NULL list, a ctypes fault, a read the stopping
gateway never ran) answers 503 `frame_unreadable`, never a null frame, since the guide
closes on a null frame. The route never raises. It is not audited when it succeeds: it
is polled four times a second while the guide shows and moves nothing. Pinned by
`test_computer_use_settings_window.py`.

**Config.** `computer_use.desktop_agent.speak_replies` (default off) is a panel
preference in `config.json`, parsed in `load()` and reported in the `State`. It
grants no capability and applies live. While it is on and the panel shows the
desktop chat, the panel registers that chat with `lib/autoSpeakSlots.ts`
(`speakRepliesOf(slot, { clientFallback: true })`), and the dashboard's auto-speak path
(`hooks/websocket/voicePlayback.ts`, voice-streaming.md "Dashboard auto-speak")
reads its replies aloud sentence by sentence as they stream, whatever Settings >
Voice's auto-speak says. A gateway that cannot synthesize them (`voice_unavailable`)
has the webview's own speech read them instead, each sentence after the one before. Every Stop, the shortcut and the switch to voice end the
reading (`stopSpeaking`, the `voice-stop` event) in either input mode, and starting
to listen ends it too.

### Fast runs

A short task in one app ("pause the music in Music") can finish in seconds with no agent
turn: the decision model picks each step, and code decides what it may pick from and what
is never done. Off until the owner turns on the `desktop_app_text` switch on the Decisions
card (decisions.md, section 19) with a decision model that declares answers within half a
second. In every other case the request is the agent's, as before.

**Who starts one.** Only the person's own send from the panel. The panel makes the message's
send id first and names it in `POST .../ask` (`send_id`), which leaves the ask in memory
("The chat" above), and the turn that starts the run is the one that may do it fast. A
question card's answer is a click: its ask says so (`clicked`), and the agent does it. The turn
must also be the owner's own typed or spoken words in a chat of origin `desktop_agent`, with
no attachment, no app or schedule behind it and nothing replayed
(`dashboard/desktop_run._person_asked`). A run also needs the person's input to be readable,
since taking the app back is what pauses it.

**What it does.** `desktop_agent/loop.py`, in this order:

0. A request of more than 400 characters is the agent's. That is checked before anything reads
   the request.
1. Code picks the app (`moves.pick_app`): the one in front, or the one other app that the request
   addresses as an app. That is its whole name with the capitals the app has, and not as the
   first word: "pause the music" with Spotify in front does not mean the app Music, and does not
   surely mean Spotify either, so it goes to the agent, as do two addressed apps, and two open
   ones with one name of which none is in front. A language that writes every noun with a capital
   (`decide.NOUNS_HAVE_CAPITALS`), and one that the next answer is not sure of, addresses only the app
   in front. A name inside the text to
   type does not count.
2. One question, with the request and the app's name only: is this a short task in that app,
   and does it type something. Any unsure answer: to the agent.
3. When it types: code cuts the text out of the request (`moves.text_in`), which is what the
   one pair of quotation marks holds, else what follows the first English or Chinese word for
   typing, less the app's name at its end. One more question asks whether that is exactly what
   was meant. No text found, or no clear yes: to the agent.
4. Read the window, or start the app in the background when it is not open.
5. Pick the next move: press one control, type the text into one field, or wait. Judge
   whether that one move, named by its entry and operation, can be taken back. Make it. Read
   the window. Repeat.

**One window.** The app in front is meant with the window it had when the panel was summoned
(process and window id). For any other app the first read takes only the exact bundle id and the
process that was listed, so a
neighbour with a longer name never stands in for it. Two open processes of one app are unclear,
as two builds of one name are, unless one of them is in front. That window (process, app, window id) is then the run's,
and is named to the hold as its target before any question about it. Input the person gave in it
since the ask counts, also while that first read, or the start of the app, was under way. Every later call carries
it into the dispatcher, which compares it with the window the app's name resolves to before it
looks an index up (`structured.require`). Another window ends the run with nothing sent. Before
each change the live window is read once more, in full (`structured.confirm`): a password field
in it leaves the rest to the person, a read that was cut hands over, and with another title than
the judged one (`Window.title_mark`) nothing is done and the window is judged again: it can show another document.
The same holds when any row says something else than when the move was judged, or the window has
other rows (`structured.changed`): the button or the field is the same, and what it is about can
be another song or another chat by then. Letters count, and whether a switch is on. Digits and
signs do not, so a time that runs on stops nothing. A row that changed once with no move made
counts as one that changes by itself (`_Run.restless`) and stops no later move, and a run looks
again at most `MAX_IDLE` times in a row before it hands over.

**The gate.** The driver itself asks last, right before its native
action: the press, the focus and the text it types, and the start of an app (`structured.gate`).
Input that the person just gave is decided first, 300 ms at most (`Env.settle`). After that the
element itself is read once more: its role, its name and whether it is on
(`snapshot_macos.read_again`). An app is started only when its name is the one judged.
The answer is no when the hold is not as it was when the ask was accepted (a stop, a pause, a
Resume meanwhile), when the run's time is up, when its turn is over, or when the element the
element is not the one that was judged by any of these, an icon button's
description included. Then nothing is pressed. Text goes to the app's own focus, so that has to
be on the judged field too, or in the text field of the combo box it is. `structured.may_type`
asks that right before each key-down, with the events built, in this order: input that just came is
decided, the focus is read (`snapshot_macos.holds_focus`), and last the leave is taken. So a no
before the first character means that nothing was typed. An app that does not say where its focus is hands over. A stop or a focus
that moved ends the typing there with no key held, and what went out is told
as "may have happened". Each call has its own `structured.Leave`, which
the run closes when it stops waiting, so a call still on its way on a worker does nothing later.
The first press on a page that Chromium draws waits up to 4 s until the page takes presses
(`chromium_page_macos.ready`). That is part of the run's 20 s, ends early once the run is over, and
comes before the gate. A press that the page never confirms is told as "may have happened". A tool call of an agent has none, and is not held here. The list of apps no run works in is asked
once more of the identity a name resolved to, before that app is started
(`structured.launch_refusal`).

A press is one `AXPress` on that very element. A control that does not know it is left to the
agent: no other verb, row selection or enclosing control is tried in its place. A control or
a field is on offer only when no other element of its kind (role and subrole) has the same name,
or no name as well, in both reads: of two Play buttons in a list nobody could say which one is
at that place after a new sort. The text of a document and the font size beside it are two kinds.

**Switches.** What a press does to a check box, a radio button or a switch depends on how it is
now. So a row says whether it is on (`ElementRec.on`, read from `AXValue` on macOS; no tool's text
shows it), and one that does not say is not on offer. Before the press the model is asked how the
request wants it in the end (`decide.judge`); no clear answer hands over. One that is that way
already is not pressed. The gate refuses the press when somebody turned it meanwhile. After the
press the window has to show it as wanted, with up to three more looks, and no run is told as done
while one of its switches is not (`_Run.as_wanted`), which a last read of the window decides, after
the question about the result. A switch is pressed once in a run.

**Typed text.** Whether a typed text arrived is a fact as well: the field shows it, and nothing
else of the field changed (`moves.took_text`). Then the model's `as_expected` is not needed, since
older text in the field can mislead it. A field that shows only the start of a long text leaves the
question to the model.

**Time.** All of it counts from the moment the ask is accepted. The consent check, the search
for the app, the first question and the check of the text share one limit, 1.2 s for every
model (`START_S`), which leaves room to open a connection first. So a request that is not for a
run starts its ordinary turn at most that much after the ask, with nothing read from the screen.
One bound of 20 s covers everything: every answer, wait and call. 1 s of it is kept for letting
the windows go, and 0.3 s for the last look at the hold. A summon
opens the decision model's connection in the background (`desktop_run.warm`), with no text; a
provider that cannot is left alone.

**Every move is an ordinary tool call.** `structured.dispatch_structured` runs
`tools.dispatch_tool` unchanged and answers with the window its text shows, as rows. The
rows are taken after the observation ceiling. Each title and value is an excerpt of at most 200
characters, cut and freed of credentials as the app gave it, before quotes or folded white
space could hide one from the scan (`credential_cut`), so a long document costs its row an
excerpt; `computer_use.text_limit` lowers that bound. A secure element keeps its role alone. So the enable switch, the
hold, the target policy, the drift check, the input checks, the audit and the settle apply to
each move. The run adds no tool, uses the `accessibility` click only, and never moves the
pointer. It uses no keys, no scroll and no drag.

**What never runs, whatever the model answers** (`desktop_agent/never.py`, `loop.py`):

| Never | Decided by |
|---|---|
| sending, publishing, buying, deleting, signing in or out, granting, installing, quitting: a request that names one goes to the agent, a control that does ends the run with "Needs you" | code: a closed word list in the dashboard's 12 languages |
| a control that only answers a question ("OK", "Continue", "Next"), or prints, calls, uploads or merges | code: a closed list, for controls only |
| System Settings, Passwords, Keychain Access, App Store, Installer, Shortcuts, Automator, Disk Utility | code: closed lists of bundle ids and names |
| a terminal, also one that runs already | code: the list `computer_launch_app` refuses by (`launch_macos.is_terminal`) |
| anything in a window with a password field | code: the window's own elements |
| a move that is not surely undoable ("Needs you"), or about which no answer came in time (the agent goes on) | the decision model, read fail-closed |
| a control with no name, anything that another element of its kind and name could be taken for, a switch that does not say whether it is on | code: it is not on offer |
| text that is not a piece of the person's request | code: the text is a slice of it, cut in code |

A permission question that macOS shows is another process's window, so it is never the run's.
A control named in a language the list does not hold is judged by the decision model only.

**How it ends.**

| Ending | When | Then |
|---|---|---|
| done | nothing is in the way, the last move did not fail, and `done` is a clear yes. That no control on offer helps is not the end: the step may need one that is not; something was done, and the text was typed | one line in the chat, with the new line of the window that answers the request, when one does |
| needs you | the next move is one of the above | one line that names what was not pressed or typed, also for a password field on the first read. The panel reads `Needs you`. The agent does not go on |
| stopped | Stop, the shortcut, the menu bar, or Computer Use turned off | nothing more is said |
| handed over | a pause, no clear pick at a second look, a switch that is not as wanted, off path, a refusal, a missing answer, another window, a window with more than 100 controls or a cut read, the app coming to the front, or a budget (20 s, 60 steps, 600 decisions) | the same turn goes to the agent, with what was done |

**Stop and pause.** A run never waits for the person and never starts again. It belongs to the
hold as it was when the ask was accepted, and compares it before each question, around each call
and after the last clean-up (`_Run.check`). Before a success is told, input that the person just
gave is decided first, within what is left of the 20 s, and the window is read once more: a
result it does not show any more is not told, and when it changed, the decision model is asked
once more whether the task is done; without a clear yes, or when the window changes again during
that, the agent goes on. A window can change by itself all the time, as while music plays. So when a
run made one move and what it used says that it is done, that decides (`_Run.shows_itself`): a switch that
is as asked, a button that the press gave another name (Play is Pause now) in a window of the same
build, or the field that was typed into, each the same as when the model said yes and under the same window title. No line of the window is told then. A stop, Computer Use turned
off or a newer ask ends it as stopped, whatever the last answer was. A pause, the person taking
the app back, or a Resume meanwhile hands it over: the turn goes to the agent, whose acting
calls the same pause holds, also when the pause came after the last move. The panel's Stop also cancels the turn, as for any turn that has
not reached its agent, so a call already under way is the last one.

A move is noted before it is sent. One whose end nobody saw (a stop or the end of the time
during it, a failure of the driver, an app that did not answer in time) is told as "may have
happened, look first". One that the gate did not let through, for whatever reason, was surely
not made, and neither was one the app said it does not know. However a run ends, `computer_end_turn` follows as soon as one
call was dispatched, and a stop during it still records what was done. Each run is a Computer
Use turn of its own (`live_source.turn_began`), used up at its end, so a call of a stopped run
that returns late changes nothing of the next one's.

**What the person sees.** Each step is the chat's ordinary tool row (`computer_click` in
Notes), so the panel, the chat page and History show a run as they show the agent's steps.
There is no permission card per step. The row of a step that was not made says one of a fixed
set of reasons (`loop.ROW_*`, or the hold's refusal), never the dispatcher's text, which can
quote the window.

**What is said and kept.** The end line is in the chat's reply language
(`dashboard/desktop_replies.py`): the setting's, else the one the chat is judged to be in, which
is kept on the chat as by a turn of the agent, else the one the first question's `language`
answer names out of the setting's own list, else English. Chinese is written in the script of the
request, Simplified unless its characters are Traditional ones. What a run did is one `[Desktop run]` entry on the
slot (`_ChatSlot._desktop_run`), outside the context queue, in memory. Each prompt carries it
until the agent has kept one that did (`desktop_run.delivered`, by the rule of the merge
cards), and the newest five are kept, so a second run before that, a stop or a failed start before that loses nothing, and a full queue refuses
nothing. A reset without replay and a clear drop them with the conversation. When the credential screen refuses the entry, or the chat builds no prompts, an
unfinished run ends the turn and says where it stopped. The end line of a run that is not done carries
`meta.ending`: `needs-you` for a step left to the person, `not-done` for this one, which is how the panel shows it (`islandEnding`) until the person acts. A run that ended the turn, for whatever reason, the person's Stop included, also removes
the ask's `[Desktop agent request]` entry.

A gateway restart in the middle of a run is not resumed: the rows stay in the chat, the entry
is lost, and no turn marker makes the next start repeat the request.

### The hands-free voice session

**Opening and closing** (`website/src/pages/desktop-agent/useHandsFreeSession.ts`,
rules in `handsFree.ts`). With voice chosen, voice input ready, streaming in effect
(`voice.streamEnabled`: `stt.streaming` on, with a provider and a browser that can
stream) and Computer Use on (`State.available`), the switch to voice and the shortcut
open a session instead of one capture; with Computer Use off they start one plain
capture into the field, as with voice off, because a session listens to the room, and
without streaming they do too, because only a stream's endpoints end an utterance (a
batch capture would never end one). A session stays open across
turns; after a run ends it goes back to listening. While nobody attends the icon says that
the microphone is on, by the listening ring, the pose and the microphone mark, and so does the menu bar item; the face
comes with a hover or a press. That face is the orb with the listening ring, Stop listening in
the slot, and the level bars where the words will come; until words come, the bars are that
line's width, with the field over them taking none of its own (its unseen placeholder
holds no room), and they and the ring follow the microphone's level, a session's or one
plain capture's; the words heard fill the
request field as they come, as wide as they are up to the widest face, the newest in
view past that with the start fading. During a run
the session's face is the run's one-row face, 300 pt wide, Stop with its word in the slot,
the level bars, which leave their room to the person's words while those are on their
way, and at the far end Stop listening. Both stops keep their whole word, since
the voice's leaves the run going: when the row is short of room, the row's own
words shrink, the bars go (`BarsRoom`), then the row grows, up to 340 pt, and last the
chevron goes. While the run is paused, Stop and Resume have
their words and Stop listening the row under them, with no bars, which would stand by
Resume's triangle. It closes on
Stop, on Stop listening (`VoiceStop`, a 24 pt accent capsule in the slot with a
recorder's stop, lucide's `CircleStop`, and its name beside it, the button's own
name, so it is said once; the slashed microphone in the slot is for a failed
voice and a session that stopped listening alone, never a control, and voice off
and a blocked microphone put nothing there, since the line under the face says
each with its own icon; the voice
switch is not on a listening face and stays on Command+D, which on the icon opens the field for typing, and the orb's own press
switches to typing, except while a reply is read aloud, when the orb is `Steps` and
opens the run the reply answers; `stopListening`; outside a session it stops a plain capture as a
draft; while a reply is read aloud, also while its next sentence loads
(`voicePlaying` or `voicePreparing`), the same control is named Stop reading (the
playback bar's Stop), keeps the recorder's stop with that name beside it, and stops
only the reply (`stopReply`, `stopSpeaking`): the
session listens on; Stop listening itself also stops a reply still to come in a
session, as the panel window hiding does), two Escapes
within `DOUBLE_ESCAPE_MS` (600 ms; one Escape keeps the session and does not hide the panel; a held key's repeats are not presses, so they neither arm, close nor hide; the opened island's own
Escape, which folds it, stands down while a session is open, so the island folds on
the Escape after the two), the shortcut, the switch to
typing, typing in the field (`editedDuringCapture` while the capture records),
the panel window hiding, whatever hid it, or the notice a screen lock or the Ask app's
Quit sends (above), Computer Use or streaming turned off, a voice error, a capture that will not start again,
and `SESSION_IDLE_MS` (5 minutes) without an utterance meant for the agent. A bare
name counts as one. At that idle deadline the session first waits for a decision still
out (bounded by the panel's `ADDRESSED_DEADLINE_MS`, below; a decision a closed session
started is not waited for) and for an utterance in progress up to
`FOLLOW_UP_MS`, so that utterance is judged before the close; one still in progress
after that stays in the field. An utterance in progress there is also one the last
endpoint said had begun (`next_began`, below) whose own end has not come, though none
of its words reached the panel yet. The shortcut also stops a reply being read, in a session as
everywhere else, and sends the capture as a plain send, name included: it is the
person's own act. Typing in the field stops the capture's endpoints, so it closes the
session and keeps the field as the person made it: the capture stops as a draft
(`stopVoice()` with no intent), which never sends. A duplex capture's span survives
typing before or after its words (the span model's `keepsSpanOnEdit`, set by its
`start`), so a hypothesis or the late final still replaces the utterance's words in
place: the field holds the person's text and at most the one utterance, never a
partial beside its final. An edit inside the words makes them the person's, as in
the composer (stt-streaming.md, "Frozen-prefix behaviour"). A voice error keeps the field the
same way, the words heard before it included. That close alone settles a capture that
ended with an error (the microphone, a dropped stream, the stream's cap), even when the
error and the capture's end come in one commit: the capture's course takes nothing out of
the field, keeps nothing for a press and starts no capture while `voice.error` is set,
so the error stays in the panel (a start would clear it). With voice chosen and
nothing in the field, the face says `Voice failed`,
with two actions (the slot shows a crossed-out microphone on a danger tint): Retry
(`pages.settings.computerUsePanel.retry`, the word the panel's other retries use), which
listens again through the shortcut's own path (`startInput`, so a session where one
opens, else one capture, and the error goes as that capture is asked for), so the
reason's "try again" has its control; and Type instead, which switches to typing.
With no speech model downloaded another try fails the same way, so `Open settings`
(`components.voiceDisabledModal.open_settings`, `openVoiceSettings`: Settings > Voice in the
main window) stands in Retry's place, and the line says the same way out
(`model_not_downloaded_open_settings`). It stands there too when a registered speech provider
cannot run now, such as with no sign-in: the line is then that provider's own reason and what to
sign in to (stt-streaming.md, "A provider that cannot run now"). It stands there as well when the
user's own model file cannot be used (`stt_custom_model_unusable`), under the page's own sentence. When the panel knows it before
it listens, the same words are a status line over the button to Settings > Voice, which is then
`Open settings` (`voiceRefused`). A check that failed is no reason of the provider's: the line is
an `ErrorNotice` with the page's own words (`unavailable_no_reason`). The cause is the stream's code, kept beside the error
(`useVoiceInput`'s `errorCode`, `voiceNeedsSettings`), never its words, which stay in the
language it failed in. Under an
ended run the same reason is the error line, with the same button under it (`VoiceWayOut`).
Retry's keys go to Stop listening once the listening face shows (`useFocusCarry`,
`voice`). The ring takes its error shape and the ghost its
stopped pose, and is no button (`VoiceFailedWords`). A summons that asks for the field
(the Ask app's click, `focusRequest`) shows the typing face instead, the field with the
keys and the reason under it, until the next listen (`fieldAsked`). `Voice failed` is the
state in short (`aria-hidden`). The menu
bar item stays `rest`: its triangle is only an unread ending that did not finish. On every face, this one and the opened run
included, the error, whatever it says, is an `ErrorNotice` line under the face
(`role=alert`, no hand-off).
Every close forgets words kept for a press, which were never the field's. Every other close takes the words
of the utterance in progress out of the field (`cancelVoice`, then `restoreField`,
below), because nothing judged them. With
no capture recording or draining (a next start still out, or the wait before a retry)
no utterance is in progress, so the field holds only the person's words and keeps
them. A close while a start is still out
discards it at once (`cancelVoice`), which stops the tracks it opened and closes its
socket and context while it still waits, and leaves it unwanted (`wanted`, below), so
it records nothing and cannot become the next session's capture. A capture that will not start again (the
voice refuses it, or it settles without recording, every `RESTART_RETRY_MS`, 100 ms,
`RESTART_TRIES`, 20 times) closes the session with "Listening stopped" in the panel
(`onLost`), never silently. A next start that fails with a voice error (a microphone
that opened with no audio track) or rejects closes it that way at once, with no
retry, and the session takes any rejection, so none reaches the page; a first start
the voice refuses at once closes it with the setup line saying why, and a first
start's error closes it on that error. "Listening stopped" is a notice of its own
(`listeningEnded`, until the next listen, and only while no voice error shows, which
already says why), an `ErrorNotice` line on every face, apart from the panel's `error`: a
capture's failure, it or the voice error, shows, and never decides how a run ended,
so a run that answered still reads `Done` (`islandEnding` reads the run's own
failure only). A start waits for macOS's microphone status (`getMicStatus`) first; a switch to typing, Stop listening, a Stop, the Escape that hides the panel, or the panel window hiding, made
while that answer is out opens nothing (`listenAskRef`). One made while the microphone
opens records nothing either: every start passes `wanted`, and the start asks it
after each of its waits, before the next step is built. `useVoiceInput` (batch) waits
only for `getUserMedia()`, and asks it before the recorder starts; `useStreamingStt`
(stream) asks it before it opens the socket, again once the audio module loads, before
the context resumes, and again after the resume, before the graph connects and the
worklet starts. A false answer stops the tracks, and from the second ask on closes
the socket and the context as a cancel does. Every close of an audio context goes
through `closeContext` (`lib/audioContext.ts`), which handles the rejection of a
second close, so a start let go after a cancel already closed its context leaves no
rejection unhandled. The panel answers it with
`listenAskRef`, the session with its `generation`, which its close bumps. A plain
capture's start has no record in the panel until it records, so an end of listening
leaves it unwanted and it stops at its next ask; the session's close also discards
its start at once (above). The Ask app's Quit sends the notice the panel window's hide
sends (above), so a start still out then opens and records nothing either.

**One capture for the whole session.** The session runs one capture,
`startVoice({ duplex: true })`, and the microphone stays open from its open to its
close, also when the first ask with no chat, or after New chat, makes the chat it
asks: a duplex stream follows the panel's composer to that chat (stt-streaming.md,
`follows`). A duplex capture opens its stream with `?endpoint=vad` (stt-streaming.md, "The
model-free endpoint"), so the server ends each utterance from the capture's own voice
activity, with no model, whatever `stt.endpointing` says: the session works on the
default config, and nothing it hears reaches a model before the addressee check; it
holds the end while the audio still holds speech. A
duplex capture also never runs AI Cleanup (`stt.polish`): its words are room talk
until the check takes them. The endpoint (`useComposerVoice` `onAutoSubmit`) goes to
`onEndpoint` instead of the send, which takes the utterance's words, the recognizer's
transcript the voice wrote (below); the field goes back to what it held (`restoreField`), and `cutUtterance` (`useVoiceInput`
`cut`, `useStreamingStt` `cut`) moves the capture's span to the field's end, so the
same stream's next words start the next utterance with nothing lost between them.
Words a send hands back while a session is open wait until no utterance is in
progress, then join the field and become the next utterance's base; the shortcut's
close adds any still waiting before it sends. Past `ROLL_AFTER_MS` (240 s) the capture
ends at the next quiet moment, or at the next endpoint with no utterance already
going or begun after it (`next_began`, below), and the next one starts
(`silent`), below the server's 300 s stream cap; while the person is speaking it
looks again every `SOUND_WITHOUT_WORDS_MS`, and at `ROLL_LATEST_MS` (280 s) it ends
even with an utterance in progress, 20 s before the cap would end the stream with an
error. That capture stops as a draft (`stopVoice` with no intent, which never sends
and leaves dictation writing), so the drain's last words still land in the field, and
the capture's end keeps them as a `none` is, as for any capture that ended with no
error; nothing judges them. That roll, and a capture with no
stream to cut, are the only gaps where the microphone closes between utterances. A
capture the voice ends with an error closes the session (above); one it ends with no
error leaves its unjudged words out of the field, kept as a `none` is (below), for a
press to take.

**Whose the field is.** Every place the session takes an utterance's words out of
the field (an endpoint, a close, the roll with an utterance in progress, a capture
that ended with no error, words handed back between utterances) goes through one
call, `restoreField`, and it puts the field back only while the field still holds
exactly what the voice last wrote. `useComposerVoice` records its writes as one run
(`DictationWriteRun`: the value it last wrote; what the field held before the run's
first write, or nothing once another writer came between two of them; and the words
the last write carried, as the recognizer gave them), forgets it when a capture
starts, at `cutUtterance` and at `disarmForSend`, and hands it out as `lastWrite`.
The utterance's words are the run's words, the stream's transcript since the capture
or the last cut, and they are never read off the field. Dictation writes at its
caret, which the panel's field does not report, so a cancel leaves that caret where
the cancelled words began, ahead of anything typed after them, and comparing the
field with what it held cannot tell a spoken word from a typed one that reads the
same: in an empty field, a partial, Stop listening, `Open` typed and then
`Open Calendar` said leaves `Open Calendar Open`, which a comparison reads as
`Calendar Open`. The comparison with the run's last value decides only whose the
field is. Pinned by `useHandsFreeSession.words.test.tsx`, over the real composer.
A field holding anything else was written by someone else (a send that
emptied it, Clear, typing), so it stays as it is and no words are taken from it or
kept for a press; words a send handed back join it either way. A send disarms the
capture as it starts, so a send that empties the field while the capture drains
leaves it empty; the roll with an utterance in progress does not disarm, so its words
leave the field only when its drain has ended.

**Why one stream, not a socket per utterance.** Keeping the microphone open across
utterances had two shapes: one STT stream that carries many utterances, or a new
socket per utterance fed from a pre-roll buffer of the frames captured while it
connects. One stream was chosen because it needs no change to the transport's
lifecycle: `useStreamingStt` keeps its single socket and its one `MediaStream`, and
an utterance boundary is only a cut in the client's transcript. The socket-per-
utterance shape would have to hand a live `MediaStream` from one socket to the next,
buffer and replay frames across that handover, and open a second socket while the
single-socket guard holds the first, which is more new code on the one path every
dictation runs. The cost is the stream cap, which the roll above meets at a quiet
moment.

**Full duplex.** Every capture asks for `echoCancellation`, `noiseSuppression` and
`autoGainControl` (`hooks/mic.ts` `CAPTURE_PROCESSING`, Chromium's defaults made
explicit; stt-streaming.md "Capture"), and a `duplex` start does not dispatch
`voice-stop`, so a reply keeps playing while the microphone is open. The reply plays in
the same renderer, so the echo canceller has it as its reference. Barge-in
(`BargeIn`): speech over a playing reply (capture level at least `BARGE_IN_LEVEL`,
0.12, ending after `BARGE_IN_QUIET_MS` of quiet; a partial starts no stretch while the
meter's last level is under it, it only judges the stretch in progress) that lasts `BARGE_IN_SPEECH_MS`
(300 ms) stops the reply through `stopSpeaking` at once when a partial that is not the
reply's own words has come, and `BARGE_IN_STOP_MS` (150 ms) later when none has. The
self-echo guard: a partial or an utterance whose casefolded tokens (`Intl.Segmenter`
words, no regex) are at least `ECHO_SHARE` (0.6) of the lines the agent's voice read
aloud is the reply's own sound; a line handed to synthesis and still queued has not
been heard, so it is not. `lib/spokenLines.ts` keeps one record of the agent's words,
what played (`noteAudible`), and the lines handed to synthesis (`noteSpoken`, by
`voicePlayback.ts`) only join the current reply: what the agent said last, which the
addressee check sends as its last line, is the last of them that played (`lastHeard`).
What played is the text the audio playing now voices (the oldest PCM chunk not yet
ended, the audio element's, or the webview's speech once it starts: the `sentence`
each `voice_chunk` says it voiced, markup taken out, else the request's text) and when
each stopped. The panel registers its Speak
replies `bySentence` (`lib/autoSpeakSlots.ts`), so `enqueueVoiceSynthesis` cuts what
it is handed where each sentence and code fence ends (`voiceSentences`: a stop, `!` or
`?` before a space or the end, or a CJK stop; never a line break, a clause or a mark
inside a word, so a table's rows and a link's `?` stay one request) and joins nothing
after it, and the live flush before it cuts at sentence ends only (`voiceBoundary`
with `speaksRepliesBySentence`, never at the end of text still arriving): no request
holds a second sentence or part of one, even
when one stream flush brings several, and what played is the one sentence that plays. Every playback path notes it.
The echo checks read only what played, `playedSince(since)`: every line that played
at any moment from *since* on. A partial reads what played from `ECHO_TAIL_MS` before
it, an utterance what played from `ECHO_TAIL_MS` before it began. Such a partial stops
nothing. An utterance began when the
capture level first reached `BARGE_IN_LEVEL` for it, or, when it never did,
`SPEECH_ONSET_LEVEL` (0.08) (`SpeechStart`, fed every level whatever plays), never
when its words arrived, so a voice too quiet to stop a reply is dated by its own
sound, and the reply's own sound under `BARGE_IN_LEVEL` never dates a voice that
reached it: a sound that stayed under its level for `SOUND_WITHOUT_WORDS_MS` (2 s)
before any words came is forgotten, and with no such sound the utterance began at
its boundary (the capture's start or the last endpoint). An endpoint can come after
the next utterance began (a local decoder running behind sends a final and its
boundary late), so at an endpoint a stretch of sound still going (under its level for
less than `BARGE_IN_QUIET_MS`) that began after the ended utterance's onset is the
next utterance's: it keeps the moment that stretch began, and is speech in progress
(`SpeechStart.ended`). A stretch begins at the first level after `BARGE_IN_QUIET_MS`
under the floor, a quiet shorter than the shortest `stt.silence_ms` (200 ms), so the
pause that ended the last utterance parts the two. A capture's start keeps no sound
from before it. A next utterance that had gone quiet by the endpoint is not told apart
from the last one's own tail by the level alone, so the server says it: an endpoint sent once
speech past the final's audio was confirmed carries `next_began` (stt-streaming.md,
"The model-free endpoint"), passed through `useStreamingStt`, `useVoiceInput`,
`useComposerVoice` `onAutoSubmit` and the panel to `onEndpoint`. The utterance after
a marked endpoint takes no question window and leaves it to the next one (the
name-only window, opened by the name's own endpoint, still takes it), and no roll
ends the capture before that utterance's own end; a capture's start forgets the
mark. Sound of the reply's own at
`SPEECH_ONSET_LEVEL` can date a quiet answer before its follow-up window, which then
waits for a press, as every quiet answer did before.
That one time is what `voiceAt`, the follow-up windows, the addressee check's "spoke
within 8 s" and the idle close read. Whether the person is speaking has one answer
too, `SpeechStart.speaking`: a sound at `BARGE_IN_LEVEL` that is not forgotten, or
words of the utterance (fed by each partial), until the utterance ends. The idle
close's wait and the roll ask it or the mark (`inProgress`): every end of the capture
the session makes waits for an utterance whose words can still come, so speech that
has reached the speech level before its first words, or that a marked endpoint says
began, counts as an utterance in progress, and a wait that runs out (`FOLLOW_UP_MS`
for the idle close, `ROLL_LATEST_MS` for the roll) ends the capture only as a draft,
which drains. A send's words handed back ask `speaking` alone:
after a marked endpoint no word of the next utterance has reached the field, so putting
the field back and cutting the capture again is what that endpoint itself just did. `voiceAt` says where an utterance
began against the agent's voice: `over` (while it played), `tail` (within
`ECHO_TAIL_MS`, 500 ms, after it stopped) or `clear`. Begun `over`, such an utterance
is the agent's own voice. Begun in the `tail`, a follow-up window (below) takes it
first, since a quick answer to "Notes or Mail?" repeats the question's words; with no
window open it is the agent's own voice. The guard decides only that nothing sends
the agent's own voice by itself: it may still be the person's (an answer begun over
the end of a question repeats its words, and speech over a reply stops it before its
words are known), so it is kept as a `none` is, below. A reply plays as several
stretches of audio, so the guard keeps the last eight stretches (`PlaySpan`) and an
utterance that began in any of them, or in the tail after one, counts. The guard counts once per stretch of speech; at `ECHO_STRIKES` (3)
speech stops no reply for the rest of the session, and the shortcut and the mic still
do. `BargeIn.dueAt` is the earlier of the stop deadline and the end of the stretch's
quiet; a stretch that cannot stop the reply until its next level or partial (its words
are the reply's own, or it went quiet short of `BARGE_IN_SPEECH_MS`) has only the
quiet's end, or nothing while it goes on, so no check is scheduled at a deadline
already past. `check` judges the stretch before a quiet that ran out ends it, so speech
that lasted long enough and went quiet before its partial came still stops the reply
at its deadline.

**Who an utterance is for.** The core rules run first, in this order: the reply's own
sound is none (begun in the tail, only when no follow-up window takes it); an utterance that begins with the product name (`getProductName()`, the
edition's when it set one) or its first word as its first whole casefolded tokens,
or as the tokens right after one greeting word (hey, hi, hello, ok, okay), is meant
for the agent, with that address and the mark after it taken out (`leadingAddress`;
the whole name where both match, so "Hey Kiro Crew, open Mail" sends "open Mail" and
"Kiro, what is Kiro Crew?" sends "what is Kiro Crew?"; the name alone sends
nothing and makes an utterance that starts within `FOLLOW_UP_MS`, 8 s, after it a
follow-up, from where the name ended: the onset of an utterance already going at its
endpoint, else the endpoint). The name said anywhere else is a mention, not an address: "Tell Kiro Crew
to open Mail when you get back" and "open Mail, Kiro" keep every word and go on to
the rules below, the follow-up windows and then the addressee check; an utterance that starts within `FOLLOW_UP_MS` after a whole reply that
ended on a question played to its end is a follow-up. "Played to its end" is per
reply, not per stretch of audio: `lib/spokenLines.ts` keeps a ledger per reply, and
`onReplyPlayed` fires once the reply's stream is complete and its last sentence has
finished playing, with the last of its lines the voice read aloud (`noteAudible`), so
a line synthesized to no audio, as an emoji after a question, does not hide the question.
A reply none of whose lines played opens no window.
The window runs from when that line stopped playing, not from when the turn's
`chat_done` arrived: a turn that ends after its audio went quiet opens no window
later than the question ended, so one that ends more than `FOLLOW_UP_MS` after it
leaves no window open. A barge-in, a Stop, or a sentence that failed to synthesize and that
the webview did not read to its end instead, cuts the reply (`noteVoiceCut`) and opens
no window, even when its last sentence then plays to its end: the cut holds until the
next reply starts (a new turn, a replay or a Read aloud, `noteReplyStart`). A gap
between sentences is no
end, because nothing counts until the turn is over and nothing is still queued,
playing or being synthesized (voice-streaming.md, "the reply ledger"). A window
opens only while a session is open, takes one utterance, the first that began in it
(one that began before it opened leaves it to the next), and closes with the
session. These are all the core rules take without consent.
Anything else goes to `POST .../addressed` with the agent's last spoken line (else its
last written one) and whether it spoke within 8 s. `voice.addressed` is a
`DECISION_POINT_NAMES` entry with one Choice over `act`, `reply` and `none`, on the
strict `desktop_text` scope (decisions.md), and it asks only a provider that declares
`latency_ms` within `REALTIME_LATENCY_MS` (500 ms) and waits at most that long. The
route's settings reads around that wait have no bound of their own, so the panel
gives the whole request, its answer read included, `ADDRESSED_DEADLINE_MS` (1,500 ms,
`api/client/browserAndComputerUse.ts`). The
Settings row reads Model too slow (`too_slow`) by the same `qualifies` while the
selected provider does not. The
state carries the utterance, the last line and the front app's name, each clipped to
`computer_use.text_limit`; the panel first cuts the utterance and the last line to
`ADDRESSED_TEXT_MAX_CHARS` (2,000) and the route's body cap fits them (decisions.md,
section 18). An answer counts only at or above `ADDRESSED_ACT_P_MIN`
(0.85) for `act` and `ADDRESSED_REPLY_P_MIN` (0.7) for `reply`
(all three in `addressed.py`); no consent, a slow provider, a missed wait, no answer, a
low score, a failure, a request past the panel's deadline and every client error read as `none`.

**What each answer does.** `act` and `reply` are the person's send, as a typed send
(there is no planner yet, so a reply is a send too), unless a later utterance's words
went to the agent while the check was out: those words are held as a `none` is, so a
check that answers late never sends an instruction after the correction said since.
Each judged utterance takes the next number (`said`), each delivery records its own
(`sent`; a press records the newest), and an answer whose number is below `sent` holds.
While the run's turn runs they go in
as a steer, as the field's words do, and nothing pauses the run: a pause is sticky
and refuses every mutating verb until Resume (`hold.py`), so a spoken correction
would leave the run unable to act on it. Otherwise they are a request through `ask`,
as the field's words are, and the session that judged them owns them until the
request is sent: `deliverUtterance` stamps the session's generation
(`sameSession`) once, and `sendRequest` reads that stamp (`meant`) after each of its
waits, the shell's live answer, the summon and `ask`. A session that ended during one
(two Escapes, a hide, a screen lock, Computer Use turning off) sends nothing and hands
the words back into the field; after `ask` answered, the send also releases the hold
`ask` set going through the panel's `stop`, since no turn will end it. A Stop during a
wait is checked first and keeps its own path (`holdIsOurs`, the Stop count, which also
decides whether a refused send releases the hold), so a Stop and a lock together send
one stop. A `none` is kept in the panel's memory for 8 s and
nowhere else: it is not stored, logged or sent to the session, and no model saw it
before the check other than the speech recognizer, because the capture's endpoint is
model-free and it runs no AI Cleanup. The ghost pulses once
(`GhostPulse`, scale or, under reduced motion, opacity), and for those 8 s one button,
Send with the kept words quoted (`TakeHeard`, `take_heard_words`), takes the utterance
as meant for the agent. That label, the words and all, is its name and its native
tooltip (`useHandsFreeSession` `heard`). It has a row of its own under every other row
of the face (`KeptRow`), there only while words are kept: on the listening face, on a
run's one-row face, live or over, in the opened run under its head and under a card. The
face takes its widest, 340 pt, for it, and the button is as wide as the row with a small
accent arrow at its end, so the words take the lines they need, four at most (`line-clamp-4`), and a sentence of
60 characters reads in full on every face in every shipped language, on two lines, or on up to four in full-width characters (the harness's
`check-kept-*` tables); a longer one is cut there, whole in the name and the tooltip.
Stop listening keeps its name on the row above. Over the button `Not sent` is its status
(`not_sent`, a `role="status"` sibling, never part of the name), so the button's name
stays the action: a quiet chip, in words, so it is plain that the words stay
unsent unless it is pressed. A 2 pt line under the button runs out over those 8 s,
starting again with each hold; under reduced motion no line is drawn. What becomes
of the words stands after the chip in every motion setting, counted down (`GoesAway`,
`kept_goes`: `Not sent · Discarded in 8s`), so the end of the time never reads as the moment
they are sent. The count and the line both read when the words go (`heardUntil`, set with the
session's own timer), so a face that draws the row anew, as the run opens or a card comes,
goes on from the time left (the harness's `check-kept-through-faces`), and keys on Send
stay on it. The chip's accessible name and its tooltip say what becomes of the words too (`not_sent_dropped`: `Not sent.
Dropped in a few seconds unless you press Send.`). The panel has its height back once
they go. While a reply's or a failed voice's words stand in the field's place, Enter in
the field sends nothing: a draft there is not on screen, nor is one on a face that waits
out of view for the window's room (`AWAY_ATTR`). It is sent once the field is back. The shortcut that ends the listening goes by the same rule (`fieldInView`): with
the field on screen it sends the draft with what was just heard, and with the field
covered (a card with no run live, how a run ended, a reply being read) it takes the words
heard out of the field, sends those alone and leaves the draft there (`sendSpokenRef`,
from the voice's own record of what it wrote). When something else wrote the field since,
as words a send gave back do, it sends nothing and brings the field into view with the
keys, as a summons does; under a card with no run live the card stays in front of it. It is the only way to take the words: a press on the face
only opens the run. The agent's own voice from the self-echo guard is kept the same
way, begun while the voice played or in the tail.

### A duplex voice provider

One backend may hear the person and speak in one session. Core ships none: an edition
registers it through the optional `SpeechProviderRegistry.duplex_providers()`
(`platform-context.md`), read once at boot and kept for the life of the process
(`speech_providers.duplex_providers`), and with none registered nothing is offered. The agent stays
the one that thinks: it writes every word that is spoken, and who an utterance is for is
decided as above.

**The owner's choice** is one name in the keystone `duplex_voice_choice.json`
(`computer_use/desktop_agent/voice_choice.py`), because whoever writes it decides who
hears the microphone. `GET .../voice-provider` (`desktop_agent.voice_provider.read`)
answers `{"chosen", "missing", "providers"}`, one capability row per registered
provider, with its `description`: where the sound goes and what is kept, redacted, on
one line of at most 200 characters and shown as plain text, and its optional
`learn_more_url`, an https address of at most 300 characters, which the row links to as
**Learn more** in the browser. Boot refuses a provider
without one, since the owner can not decide without it. `PUT`
(`desktop_agent.voice_provider`) `{"provider"}` picks one, or none for `""`, and ends
the open sessions of any other. Picking needs the preview; dropping does not. 400 `invalid_provider`
for a name nobody registered. It waits for the write, however long that takes, and answers,
ends, pushes and audits what the write did. A pick asks its provider for its status first;
once a later press came in meanwhile it writes nothing and answers with the choice that
stands. One press at a time looks at that, writes and ends the sessions. **Turn off** waits for no provider. With no record, or one
whose text is damaged, nobody is picked, and the owner picks again; one that can not be
read is an error, 503 `duplex_choice_unread`. When the row's read
fails, it shows an error with **Retry** and no button, also over what it showed before. The setup card's **Live conversation** row
(`DuplexVoiceRow.tsx`) reads it and draws nothing when no provider is registered and
none is recorded. Each provider has its name, a line that says when it hears the person,
how that ends and that it speaks the replies with **Speak replies** on, its own sentence, and one button: **Use** and
its name. The one in use has a check mark and reads "Acme Live is on", beside **Turn off**,
whose accessible name has the provider's, since the card has another one. At a narrow width
the button goes under the text, and a long name wraps. The row shows the
record: each press writes it, and it is read again after that. A recorded provider this edition lacks is `missing`:
the row names it as not available, says that it turns back on if it returns,
and offers **Turn off** with its name. Nothing listens meanwhile, and the record stands: only the owner
changes it. The `State`'s `duplex_voice`
names the registered provider that is picked, or is empty; every push, and a reconnect,
make an open row read the choice again.

**The socket** `GET .../voice?provider=<name>` (`desktop_agent.voice`,
`dashboard/handlers/desktop_agent_voice.py`) checks the origin, then takes the gate of
the other desktop agent routes, then 503 `duplex_busy` past two sessions. What else it
needs is told in an `error` frame, since a page reads no status off a refused handshake:
`duplex_off` without Computer Use, the preview or voice input (`voice_input_on`:
`stt.enabled`, and `stt.provider` not `off`), `duplex_provider_changed` when *name*, the
provider the conversation opened with, is not the owner's choice now. The start and the
end are audited, with no words. Its module loads with the first request.

| The page sends | It gets |
|---|---|
| binary PCM, 16 kHz mono 16-bit | `ready`, `partial`, `final`, `endpoint`, `error`, as on `/api/ws/stt` |
| `say {id, text}`: one sentence, at most 2,000 characters | `sentence {id, text}`: what is really read, cleaned and redacted; then `speech {id, audio, words?}`: a base64 WAV piece, the first with the provider's own words |
| `interrupt`: nothing asked for so far plays | `said {id, reason}`: `done`, `interrupted` (the provider stopped it, and the reply goes on) or `fallback` |
| `stop`: the microphone ended | the last `final`s, then the close |

**What plays** (`dashboard/duplex_voice.py`). The sentence is redacted with the
edition's own patterns, before and after its markup is taken out, then given to the
provider, one at a time. Audio plays only for the sentence the provider has now, and
only when the words it names are that sentence. Anything else it says is dropped. A
sentence is `fallback`, for the text-to-speech provider, when its words differ, when it
ends with no audio, or when no audio came in 1.5 s. The page hears that first, then the
provider is stopped, and the next sentence waits for that stop. More words, or far more sound, than
the sentence takes is cut and ends as `interrupted`, so no question in it waits for an
answer; a first piece that long is `fallback`, since nothing was sent.

**The same sentence** (`spoken_match.py`, pure and with no regex) compares texts, never
meanings. The provider's text must be the cleaned sentence, character for character,
after this alone: white space collapsed, typographic quotes and apostrophes made plain,
the full stop or exclamation mark that ends the sentence missing (a question mark must
be there), and a whole number as its English words. A number beside another number, an
ordinal, "and" or "no" keeps its digits, since its words could be heard as others
("twenty one failed" for `20 one failed`). An inner comma, a capital, an accent or a
split word makes it another text, and an unexpected error is no match. Before that,
`readable` keeps a sentence from the provider when it has more than words, whole numbers
and sentence punctuation in it (a decimal, a time, a currency, a path, an operator, a
bracket of any width, a prime, a sign drawn around a letter, a lookalike digit): its
`fallback` comes at once. Of 420 measured turns, on a set that leans to numbers and
paths, 123 (29%) go to text-to-speech.

**An end.** A provider that ends, refuses audio, stalls inside a sentence for 5 s, or
does not answer a call in 3 s ends the session with `error` `duplex_failed`, and so does one
that raises as its session opens; at 5
minutes it is `duplex_max_duration`. On every end the gateway stops reading the
microphone first, then tells the page, then cleans up.

**Who ends the listening.** A conversation has one recognizer from its start to its end:
whatever the code, and when the socket breaks, the listening ends on the page and nothing
is opened in its place.

| What goes | A session starting, listening or reading a reply | Between two captures, or before the first |
|---|---|---|
| Computer Use, by the owner | `duplex_off` at once | `duplex_off` at the handshake |
| Computer Use by policy, the preview, voice input | `duplex_off` within 2 s | the same |
| The choice: another provider, or none | `duplex_provider_changed` at once by the row, within 2 s by hand | the named provider is refused, another is never put in its place |
| The panel | its socket closes, and the session with it, a start still under way included | nothing is open |
| The gateway | its socket closes, which is a failure | the grant is read from the record again |

The check (`desktop_agent_voice._grant`) reads the files as they are, not the live
snapshot, 1.5 s after the last answer. One that raises, meets a config or a choice it can not
read, or does not answer in 5 s is `duplex_off`. So a change made by hand or by a policy ends
the session within about 2 s; only while the disk itself does not answer can it take up to
about 7 s, and the session then ends without an answer. The `State` carries the same: with a choice that can not be read its
`voice_input` is false, so no conversation starts over anything. An older gateway sends no
`voice_input`, which is not off. When the State says first that something is off, the page
ends the conversation as at `duplex_off` and closes the socket at once, with the last sound unsent, and when the preview takes the panel away, its
draft keeps the same words. A record that can not be written ends nothing, and the owner's press answers 500.

**A normal stop.** `stop` makes the gateway call `end_audio()` and relay the last
transcripts until the provider ends its events, for 3 s at most, then close. A provider
that raises there, is not done in time, or sends `Ended` with a code other than `done` ends
with `duplex_failed`. A grant that goes at any moment of it ends it with that grant's own
code (audited `revoked`), so the page does not take the provider for a failed one. A gateway that stops meanwhile closes with 1001. At that frame, or at a close
with another code than 1000, the page keeps the words it has, shows the capture's error once
and opens nothing new. No audio, no word and no provider message is stored or logged.
Pinned by `test_duplex_voice.py` and `test_spoken_match.py`, whose table holds what two public models said in 420 turns.

**In the panel** (`website/src/lib/duplexVoice.ts`). A hands-free session keeps the
provider picked as it opens. While one is picked and Computer Use is on, listening needs
neither an available speech-to-text provider nor its streaming (`useDuplexListens`), only
voice input on. An open session goes by what it opened with, not by what is picked since.
A start before the first State, which names who listens, or before the speech settings waits
for them. `voiceSessionSocket`
stands where the speech-to-text socket stands, so the capture, the endpoints, the echo
rule and the addressee check are unchanged. The playback queue (`voicePlayback.ts`)
gives each sentence to the provider in its turn and plays the audio in its own queue; a
`fallback` sentence goes to `/api/voice/synthesize` in its place, as the reply has it,
whose markup that route takes out. A sentence starts only once the one before it has
been heard to its end whenever the reader changes. **Speak replies** off is off for the
panel's chat there, the dashboard's auto-speak or not (`silencesRepliesOf`), and turning
it off ends what is being read. The echo rule reads the provider's words beside the
written ones (`noteWords`). A stop clears the page's own audio first, then sends
`interrupt` when a sentence is still with the provider. A session is not rolled while
the provider has a sentence or its audio plays, up to `ROLL_LATEST_MS`.

When the provider fails or its socket breaks, the capture hears it
as a failure of its recognizer: the microphone is released, the sound not sent is dropped,
the words in the field stay as a draft, and the voice error says what happened and how to go
on (`live_voice_failed`, by the code in `sttProviders.ts`). At its longest time the session
closes the same way with a status line and no failure (`live_voice_stopped`). In both cases the next
conversations use speech-to-text until the choice changes or the page is loaded again
(`skipped`), so a service that is down need not be turned off first. Computer Use off and on
again is no change of choice. An end the owner made
(`duplex_off`, `duplex_provider_changed`) reads "Listening stopped", the page reads the
`State` again, and the next start uses what is picked then. A sentence heard in part is not read again; the later ones go to
text-to-speech. Pinned by the `*duplex*` tests under `website/src`.

### The permissions card and the guide

**The card** (`website/src/pages/desktop-agent/PermissionsCard.tsx`, its rules in
`permissionGrants.ts`) is titled Permissions and has two rows, Accessibility and
Screen Recording. Each label keeps the macOS name and carries an `InfoTip` with one
line on what the grant lets the app do (`accessibility_hint`, Lets Kiro Crew click
and type for you.; `screen_recording_hint`, Lets Kiro Crew see your screen.), so the
row shows no paragraph. A row reads Allowed with a check, or offers **Allow**, or, for
a grant that applies only to an app started after it, keeps Allowed beside
**Restart Kiro Crew**, with the line on what a restart does (`restart_cost`) under
the row. One component renders it in two
places: in the setup card under Settings > Computer Use, in place of the
Accessibility step and the Screen Recording step (the screenshot switch stays its own
toggle), and in the panel above its notices, hidden there only while both rows read
granted (`grantNeedsPerson`: a grant whose reading failed, `unknown`, keeps its Allow
and shows too). The panel's card is compact (`compact`), under the summoned row: 30 pt
rows on the panel's columns, each grant's name in the words column, a row whose name
and action (Open System Settings, or Allowed and Restart Kiro Crew) do not fit on one
line with its action on the next line at the right end, Allow as the
card's primary pill and Allowed as a check with the word, its lines under the row's
words, and the face it sits on at least 300 pt wide (`FIELD_FACE_GRANTS`;
`useGrantsNeedPerson` sizes the row above it from the card's own read). It shows from
a summon on, under every face but the orb and a run's one-row face: a
typing face that closes to the icon takes the card with it and leaves the warning mark (the page keeps what an Allow or a Restart answered, so its way out is there again), and a focus, a reported change
or the next summon still reads the grants again (`useGrantsNeedPerson`). The rows read the desktop app's own readings through
`computer-use:grant-state`, never the probe child's, when the card mounts, on window
focus, on each summon of the panel, after an Allow, and on each
`computer-use:grant-changed` while a guide runs. Nothing reads them on a timer, since
each reading runs the local-dashboard check. Screen Recording offers the restart when
the app's reading says so, and in Settings also when the probe saw it turn on under
the gateway that runs now (`sawScreenRecordingTurnOn`, the setup dialog's rule).
**Restart Kiro Crew** quits and reopens the app through `update:relaunch`
(`useAppRelaunch`, the same call as About's **Restart now**), the restart macOS needs
to apply the grant, since the built-in driver runs in the app. An update the app holds installs on that quit, as on any quit. The
button stays busy from the click on, since a relaunch the app accepted is the app
quitting. A relaunch that does not run (the app refuses it, the call fails, or the
shell has no such call) shows Could not restart Kiro Crew. Quit it and open it again.
(`restart_failed`) under the row, through `ErrorNotice` with the host's `handoff`,
and the button can try again. Every notice on the card and the guide gives its
**Ask the agent** the neutral link colour (`askAgentTone="neutral"`, inline notices
only), so the link does not read as part of the error.
The card renders only where the bridge has both `ask` and `state` and its host shows
it: the setup card and the panel exist only while the desktop agent is offered, which
is only while its feature preview is on and this app runs the gateway it spawned. A plain browser tab, a remote
window and a gateway this app did not start keep the Settings card's own step that
names the holder, with **Open System Settings**. Where the bridge is there, a read
that fails (a refused call, an answer with no readings: `readGrantState` rejects)
shows Could not check permissions (`desktopAgent.permissions.read_failed`) and
**Retry** under the title in place of the
rows, in Settings and in the panel, since rows from an earlier read may no longer
hold; the next focus, summon or Retry reads again. Its hand-off is the host's
`handoff`, which both hosts turn off, each naming the draft a hand-off would lose:
the panel's unsent request (`panel.text`) and the Settings page's limit fields, which
commit on blur. A relaunch from either host loses neither: the limit fields commit on
the blur the Restart click brings, and the panel parks its unsent request as its
document goes away and starts the relaunched app with it in the field (below). **Allow** asks through
`computer-use:ask-grant` for its own grant. Its answer line is `GrantAnswerLine`, with
Allow as the button a `no_click` line names; after `not_owner` or `unsupported` the
row offers **Open System Settings**, which that line names. A `not_owner` line names
the app macOS holds responsible when its host has it (`holder`, `holderName` of the
gateway's `permissions.responsible`): the Settings card and the setup dialog pass it,
so it reads Click Open System Settings, then turn it on for Terminal.
(`grant_not_owner_named`). The card's own readings name no app, so its line says the
app that started Kiro Crew (`grant_not_owner`), as a line with no holder does. `asked`, `already_asked`
and `already_granted` read the grants again at once.

**The guide** (`website/electron/runtime/permission-guide/`) is the window main shows
after an ask answers `asked` or `already_asked`: a `type: "panel"` `BrowserWindow`,
frameless, transparent, not resizable, at the floating level, shown with
`showInactive()` so System Settings keeps focus, and titled
Kiro Crew, so the self denylist covers it. It loads `/desktop-agent/guide?grant=<word>`
on the dashboard origin through `loadDashboardWithToken`, navigates nowhere else, and
admits its page as a local surface while it is open. The page
(`PermissionGuidePage.tsx`) holds a heading that names the grant (Turn on
Accessibility, Turn on Screen Recording), one tile (this app's bundle name and Finder
icon) with a caption that says what to do in the list above the guide, and a close
button. By the time the guide shows, the app is usually already in that list,
switched off: macOS adds it when the app asks, and so does Kiro Crew's first trust
check (above). So the caption leads with the switch and keeps the drag for an app the
list does not show. It reads Turn on its switch above. Not listed? Drag this in. One
key per pane carries it (`turn_on_or_drag_accessibility` and
`turn_on_or_drag_screen_recording`), in at most the two lines the window is sized for
in every catalog. The tile reads as something to pick up and
adds no words: a grip at its leading edge, a raised card (`bg-elevated` with a strong
border and a shadow on the window's `bg` surface) whose border and grip take the
accent under the pointer, never moving (the dashboard's hover only repaints), and
whose shadow presses flatter with the grabbing cursor on a grab, and an accent arrow
before the heading that points up at the list above the window and bobs 2 px. The
bob is still under reduced motion (`AppMotionConfig`), and so is the tile's
transition (its `motion-reduce:` class). The grant is the route's `?grant=`
word (`guideGrantOf`); any other word
shows the tile with no heading or caption. Its strings come from the catalog and its
colors from theme tokens. A tile read that fails (a refused call, or main's null,
which it answers only when it could not read the tile, since it shows no guide
without a bundle) shows Could not load the icon to drag (`desktopAgent.guide.tile_failed`),
**Ask the agent** and **Retry** in the tile's place (`readGuideTile` rejects). The icon
is a Quick Look thumbnail at the tile's size (`nativeImage.createThumbnailFromPath`,
72 px), else the `normal` file icon (`app.getFileIcon`; `large` is no macOS size and
aborts the main process there), else the icon the app ships.

The guide's **Ask the agent** loads nothing into its 300 by 148 window (CSS pixels: its bounds follow the dashboard's zoom). The guide route
renders a hard exit (`PermissionGuideHardExit`, `permissionGuideHandoff.ts`) above
its route boundary, so the crash card's **Ask the agent** takes it too. The sink takes
the prompts the hand-off staged in this window and sends them to main through
`permission-guide:handoff`. Main accepts a list of 1 to 8 non-empty strings of at most
64 KiB each, from the guide's own top document only, and only while the main window's
view shows the dashboard's origin. It then sends the list with a request id to that
view as `permission-guide:stage-handoff`, and shows and focuses the main window, so a
question its page asks shows. That window's preload takes the request up before any
listener runs (`permission-guide:handoff-take`). Main grants a take once, and only
while that id is the hand-off it waits on: that is the one check of whether the
hand-off came too late (no take-up within `HANDOFF_TAKE_UP_MS`, 10 s, answers no) or
was replaced, and it runs before the page is asked to be left. From the take on, the
hand-off is committed: no deadline runs while a question the page asks is up. The
main window's shell (`subscribeGuideHandoff`) asks the page on screen to be left once
(`mayLeaveForNavigation`), passing the staging as the continuation, which never
refuses: a page whose discard dialog answers later (the artifact editor's, the
schedule editor's) refuses while it asks and resumes it once the person discards,
however long that takes. The staging applies the list as a pop-out's forwarded
hand-off (`applyNavIntentInMain`), staging the prompts for a fresh chat on `/chat` and
sending nothing, and answers yes. The shell answers no at once when the page refuses
without asking, and otherwise once every themed confirm the page asked (`hearConfirms`,
`ConfirmDialog.tsx`) is answered and, a task later, nothing was staged: Cancel, or a
page that does not resume after its question, which the next **Ask the agent** then
leaves at once. A newer hand-off while one is taken answers no at once and is sent
nowhere, so the guide stays and the person can click again; a newer one before the
take replaces it, and main answers the older no. The preload sends the shell's answer
on `permission-guide:handoff-answer` with the id, answers no without a take when
nothing listens, and sends nothing for a take main refused. Main closes the guide
(`handed_off`) only on a yes for that id from the main window's own top document on
the dashboard. While a hand-off is taken, a load of another document in the main
window's view, its renderer going away or the view's end answers it no
(`did-navigate`, `render-process-gone`, `destroyed`), so a page that can no longer
answer never holds it. A no, no main window on the dashboard, a refused call or a list
main does not accept leaves the guide on screen with its notice and **Retry**, and the
next **Ask the agent** stages a new prompt. As everywhere, **Ask the agent** shows only
while the gateway answers.

Its four page channels answer only the guide's own top document
(`permission-guide:tile`, `:drag`, `:close`, `:handoff`), and `:handoff-take` and
`:handoff-answer` only the main window's. `:drag` takes no argument: main calls
`startDrag({file, icon})` on the sender, where `file` is the `.app` that holds
`app.getPath("exe")`, never anything from the page, and `icon` is the tile's icon, or
the shipped one before the tile was read. With neither, main logs the miss and starts
no drag, since `startDrag` needs an icon. The person does
the drag and the switch; nothing sends anything to System Settings. One guide shows
at a time, and a second Allow replaces it.

While it shows, main reads the settings-window route at once and every 250 ms,
through the guide window's own session, so the request carries the dashboard cookie
the token exchange set. A frame places the guide centered under System Settings' app
list (the right two-thirds of the window), a small gap below its bottom edge, or
inside the window's bottom margin when the work area has no room below it. With no
frame in the first 3 s, the guide sits at the bottom center of the display under the
pointer, and it moves once a frame arrives. Main reads this app's own readings of both
grants every 500 ms while the guide shows, and sends each change to the page whose
Allow showed it, while that page is still on the dashboard origin, as
`computer-use:grant-changed`; the bridge's `onChanged` passes no payload, and the card
reads the grants again. The guide closes, once, on the first of: the grant reading
granted, or Restart for Screen Recording; the gateway answering a null frame for 1 s,
counted from its first null after a frame was seen (System Settings closed, quit,
minimized or moved to another Space); its close button; the window going away; ten
minutes. A read the gateway did not answer (a 503, a timeout, a refused or malformed
answer) counts toward no close, so a stalled gateway leaves the guide in place. It
never reopens by itself. Pinned by `website/electron/test/permission-guide.test.js`,
`PermissionGuidePage.test.tsx`, `App.permissionGuideHandoff.test.tsx` and
`PermissionsCard.test.tsx`.

### Sessions and places in Kiro Crew

The desktop agent's chat answers questions about the person's own sessions, and takes
them to a session or a place in the app, with three `kirocrew-core` tools no other
session lists: `sessions_overview`, `sessions_find` and `open_in_app`
(`mcp_tools/catalog/desktop_sessions.py`, handlers in `mcp_tools/desktop_sessions.py`).
They read and navigate. None sends to a session, changes a setting or asks for
approval; acting on a session and changing a setting are not part of them. The panel's
UI is unchanged: the tools answer the model, and the model answers in its usual reply,
which the panel shows and speaks as any other.

**Which session gets them.** `GET /api/session-tool-policy` answers `desktop_tools: true`
for a session whose slot is a desktop agent chat: origin `desktop_agent` and no app
(`dashboard/desktop_agent_sessions.py` `desktop_chat_of`, `with_desktop_tools`). Any
other value gives nothing (`ToolPolicy.desktop_tools`), and one in an agent's own file is dropped.
While the Ask Kiro Crew feature preview is off, or when it runs as a crew member, whom the three refuse, the chat is answered as a plain one, with no such entry, and a
chat that listed the tools before gets 409 `desktop_agent_off` from each route. `within_policy` adds the three
from the server's own catalog, as the agent's own spec narrows them (`ToolPolicy.gives_desktop_tool`): an exclude
withholds one, and so does an include list that does not name it, an empty one included.
The full list skips the domain (`mcp_tools.GIVEN_DOMAINS`), so no other session's list holds them or loads their module. The
chat keeps every tool a plain chat has: `list_sessions`, `search_chat_history` and
`get_chat_session` answer it as they answer any chat (history.md), so it still finds a
closed chat, which the three do not read. Each
handler calls a strict internal route, and the route checks the caller again: an
internally authenticated request whose session key the transport attests
(`session_key_is_attested`, else 403 `session_unattested`), and that key a desktop agent
chat's (else 403 `not_desktop_agent`); off macOS, 404. A session that calls a tool by
name without it in its list gets that 403 and no data. A desktop chat that runs as a crew
member gets 403 `member_scope_denied`, as that member's tools get from the owner's
session list, and a session a Slack shared user drives gets that gate's 403 on the whole
prefix (`shared_turn._OWNER_DATA_AREAS`). `test_session_reading_route_guards.py` holds
every session-reading route to the same guards. The two 403 caller refusals, the 409 with the preview off
and each outcome of an open whose target was read (404 `unknown_target`, 409, 504,
opened), are audited through SEL (`log_api_access`, source `mcp`); a 400, the 503 and
the 404 off macOS are not.

**The first list.** A client reads `tools/list` once for a session, while the session is
still starting. The panel's chat names no agent, so in that window the gateway knows the
agent only as the one the start recorded (`SessionManager.starting_agent`). For a desktop
agent chat alone the policy route answers in full there, for the relayed listing and for a
plain policy read, so the first list holds the three tools on a packaged install and on
any other. Any other session keeps its 404 in that window. A desktop chat takes no process
from the warm pool (`bypass_desktop_agent`), because a pooled process listed its tools for
no session. Pinned by `test_desktop_agent_first_listing.py`, which starts each session with
no agent set and asks from inside the start.

**The roster** (`read_roster`) is the owner's sidebar:
`serialize_slots_yielding(dashboard_user=True)` through the sidebar's own filter (a
chat-page surface only, a Slack row the list setting hides unless it waits on the
person, a mate thread's session while that thread hides them, and in every edition but
LTS, which has no Crew Mode, a worker whose root is listed). One fixture,
`test/fixtures/sidebar_rows.json`, holds that filter and the sidebar's own to one answer. It then leaves out an app-scoped session, an incognito or temporary
one (by the row, the slot, or a stricter mode a save thread folded that the loop has
not applied yet, `_pending_memory_mode`), one bound to a crew member's private store (`owner_member`, `owner_member_id` or
`former_owner` on the row, or a store `_store_is_member_owned` names, or one the config has no record of) and the desktop
agent's own chats. A row whose key another session took while the rows were read is left out
(`incarnation`), and so is a session that this same rule leaves out, or that shows another conversation, when the answer
or the open is made (`still_roster`; both ask `_listed`, and the counts are that last read's). Each such read asks every session's transcript on disk too (`open_files`: which file it is, its mode, its memory store and its app): one that another gateway on the same data home made private or bound to a member's store is left out and counted as private, one that cannot be read is left out and counted as such ("1 session could not be read."), and an app's that a resume opened under a plain tab is counted with the app sessions. While the gateway still opens its saved tabs and channels (`slot_list_rebuilding`), the report and the find say that some sessions may be missing (`STILL_OPENING`). A config that cannot be read, so a member's store cannot be told
apart, refuses the whole read with 503 `roster_unavailable`, never a partial list. Each
row has no slot key (a session is named by whoever makes it, and the stored key can hold a credential in a spelling no redaction knows). It has `target` (what an open names), title, `untitled`, state, last activity, folder, tags and summary. Each is what the person
sees: a tag is its name from the tag vocabulary, never the id the row carries, and a tag
with no entry is left out; the time is the sidebar's ladder (last prompt or finished turn,
else the newest row, else the start). The
summary is the side panel's cached one (`read_intent_summary_or_busy`), one line, read
only while `session_summary.enabled` is on and never generated here; one the session has moved on from since is marked `summary_stale`. Every text is
redacted as the session search shows a text (`search_shown_text.installed_text`: the core and the edition's rules, withheld when one fails), as it came and again once it is on one line, since that can join a value to its label, and then cut: title and folder 120 characters,
summary 160, at most 8 tags of 40 (`more_tags` counts the rest). The cut is the
answer's: the find matches the whole texts, every goal of the summary included. The title is the one the sidebar shows
(`sidebar_title`): a row the sidebar shows with its untitled label (`isUntitledSession`:
no title, the slot key as the title, or `NEW_SESSION_TITLE` in either ellipsis
spelling) has an empty title and `untitled: true`, so the placeholder is never matched
or spoken, and the find's `say` line names such a session "an untitled session".
The roster also counts the sidebar's sessions it left out: `private` (incognito,
temporary, or a crew member's store) and `app`. It counts and never names them; the
desktop agent's own chats are not counted.

The state (`running`, `waiting`, `interrupted`, `idle`) is the sidebar's lane rule over the
same row (`desktop_agent_sessions_state.state_of_row`, the sidebar's `inferLane`): an
approval, a question, a choice at the end of the newest reply (`has_options`, between turns
only and not while a conductor's crew still moves) and a crew's wait on the person are all
`waiting`; a turn, a sub-agent, a workflow, a queued message, a loop or a running crew is
`running`. `test/fixtures/session_lanes.json` holds both sides to one answer for every row
field and signal the rule reads, the crew's (`crew_signals`, the sidebar's `crewLaneSets`)
included. Two words differ from the lanes: a cut-off turn, which the sidebar puts in
Waiting, is `interrupted`, and a card only the full chat draws (`needs_full_chat`) is
`waiting`. What the row does not carry (a spawn approval, a workflow, a loop or watch, one with no limit too) is read from
the live stores, and work that cannot be read counts as `running`, never `idle`.

Rows are newest first by instant (`newest_first`, `history_schema.transcript_sort_key`):
the stamps carry UTC, the host's offset or none, so their text does not order them. A
row whose stamp names no instant is last, and the find breaks a tie the same way.

**`sessions_overview`** (`GET /api/desktop-agent-sessions/overview`,
`desktop_agent.sessions.overview`) answers `{ok, say, counts, sessions, more}`: one
spoken line (`5 sessions, 4 idle. Waiting for you: "Fix login page". 1 private
session was not read.`), the
count per state, at most 50 rows and how many more there are. Of more than 50 sessions the
rows are those that wait for the person, then the newest, and the line says so ("This
report names 50 of them, ..."). For an engine that cuts a long tool result (the tool names the room it has, `mcp_reply_limit`) the answer holds the whole rows that fit, in that same order, and the line and `more` count them. A row's `state` is the line's own word (`waiting for you`).
The line names up to three sessions that wait for the person right after the counts,
because the panel's small bubble cuts its end. When it names them all it does not count them too. The last sentences are the left-out count, so the line agrees with the sidebar, and the number of named sessions whose saved summary could not be read, each there only when it is not zero; such a row has `summary_unread`. The
tool's description asks for the line in the person's language with titles unchanged, titles in quotes and a blank line between sessions the reply names: the open
panel then shows one per line, and the mark's caption, which joins paragraphs with
` · `, does not run them together.

**`sessions_find(query)`** (`GET .../find?q=`, `desktop_agent.sessions.find`; 1 to 200
characters, else 400 `invalid_query`) scores every session of the roster and answers the best 5,
and `more` for the matches past them. A match in the summary, folder, tags or chat has a
`reason`, one sentence (`Its summary has the words Fix, login and page.`, the field's own
words and not the person's); one the title shows has none
(`dashboard/desktop_agent_sessions_find.py`). The words of the ask, less the words that
only frame it (English, Chinese, Japanese, Korean and Thai) and at most 12, are matched
against title, summary, folder and tags (`dashboard/desktop_agent_sessions_words.py`), each
field weighted, by the kind of word:

| Word | What it matches |
|---|---|
| Plain (`login`; a script with word spaces) | the same word, its stem, a word it begins (three letters or more) or one spelled nearly like it (`difflib`); one of two letters or fewer only itself |
| With a digit, or signs between short parts (`v2`, `1.2.3`, `R&D`) | as written, with no letter or digit running on |
| Chinese, Japanese, Korean, Thai | inside the text, whole or by at least half of the word's overlapping character pairs |

That only ranks. Whether a session is the one the person asked for is one rule (`is_whole`): its title has the words as
they were asked, whole and in their order. Both are folded and split on white space, the same for every script, and a word is equal to the one there or it is not: `42` is not `42,`, `登录` is not
`登录页面`. The ask is read as given, words that only frame it included ("open the session about"): the tool asks for the query without them. In every doubt a title is the nearest.
Nothing in a summary, folder, tag or chat makes a session the one. It ranks above every other and `say` is `Found "Fix login page".`; without one,
`say` is `Nothing matches exactly. Nearest: "Fix login page".` and the agent asks before it opens it.
`test_desktop_agent_sessions_rules.py` is this rule as a table. One function (`_runs`) splits the query and the text, and a letter
keeps its combining marks and joiners in it (`search_fold.is_mark`); no cut of a title, summary or snippet parts them. The
scripts are read as the session search reads them: `search_fold.fold_text` (so full-width letters match plain ones),
`cjk_script.script_runs`, and the gateway's Chinese dictionary. A lone character of a
longer ask counts for little. A lone character is never searched for in the chats;
when the ask has nothing else, the `hint` says that they were not searched. The dashboard's own content search
(`history_reads._search_excluding_incognito`, the `GET /api/sessions/search` arm that
judges each row under the transcript lock and leaves out incognito and temporary
sessions; here `open_files` is asked again in that same hold, so a hit comes only from the one file
the session reads now, with its meaning leg while `session.semantic_search` is on) adds the sessions
whose chat holds the words; when the whole ask finds fewer than 5, its three longest
words of four letters or more are searched one by one, and the others too while nothing
matched. A long word of an unspaced script is also searched by parts, and counts once. The search is narrowed to the roster's transcripts (`_roster_scope`, a
`FolderScope`) before its scan window (`session.search_scan_window`) is counted and before
the meaning leg ranks, so the find never reaches past the sidebar and no closed or left-out
transcript takes a roster chat's place. Only the reads that cost a file have a limit: 500
summaries (`SUMMARY_READS`, a gateway's whole set of live sessions) and that window. What a
limit, a fault or another writer's lock left unread is counted and said in
`say` and `hint` ("Not read: 1 summary and the text of 3 chats."; "the meaning of some chats" while the meaning index is still being built), so a miss is not
reported as proof. A search that filled its 20 rows makes the count of matches "at least",
and a query of more than 12 words has a `hint` that names the ones left out (lone characters first). The
field match and the content search each run in a worker thread, off the event loop, one after the other. A snippet is redacted as the search route
redacts it, then cut like every other text. A failed content search keeps
the field matches and says that the chats' text was not read.
The first search of a large history with no index yet can take longer than the tool's 30 s, so
an answer waits 15 s for its reads, the summaries and then the chats (`CONTENT_WAIT_S`): a summary not read by then is counted as unread, and past it the answer gives the field matches
and a `hint` to find again in a minute, while the one search goes on.

**Closed chats.** The find reads open sessions only, and a miss repeats the person's words (`No open session matches "login page".`, with `in what was read` while something is `Not read`, the sessions that could not be read (their number only) and the chats an ask of one character leaves out included). When nothing matches, or no title
has the ask, the answer carries a `hint` (`OLDER_CHATS_HINT`) that sends the agent to
`search_chat_history` before it says there is no such chat. The
request entry and the skill say the same.

**`open_in_app(target)`** (`POST .../open` `{"target"}`, `desktop_agent.sessions.open`,
4 KiB body, target at most 290 characters, else 400 `invalid_target`) takes
a row's `target` (`session:<identity>`), a session of the roster and so never a closed chat nor another session that took its key since, or `location:<id>`, a UI index location
that has a page (its first placement route that starts with `/`; the shell judges the
route); anything else is 404 `unknown_target`. A place opens without a read of the sessions. The identity (`slot_identity`) covers the session, its transcript and its memory store, so a tab that a scheduled job took over is another one. The open raises the main window, so it
passes the latch the mutating `computer_*` verbs pass (`desktop_agent.open_refusal`,
`Hold.run_refusal`): while the person has paused the run, taken the app back or stopped it,
and once the run that asked has ended (the route reads which one before its first wait), it answers 409 `run_held` with that latch's own words and sends
no frame. The two reads have no latch. The route pushes a `desktop_agent_open` frame
`{id, route, expires_at}` to the host owner's sockets; `route` is a place's page or a session's
own, `/chat?sid=<slot>&live=<identity>`. Only the panel listens
for it (`website/src/pages/desktop-agent/useDesktopAgentOpen.ts`): it calls
`desktopAgentAPI.openInApp({id, route, expiresAt})`, and the shell checks the route again
(`runtime/desktop-agent/open-in-app.js` `isDashboardRoute`: it stays on the
dashboard's origin, never `//`, a backslash, a fragment, a control character or an API
path) and opens it in the focused window while that shows this gateway's dashboard, else
in the main one (`dashboard-session.js` `dashboardWindowFor`, which the
app windows use too; `openDashboardRoute`). The panel then
posts `POST /api/computer-use/desktop-agent/opened` `{id, opened}`
(`desktop_agent.opened`, the desktop agent's gate; only the panel answers: a browser tab on
`/desktop-agent` has no bridge, and the shell answers null to any other window of the app; 400 `invalid_id` or
`invalid_opened`, 404 `unknown_open` for an id no open waits on or one already
answered). An open can wait in the panel's queue until `expires_at`. When its turn comes the shell asks the gateway (`run-stop.js` `mayOpen`,
`GET /api/computer-use/desktop-agent?open=<id>`, answered `open`; `may_still_open`), which makes the route's checks again: the run that asked is
still going, by the hold's generation that every ask and every Resume moves on, the feature preview is still on, and the session is the same one, listed and not private. Anything but a yes opens nothing. The
page then asks for that very conversation (`identity` on `GET /api/chat/slots/{slot}`, 404 for another one or a closed session, asked once the answer is
rendered), first with one row before anything moves and then on every page the switch reads. After the first read the page on screen is asked whether it may be left, and a refusal changes nothing. So a session closed or replaced since is said to be closed and never brought back, and the page stays as it is when the first read says so; a Remote Crew in front gives way to the local Crew, where the notice is (`openInAppPath.ts`). The open answers `{ok, title}` once the window came forward and was sent the route, and the
tool says `Asked Kiro Crew to show "Fix login page".`, not that it opened: a page there with unsaved work
may keep the window (`NavigationLeaveGuard`), which no answer carries. It is 409
`not_opened` when the shell could not or no owner socket took the frame, and 504
`panel_unanswered` when no answer came within 5 s of the push, however slow another tab is to take the frame. The window may have moved then, so for that
code and for a lost gateway answer the tool says that it does not know. `expires_at` (epoch ms) is 4 s after the
frame is sent: the panel gives no answer to a later one and the shell raises nothing, so no
window comes up after a `panel_unanswered`. A main window that is minimised is restored,
one closed to the tray or on another Space is shown where it is, and one still loading or
reloading, or whose page has not mounted its `navigate` listener yet (`installNavigateReady`), on another origin or destroyed is `not_opened` and does not move. It adds no element: the window comes
forward on a screen it already has.

**Routing.** The request entry's routing line (`DESKTOP_AGENT_SESSIONS_ROUTING`), on every ask of
the panel, tells the model to use these tools, never the `computer_*` tools on the Kiro Crew
window, and to tell the person in their own language with session titles unchanged, since the
tools answer in English. The tool descriptions do not repeat it; the bundled skill's section
on the entry has one line. A message typed to the desktop chat in the main window has no entry of its own: the
rule is in the conversation from the ask that made the chat. The addressee question
of `voice.addressed` says that a question about the person's sessions or a place in
Kiro Crew is `reply` and a request to be taken to one is `act`, so hands-free voice
sends both to the agent. The 11 `computer_*` tools and their refusal of Kiro Crew's own
window are unchanged. The chat's approval mode decides on a card, as for every tool: Normal
asks for each of the three; Reads runs the two reads
(`hooks._FIRST_PARTY_READ_ONLY_MCP_TOOLS`) and asks for `open_in_app`, which moves a window;
Approve for me leaves each to the runtime's classifier; Trust and YOLO ask for none.
Pinned by `test_desktop_agent_sessions.py`, `test_desktop_agent_sessions_state.py`,
`test_desktop_agent_sessions_find.py`, `test_desktop_agent_sessions_routes.py`,
`test_mcp_tools_desktop_sessions.py`, `test_mcp_shared_caller_identity.py`,
`desktop-agent-open-in-app.test.js` and `useDesktopAgentOpen.test.ts`.

### Writing and drawing on the screen

The desktop agent's chat writes and draws over every app of the Mac's screen with two
`kirocrew-core` tools: `screen_draw` and `screen_clear`
(`mcp_tools/catalog/desktop_screen.py`). They are given, listed and refused as the session
tools above are (`desktop_tools`, `mcp_tools.given_domains`), and on a Mac only. They are no
`computer_*` tools: they read no app's content and send no input. Each calls a strict internal
route, `POST /api/desktop-agent-screen/draw` or `.../clear`
(`dashboard/handlers/desktop_agent_screen_routes.py`), which checks the caller with the
session tools' own check: 403 for any other session, 404 off macOS, 409 `desktop_agent_off`
with the feature preview off. A session a Slack shared user drives is refused by path. The
request entry of every ask says that the agent can draw and when (`DESKTOP_AGENT_DRAWING`), and
the bundled skill says how. It draws when the person asks it to write, draw, mark or point, or asks
where something is or how to find it on the screen, and for no other answer. A chat clears only its own drawing. A chat that runs in a remote
workspace has neither tool (`session_environment.LOCAL_ONLY_CORE_TOOLS`), and the route draws
nothing for one. No approval card is asked for the two, in Normal, Reads, Approve for me,
Trust or YOLO (the gate's `desktop-drawing` row, `desktop_agent.draws_unasked`). What makes that
safe is what a drawing is held to, not that anyone agreed to it: clicks go through it, the ghost
says whose it is, it is cleared by time, by Stop and by the next action, and no text of it lies over
System Settings. They are not reads. The
exemption is for these two names, from this chat's own session, on a Mac. Every other tool of the
chat keeps its card, and so do the two from any other caller, in a mode that runs only proven
reads, and when governance or a `confirm_tools` pattern wants the prompt.

**An item** (`computer_use/drawing_items.py`) is one of a closed list of kinds: `text`, `line`,
`arrow`, `circle`, `box`, `path` (2 to 200 points) and `ring` (around an element). It has a colour
of eight names, one of three widths and one of three text sizes. Its points are fractions from 0 to
1 of a display, or of the frame of the window of `app`; `in` says which, and nothing else, so an
item at an element is on that element's window either way. Every kind but a path can name an
`element` by its index in this chat's last `computer_get_state` instead: a ring, a circle or a box
goes around it, a line under it, an arrow points at it (`from` names the element it starts at) and a
text stands beside it. A path keeps its sharp corners and rounds the others. The window is then read
again, and the item is drawn only on what is surely the element the agent was shown (`_found`),
where it is now. The window must have the same frame as then, and both walks must be whole: neither
cut by its budget nor narrowed for the reply. One rule finds the element (`_found`): it is at the
same path from the window down, so each container on the way and the element have the same role,
subrole and title and the same place among their siblings; it has a title or a value of its own (an
icon button's description is its value), which is the same; and nothing beside it, or in its row, is
just like it. In a row the whole row must hold the same besides, no row beside it may hold just
that, in both walks, and a row is known by what it holds. No label of a neighbour counts. It must be
in view too: its middle lies in every container around it that has a frame, a scroll area for one,
and not under a header that the rows of its list scroll behind, else the sentence asks to scroll it
into view (`_seen`). The walk leaves untitled groups out and lists what they hold in their place
(`_is_elidable`), so outside rows a card has no name in it: a button that stays in its place while
only the text of its card changes is taken for the same button. In every other case the item is
refused, and the sentence asks for a new read or for points. So a very large window, a web page for
one, takes points only. An index belongs to the window that this chat's last `computer_get_state` of
the app read (`SnapshotIndex.last_read`, kept also when that window is closed): with another window
of the app in front it is refused, and the sentence asks for a new read. The app is resolved and
refused as the `computer_*` tools do it (`policy.check_app`), and a window that moved since that
state refuses the element. Without `display` or `app` the drawing goes on the display of the app the
run last acted on, else of the app the person had in front. A call has 1 to 24 items, and 40 are on
the screen at most. `seconds` is 1 to 300, 15 by default. A call adds to what is shown;
`screen_clear` first starts again. A wrong item is refused by itself; the answer (`drawn`,
`on_screen`, `seconds`, `display`, `displays`) names each one that was `refused` or `cut`, and why.
A call that draws nothing at all, because the run is held or the screen cannot be read, answers 409
`not_drawn` with the reason. A field that is null or of a wrong type refuses its item; it never
stands for the default.

**A text** loses its control and format characters (so it cannot turn its direction or hide a
part), passes `redact_via_context` whole, wraps to its display and is cut to 3 lines of 80
characters. It is moved, not cut, when it would leave the display. Its width is not guessed: the
drawing process says where each character ends in the font that it draws with (`measure`), a
stand-in font for Chinese or an emoji included, and the wrap, the place and the rectangle follow
from that. It reaches the screen as a plain string, never as markup.

**The layer** is one process of the gateway's (`computer_use/annotation_proc.py`, supervised
by `computer_use/annotation.py`): a borderless, clear window per display on every Space.
`setIgnoresMouseEvents:` lets every click through, and the process reads no input and never
becomes key or front. An agent's screenshot is one window's own buffer, so a drawing is never
in one. `setSharingType: 0` keeps it out of the older kind of capture too, but a
ScreenCaptureKit client on a newer macOS that takes the whole display, such as a screen
share, can show it to others. Its level is 2: over application windows (0), under the
panel (3), menus, the menu bar, the Dock, notifications and the alerts macOS shows over other
apps, so each of those covers a drawing. The real-pointer guard leaves its windows out by the
pid of the live child (`overlay.drawing_pid`), so a `global` click under a drawing is judged by
the app below. Nothing has a fill. Strokes appear one after another, as a hand draws, all
within 3 s, and at once when the person reduces motion. The process starts with the first
drawing and is killed with the last: its end is what clears the screen.

**One way onto the screen.** A call first asks whether the chat may draw, before anything is read.
Then it has the process measure its texts, and after that finds the app and its elements; the watch
goes on meanwhile. Then it takes the turn, reads the screen and the switches once, judges by that
one reading the marks that are there and the new ones alike, and passes one gate, with no wait
between it and the send. The gate looks at a counter that the route read before its first wait: an
acting call, as it begins and again when it is over, Pause, Stop, the run's end and Computer Use
turned off raise it, and a call it moved on for draws nothing. The same is asked once more in the
step that writes the scene to the process. A clear is noted on the calls under way, for its own chat
alone, so it touches nothing of another chat's, and the failed turn of a chat that is not the one of
the run or of the drawing does nothing. The watch reads and judges the same way every 250 ms, from
read to read, while something is shown. The reads run on computer use's own workers
(`dispatch_pool.run_dispatch`), so a hung one does not hold the gateway's exit. Each has a limit (2
s, and 15 s to find an app and its elements); no answer is a no. What is shown stands on one read of
the screen for half a second at most (`LATE_SECS`), counted from that read: by then the process has
shown the scene and the watch's next look is over, whatever they waited for (the turn, the read, a
measurement, the process's answer), or the process is killed and everything goes. The process keeps
that end by itself: each scene and each keep carries the moment, by the clock every process of a Mac
shares, and nothing else renews it, so a stalled gateway leaves nothing on the screen, and a scene
that comes out of the pipe too late, or takes too long to make, is not shown. That look begins 250
ms after the read, not after the answer. So what may not be on the screen beside a drawing finds it
gone within half a second at the worst. A call whose scene was not shown in time fails as for any
other fault. A process that is new, or cleared itself, shows an empty scene, and nothing of the old
one is sent again. A call that was stopped, or whose chat may not draw any more, is refused before
it touches the screen, so it takes no other chat's drawing away.

**One scene, one end.** All that is shown ends together: a call that draws sets the end for
everything, its `seconds` from then on. One whose items were all refused changes no end.

**The rule** (`computer_use/drawing_screen_macos.py`, `why_not`) reads the window list (numbers,
owners, layers and bounds, never a title), the displays, the lock, and whether secure keyboard entry
is on (`IsSecureEventInputEnabled`, one flag, no permission). While it is on a password field has
the focus, in whatever app, so nothing is drawn and what is shown goes. A terminal can keep it on
for good; then nothing can be drawn, and the refusal says so. A program is named by its file, not by
its translated name. A macOS security or permission window is not looked up in a list, which would
always miss one: a window of a program under `/System` counts as one unless the program is a known
part of the desktop (`SHELL`), a known helper (`HELPERS`), an app or an input method, or one of nine
utilities named by its whole path (`UTILITIES`; About This Mac is one). What handles passwords is on
none of the lists: Ticket Viewer, Directory Utility, and the windows of AirPlay, Quick Look, Siri
and Writing Tools, which can ask for a password or for consent. An app whose own work is passwords
or consent counts as one wherever macOS keeps it, by its name and by any program inside its bundle
(`SECRET_APPS`: Keychain Access, Passwords, Migration Assistant, Siri). An app that only asks for a
password at times, such as Mail or Screen Sharing, is an ordinary one, and secure keyboard entry
tells of its field. A window of such a program, or of System Settings, whose place cannot be read
makes the screen unreadable; one of no size does not. Any other window whose place cannot be read
counts as over everything below it. A window covers a mark on whatever layer it is, but for the
desktop's own parts and Kiro Crew's floating ones, and only where it lies over a stroke with its
edge, over a text's rectangle, or over an element the item names: a ring or an arrow never shows the
way to a control that is hidden. The ghost beside a stroke is judged as a mark is, and stands where
no window covers it. A text is refused over a System Settings window also where other windows cover
that one, since macOS does not say whether a window hides what is behind it. The refusal says so,
and names where that very text fits: the display's number, and the range its point can be in, on the
largest side that is free of System Settings with a margin around the text (`free_of_settings`), so
the model can write there at once. For an item on the display, which lies over ordinary windows, only a window
over the drawing's own layer counts, and only over the ghost: no drawing stays without what says
whose it is. A window can be drawn on only on layer 0.

| What ends it | What goes | How soon |
|---|---|---|
| The scene's end, by the gateway's clock and the child's | all | at the second |
| `screen_clear` of the chat that drew it | all; the answer comes when a drawing in the making is gone too | at once |
| The run's next acting `computer_*` call, a launch too | all | before its input is sent |
| Pause and Stop from the panel, the menu bar or the shortcut, and the person taking the app back; another desktop chat's ask; a turn that was stopped or failed | all | at once |
| Computer Use turned off | all | at once; half a second when a policy or a file did it |
| Ask Kiro Crew turned off, the chat closed | all | half a second |
| The screen locked, or its lock unknown | all | half a second |
| Secure keyboard entry on, or not readable | all, and nothing new | half a second |
| A macOS security or permission window opened, or a window whose program cannot be read | all, and nothing new | half a second |
| The displays changed (an id, a place or a size), or the screen could not be read in time, by the watch or by a second call | all | half a second |
| Its window moved, closed, hid, or is covered at that place | that window's items | half a second |
| The person scrolls, or presses a key or a mouse button, anywhere | every window's items; what is on the display stays | half a second |
| A System Settings window under a text | that text; a stroke stays | half a second |
| Half a second after a read of the screen the scene was not shown, or the next look not over: a slow read, a call that has the turn, or a child that does not answer | all: the child is killed | half a second |
| The gateway stalled, or its watch ended | all, by the child itself | half a second |
| The gateway ended or crashed | all: the child's input ends | at once |

An acting call kills the child from its own thread, so a busy event loop does not keep the drawing
up, and waits until it has exited, at most 0.3 s; then the input is sent, confirmed or not: an
action is never refused because of a drawing. What was drawn while the act was on its way goes in
the same way when it is over. A process that was killed and has not exited is kept as ours: no
second one is started beside it, and `screen_clear` answers 409 `not_cleared`. It does not wait
behind a read of the screen, and not at all when no child runs. So the agent acts first and draws
last. The person's own scroll, click or key press is read from the idle time of those events alone,
so one in the panel or in another app takes the marks on windows away too: to type the next question
clears them, and a note on the display stays. It neither pauses the run nor makes an app its target.

A turn that ends as it should leaves the drawing: the reply that says "press this one" ends the
turn. After it a new one is refused, on the latch `open_in_app` waits on. An end that lands while a
drawing is made wins: one marked before its scene is sent is not sent, and one marked later is taken
down. Nothing is put back. A stroke that would go past the edge of its display, with its width, is
refused, and the answer names the display of each item that is not on the call's own. A panel's Stop
is on the screen only during a run; after it the drawing ends by its time, by `screen_clear` or by
any row above.

**Why it cannot pose as the system.** Text on the screen is words a model chose, and the model may
have read them in a page. So: every text starts with the Kiro ghost, one of two or three lines
carries it on its last line too, and each call's strokes have one beside them, drawn before them,
put there by the gateway and not by an argument. macOS shows all notification banners in one window
of NotificationCenter that is always there, on layer 21 and as large as the display (measured), so
the window list cannot tell where a banner is. A banner sits at the top right and can hide the ghost
of one line, but not both and still leave words between them to read. A stroke with no place for it,
clear of the window's own buttons, of the elements named and of other windows, is not drawn. One
handwritten font and an edge, with no filled panel, no button, no icon and no free colour, look like
nothing macOS draws. It cannot be pressed or typed into, so it can take no password. It is gone
while a password field has the focus or a security or permission window is open, strokes included,
so it cannot say which button to press there, and it never writes over System Settings. It lies
under every real alert, menu and notification. What stays: a text in plain words can still ask for
something unwise, as the same reply in the panel can.

Pinned by `test_desktop_agent_drawing_items.py`, `test_desktop_agent_drawing_child.py`,
`test_desktop_agent_drawing.py` and `test_desktop_agent_screen_routes.py`.

---

## Files

| File | Purpose |
|---|---|
| `computer_use/types.py` | The import path for every constant + frozen dataclass, re-exporting the two owners below; dependency-free and platform-free |
| `computer_use/types_tools.py` | The tool names and their read and mutate classes, and the vocabulary and bounds of a call's arguments: click methods, Windows named actions, mouse buttons, coordinate and click-count bounds, drag shapes and steps, tree budgets and length caps, scroll directions and pages |
| `computer_use/types_cursor_motion.py` | The cosmetic cursor's path, settle-spring and sampling numbers `cursor_motion` reads |
| `computer_use/keymap.py` | The platform-free spec grammar (`parse_spec()` → `KeySpec`, `KEY_ALIASES` / `MODIFIER_ALIASES` and their canonicalizers, `shifted_glyph()` and `key_character()` for a live-layout driver) over macOS's Carbon keycodes, which are US key positions, + CG flag masks (`parse_key()`) |
| `computer_use/policy.py` | The one retained app refusal (Kiro Crew's own window) + the operator's allow/deny lists, secure-target + text refusals, the click-target/method/button refusals + `resolve_click_method`, `redact_result` |
| `computer_use/atspi_text.py` | Which parts of a long AT-SPI text a walk reads, and how they stand together |
| `computer_use/credential_fields.py` | Takes credentials out of the texts of a tree or an app list, read whole and together, before any is cut |
| `computer_use/render.py` | Tree/app-list rendering, `fingerprint`, secure placeholder |
| `computer_use/index.py` | `SnapshotIndex`: TTL, cap, `resolve`, `end_turn`, the shared index's sweep of expired entries, drift message, and `ReadAgain`, the drift or stale refusal after which the window is read again |
| `computer_use/tree_cut.py` | Which records a tree over `TREE_RESPONSE_BUDGET` shows: `wanted` (their order), `shown_lines` (the rows, and a line for each gap), platform-free |
| `computer_use/refresh_diff.py` | The changed-rows refresh behind `computer_use.refresh_diff`: `Shown` (the lines one session was shown of one window), `keep`, `refreshed`, the rules and the words (`REPLACED`, `ONLY_CHANGED`, `GONE_ROWS`), platform-free |
| `computer_use/window_change.py` | Whether a mutating action closed the window it acted on or opened another one of its app, and the dialog that holds a window's input: `read`, `compare`, `with_opened`, `blocker`, `blocked_line`, `with_blocker`, the two calls `tools._run` makes (`held_notes`, `with_named`, which apply `policy.check_app`) and the words (`WINDOW_CLOSED`, `NEW_WINDOW`, `NOT_READ`, `BLOCKED_BY`), platform-free |
| `computer_use/lookup_drift.py` | The drift a backend's own element lookup found (`DriftFact`, `DriftResult`, `refused`) and `Drifted`, which `service.drift_refusal` maps to the drift refusal |
| `computer_use/enable_state.py` | The keystone primary enable + the operator's app allow/deny lists + the `keep_screen_awake` and `desktop_agent_screenshots` switches (read fail-soft to off) |
| `computer_use/backend.py` | `ComputerUseBackend` ABC, `UnsupportedBackend`, registry, the one platform branch, the shared launch flow (`run_launch`), the one exception-to-refusal seam of the native drivers (`run_guarded`) and the live stream's `live_frame` seam (`unsupported` unless a driver answers it) |
| `computer_use/gate.py` | The SEL audit of every call, every real-pointer gesture and every keyboard focus take, plus the observation shims (`apply_observation_ceiling`, `permitted_observation_channels`, `withheld_screenshot_note`) the renderers route through, which withhold the screenshot channel from a desktop agent session while its switch is off |
| `computer_use/tools.py` | The single in-gateway dispatch chokepoint: validation, enable, the desktop agent's hold, audit, target/freshness/input checks, driver dispatch and response shaping; the import path and patch surface (a `_facade_mirror` facade) of `tools_args` and `tools_shape` |
| `computer_use/tools_shape.py` | The result shaping `tools` hands out: the app list and snapshot renderers, the element and frame payload readers, the desktop sentence and its detail strip, and the notes appended to a result |
| `computer_use/desktop_agent/__init__.py` | The desktop agent's fail-closed entry points the chokepoint and the gate call: `desktop_caller`, `screenshots_withheld`, `hold_refusal`, `pointer_refusal`, `note_target`, `own_input`, and the per-thread call record (`calling`, `call_attested`) the observation ceiling reads |
| `computer_use/desktop_agent/identity.py` | Whether a session key is a desktop agent session: the run's key, a slot of origin `desktop_agent`, or a sub-agent lineage reaching one, through lookups the dashboard installs; `desktop_caller` reads that with whether the key was attested (an unattested key never has a root, and is a desktop caller while a desktop turn is live) |
| `computer_use/structured.py` | One tool call as data for a caller inside the gateway: `dispatch_structured` over the unchanged `tools.dispatch_tool`, the redacted rows of the window its text shows (`export`, `note`), and `call`, the same off the event loop inside the session's frame scope |
| `computer_use/desktop_agent/loop.py` | A fast run from the request to its ending: the start bound, the steps, the pauses, the budgets and `Outcome` |
| `computer_use/desktop_agent/decide.py` | `computer.task`: the five requests a fast run sends and how each answer is read |
| `computer_use/desktop_agent/moves.py` | What a fast run may pick from: the app a request names, the words of the request, and the controls and fields of a window |
| `computer_use/desktop_agent/never.py` | The closed lists of apps and acts no fast run touches |
| `computer_use/desktop_agent/apps.py` | The open and installed apps a request may name, with the target policy applied |
| `dashboard/desktop_run.py` | The panel's ask of a chat, the run that its words' own turn starts, and a fast run in the desktop chat's turn: who may start one, its tool rows, its last line and the `[Desktop run]` context entry |
| `computer_use/desktop_agent/addressed.py` | `voice.addressed`: the question, the request state clipped to `text_limit`, the realtime qualification, the thresholds, and `judge`, which fails closed to `none` and logs no text |
| `computer_use/desktop_agent/hold.py` | The desktop agent run's state machine (a desktop session's mutating verb runs only while it is `running`), its stop count, its takeover poller with the panel-input settle, and the pointer rule, over `macos_ffi.seconds_since_input` |
| `computer_use/hid_witness.py` | The seam that tells the desktop agent's hold, event by event, what a global click or drag posts to the HID event tap (`gesture`, `witnessing`), so only those events count as the gateway's own |
| `computer_use/tools_args.py` | The tools' argument vocabulary (the `ARG_*` wire names) and the readers that turn a validated payload into values: the optional int, bool and coordinate arguments, and the click and drag requests with `auto` resolved to a concrete method |
| `computer_use/dispatch_pool.py` | The bounded pool every dispatch runs on (`dispatch_executor`, four `mc-computer` workers), apart from the gateway's teardown pool and left out of the exit join; `run_dispatch`, the one entry, refuses a call the gateway's stop finds not yet started |
| `computer_use/service.py` | Blocking snapshot/index/screenshot orchestration over the active backend, the one place that says the real pointer moved or keyboard focus was taken, the one place that adds the Effect line, the process-wide pointer lane a pointer-moving gesture holds (`_pointer_lane`), the point checks a coordinate gesture gets inside it right before the driver call (`_aimed`), and `live_frame`, one live-stream frame under the model's screenshot floors; no policy decisions |
| `computer_use/effect.py` | The Effect line's one owner, platform-free: the closed values and reasons, the downgrade rule (`resolve`), the line, the write-did-not-apply refusal and the bounded reread |
| `computer_use/windows_driver.py` | `WindowsBackend`: observation + all seven input verbs — the UIA pattern ladder, pointer confinement, verified focus, and the closed `perform_action` vocabulary |
| `computer_use/point_click.py` | A coordinate `auto` click resolved to the indexed control the backend's live hit test finds on top at the point, platform-free: the cached snapshot, the moved-window check, `PointHit`, the containment check, the match by role, title and frame, each refusal, and the `accessibility` request with `resolved_from` set |
| `computer_use/point_click_windows.py` | The Windows half of that: `POINT_CLICK_ROLES`, the rung (a single click on a list or tree item selects it), and the result naming the control and the point |
| `computer_use/point_hit_windows.py` | The Windows hit test behind it: `ElementFromPointBuildCache`, the bounded climb up the control view with `STOP_ROLES`, the `PointHit` in the snapshot's terms, and the `CompareElements` check at the press |
| `computer_use/scroll_windows.py` | A Windows scroll through the nearest scroller on the addressed element's path: the per-axis pick, one `LargeIncrement` or `LargeDecrement` per whole page asked for, the result naming what scrolled, the pages sent, and its position before and after, and the Effect fact that position read gives |
| `computer_use/windows_foreground.py` | The Windows read the take report needs: the root of the foreground window (`GetForegroundWindow`, `GetAncestor` with `GA_ROOT`), `None` when unreadable and read fresh on each call; see [When the target comes to the front](#when-the-target-comes-to-the-front) |
| `computer_use/windows_desktop.py` | The Windows desktop-session facts: this process's session id (`ProcessIdToSessionId`, read fresh each call) and the Session 0 and unreadable-id refusal sentences the Windows driver uses, and whether this session's desktop is the one taking input (`input_desktop_reachable`, through `OpenInputDesktop`) with the locked-session and UIPI causes a refused `SendInput` names; its readers are listed under the session bullet in [The Windows driver](#the-windows-driver) |
| `computer_use/windows_ffi.py` | The Windows-native surface's import path and patch surface (a `_facade_mirror` facade over the three owners below), and the `SendInput` keyboard and mouse synthesis |
| `computer_use/windows_ffi_com.py` | ABI constants and structures, the flat-function table and the one vtable-slot table, the library loader and `vcall`, COM reference discipline, the per-thread apartment and UI Automation client (`CUIAutomation8` with its connection and transaction timeouts where the system's client supports it, `CUIAutomation` otherwise) |
| `computer_use/windows_ffi_uia.py` | VARIANT/BSTR marshalling, the fail-closed secure read, the control-pattern ladder and focus, the bounded cached walk, and `UiaTimedOut` for a read that got no answer |
| `computer_use/windows_ffi_window.py` | The DPI scope, window enumeration and geometry, `window_render_scale`, the `WM_NULL` responsiveness probe (`window_responds`), `quantize_point`, the hit test and `root_window_beneath` (the window below the agent cursor's own at a point) |
| `computer_use/apps_windows.py` | Window-list app enumeration keyed on the top-level HWND (a pid fronts many apps), the transient-popup filter, each ref's program-file anchor and the system-host test (only a host-named path is resolved, once, after the enumeration), `find_window_for` (the launch verb's non-raising lookup) and `find_parked_window_for` (its minimized or cloaked counterpart, for the already-running check only) + `hwnd_owns_point`, the confinement predicate, which passes over the live agent cursor's own window, and `blocking_window`, the dialog that holds a disabled window's input |
| `computer_use/app_identity.py` | The platform-free half of the allowed-apps identity check: the anchor kinds and reasons, the names an anchored ref is matched by, and the per-call verifier that memoizes the driver's answer and turns any failure into a refusal |
| `computer_use/windows_program_identity.py` | Whether a window's program file may satisfy `allowed_apps` on Windows: the reported path naming itself, the installed-program verdict, the elevated and 32-bit gateway facts, the system window host test, and the refusal texts |
| `computer_use/snapshot_windows.py` | Iterative bounded UIA walk of the one window it names (`_WalkReads`), UIA role vocabulary, window-local frames, truncation flags, the index lookup (`addressed`, and `addressed_chain` with the path to the window), and the checks a walk or lookup runs first (`_answering`: the gate, liveness, the probe, a timed-out read refused) |
| `computer_use/capture_windows.py` | `PW_RENDERFULLCONTENT` into a 32bpp DIB sized to what the window renders + GDI+ JPEG encode (`capture_window_frame`, in memory), with pixel validation because a blank capture reports success. No `BitBlt` fallback: it reads the screen. A layered window is never captured |
| `computer_use/capture_bound.py` | The capture deadline: `run_bounded` on its own pool (`capture_executor`, four `mc-capture` workers, left out of the exit join), the late-result dispose and its log line, and the capture's entry in the window gate |
| `computer_use/stuck_windows.py` | The one gate per window, platform-free: an entry held by every call into a window until its native call returns, the refusal of a new call into a window whose earlier call was given up or has run `STUCK_AFTER_SECS`, and `ERR_NOT_RESPONDING` |
| `computer_use/windows_rights_by_open.py` | Whether this account holds a right on a path whose security descriptor it may not read, asked by opening the path once per right with `NtOpenFile`; unknown when the backup or restore privilege is enabled. Also which privileges the token holds |
| `computer_use/launch_windows.py` | `computer_launch_app`'s Windows resolver: the `App Paths` catalog (read including the writable hive) verified against protected install roots + a basename match, the shell-target refusal, and the no-arguments spawn that asks for its window without activation; `installed_program_verdict`, the one owner of "is this a program file this account cannot change", shared with the allowed-apps identity check |
| `computer_use/launch_macos.py` | The macOS resolver: `.app` bundles under the conventional roots, handed to `/usr/bin/open -g -a` (pinned absolute, launched without coming forward) with no document and no arguments |
| `computer_use/launch_linux.py` | The Linux launch catalog: root-owned system desktop entries only, the launched app's environment (`spawn_env`), the detached spawn, the program file and Flatpak id a running pid is named by, whether a target runs in a Flatpak or Snap sandbox of its own (`runs_own_sandbox`), and the display check before a Flatpak launch on an X11 session (`_flatpak_display_refusal`) |
| `computer_use/desktop_env.py` | The environment a launched desktop app may inherit (`desktop_env`): display, session bus, locale, accessibility switches and the GTK renderer, by an allowlist that never holds `NO_AT_BRIDGE` and copies a switch that can also turn the bridge off only with the value that keeps it on (`BRIDGE_ON_VALUES`) |
| `computer_use/desktop_session.py` | The desktop session facts every driver shares: `SessionInfo` and its kinds, the five named capabilities a session claims (`capability_flags`), the Linux session's kind from the environment (`env_facts`), the macOS session through `session_macos`, the Windows session check over `windows_desktop`'s facts (`detect_windows`), and `detect`, which asks the driver in use for its Linux claim |
| `computer_use/linux_driver.py` | `LinuxBackend`: the X11 and AT-SPI driver, the only Linux driver. The import path and patch surface (a `_facade_mirror` facade over the five owners below) and the one class body, which binds the owners' members by name and keeps the session and AT-SPI client plumbing, the lane it picks by route, the X connection a raw-input verb must open (`_input_session`), `status`, `probe_permissions`, `snapshot`, `window_bounds` and `close` |
| `computer_use/linux_driver_texts.py` | Every result, refusal and note text of the Linux driver, and how a failure is worded without its message (`failure_text`, `_named`) |
| `computer_use/linux_driver_apps.py` | Listing, resolving and launching apps, the launched window matched on a root-owned program file (`exe_is_trusted`), the bounded wait for its tree, and the dispatch and launch deadlines |
| `computer_use/linux_driver_keys.py` | Typing and key presses, the verified X and AT-SPI focus they take first, and what one call moved of focus and the real pointer (`_Moves`) |
| `computer_use/linux_driver_pointer.py` | Element presses, posted and `global` clicks and drags, and the X coordinate range check |
| `computer_use/linux_driver_elements.py` | `set_value`, `scroll` and `perform_action` over AT-SPI |
| `computer_use/linux_screen_lock.py` | Whether a Linux desktop's screen is locked, for the owner's live stream: one bounded probe of every session bus through `dbus_client` (`NameHasOwner`, then `GetActive` on the freedesktop, GNOME, MATE, Cinnamon and Xfce screen savers), xscreensaver's property on the display and the login manager's `LockedHint` (on the private desktop its own bus and display only), locked if any says so, failing closed, and `LiveLockReads`, one answer a tick |
| `computer_use/linux_session.py` | Which Linux sessions the native driver works on: the Xwayland signals over `desktop_session`'s environment facts, the bounded /proc scan for this user's X server processes (`server_argvs`), the session's route, the route each X connection proved (`X11Session.route`), the capabilities each route claims, the typed refusal for each other session, and the setup session info with the identity a desktop check is kept for (`_check_identity`) |
| `computer_use/linux_wayland.py` | Routes `wa` and `wx`: native Wayland windows as AT-SPI frames, the one bounded window-id table for frames and `wx`'s X windows (`WindowIds`), the frame listing, `wx`'s listing of X windows and frames together (`list_observed`), and the window-relative snapshot with no capture |
| `computer_use/private_desktop_host.py` | What a Linux gateway with no desktop session needs before the private desktop starts (`availability`), the refusal codes and texts, the package table, the `/etc/os-release` install hint, and the lock on each start's folder (`lock_folder`) |
| `computer_use/private_desktop.py` | The private desktop's owner (`Owner`, `get_shared`): one thread that starts and stops it, the running predicate, the latch and stuck states, app starts with cell placement, and the SEL records; the offer, the dispatch start, the status answer and the check identity the Linux drivers ask of it |
| `computer_use/lifecycle_hooks.py` | Computer Use's startup, cleanup and pre-restart hooks (the display hold's release, `DISPLAY_HOLD_PRE_EXEC_NAME`, and the private desktop), registered once by each entrypoint; the gateway mark (`in_gateway`) the private desktop's owner starts under, and the in-memory hooks that reach it without importing it |
| `computer_use/private_desktop_setup.py` | The private desktop in Settings: the setup document's `private_desktop` block, the state it decides until the desktop runs, and the Start and Stop actions that write the keystone key |
| `computer_use/private_desktop_spawn.py` | What each program of the private desktop starts with (Xvfb's argv, the sealed cookie memfd and the apps' copy, the session bus config, the helper, launcher and app environments) and the `poll` readers, address checks and group census of a start |
| `computer_use/x11_wire.py` | The X11 protocol client: DISPLAY parsing, the cookie, the local socket and its peer guards, the handshake, the no-cookie setup check and the bounded requests the driver sends |
| `computer_use/x11_discovery.py` | The display and cookie of this user's desktop for a gateway whose environment names no display server (a service): the user manager's session, else this user's X server found in /proc, the cookie file in its fixed order, and the overlay `session_env` puts on the environment without writing `os.environ` |
| `computer_use/desktop_peer.py` | Whether a display or bus another process names may be used: the listener's `SO_PEERCRED` credentials, another uid used with no namespace read, and for this uid a user namespace below ours, or one that cannot be read or told from the process now at its pid number, refused (`socket_refusal`, which `x11_wire.connect_socket` and `dbus_client.connect` ask before a socket's first byte); the X display and Wayland socket checks discovery runs (`x_display_refusal`, `wayland_display_refusal`); the program name of the compositor at a Wayland socket, read inside the listener's pin (`wayland_compositor`) |
| `computer_use/unix_listener.py` | Which process listened on the unix socket a connection reached, and its user namespace (`namespace_relation`): pinned by the listener's `SO_PEERPIDFD` pidfd, or on an older kernel proven by the process at the pid number holding the listening socket, found through `NETLINK_SOCK_DIAG` (`listening_inode`), itself or through a child in our namespace; a caller's read of the listener inside that pin (`inside`) |
| `computer_use/x11_windows.py` | The X11 window list with the X-Resource owner proof, stacking, point ownership and the obscured check |
| `computer_use/x11_capture.py` | Window screenshots over GetImage, the omitted reasons, the pixel layout handed to the blank check, and the Pillow JPEG encode |
| `computer_use/x11_input.py` | XTEST pointer and keyboard input, posted pointer events, the keymap, held-modifier checks and verified focus |
| `computer_use/atspi_bus.py` | Finding the AT-SPI bus: the environment, the runtime path, this user's processes' environments and the X root window's `AT_SPI_BUS`, in order, the client opened on it (`open_client`) and the bus state setup reports (`bus_state`); and whether an app's own process was started with `NO_AT_BRIDGE` set (`bridge_switched_off`), through the same bounded environment reader |
| `computer_use/atspi_tree.py` | The AT-SPI client: finding the frame, the bounded walk, live node reads and the secure rule |
| `computer_use/atspi_actions.py` | Element actions over AT-SPI: the live re-check, action ladders, focus, text insertion, values and scrolling |
| `computer_use/snapshot_linux.py` | Shapes one AT-SPI walk and its window (an X window, or a route `wa` frame) into a `Snapshot` and the `WalkRefs` an action re-checks |
| `dbus_wire.py` | D-Bus message marshalling and unmarshalling. The encoder checks every signature, object path, name (grammar and 255 characters), integer range, string, required header field and size limit it writes; the decoder enforces the size, depth and alignment limits, header-field types and required fields, signatures, object paths and UTF-8, and returns interface, member, error and bus names unvalidated |
| `dbus_client.py` | The unix-socket D-Bus client: address discovery, SASL EXTERNAL, bounded calls, no auto-start, no re-send |
| `computer_use/focus_guard.py` | Whether the target came to the front during a call: the positive-identity rule, the launch settle watch, the note and the audit's cause and outcome words; no I/O |
| `computer_use/floors.py` | The always-on floors, platform-free, applied by `service.py` to every backend (the moved-window compare `check_window_unmoved` only where a backend binds points to its snapshot), the self-window rule the drivers apply per process, and the live stream's walk pair (`capture_between_walks`, `LiveWalks`) and hold reasons (`live_hold_reason`) |
| `computer_use/setup.py` | The setup state machine: `get_setup_status()` / `run_setup_action()` over the session and the non-destructive check; `reset` forgets the check record only |
| `computer_use/desktop_check.py` | The built-in driver's desktop check, platform-free over the backend seam: one permitted window's tree and one measure-only capture |
| `computer_use/check_record.py` | The desktop check's record, platform-free: a bounded map per platform identity and Kiro Crew version in `desktop-check.json`, written atomically, read bounded, removed by `forget`; the leaf it lives in (`LEAF`, `leaf_dir`) |
| `computer_use/driver_removal_migration.py` | The cleanup of an older release's downloaded driver files under `<data-home>/computer-use/` (`run`, `remove_downloaded_driver_files`, `Removal`): a closed list (`TREES`, `FILES`), links, junctions and entries of another kind refused, write bits restored without following a link, one WARNING line (the gateway's default level, so the line the guide promises shows), a held file left for the next start; never the keystone or `desktop-check.json`. Kicked after bind on every start by `dashboard/server_runtime/maintenance.py` (`_kick_driver_removal`). Removed in RFC phase Y |
| `computer_use/display_awake.py` | `DisplayAwakeHold`: per-session leases that keep the display on while Computer Use acts |
| `computer_use/macos_skylight.py` | The quarantined private SkyLight ABI behind `click_method: "sky_click"` (a click on a window behind others, without raising it or moving the pointer) and the key window the keyboard verbs borrow (`key_window`); the only module allowed to load a private framework, never reached from `auto`, and reported unavailable (`available()`) when a symbol is missing |
| `computer_use/macos_ffi.py` | The in-gateway macOS ctypes surface's import path and patch surface (a `_facade_mirror` facade over the four owners below), key/scroll/mouse event synthesis, the drag's posted point list (`drag_path`), the held-button read and the seconds since the last input of a type (`seconds_since_input`) |
| `computer_use/macos_ffi_bind.py` | ABI constants, structs, `_FN_SPECS` and the one bind pass, `_OPTIONAL_FN_SPECS` with `ax_get_window_function()` and `responsible_pid_function()` (the only home of the optional private-but-stable lookups, `_AXUIElementGetWindow` and `responsibility_get_pid_responsible_for_pid`) and `cg_session_dictionary_function()` (the public `CGSessionCopyCurrentDictionary`), the cached framework handles, type ids and private event source |
| `computer_use/macos_ffi_cf.py` | CF hygiene: CFString lifetime, type-checked number/bool/array reads, the CF dictionary |
| `computer_use/macos_ffi_ax.py` | The one send gate (the two root-element creators read `accessibility_trusted` and, without the grant, hand out `AX_NOT_GRANTED`, which every function here answers `kAXErrorAPIDisabled` with no call; `ax_setup_click`, the Run check's exception), accessibility reads, actions and settable writes, with the messaging timeout and the Create Rule, the settable read that tells a failed read from an answer (`ax_settable_opt`), the one AX timeout classifier (`ax_timed_out`), the action or write sent under its element's own timeout (`ax_perform_bounded`, `ax_set_true_bounded`), and the system-wide hit test (`ax_element_at`, under the process default timeout) the point guard asks |
| `computer_use/macos_ffi_window.py` | The CoreGraphics window list (layer, bounds and alpha per entry), one window's identity by id (`window_identity`), whether this process has a GUI session (`session_dictionary_present`) and whether its screen is locked (`session_screen_locked`), `executable_path`, the bounds of the display under a point, the process facts the responsible-app reading needs (`all_pids`, `process_parent_and_flags`, `responsible_pid`), in-process window capture, the captured image's pixel layout and blank check, and the JPEG size check |
| `computer_use/session_macos.py` | The macOS desktop-session facts (the console owner, the window server's session dictionary, the screen lock), their closed cause codes and sentences, the setup and dispatch readings of them, and the locked-screen sentence an empty window read gives |
| `computer_use/apps_macos.py` | Window-list app enumeration + pid resolution (never `pgrep`), an app-modal dialog listed first for its app (`_is_modal_panel`) and told apart by window id (`is_modal_dialog`), the one frontmost probe (`is_frontmost`, the app's `AXFrontmost`), and `bundle_of`, the `.app` a pid runs from, read fresh. Bundle `Info.plist` reads honour `security.is_sensitive_path`, so a bundle planted under a protected directory resolves to "identity unknown" rather than being opened. Re-exports the point guard below, and stays its import path |
| `computer_use/macos_keyboard_layout.py` | The current macOS keyboard layout as a `LayoutTable` (`current_table()`, read through Carbon's Text Input Sources and `UCKeyTranslate` under one lock, cached per input source id), and the key a character goes on: `parse_key()` for `press_key`, `shortcut_key()` for a menu item's character; `secure_entry()`, whether secure keyboard entry is on, for the drawing rule; fails closed with `ComputerUseError` |
| `computer_use/menu_bar_macos.py` | The one reader of a macOS app's `AXMenuBar`: which menu item a Cmd chord reaches (`find_menu_item`, `item_chord`, skipping the Apple menu and bounded in items, depth and time), whether a browser or an Electron app keeps the key route (`keeps_key_route`), which item a background native app's chord is the shortcut of (`background_item`), which ones are never sent there (`leaves`), and the refusal (`refusal`) `macos_driver.press_key` asks before a Cmd chord is sent |
| `computer_use/point_guard_macos.py` | The real-pointer confinement verdict for `global` (`point_verdict`): one window-list snapshot per gesture without the agent cursor's own window (`on_screen_windows`), read again with the button state once accessibility has answered, the walk with its look past the identified Dock and Notification Center backing windows and its award to the target window, never to the window-sharing indicator (`sharing_indicator_ids`, which `apps_macos.list_apps` also reads), the accessibility hit test that must agree, and the held-button and display-corner refusals; and, for `app_post`, whether another window of the app covers a point above the target (`window_above_target`) |
| `computer_use/chromium_page_macos.py` | Makes a page in a Chromium browser or an Electron app take a press: the switch to the complete accessibility mode before the first one, and whether a live element lists it |
| `computer_use/snapshot_macos.py` | Iterative AX walk, `AXManualAccessibility` and Chromium `AXEnhancedUserInterface` retries, secure detection |
| `computer_use/capture_macos.py` | In-process capture between two reads of its window + ImageIO encode (`capture_window_frame`, in memory) + `0o700` persistence + ring trim |
| `computer_use/live_capture_macos.py` | The macOS source of the owner's live stream: the lock read, one in-memory capture through `capture_window_frame` between two walks (`floors.capture_between_walks`, the walk before kept from the last frame by `floors.LiveWalks` when it still serves), and `MacOSLiveFrame`, the `live_frame` verb and `live_capture_needs_consent` flag `MacOSBackend` inherits |
| `computer_use/live_capture_windows.py` | The Windows source of the owner's live stream: the input-desktop read, the `windows_ffi.window_responds` check at 250 ms (`not_responding`), one in-memory `PrintWindow` capture through `capture_window_frame` between two reads of the window and between two walks (`floors.capture_between_walks`); frees the hub thread's UI Automation clients |
| `computer_use/live_capture_linux.py` | The Linux source of the owner's live stream: route `x` only (`wa` and `wx` answer `unsupported` before any read, and `streams_here` answers False there before a stream opens), the screen lock probe before any read of the window (`screen_locked`), the shared AT-SPI walk (`LinuxBackend._walk_window`, no index write) at a 1.5 s tick deadline, the yield to a model call holding the AT-SPI connection (`TICK_YIELDED`, 0.1 s wait), and one in-memory `GetImage` capture through `x11_capture.capture_window` between two walks (`floors.capture_between_walks`) |
| `computer_use/capture_identity.py` | The window re-check around a capture, platform-free: `WindowIdentity` (owner pid, layer, bounds), the compare and the one retry |
| `computer_use/blank_frame.py` | The one blank-frame check, platform-free: `PixelLayout`, `has_content` (whole pixels, colour bytes only, alpha-0 pixels skipped, samples across every row) and `BlankFrame` |
| `computer_use/screencast.py` | Live-view relay: `frame_scope`, the three suppressions, `build_frame_payload`, the loopback POST; `frame_scope` also marks a dispatch in flight for the live stream, and `app_label` bounds the app name both surfaces show |
| `computer_use/live_source.py` | The owner's live stream rules, platform-free: the closed reason set, `DrivingRegistry` (who drives which window), `LiveSource` (start, stop, pause, rate, flow, busy, stalled), the picture rungs and the walk fingerprint |
| `dashboard/computer_use_live_hub.py` | The live stream's thread (`computer-use-live`), its facts, the hop to the event loop, the host-owner sinks and the start and stop audit |
| `dashboard/handlers/computer_use_live.py` | The live stream's two owner-only routes, visibility and ack, and the hub's binding to the dashboard |
| `dashboard/handlers/computer_use_desktop_agent.py` | The desktop agent panel's eight owner-only routes, its `State`, the identity lookups it installs and the state frame it pushes |
| `dashboard/desktop_run_end.py` | When the desktop agent's run is over (its turn, its sub-agents, their reports), the watch that ends it where no turn does, and what the one Stop ends |
| `subagent_manager/spawn_tree.py` | One chat's whole spawn tree: what of it still has work, and a stop of all of it |
| `dashboard/handlers/computer_use_settings_window.py` | The desktop agent's ninth route, System Settings' window frame for the permission guide, behind the same gate and the keystone |
| `dashboard/desktop_agent_sessions.py` | The desktop agent chat's session tools: which chat they answer (`desktop_chat_of`, `with_desktop_tools`), the roster from the owner's sidebar less the rows they never read, the overview and what an open names |
| `dashboard/desktop_agent_sessions_find.py` | `sessions_find`: the field match over title, summary, folder and tags, and the dashboard's content search, ranked and given a reason |
| `spoken_match.py` | Whether a duplex voice provider's words are the sentence core asked for |
| `computer_use/desktop_agent/voice_choice.py` | The duplex voice provider the owner picked |
| `dashboard/duplex_voice.py` | One duplex voice session: the frames and the two rules |
| `dashboard/handlers/desktop_agent_voice.py` | The duplex voice socket and the choice routes |
| `dashboard/handlers/desktop_agent_sessions_routes.py` | The three strict internal routes of the session tools, the `desktop_agent_open` frame and the desktop agent's tenth owner route, `.../opened`, the panel's answer |
| `mcp_tools/catalog/desktop_sessions.py`, `mcp_tools/desktop_sessions.py` | The session tools' declarations, loaded only for a chat that has the tools (`mcp_tools.GIVEN_DOMAINS`), and their handlers |
| `mcp_tools/catalog/desktop_screen.py`, `mcp_tools/desktop_screen.py` | The drawing tools' declarations and handlers, given to a desktop agent chat on a Mac |
| `dashboard/handlers/desktop_agent_screen_routes.py` | The two strict internal routes of the drawing tools |
| `computer_use/desktop_agent/drawing.py` | What the desktop agent has drawn: placing the items, the watch, and every end |
| `computer_use/drawing_items.py` | The closed kinds, colours and sizes of an item, its strokes and text, and the ghost. Pure |
| `computer_use/drawing_screen_macos.py` | One read of the screen, which programs are the desktop's own, and the rule of what may be drawn |
| `computer_use/annotation.py`, `computer_use/annotation_proc.py` | The drawing child's supervisor, and the AppKit child: a click-through window per display |
| `computer_use/settings_window_macos.py` | System Settings' largest on-screen layer-0 window, from one window-list pass that reads owner pid, layer and bounds only |
| `computer_use/cursor_motion.py` | Cursor Motion PATH MODEL — pure geometry (Bezier + arc + progress spring), plus `drag_points` for a multi-point drag. No ctypes, no AppKit, no config |
| `computer_use/overlay.py` | Gateway-side overlay SUPERVISOR: the `cursor_motion` opt-in (macOS and Windows), the platform's child (`OVERLAY_WIN_MODULE` on Windows) and its lifecycle, motion commands naming the target window, and the live child's own window number or handle (`overlay_window`). Never raises, never blocks the loop |
| `computer_use/overlay_proc.py` | The AppKit overlay CHILD (`python -m …overlay_proc`). Its OWN ctypes surface, out of process on purpose; `NSWindowSharingNone` keeps it out of screenshots; draws at the normal level directly above the target window and hides while that window is not on screen. Also the children's shared half: `GlideWindow` (glide, pulse, re-pin) and `serve` (stdin, ready line, exit) |
| `computer_use/overlay_win_proc.py` | The Win32 overlay CHILD (`python -m …overlay_win_proc`). Its OWN ctypes surface (`_SPECS`); a layered, click-through, no-activate, never-topmost tool window placed with `SWP_NOACTIVATE` directly above the target, hidden while the target is gone, hidden, minimized, cloaked or topmost; `WDA_EXCLUDEFROMCAPTURE` or no window |
| `computer_use/permissions.py` | Advisory TCC probe + `responsible_app()`, the app macOS holds responsible for the grants |
| `computer_use/responsible.py` | The responsible app's wire vocabulary: the closed kind set, the name cleaning and cap, the tolerant parse the config route applies to the probe child's answer. No native import |
| `computer_use/permission_probe.py` | The Settings panel's permission-probe CHILD (`python -m …permission_probe`): the driver's `probe_permissions()` as one JSON line, without the CLI's start-up |
| `computer_use/ax_trust_probe.py` | The send gate's fresh Accessibility read: the CHILD (`python -P -m …ax_trust_probe`, one token from `AXIsProcessTrusted()`) and the gateway side that spawns it when this process reads no grant (`fresh_reading`: a `granted` kept for the process life, any other answer for 2 s, one child at a time, 3 s timeout, a child that cannot answer counts as the grant held) |
| `computer_use/macos_driver.py` | `MacOSBackend` glue, and the order in which `click` and `drag` ask a coordinate gesture's refusals: `point_refusals_macos`, and `pointer_toolkit_macos` for a toolkit that cannot take a point posted in the background. The import path of the reply texts in `macos_driver_texts`, a plain re-export that `test_computer_use_macos_driver_facade.py` keeps safe |
| `computer_use/macos_driver_texts.py` | The macOS driver's reply texts: what a press, a sent accessibility action and a coordinate click say, the caveat on a Cmd shortcut sent to a background app, and the refusals for a failed focus and a failed accessibility action |
| `computer_use/point_refusals_macos.py` | The refusals a macOS coordinate gesture gets with nothing sent: an `app_post` or `sky_click` point outside the target window (`outside_target_window`), a point on an app-modal dialog (`modal_dialog`, also the driver's `window_bounds_refusal`), a window rect that changed across the driver's reads (`window_moved`), an `app_post` point another window of the app covers (`under_own_window`), and the wording of a `global` gesture the real-pointer guard refused, built from its verdict (`point_not_owned`) |
| `computer_use/pointer_toolkit_macos.py` | Which toolkit that cannot take a background point click (Tk, LibreOffice's VCL, Quartz GDK) a pid has mapped (`pointer_toolkit`), read from `proc_pidinfo(PROC_PIDREGIONPATHINFO)` through `platform_compat`'s shared `libproc` handle, bounded and never raising, and the refusal the driver returns for one (`refusal`) |
| `computer_use/served_call.py` | What a driver may ask of the call it serves: whether it may still act (`check`), to wait for a lock (`turn`), and to record a borrowed window; `tools._run` opens it, the macOS keyboard verbs and `sky_click` read it |
| `computer_use/type_text_macos.py` | Typing into a macOS app: the borrowed key window for one that is not in front, the wait until the text has arrived, the note when nothing changed, and the same window for a named key; the focus write both keyboard verbs make first |
| `computer_use/set_value_macos.py` | The macOS `set_value` write and its readback through the written element: the surface walk, the value before and after, the budget; its surface walk (`surface_of`) is the one the row selection asks too |
| `computer_use/ax_select_macos.py` | The macOS row selection: which element click it routes (`routes`), the live settable, surface and enabled reads before it, the `AXSelected` write under the row's own timeout, its readback and the container's selection list, and its three refusals |
| `computer_use/disabled_target.py` | The refusal when an action would operate a control that reports disabled right now, platform-free, so every driver that makes the live check refuses in the same words |
| `computer_use/disabled_windows.py` | A disabled Windows control: the live `IsEnabled` read before a state-changing pattern call, refused in that shared text, and the one reading of the provider's "disabled" answer (`UIA_E_ELEMENTNOTENABLED`, 0x80040200) after any call, in a text that says the call was sent |
| `computer_use/cli.py` | `kirocrew computer doctor [--json] \| apps \| call` |
| `mcp_computer.py` | The thin stdio shim (`kirocrew mcp-computer`) |
| `testing/fake_computer_use.py` | `FakeComputerUseBackend`, shipped in the wheel |
| `dashboard/handlers/computer_use.py` | `/api/computer-use/{config,invoke,frame}` |
| `dashboard/handlers/computer_use_setup.py` | `/api/computer-use/setup` (GET, POST): gate, deadline (`verify` on the dispatch pool), document shaping |
| `website/src/pages/settings/ComputerUsePanel.tsx` | Settings → Computer Use |
| `website/src/pages/desktop-agent/DesktopAgentRoute.tsx` | `/desktop-agent`: mounts the panel once the feature preview is on or a run is going |
| `website/src/pages/desktop-agent/DesktopAgentAskAppOpen.tsx` | Open in the Ask Kiro Crew section's heading, and its failure line |
| `website/electron/native/ask-app/` | the Ask app: `main.m`, its decisions in plain C (`handoff.h`), its `Info.plist` and the symbols it may import (`allowed-symbols.txt`) |
| `website/electron/scripts/ask-app-stage.js` | the `beforePack` hook that stages the Ask app for every macOS pack with the id, name, icon and version the build uses |
| `website/electron/runtime/desktop-agent/ask-app.js` | the Ask app's path in this app's bundle and its opener for `desktop-agent:open-ask-app` |
| `website/electron/runtime/desktop-agent/open-in-app.js` | `desktop-agent:open-in-app`: the target checked again and opened through the app windows' "Open session" paths |
| `website/src/pages/desktop-agent/useDesktopAgentOpen.ts` | The panel's listener for the `desktop_agent_open` frame: the bridge call and the answer to the gateway; it draws nothing |
| `packaging/desktop-ask-app.sh` | builds the Ask app for a channel and refuses an import outside the allowlist |
| `website/electron/scripts/mac-sign.js` | the local signing lane's hook that signs the nested app with its own entitlements, then verifies it on its own (`verifyNestedApps`) |
| `packaging/signing/verify-nested-apps.sh` | the release lane's own check of each nested app, which `sign.sh` fails the job on |
| `website/src/pages/settings/ComputerUseSetupStatus.tsx` | the Setup card on that page, with the private desktop's row and Stop |
| `website/src/pages/settings/ComputerUseSetupDialog.tsx` | the first-use setup dialog, with the private desktop's view (Start, or why it cannot run) |
| `website/src/pages/settings/computerUseSetup.ts` | state → view, step walk, bounded poll, the System Settings opener |
| `website/src/pages/desktop-agent/PermissionsCard.tsx` | The Permissions card, in the desktop agent's setup card and in the panel: each row's label with its info tip, and Allowed kept beside Restart |
| `website/src/pages/desktop-agent/permissionGrants.ts` | The card's rows, its reading of `computer-use:grant-state`, each row's view and the poll after an Allow |
| `website/src/pages/desktop-agent/PermissionGuidePage.tsx` | The permission guide's page (`/desktop-agent/guide?grant=`): the grant's heading with its arrow up, the tile (a grip on a raised card) and its caption on where the tile goes, close |
| `website/src/pages/desktop-agent/permissionGuideHandoff.ts` | The guide window's hard exit: its staged "Ask the agent" prompts go to the main window through the desktop app |
| `website/electron/computer-use-grant.js` | `computer-use:ask-grant` and `computer-use:grant-state`: the app's own grant asks and readings |
| `website/electron/runtime/permission-guide/` | The permission guide's window, its run (frame and grant polls, when it closes), its placement, its six channels and its hand-off to the main window, which that window takes up once before its page is asked to be left and which closes the guide only on that window's answer |
| `website/src/pages/chat/ComputerUseSetupLink.tsx` | the chat's Set up Computer Use button under a refused call |
| `website/src/pages/chat/ComputerUseLiveCard.tsx` | The live view in the chat: one card per turn, its faces, the watch rule and the sheet hand-off |
| `website/src/pages/chat/ComputerUseLiveParts.tsx` | The card's picture, app pill, caption line and full-screen sheet |
| `website/src/pages/chat/computerUseLiveCaption.ts` | `cardCaption`: the one choice of picture and every caption that names it |
| `website/src/pages/chat/liveCardShell.tsx` | The row, frame, spring and live badge the browser card and this card share |
| `website/src/hooks/useComputerUseLive.ts` | The card's live stream: visibility posts and heartbeats, the socket store and the frame that waits for a joining card, painting and acks |
| `website/src/hooks/useComputerUseFrame.ts` | The relayed-frame store, newest per session, and `useTurnRelayedPicture`, which binds it to one turn |
| `src/kiro_crew/builtin_skills/computer-use/SKILL.md` | The agent-facing workflow. **Bundled**, not in the top-level `skills/` dir: `kirocrew-computer`'s MCP instructions (`mcp_instructions.COMPUTER`) and the agent prompt's closed-gate pointer (`context_assembly/sections.py::computer_use_block`) tell the model to read it by name, so per AGENTS.md it is load-bearing and must reach every pip/DMG install. The core stays under `test_builtin_skill_cores.py`'s size bound: the refusal table, the Effect-line table, the Windows, open-source driver and Linux notes and the drawing and canvas detail sit verbatim under its `references/` (`refusals.md`, `effect-line.md`, `drivers.md`, `linux.md`, `canvas.md`), each named from the section it left, and a test that pins their wording reads them back with `skill_script_helpers.skill_text` |

Cross-references: [governance.md](governance.md) for why computer use is
deliberately NOT governed; [security.md](security.md) for the keystone leaf and the
denylist's place in the security model; [config.md](config.md) for the
`computer_use` config section; [cli.md](cli.md) for the commands.
