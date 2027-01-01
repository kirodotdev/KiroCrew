import { useCallback, useMemo, useSyncExternalStore } from 'react'
import type { Artifact } from '../types'
import type { PartialCause } from '../utils/fileReadQuery'
import { i18nT } from '../i18n/t'
import { safeSetItem } from '../utils/safeStorage'
import { secureRandomId } from '../utils/secureId'
import { createTerminalHydrateRuling } from '../utils/terminalHydrateRuling'
import {
  isEditionPanelTabKind,
  isPanelTabKind,
  panelTabDescriptor,
  pinnedEditionPanelTabs,
  type PanelTabDescriptor,
} from './panelTabRegistry'
import { pathBasename, stripTrailingSeparators, uploadDisplayName } from '../utils/pathBasename'
import { normalizeWindowsPath } from '../utils/fileTokens'
import { FILE_DIFF_PAGED_QUERY_FAMILIES } from '../components/largeDiff/fileDiffQueries'
import { setUnloadGuard } from '../lib/unloadGuard'

/** A file tab's identity. A Windows path is folded to one spelling first, so
 *  `C:\p\a.ts`, `C:\p/a.ts` and `C:/p/a.ts` (a chat chip, the Files tree and
 *  git each spell one file differently) name ONE tab, as the composer's
 *  attachment list already treats them (`addPendingFile`). A POSIX path, where
 *  `\` is a legal filename character, is used as given. */
export function fileTabId(path: string): string {
  return `file:${normalizeWindowsPath(path)}`
}

/** Singleton "view" tabs (opened from the + menu, one instance each). */
export type ViewKind = 'changes' | 'issues' | 'links' | 'files' | 'artifacts' | 'subagents' | 'workflows' | 'logs' | 'crewlog' | 'context' | 'side' | 'browser' | 'git' | 'summary' | 'pins' | 'pinned-memory' | 'command-center' | 'workers' | 'background'
/** All tab kinds: singleton views + on-demand document/terminal tabs. */
/** `app` hosts an MCP App (a sandboxed iframe with a live JSON-RPC bridge).
 *  It is deliberately a TabKind and NOT a ViewKind: SidePanel unmounts
 *  category views on tab switch (`if (!isActive) return null`), which would
 *  reload the app's iframe and destroy whatever the user has drawn. */
// The `app:${string}` arm admits an app-contributed body-owning tab (kind
// `app:<appName>:<id>` from `panelTabRegistry`) WITHOUT widening `ViewKind` — so
// the exhaustive `Record<ViewKind, …>` tables (VIEW_TITLE_KEY, the + menu
// label/desc maps) keep their compile-time "a view without a label is an error"
// guarantee. A template-literal member (not `(string & {})`) also keeps every
// built-in literal REQUIRED in mapped types and preserves `tab.kind === 'termnal'`
// typo errors; `KIND_ICON` is keyed by the non-app arms and app tabs fall back to
// the descriptor's own icon.
// `wtdiff` is the WORKING-TREE diff of a file, as its OWN tab — distinct from a
// `file` tab (keyed `file:<path>`, flips between file and diff via an in-tab
// toggle) and from the turn-snapshot `diff` tab (keyed `diff:<path>`, a
// before/after pair captured from a chat file-change chip). Opening a file's
// git diff from the Changed rail / Git view mints a `wtdiff:<path>` tab that
// coexists with the plain `file:<path>` tab instead of flipping it, matching
// VS Code / GitHub / GitLab, where a file view and its diff are independent
// tabs (#9695). Unlike the `diff` snapshot, a `wtdiff` tab is PERSISTED and
// self-hydrates on reload: its body is the file re-read from disk and its diff
// is the CURRENT working tree, both faithfully re-fetchable — the exact thing a
// snapshot cannot promise. Rendered through the same `MarkdownPanel` path as a
// `file` tab (the working-tree diff IS that panel in diff mode), opened in diff
// mode.
export type TabKind = ViewKind | 'file' | 'diff' | 'wtdiff' | 'artifact' | 'terminal' | 'folder' | 'app' | `app:${string}`

/** The PERMANENT pinned block: these views are ALWAYS present — pinned to the
 *  front, non-closable, and absent from the + menu — regardless of whether they
 *  currently have content. Order here = the default strip order; a drag
 *  among them stores the person's own (`pages/chat/pinnedViewOrder.ts`).
 *
 *  `syncPinned` below is PARAMETERISED and would drop a view left out of the set
 *  it is handed, so the FUNCTION reads as content-gated on its own. It is not:
 *  the one production caller — `usePinnedViews`'s `syncPinned(order, …)`,
 *  unconditional in an effect keyed only on the callback, the dragged order and
 *  Pin Summary — always passes this whole list (in the person's order, which
 *  `resolvePinnedViewOrder` keeps complete), so no pinned view is ever removed. Pin Summary
 *  only adds Summary ahead of the block. Pinned at the render level by
 *  `sidePanelPinnedAlwaysPresent.test.tsx`. A host that cannot feed a pinned
 *  view (`SidePanel.hiddenViews`, the Members page and `changes`) hides it at
 *  RENDER time and leaves the bucket alone.
 *
 *  `issues` is deliberately NOT pinned: most sessions never mention an issue,
 *  so a permanent Issues tab would be an always-empty tab for the majority.
 *  It is opened on demand (from the + menu, or automatically by ChatPage when
 *  an issue url is first seen). `links` is unpinned for the same reason — a
 *  session that referenced no URL would otherwise carry an empty tab.
 *
 *  `pins` is NOT pinned either, and for a stronger reason than emptiness: this
 *  block is prime real estate — always visible, non-closable, ahead of every
 *  dynamic tab — and pins are not important enough to hold a slot in it. Pins
 *  follows the Issues shape exactly: the + menu, or opened automatically by
 *  ChatPage on a session's FIRST pin. A session pinned before the tab existed
 *  reaches it through the + menu, the same zero option Issues gives pre-existing
 *  issue links; that is what keeps this free of any reveal-claim mechanism. */
export const PINNED_VIEWS: ViewKind[] = ['changes', 'artifacts', 'files']

/** Where each singleton view gets its data — the fact a NON-chat host needs to
 *  decide whether it can offer the view at all.
 *
 *  `slot`: the view reads the slot itself (its artifacts, sub-agents, workflow
 *  runs, git state, project files, a side chat, a browser, a summary of the
 *  session…) and works for any host that owns a live slot.
 *  `chat-transcript`: the view is fed by indexes ChatPage builds over the
 *  transcript it renders — the pull-request / issue / link extraction and the
 *  pins query — and has NO data on a host that does not run those. Such a
 *  host must withhold it (`SidePanel.hiddenViews`), or the view renders an
 *  affirmative "none" that is false.
 *
 *  EXHAUSTIVE on purpose (`Record<ViewKind, …>`): adding a `ViewKind` without
 *  classifying it is a type error, so a new transcript-fed view cannot slip
 *  onto the Members page unfed — the default is not "offered", it is "decide". */
export const VIEW_DATA_SOURCE: Record<ViewKind, 'slot' | 'chat-transcript'> = {
  'command-center': 'slot',
  workers: 'slot',
  changes: 'chat-transcript',
  issues: 'chat-transcript',
  links: 'chat-transcript',
  pins: 'chat-transcript',
  // Its own per-slot read (`PinnedMemoryTab`).
  'pinned-memory': 'slot',
  files: 'slot',
  artifacts: 'slot',
  subagents: 'slot',
  // Its own per-slot read (`BackgroundTasksPanel`).
  background: 'slot',
  workflows: 'slot',
  logs: 'slot',
  crewlog: 'slot',
  context: 'slot',
  side: 'slot',
  browser: 'slot',
  git: 'slot',
  summary: 'slot',
}

/** The views a host without ChatPage's transcript indexes cannot feed. */
export const CHAT_TRANSCRIPT_VIEWS: readonly ViewKind[] = (Object.keys(VIEW_DATA_SOURCE) as ViewKind[])
  .filter(k => VIEW_DATA_SOURCE[k] === 'chat-transcript')

export interface PanelTab {
  id: string
  kind: TabKind
  title: string
  /** Origin chat slot — comment submission routes to the session the tab was
   *  opened from, not whatever session is active later. */
  slot?: string | null
  // ── document fields ──
  path?: string
  content?: string
  /** The on-disk bytes this buffer was last known to match — the dirty
   *  baseline. `openFile` compares the live buffer against it to tell "the
   *  user edited this tab" from "the file changed on disk", and only the
   *  former survives a re-open of the same path; a successful save and every
   *  disk-originated refresh (cold-tab hydration, file watch, panel Refresh,
   *  error placeholder) restamp it. TRANSIENT — stripped in `serializeBucket`
   *  alongside the body it mirrors, so persistence stays metadata-only and a
   *  restored tab is dirty-by-default until hydration re-establishes both. */
  savedContent?: string
  /** The read said this file is not text (`/api/file-read` answered its
   *  `binary` envelope), so the body renders a download/reveal card instead of
   *  a decoded buffer. TRANSIENT — stripped in `serializeBucket` alongside the
   *  `content` whose absence it explains, and re-established by the same
   *  hydration read that refills the buffer. */
  binary?: boolean
  /** Why the read that filled this buffer did not hand over the whole file
   *  (`partialReadCause`), `false` or absent when it did. Owned HERE, not
   *  derived from the body, so it survives a panel remount and a file deleted
   *  meanwhile is offered for download as the partial copy it is, never under
   *  the file's own name as if whole.
   *  TRANSIENT like `binary`: stripped in `serializeBucket`, re-established by
   *  the hydration read that refills the buffer, and moved by every
   *  disk-originated refresh alongside `content`. */
  partial?: PartialCause | false
  /** The buffer is the host's "file not found" sentence, seeded because the
   *  read answered 404, not a copy of the file. Carried as a flag because the
   *  sentence is localized: a language switch repaints the tab without
   *  re-seeding it. TRANSIENT like `binary`; set by the read that seeds the
   *  sentence, cleared by an edit and by any read that lands a body. */
  placeholder?: boolean
  original?: string
  modified?: string
  /** A `diff` tab of a chat edit held as stored whole sides (past the inline
   *  limit): the chat whose snapshot the paged diff compares with. Set, the tab
   *  carries no `original` / `modified` and draws `PagedFileDiff` with the
   *  `snapshot` base. Never persisted: `diff` tabs are dropped on save. */
  snapshotSlot?: string
  /** With `snapshotSlot`: the recorded edit the tab shows (its change time and
   *  blob ids). Re-opening the tab for a newer edit of the file replaces it,
   *  and the paged summary is keyed by it, so the newer edit reads fresh. */
  snapshotChange?: string
  /** Last selected working-tree diff view for file tabs. Persisted with the
   *  tab so leaving and returning to a chat does not re-enable auto-diff. */
  diffMode?: boolean
  /**
   * A source line — or line RANGE — the panel should scroll to and flash, set
   * when the tab is opened from a `file.py:447` or `file.md:10-16` reference.
   * `endLine` is absent for a single-line citation.
   *
   * The `nonce` is what makes a repeat request act: re-clicking the same chip
   * produces the same `line`, which as a bare number would be `===` to the
   * previous value and re-trigger nothing.
   *
   * TRANSIENT — deliberately stripped in `serializeBucket`. A persisted line
   * would re-fire the jump on every page reload, days later, at a line number
   * the file may have long since outgrown.
   */
  revealLine?: { line: number; endLine?: number; nonce: number }
  artifactSlug?: string
  artifactKind?: Artifact['kind']
  // ── MCP App fields ──
  /** Tool-call id of the render this app tab hosts. Keyed the same way as
   *  `chat.mcpApps` (see `mcpAppKey`) so the body can select its payload. */
  appToolCallId?: string
  /** The one render (`spool_id`) this tab may run. Absent: whichever the call id has now. */
  appSpoolId?: string
  /** When this app tab was last focused (epoch ms). Drives warm-set eviction:
   *  the cap drops the LEAST-RECENTLY-USED frame, not the oldest-opened one, so
   *  a user who keeps returning to an early diagram does not have it evicted
   *  out from under them while newer renders stream in. */
  appActiveAt?: number
  // ── App-contributed panel-tab fields (kind `app:<appName>:<id>`) ──
  /** Contributing app's name — persisted metadata that lets the tab re-mount its
   *  bundle after a reload; `title`/`icon`/`entry` are re-read from the live
   *  descriptor, so a renamed tab needs no rewrite of the stored bucket. */
  appName?: string
  /** The `contributes.panelTabs[].id` within that app. */
  appTabId?: string
  // ── terminal fields ──
  /** PTY session id — one live shell per terminal tab. */
  sessionId?: string
  /** Working directory the shell spawns in (the chat's project dir, if any). */
  cwd?: string
  /** Set for a shell in a chat's REMOTE session workspace: the gateway opens it
   *  over `coder ssh` for this slot instead of spawning a local shell. */
  remoteSlot?: string
}

/**
 * Catalog KEY for each singleton view's strip label.
 *
 * Keys, not strings: this table is evaluated at module load, so an `i18nT()`
 * call here would freeze the boot language and never re-resolve on a language
 * switch. Resolution happens in `viewTitle()` / `localiseTitles()`, which run
 * during render.
 *
 * Shaped as a flat `Record` of full literal keys, indexed inline at the
 * `i18nT()` call, because that is the form `scripts/check-i18n-keys.mjs` can
 * resolve statically.
 *
 * The tab ID is the `ViewKind` itself and is unaffected: it is compared,
 * persisted and rehydrated, so it must stay a stable identifier — only the
 * displayed title is localised.
 */
const VIEW_TITLE_KEY: Record<ViewKind, string> = {
  'command-center': 'commandCenter.title',
  workers: 'commandCenter.workers',
  changes: 'hooks.usePanelTabs.changes',
  issues: 'hooks.usePanelTabs.issues',
  files: 'hooks.usePanelTabs.files',
  links: 'hooks.usePanelTabs.links',
  artifacts: 'hooks.usePanelTabs.artifacts',
  subagents: 'hooks.usePanelTabs.subagents',
  background: 'pages.chat.backgroundTasks.title',
  workflows: 'hooks.usePanelTabs.workflows',
  logs: 'hooks.usePanelTabs.logs',
  crewlog: 'hooks.usePanelTabs.crewlog',
  context: 'hooks.usePanelTabs.context',
  side: 'hooks.usePanelTabs.side',
  browser: 'hooks.usePanelTabs.browser',
  git: 'hooks.usePanelTabs.git',
  summary: 'hooks.usePanelTabs.summary',
  pins: 'hooks.usePanelTabs.pins',
  // The same name as the Settings -> Memory switch that turns it on.
  'pinned-memory': 'pages.overview.memoryTab.pinned_memory',
}

/** Localised strip label for a singleton view. */
function viewTitle(kind: ViewKind): string {
  return i18nT(VIEW_TITLE_KEY[kind])
}

/**
 * Project stored tabs onto CURRENT-language titles.
 *
 * A view tab's title is DERIVED from its `kind`, so it is re-resolved on every
 * read rather than trusted from the store. Resolving only at open time would not
 * be enough: `title` is persisted (see `serializeBucket`), so a strip rehydrated
 * from localStorage — or one built before a language switch — would keep its
 * labels in the language they were opened in. Deriving also makes the round trip
 * through `setOrder`, which hands projected tabs back to the store, harmless.
 *
 * Document / terminal titles are real data (a basename, an artifact slug, a cwd)
 * and pass through untouched.
 *
 * `hasOwnProperty`, not `in`: a rehydrated tab's `kind` comes from localStorage,
 * so a persisted `kind: 'toString'` would otherwise resolve to an inherited
 * Object.prototype member and hand a function to i18next. Tabs whose title is
 * already correct keep their object identity, so consumers memoizing on a tab
 * don't churn.
 */
function localiseTitles(tabs: PanelTab[]): PanelTab[] {
  return tabs.map(tab => {
    if (!Object.prototype.hasOwnProperty.call(VIEW_TITLE_KEY, tab.kind)) return tab
    const title = viewTitle(tab.kind as ViewKind)
    return title === tab.title ? tab : { ...tab, title }
  })
}

/** Max concurrent MCP App tabs per chat (the "warm set").
 *
 *  Every app tab keeps a LIVE iframe mounted: SidePanel display-toggles app
 *  bodies instead of unmounting them, because a null-origin app frame cannot be
 *  remounted without reloading the app and losing the drawing. Each frame
 *  carries multi-MB of app HTML plus a running app runtime, so a session that
 *  renders a diagram per turn would otherwise accumulate one live frame per
 *  diagram for as long as the chat is open.
 *
 *  Terminals cap by REFUSING (`openTerminal` refocuses the newest instead of
 *  spawning) because one shell is as good as another. An app render is not
 *  fungible — the newest diagram is the one the user just asked for and must be
 *  shown — so apps cap by EVICTING the least-recently-used frame instead.
 *  Eviction is recoverable: the payload lives on in `chat.mcpApps` (bounded
 *  separately by MCP_APPS_PER_SLOT_MAX), so the chat bubble's side-panel control
 *  re-creates the tab and re-renders it. Only in-app edit state is lost. */
export const MAX_APP_TABS_PER_CHAT = 3

/** Monotonic id for reveal requests — see `PanelTab.revealLine`. Module-level so
 *  it is unique across slots and across tab identities, which is all the
 *  consumer's effect needs to tell one request from the next. */
let revealSeq = 0
const nextRevealNonce = (): number => ++revealSeq

/** Last path segment. Trailing slashes are stripped first: '/a/b/'.split('/')
 *  ends in '' which is falsy, so the naive form would fall back to the whole
 *  path and title a directory tab '/a/b/' instead of 'b'. A dashboard upload
 *  is titled by the name it was attached as (`uploadDisplayName`). */
const basename = (p: string) => {
  const bare = stripTrailingSeparators(p)
  return uploadDisplayName(bare) ?? (pathBasename(bare) || p)
}

/** `recent` is the strip's focus history, oldest first and the current focus
 *  last, each id once. Only `mutateSlot` writes it (see `trackFocus`); closing
 *  the focused tab reads it to return to the tab viewed before. A bucket
 *  persisted before the history existed has none. */
type Bucket = { tabs: PanelTab[]; activeId: string | null; recent?: string[] }
/** Most ids the focus history keeps. A closed tab leaves the history, so it
 *  holds only open tabs and the host's leading tabs; the cap bounds what a
 *  drifted or hand-edited store can carry. Declared above `store`, whose
 *  load at module evaluation reads it. */
const MAX_RECENT = 50
type BySlot = Record<string, Bucket>
/** Module-level so an empty strip yields STABLE tabs/activeId identities
 *  (a per-render fallback object would churn the hook's memoized return). */
const EMPTY_BUCKET: Bucket = { tabs: [], activeId: null }

/* ── Module-level, persisted panel-tab store ──────────────────────────────
 * The strip must survive things that unmount ChatPage: activity-bar close,
 * activity-tab switches, chat switches, full route changes (ChatPage is a
 * route element), AND page reloads. Component-local useState would not survive
 * that, so the per-slot buckets live here at module scope (read via
 * useSyncExternalStore) and are mirrored to localStorage. On reload the strip
 * is rehydrated; terminal tabs wait for the backend's liveness ruling and
 * document tabs re-fetch their content lazily (see below). */

const KEY_PREFIX = 'mc-panel-tabs:'          // one key per slot: mc-panel-tabs:<slot>
const PERSIST_DEBOUNCE_MS = 300

let store: BySlot = loadPersisted()
const listeners = new Set<() => void>()

/* ── Inline file-preview drafts (keyed by absolute path) ───────────────────
 * The Files-tab inline editor's working copy lives HERE, at module scope, not
 * in a component's useState — so an in-progress edit survives everything that
 * unmounts the SidePanel subtree: the close control, an activity-tab switch,
 * a chat-slot switch, and the AUTOMATIC force-collapse when the window crosses
 * the width threshold. This mirrors how document-tab content persists above the
 * panel (in the buckets above). In-memory only (not localStorage): parity with
 * document tabs, whose heavy content is likewise stripped on persist and
 * re-fetched from disk on reload. Keyed by `slot::path` (an inline editor is
 * per chat slot, like the per-slot document tabs), so the SAME on-disk file
 * edited in two slots keeps independent drafts. A draft is cleared whenever
 * that slot's path is saved through ANY editor (see ChatPage.handleFileSave)
 * and on explicit discard, so a later inline reopen can't resurrect stale
 * content over a newer save. */
const inlineDrafts = new Map<string, string>()

/* ── Auto-open bookkeeping for MCP App tabs ───────────────────────────────
 * Which (slot, tool-call) renders the auto-open effect has ALREADY acted on.
 *
 * Module scope, not a component ref, for the same reason the buckets above are:
 * a `useRef` in ChatPage is recreated on every ChatPage mount, so navigating to
 * Settings and back re-armed the effect and it re-opened — and re-focused — a
 * tab the user had deliberately closed. Keyed by slot + tool-call id so the same
 * render in two slots is tracked independently.
 *
 * In-memory only. A full page reload legitimately re-arms auto-open: the tab
 * strip does not persist app tabs (see `serializeBucket`), so nothing would
 * re-open the panel otherwise.
 *
 * Nested rather than a composite `slot|id` string key: no separator to collide
 * with, and no string-building that reads like user copy to the i18n gate. */
const autoOpenedApps = new Map<string, Set<string>>()

/** Claim the one auto-open this (slot, render) is allowed. Returns true exactly
 *  once per pair — the caller opens the tab only on a true. *renderId*: the
 *  tool-call id, or the `spool_id` where a reused call id must open again. */
export function claimAppAutoOpen(slot: string, renderId: string): boolean {
  let seen = autoOpenedApps.get(slot)
  if (!seen) { seen = new Set<string>(); autoOpenedApps.set(slot, seen) }
  if (seen.has(renderId)) return false
  seen.add(renderId)
  return true
}

/** The renders (`spool_id`) a Bot's chat placed inline. Module scope for the
 *  claims' reason: a row that unmounts and returns keeps its app in the chat. */
const inlineApps = new Set<string>()
export const placeAppInline = (spoolId: string): void => { inlineApps.add(spoolId) }
export const isAppPlacedInline = (spoolId: string): boolean => inlineApps.has(spoolId)

/** Test seam: forget every auto-open claim and inline placement. */
export function __resetAppAutoOpen(): void { autoOpenedApps.clear(); inlineApps.clear() }

/** Close every MCP App tab of *slot*, which ends the apps: a hidden tab's frame runs on. */
export function closeAppTabs(slot: string): void {
  mutateSlot(bucketKey(slot), b => {
    const tabs = b.tabs.filter(t => t.kind !== 'app')
    if (tabs.length === b.tabs.length) return b
    return { tabs, activeId: b.tabs.some(t => t.kind === 'app' && t.id === b.activeId) ? null : b.activeId }
  })
}

// The store OWNS the draft key format (slot + path). Callers pass slot and path
// separately and never build the key themselves — a single owner prevents the
// four coordination sites (open / open-inline / save / slot-reset) from drifting
// on the key shape, which would silently reintroduce data-loss bugs.
const inlineDraftKey = (slot: string, path: string): string => `${slot}::${path}`
export function getInlineDraft(slot: string, path: string): string | undefined { return inlineDrafts.get(inlineDraftKey(slot, path)) }
export function setInlineDraft(slot: string, path: string, content: string): void { inlineDrafts.set(inlineDraftKey(slot, path), content) }
export function clearInlineDraft(slot: string, path: string): void { inlineDrafts.delete(inlineDraftKey(slot, path)) }

function subscribe(cb: () => void): () => void {
  listeners.add(cb)
  return () => { listeners.delete(cb) }
}

/** EVERY live app tab, across every slot, in a stable order.
 *
 *  SidePanel renders all of them from this ONE list with each tab's own id as
 *  the React key, and toggles visibility — so an app frame keeps its identity
 *  when the active chat changes. An earlier version rendered the active slot's
 *  tab through the normal tab loop and other slots' through a second loop with a
 *  `bg:`-prefixed key; switching chats moved a tab between the two lists, the key
 *  changed, and React remounted the very iframe the split existed to preserve.
 *
 *  Ordered by slot then insertion so the list does not reshuffle between renders
 *  (a reorder would not remount, but it makes the DOM churn for no reason).
 *
 *  Bounded by the per-slot warm cap (MAX_APP_TABS_PER_CHAT) times the number of
 *  slots holding app tabs — under the per-slot payload cap that already governs
 *  how many frames can be live at once.
 *
 *  BOTH body-owning kinds: an MCP `app` frame and an app-contributed tab
 *  (`app:<appName>:<id>`). They share one list because they share the bug it exists
 *  to prevent — a chat switch that changes a body's React key remounts it and
 *  discards state nothing outside the component holds (an iframe's document, or an
 *  `AppHost` component's unsaved buffer). The active slot's own tab loop therefore
 *  skips both kinds; rendering a body in both places would mount it twice. */
export function useAllAppTabs(): PanelTab[] {
  const bySlot = useSyncExternalStore(subscribe, getSnapshot, getSnapshot)
  return useMemo(() => {
    const out: PanelTab[] = []
    for (const slot of Object.keys(bySlot).sort()) {
      for (const t of bySlot[slot].tabs) {
        // An edition tab renders from the active chat's own loop instead: a pinned
        // one sits in every chat, so hosting it here would mount one body per chat.
        if (t.kind === 'app' || (isPanelTabKind(t.kind) && !isEditionPanelTabKind(t.kind))) out.push(t)
      }
    }
    return out
  }, [bySlot])
}

/** Whether ANY slot holds a live body-owning app tab — an MCP `app` render or an
 *  app-contributed tab (`app:<appName>:<id>`).
 *
 *  BOTH kinds gate the mount, because both lose state that cannot be restored:
 *  the MCP tab's null-origin frame has nothing to reload from, and a contributed
 *  tab's `AppHost` holds the app component's own in-body state, which an unmount
 *  discards. `isPanelTabKind` is the single owner of what a contributed kind is,
 *  so this guard cannot drift from the resolver that mints them.
 *
 *  The guard must consult every slot, not just the active one: with cross-slot
 *  hosting, a frame belonging to chat A lives in the panel subtree while chat B
 *  is active, so deciding to unmount on B's (empty) tab list would destroy A's
 *  canvas. */
export function useAnyLiveAppTab(): boolean {
  const bySlot = useSyncExternalStore(subscribe, getSnapshot, getSnapshot)
  return useMemo(
    () => Object.values(bySlot).some(
      b => b.tabs.some(t => t.kind === 'app' || (isPanelTabKind(t.kind) && !isEditionPanelTabKind(t.kind))),
    ),
    [bySlot],
  )
}
function getSnapshot(): BySlot { return store }

/** Bucket key for "tabs opened while no chat is active". */
const NO_SLOT_KEY = '__no_slot__'
const bucketKey = (slotKey: string | null): string => slotKey ?? NO_SLOT_KEY

/** Move `id` to the most recent end of the focus history. */
function touchRecent(recent: string[], id: string): string[] {
  if (recent[recent.length - 1] === id) return recent
  return [...recent.filter(r => r !== id), id].slice(-MAX_RECENT)
}

/** Carry the focus history across one bucket change. Ids of tabs the change
 *  removed drop out. A focus that moved records the tab it left as well as the
 *  one it reached: the focus a bucket was loaded with is on no history yet
 *  (one persisted before the history existed, or one `serializeBucket` moved
 *  off a dropped tab), and it is still the tab the user was looking at.
 *  `left` is that tab: the stored focus, or what a strip with none shows. */
function trackFocus(prev: Bucket, next: Bucket, left: string | null): Bucket {
  const open = new Set(next.tabs.map(t => t.id))
  const closed = new Set(prev.tabs.filter(t => !open.has(t.id)).map(t => t.id))
  let recent = (prev.recent ?? []).filter(id => !closed.has(id))
  if (next.activeId !== prev.activeId) {
    if (left !== null && !closed.has(left)) recent = touchRecent(recent, left)
    if (next.activeId !== null) recent = touchRecent(recent, next.activeId)
  }
  return { ...next, recent }
}

/** Apply a transform to one slot's bucket, publish the new store, and persist.
 *  A new top-level object is created only on real change so useSyncExternalStore
 *  consumers re-render exactly when their store reference changes.
 *
 *  `unfocusedShows` is the tab a bucket with no stored focus displays: the
 *  bound host's first leading tab, which `usePanelTabs` derives on read rather
 *  than storing. Passing it lets the focus history record that tab when the
 *  focus moves off it, so a close outside the host (a shell that exits) can
 *  return to it too. Callers with no host leave it `null`.
 *
 *  `choice` marks a tab that was asked for (see `takePlainPanelShow`); it is
 *  counted even when it names the tab already shown, since that ask still
 *  decides the tab and releases any Summary landing that owned focus.
 *
 *  `persist` decides whether the change is saved; every change is saved
 *  unless it says no. `syncPinned` says no to a change that only moves the
 *  pinned views (see `onlyPinnedViewsMoved`). */
function mutateSlot(key: string, fn: (b: Bucket) => Bucket, unfocusedShows: string | null = null, opts?: SlotChangeOpts): void {
  if (opts?.choice) {
    tabChoices.set(key, (tabChoices.get(key) ?? 0) + 1)
    stoppedAt.set(key, null)
    heldViews.delete(key)
  }
  const prev = store[key] ?? { tabs: [], activeId: null }
  const changed = fn(prev)
  if (changed === prev) return
  const nextBucket = trackFocus(prev, changed, prev.activeId ?? unfocusedShows)
  store = { ...store, [key]: nextBucket }
  for (const cb of listeners) cb()
  if (opts?.persist?.(prev, nextBucket) ?? true) schedulePersist(key)
  syncUnloadGuard()
}

type SlotChangeOpts = { choice?: boolean; persist?: (prev: Bucket, next: Bucket) => boolean }

/** `next` holds the same tabs and focus as `prev`, and only the permanent
 *  pinned views changed places among themselves: what a new pinned order
 *  (`pages/chat/pinnedViewOrder.ts`) makes `syncPinned` write. That order is
 *  one per browser and `syncPinned` puts it back on every mount, so the strip
 *  is not saved for it. Saving it would let a browser tab whose copy of a chat
 *  is stale write that copy over a newer save the moment another browser tab
 *  stores an order, with nobody acting in the stale tab. A file tab the other
 *  browser tab had opened and saved would then be gone on the next reload. */
function onlyPinnedViewsMoved(prev: Bucket, next: Bucket): boolean {
  if (next.activeId !== prev.activeId || next.tabs.length !== prev.tabs.length) return false
  const pinned = PINNED_VIEWS as readonly string[]
  return next.tabs.every((t, i) => t === prev.tabs[i]
    || (pinned.includes(t.id) && pinned.includes(prev.tabs[i].id) && prev.tabs.includes(t)))
}

/** Whether a tab is a file whose buffer holds edits it never saved: the panel's own
 *  close rule (`content !== savedContent` on a `file` tab). */
const holdsUnsavedEdits = (t: PanelTab): boolean => t.kind === 'file' && t.content !== t.savedContent

/** Whether chat `slot`'s side panel holds unsaved edits for the file at `path`. A
 *  file link's "Pop out to window" reads it (with `subscribePanelTabs`) to stay
 *  disabled while the panel's own row is: the window reads the file from disk,
 *  not that buffer. */
export function panelFileUnsaved(slot: string | null, path: string): boolean {
  const tab = store[bucketKey(slot)]?.tabs.find(t => t.id === fileTabId(path))
  return !!tab && holdsUnsavedEdits(tab)
}

/** Subscribe to every change of the panel tab store, for a reader outside it. */
export const subscribePanelTabs = (onChange: () => void): (() => void) => subscribe(onChange)

/** A file tab's unsaved buffer lives in memory only: `serializeBucket` strips it, so a
 *  reload or a closed browser tab restores a bare path and the edit is gone. While any
 *  slot holds one, ask before the document unloads, as `RemoteFilesPanel` and the file
 *  pop-out do. Dirty is `holdsUnsavedEdits`. Re-checked on every store change, so a
 *  clean store holds no listener. */
const warnUnload = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = '' }
let unloadArmed = false
function syncUnloadGuard(): void {
  if (typeof window === 'undefined') return
  const dirty = Object.values(store).some(b => b.tabs.some(holdsUnsavedEdits))
  if (dirty === unloadArmed) return
  unloadArmed = dirty
  setUnloadGuard(warnUnload, dirty)
}

/* ── Plain opens of the side panel ─────────────────────────────────────────
 * Pin Summary lands the panel on Summary once per show of a strip, and only
 * when nothing asked for a tab since the panel last stopped showing it. Each
 * strip counts its tab CHOICES: an open or a focus a person or a request asked
 * for (a file chip, a sub-agent card, an app render, a chip click), the tab
 * already shown included. A write the store makes on its own (the pinned-block
 * reconcile, a dead terminal's refocus) and an `automatic` open (a tab created
 * for discovery: Git, or Changes for a new link) are not choices. Once a
 * landing selects pinned Summary, a later discovery open keeps that focus
 * while Summary stays pinned and active. The chat page reports the strip with
 * `notePanelShown`, which ends a show when the panel closes or shows another
 * chat; the panel calls `takePlainPanelShow` when it shows a strip. A remount
 * (a resize across the phone breakpoint, or a return to
 * the chat page on the same chat) stops nothing, so it lands nothing. With Keep
 * side panel open on, a phone width or an embedded chat holds the setting off
 * and closes a panel the setting opened, so the panel it reopens afterwards is
 * a new show. In-memory only: a reload is a plain open. */
const tabChoices = new Map<string, number>()
/** The choice count when the panel last stopped showing the strip; `landed`
 *  while this show still owns the Summary focus; or `null` once this show was
 *  checked but did not land. No entry means the strip has not been shown in
 *  this page session, which is a plain open. */
const stoppedAt = new Map<string, number | 'landed' | null>()
/** Per strip, a tab opened with `hold: true` (`openPanelView`, or a folder via
 *  `openFolder`) that a discovery open may not take the focus from (see there). */
const heldViews = new Map<string, string>()
/** Ends the show of `slot`'s strip: the panel closed, or it shows another chat
 *  (see `notePanelShown`). */
export function notePanelStoppedShowing(slot: string | null): void {
  const key = bucketKey(slot)
  stoppedAt.set(key, tabChoices.get(key) ?? 0)
  heldViews.delete(key)
}
/** Take this show's landing: true once per show, when nothing has asked for a
 *  tab in `slot`'s strip since the panel last stopped showing it. A successful
 *  take stays marked so later discovery opens can keep its Summary focus. */
export function takePlainPanelShow(slot: string | null): boolean {
  const key = bucketKey(slot)
  const at = stoppedAt.has(key) ? stoppedAt.get(key) : 0
  if (at === 'landed') return false
  const lands = at !== null && at === (tabChoices.get(key) ?? 0)
  stoppedAt.set(key, lands ? 'landed' : null)
  return lands
}
/** The chat whose strip the panel showed at the chat page's last report, or
 *  `null`: the panel was closed, or no chat was active. Module state, so it
 *  outlives the chat page: a page that mounts again compares its first report
 *  with the last one made before it unmounted. */
let shownPanelSlot: string | null = null
/** Called by the chat page with the chat whose strip the panel shows, or `null`
 *  when it shows none. A change ends the previous strip's show: the panel
 *  closed, or it shows another chat. That includes a chat change made while the
 *  chat page was unmounted (the Projects page, a notification, the command
 *  palette). The same strip reported again ends nothing, as on a return to the
 *  same chat. */
export function notePanelShown(slot: string | null): void {
  if (shownPanelSlot !== null && shownPanelSlot !== slot) notePanelStoppedShowing(shownPanelSlot)
  shownPanelSlot = slot
}

/* Hydrate-time ruling on restored terminal tabs: the dock store's two-look
 * protocol (see useBottomTerminal), keyed by `sessionId` across every slot. */
const terminalSessionIds = (): string[] => Object.values(store).flatMap(
  b => b.tabs.flatMap(t => (t?.kind === 'terminal' && t.sessionId ? [t.sessionId] : [])))
function dropTerminalTabs(ids: ReadonlySet<string>): void {
  for (const key of Object.keys(store)) {
    mutateSlot(key, b => {
      const gone = (t: PanelTab) => t?.kind === 'terminal' && !!t.sessionId && ids.has(t.sessionId)
      if (!b.tabs.some(gone)) return b
      const tabs = b.tabs.filter(t => !gone(t))
      // Refocus only if the focused tab was dropped; a host leading-tab focus stays.
      const lostFocus = b.tabs.some(t => t.id === b.activeId && gone(t))
      return { tabs, activeId: lostFocus ? (tabs[0]?.id ?? null) : b.activeId }
    })
  }
}
const newTerminalRuling = (restored: ReadonlySet<string>) => createTerminalHydrateRuling(
  restored, terminalSessionIds, dropTerminalTabs, () => { for (const cb of listeners) cb() })
let terminalRuling = newTerminalRuling(new Set(terminalSessionIds()))
export function reconcileRestoredPanelTerminals(payload: unknown): string[] { return terminalRuling.reconcile(payload) }
export function confirmRestoredPanelTerminals(payload: unknown): string[] { return terminalRuling.confirm(payload) }
const getTerminalsPendingSnapshot = (): boolean => terminalRuling.isPending()
/** True until the restored terminal tabs are ruled on; mount no CliPanel meanwhile. */
export function usePanelTerminalsPending(): boolean {
  return useSyncExternalStore(subscribe, getTerminalsPendingSnapshot, getTerminalsPendingSnapshot)
}

/** Add tab if its id is absent, otherwise merge patch into the existing tab;
 *  either way focus it. When `replaceId` is given (e.g. a file opened FROM the
 *  Files tab replaces that Files tab), the new tab takes the replaced tab's
 *  strip position; if the new tab already exists elsewhere, the replaced tab is
 *  simply closed.
 *
 *  Module-level (not a hook callback) because two callers need it: the bound
 *  `upsert` below, and `openPanelView`, which addresses a slot EXPLICITLY. */
function upsertInBucket(b: Bucket, tab: PanelTab, replaceId?: string): Bucket {
  const i = b.tabs.findIndex(t => t.id === tab.id)
  if (i !== -1) {
    const next = b.tabs.slice()
    next[i] = { ...next[i], ...tab }
    return { tabs: replaceId && replaceId !== tab.id ? next.filter(t => t.id !== replaceId) : next, activeId: tab.id }
  }
  if (replaceId) {
    const r = b.tabs.findIndex(t => t.id === replaceId)
    if (r !== -1) {
      const next = b.tabs.slice()
      next[r] = tab
      return { tabs: next, activeId: tab.id }
    }
  }
  return { tabs: [...b.tabs, tab], activeId: tab.id }
}

/** Open (and focus) a singleton view tab in a SPECIFIC slot's strip, with no
 *  hook binding. Always a tab choice (see `takePlainPanelShow`): both callers,
 *  a session row's chip and a first pin, act on a click.
 *
 *  The sidebar asks for a panel view on a chat that is not active yet — clicking
 *  a session row's PR chip switches sessions and opens Changes in one gesture.
 *  `usePanelTabs` is bound to whichever slot was active when it rendered, so
 *  going through `openView` there would open the tab on the chat being LEFT. */
/** Add view *kind* to *slotKey*'s strip if it is missing, and make it the tab
 *  the strip opens on while nobody has picked one. For a view a session should
 *  always be able to reach and land on -- a Crew Mode chat's Workers -- on a
 *  fresh browser, a reload or a reopened tab.
 *
 *  "Nobody has picked one" is read from the stored strip, not a new store: no
 *  focus at all, or focus still on a pinned view, which `syncPinned` writes on
 *  its own (the view that led the block then; a drag or Reset tab order can
 *  move it since), with the focus history never having left it
 *  and no tab asked for in this page session (`tabChoices`: a PR chip opening
 *  Changes is such an ask). Any other stored focus is kept. */
export function offerPanelView(slotKey: string | null, kind: ViewKind): void {
  const key = bucketKey(slotKey)
  mutateSlot(key, b => {
    const has = b.tabs.some(t => t.id === kind)
    // Any pinned view can be the written focus: the order can change after
    // `syncPinned` wrote it, here or in another browser tab.
    const writtenFocus = b.activeId !== null && (PINNED_VIEWS as readonly string[]).includes(b.activeId)
    const unpicked = b.activeId === null
      || (writtenFocus && !tabChoices.get(key)
        && (b.recent ?? []).every(id => id === b.activeId))
    if (has && !(unpicked && b.activeId !== kind)) return b
    const tabs = has ? b.tabs : [...b.tabs, { id: kind, kind, title: viewTitle(kind) }]
    return { tabs, activeId: unpicked ? kind : b.activeId }
  })
}

/** What *slotKey*'s strip holds now: its tab ids and the tab in front. Read
 *  before a change that may have to be undone (a failed conductor mode turn-on). */
export function panelStripOf(slotKey: string | null): { ids: readonly string[], activeId: string | null } {
  const b = store[bucketKey(slotKey)] ?? EMPTY_BUCKET
  return { ids: b.tabs.map(t => t.id), activeId: b.activeId }
}

/** remove views a turned-off (or failed) conductor mode put on a strip. When the tab
 *  in front goes, or is one of `restore.over` (a tab the caller itself put in
 *  front), `restore.focus` comes back to the front if it is still there; a tab
 *  in front that went falls back to the first tab. */
export function dropPanelViews(slotKey: string | null, kinds: readonly ViewKind[], restore?: { focus: string | null, over: readonly ViewKind[] }): void {
  mutateSlot(bucketKey(slotKey), b => {
    const tabs = b.tabs.filter(t => !(kinds as readonly string[]).includes(t.id))
    const keep = (id: string | null) => !!id && tabs.some(t => t.id === id)
    const refocus = !!restore && keep(restore.focus) && (!keep(b.activeId) || (restore.over as readonly (string | null)[]).includes(b.activeId))
    const activeId = refocus ? restore!.focus : keep(b.activeId) ? b.activeId : (tabs[0]?.id ?? null)
    if (tabs.length === b.tabs.length && activeId === b.activeId) return b
    return { tabs, activeId }
  })
}

export function openPanelView(slotKey: string | null, kind: ViewKind, opts?: { hold?: boolean }): void {
  const key = bucketKey(slotKey)
  mutateSlot(key, b => upsertInBucket(b, { id: kind, kind, title: viewTitle(kind) }), null, { choice: true })
  // `hold`: a discovery open (Changes for a link the chat's history turns out
  // to hold) keeps this view in front until the next tab choice or the end of
  // this show. The conductor mode board opens a worker with Workers in front, and
  // the worker's history loads after it: without the hold, its PR link took
  // the focus and hid the panel's way back to the root.
  if (opts?.hold) heldViews.set(key, kind)
}

/** Drop every document body the panel holds in memory, in EVERY slot, so the
 *  next look at a tab re-reads the file through `/api/file-read` under whatever
 *  redaction pass is in force NOW. The owner's credential-redaction switch calls
 *  this when it changes: a file opened while the switch was off holds raw
 *  credentials in its tab body, and a react-query purge alone leaves that copy on
 *  screen after redaction is back on.
 *
 *  A CLEAN file tab loses only `content`/`savedContent` and becomes the same
 *  self-hydrating reference a reload restores (`HydratingFileTab`). A DIRTY tab
 *  (edits the owner has not saved) is kept whole: discarding it would destroy
 *  work silently, and its buffer is the owner's own typing, not a fresh read.
 *  A `wtdiff` (working-tree-diff) tab follows the file arm — same re-fetchable
 *  body. Only the turn-snapshot `diff` tab is closed: its before/after bytes are
 *  not re-fetchable by shape (the persist path drops it for the same reason).
 *  Returns how many tabs were touched. */
/** Bumped by every `evictDocumentBodies`. A DIRECT file read -- `MarkdownPanel`'s
 *  refresh / watch re-read, which bypasses react-query -- captures it before the
 *  fetch and discards its result if it moved: a read that STARTED while the
 *  owner's redaction switch was off can otherwise complete after the switch is
 *  back on and write raw credentials into a tab the purge had just emptied. The
 *  react-query reads (a chip click's `fetchQuery`, a hydrating tab, the cold-tab
 *  queries) need no epoch: `purgeDocumentBodiesForRedactionChange` resets their
 *  queries, which CANCELS an in-flight fetch, so a straddling read rejects and
 *  never becomes a body (covered by usePanelDocumentActions.redactionEpoch.test). */
let documentBodyEpoch = 0
export function documentBodyEpochNow(): number { return documentBodyEpoch }

/** Bodies held outside the tab store (the file pop-out window's own copy) drop a
 *  clean copy on every `evictDocumentBodies`, by the same rule as a file tab. */
const evictionListeners = new Set<() => void>()
export function onDocumentBodiesEvicted(listener: () => void): () => void {
  evictionListeners.add(listener)
  return () => { evictionListeners.delete(listener) }
}

export function evictDocumentBodies(): number {
  documentBodyEpoch++
  for (const listener of evictionListeners) listener()
  let touched = 0
  for (const key of Object.keys(store)) {
    mutateSlot(key, b => {
      let changed = false
      const tabs: PanelTab[] = []
      for (const t of b.tabs) {
        if (t.kind === 'diff') { changed = true; touched++; continue }
        // `wtdiff` is file-shaped (re-fetchable body + working-tree diff), so it
        // follows the `file` arm — strip a clean body, keep a dirty one — not the
        // `diff` arm that closes the tab.
        const fileLike = t.kind === 'file' || t.kind === 'wtdiff'
        const dirty = fileLike && t.content !== undefined && t.savedContent !== undefined && t.content !== t.savedContent
        if (fileLike && t.content !== undefined && !dirty) {
          const copy = { ...t }; delete copy.content; delete copy.savedContent
          tabs.push(copy); changed = true; touched++
          continue
        }
        tabs.push(t)
      }
      if (!changed) return b
      // Refocus ONLY when the focused tab was one of the dropped diff tabs. A
      // focus that names no bucket tab at all is one of the host's leading tabs
      // (`usePanelTabs(…, { leadingIds })` -- the Crewmates page's Notes / Work
      // log / Dashboard), which live outside the bucket by design and must keep
      // the focus -- the same `droppedFocus` rule `serializeBucket` applies.
      const droppedFocus = b.activeId !== null
        && b.tabs.some(t => t.id === b.activeId)
        && !tabs.some(t => t.id === b.activeId)
      const activeId = droppedFocus
        ? (tabs.length ? tabs[tabs.length - 1].id : null)
        : b.activeId
      return { tabs, activeId }
    })
  }
  return touched
}

/** Everything a change of the owner's credential-redaction switch must drop in
 *  THIS document: the react-query file bodies (`['file-read', path]`, the
 *  `['file-diff', path]` the panel compares them against, the paged diff
 *  view's `FILE_DIFF_PAGED_QUERY_FAMILIES`, and the
 *  `['file-peek', path, ...]` windows a file link's hover shows), the chat
 *  texts the bell's inbox read (`['notifications', 'inbox']`) and the open
 *  tab bodies (`evictDocumentBodies`). The queries are RESET, not removed and not
 *  invalidated: an invalidate keeps the raw body on screen while revalidating,
 *  and a remove drops the cache entry but leaves a MOUNTED observer (the
 *  Library's `SessionDocPreview`, a `useQuery` on the same key) holding its
 *  last result with nothing to re-render it, so the plaintext stays rendered
 *  until an unrelated re-render happens to rebuild the query. A reset puts every
 *  matching query back to its initial state -- observers see `data: undefined`
 *  at once and re-render -- cancels an in-flight fetch exactly as a remove did,
 *  and refetches the ACTIVE ones, so a mounted preview re-reads under the pass
 *  now in force while an inactive entry is simply emptied. Called by the
 *  Settings card that made the change AND by the WebSocket handler for
 *  `credential_redaction_changed`, so a second browser tab purges too -- the
 *  two callers share one list on purpose. */
export function purgeDocumentBodiesForRedactionChange(qc: { resetQueries: (f: { queryKey: unknown[] }) => unknown }): void {
  void qc.resetQueries({ queryKey: ['file-read'] })
  void qc.resetQueries({ queryKey: ['file-diff'] })
  // The paged diff view's summary, hunk and line pages hold file text too.
  for (const family of FILE_DIFF_PAGED_QUERY_FAMILIES) void qc.resetQueries({ queryKey: [family] })
  void qc.resetQueries({ queryKey: ['notifications', 'inbox'] })
  // A file link's hover peek (`markdown/filePeekRead.ts`) caches its window of
  // the file under its own prefix; a peek read while redaction was off holds
  // the raw lines the same way a file tab does.
  void qc.resetQueries({ queryKey: ['file-peek'] })
  evictDocumentBodies()
}

/** Does ANY slot's strip hold a terminal tab bound to this PTY session?
 *  Matched on kind + sessionId, so a tab adopted back from the bottom panel is
 *  still found. */
export function hasPanelTerminalTab(sessionId: string): boolean {
  if (!sessionId) return false
  return Object.values(store).some(
    b => b.tabs.some(t => t.kind === 'terminal' && t.sessionId === sessionId),
  )
}

/** Close the terminal tab bound to `sessionId` in EVERY slot's strip. An exit
 *  carries no slot, and the tab may belong to a chat that is not active. The
 *  strip is never collapsed: the side panel also holds the pinned views. */
export function closePanelTerminalTabs(sessionId: string): void {
  if (!sessionId) return
  for (const key of Object.keys(store)) {
    mutateSlot(key, b => {
      const doomed = b.tabs.filter(t => t.kind === 'terminal' && t.sessionId === sessionId)
      if (doomed.length === 0) return b
      const at = b.tabs.indexOf(doomed[0])
      const next = b.tabs.filter(t => !doomed.includes(t))
      // Move focus only when it was on the dead tab. A focus on a host-owned
      // leading tab names no bucket tab and must be kept.
      const droppedFocus = b.activeId !== null && doomed.some(t => t.id === b.activeId)
      if (!droppedFocus) return { tabs: next, activeId: b.activeId }
      // Then back to the tab viewed before it, as closeTab does. This runs with
      // no host, so a recorded id that names no stored tab is taken for a
      // leading tab, which never sits in the bucket. Nor can it tell which app
      // tabs are hidden: a hidden one it picks is shown as the last visible tab
      // by the read path, as a hidden left neighbour was. With nothing to
      // return to, take the left neighbour; an emptied strip stores `null`.
      const back = b.recent?.findLast(r => next.some(t => t.id === r) || !b.tabs.some(t => t.id === r))
      const neighbour = next.length === 0 ? null : (next[at - 1] ?? next[at] ?? next[next.length - 1]).id
      return { tabs: next, activeId: back ?? neighbour }
    })
  }
}

/** Every `keepFocusIds` entry any strip was given: on-demand host tabs whose
 *  focus `serializeBucket` never persists. */
const onDemandFocusIds = new Set<string>()

/** Strip heavy bodies (file/diff/artifact content) before persisting — those
 *  can be MBs and blow the localStorage quota. Terminal + view tabs and all
 *  tab METADATA (path / slug / sessionId / cwd / order / focus) are kept, so
 *  document tabs restore as lightweight references and re-fetch their content
 *  on demand; artifact tabs self-hydrate by slug via ArtifactPanel's query.
 *  The saved baseline is stripped with the body: it is a second copy of the
 *  same bytes, and a restored tab without one is treated as dirty until its
 *  content is re-fetched, which restamps it. */
/** Lean single-bucket projection for persistence. Diff and app tabs are
 *  transient — a restored diff can only re-fetch the CURRENT working-tree diff,
 *  never the original turn snapshot, so it renders a misleading/unreliable diff;
 *  an MCP App tab is worse still, because its render payload arrives ONLY on a
 *  live `mcp_app_render` event and is never persisted, so a rehydrated app tab
 *  could never show anything at all. Drop both (they still survive in-memory
 *  across in-app nav, where content is intact). Heavy content bodies are
 *  stripped (can be MBs). */
function serializeBucket(b: Bucket): string {
  const tabs = b.tabs
    .filter(t => t.kind !== 'diff' && t.kind !== 'app')
    .map(t => { const copy = { ...t }; delete copy.content; delete copy.savedContent; delete copy.binary; delete copy.partial; delete copy.placeholder; delete copy.revealLine; return copy })
  // If the focused tab was a DROPPED diff/app tab, refocus a surviving tab.
  // Only then: a focus that names no stored tab at all is one of the host's
  // leading tabs (`usePanelTabs(…, { leadingIds })` — the Crewmates page's Notes /
  // Work log / Dashboard), which live outside the bucket by design and must come
  // back as the focus on reload rather than be replaced by whatever tab happens
  // to be last.
  const droppedFocus = b.activeId !== null
    && b.tabs.some(t => t.id === b.activeId)
    && !tabs.some(t => t.id === b.activeId)
  // The focus history loses the same dropped tabs and keeps every other id,
  // a leading tab's included, for the reason the focus above does. An on-demand
  // host tab (`keepFocusIds`) is never written: a reload must not bring it back.
  const recent = b.recent?.filter(id => !onDemandFocusIds.has(id) && (tabs.some(t => t.id === id) || !b.tabs.some(t => t.id === id)))
  const activeId = droppedFocus
    ? (tabs.length ? tabs[tabs.length - 1].id : null)
    : b.activeId !== null && onDemandFocusIds.has(b.activeId)
      ? (recent?.at(-1) ?? tabs.at(-1)?.id ?? null)
      : b.activeId
  return JSON.stringify({ activeId, tabs, recent })
}

/** A stored strip can name a Windows file tab by a raw path spelling, or hold
 *  two tabs of one file, from before `fileTabId` folded the id. Give each file
 *  tab its folded id and keep the first of any pair: a stored tab carries no
 *  buffer (`serializeBucket` drops it), so the dropped twin holds no edit. */
function rekeyFileTabs(b: Bucket): Bucket {
  const renamed = new Map<string, string>()
  const kept = new Set<string>()
  const tabs: PanelTab[] = []
  for (const t of b.tabs) {
    // `?.`: stored data, so an entry can be anything; the readers skip it.
    if (t?.kind !== 'file' || typeof t.path !== 'string') { tabs.push(t); continue }
    const id = fileTabId(t.path)
    renamed.set(t.id, id)
    if (kept.has(id)) continue
    kept.add(id)
    tabs.push(id === t.id ? t : { ...t, id })
  }
  const rename = (id: string) => renamed.get(id) ?? id
  const recent = b.recent?.map(rename)
  return {
    tabs,
    activeId: b.activeId === null ? null : rename(b.activeId),
    // A twin's id now repeats in the history; its latest focus is the one kept.
    recent: recent?.filter((id, i) => recent.lastIndexOf(id) === i),
  }
}

function loadPersisted(): BySlot {
  const out: BySlot = {}
  try {
    if (typeof localStorage === 'undefined') return out
    // Load every per-slot bucket (mc-panel-tabs:<slot>). Tolerate shape drift:
    // keep only well-formed buckets.
    for (let i = 0; i < localStorage.length; i++) {
      const k = localStorage.key(i)
      if (!k || !k.startsWith(KEY_PREFIX)) continue
      const slot = k.slice(KEY_PREFIX.length)
      if (!slot) continue
      try {
        const b = JSON.parse(localStorage.getItem(k) ?? 'null') as Partial<Bucket> | null
        if (b && Array.isArray(b.tabs)) {
          // No descriptor prune here: this runs at module evaluation, before an
          // app's manifest-fed descriptors are fetched, so pruning an app tab
          // here would drop it on every reload purely on load timing. Orphaned
          // app tabs are hidden on the READ path instead (see `usePanelTabs`),
          // which also handles an app disabled mid-session and restores the tab
          // if it is re-enabled.
          out[slot] = rekeyFileTabs({
            tabs: b.tabs as PanelTab[],
            activeId: (b.activeId as string | null) ?? null,
            // Ids only: a non-string entry could become the focus on a close.
            recent: Array.isArray(b.recent)
              ? b.recent.filter(r => typeof r === 'string').slice(-MAX_RECENT)
              : undefined,
          })
        }
      } catch { /* skip malformed bucket */ }
    }
  } catch { /* enumerating storage can throw in locked-down envs */ }
  return out
}

let persistTimer: ReturnType<typeof setTimeout> | undefined
const dirtySlots = new Set<string>()
/** Persist only the slots that actually changed (one key each), debounced.
 *  Per-slot writes mean a GC'd slot key is never resurrected by an unrelated
 *  slot's mutation */
function schedulePersist(slot: string): void {
  if (typeof window === 'undefined') return
  dirtySlots.add(slot)
  clearTimeout(persistTimer)
  persistTimer = setTimeout(flushPersist, PERSIST_DEBOUNCE_MS)
}
function flushPersist(): void {
  for (const slot of dirtySlots) {
    const b = store[slot]
    if (b) safeSetItem(KEY_PREFIX + slot, serializeBucket(b))
    else if (typeof localStorage !== 'undefined') {
      try { localStorage.removeItem(KEY_PREFIX + slot) } catch { /* ignore */ }
    }
  }
  dirtySlots.clear()
}

/** Test-only: reset the module store (and its persisted copy) so each test
 *  starts from a clean strip — the module store otherwise leaks across the
 *  renderHook calls in a suite. */
export function __resetPanelTabs(): void {
  store = {}
  terminalRuling = newTerminalRuling(new Set())
  inlineDrafts.clear()
  __resetAppAutoOpen()
  tabChoices.clear()
  stoppedAt.clear()
  heldViews.clear()
  shownPanelSlot = null
  clearTimeout(persistTimer)
  dirtySlots.clear()
  if (typeof localStorage !== 'undefined') {
    try {
      const doomed: string[] = []
      for (let i = 0; i < localStorage.length; i++) {
        const k = localStorage.key(i)
        if (k && k.startsWith(KEY_PREFIX)) doomed.push(k)
      }
      for (const k of doomed) localStorage.removeItem(k)
    } catch { /* ignore */ }
  }
  for (const cb of listeners) cb()
  syncUnloadGuard()
}

/**
 * Tabbed side panel state: every view (category views, terminal) and every
 * opened document (file / diff / artifact) is a tab in one strip. Opening a document that's already open focuses its tab instead of
 * duplicating it. Content is held in the module store (not redux) to keep large
 * file bodies out of the store.
 *
 * State is bucketed PER CHAT SLOT (`slotKey`): each chat has its own strip
 * (tabs, order, focused tab), and switching chats swaps the whole strip —
 * switching back restores it exactly. Tabs opened with no active slot live in
 * a shared fallback bucket.
 *
 * The backing store is MODULE-LEVEL + localStorage-persisted (see above), so
 * the strip survives ChatPage unmounts (route changes) and page reloads. Only
 * tab metadata is persisted; document-tab content is re-fetched lazily by the
 * consumer after a reload (ChatPage's cold-tab hydration effect).
 */
export function usePanelTabs(
  slotKey: string | null = null,
  /** App-contributed tab descriptors, resolved by a caller that sits inside the
   *  React Query provider (`usePanelTabDescriptors()`). Passed in rather than
   *  read here so this hook stays provider-free: it is the strip's model for
   *  every surface, and making it require a `QueryClientProvider` would put that
   *  requirement on every consumer.
   *
   *  `undefined` means "this caller does not resolve manifests", which is NOT the
   *  same as an empty set: an app tab is then left exactly as stored, because a
   *  caller that cannot know the descriptors must never be the reason a user's
   *  persisted tab disappears. `[]` is a known-empty set and does hide app tabs. */
  panelTabDescriptors?: PanelTabDescriptor[],
  opts?: {
    /** Ids of the HOST-OWNED leading tabs (SidePanel's `leadingTabs`), in strip
     *  order: tabs that sit ahead of the pinned block, are never in the bucket,
     *  and whose bodies the host renders. The bucket holds them only as a focus
     *  (`activeId` and its history). Naming them here is what lets focus fall
     *  back to them — a fresh strip opens on `leadingIds[0]` rather than on the
     *  first pinned view, closing a tab can return to the one viewed before it,
     *  and a stored focus on any of them is never "repaired" away by `syncPinned`
     *  for not being a stored tab. Pass a module constant: the array is a
     *  dependency of the strip callbacks. */
    leadingIds?: readonly string[]
    /** A conductor mode chat (a crew root or one of its workers): the Board leads
     *  the strip and only a person moves the focus. An `automatic` open (a PR
     *  or issue link found, Pin Summary's landing, an app render opening on its
     *  own, the Git tab) adds or updates its tab and leaves the focus where it
     *  is: on the Board, or on the tab the person last clicked. */
    boardFirst?: boolean
    /** Ids of on-demand host tabs, shown only while something is open (a
     *  chat's history search): like `leadingIds`, a focus on one is never
     *  "repaired" away by `syncPinned`, but none is ever the strip's default
     *  focus, and none is persisted. Pass a module constant. */
    keepFocusIds?: readonly string[]
  },
) {
  const key = bucketKey(slotKey)
  const leadingIds = opts?.leadingIds
  const keepFocusIds = opts?.keepFocusIds
  keepFocusIds?.forEach(id => onDemandFocusIds.add(id))
  const boardFirst = !!opts?.boardFirst
  const defaultLeadingId = leadingIds?.[0] ?? null
  const bySlot = useSyncExternalStore(subscribe, getSnapshot, getSnapshot)
  const { tabs: storedTabs, activeId } = bySlot[key] ?? EMPTY_BUCKET
  // View-tab labels are re-resolved from `kind` on every read so the strip is in
  // the CURRENT language — see `localiseTitles`. Memoized on the stored array so
  // an unchanged strip keeps a stable `tabs` identity.
  //
  // An app tab whose descriptor is absent (app disabled / uninstalled / removed
  // mid-session) is HIDDEN, not deleted — the stored bucket keeps it, so
  // re-enabling the app restores it. `title` is re-projected from the live
  // descriptor so a renamed tab reflects without rewriting the bucket.
  const { tabs, prunedIds } = useMemo(() => {
    const localised = localiseTitles(storedTabs)
    const out: PanelTab[] = []
    const gone = new Set<string>()
    for (const t of localised) {
      if (!isPanelTabKind(t.kind)) { out.push(t); continue }
      // Descriptors unknown to this caller: keep the tab as stored rather than
      // treating "not resolved" as "app gone".
      if (!panelTabDescriptors) { out.push(t); continue }
      const d = panelTabDescriptor(t.kind, panelTabDescriptors)
      if (!d) { gone.add(t.id); continue } // orphan: hide until its app is present again
      out.push(t.title === d.title ? t : { ...t, title: d.title })
    }
    return { tabs: out, prunedIds: gone }
  }, [storedTabs, panelTabDescriptors])

  // If the prune above HID the stored active tab, focus the last visible tab for
  // display without rewriting the stored bucket (a re-enabled app should restore
  // its own active tab).
  //
  // Keyed on whether the ACTIVE id is one of the pruned ones, not on whether
  // anything was pruned at all. The looser test also "repaired" a stored `activeId`
  // that names no tab whatsoever — a bucket drifted by a hand-edited or
  // downgrade-written localStorage — whenever some unrelated orphan happened to be
  // pruned in the same pass. Core answers a stale `activeId` with NO active tab, not
  // with the last one, and silently focusing a tab the user did not choose is a
  // behaviour change for every strip rather than just one holding a contributed tab.
  const effectiveActiveId = useMemo(
    () => (
      activeId !== null && prunedIds.has(activeId)
        ? (tabs.length ? tabs[tabs.length - 1].id : null)
        // A strip with no stored focus opens on the host's first leading tab (a
        // fresh crewmate bucket, before `syncPinned` has written one). Without
        // leading tabs this stays the stored `null`.
        : (activeId ?? defaultLeadingId)
    ),
    [tabs, activeId, prunedIds, defaultLeadingId],
  )

  /** Apply a bucket transform to the CURRENT slot's strip. */
  const update = useCallback((fn: (b: Bucket) => Bucket, opts?: SlotChangeOpts) => {
    mutateSlot(key, fn, defaultLeadingId, opts)
  }, [key, defaultLeadingId])

  /** Add tab if its id is absent, otherwise merge patch into the existing tab;
   *  either way focus it. When `replaceId` is given (e.g. a file opened FROM
   *  the Files tab replaces that Files tab), the new tab takes the replaced
   *  tab's strip position; if the new tab already exists elsewhere, the
   *  replaced tab is simply closed. A tab choice unless `choice` is false. */
  const upsert = useCallback((tab: PanelTab, replaceId?: string, choice = true) => {
    update(b => upsertInBucket(b, tab, replaceId), { choice })
  }, [update])

  /** `automatic`: a tab created for discovery, not asked for, so it does not
   *  stop Pin Summary's landing (see `takePlainPanelShow`). After that landing,
   *  discovery updates its tab without replacing the pinned Summary focus. */
  const openView = useCallback((kind: ViewKind, opts?: { automatic?: boolean }) => {
    const automatic = !!opts?.automatic
    update(b => {
      const next = upsertInBucket(b, { id: kind, kind, title: viewTitle(kind) })
      const keepSummary = automatic && stoppedAt.get(key) === 'landed'
        && b.activeId === 'summary' && b.tabs[0]?.id === 'summary'
      const keepHeld = automatic && b.activeId !== null && heldViews.get(key) === b.activeId
      return keepSummary || keepHeld || (automatic && boardFirst) ? { ...next, activeId: b.activeId } : next
    }, { choice: !automatic })
  }, [key, update, boardFirst])

  /** Open an app-contributed body-owning tab (one instance per kind, like a
   *  view). Persists the metadata (`appName`/`appTabId`) needed to re-mount the
   *  bundle after a reload; title/icon/entry are re-read from the descriptor.
   *
   *  `slot` is stamped like `openApp` does, and for the same reason: the body is
   *  hosted from the cross-slot `useAllAppTabs` list, whose React key is
   *  `tab.slot ?? currentSlot`. Left unstamped, that fallback resolves to whichever
   *  chat is active, so the key CHANGED on a chat switch and remounted the very
   *  `AppHost` the cross-slot list exists to keep alive. */
  const openPanelTab = useCallback((d: PanelTabDescriptor) => {
    upsert({ id: d.kind, kind: d.kind, title: d.title, appName: d.appName, appTabId: d.tabId, slot: slotKey })
  }, [upsert, slotKey])

  /** Reconcile the pinned views (Changes / Artifacts / Files) to exactly the
   *  ``available`` set: its members are kept (or created), pinned to the FRONT in
   *  ``available``'s order, which is the person's dragged order
   *  (`pinnedViewOrder.ts`); a pinned view left OUT of it is removed. ``leading``
   *  views are pinned AHEAD of that block (Summary, while Pin Summary is on);
   *  one that leaves the list stays in the strip as an ordinary tab. Dynamic
   *  tabs (documents / terminal / other views) keep their order after the pinned
   *  block. No-ops when already in the target shape so it's safe to call from an
   *  effect that runs on every render. Its focus write is not a tab choice
   *  (see `takePlainPanelShow`). A reconcile that only moves the pinned views,
   *  which is all a new pinned order asks of it, is shown but not saved (see
   *  `onlyPinnedViewsMoved`).
   *
   *  The removal arm is reachable through the ARGUMENT, not through content: the
   *  one production caller passes PINNED_VIEWS whole, so it does not fire in the
   *  shipped app. See PINNED_VIEWS above.
   *
   *  Pinned edition tabs (`registerPanelTabs` with `pinned`) follow the block,
   *  always: the argument does not reach them. Each is created like
   *  `openPanelTab` creates a contributed tab, slot stamp included. */
  const syncPinned = useCallback((available: ViewKind[], leading: readonly ViewKind[] = []) => {
    update(b => {
      const block = available.filter((k, i) => PINNED_VIEWS.includes(k) && !leading.includes(k) && available.indexOf(k) === i)
      const desired = [...leading, ...block]
      const edition = pinnedEditionPanelTabs()
      const pinnedIds = new Set<string>([...PINNED_VIEWS, ...leading, ...edition.map(d => d.kind)])
      const dynamic = b.tabs.filter(t => !pinnedIds.has(t.id))
      const pinned: PanelTab[] = [
        ...desired.map(k => b.tabs.find(t => t.id === k) ?? { id: k, kind: k, title: viewTitle(k) }),
        ...edition.map(d => b.tabs.find(t => t.id === d.kind)
          ?? { id: d.kind, kind: d.kind, title: d.title, appName: d.appName, appTabId: d.tabId, slot: slotKey }),
      ]
      const nextTabs = [...pinned, ...dynamic]
      // Refocus if the active tab was a pinned view that just went away. Any of
      // the host's leading tabs is a valid focus even though none is a stored
      // tab, so such a focus is KEPT.
      //
      // With nothing to keep, what gets written depends on whether the host HAS
      // leading tabs. With them, the strip is left with NO stored focus and the
      // read path derives one (`effectiveActiveId` resolves null to
      // `defaultLeadingId`): writing the default here would persist a DERIVED
      // value, and a derived value in storage outlives its derivation -- the tab
      // that led on the build which first opened this strip would stay its focus
      // for good, so a later change of which tab a surface opens on would reach
      // only the strips nobody had opened yet. A bucket written by a build that
      // DID persist it keeps that focus: once stored, a leading-tab focus is
      // indistinguishable from a click on that chip, and clearing it on a guess
      // would throw away a choice the person made.
      // Without leading tabs there is nothing to derive from on read, so the
      // first pinned view is still written, exactly as before.
      const keep = b.activeId && (leadingIds?.includes(b.activeId) || keepFocusIds?.includes(b.activeId) || nextTabs.some(t => t.id === b.activeId))
        ? b.activeId
        : null
      const activeId = keep
        ?? (leadingIds?.length ? null : (nextTabs.length ? nextTabs[0].id : null))
      // Bail if nothing actually changed (id sequence + focus) — avoids churn.
      const sameOrder = nextTabs.length === b.tabs.length
        && nextTabs.every((t, i) => t.id === b.tabs[i].id)
      if (sameOrder && activeId === b.activeId) return b
      return { tabs: nextTabs, activeId }
    }, { persist: (prev, next) => !onlyPinnedViewsMoved(prev, next) })
  }, [update, leadingIds, keepFocusIds, slotKey])

  const openFile = useCallback((path: string, content: string, slot: string | null = null, opts?: { replaceId?: string; line?: number; endLine?: number; diffMode?: boolean; binary?: boolean; partial?: PartialCause | false; placeholder?: boolean; hold?: boolean }) => {
    // `revealLine` is always present in the object, `undefined` when absent:
    // `upsert` merges onto an existing tab with a spread, which only overwrites
    // keys the incoming object HAS. Omitting it would leave a previous chip's
    // line on the tab, so a later plain click on the same file would re-jump to
    // a line the user did not ask for.
    const reveal = opts?.line != null ? { line: opts.line, endLine: opts.endLine, nonce: nextRevealNonce() } : undefined
    // Write into the bucket that OWNS the file, keyed by `slot`, not the strip's
    // bound `key`. The two are the same on every host but split view, where one
    // opener is shared across panes and `slot` is the pane's own session
    // (#9921): stamping the tab `slot: B` while storing it in the bound slot A's
    // bucket would hide the tab the moment B became active (it lives in A's
    // bucket, keyed elsewhere). Routing the mutation to `bucketKey(slot)` keeps
    // the stamp and the bucket the SAME slot. `null` slot keeps the bound key.
    const target = slot !== null ? bucketKey(slot) : key
    // Only the bound bucket shows this host's leading tab when unfocused.
    mutateSlot(target, b => {
      const prev = b.tabs.find(t => t.id === fileTabId(path))
      // An open tab keeps the spelling it was opened with: its panel keys the
      // unsent comment and instruction drafts by `tab.path`, so a respelling
      // would hide them.
      const tabPath = prev?.path ?? path
      if (prev && prev.content !== prev.savedContent) {
        // The tab holds edits that were never saved (its buffer differs from
        // its saved baseline; a baseline-less tab with a buffer — legacy or
        // restored-but-not-yet-hydrated — counts the same way). Re-opening
        // must FOCUS it, not revert it: the disk bytes in `content` here are
        // not what the user was looking at, and silently replacing the buffer
        // destroyed their work with no prompt and no undo. Everything EXCEPT
        // the buffer and its baseline is refreshed (focus, reveal target,
        // slot, diff-mode preference). The verdict describes the bytes the TAB
        // holds; a dirty tab holds the user's text (a binary tab has
        // content === savedContent === '' and cannot be dirty), so the editor
        // must stay reachable and the incoming disk verdict is NOT applied
        // here. That verdict only reaches the tab through a path that replaces
        // the buffer: a clean reopen (branch below), or Cancel/Refresh in
        // MarkdownPanel.readFromDisk, which patch both content and verdict.
        return upsertInBucket(b, {
          id: fileTabId(path), kind: 'file', title: basename(tabPath), path: tabPath, slot,
          revealLine: reveal,
          ...(opts?.diffMode != null ? { diffMode: opts.diffMode } : {}),
        }, opts?.replaceId)
      }
      return upsertInBucket(b, {
        id: fileTabId(path), kind: 'file', title: basename(tabPath), path: tabPath, content, slot,
        savedContent: content,
        // Always present, `undefined` when absent: `upsert` spreads onto an
        // existing tab, so omitting it would leave a previous read's verdict on
        // a tab whose file has since been replaced by a text one.
        binary: opts?.binary,
        partial: opts?.partial,
        placeholder: opts?.placeholder,
        revealLine: reveal,
        ...(opts?.diffMode != null ? { diffMode: opts.diffMode } : {}),
      }, opts?.replaceId)
    }, target === key ? defaultLeadingId : null, { choice: true })
    // `hold`: as in `openFolder` — a split pane opens this in its own chat's
    // strip while the panel switches to that chat, whose history loads after.
    if (opts?.hold) heldViews.set(target, fileTabId(path))
  }, [key, defaultLeadingId])

  /** Open (and focus) a file's WORKING-TREE DIFF as its own tab, keyed
   *  `wtdiff:${path}` so it coexists with the plain `file:${path}` tab instead
   *  of flipping it into diff mode (#9695). Rendered through the same
   *  `MarkdownPanel` path as a file tab — the working-tree diff IS that panel in
   *  diff mode — so this is a file-shaped tab opened in diff mode under a distinct
   *  identity. The body is re-fetchable (file re-read from disk; diff is the
   *  current working tree), so it persists and self-hydrates like a file tab,
   *  unlike the turn-snapshot `diff:` tab.
   *
   *  Read-only: a wtdiff tab renders the working-tree diff view-only (no editor,
   *  no in-tab flip to an editable view), so it is never dirty. The `file:` tab
   *  is the one editable buffer per path. A re-open FOCUSES the existing tab and
   *  refreshes its disk content, since there are no unsaved edits to preserve. */
  const openWorkingTreeDiff = useCallback((path: string, content: string, slot: string | null = null, opts?: { binary?: boolean; partial?: PartialCause | false; placeholder?: boolean }) => {
    // Same slot/bucket routing as openFile (see its note): the stamp and the
    // bucket must name the same slot, and a `null` slot keeps the bound key.
    const target = slot !== null ? bucketKey(slot) : key
    // A distinct title from the turn-snapshot `diff:` tab ("name - Diff"): the
    // working-tree view reads "name (working tree)" so two coexisting diff tabs
    // for one file — and the pinned "Changes" view — are not mistaken for each
    // other (#9695).
    const title = i18nT('hooks.usePanelTabs.workingTreeDiff', { name: basename(path) })
    // A `wtdiff` tab is a READ-ONLY working-tree diff (SidePanel renders it with
    // MarkdownPanel's `readOnly`), so its buffer is never edited and can never be
    // dirty. Re-opening therefore always refreshes it to the latest disk read —
    // there is no unsaved buffer to preserve, and deliberately no editable second
    // buffer that a save could race (#9695). The plain `file:` tab is the single
    // editable buffer for the path.
    mutateSlot(target, b => upsertInBucket(b, {
      id: `wtdiff:${path}`, kind: 'wtdiff', title, path, content, slot,
      savedContent: content,
      binary: opts?.binary,
      partial: opts?.partial,
      placeholder: opts?.placeholder,
      diffMode: true,
    }), target === key ? defaultLeadingId : null, { choice: true })
  }, [key, defaultLeadingId])

  const openDiff = useCallback((path: string, modified: string, original = '') => {
    upsert({ id: `diff:${path}`, kind: 'diff', title: i18nT('hooks.usePanelTabs.diff', { name: basename(path) }), path, modified, original, snapshotSlot: undefined, snapshotChange: undefined })
  }, [upsert])

  /** The same `diff:<path>` tab for a chat edit held as stored whole sides:
   *  no texts, the chat's slot and the edit's identity (`change`), so the body
   *  reads the gateway's paged diff of that edit against the chat's snapshot.
   *  Re-opening either kind replaces the other. */
  const openSnapshotDiff = useCallback((path: string, slot: string, change: string) => {
    upsert({ id: `diff:${path}`, kind: 'diff', title: i18nT('hooks.usePanelTabs.diff', { name: basename(path) }), path, snapshotSlot: slot, snapshotChange: change, modified: undefined, original: undefined })
  }, [upsert])

  /** Open a directory listing as its own tab. Keyed `folder:${path}` so a
   *  directory and a same-named file never collide on id, and so re-opening the
   *  same directory focuses the existing tab instead of stacking duplicates. */
  const openFolder = useCallback((path: string, slot: string | null = null, opts?: { hold?: boolean }) => {
    // Same slot/bucket routing as openFile (see its note).
    const target = slot !== null ? bucketKey(slot) : key
    const id = `folder:${path}`
    mutateSlot(target, b => upsertInBucket(b, {
      id, kind: 'folder', title: basename(path), path, slot,
    }), target === key ? defaultLeadingId : null, { choice: true })
    // `hold`: as in `openPanelView` — a split pane opens this in its own chat's
    // strip just before switching to it, and that chat's history loads after.
    if (opts?.hold) heldViews.set(target, id)
  }, [key, defaultLeadingId])

  /** Open (or refocus) the app tab hosting one MCP App render. Keyed by
   *  tool-call id, so a re-render of the same app reuses its tab instead of
   *  stacking duplicates.
   *
   *  Bounded by MAX_APP_TABS_PER_CHAT with least-recently-used eviction. The cap
   *  runs INSIDE `update` rather than against the `tabs` closure — unlike
   *  `openTerminal`, this is called from an effect that loops over every pending
   *  render, so two same-tick opens would both read a stale pre-insert `tabs` and
   *  each conclude there was room. The currently-focused tab is never a candidate
   *  (belt-and-braces: focus stamping already sorts it last). */
  const openApp = useCallback((toolCallId: string, title: string, slot: string | null = null, opts?: { automatic?: boolean; spoolId?: string }) => {
    const id = `app:${toolCallId}`
    // A conductor mode chat keeps its focus when a render opens on its own (see `boardFirst`).
    const keepFocus = !!opts?.automatic && boardFirst
    update(b => {
      const now = Date.now()
      const i = b.tabs.findIndex(t => t.id === id)
      if (i !== -1) {
        const next = b.tabs.slice()
        next[i] = { ...next[i], title, appToolCallId: toolCallId, appSpoolId: opts?.spoolId, slot, appActiveAt: now }
        return { tabs: next, activeId: keepFocus ? b.activeId : id }
      }
      let kept = b.tabs
      // Count EVERY app tab toward the budget (including the focused one), but
      // only ever evict from the unfocused ones.
      //
      // There is deliberately NO "spare the tabs the user worked in" exemption. An
      // earlier version exempted tabs marked visited, which protected the WRONG set:
      // auto-open focuses a tab without marking it visited, so the frame a user is
      // most likely to draw in — the one that just appeared — was the first evicted,
      // while a tab they merely clicked and left was kept. A null-origin sandboxed
      // frame cannot be asked whether its canvas is dirty, so no proxy for that is
      // available; a bound that is honest about evicting beats a heuristic that
      // claims to protect work and does not. Eviction stays recoverable: the payload
      // survives in `chat.mcpApps`, so the chat bubble's control rebuilds the frame.
      const allApps = kept.filter(t => t.kind === 'app')
      const need = allApps.length + 1 - MAX_APP_TABS_PER_CHAT
      if (need > 0) {
        // `slice(0, need)` stops short when there are not enough discardable
        // frames, leaving the set temporarily over the cap rather than throwing
        // away work. That is bounded anyway: a frame unmounts once its payload
        // is evicted, and payloads are already capped by MCP_APPS_PER_SLOT_MAX.
        const doomed = new Set(
          allApps
            .filter(t => t.id !== b.activeId)
            .sort((x, y) => (x.appActiveAt ?? 0) - (y.appActiveAt ?? 0))
            .slice(0, need)
            .map(t => t.id),
        )
        kept = kept.filter(t => !doomed.has(t.id))
      }
      const tab: PanelTab = { id, kind: 'app', title, appToolCallId: toolCallId, appSpoolId: opts?.spoolId, slot, appActiveAt: now }
      return { tabs: [...kept, tab], activeId: keepFocus ? b.activeId : id }
    }, { choice: !keepFocus })
  }, [update, boardFirst])

  const openArtifact = useCallback((art: { slug: string; kind: Artifact['kind']; title?: string }, content: string, slot: string | null = null) => {
    upsert({ id: `artifact:${art.slug}`, kind: 'artifact', title: art.title ?? art.slug, artifactSlug: art.slug, artifactKind: art.kind, content, slot })
  }, [upsert])

  /** Patch fields on an existing tab WITHOUT focusing it (live content/query
   *  hydration — e.g. MarkdownPanel edits, artifact query resolving). */
  const patchTab = useCallback((id: string, patch: Partial<PanelTab>) => {
    update(b => {
      const i = b.tabs.findIndex(t => t.id === id)
      if (i === -1) return b
      const next = b.tabs.slice()
      next[i] = { ...next[i], ...patch }
      return { ...b, tabs: next }
    })
  }, [update])

  const closeTab = useCallback((id: string) => {
    update(b => {
      const i = b.tabs.findIndex(t => t.id === id)
      if (i === -1) return b
      const next = b.tabs.filter(t => t.id !== id)
      if (b.activeId !== id) return { tabs: next, activeId: b.activeId }
      // Closing the focused tab returns to the tab viewed before it, which may
      // be one of the host's leading tabs. A tab hidden because its app is gone
      // is skipped: it stays stored, but the strip cannot show it. With none to
      // return to, a host with leading tabs rests on its first one (what a
      // fresh strip shows), and a host without them takes the left neighbour,
      // then the right.
      const back = b.recent?.findLast(r => (next.some(t => t.id === r) && !prunedIds.has(r)) || !!leadingIds?.includes(r))
      const neighbour = next.length === 0 ? null : (next[i - 1] ?? next[i] ?? next[next.length - 1]).id
      return { tabs: next, activeId: back ?? defaultLeadingId ?? neighbour }
    })
  }, [update, leadingIds, defaultLeadingId, prunedIds])

  const closeAll = useCallback(() => { update(() => ({ tabs: [], activeId: null })) }, [update])

  /** Focus a tab. Focusing an app tab stamps `appActiveAt` so the warm-set cap
   *  evicts by least-recent USE rather than by open order. Other kinds take the
   *  identity-preserving path so consumers memoizing on a tab don't churn. */
  const setActive = useCallback((id: string | null) => {
    update(b => {
      const i = id ? b.tabs.findIndex(t => t.id === id) : -1
      if (i === -1 || b.tabs[i].kind !== 'app') return { ...b, activeId: id }
      const next = b.tabs.slice()
      next[i] = { ...next[i], appActiveAt: Date.now() }
      return { tabs: next, activeId: id }
    }, { choice: true })
  }, [update])

  /** Replace the tab order wholesale (drag-to-reorder in the strip). */
  /** Apply a reorder of the VISIBLE tabs to the stored bucket.
   *
   *  `next` is the caller's list, which is `tabs` — the pruned, visible projection.
   *  A stored tab whose descriptor is absent (app disabled mid-session) is hidden
   *  from that list on purpose, so writing `next` over the bucket wholesale would
   *  DELETE it, and the "hidden, not deleted, so re-enabling the app restores it"
   *  contract above would hold only until the user next dragged a tab.
   *
   *  So the visible SLOTS — the stored positions of the tabs the caller could see —
   *  are refilled in `next`'s order, and every other stored tab keeps its own index.
   *  A tab in `next` that the bucket does not hold (opened in the same tick as the
   *  drag) is appended rather than dropped. */
  const setOrder = useCallback((next: PanelTab[]) => {
    update(b => {
      const visible = new Set(next.map(t => t.id))
      const out: PanelTab[] = []
      let i = 0
      for (const stored of b.tabs) {
        if (visible.has(stored.id) && i < next.length) out.push(next[i++])
        else out.push(stored)
      }
      for (; i < next.length; i++) out.push(next[i])
      return { ...b, tabs: out }
    })
  }, [update])

  /** Open a NEW terminal tab (its own PTY session). Unlike singleton views,
   *  every call mints a fresh session so a chat can hold several shells; the
   *  per-slot bucketing makes those sessions chat-specific automatically.
   *  No per-chat cap: the gateway's ceiling refuses a shell past it, and that
   *  tab says so. Returns the session id to connect / run against. */
  const openTerminal = useCallback((opts?: { cwd?: string; remoteSlot?: string; title?: string }): string => {
    // Cryptographically-strong id — a terminal session id is a security token
    // that addresses a live PTY, so it must not come from Math.random().
    // secureRandomId() uses crypto.randomUUID in a secure context and a
    // crypto.getRandomValues fallback when the dashboard is served over plain
    // HTTP from a non-loopback address (where randomUUID is undefined).
    const sessionId = secureRandomId()
    upsert({
      id: `terminal:${sessionId}`, kind: 'terminal',
      title: opts?.cwd ? basename(opts.cwd) : 'Terminal',
      ...(opts?.title ? { title: opts.title } : {}),
      sessionId, cwd: opts?.cwd,
      ...(opts?.remoteSlot ? { remoteSlot: opts.remoteSlot } : {}),
    })
    return sessionId
  }, [upsert])

  const activeTab = useMemo(() => tabs.find(t => t.id === effectiveActiveId) ?? null, [tabs, effectiveActiveId])

  return useMemo(() => ({
    tabs, activeId: effectiveActiveId, activeTab,
    openView, openPanelTab, openTerminal, openFile, openWorkingTreeDiff, openDiff, openSnapshotDiff, openArtifact, openFolder, openApp,
    patchTab, closeTab, closeAll, setActive, setOrder, syncPinned,
    hasTabs: tabs.length > 0,
    boardFirst,
  }), [boardFirst, tabs, effectiveActiveId, activeTab, openView, openPanelTab, openTerminal, openFile, openWorkingTreeDiff, openDiff, openSnapshotDiff, openArtifact, openFolder, openApp, patchTab, closeTab, closeAll, setActive, setOrder, syncPinned])
}
