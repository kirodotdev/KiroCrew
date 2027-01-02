/**
 * The App Kit seam level this dashboard provides. Mirrors
 * `src/kiro_crew/apps/app_sdk_level.py`; `test/test_app_sdk_level_mirror.py` pins
 * the two equal. An app bundle reads it (namespace import, feature-detected) to
 * tell an older host from one that has the seams it was built against. Level 9
 * adds `permissions.bots`: an app's backend reaches the Bots the owner ticks for it
 * with its app token. Level 10 opens a batch: the fence on an installed app's
 * `credentialMasks`, `permissions.chatLaunch`, and `permissions.browserSites` with the
 * page's `useBrowserMedia` (play, pause, seek and volume on the app's own agent's tab).
 * Level 11 adds `BrowserView`, `useBrowserView` and `useBrowserCoords`: the live view of
 * the app's own chat slot, with take over and hand back, behind App browser access; and
 * `appWebOriginStatus`. Level 12 adds `permissions.kiroOperations`: the gateway calls
 * the Kiro operations the owner approved for the app, with the person's Kiro sign-in;
 * and `SessionChanges` and `DiffView`. Level 13 adds `useBrowserSites`: the app's
 * browsing list (declared sites and the ones the owner added), and the owner's edits
 * through `/api/apps/<name>/browser-sites`, where adding a site asks the owner first.
 * Level 14 adds backend SDK names, one batch: `canonical_file_path`, the gateway's file
 * path gate (the UNC and link screens and the sensitive-path list, answered as the
 * canonical path or None); and `vet_public_url`, `UrlRejectedError` and
 * `address_is_not_public`, the gateway's outbound public-address check for a URL, or a
 * resolved address, an app's backend fetches.
 * Level 14 also adds `sniff_raster_mime` and `RASTER_SNIFF_BYTES`: the gateway's
 * raster sniffer, by reference.
 * Level 14 also adds the pinned path walk and copy (`pin_parent`,
 * `copy_file_pinned`); the dashboard gains nothing at that level.
 *
 * Level 15 adds `permissions.browserRecipes` and `useBrowserMedia().runRecipe`: fixed
 * clicks on selectors the gateway runs on the app's own agent's tab, no model asked;
 * and `isStatusRow`, the chat's verdict on a row the gateway wrote.
 * Level 16 adds `useKeepAlive`: a routed page stays mounted, hidden, while the app
 * says it is busy, and the dashboard names it on every page with Open and Stop.
 *
 * Level 17 adds a batch of backend SDK names (the credential scan and placeholder, the
 * exfiltration-URL check, the credential directory names, the minimal environment,
 * the git hook overrides, the output cap on `run_sandboxed_async` and the fail-closed
 * audit row); the dashboard gains nothing at that level.
 *
 * Level 18 adds a batch of backend SDK names (the trusted tool lookups, the host
 * agent-template values, the bind-address predicate and hidden paths on a sandboxed
 * spawn); the dashboard gains nothing at that level.
 * Level 19 adds `FileTree`: the dashboard's project file tree, behind the app's
 * declared `/api/project/tree`.
 *
 * Level 20 adds the backend's verified download (`ctx.verified_download` and the
 * backend SDK's `verified_download`); the dashboard gains nothing at that level.
 *
 * Level 21 adds a batch of backend SDK names, each by reference (the Windows
 * sharing-violation retries, the owner-only lockdown, the local-path pass, the
 * reserved device names, the empty worktree config scope, the no-reparse open and
 * no-replace rename, and the fenced-code scan), and a hide-only option on a sandboxed
 * spawn that hides the data home's secrets and keeps the policy files readable. It
 * also adds `ctx.appearance_packs` for an app's backend, the gateway's appearance-pack
 * library over the app's own data; the dashboard gains nothing from either. Level 21
 * also changes the chat slot SDK: `open` takes a project and model, `archive` keeps a
 * slot whose cancelled turn is still running, and `send` checks `sendId` as the
 * dashboard does. A spawned backend's backend SDK names also resolve the platform
 * context themselves. And an installed or adopted app's first page may declare
 * `ui.pages[].opensPathParam`, so the file viewer's "Open in <app>" can open that page
 * with the file's path.
 *
 * Level 22 adds a batch of backend SDK names, each by reference (the owner-only and
 * lock-file helpers, the Node search, the Python child argv, the suspend-aware clock,
 * the git pack reaper, the checkout filter refusal, the sandbox tier reads, the publish
 * verdict, the GitLab host list, the pre-publish credential verdict, the JSON sanitizer
 * and the job and spawn errors) and `ctx.skills_dir`, `ctx.is_restricted_session` and
 * `ctx.refresh_agents`; the dashboard gains nothing at that level.
 *
 * Level 23 adds a `permissions.api` entry whose inner `*` part stands for one path
 * segment, matched the same way by the scoped client.
 *
 * Level 24 extends the backend's chat slot SDK for an app's own worker slots (an
 * agent and workspace on `open`, the own-slot list and status, a former built-in's
 * legacy slot keys, the model switch between turns, the trust revoke, the close hooks
 * and the AutoNudge stop reasons); the dashboard gains nothing at that level.
 *
 * Level 25 adds `permissions.mcpInventory` with the backend's `ctx.mcp_inventory` (the
 * person's MCP server and tool names, and a probe of a server they turned on), shown at
 * the trust prompt.
 *
 * Level 26 adds backend reads and a one-shot made for a person (the one-shot charged
 * to the person whose request it answers, the sealed owner-enable read, the data home,
 * the dashboard's model list and agent roster, the plugin admission answer for the
 * app's own entry points, the UI language and the model picker's id shape); the
 * dashboard gains nothing at that level.
 *
 * Level 27 adds backend file, process and cron helpers (the atomic write through a
 * pinned parent, the identity-keyed liveness of a process a record names, and the
 * cron SDK's fresh list of an app's own jobs with the unreadable-store probe); the
 * dashboard gains nothing at that level.
 *
 * Level 28 adds the backend SDK's stdio MCP server for an app's own tools and the
 * `neutralizeAmbient` key of an agent's MCP policy; the dashboard gains nothing at that
 * level.
 *
 * Level 29 adds the backend's long-lived sandboxed child (`ctx.start_sandboxed_child`
 * and `start_sandboxed_child`, granted by `permissions.sandboxedChildren`): bounded,
 * redacted output and a stop that ends only that child's tree. The dashboard shows the
 * grant at the trust prompt; a page gains nothing at that level.
 *
 * Level 30 adds the crew log of an app's own chat slots to the backend's chat slot
 * SDK (an entry appended under the app's own type namespace, and read back alone);
 * the dashboard gains nothing at that level.
 *
 * Level 31 adds the backend's `ctx.is_local_internal_caller`, the gateway's own
 * verdict that a route's request came from a local Kiro Crew process, and JSON on the
 * pod CLI's read verbs; the dashboard gains nothing at that level.
 *
 * Level 32 adds the backend's `ctx.github_cli`, granted by `permissions.githubCli`: the
 * gateway runs the app's declared `gh` commands with the person's login and hands back
 * redacted output. The dashboard lists the commands at the trust prompt and holds an
 * added one on the app's page; a page gains nothing at that level.
 *
 * Level 33 adds the backend's AWS CLI through the gateway's chokepoint (`ctx.aws_cli`,
 * granted by `permissions.awsCli`), with paid calls only under the person's recorded
 * consent. The dashboard shows the grant at the trust prompt; a page gains nothing at
 * that level.
 *
 * Level 34 adds the live-target routes under `/api/gateway/live-target`: the cutover,
 * which a page calls with the owner's session through an exact `permissions.api` entry,
 * and the pointer state and removal lease, which answer an app token holding the
 * route's exact entry. The dashboard client gains no name at that level.
 *
 * Level 35 adds the backend's `ctx.workflows`, granted by `permissions.workflows`: the
 * app runs the Dynamic Workflows it ships as itself, and reads and cancels only its own
 * runs. The dashboard lists the workflows at the trust prompt and holds an added one on
 * the app's page; a page gains nothing at that level.
 *
 * Level 36 adds `permissions.members` with the backend's `ctx.members` (Bots of the app's
 * own, created, run and retired, never anyone else's), shown at the trust prompt and held
 * on the app's page when an update adds it; a page gains nothing at that level.
 *
 * Level 37 adds the backend's pause and revival of its own AutoNudge loops and the read
 * of its worker's auto-approve grant. The dashboard gains nothing at that level.
 * Level 38 adds the backend's bounded turn pool (`ctx.turns.pool()`): one session per
 * task, in a work dir inside the app's data, at its own model and effort, with a
 * redacted tool feed. The dashboard gains nothing at that level.
 *
 * Level 39 adds the backend's `ctx.aws_profiles` (the deploy profile registry, read and
 * edited under its own lock) and `ctx.artifact_library` (the person's artifact library,
 * read-only), granted by `permissions.hostData`. The dashboard lists the entries at the
 * trust prompt and holds an added one on the app's page; a page gains nothing at that
 * level.
 *
 * Level 40 adds the backend's `ctx.chat_launch.prepare`, which readies the chat a
 * page's `createChat` then opens: its declared folder, and the check of a pooled turn
 * the gateway recorded as the app's own. `createChat` gains `resume`, that checked
 * record's id, which the create alone applies to the new chat it makes.
 *
 * Level 41 adds the backend's `ctx.host_exports`: redacted copies of the person's data
 * (the snapshot, the chat sessions, kiro-cli's conversations) the gateway makes into the
 * app's own folder, granted by three more `permissions.hostData` entries the trust prompt
 * lists; a page gains nothing at that level.
 *
 * Level 42 adds `ChatPanel`'s `hide` prop, which names the parts of the
 * panel's chat an app can remove (the follow-up option chips).
 *
 * Level 43 adds the backend pool's tool allowlist and step and credit caps; a page gains
 * nothing at that level.
 *
 * Level 44 adds the backend pool's unattended tasks, granted by `permissions.unattended`,
 * which the trust prompt shows and the app's page holds when an update adds it; a page
 * gains nothing at that level.
 *
 * Level 45 adds `ChatPanel`'s `onStatus` prop, which tells the app whether the panel's
 * chat is opening, shown (with the `meta.mid` of each row it drew), failed or gone.
 *
 * Level 46 adds two backend SDK reads (a no-follow read of a file's first bytes that
 * refuses a hardlinked file, and the host's refuse-only provenance check of an
 * executable); the dashboard gains nothing at that level.
 *
 * Level 47 adds the same `onStatus` to `ChatEmbed`.
 *
 * Level 48 adds the backend SDK's `stricter_sandbox_mode`, the stricter of two sandbox
 * tiers; the dashboard gains nothing at that level.
 *
 * Level 49 adds the checkout pin and build state to `pod status --json` and the service
 * unit and home to each `pod ls --json` row; the dashboard gains nothing at that level.
 *
 * Level 50 adds the backend's `ctx.slack`, granted by `permissions.slack`, which the trust
 * prompt shows and the app's page holds when an update adds it: the app's own messages in
 * a Slack channel the owner configured, and replies under a thread it started; a page
 * gains nothing at that level.
 *
 * Level 51 adds `harden_bucket` on the backend's `ctx.aws_cli`: the host locks down a
 * bucket the app just created, with steps and settings of its own; the dashboard gains
 * nothing at that level.
 *
 * Level 52 adds two backend SDK reads for an app that runs its own provider CLI (where
 * the host looks for one, and the session-bus pin its environment takes) and four state
 * fields on the backend's chat slot status; the dashboard gains nothing at that level.
 *
 * Level 53 adds a former built-in's legacy entries to the backend's chat slot crew log
 * read (the core entry types its pin row names, written by the gateway before the seam);
 * the dashboard gains nothing at that level.
 *
 * Level 54 adds the backend's `ctx.sealed_record`, one record per app that every sandbox
 * seals read-only and only the host writes, and the backend SDK's read of it; the
 * dashboard gains nothing at that level.
 *
 * Level 55 adds five backend SDK reads for an app that pulls and rebuilds a checkout
 * (the dependency sync's venv checks, the path of the sync module it runs in its own
 * sandboxed spawn, and whether the host runs an edition dashboard); the dashboard gains
 * nothing at that level.
 *
 * Level 56 adds `--expect-checkout` on `pod down`, a stop that refuses unless the pod is
 * pinned to the named checkout; the dashboard gains nothing at that level.
 *
 * Level 57 adds the backend's `ctx.checkout_start_reservation`, an in-process start held
 * against removal leases; the dashboard gains nothing at that level.
 * Level 58 adds the backend's `ctx.slack.link_thread`, which links a thread the app posted
 * to a chat slot it owns so a reply there reaches that chat; a page gains nothing at that
 * level.
 * Level 59 adds the manifest's `ownerCeilings`: the owner edits an app's declared ceiling
 * file on the app's page in core (`/apps/detail/<name>#owner-ceilings`), and the app's own
 * page only shows it and links there; a page gains no SDK export at that level.
 * Level 60 adds the backend SDK's `is_sensitive_write_path` and `aws_executable`; the
 * dashboard gains nothing at that level.
 * Level 61 adds the backend SDK's names for the classes the backend's AWS CLI and
 * artifact library seams raise; the dashboard gains nothing at that level.
 * Level 62 adds the backend SDK's `copy_file_nofollow`; the dashboard gains nothing at
 * that level.
 * Level 63 adds `agent` on the backend's `ctx.members.create`, a Bot made on one of the
 * app's own agents; a page gains nothing at that level.
 * Level 64 adds the backend's `require=` on `ctx.spawn.run` and `ctx.spawn.can_require`,
 * which start a run only on a harness that enforces the guarantees it names; a page
 * gains nothing at that level.
 * Level 65 adds `thinking` to the slot-detail read, the running turn's reasoning so far,
 * which `ChatMessageList` draws as its `liveThinking` and `ChatEmbed` passes on
 * unless its `hide` names `thinking`.
 * Level 66 adds the backend's `ctx.seams.register`, which fills a seam core declares from
 * the app's own context; a page gains nothing at that level.
 * Level 67 adds the `permissions.hostData` entry `export.sessions.attachments` and
 * `attachments=True` on the backend's `ctx.host_exports.sessions`, which adds the chat's
 * pictures to the sessions copy: a raster image's bytes as they are, a picture that is
 * text redacted, and anything else left out; a page gains nothing at that level.
 * Level 68 adds the backend SDK's `blocking_pool`, a thread pool of the app's own whose
 * `submit` never waits on a thread start; a page gains nothing at that level.
 * Level 69 adds the backend SDK's `INSTALL_SANDBOX_MODE`, a spawn mode the gateway
 * resolves to the install's own sandbox tier; a page gains nothing at that level.
 * Level 70 adds `git=` to the backend SDK's `git_hook_disable_args`, the absolute path of
 * the git the hook listing runs; a page gains nothing at that level.
 * Level 71 adds the backend SDK's `hide_data_home` on its spawn names, which hides the
 * whole data home from a sandboxed child but the governance ceilings and a working
 * directory inside the app's own data directory; a page gains nothing at that level.
 * Level 72 adds the backend SDK's `frontend_build_argv` and `running_package_dir`, and
 * `refresh=` on its `node_bin_dirs`, for a backend that drives the install it runs under;
 * a page gains nothing at that level.
 * Level 73 adds `backend_present` to `pod status --json`, the orphaned pod homes to
 * `pod ls --json --orphans` and `--checkout` on `pod up`, which pins the checkout's real
 * path under the pod's lock; a page gains nothing at that level.
 * Level 74 adds `ctx.lifecycle.request_host_exec_grant`, one person-only card per app on
 * which only the owner's own yes writes an older install's missing host-exec grant; a
 * page gains nothing at that level.
 * Level 75 adds the backend SDK's `spawn_limited`, which starts a plan only
 * `sandboxed_argv_async` issued under a resource-limit profile, and `tree=` on its
 * `kill_and_reap`, which also ends a descendant that left the child's process group; a
 * page gains nothing at that level.
 * Level 76 adds `--json` and `--expect-missing` on `pod down`, and `provisioned` and
 * `--usage` on `pod ls --json`; a page gains nothing at that level.
 * Level 77 adds the backend SDK's `run_git_isolated`, git in a repository the app does
 * not trust at the strict tier only, refused where it cannot run strictly sandboxed; a
 * page gains nothing at that level.
 * Level 78 adds `service` to the live-target pointer read, the gateway's service
 * manager, whether a restart is automatic, its start identity, why a restart is manual
 * and the command to run instead; a page gains no SDK export at that level.
 * Level 79 adds `permissions.pods` and the gateway's `ctx.pods`, reads of a pinned pod's
 * API and the owner's sign-in token for it; a page gains nothing at that level.
 * Level 80 adds `useGuideTarget`: the page marks a control its manifest declares in
 * `contributes.guideTargets`, so an `app.show` guide can point at it.
 * Level 81 adds the backend SDK's `nested_repo_driver_reason`, which names a driver a
 * nested repository's config declares, with every probe git sandboxed at the caller's
 * tier; a page gains nothing at that level.
 * Level 82 adds `reap_group=True` on the backend SDK's `run_sandboxed_async`, which kills
 * the child's process group once the child exits; a page gains nothing at that level.
 * Level 83 sets `KIROCREW_APP_NAME` and `KIROCREW_APP_DATA_DIR`, the app's name and its
 * own data folder, on every stdio MCP server an app's manifest declares; a page gains
 * nothing at that level.
 * Level 84 adds the `chat.turn.completed` WebSocket frame, `{slot, turn, result}`, once for
 * each turn that started in a chat the app sees, after the turn's reply is in the chat.
 * Level 85 makes `deriveFollowUpOptions(...).followUpNotes` offer exactly the note chip
 * the gateway takes, so a pick from it is not refused as stale; it no longer throws on a
 * row whose `content` is not a string or whose `variants` is not an array.
 * Level 86 adds `useClaimChatLinks`: the routed page on screen takes a hover card's
 * `/chat?sid=<key>` link as a session key and shows that chat itself.
 * Level 87 adds the backend SDK's `spawn_python`, the backend's own interpreter on a file
 * whose SHA-256 it pinned, at the calling process's own confinement; a page gains nothing
 * at that level.
 * Level 89 adds the backend SDK's `write_tier_home_paths` and `harness_permission_leaves`,
 * the gateway's write-only tier and the harness permission files a mask of it leaves out;
 * a page gains nothing at that level.
 * Level 91 adds `permissions.crewApi` and the backend's `ctx.crew_api_token()`: the App's
 * installed Crew API grant, made when the owner turns it on; a page gains nothing at that
 * level.
 * Level 92 adds the backend SDK's `check_mcp_tool_arguments`, the gateway's own check of
 * an MCP tool call's arguments, and `record_tool_invocation` on the audit writer, the tool
 * row for a call to the app's own MCP server; a page gains nothing at that level.
 * Level 93 adds `keep_session_services=True` on the backend SDK's `sandboxed_argv` and
 * `sandboxed_argv_async`, for a call that starts, stops or reads pods as user units; a
 * page gains nothing at that level.
 * Level 94 adds `hide_kiro_home=True` beside `hide_data_home` on the backend SDK's spawn
 * names, which hides kiro-cli's own folders from the child as well; a page gains nothing
 * at that level.
 * Level 95 adds `useDraftReport`: the page reports drafts it keeps for other sessions,
 * with no idle lapse, so an app send with `hold_for_draft` waits; and `ChatEmbed`
 * reports its own composer's draft the way the chat page does.
 * Level 96 adds `redact_log_line` to the backend SDK, the gateway's own pass for an
 * app's log line; a page gains nothing at that level.
 * Level 97 adds `permissions.pullRequests` and the gateway's `ctx.source`, reads of a pull
 * request and its checks through the gateway's own provider cache; a page gains nothing at
 * that level.
 * Level 98 adds the backend SDK's `git_hook_disable_args_unsandboxed` and
 * `nested_repo_driver_reason_unsandboxed`, the hook overrides and the nested-repository
 * check for a git the backend runs outside the sandbox; a page gains nothing at that level.
 * Level 99 adds `useComposerSpots`: a startup component's own box just right of the
 * docked composer's send button, with that composer's session, whether its draft is
 * empty and whether it offers a send. At most two apps get a box, first come, first
 * served; it grants nothing, and a startup component that calls it cannot send through
 * the SDK (`useHostSessions()` `send`, `decide` and `create`, `createChat`, an `openChat`
 * that would send), and
 * its scoped client writes only to its own `/api/apps/<name>/` routes.
 *
 * Every level from 91 up is one file, `levels/<N>.txt` beside this module, and the level
 * is the highest N there. The gateway reads the same file from
 * `src/kiro_crew/apps/sdk_levels/`; `test/test_app_sdk_level_mirror.py` requires the two
 * folders to hold the same files byte for byte, so neither side holds a copy of the
 * number and every level changes this tree, which is what tells a built bundle it is
 * stale.
 */
const LEVEL_FLOOR = 91
const LEVEL_FILE = /\/([1-9][0-9]*)\.txt$/

/** The highest level a path in *paths* names, never below the floor, in any order. */
export function levelFromPaths(paths: readonly string[]): number {
  const numbers = paths.map((p) => LEVEL_FILE.exec(p)?.[1]).filter((n): n is string => n !== undefined)
  return Math.max(LEVEL_FLOOR, ...numbers.map(Number))
}

// Only the file names are read; the lazy loaders the glob returns are never called.
const levelFiles = import.meta.glob('./levels/*.txt')

export const APP_SDK_LEVEL: number = levelFromPaths(Object.keys(levelFiles))
