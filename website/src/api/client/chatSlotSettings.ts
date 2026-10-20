/**
 * What a chat slot runs on: the model, effort-level and slash-command
 * catalogs, selection capabilities, and a slot's agent, model, reasoning
 * effort, auto-compact threshold, workspace, project and in-place reload.
 */

import { withDeadline } from '../../lib/withDeadline'
import { asFrontRead } from '../readGate'
import { isLookPreviewFrame } from '../../utils/lookPreview'
import { lookPreviewSlotEnvironment } from '../../utils/lookPreviewFixtures'
import type { ClientTransport } from './transport'
import type {
  RemoteDirListing,
  RemoteEnvironmentHealth,
  RemoteFileContent,
  RemoteGitResult,
  SessionEnvironmentsCheck,
  SessionEnvironmentWorkspace,
  SlotEnvironment,
} from '../client'

/** Deadline for `api.slashCommands`. Same value as the `$`-menu's
 *  `SKILLS_TIMEOUT_MS` (`./skills`), for the same reason and against the same
 *  gateway: both menus are composer affordances whose fetch blocks Enter while
 *  it is unsettled, so a divergent bound here would only be a second number to
 *  explain. Rationale in the CR description. */
export const SLASH_COMMANDS_TIMEOUT_MS = 15_000

/** One bulk title run as `GET /api/chat/generate-titles` reports it. */
export interface BulkTitleRun {
  id: number
  total: number
  done: number
  retitled: number
  unchanged: number
  failed: number
  failed_sessions: { key: string; title: string }[]
  finished: boolean
}

/** A session's turn time limit as `/api/chat/slots/{slot}/turn-timeout` reports it. */
export interface SlotTurnTimeout {
  secs: number | null
  global_secs: number
  min: number
  max: number
}

/** One row of `GET /api/chat/slots/{slot}/steering`. `reaches` is `harness` or
 *  `briefing` where another loader decides by its own rules. */
export interface ChatSteeringFile {
  name: string
  path: string
  source: 'global' | 'project' | 'folder' | 'agent'
  /** `unknown` for a linked file the listing could not read. */
  applies: 'always' | 'manual' | 'auto' | 'fileMatch' | 'unknown'
  reaches: 'yes' | 'no' | 'harness' | 'briefing'
  reason: string
  /** `on`/`off` where Crew writes the file's text, so this chat can switch it off;
   *  `unavailable` where the harness loads it natively; `none` where nothing sends it. */
  switch?: 'on' | 'off' | 'unavailable' | 'none'
}

/** What `GET /api/chat/slots/{slot}/steering` answers. */
export interface ChatSteering {
  provider: string
  files: ChatSteeringFile[]
}

/** A chat's "Use workflows" option (Kiro Agent's `workflowLaunch`), as
 *  `selection-capabilities` and the `workflow-launch` write carry it. `value` is
 *  the chat's live session's value, or, before the chat has a session, the value
 *  its first session will be set to. Each option is a value id with the agent's
 *  own name for it, which only a live session knows. */
export interface SlotWorkflowLaunch {
  value: string
  options: { value: string; name?: string }[]
}

/** What `GET /api/chat/slots/follow-default` answers. */
export interface FollowDefaultCount {
  count: number
  digest: string
  default_model: string
  models: { model: string; count: number }[]
  titles: string[]
}

export function createChatSlotSettingsEndpoints({ get, post, put, j, jfetch: fetch, jSlotEnvironment }: ClientTransport) {
  const selection = {
    /** The configured backend's model list, or `backend`'s own (config spelling: `kiro`, `claude`, ...). */
    models: (backend?: string) =>
      fetch(backend === undefined ? '/api/models' : '/api/models?backend=' + encodeURIComponent(backend)).then(j),
    /** One harness's own model list (`?backend=` in the config spelling: `kiro`,
     *  `kas`, `claude`, ...), for a picker that pins a crewmate to that harness. */
    harnessModels: (backend: string) =>
      fetch('/api/models?backend=' + encodeURIComponent(backend)).then(j) as Promise<
        { model_name: string; display_name?: string; description?: string }[]
      >,
    chatSlotSelectionCapabilities: (slot: string, signal?: AbortSignal) =>
      fetch('/api/chat/slots/' + encodeURIComponent(slot) + '/selection-capabilities', signal ? { signal } : undefined).then(j) as Promise<{
        known: boolean
        backend?: string
        /** `null` before a session reports, where only a live session on its harness can say. */
        effort_supported?: boolean | null
        effort_levels?: string[]
        /** The slot's level when this model does not offer it, so the session runs
         *  another one; present only then. The slot keeps it for a model that does. */
        effort_unapplied?: string
        /** The level the session runs instead (`''`: the model's own, which has no
         *  name); present only beside `effort_unapplied`. */
        effort_running?: string
        /** `true` when that pair was checked for the level a slot with no pick
         *  inherits; absent for a pair checked for the slot's own pick. */
        effort_inherited?: boolean
        /** The level Default runs when the harness chose it itself (Claude Code's own
         *  settings); absent when it chose none, so the model decides. */
        effort_harness_default?: string
        model_effort_pair_ids?: boolean
        /** Present when this session's harness lists other models than the configured backend. */
        models_backend?: string
        /** The session's ultracode switch; present only while its harness advertises one. */
        ultracode?: boolean
        /** The session's Fast mode switch; present only while its harness advertises one. */
        fast?: boolean
        /** Why that switch cannot be turned on, in the harness's own words (`""` when
         *  it gives none); present only while it reads off and something blocks it. */
        fast_unavailable?: string
        /** `true` while the Claude Code session runs in auto mode, where Claude Code
         *  approves tool calls on its own; `false` once turned off in this chat, until
         *  its session restarts; absent otherwise. */
        auto_mode?: boolean
        /** The KAS session's approve-for-me (KAS approves tool calls on its own);
         *  present only while the session offers it. */
        approve_for_me?: boolean
        pin_row?: { pin: string; row: string }
        /** The chat's "Use workflows" option; present only while the chat offers one,
         *  a chat with no session yet included. */
        workflow_launch?: SlotWorkflowLaunch
      }>,
    /** The steering files this chat receives, read-only (`handlers/chat_steering.py`). */
    chatSlotSteering: (slot: string, signal?: AbortSignal) =>
      fetch('/api/chat/slots/' + encodeURIComponent(slot) + '/steering', signal ? { signal } : undefined).then(j) as Promise<ChatSteering>,
    /** Switch one row's file off (or back on) for this chat; answers the list as it now reads. */
    chatSlotSteeringSwitch: (slot: string, path: string, off: boolean) =>
      put('/api/chat/slots/' + encodeURIComponent(slot) + '/steering', { path, off }).then(j) as Promise<ChatSteering>,
    effortLevels: (slot?: string) =>
      fetch('/api/effort-levels' + (slot ? '?slot=' + encodeURIComponent(slot) : '')).then(j) as Promise<string[]>,
    // Bounded HERE, not per initiator: react-query dedupes on the key, so the
    // weakest initiator would otherwise decide whether the promise is bounded.
    /** `slot` adds what that chat's own session advertised (claude's project
     *  and user commands and skills). */
    // Ahead of the background re-reads at the read gate: the `/` menu holds Enter until it lands.
    slashCommands: (signal?: AbortSignal, slot?: string) =>
      asFrontRead(() => withDeadline(SLASH_COMMANDS_TIMEOUT_MS, signal, s =>
        fetch('/api/slash-commands' + (slot ? '?slot=' + encodeURIComponent(slot) : ''), { signal: s }).then(j))),
    /** `kind` names the namespace the user picked from. Omitted, the backend
     *  keeps its legacy name-first resolution; stated, a same-name template and
     *  member are told apart and an unresolvable choice is refused (409) rather
     *  than answered by the default agent. `announce` asks the gateway to
     *  append the "Switched to agent" transcript line, as the typed `/agent`
     *  command does; the picker leaves it off. */
    chatSlotAgent: (slot: string, agent: string, kind?: 'member' | 'template', opts?: { announce?: boolean }) =>
      post('/api/chat/slots/' + encodeURIComponent(slot) + '/agent', {
        agent,
        ...(kind ? { agent_kind: kind } : {}),
        ...(opts?.announce ? { announce: true } : {}),
      }).then(j) as Promise<{ ok?: boolean; agent?: string; agent_kind?: 'member' | 'template' | ''; workspace?: string }>,
    /** `deferred: true` when a response was running: the pick is committed and
     *  applies from the next message; the running reply keeps its model. */
    chatSlotModel: (slot: string, model: string) =>
      post('/api/chat/slots/' + encodeURIComponent(slot) + '/model', { model }).then(j) as Promise<{ ok?: boolean; model?: string; deferred?: boolean }>,
    /** This slot's auto-compact threshold override (null = follows a default:
     *  `agent_pct` when the session's agent declares one, else `global_pct`).
     *  `harness_managed` names the backend when the session compacts on its
     *  own (KAS); there the global threshold is left to the backend, and an
     *  override or agent default compacts sooner.
     *  `manual_compact_unsupported` names the backend when the session takes
     *  no manual `/compact`; null where the command compacts. */
    chatSlotAutocompact: (slot: string, signal?: AbortSignal) =>
      fetch('/api/chat/slots/' + encodeURIComponent(slot) + '/autocompact', signal ? { signal } : undefined).then(j) as Promise<{ pct: number | null; global_pct: number; agent_pct?: number | null; agent?: string | null; harness_managed?: string | null; manual_compact_unsupported?: string | null; min: number; max: number }>,
    /** Set (number) or clear (null) this slot's auto-compact threshold override. */
    setChatSlotAutocompact: (slot: string, pct: number | null) =>
      post('/api/chat/slots/' + encodeURIComponent(slot) + '/autocompact', { pct }).then(j) as Promise<{ ok?: boolean; pct: number | null; global_pct: number; agent_pct?: number | null; agent?: string | null }>,
    /** This slot's own turn time limit in seconds (null = follows the global
     *  `agent.chat_turn_timeout_secs`, reported as `global_secs`). */
    chatSlotTurnTimeout: (slot: string, signal?: AbortSignal) =>
      fetch('/api/chat/slots/' + encodeURIComponent(slot) + '/turn-timeout', signal ? { signal } : undefined).then(j) as Promise<SlotTurnTimeout>,
    /** Give this slot its own turn time limit (whole seconds), or null to follow the global. */
    setChatSlotTurnTimeout: (slot: string, secs: number | null) =>
      post('/api/chat/slots/' + encodeURIComponent(slot) + '/turn-timeout', { secs }).then(j) as Promise<SlotTurnTimeout & { ok?: boolean }>,
    /** `reasoning_effort` undefined leaves every session's effort alone; a level
     *  sets it, and `''` is refused (400). `effort_deferred` names the switched
     *  sessions that keep their current effort until they next start. */
    chatSlotsModel: (model: string, skip_running: boolean, reasoning_effort?: string) =>
      post('/api/chat/slots/model', { model, skip_running, ...(reasoning_effort === undefined ? {} : { reasoning_effort }) }).then(j) as Promise<{ ok: boolean; model: string; switched: string[]; skipped_running: string[]; unchanged: string[]; failed: string[]; effort_deferred?: string[] }>,
    /** How many chats a person started keep a model of their own, and a digest of
     *  exactly that set for `chatSlotsFollowDefault` to confirm. Changes nothing.
     *  Also what the confirm names: the saved Default Model (`''` on Auto), how
     *  many counted chats keep each model (most first), and the redacted titles of
     *  the first five counted chats (`''` when untitled). */
    chatSlotsFollowDefaultCount: () =>
      fetch('/api/chat/slots/follow-default').then(j) as Promise<FollowDefaultCount>,
    /** Clear the kept model on the chats the count's `digest` names, so each
     *  follows the default again. 409 `chats_changed` (nothing changed) when that
     *  set has moved since the count. */
    chatSlotsFollowDefault: (digest: string) =>
      post('/api/chat/slots/follow-default', { digest }).then(j) as Promise<{ ok: boolean; changed: number }>,
    chatSlotsGenerateTitles: ({ includeRenamed, dryRun }: { includeRenamed: boolean; dryRun: boolean }) =>
      post('/api/chat/generate-titles', { include_renamed: includeRenamed, dry_run: dryRun }).then(j) as Promise<{ ok: boolean; dry_run: boolean; run_id: number | null; queued: string[]; skipped_running: string[]; skipped_renamed: string[]; skipped_recent: string[]; skipped_empty: string[]; renamed: number }>,
    chatSlotsGenerateTitlesStatus: () =>
      fetch('/api/chat/generate-titles').then(j) as Promise<{ ok: boolean; run: BulkTitleRun | null }>,
    chatSlotReasoningEffort: (slot: string, reasoning_effort: string) =>
      post('/api/chat/slots/' + encodeURIComponent(slot) + '/reasoning-effort', { reasoning_effort }).then(j) as Promise<{ ok?: boolean; reasoning_effort?: string; model?: string; deferred?: boolean }>,
    /** Turn the KAS session's approve-for-me on or off; answers the value it reads back.
     *  Turning it on also puts the slot back to Normal first. */
    chatSlotApproveForMe: (slot: string, enabled: boolean) =>
      post('/api/chat/slots/' + encodeURIComponent(slot) + '/approve-for-me', { enabled }).then(j) as Promise<{ ok: boolean; approve_for_me: boolean }>,
    /** Turn the live session's ultracode switch on or off; answers the value it reads back. */
    chatSlotUltracode: (slot: string, enabled: boolean) =>
      post('/api/chat/slots/' + encodeURIComponent(slot) + '/ultracode', { enabled }).then(j) as Promise<{ ok: boolean; ultracode: boolean }>,
    /** Turn the live session's Fast mode switch on or off; answers the value it reads back. */
    chatSlotFastMode: (slot: string, enabled: boolean) =>
      post('/api/chat/slots/' + encodeURIComponent(slot) + '/fast', { enabled }).then(j) as Promise<{ ok: boolean; fast: boolean }>,
    /** Move the live session out of Claude Code's auto mode; only off is offered.
     *  Answers `auto_mode: false` once the session has left it. */
    chatSlotLeaveAutoMode: (slot: string) =>
      post('/api/chat/slots/' + encodeURIComponent(slot) + '/auto-mode', { enabled: false }).then(j) as Promise<{ ok: boolean; auto_mode: boolean }>,
    /** Set this chat's "Use workflows" value (a value id the chat offers). Answers the
     *  option as it now reads, the agent's read-back for a live session; no
     *  `workflow_launch` when the agent's reply dropped the option. `not_saved: true`:
     *  the live session took the value and this chat keeps it, but it could not be saved
     *  as the value new chats start on. */
    chatSlotWorkflowLaunch: (slot: string, value: string) =>
      post('/api/chat/slots/' + encodeURIComponent(slot) + '/workflow-launch', { value }).then(j) as Promise<{ ok: boolean; workflow_launch?: SlotWorkflowLaunch; not_saved?: boolean }>,
    /** Which Session Environment this slot's session runs on (`profile: null` =
     *  this machine) plus the configured profiles to choose from. Owner-only. */
    chatSlotEnvironment: (slot: string, signal?: AbortSignal) =>
      isLookPreviewFrame() ? Promise.resolve(lookPreviewSlotEnvironment()) : get('/api/chat/slots/' + encodeURIComponent(slot) + '/environment', undefined, signal).then(jSlotEnvironment) as Promise<SlotEnvironment>,
    /** Read-only view of a REMOTE session's workspace: list a directory or read a
     *  file, relative to the profile's working directory. Owner-only. */
    chatSlotEnvironmentList: (slot: string, path: string, signal?: AbortSignal) =>
      get('/api/chat/slots/' + encodeURIComponent(slot) + '/environment/browse?op=list&path=' + encodeURIComponent(path), undefined, signal).then(j) as Promise<RemoteDirListing>,
    chatSlotEnvironmentRead: (slot: string, path: string, signal?: AbortSignal) =>
      get('/api/chat/slots/' + encodeURIComponent(slot) + '/environment/browse?op=read&path=' + encodeURIComponent(path), undefined, signal).then(j) as Promise<RemoteFileContent>,
    /** State and machine metrics of a remote session's workspace (never starts it). */
    chatSlotEnvironmentHealth: (slot: string, signal?: AbortSignal) =>
      get('/api/chat/slots/' + encodeURIComponent(slot) + '/environment/health', undefined, signal).then(j) as Promise<RemoteEnvironmentHealth>,
    /** Read-only git view of a remote session's workspace root. `from` is a
     *  renamed file's old path, so its diff reads the HEAD side there. */
    chatSlotEnvironmentGit: (slot: string, op: 'git_status' | 'git_log' | 'git_diff', path = '.', from?: string, signal?: AbortSignal) =>
      get('/api/chat/slots/' + encodeURIComponent(slot) + '/environment/browse?op=' + op + '&path=' + encodeURIComponent(path) + (from ? '&from=' + encodeURIComponent(from) : ''), undefined, signal).then(j) as Promise<RemoteGitResult>,
    /** Read-only readiness check: Coder sign-in, each profile's template, git logins. */
    sessionEnvironmentsCheck: () =>
      post('/api/session-environments/check').then(j) as Promise<SessionEnvironmentsCheck>,
    sessionEnvironmentsWorkspaces: () =>
      get('/api/session-environments/workspaces').then(j) as Promise<{ workspaces: SessionEnvironmentWorkspace[] }>,
    /** Templates the saved Coder deployment offers; `error` when unreadable. Owner-only. */
    sessionEnvironmentsTemplates: () =>
      get('/api/session-environments/templates').then(j) as Promise<{ templates: string[]; error?: string }>,
    /** Save a remote file. `expected` is the text the editor opened; a file that
     *  changed since answers 409 `file_changed` instead of being overwritten.
     *  `workdir` is the profile's working folder the edit was made under; once the
     *  profile points elsewhere the save answers 409 `root_changed`. */
    chatSlotEnvironmentWrite: (slot: string, path: string, content: string, expected?: string, workdir?: string) =>
      put('/api/chat/slots/' + encodeURIComponent(slot) + '/environment/file', { path, content, ...(expected !== undefined ? { expected } : {}), ...(workdir !== undefined ? { workdir } : {}) }).then(j) as Promise<{ ok: boolean; path: string }>,
    /** Bind (or, with `null`, unbind) the slot's session to a profile. Applies at
     *  the session's next start; an idle runtime is reset so it cannot linger. */
    setChatSlotEnvironment: (slot: string, profile: string | null) =>
      put('/api/chat/slots/' + encodeURIComponent(slot) + '/environment', { profile }).then(j) as Promise<{ profile: string | null; applies: string }>,
    chatSlotWorkspace: (slot: string, workspace: string) =>
      post('/api/chat/slots/' + encodeURIComponent(slot) + '/workspace', { workspace }).then(j),
    // Relaunch the slot's agent process in place (fresh agent spec, env, and MCP
    // servers; conversation preserved). 409 while a turn is in flight.
    chatSlotReload: (slot: string) =>
      post('/api/chat/slots/' + encodeURIComponent(slot) + '/reload', {}).then(j) as Promise<{ ok?: boolean; error?: string }>,
    chatSlotProject: (slot: string, project: string) =>
      post('/api/chat/slots/' + encodeURIComponent(slot) + '/project', { project }).then(j) as Promise<{ ok?: boolean; project?: string }>,
  }

  return { selection }
}
