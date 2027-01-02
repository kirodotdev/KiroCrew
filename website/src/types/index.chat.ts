// Shared types for chat sessions and the notices they raise: the slot row
// (`ChatSlot`) with its turn identity and the `chat_done` payload, its todo
// list, MCP report and channel links; sidebar folders, tags and board lanes;
// transcript messages and the slot detail read; subagent and tool activity;
// content blocks; notifications and their channels; approvals; history session
// rows. Consumers import them from `types/index.ts`.
import type { WebAppMetadata } from './index.artifacts'
import type { PublicPrincipal, SessionAttribution } from './index.sharedCrew'
import type { SourceProviderId } from './index.sources'

/** One open ledger item that does not name a person (`crew_work.items`). */
export interface CrewWorkItemFacts {
  /** The bound worker's slot key; `''` for a remote or unbound worker. */
  worker: string
  /** Epoch ms it is stale from while its worker's turn is not running
   *  (`work_ledger.is_stale`, read by the gateway); `0` for never. */
  stale_at_ms: number
  /** Its worker's own loop will wake it (`ledger_wake.worker_looping`): idle
   *  between checks, waiting on CI, still running. Absent from an older gateway. */
  looping?: boolean
}

/** A conductor mode board's settled verdict (`dashboard/conductor_mode_run.py`):
 *  `done` (items, every one closed, no patrol loop on), `stopped` (items open, no
 *  patrol loop on), else `''`. */
export interface ConductorModeRun {
  settled: '' | 'done' | 'stopped'
  open: number
  accepted: number
  not_done: number
  /** A stop at the patrol's time or budget bound. */
  at_limit: boolean
  /** The conductor's patrol loop is on. An unsettled run without it (a new goal
   *  with no item yet) is waiting on the conductor's next step, not working. */
  patrol_on: boolean
}

/** One question a conductor or a Bot recorded for the person on its work ledger
 *  (`work_ask_record`; `person_asks` on its slot row, `crew_work.person_asks_of`). */
export interface PersonAsk {
  item_id: string
  /** The item's worker slot; `''` for a remote or unbound worker. */
  worker: string
  /** The work item's title. */
  title: string
  what: string
  why: string
  options: { label: string; outcome: string }[]
  /** The label it recommends, or empty. */
  pick: string
  pick_why: string
  written_at: string
}

/** A conductor's work ledger in brief (`crew_work` on its slot row). */
export interface CrewWorkFacts {
  open: number
  /** Open items waiting on a person (`reason` approval / needs_human). */
  person: number
  /** The worker each of those items belongs to ("" for a remote or unbound one);
   *  absent from a gateway that predates it. */
  person_workers?: string[]
  /** The conductor itself holds a live loop (its patrol), which picks a stalled
   *  item up; absent from a gateway that predates it. */
  conductor_looping?: boolean
  /** The board's settled verdict; absent for a board with no item yet, and from a
   *  gateway that predates it. */
  run?: ConductorModeRun
  items: CrewWorkItemFacts[]
}

export interface TodoTask {
  id: string
  text: string
  /** kiro-cli's todo model is a plain boolean — there is no in-progress state. */
  completed: boolean
  /** True while a person's click holds this row's state and the agent has not
   * yet confirmed it in its own list. Absent on rows the agent itself set. */
  person?: boolean
}

/**
 * The agent's own TODO list for a slot, mirrored from the `todo_list` tool.
 *
 * `completed`/`total`/`current` are computed server-side so the pill's "N of M"
 * label can never drift from the list it summarises. `current` is the first
 * not-completed task and is a DERIVATION — the agent does not report a current
 * task. Absent (`null`/`undefined`) means the agent never used its todo tool,
 * which renders as no pill; a present list with zero tasks means it cleared the
 * list, which is a different thing.
 */
export interface TodoList {
  description: string
  tasks: TodoTask[]
  completed: number
  total: number
  current: string
  /** True on a list the harness keeps itself (an ACP `plan`, e.g. Claude Code's
   * checklist): no click can reach it, so the pill shows it read-only and the
   * gateway refuses a tick with `todo_read_only`. Absent on a `todo_list` list. */
  read_only?: boolean
}

/**
 * What ONE agent session's MCP servers reported while starting.
 *
 * Distinct from every other MCP payload in the dashboard: `/api/mcp/active`
 * reads an agent spec off disk and `/api/mcp/probe` records whether the gateway
 * itself can start a server. Both answer a question about the host. This is the
 * only one that answers "what did THIS session actually mount".
 *
 * Two properties callers must respect:
 * - A name absent from every bucket means *no report yet*, never *not mounted*:
 *   the backend's init drain is time bounded and a late frame still arrives.
 * - The buckets are a SUPERSET of `configured`, because the backend also starts
 *   the agent spec's own servers, not just the ones Kiro Crew injects.
 */
export interface McpSessionReport {
  /** Server names Kiro Crew put on the wire for this session. */
  configured: string[]
  /**
   * Agent-spec `@server` tool refs that named no server this session receives.
   *
   * A different claim from every bucket below: those say what a *configured*
   * server reported, this says the spec asked for one that was never
   * configured — so it has no row here to be missing from. Optional because a
   * gateway from before the guard shipped sends no such key.
   */
  unresolved_refs?: string[]
  /**
   * Servers that started but gave this session no tools — usually a tool name
   * that clashes with another server's, so the backend kept only one. Optional
   * because an older gateway sends no such key.
   */
  no_tools?: string[]
  /** How many more such servers there were than `no_tools` lists (bucket cap). */
  no_tools_omitted?: number
  /** Reported initialized. */
  ready: string[]
  /** Reported a startup failure. */
  failed: string[]
  /** Asked for authorization and has not reported since. */
  awaiting_auth: string[]
  /** Server name -> its redacted failure reason, when one was reported. */
  failures: Record<string, string>
  /**
   * Server name -> the case, command and technical step behind its `failures`
   * text, when Kiro Crew named the cause itself: the row's "Ask the agent" prompt
   * carries it. Optional because an older gateway sends no such key.
   */
  failure_details?: Record<string, string>
  /**
   * Failed servers whose reason reads as a credential they did not have when
   * they started: a new session loads them once the credential exists.
   * Optional because an older gateway sends no such key.
   */
  restart_to_load?: string[]
  /**
   * The servers in ``restart_to_load`` because a config write changed them after
   * the session started, not because a credential was missing. Optional because
   * an older gateway sends no such key.
   */
  reload_pending?: string[]
  /** Advisory: remote servers Crew's credential-free probe saw ask for a sign-in (opencode). Never a reason to call a server unusable. */
  sign_in_suspected?: string[]
  /** True when a message naming a server in `awaiting_auth` starts its sign-in (KAS). Absent elsewhere. */
  sign_in_by_name?: boolean
  /**
   * The servers this session cannot use right now, by what is true of each.
   * Optional: a gateway or an agent backend that does not report it sends no
   * such key, and then no server is known to be connecting.
   */
  states?: McpSessionStates
  /**
   * Not zero when the report left servers out because one of its lists was
   * full: it is then partial. A total of what each list left out, not a
   * number of servers.
   */
  states_omitted?: number
}

/** A session's not-ready servers by state; a state with no server is left out. */
export interface McpSessionStates {
  /** Declared and not reported yet: still starting. */
  connecting?: string[]
  /** Waits for a person to authorize it. */
  needs_sign_in?: string[]
  /** Reported a failed start. */
  failed?: string[]
  /** Switched off by its owner, or reported disabled by the host. */
  disabled?: string[]
  /** Dropped by the host's registry instead of started. */
  registry_dropped?: string[]
}

/** A Slack code channel a session runs in (`slack/code_channels/dashboard_view.py`).
 *  Present only on a bound session's row, and only while code channels are on. */
export interface CodeChannelInfo {
  /** "" when the channel's name is not known. */
  channel_name: string
  status: 'active' | 'wrapped_up' | 'archived'
  /** Slack's `app_redirect` URL (the app when installed, else the web client);
   *  "" when the ids are malformed. */
  web_url: string
}

/**
 * A conductor's crew, summarised from its work ledger: a forward contract for
 * the `work_aggregate` field the work board (#21993) will put on a conductor's
 * dashboard slot through the ordinary slot patch. Nothing in this tree sets it
 * yet. It is null when the conductor has no workers. The sidebar renders it as it comes
 * and falls back to what the slot list alone says while it is null or absent
 * (pages/chat-sidebar/codeChannelCrew.ts).
 *
 *   state   the crew's state, ALREADY resolved worst first by the board
 *           (waiting > stuck > working > done > idle): never re-ranked here.
 *           waiting: on the user; stuck: a worker gone quiet or lost.
 *   label   the board's summary text, ALREADY redacted: rendered verbatim.
 *   counts  items in each state; `done` with `total` reads "N of M done".
 *           Read defensively all the same: a missing count reads as absent.
 */
export interface WorkAggregate {
  state: 'waiting' | 'stuck' | 'working' | 'done' | 'idle'
  label: string
  counts: { working?: number; waiting?: number; stuck?: number; done?: number; total?: number }
}

export interface SessionLink {
  channel: string
  label: string
  /** Redacted display tail of the conversation id — never the id, never a key. */
  target: string
  /**
   * Opaque identity of the whole binding (channel, full conversation id, thread),
   * minted server-side. An unlink names it, and the server refuses a row whose
   * binding has since been replaced — `target` alone cannot tell a Slack thread
   * from its same-channel replacement. Optional for the same reason as `paused`:
   * a cached `slots` payload from before this field shipped has none, and a
   * row sent without it is refused as stale rather than unlinking anything.
   */
  binding?: string
  /**
   * `origin` — the conversation the session started on.
   * `out`    — dashboard replies are mirrored there (one-way, from `!link`).
   * `both`   — a session-RESUME binding from an in-channel `!sessions` pick:
   *            replies go there AND messages from there land in this session.
   *
   * Provenance only. It does NOT decide whether a row is operable — an `origin`
   * row carries a disconnect control like any other (see `paused`). One channel
   * can also carry TWO rows at once (born there AND mirrored there), so
   * `channel` alone does not identify a row; pair it with origin-ness.
   */
  direction: 'origin' | 'out' | 'both'
  /**
   * Messages sent in that conversation land in THIS session. The server's
   * statement of inbound routing, per row, because it is not readable from the
   * other fields: a Slack thread is `out` (Slack routes replies through its own
   * thread index, not the mirror's inbound marker) yet a reply there resumes
   * this session; a `both` mirror routes inbound by that marker; a one-way
   * `out` mirror only receives replies; the conversation a session was born in
   * is where its turns come from. What a sever destroys differs between a row
   * that drives the session and one that does not, so the menu's sub-lines
   * read this rather than inferring it from `direction` or the channel name —
   * the inference is wrong for a paused Slack row. Optional for the same
   * reason as `binding`: a cached `slots` payload from before this field
   * shipped has none, and such a row reads as not driving until the next push.
   */
  drives_session?: boolean
  live: boolean
  /**
   * The user disconnected this channel: turn output stops flowing there, but the
   * binding is retained so a reply in that conversation resumes the same session.
   * Distinct from `live`, which reports whether the transport *can* send at all —
   * a disconnected channel on a healthy transport is still `live`.
   *
   * Set on every row including `origin`, because the conversation a session was
   * born in can be disconnected too. `direction` records provenance only; it does
   * not decide whether a row has a control.
   *
   * Optional because a browser holding a `slots` payload cached from before this
   * field shipped has links without it; absent reads as connected.
   */
  paused?: boolean
}

export interface ConfiguredChannelTarget {
  channel_type: string
  target_id: string
  label: string
  available: boolean
  unavailable_reason: string
}

/** Turn identity is monotonic only within one gateway process generation. */
export interface TurnIdentityFields {
  turn?: number
  turn_gen?: string
}

/** Terminal WebSocket payload; identity is optional for older gateways. */
export interface ChatDonePayload extends TurnIdentityFields {
  slot: string
  continuing?: boolean
  needs_input?: boolean
  /** Whole seconds from the run's first turn to this frame; only on a frame
   *  that ends the run, and only when the gateway saw the run start. */
  run_seconds?: number
}

export interface ChatSlot extends TurnIdentityFields {
  /** Which namespace `agent` was chosen in: a configured member, a shared
   *  provider template, or "" when the choice was made by name alone or came
   *  back from history. Display provenance for the picker's selected row; the
   *  backend never reads it as authority. */
  agent_kind?: 'member' | 'template' | ''
  /** The agent that will actually answer, when it is NOT the requested `agent`;
   *  "" / absent means nothing to report. The backend stores `agent` verbatim
   *  (the user's intent) and reports the divergence here instead of rewriting it,
   *  and it reports "" rather than guessing whenever resolution is unsettled — so
   *  a consumer must treat absent as "no news", never as a mismatch. */
  effective_agent?: string
  /** The backend's verdict on whether the live session can run `model`:
   *  `true` it cannot (the spawn withheld the pin and the session is on the
   *  backend default), `false` it can, `null`/absent NOT KNOWN YET — no session
   *  has advertised a comparable list for this pin.
   *
   *  Consumers must fail open on the unknown state (`displayModel` does): it is
   *  the absence of an answer, never a denial. DISPLAY only — the pin is
   *  deliberately kept when withheld, so this must not drive a write. */
  model_withheld?: boolean | null
  /** Whether this session's turns ask Jev which model tier to run on -- the chat
   *  picker's `Auto (decision model)` entry (`lib/jevRoute.ts`, `decisions/points/model_route.py`).
   *
   *  Shipped on every slot, so "the owner picked a model by hand" is a positive
   *  value rather than an absent key. Unlike `model_withheld` and `served_model`
   *  this IS the owner's own choice, so it drives the picker's highlight: a routed
   *  slot stores `model: 'auto'`, and highlighting the Auto row would name a
   *  behaviour the session does not have. */
  jev_route?: boolean
  /** The model id the live session actually resolved to; `''`/absent when not
   *  known. A slot with no pin — or one whose pin was withheld — runs on the
   *  backend's own choice, which the pin cannot name, so this is what lets a
   *  chip say the model instead of `auto`. DISPLAY only, like
   *  `model_withheld`: it describes the session, so it must not drive a
   *  write. */
  served_model?: string
  /** The served model an engine promotion moved this slot's session onto for
   *  the rest of it; `''`/absent when none. While `served_model` still equals
   *  it, a slot with no pick of its own runs on it. DISPLAY only, like
   *  `served_model`. */
  engine_promoted_model?: string
  /** Remote-execution binding. `executor` is "local" for an ordinary session and
   *  "remote" for one whose turns run on a connected crew; `instance_id` names
   *  that crew. The backend ships BOTH on every slot so "runs locally" is a
   *  positive value rather than an absent key — otherwise an older gateway's
   *  payload would read as local for a session that is not. The binding's third
   *  field, the peer's own slot key, stays server-side: it is meaningful only
   *  inside a request routed back through that instance. */
  executor?: 'local' | 'remote'
  instance_id?: string
  /** A cron run's transcript (a sequence agent's or a stateless run's) reopened
   *  from History with no session to save a reply to: read-only, like a relay
   *  archive (`slotIsRemoteBound`). Absent from an older gateway. */
  cron_run_read_only?: boolean
  /** The identity the sidebar renders this row under, resolved by the SERVER.
   *
   *  A purely local session is its own key. A remote-bound one — minted on a crew
   *  or adopted from a peer row — is `<instance_id>:<peer_key>`, the identity the
   *  peer row already carried. Preserving it across the bind is what makes the row
   *  the user clicked BECOME the session, rather than a second element appearing
   *  beside it, and it keeps a `data-session-row` selector stable across the adopt.
   *
   *  Absent on an older payload, and absent on a peer row — `sessionRowIdentity`
   *  falls back to `peer_id` + `key` for those. Never parse it to recover the local
   *  slot key: read `key`. */
  row_identity?: string
  /** Provider session identity when it differs from the dashboard slot key. */
  linked_session_key?: string
  /** Transcript session key this slot reads and writes, from the backend
   *  `slot_history_key` rule; what the resume endpoint reads. Absent on an older payload. */
  history_key?: string
  /** A short row (`store/shortList.ts`) for a chat the gateway has not rebuilt yet since it
   *  started. The live row that replaces it has no such field. */
  restoring?: true
  /** Opaque id of the server's slot object, new each time a session is opened
   *  under this key. A failed close's restore keeps it; a reopen elsewhere does not.
   *  Absent on an older payload. */
  incarnation?: string
  /** Prompts held for a later turn on this slot. */
  queue_depth?: number
  /** Of those, the restored cards no drain starts on its own (`readyQueueDepth`).
   *  Absent on an older gateway. */
  queue_held_depth?: number
  /** The ISO instant this chat will resume by itself after its usage limit resets; present only while that wait is armed. */
  limit_continue_at?: string
  /** Set when this session is a Slack code channel's (see `CodeChannelInfo`). */
  code_channel?: CodeChannelInfo
  /** Code channels are on but not read yet, so this Slack-linked row may still
   *  turn out to be one: draw no Slack link on it until the next push. */
  code_channel_pending?: boolean
  /** The crew's work-ledger summary (see `WorkAggregate`); null with no workers. */
  work_aggregate?: WorkAggregate | null
  key: string; title?: string; messages: number; running: boolean; stopping?: boolean; pending_approval?: boolean; created?: string; last_ts?: string; last_turn_ts?: string; last_message?: string; agent?: string; model?: string; reasoning_effort?: string; mode?: string; surface?: string; workspace?: string; trust?: boolean; trust_scope?: string; trust_reads?: boolean; /** This chat's own YOLO: 0 off, -1 on until shutdown, else seconds left. */ chat_yolo_remaining_secs?: number; /** The chat's mode is its own pick, not the All chats default. */ mode_own_pick?: boolean; folder_id?: string; pinned?: boolean; /** Place in the gateway's pinned order, or null when it has none. */ pin_rank?: number | null; /** Revision of the pinned order the rank belongs to. */ pin_rev?: number; /** Place in the gateway's manual order (sort "Manual"), or null when it has none. */ manual_rank?: number | null; /** Revision of the manual order the rank belongs to. */ manual_rev?: number; /** Newest read the gateway stores for this session (any device), or null when none is stored. */ last_read_ts?: string | null; /** The gateway read store's creation: no reply at or before it badges from a slot list, and it never clears a badge. Null until stored. */ read_epoch?: string | null; tags?: string[]; tags_revision?: string; links?: SessionLink[]; slack_linked?: boolean; /** A Shared Crew teammate holds the owner's approval controls in this chat (the server's `is_teammate_session`). */ teammate_session?: boolean; slack_channel?: string; slack_thread_ts?: string; /** The Slack thread a Slack-born session lives in (not a mirror; slack_linked stays false). */ slack_origin_channel?: string; slack_origin_thread_ts?: string; color_index?: number | null; color_hex?: string | null; memory_mode?: 'persistent' | 'incognito' | 'temporary'; project?: string; forked_from?: string | null; /** Where in the parent the fork was cut: that row's `meta.mid` and `ts`, and the direction. Null on a non-fork and on forks made before they were recorded. */ fork_point_mid?: string | null; fork_point_ts?: string | null; fork_direction?: 'head' | 'tail' | null; source_links?: { provider: SourceProviderId; number: number; url: string; label?: string; repo?: string; /** A self-managed GitLab's relative URL root, as on PullRequestLink. */ urlRoot?: string; ci?: 'running' | 'passed' | 'failed' | null; ciPending?: string; state?: 'open' | 'draft' | 'merged' | 'closed'; mergeable?: string; mergeStateStatus?: string; kind?: 'change' | 'issue'; identity?: string }[]; source_links_total?: number
  /** Provenance bucket from the backend `SlotOrigin` ("user" | "app" | "cron"
   * | "system"; absent/"" for untagged background slots). The session-pulse
   * survey shows only on a "user" slot, so an imported Slack thread, a
   * task-runner slot, or an app/cron-minted session (which can share the
   * `chat-<n>-<ts>` key shape) never triggers it. */
  origin?: string
  /** The installed app that owns this session, or null/absent for a person's own
   *  chat. Lets the model chip ask for that app's own model setting. */
  app?: string | null
  /** The name of the App that opened this chat through the Crew API (`app` is
   *  `local-grant:<id>`), once the gateway read it; the App's own text. */
  app_label?: string
  /** Slot key of the session that asked for this one via the session-control
   * create verb; "" / absent for a person's own tab, a fork, a restore. Durable
   * (written at birth, rehydrated), so it is the one link from a crew member's
   * DM thread to the worker sessions it drives — the Crew Members drawer
   * filters the live slots on it. */
  /** Shared Crew creator (`shared_crew.attribution`), public shape. Display only. */
  attribution?: SessionAttribution | null
  created_by?: string
  /** Shared Crew: the people who have written here, creator first, then most
   *  recent (`shared_crew.participants`), public shape. Display only. */
  participants?: PublicPrincipal[]
  /** How many people the gateway's capped `participants` list dropped. */
  participants_dropped?: number
  /** A person has an open draft in the session. Only the rows of
   *  `GET /api/chat/slots` say so: a draft lapses with no event to push. */
  owner_drafting?: boolean
  /** True on a Crew Mode root: a root session running a conductor template
   *  (`crew_mode.stamp_rows`). The session list styles and filters on it. */
  crew_mode_root?: boolean
  /** On a session a Crew Mode root dispatched (directly or through another
   *  worker): that root's key. The person's session list leaves such a row out;
   *  the side panel lists it under its root. Absent on every other row. */
  crew_root?: string
  /** On a session a crewmate thread dispatched (directly or through another
   *  session): that mate thread's key (`crew_mode.MATE_ROOT_FIELD`). The mate
   *  chat shows its pending approvals and question cards, and the mate's
   *  Sessions tab lists such rows. Absent elsewhere. */
  mate_root?: string
  /** On a crewmate thread's own row: `dashboard.show_bot_sessions_in_list`
   *  (`crew_mode.MATE_LISTED_FIELD`). True keeps the sessions it dispatched in the
   *  person's session lists (`mateThreadsHidingSessions`). Absent elsewhere. */
  bot_sessions_listed?: boolean
  /** True on a conversation that started in Slack while
   *  `slack.show_in_session_list` is off (`dashboard/slack_session_list.py`).
   *  The person's session lists leave it out unless it is the open session
   *  (`crewModeView`), and its unread entry adds to no count. Absent otherwise. */
  slack_list_hidden?: boolean
  /** The conductor the chat runs in Crew Mode (`crew_mode_agent` on the slot), "" when
   *  it never turned on: it marks the chat as Crew Mode until the gateway moves it onto
   *  the configured `agent.crew_mode_agent`. */
  crew_mode_agent?: string
  /** Whether THIS gateway process stamped `created_by` at mint, rather than
   * rehydrating it from the transcript. `created_by` is restored from a metadata
   * line an agent's file tools can edit, so on its own it is a claim; this says
   * whether it is the gateway's own witness. `_attach_slot_parents` requires it
   * before nesting a row that has no session-tree node yet — a child between
   * `session_create` and its first turn, which has no crew log to fold. */
  lineage_minted?: boolean
  /** A worker tab's process: held (`live`) or stopped by the idle sweep
   * (`released`); the conversation resumes on the next message either way. */
  process?: 'live' | 'released'
  /** The user-owned "mute sessions it opens" rule. When true on a creating
   * session, every session it opens -- and anything those open, down the
   * `created_by` chain -- is muted for attention: no turn-done chime,
   * background-finished toast or unread badge, from the first turn. The
   * creator keeps all of its own signals, and a tool-approval prompt from a
   * muted session still surfaces. Set only by the user (never an agent);
   * durable, so it survives a gateway restart. */
  mutes_opened?: boolean
  /** The user-owned per-row mute of THIS session, set from its own kebab menu.
   * When true: no turn-done chime, background-finished toast or unread badge.
   * A completion that pauses
   * for the user, a terminal error and a tool-approval prompt still surface.
   * Durable, like `pinned`. */
  muted?: boolean
  /** The user-owned per-session PR and Issue chip switch, set from the session
   * menu. When true the gateway sends this row no `source_links` (and
   * `source_links_total` 0) and refreshes none of its chips' status. Durable,
   * like `muted`. */
  source_links_off?: boolean
  /** The session tree's parent edge for this slot, attached to every row by
   * `_attach_slot_parents`: `{slot, key}`, or null when this slot has no parent.
   * `slot` is the parent's own citation and `key` names the parent's row IN THIS
   * payload (bare slot key), or null when the parent is not running or sits on a
   * cycle.
   *
   * Distinct from `created_by`, and both are needed to know whether a slot is a
   * root: `created_by` is the birth-time edge, written once, while this one
   * carries the edge an adopt or release moves later. An adopted session has an
   * empty `created_by` and a parent here.
   *
   * `ancestor` is present and true only when `key` names an open ANCESTOR instead of
   * the creator in `slot`, which the backend resolves when the creator itself has
   * closed: the row nests where the run is owned and keeps citing its closed
   * creator. `via: 'nest'` marks a parent the host owner named, which nests the
   * row but names no creator: ask `creatorParent` who opened the tab. */
  parent?: { slot: string; key: string | null; ancestor?: boolean; title?: string; via?: 'nest' } | null
  /** Artifact companion binding: slug of the artifact this slot is a companion
   * chat for. Set at slot create and persisted in the history meta line, so the
   * binding survives a gateway restart and a History-page resume. */
  artifact?: string
  /** Metadata for kind="webapp" artifacts (deploy state, architecture, costs). */
  webapp_metadata?: WebAppMetadata
  // Board fields
  has_options?: boolean; options_ts?: string; options?: string[]; pending_approval_info?: PendingApproval | null; run_yourself?: { commands: { code: string; picture?: string }[]; reply: string; ts: string } | null; last_activity_ts?: string; last_agent_ts?: string; unread_ts?: string; unread_failed?: boolean; waiting_for_input?: boolean; prompt_preview?: string; subagents_running?: boolean
  /** `subagents_running`, or a running child the Subagents panel draws on this
   * tab (a cron run's, a nested one). Read only where the row SHOWS work: the
   * Resume all count and every gate read `subagents_running`, the exact-key
   * answer the server's gates give. */
  subagents_running_routed?: boolean
  /** The sub-agent queued depth the gateway last published for this session —
   * the same value as its newest `subagent_queued` frame. Read only to
   * reconcile `chat.subagentQueued` on a `slots` push; absent from a
   * `slot_patch` and from an older gateway. */
  subagents_queued?: number
  /** This session's work ledger in brief, when it conducts one: open items, the
   * ones that name a person, and per other open item what tells moving from
   * stalled (`lib/crewWork.ts`). Absent before the gateway has folded the board
   * and from an older gateway, which leaves the row on its live-state reading. */
  crew_work?: CrewWorkFacts
  /** What its work ledger asks the person now; absent when nothing. */
  person_asks?: PersonAsk[]
  /** An unanswered question card the turn is parked on, so the row would
   * otherwise read "Thinking…" with nothing able to advance it. Narrower than
   * `waiting_for_input` (true of every finished turn, and therefore no signal)
   * and separate from `pending_approval` (a tool gate). */
  needs_input?: boolean
  /** The session's own question card only: `needs_input` without a workflow run
   * that waits on a person. The worker rows read it (`lib/crewWorkers.ts`
   * `workerAsks`). Absent from an older gateway. */
  own_needs_input?: boolean
  /** The session waits on the person through something only the full chat draws:
   * a change card that can still be applied, a live guide offer, or a browser
   * `ask` parked on the live card. `ChatEmbed` cannot show or answer these, so a
   * host reading this sends the person to the session instead. Absent from an
   * older gateway. */
  needs_full_chat?: boolean
  /** The transcript shows the last turn ending without a reply (trailing error
   * row or unanswered user row) — the state behind the composer's Resume
   * button. Always false while `running`. Lets the sidebar stop rendering a
   * goal-loop session as actively working when it is actually stalled. */
  interrupted?: boolean
  /** The server's Continue guard on its own rows (`_has_conversation`): the
   * transcript holds a turn to continue from, older rows than the window
   * included. Absent from an older gateway. */
  has_conversation?: boolean
  /** The interrupted turn ended on a sign-in error with nothing after it
   * (`newest_error_is_sign_in`), so the sidebar row names the sign-in first. */
  interrupted_by_sign_in?: boolean
  /** `interrupted` is about an older turn: only wake-ups followed it, the newest one
   * finished, and the offered choices are a wake-up's, so they still wait. Absent from an
   * older gateway. */
  interrupted_below_wakes?: boolean
  /** A resume run holds this interrupted chat behind its bound; its turn starts by itself. */
  resume_waiting?: boolean
  /** A loop wake is opening the running turn and its row is not in the
   * transcript yet (a structured monitor writes it only once the runner
   * accepts the turn). Only ever true while `running`; absent from an older
   * gateway. */
  wake_starting?: boolean
  /** The running turn still waits for its agent session, whose start is slow. Absent
   * from an older gateway. */
  session_starting?: boolean
  /** Shared Crew: the turn is accepted but still waits in fair admission, so it
   *  has not started. Only ever true while `running`; absent from an older gateway. */
  admission_queued?: boolean
  /** The waiting turn's work id, which Start now names; "" when none waits. */
  admission_work_id?: string
  /** The queue ids of the drained sends the waiting turn runs, which name their rows. */
  admission_queue_ids?: string[]
  /** The `meta.mid` of the row the waiting turn runs on, which wins over the queue ids; "" when none waits. */
  admission_row_mid?: string
  /** The directory the running turn's process works in. `project` follows a
   * pick made mid-reply at once; this does not. Null when no turn has claimed
   * its session yet, absent from an older gateway. */
  turn_project?: string | null
  /** `turn_project` is the default folder a hidden scratch project fell back
   * to, not a pick. Absent from an older gateway. */
  turn_project_fallback?: boolean
  // Soft-stop state machine
  stop_state?: 'idle' | 'soft_pending' | 'killing'
  /** An automatic context compaction holds the session right now. Not a turn,
   * so `running` stays false while it runs, which is exactly what made it look
   * like a stall worth pressing Stop on (#14841). The composer shows it and
   * the Stop button becomes a warning while it is set. */
  compacting?: boolean
  /** The gateway is preparing an assistant message for this slot outside any
   * turn (a background model call whose reply will land as an ordinary row).
   * Not a turn: `running` stays false, so sends and queueing are unchanged;
   * only the chat's working indicator reads it. Absent from an older gateway. */
  preparing?: boolean
  /** What is being prepared, built by the gateway (the warm catch-up names
   * what it checks and its goal). Empty or absent: the client's own generic
   * caption. */
  preparing_text?: string
  /** The language `preparing_text` is written in (`en`, `zh`, ...). The client
   * shows the text only when this is its UI language. */
  preparing_lang?: string
  /** The greeting the agent's spec carries (`welcomeMessage`), capped and
   * redacted by the gateway, while the chat has no row: an unstarted chat
   * writes none, so the welcome page draws it from here. "" from the first row
   * on, when the transcript's welcome row (`meta.kind` `agent_welcome`) carries
   * it; absent from an older gateway. Plain text, never markdown or HTML. */
  welcome_message?: string
  /** A cooperative Stop was declined moments ago (compaction); the next press
   * escalates to the force stop. Read from the same window the backend uses. */
  stop_declined?: boolean
  /** In-flight `wait` tool sleep, absent when nothing is sleeping. `deadline_ts`
   * is absolute seconds on the BACKEND clock (Date.now() / 1000 territory), so
   * the transcript can count down against it and survive a page reload;
   * `wait_id` is the handle the End-wait button must quote. */
  wait_state?: { wait_id: string; seconds: number; deadline_ts: number } | null
  /** Agent TODO list. Null/absent = the todo tool was never used in this slot. */
  todo?: TodoList | null
  /**
   * What this slot's agent session reported about its own MCP servers.
   *
   * Null/absent means this slot has no session that reported — render that as
   * absence of knowledge, NOT as "no servers". It is deliberately separate from
   * `/api/mcp/active` and `/api/mcp/probe`, which answer questions about the
   * HOST (what an agent spec declares, what the gateway can start) rather than
   * about this session.
   */
  mcp_report?: McpSessionReport | null
}

export interface ChatFolder {
  id: string; name: string; collapsed?: boolean; order: number; parent_id?: string; color?: string; icon?: string; default_agent?: string; default_destination_crew?: string; project_dir?: string; hidden?: boolean; history_count?: number
  /** The folder pin. Sessions filed in this folder or any of its subfolders stay
   *  listed while the status chips, the tag chips or the folder checkboxes
   *  narrow the sidebar; text search still applies. Server-stored like the
   *  session pin, so it follows the person across browsers. Absent = not
   *  pinned, mirroring the optional `color`. */
  pinned?: boolean
  /** Epoch seconds the folder was created, written by every folder creator since
   *  the sidebar's `created` sort existed. Absent on a row from before that; such
   *  a row sorts as older than every stamped one. Read only through
   *  `folderComparator('created')`, which mirrors the Python reader. */
  created_at?: number
  /** Tag ids (from the tag vocabulary) copied onto every NEW chat filed into
   *  this folder. Absent = no tags, mirroring the optional `color`. */
  tags?: string[]
  /** Text put in the composer of every NEW chat created in this folder, unsent.
   *  This folder only, like `tags`. Absent = an empty composer. */
  default_prompt?: string
  /** Chat expiry time, in whole hours: a chat filed here idle this long moves to
   *  Older Sessions at the next hourly sweep. A folder without one uses its
   *  nearest ancestor's; none on the chain = the global idle setting. */
  chat_expiry_hours?: number
  /** Extra steering directories loaded, in addition to the global and project
   *  steering, for every chat whose folder is in this folder's subtree.
   *  ACCUMULATIVE up the parent_id chain (unlike `project_dir`, which is
   *  nearest-wins). Absent = none, mirroring the optional `tags`. */
  steering_dirs?: string[]
  /** Principal that owns the folder: an app's name, `member:<store>` for a
   *  crew member, absent/empty for the person. Folder steering from an
   *  ancestor owned by ANOTHER principal is never delivered to this folder's
   *  chats, so the inherited list filters on it. */
  owner_app?: string
  /** True on a mate's home folder: the one folder that holds every chat and
   *  folder the mate (`owner_app` `member:<store>`) creates. */
  mate_home?: boolean
  /** Channel namespace when this folder was created by per-channel session filing (e.g. 'discord'). */
  channel?: string
}

export type AgentTagPolicy = 'none' | 'add-only' | 'add-remove'

export interface ChatTag {
  id: string; name: string; color: string; order: number; status?: boolean
  agent?: AgentTagPolicy
  agent_provenanced?: boolean
  agent_store_degraded?: boolean
}

export type TagColumnMode = 'any' | 'all' | 'none'

/** Derived board lane a session can be in. Mirrors `_VALID_STATE_KEYS` in
 *  `dashboard/chat_tags.py`, which refuses a column naming anything else. The
 *  rules that map a slot onto one of these live in `pages/chat/sessionLane.ts`. */
export type SessionLaneKey = 'needs_approval' | 'waiting' | 'working' | 'idle'

/** A board column filters either by tags or by the session's live runtime lane.
 *  `source` is absent on every column persisted before lanes existed, so a
 *  missing value MUST be read as `'tags'`. A `'state'` column carries a
 *  `state_key` and ignores `tag_ids`/`mode`/`include_untagged` entirely. */
export interface TagColumn {
  id: string; name: string; tag_ids: string[]; mode: TagColumnMode; order: number; include_untagged?: boolean
  source?: 'tags' | 'state'
  state_key?: SessionLaneKey | ''
}

/** `GET /api/chat/slots/{slot}/side`: the side conversation the gateway holds in
 *  memory, which a reloaded panel restores from. Texts arrive redacted, as the
 *  side frames carry them; `id` is the one the frame that announced the row
 *  carried as `message_id`. */
export interface SideSnapshot {
  open: boolean
  created_at?: string
  last_run_id?: string
  /** A side turn is in flight, so a submit would steer or queue. */
  running?: boolean
  messages?: Array<{ id: string; run_id?: string; role: 'user' | 'assistant'; content: string; ts: string; steer?: boolean; is_error?: boolean; link_blocks?: unknown; redactions?: unknown }>
  /** `rev` counts the entry's edits, as the edit frame reports it, so a reader
   *  can tell which of two copies of the entry is newer. */
  queue?: Array<{ id: string; content: string; ts: string; rev?: number }>
}

export interface ChatMessage {
  role: string; content: string; cls: string; ts?: string
  /** Original unprocessed text — source of truth for reparse on stream completion. */
  rawText?: string
  /** Structured metadata for role-specific data (e.g. tool_input for permission messages). */
  meta?: Record<string, unknown>
  /** Regenerated variants of an assistant message (most recent last). `mid`: the id of the row the version was written as (absent on a version stored without one). */
  variants?: { content: string; ts?: string; mid?: string; link_blocks?: unknown; redactions?: unknown }[]
  /** Which variant index is currently active. */
  variant_idx?: number
  /** Counter for consecutive identical tool message deduplication. */
  _toolCount?: number
  /** Message kind discriminator for special message types (e.g. 'stop_event'). */
  kind?: string
  /** On a `streaming` row of a slot snapshot: the newest chunk seq the server
   *  folded into it. The client seeds its replay guard (`lastChunkSeq`) from it
   *  so a live chunk that races the snapshot is not appended a second time.
   *  Absent from an older gateway, which means "apply every chunk as before". */
  seq?: number
  /** Gateway process generation that numbered `seq` (folded snapshot rows). */
  gen?: string
  /** One skill-selection decision the gateway stamped on the row that ends the
   *  turn, when the Decisions seam answered for it. Typed `unknown`
   *  because the shape is validated at the read, by
   *  `pages/chat/decisionRecord.ts` — the strip draws nothing for a record it
   *  cannot check. The gateway stamps it under `meta` on both doors, and this
   *  top-level spelling is accepted as well, the split `kind` above has too. */
  decisions_strip?: unknown
}

/** GET /api/chat/slots/{slot}; identity is optional for older gateways. */
export interface ChatSlotDetailResponse extends TurnIdentityFields {
  key: string
  title?: string
  running: boolean
  /** The running turn still waits in Shared Crew fair admission (has not started). */
  admission_queued?: boolean
  stopping?: boolean
  messages: ChatMessage[]
  queue?: unknown[]
  total: number
  has_more: boolean
  next_before: number
  context_pct?: number
  context_used_tokens?: number
  context_window_tokens?: number
  /** Incremental-read cursor, present when the read asked for one (`cursor=1`). */
  cursor?: unknown
  /** Set on a response that carries only the rows after the echoed cursor. */
  delta?: unknown
  /** The newest prompt above the page, on a paged read that asked
   *  (`prompt_above=1`); null when none. See api/promptAbove. */
  prompt_above?: { index: number; message: ChatMessage } | null
}

/** One finished call of a managed run, as its `subagent_tool_result` frame
 *  carries it and `GET /api/spawn/{id}` returns it in `tool_calls` (the read
 *  adds the call's title, `tool`). */
export interface SubagentToolCallRecord {
  tool_call_id?: string
  tool?: string
  /** The call's ACP kind (`read`, `execute`, ...), on a read row only. */
  tool_kind?: string
  input?: string
  output?: string
  status?: string
  duration_ms?: number
}

export interface SubagentActivity {
  id: string; task: string; agent: string
  /** The caller's short display name for the run (`spawn_run`'s `label`),
   *  folded from the spawn/done/snapshot frames. The task box shows it in place
   *  of the task text; absent when the caller gave none. */
  label?: string
  /** The wave this agent belongs to, absent for a solo spawn. Folded from the
   *  `batch_id` the gateway stamps on every spawn/done/snapshot frame; shown as
   *  a short batch chip in the Subagents panel so wave siblings group (#759). */
  batchId?: string
  /** Model the live session actually resolved to serve, '' when unknown. Folded
   *  from the `model` field on the `subagent_spawn`/`subagent_done`/snapshot WS
   *  frames; shown beside the agent pill in the Subagents panel so a model-pinned
   *  run's real model is visible (#3582). */
  model?: string
  /** The model pin the caller REQUESTED for this subagent (the `requested_model`
   *  field on spawn/snapshot frames). Present only when the caller supplied a pin;
   *  compared against `model` via `isModelDowngrade` to render the amber chip on
   *  the live card (#5326). */
  requestedModel?: string
  /** The sub-agent's OWN session key, where it writes its per-turn context
   *  rows. Carried on the `subagent_spawn`/`subagent_done`/snapshot frames
   *  (backend `conversation_key or subagent:<id>`). The Session Breakdown tree
   *  uses it to fetch this node's own context-trace so each node shows the
   *  composition of ITS window, not the parent's. Absent for native cards. */
  childSession?: string
  /** Set once the run drove a window (`subagent_computer_use`, or the replay snapshot):
   *  when its first such call began and when the run did, ms on the gateway's clock. The
   *  chat that shows the run then draws that window's live view, below `row`: the row of
   *  that chat the gateway stamped as the run started, for a nested run the one that `top`,
   *  the run the chat started, has. */
  computerUse?: { since: number; started: number; row?: { mid: string; ts: string }; top?: string }
  status: 'pending' | 'running' | 'tool' | 'done' | 'error' | 'stopped'
  /** Why a pending spawn approval waits on a person, as the gateway wrote it
   *  ahead of the prompt's `spawn_run(...)`; drawn above the card's Approve and
   *  Reject. Absent when the prompt carries none. */
  approvalReason?: string
  streaming: string; lastTool: string
  /** The agent's reasoning, from `subagent_thinking` frames, drawn above the
   *  card's Output. Client-only and bounded, as the chat's own thinking is: no
   *  snapshot or done frame carries it. */
  thinking?: string
  startedAt: number; elapsed: number; credits?: number; error?: string
  /** A person rejected this run's start card, so it never ran: `stopped`, not a failure. */
  startRejected?: boolean
  /** The finished run's dollar cost, from a harness that bills in dollars. */
  costUsd?: number
  /** True when `startedAt` was ASSUMED rather than observed, which is the case
   *  for an entry minted by `upsertSlotSub` from an incremental frame: that frame
   *  carries no start time, so the entry records its arrival instant. The agent
   *  may already have been running for minutes, so a row MUST NOT render an
   *  elapsed figure derived from it -- a card reading "3s" for a five-minute run
   *  is the two-numbers-disagree confusion the idle row exists to remove. Cleared
   *  by any frame that supplies real timing: a `subagent_snapshot` replay carries
   *  `started`, and `subagent_done` carries `elapsed`. */
  startedAtAssumed?: boolean
  toolCount?: number      // observed tool calls (incl. auto-approved) — running-card progress
  /** Recent tool calls in arrival order, newest last, capped at
   *  `SUBAGENT_TOOL_CALLS_CAP`. Listed from live frames; a status read adds the
   *  finished calls it returns that the card does not list, in their order
   *  (`fillSubagentToolCalls`). `toolCount` may exceed its length when the cap
   *  dropped old calls or the scale coalescer merged frames. */
  /** `id` is the call's `tool_call_id` when the frame carried one. A managed run's
   *  finished call also carries what its `subagent_tool_result` frame, or the
   *  run's status read, said: its redacted, bounded input and result, its
   *  terminal status and how long it ran. `kind` is the call's ACP kind, which
   *  the collapsed row derives its label from (`SubagentToolCalls`). */
  toolCalls?: { tool: string; id?: string; kind?: string; input?: string; output?: string; status?: string; durationMs?: number }[]
  stalled?: boolean       // reaper flagged this subagent as idle/stalled
  /** Seconds of no stream activity measured when the reaper raised `stalled`
   *  (the `idle_secs` the backend already sends with `subagent_stalled`).
   *  Distinct from `elapsed` (total runtime): only the idle span justifies the
   *  warning, so the card shows this rather than making the user infer it. */
  idleSecs?: number
  /** Client clock when that stall frame arrived. The backend emits `idle_secs`
   *  ONCE, on the not-stalled→stalled transition, so this is what lets the row
   *  advance the figure instead of freezing it beside a live elapsed counter —
   *  while `stalled` holds there is by definition no activity to reset it. */
  stalledAt?: number
  retrying?: boolean      // transient-backend retry (or cancel auto-continue) in flight
  parentStopped?: boolean  // parent turn was stopped; agent still runs but is orphaned
  approval_id?: string
  /** The coordinator request a pending spawn waits on (types/approvalTarget). */
  approval_target?: CoordinatorApprovalTarget
  approving?: boolean
  /** The `approval_id` a resolve attempt found gone (`isTerminalApprovalRefusal`):
   *  decided or expired where this client could not see it. Scoped by id so a
   *  fresh approval on the same card is decidable again; the card itself stays
   *  pending, since no outcome is known. */
  approvalGone?: string
  /** The authoritative spawn inventory found no process for a gone approval.
   *  Distinguishes a never-launched retired card from a user-stopped run. */
  approvalRetired?: boolean
  /** Inline terminal output for native (`native:*`) cards only. Native cards
   *  cannot lazy-load from disk (no SubagentManager record), so the bounded
   *  done-event result is stored here. Managed cards leave this unset and use
   *  the on-demand DiskLoader to keep Redux memory bounded. */
  result?: string
  /** A sub-agent the KAS engine runs inside the chat's own turn (the gateway's
   *  `engine: true` on its spawn/done/snapshot frames, set only for a chat with
   *  the `kas_subagents` preview on). It has no run of its own: it cannot be
   *  stopped or retried alone, and the engine reports no credits or model for
   *  it. Every other `native:*` card leaves this unset. */
  engine?: boolean
  /** The turn an engine sub-agent belongs to: the gateway's random per-turn key
   *  (`engine_turn` on its frames), so the chat draws one turn's sub-agents as one
   *  batch card. */
  engineTurn?: string
}

/** Where `clampToolOutput` (wire.ts in store/chat) removed the middle of a tool
 *  payload: the stored string is `head + '\n' + tail`, `at` is the offset of
 *  the tail (right after that newline) and `count` is how many characters were
 *  dropped between the two. Renderers put the localized marker there at view
 *  time, so the store never holds a rendered string and the marker follows a
 *  later language switch. */
export interface ToolPayloadCut {
  at: number
  count: number
}

export interface ToolActivity {
  type: string
  text: string          // tool name (or approval / activity label)
  purpose?: string      // tool purpose
  input?: string        // tool input (commands, file content, etc.)
  output?: string       // tool output (stdout, results, etc.)
  input_cut?: ToolPayloadCut   // set only when `input` was clamped
  output_cut?: ToolPayloadCut  // set only when `output` was clamped
  /** True while `output` holds only a MID-STREAM frame (a shell's streamed
   *  stdout): the call is still running. Cleared by its terminal result. */
  output_partial?: boolean
  output_at?: number    // when `output` last changed; survives remount
  /** The call's turn ended with no result for it (the stall watchdog cancelled
   *  it, its backend died, a Stop left it pending): it reads finished, not
   *  running, though it never returned (`settleUnreturnedToolCalls`). */
  turn_ended?: boolean
  ts: number
  created_at?: number  // when the entry was pushed; a refinement never moves it
  execution_started_at?: number // when execution began (after approval); survives remount
  auto?: boolean        // auto-approved tool call
  approval_id?: string  // pending approval ID
  /** The request a pending approval entry was raised for (types/approvalTarget). */
  approval_target?: ApprovalTarget
  approval_type?: string // 'chat' or 'spawn'
  tool_call_id?: string  // for matching tool results
  rejected?: boolean     // true when approval was rejected
  kind?: string          // ACP tool kind; execute is the legacy shell signal
  is_shell?: boolean     // shell tools can expose an indeterminate live status
  tool_name?: string     // trusted programmatic tool name (_meta.kiro.toolName), when sent
  mcp_server?: string    // MCP server that served the call (_meta.kiro.mcpServerName), when sent
}

/** Parsed content block produced by the block assembler. */
export type BlockType = 'markdown' | 'code' | 'diff' | 'mermaid' | 'excalidraw' | 'widget'
export interface ContentBlock {
  type: BlockType
  content: string
  language?: string
  /** A code fence's info string after its language tag, trimmed (```lang title="x"
   *  gives `title="x"`). Absent when the opening line carries only the tag. */
  info?: string
  complete: boolean
  /** 1-based line in the original raw source where this block starts. */
  startLine?: number
  /** A fence's last 1-based source line: its closing delimiter, or, when it
   *  never closed, its last line. Counted from the parsed lines, since
   *  `content` cannot tell one empty line from none. */
  endLine?: number
  /** Set on a finalized fence whose closing delimiter never appeared. Its
   * content may include the rest of the reply, so it must stay visible. */
  unclosed?: boolean
  /** Artifact slug (widget blocks only) — when present, the widget is
   * already saved as an artifact in the user's library. The dashboard uses
   * this to render the bookmark filled, link the title to /artifacts/<slug>,
   * and treat clicks as un-save rather than save. */
  slug?: string
  /** This markdown block is one paragraph-bounded piece of the trailing
   * markdown block. `from` is that block's startLine and `part` this piece's
   * index, so a piece keeps its React key while lines above it are
   * reclassified. Set while streaming, and after the stream ends in the view
   * that streamed it; never on a message mounted already finished. */
  split?: { from: number; part: number }
}

export interface Notification {
  kind: string; title: string; body: string; ts: string
  acked?: boolean; job_id?: string; task_id?: string; approval_id?: string
  /** On a Task Runner note: the run is paused until the person acts. */
  run_paused?: boolean
  /** On a Task Runner note about a step the run is paused on: that step's index. */
  task_index?: number
  /** On a cron result note: the job's `last_result_ts` for the result the note carries. */
  result_ts?: number
  /** On a cron note: the job is removed after this run, so the note offers Done. */
  one_shot?: boolean
  /** On a cron note delivered while Smart notification was off: the job's script ended
   *  the job, so the bell offers Done once the setting is on. */
  job_ended?: boolean
  /** OS-banner collapse tag the gateway stamps on every delivered note
   *  (`native_notification_tag`). The service worker's Web Push banner carries
   *  the same value, so one event shows one banner. Absent on client-made notes. */
  tag?: string
  /** A coordinator approval's server-issued instance: the id recurs, this
   *  names the one request the row was raised for. */
  approval_instance?: string
  /** On a spawn approval row this tab raised: the sentence the gateway put ahead of
   *  `spawn_run(` (`spawnHoldReason`), drawn whole beside Approve and Reject. */
  approval_reason?: string
  /** Set only on a row this tab made itself: an approval row (the `approval`
   *  frame and the approvals reconcile), or a notice of a failure the page hit.
   *  Client-only: the notification bus drops every underscore-prefixed meta
   *  key, so no stored note carries it. */
  _local?: true
  slot?: string; session_key?: string; slack_link?: string
  /** On a note an app sent through `POST /v1/crew/notifications`: the app name the
   *  owner saw when giving consent. The gateway sets it; the app cannot. */
  crew_api_app?: string
  /** Set on a `send_message` bell note that offers the person choices: it waits
   *  on them, so "Silence chats opened by Bots and scheduled jobs"
   *  keeps it audible. */
  asks_user?: boolean
  /** The stamp of the chat reply the note was cut from (in `slot`), set by the
   *  gateway while Smart notification is on: the wait it mirrors, so the inbox
   *  lists that wait once (`sameWait`, the server's `inbox.same_wait`). */
  reply_ts?: string
  /** The reply it was cut from offered choices (set by the gateway). */
  offers_choices?: boolean
  /** A KAS workflow step's ask this note stands for (set by the gateway): the chat's
   *  own needs-input wait, so the inbox lists it once, as that chat. */
  kas_ask?: string
  /** A Crew Mode crew member's approval: the key of the crew member that waits.
   *  `slot` then names its conductor, whose approval card is the only place it is
   *  decided, so the note offers no Approve or Reject of its own. Client-made. */
  crew_member?: string
  /** A sub-agent's deny-rule override card: only the session's own override
   *  choices answer it, so the note offers no Approve or Reject. Client-made. */
  deny_override?: boolean
  /** What approving covers for the rest of the session (`sessionAllowLabel`). Client-made. */
  session_allow?: string
  /** On a local approval row: the request's soft-confirm row or first-use AWS mark,
   *  each decided only on its chat's own card (`decidedInItsChat`). */
  soft_confirm?: string
  aws_first_use?: string
  /** Transcript identity used to resume a closed slot; the slot name alone may name no history. */
  history_key?: string
  // RFC Phase 3: schema-v2 routing + per-channel settings stamps
  source?: string; channel?: string; priority?: string; silenced?: boolean
  // RFC Phase 4: inline actions, stacking, dashboard-internal deep link
  group_key?: string; url?: string
  actions?: { id: string; label: string; url?: string }[]
  /** Names the note within its source: a later note with the same source and
   *  key replaces it, and `notification_dismiss` removes it. */
  key?: string
  /** Server-stamped on a replacement no more urgent than the note it replaced:
   *  it lands in the bell, but no sound, banner or OS notification announces it. */
  quiet?: boolean
  /** Set by a gateway producer on a note the user need not hear: it keeps its
   *  priority, badge, banner and OS notification, and only plays no sound.
   *  Not `silenced`, which is a muted channel or session. */
  no_sound?: boolean
  /** Server-stamped on a keyed note that replaced an earlier note under the
   *  same source and key; the feed marks the row as edited. */
  replaced?: boolean
  /** How often an app said this unread note, counted by the gateway, and when last.
   *  The note keeps the `ts` it was first heard at. */
  repeats?: number
  repeated_at?: string
  /** The crewmate that published the note, stamped by the gateway from the
   *  publishing session. Persisted rows are untrusted: read it through
   *  `noteMember`, which checks the shape. */
  member?: { slug: string; name: string }
  /** The dashboard copy for a note the gateway wrote (`NotificationPayload.i18n`).
   *  Persisted rows are untrusted: read it through `noteText`. */
  i18n?: { id: string; params?: Record<string, string | number> }
  /** Server-stamped while Smart notification is on: `waiting`
   *  when the note waits on the person (the list Do Not Disturb exempts), `held`
   *  for every other note, which the gateway then delivers as `passive`. Absent
   *  on a note stored while Smart notification was off, and on one DnD or a session mute
   *  silenced. While Smart notification is on, only a `waiting` note is listed anywhere
   *  (`noteShown`). Reserved, so a producer's meta cannot set it. */
  inbox?: 'waiting' | 'held'
  /** On a note delivered while Smart notification was off: it waits on the person, so
   *  the list has it once the setting is on (`noteWaits`). */
  waits?: boolean
  /** A held note's priority from before it was held; with Smart notification off
   *  the note is shown and counted with it again (`restoreHeldPriorities`). */
  held_priority?: string | null
  /** A note the crew's own Do Not Disturb spares, for a hub's Do Not Disturb (backend `inbox.ASKS_NOW_FIELD`). */
  asks_now?: boolean
  /** The Bot whose later notes this note's answer shapes, stamped by the gateway
   *  at delivery while `dashboard.note_feedback` is on. The five fields below
   *  are gateway-set only; persisted rows are untrusted, so read them through
   *  `noteLearnBot`, `noteFeedback`, `noteLearnedRule` and `noteLearnedRuleId`. */
  learn_bot?: string
  /** The machine owner's or an admitted teammate's answer on this note. */
  feedback?: NoteAnswer
  /** The learned rule that shaped this note at delivery. */
  learned_rule?: NoteLearnedRule
  /** The instance of the learned rule that shaped this note at delivery. */
  learned_rule_id?: string
  /** Landed quietly under a `digest` rule; the notification bridge skips it. */
  held?: boolean
}

/** An answer on a note that can teach (`POST /api/notifications/feedback`). */
export type NoteAnswer = 'sooner' | 'later' | 'not_needed'

/** A learned rule: `now` rings a passive note, `digest` lands it quietly,
 *  `silent` silences it. */
export type NoteLearnedRule = 'now' | 'digest' | 'silent'

/** One row from GET /api/notifications/bot-rules: two matching answers on the
 *  notes `from` names made this rule for one Bot and one channel (`source`).
 *  `name` is the Bot's name from the roster, empty when the Bot is gone. */
export interface NotificationBotRule {
  id: string
  bot: string
  name: string
  source: string
  rule: NoteLearnedRule
  since: string
  from: string[]
}

/** One row from GET /api/notifications/channels. */
export interface NotificationChannel {
  channel: string
  source: string
  registered: boolean
  default_priority: string | null
  protected: boolean
  /** `deliver_to` / `deliver_min_priority` are the channel's bridge route:
   *  the chat apps its notes are also sent to, and the lowest priority sent. */
  settings: { muted?: boolean; priority?: string; deliver_to?: string[]; deliver_min_priority?: string }
}

/** The one pending request a control decides, retires or adopts; built and
 *  matched by types/approvalTarget. A coordinator target is bound by the
 *  server-issued `instance` and its owning `slot` ('' when slotless), a native
 *  target by the slot that holds the request and its permission row's `mid`.
 *  `id` is carried for the route and for display only. `scope` is on the target a
 *  button decides when it named what a yes covers for the session (`asNamed`). */
export interface CoordinatorApprovalTarget {
  readonly origin: 'coordinator'
  readonly id: string
  readonly slot: string
  readonly instance: string
  readonly scope?: 'session'
}

export interface NativeApprovalTarget {
  readonly origin: 'native'
  readonly id: string
  readonly slot: string
  readonly mid: string
  readonly scope?: 'session'
}

export type ApprovalTarget = CoordinatorApprovalTarget | NativeApprovalTarget

export interface PendingApproval {
  /** "1" on a deny-rule override, which a plain approve never answers: a form that
   *  cannot send its two allows (`DenyOverrideAction`) offers Reject alone. The
   *  fields below are what the override card draws (`DenyOverrideWarning`). */
  deny_override?: string
  deny_override_rule?: string
  deny_override_family?: string
  deny_override_detail?: string
  deny_override_command?: string
  deny_override_irreversible?: string
  /** The one answer the server takes: every scope a yes covers for the session, or
   *  "1" when a yes covers this one call. Neither set offers both. */
  deny_override_session_only?: string
  deny_override_once_only?: string
  origin?: 'native' | 'coordinator'
  request_mid?: string
  /** A coordinator request's server-issued instance (see types/approvalTarget). */
  request_instance?: string
  tool_purpose?: string
  tool: string
  tool_input: string
  tool_kind: string
  request_id: string
  /** "1" when the slot approve route would honor a `trust` decision for it. */
  trust_grantable?: string
  /** The job-wake hold that kept the chat's Trust or YOLO off this call (ModeSetAsideNote). */
  mode_set_aside?: string
  /** "1" on a first-use AWS card: `tool_input` is the server's own text (the
   *  account and role the request resolved to), so a form shows it beside the
   *  approving choice or offers none. */
  aws_first_use?: string
  /** "1" when the card stays open after its turn goes on without the answer. */
  outlives_turn?: string
  /** Every field of that card's row, for a page that does not hold the row. */
  card?: Record<string, string>
  /** The session's other open requests, oldest first, when it waits on more than
   *  one. Only the first request (this one) carries it. */
  more?: PendingApproval[]
  /** A held irreversible cloud command's catalog row and reason (soft confirm). */
  soft_confirm?: string
  soft_confirm_why?: string
  /** "1" when Kiro's own safety check flagged the call (`SafetyFlagLine`). */
  safety_flagged?: string
  /** With the decision cards preview on: when the request was made, by the gateway's clock,
   *  "1" when one of the chat's own is a shell call, and the tool's trusted name and MCP
   *  server, which its title is not. */
  asked_at?: string
  is_shell?: string
  tool_name?: string
  mcp_server?: string
  /** "1" when `tool_input` is known to be all the call was made with: nothing hidden, nothing left out. */
  input_whole?: string
  /** The picture the Bot drew for this very command, by its id (`commandFaceQuery`). */
  picture?: string
  /** Set when a yes covers more than this call: the CLI and service it covers for the
   *  session (`aws ec2`), or "1" for a kind with no short name. */
  session_allow?: string
}

export interface SubagentInfo {
  id: string; task: string; done: boolean; error?: string; result?: string
  parent?: string
  /** The terminal-state contract for a finished run (`SubagentInfo.outcome`). */
  outcome?: 'completed' | 'failed' | 'stopped'
  agent?: string
  started?: number
  last_tool?: string
  stopped?: boolean
  /** Present when the stop is a person's no on the run's start card. */
  start_rejected?: boolean
  awaiting_approval?: boolean
}

export interface SessionInfo {
  key: string; title?: string; messages: number; created?: string; modified?: number; agent?: string; memory_mode?: 'persistent' | 'incognito' | 'temporary'
  /** Who started it, as an open slot's. Absent on an older gateway. */
  attribution?: SessionAttribution | null
}

/** A paused crew, on the worker list while Pause all stands: the members the
 *  pause stopped (and has not handed back) and when it was pressed. */
export interface CrewPause {
  stopped: string[]
  paused_at: string
  /** The root itself runs again while the pause still holds a worker. */
  root_released?: boolean
}

/** One row of a Crew Mode root's worker list (`GET /api/chat/slots/{root}/crew-workers`). */
export interface CrewWorker {
  key: string
  title: string
  agent: string
  /** `working` while a turn runs, `needs_approval` while one waits on a tool
   *  approval, `asking` while an old question card is open, `idle` otherwise,
   *  `closed` once the tab is gone. */
  status: 'working' | 'idle' | 'needs_approval' | 'asking' | 'closed'
  /** The side panel's group: a tool approval only the person can give, moving,
   *  waiting on its conductor, a last turn that got no reply, not started, finished. */
  group: 'approval' | 'working' | 'with_conductor' | 'interrupted' | 'waiting' | 'done'
  /** ISO time of the worker's last turn or message; "" when it has none yet. */
  last_activity: string
  /** When the session was created, in epoch milliseconds from the session tree;
   *  larger is newer and 0 means unknown (a remote worker, or a session the tree has no record of). */
  created_at?: number
  /** The work-ledger item the worker is bound to, or "" when it is not bound. */
  ledger_item: string
  /** One line on the task: its latest report or title on the ledger, else its
   *  last reply; "" when it has neither yet. */
  summary?: string
  /** What it was given to do: its ledger item's title, "" with no item. Never a
   *  report, which can be about an earlier step. Absent from an older gateway. */
  task?: string
  /** The session that dispatched it: the root itself or another worker. */
  created_by: string
  /** Its direct dispatcher by the lineage the server walks (the parent edge,
   *  `created_by`, the saved creator): the root, a sub-conductor's key, or "". */
  dispatched_by?: string
  /** Whether Pause all stops it: a turn or a background command of its own runs and
   *  it waits on nobody. Absent on a closed or remote worker and from an older gateway. */
  pause_stops?: boolean
  /** Set when remote dispatch placed the worker on another crew: that crew's
   *  display name (else its instance id). Its `key` names no local session, so
   *  the row offers no open, steer or approval. Absent on a local worker. */
  remote_crew?: string
  /** Set on a turn an app woke the Bot in: the app's name. The row opens a
   *  read-only view: the session belongs to the app, and an ended one is gone. */
  woken_by?: string
  /** An ended wake's result: `completed`, `failed`, `cancelled` or `incomplete`. */
  wake_result?: string
}

/** One row of `GET /api/chat/slots/{root}/crew-workers/search`: a session of the
 *  root's own tree, open or closed, whose transcript holds the query. */
export interface CrewWorkerSearchHit {
  /** The session's slot key, which the Sessions tab opens. */
  worker: string
  /** Its transcript's listing key (`dashboard_<worker>`). */
  key: string
  /** Its saved title, redacted. */
  title?: string
  /** A redacted excerpt around the match. */
  snippet?: string
  /** The spans of `snippet` the query matched. */
  marks?: Array<[number, number]>
  /** `meaning` when the row was found by meaning, so `snippet` need not hold the words. */
  match?: string
}

/** One session's recap from records only, no model call
 *  (`GET /api/chat/slots/{root}/crew-workers/{worker}/recap`). Every text field is
 *  "" when the record holds none. */
export interface CrewWorkerRecap {
  key: string
  root: string
  /** The work item's title, else the session's own title. */
  title: string
  ledger_item: string
  /** The worker's latest report: `progress`, `done`, `blocked`, `question`, or "". */
  status: string
  /** Why a `blocked` / `question` report waits: `approval`, `needs_human`, or "". */
  reason: string
  /** The item's state: `open`, `accepted`, `rejected`, `abandoned`, or "". */
  state: string
  /** The latest report's summary. */
  summary: string
  /** The conductor's decision on the item. */
  decision: string
  pr: number | null
  /** An `https://github.com/.../pull/N` link, or "". */
  pr_url: string
  artifacts: Record<string, string>
  /** ISO time of the last report, else of the session's last finished turn. */
  last_update: string
  open_approvals: number
  approvals: { tool: string; requested_at: string }[]
  open_questions: number
  /** With no report: an excerpt of the latest message the Bot sent this session, else "". */
  task: string
  /** ISO time that message was sent, or "". */
  task_at: string
  live: boolean
}

/** One bar on a Crew Mode timeline lane, from recorded transcript rows only. */
export interface CrewTimelineSegment {
  kind: 'turn' | 'tool' | 'waiting'
  start: string
  end: string
  /** `recorded`: a row stamps the end. `next_row`: the end is not stamped, so the
   *  bar stops at the next row the session wrote. `now`: still open. */
  end_bound: 'recorded' | 'next_row' | 'now'
  label: string
}

/** A point on a lane: an error row (`failed`) or a refused tool (`refused`). */
export interface CrewTimelineMark {
  kind: 'failed' | 'refused'
  ts: string
  label: string
}

/** One session's lane: the conductor first, then its workers. */
export interface CrewTimelineLane {
  key: string
  title: string
  agent: string
  model: string
  /** `served`: the backend reported it. `chosen`: the session's own pick.
   *  `default`: the session runs the gateway default (`model` names it, `auto`
   *  when the backend chooses). */
  model_source: 'served' | 'chosen' | 'default'
  role: 'conductor' | 'worker'
  status: CrewWorker['status']
  /** The Workers list's group for this session, by the same server rule. */
  group: CrewWorker['group']
  running: boolean
  waiting: boolean
  segments: CrewTimelineSegment[]
  marks: CrewTimelineMark[]
  credits: number
  first_ts: string
  last_ts: string
  /** Older bars left out to bound the reply; 0 when every bar is here. */
  dropped_segments: number
  /** A closed worker's lane only: false when its saved transcript cannot be read,
   *  so it has no bars to draw. */
  record?: boolean
}

/** A dispatch: the sender's `session_send` call to the worker's seed row. */
export interface CrewTimelineHandoff {
  from: string
  to: string
  start: string
  end: string
}

/** `GET /api/chat/slots/{root}/crew-timeline`. */
export interface CrewTimeline {
  root: string
  now: string
  live: boolean
  started: string
  ended: string
  elapsed_ms: number
  credits: number
  lanes: CrewTimelineLane[]
  handoffs: CrewTimelineHandoff[]
  /** What the transcript does not record, so the view does not draw it. */
  gaps: string[]
}
