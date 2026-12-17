import type { ChatMessage } from '../../types'

/**
 * The tags of the KAS project-hooks notice, mirroring `PROJECT_HOOKS_NOTICE_*` in
 * `src/kiro_crew/dashboard/chat_turn/turn_spec_hooks.py`. `off` offers Turn on;
 * `on` (the owner turned them on in Crew), `kiro_cli` (they run because kiro-cli
 * trusts the folder) and `blocked` (on, but a hook file could not be read, so the
 * folder's tool calls are refused) offer Turn off. Kept apart from the component so the renderer
 * table can match the row without loading the component (it is lazy-loaded).
 */
const SPEC_HOOKS_KIND = 'spec_hooks'
const STATES = new Set(['off', 'on', 'kiro_cli', 'blocked'])

export type ProjectHooksMeta = {
  kind?: unknown
  project_hooks?: unknown
  project_hooks_folder?: unknown
  /** Which part of the folder's choice the card reads back: `harness` for the
   *  opencode / MiMo project-config row, `claude` for a folder's own Claude Code
   *  settings files, otherwise the KAS folder-hooks default. */
  project_hooks_tier?: unknown
  /** The one gated harness (`opencode` / `mimocode`) a harness-tier row speaks for,
   *  so its read-back reports that backend alone when a folder holds both. */
  project_hooks_backend?: unknown
  /** The digest of the config this card showed, sent back on Turn on so a mid-air edit
   *  re-asks instead of being approved unseen. */
  project_hooks_digest?: unknown
  /** Non-empty when the config cannot be vouched for at all: the card shows the reason
   *  and omits Turn on. */
  project_hooks_blocked?: unknown
  project_hooks_commands?: unknown
  /** The gateway's own notice text for the state a successful click leads to. */
  project_hooks_saved_text?: unknown
  /** The gateway's own text for the blocked state, which the card shows once the gateway reports it. */
  project_hooks_blocked_text?: unknown
  /** On a blocked row: the gateway's own text for when its files read again and the hooks run. */
  project_hooks_on_text?: unknown
  /** The chat the row is drawn in; the card's click names it back to the gateway. */
  project_hooks_chat?: unknown
  /** The block is Kiro Crew's own record of choices: the card offers no click. */
  project_hooks_record_blocked?: unknown
  /** The row for that block, naming the record to delete; for an older card's read-back. */
  project_hooks_record_text?: unknown
  /** The folder's hooks as they were when the row was drawn; Turn on sends it back. */
  project_hooks_fingerprint?: unknown
  /** On the Claude row: the settings digests it showed, sent back with Turn on. */
  project_hooks_claude_prints?: unknown
}

/** The tier a row's card reads back and writes: `claude` or `harness` only when the
 *  row says so, else `kas`. */
export function projectHooksTier(meta: ProjectHooksMeta): 'kas' | 'claude' | 'harness' {
  if (meta.project_hooks_tier === 'claude') return 'claude'
  return meta.project_hooks_tier === 'harness' ? 'harness' : 'kas'
}

/** The digests a Claude row showed; `{}` for a row drawn without them, which the
 *  gateway then refuses unless the folder has no settings file at all. */
export function projectHooksClaudePrints(meta: ProjectHooksMeta): Record<string, string> {
  const raw = meta.project_hooks_claude_prints
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return {}
  return Object.fromEntries(
    Object.entries(raw as Record<string, unknown>).filter(
      (e): e is [string, string] => typeof e[1] === 'string',
    ),
  )
}

/** The project-hooks notice row, matched on its tags and never on its words. */
export function isProjectHooksNotice(m: ChatMessage): boolean {
  if (m.role !== 'notice') return false
  const meta = m.meta as ProjectHooksMeta | undefined
  return (
    meta?.kind === SPEC_HOOKS_KIND &&
    typeof meta.project_hooks === 'string' &&
    STATES.has(meta.project_hooks) &&
    typeof meta.project_hooks_folder === 'string' &&
    meta.project_hooks_folder.length > 0
  )
}

/** The row's hooks: each event in plain words (`when`, the gateway's) and its
 *  command, keeping only well-formed entries. */
export function projectHookCommands(meta: ProjectHooksMeta): { when: string; command: string }[] {
  const raw = meta.project_hooks_commands
  if (!Array.isArray(raw)) return []
  return raw.flatMap((h) =>
    h && typeof h === 'object' && typeof h.command === 'string'
      ? [{ when: typeof h.when === 'string' ? h.when : String(h.event ?? ''), command: h.command }]
      : [],
  )
}

/**
 * A row's live-card identity: folder, the part of the choice it reads back, and (for a
 * harness row) the one backend it speaks for. Two cards in the same folder are
 * independent when any of the three differ, so each keeps its own live row and its own
 * Turn off: the KAS folder-hooks card, the Claude settings card and the opencode / MiMo
 * project-config card, and opencode's card and MiMo's card, do not displace each other. An absent tier is the
 * KAS default -- exactly what every pre-harness row is -- and only a harness row carries
 * a backend.
 */
function projectHooksRowIdentity(meta: ProjectHooksMeta | undefined): string {
  const folder = typeof meta?.project_hooks_folder === 'string' ? meta.project_hooks_folder : ''
  const tier = meta ? projectHooksTier(meta) : 'kas'
  const backend =
    tier === 'harness' && typeof meta?.project_hooks_backend === 'string'
      ? meta.project_hooks_backend
      : ''
  // Joined on NUL, a byte no folder path, tier or backend can contain, so the key is
  // an internal identity and never a user-visible string.
  return [folder, tier, backend].join(String.fromCharCode(0))
}

/**
 * Whether *m* is the newest project-hooks row for its (folder, tier, backend) in the
 * chat whose rows are *messages*. Only that row is live (reads the folder back, offers
 * Turn on / Turn off, raises the blocked alert); every older row of the same identity is
 * plain history of what the chat said then. Per identity, as the gateway adds rows per
 * folder: a chat that moves to another folder and back keeps its first folder's live
 * row, and the folder's KAS, Claude and harness cards each stay live on their own.
 */
export function isNewestProjectHooksRow(m: ChatMessage, messages: readonly ChatMessage[]): boolean {
  const identity = projectHooksRowIdentity(m.meta as ProjectHooksMeta | undefined)
  for (let i = messages.length - 1; i >= 0; i--) {
    const row = messages[i]
    if (!isProjectHooksNotice(row)) continue
    if (projectHooksRowIdentity(row.meta as ProjectHooksMeta) !== identity) continue
    return row === m || (row.ts !== undefined && row.ts === m.ts && row.content === m.content)
  }
  return true
}
