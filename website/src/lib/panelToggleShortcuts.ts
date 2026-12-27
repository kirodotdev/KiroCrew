import { isMac } from '../utils/platform'
import { safeGetItem } from '../utils/safeStorage'
import { savePrefExplicitly } from './uiPrefs'
import {
  chordMatchesEvent,
  isValidChord,
  normalizeChord,
  type QuickSearchChord as Chord,
} from './quickSearchShortcut'

/**
 * User-rebindable shortcuts that toggle the four dashboard panels: the left
 * navigation rail, the chat session list, the right-hand activity/side panel,
 * and the docked terminal — plus the docked terminal's tab commands and the
 * key that stops the open chat's reply.
 *
 * The chord machinery (recording, matching, platform-neutral `mod`, key-cap
 * rendering) is shared verbatim with {@link ./quickSearchShortcut}; this module
 * only adds the multi-binding storage and the one thing quick-search never
 * needed — a real UNBOUND state, so a user can clear a toggle to nothing.
 *
 * Storage holds OVERRIDES only, never the resolved bindings: a panel absent from
 * the map falls back to its {@link DEFAULT_PANEL_TOGGLE_BINDINGS} entry (so a
 * later change to a code default reaches every user who never touched it), while
 * an explicit `null` is a deliberate "unbound" the loader must preserve rather
 * than collapse back to the default. Writers broadcast
 * {@link PANEL_TOGGLE_SHORTCUTS_EVENT} so the live keydown handler and the
 * Settings / Alt+K display surfaces re-read without a reload, mirroring the
 * quick-search preference.
 */

export type { Chord as PanelToggleChord }

/** localStorage key holding the JSON-serialized {@link PanelToggleOverrides}. */
export const PANEL_TOGGLE_SHORTCUTS_KEY = 'mc-panel-toggle-shortcuts'

/** Window event dispatched after a binding changes, so live readers refresh. */
export const PANEL_TOGGLE_SHORTCUTS_EVENT = 'mc-panel-toggle-shortcuts-changed'

export type PanelToggleId = 'left-sidebar' | 'session-panel' | 'side-panel' | 'terminal' | 'terminal-new'
  | 'terminal-close' | 'terminal-prev' | 'terminal-next' | 'side-terminal' | 'stop-turn'
  | 'recent-day' | 'recent-week' | 'recent-off'
  | 'quote-last-reply' | 'copy-last-reply-markdown' | 'copy-last-reply-rich' | 'copy-last-reply-command'
  | 'terminal-clear'

/**
 * The rebindable panel commands, in display order. All but the terminal tab
 * commands TOGGLE a panel; `terminal-new` is VS Code's "Create New Terminal" —
 * it opens the docked terminal if needed and adds a tab, so pressing it twice
 * gives two shells rather than closing the panel. `terminal-close`,
 * `terminal-prev` and `terminal-next` close the docked panel's active tab or
 * select its neighbour (wrapping), like its × and a click on a tab. They live
 * here because they need exactly this machinery (a rebindable chord that
 * survives terminal focus). `side-terminal`
 * shows this session's terminal in the side panel, or hides the panel when that
 * terminal is already showing; hiding never closes the tab, so the shell lives.
 * `stop-turn` stops the open main chat's running reply, the same press as its
 * Stop button (see {@link requestStopTurn}); it sits here for the rebindable,
 * unbound-by-default chord and is not a panel toggle.
 * `recent-day`, `recent-week` and `recent-off` set the session list's Recent
 * filter to its 1 day or 1 week preset, or turn it off (see
 * {@link requestRecentFilter}); they ship unbound, so a person can put them on a
 * free key (#49980).
 * `quote-last-reply`, `copy-last-reply-markdown`, `copy-last-reply-rich` and
 * `copy-last-reply-command` act on the open main chat's latest finished reply,
 * as its Quote, Copy as Markdown, Copy as rich text and inline copy chips do
 * (see {@link requestReplyAction}); they ship unbound, like the Recent keys.
 * `terminal-clear` is VS Code's "Terminal: Clear" (see
 * {@link TERMINAL_FOCUS_PANEL_TOGGLE_IDS}). It is last so it never shadows
 * another id bound to the same chord in the first-match walk.
 */
export const PANEL_TOGGLE_IDS: readonly PanelToggleId[] = ['left-sidebar', 'session-panel', 'side-panel', 'terminal', 'terminal-new', 'terminal-close', 'terminal-prev', 'terminal-next', 'side-terminal', 'stop-turn', 'recent-day', 'recent-week', 'recent-off', 'quote-last-reply', 'copy-last-reply-markdown', 'copy-last-reply-rich', 'copy-last-reply-command', 'terminal-clear']

/** The ids that act on the docked terminal — hidden wherever the terminal is disabled. */
export const TERMINAL_PANEL_TOGGLE_IDS: ReadonlySet<PanelToggleId> = new Set<PanelToggleId>(['terminal', 'terminal-new', 'terminal-close', 'terminal-prev', 'terminal-next', 'side-terminal', 'terminal-clear'])

/**
 * The ids answered by the FOCUSED terminal's own key handler, and by nothing
 * else. This is VS Code's `when: terminalFocus` keybinding context: clearing acts
 * on one particular shell, the one holding focus, so outside a terminal the chord
 * is not the dashboard's to claim and falls through to whatever else is bound to
 * it. That is what lets ⌘K / Ctrl+K clear the terminal while Search Everywhere
 * keeps ⌘K everywhere else: the terminal's handler runs at the xterm textarea,
 * before the window-level palette listener, and stops the keystroke there.
 *
 * Unlike {@link PANEL_TOGGLES_SKIPPING_SHELL} these need no capture-phase
 * listener, because the handler that owns them IS the terminal's.
 */
export const TERMINAL_FOCUS_PANEL_TOGGLE_IDS: ReadonlySet<PanelToggleId> = new Set<PanelToggleId>(['terminal-clear'])

/**
 * Factory-default binding per panel. `mod` is the platform primary modifier —
 * Cmd on macOS, Ctrl on Windows/Linux — so the session/side defaults read as ⌘B
 * / ⌘\ on a Mac and Ctrl+B / Ctrl+\ elsewhere. The bound defaults are
 * collision-free against the built-in chords in `useKeyboardShortcuts`.
 *
 * The left sidebar, the terminal tab commands and the side-panel terminal ship
 * UNBOUND (`null`): the user opts in by recording a chord in Settings.
 *
 * The two terminal commands ship VS Code's chords: ⌃` toggles the terminal and
 * ⌃⇧` adds a new one. Literal Control on every platform, which is what VS Code
 * binds on macOS too (not ⌘). They are stored as `ctrl` rather than `mod` so a
 * Mac reads ⌃`, not ⌘`; off macOS `ctrl` and `mod` are the same key. Customers
 * moving from VS Code reach for them by habit.
 *
 * The cost, stated so it stays deliberate: {@link PANEL_TOGGLES_SKIPPING_SHELL}
 * takes both chords from the PTY, so each default spends one shell keystroke.
 * ⌃` / ⌃⇧` are the cheapest available — at most a NUL (readline's rarely used
 * `set-mark`), the same keystrokes VS Code itself takes from its terminal. The
 * alternatives were rejected: ⌘J / Ctrl+J (VS Code's Toggle Panel) is `^J` off
 * macOS, readline's `accept-line`, so pressing it instead of Enter would close
 * the panel mid-command; ⌘` and ⌘⇧` are the macOS window cyclers, which the OS
 * handles before the page sees them. A user who wants a keystroke back clears
 * the binding in Settings → Shortcuts.
 */
export const DEFAULT_PANEL_TOGGLE_BINDINGS: Record<PanelToggleId, Chord | null> = {
  'left-sidebar': null,
  'session-panel': { key: 'b', mod: true },
  'side-panel': { key: '\\', mod: true },
  'terminal': { key: '`', ctrl: true },
  'terminal-new': { key: '`', ctrl: true, shift: true },
  'terminal-close': null,
  'terminal-prev': null,
  'terminal-next': null,
  'side-terminal': null,
  // Unbound: the Stop button is the one default way to stop a reply
  // (docs/decisions/2026-12-08-a-person-may-bind-a-stop-key-in-settings-shortcuts.md).
  'stop-turn': null,
  // Unbound: they are reached through the filter menu today, and no default
  // chord is free on every layout.
  'recent-day': null,
  'recent-week': null,
  'recent-off': null,
  // Unbound: the reply's own buttons are the default way, and the free chords
  // left (#56008 names none) differ per layout.
  'quote-last-reply': null,
  'copy-last-reply-markdown': null,
  'copy-last-reply-rich': null,
  'copy-last-reply-command': null,
  // Unbound: ⌘K is Search Everywhere's default and Ctrl+K is the shell's kill-line.
  'terminal-clear': null,
}

/**
 * User overrides. A present key wins over the default — including an explicit
 * `null`, which means the user cleared that toggle to unbound. An absent key
 * falls through to {@link DEFAULT_PANEL_TOGGLE_BINDINGS}.
 */
export type PanelToggleOverrides = Partial<Record<PanelToggleId, Chord | null>>

/**
 * The panels whose chord SKIPS THE SHELL — i.e. still fires while an embedded
 * terminal holds focus, instead of being conceded to the PTY.
 *
 * Everything else yields, because a keystroke aimed at a shell belongs to the
 * shell. The terminal toggle is the exception that has to be made: opening that
 * panel focuses its own terminal, so conceding there would leave the chord able
 * to open the panel and never close it. New-terminal joins it for the same
 * reason VS Code lists it: the user presses it from inside a shell to get a
 * second one.
 * The side-panel terminal toggle joins for the toggle's reason: its second press
 * comes from inside the shell it just showed. The tab commands join because a
 * shell is where the user is when they want the next one, or this one gone.
 *
 * This mirrors VS Code's `terminal.integrated.commandsToSkipShell` — a per-COMMAND
 * allowlist rather than a per-key rule, so the small set of workbench commands
 * that must survive terminal focus is stated as data next to the bindings it
 * qualifies. A future panel with the same need joins the set instead of adding a
 * second special case to the keydown handler.
 */
export const PANEL_TOGGLES_SKIPPING_SHELL: ReadonlySet<PanelToggleId> = new Set<PanelToggleId>(['terminal', 'terminal-new', 'terminal-close', 'terminal-prev', 'terminal-next', 'side-terminal'])

function isPanelToggleId(id: string): id is PanelToggleId {
  return (PANEL_TOGGLE_IDS as readonly string[]).includes(id)
}

/**
 * Read the stored overrides, dropping any malformed entry rather than throwing.
 * A per-panel value survives only if it is `null` (unbound) or a valid chord;
 * anything else — a bad key, an unknown panel id, a non-object payload — is
 * discarded so a corrupt or hostile entry degrades to the code default rather
 * than breaking keyboard input.
 */
export function loadPanelToggleOverrides(): PanelToggleOverrides {
  const raw = safeGetItem(PANEL_TOGGLE_SHORTCUTS_KEY)
  if (!raw) return {}
  const out: PanelToggleOverrides = {}
  try {
    const parsed = JSON.parse(raw) as Record<string, unknown> | null
    if (!parsed || typeof parsed !== 'object') return {}
    for (const [id, value] of Object.entries(parsed)) {
      if (!isPanelToggleId(id)) continue
      if (value === null) out[id] = null
      else if (isValidChord(value as Partial<Chord>)) out[id] = normalizeChord(value as Chord)
    }
  } catch {
    return {}
  }
  return out
}

/** The effective binding for a panel: an override if present (even `null`), else the default. */
export function resolvePanelToggleBinding(id: PanelToggleId, overrides: PanelToggleOverrides): Chord | null {
  return Object.prototype.hasOwnProperty.call(overrides, id)
    ? overrides[id] ?? null
    : DEFAULT_PANEL_TOGGLE_BINDINGS[id]
}

/** The effective binding for every panel — convenience for display surfaces. */
export function resolvePanelToggleBindings(overrides: PanelToggleOverrides): Record<PanelToggleId, Chord | null> {
  return {
    'left-sidebar': resolvePanelToggleBinding('left-sidebar', overrides),
    'session-panel': resolvePanelToggleBinding('session-panel', overrides),
    'side-panel': resolvePanelToggleBinding('side-panel', overrides),
    'terminal': resolvePanelToggleBinding('terminal', overrides),
    'terminal-new': resolvePanelToggleBinding('terminal-new', overrides),
    'terminal-close': resolvePanelToggleBinding('terminal-close', overrides),
    'terminal-prev': resolvePanelToggleBinding('terminal-prev', overrides),
    'terminal-next': resolvePanelToggleBinding('terminal-next', overrides),
    'side-terminal': resolvePanelToggleBinding('side-terminal', overrides),
    'stop-turn': resolvePanelToggleBinding('stop-turn', overrides),
    'recent-day': resolvePanelToggleBinding('recent-day', overrides),
    'recent-week': resolvePanelToggleBinding('recent-week', overrides),
    'recent-off': resolvePanelToggleBinding('recent-off', overrides),
    'quote-last-reply': resolvePanelToggleBinding('quote-last-reply', overrides),
    'copy-last-reply-markdown': resolvePanelToggleBinding('copy-last-reply-markdown', overrides),
    'copy-last-reply-rich': resolvePanelToggleBinding('copy-last-reply-rich', overrides),
    'copy-last-reply-command': resolvePanelToggleBinding('copy-last-reply-command', overrides),
    'terminal-clear': resolvePanelToggleBinding('terminal-clear', overrides),
  }
}

/**
 * Set one panel's binding and broadcast the change. `null` clears it to unbound;
 * a chord is normalized and stored. A non-null chord with no `mod`/`ctrl`/`alt`
 * modifier is refused (returns false, storage untouched) — a bare-key binding
 * would fire mid-typing. Only the one panel's entry changes; the others are
 * preserved.
 */
export function setPanelToggleBinding(id: PanelToggleId, chord: Chord | null): boolean {
  if (chord !== null && !isValidChord(chord)) return false
  const overrides = loadPanelToggleOverrides()
  overrides[id] = chord === null ? null : normalizeChord(chord)
  const ok = savePrefExplicitly(PANEL_TOGGLE_SHORTCUTS_KEY, JSON.stringify(overrides))
  if (typeof window !== 'undefined') {
    window.dispatchEvent(new Event(PANEL_TOGGLE_SHORTCUTS_EVENT))
  }
  return ok
}

/**
 * The panel whose resolved binding matches this keydown, or `null` for none.
 * Unbound panels never match. First match wins — there is no collision guard, so
 * if a user rebinds two panels to the same chord the earlier id in
 * {@link PANEL_TOGGLE_IDS} takes it. `mac` is injectable for testing both
 * platform behaviours, matching `chordMatchesEvent`.
 */
export function matchPanelToggleEvent(
  e: Pick<KeyboardEvent, 'code' | 'key' | 'metaKey' | 'ctrlKey' | 'altKey' | 'shiftKey'>,
  overrides: PanelToggleOverrides,
  mac: boolean = isMac,
): PanelToggleId | null {
  for (const id of PANEL_TOGGLE_IDS) {
    const binding = resolvePanelToggleBinding(id, overrides)
    if (binding && chordMatchesEvent(e, binding, mac)) return id
  }
  return null
}

/**
 * Whether this keydown is the user's `terminal-clear` chord. Checks that one
 * binding, not the first-match walk, so the terminal's own command wins inside a
 * terminal whatever the id order. Overrides are read live by default.
 */
export function isTerminalClearEvent(
  e: Pick<KeyboardEvent, 'code' | 'key' | 'metaKey' | 'ctrlKey' | 'altKey' | 'shiftKey'>,
  overrides: PanelToggleOverrides = loadPanelToggleOverrides(),
  mac: boolean = isMac,
): boolean {
  const binding = resolvePanelToggleBinding('terminal-clear', overrides)
  return !!binding && chordMatchesEvent(e, binding, mac)
}

/** A ready, visible panel toggles its terminal; otherwise the chat page reveals
 *  a closed/search-covered panel and focuses an existing, restored terminal. */
export const TOGGLE_SIDE_TERMINAL_EVENT = 'mc:toggle-side-terminal'

/** What a terminal tab chord asks of the docked panel's tab strip. */
export type TerminalTabCommand = 'close' | 'prev' | 'next'

/** Window event, `detail` a {@link TerminalTabCommand}, answered by the docked
 *  panel's tab strip while it is showing. */
export const TERMINAL_TAB_COMMAND_EVENT = 'mc:terminal-tab-command'

/** Window event, `detail` a {@link StopTurnRequest}, answered by the open main
 *  chat's message box while a reply runs there. */
export const STOP_TURN_EVENT = 'mc:stop-turn'

export interface StopTurnRequest {
  /** The keydown is a held key's auto-repeat: claim it, but do not press Stop again. */
  repeat: boolean
}

/**
 * Ask the open main chat to stop its running reply, as a press on its Stop
 * button would. Returns whether a chat claimed the request (it calls
 * `preventDefault()` on the event), so the caller claims the keystroke only
 * then: with no reply running nothing answers and the chord stays the page's.
 */
export function requestStopTurn(repeat: boolean): boolean {
  if (typeof window === 'undefined') return false
  const event = new CustomEvent<StopTurnRequest>(STOP_TURN_EVENT, { cancelable: true, detail: { repeat } })
  return !window.dispatchEvent(event)
}

/** Window event, `detail` a {@link RecentFilterRequest}, answered by the session
 *  list while it is mounted. */
export const RECENT_FILTER_EVENT = 'mc:recent-filter'

export interface RecentFilterRequest {
  /** The window to pick, as the filter menu's preset of that length does; `null` turns the filter off. */
  windowMs: number | null
}

const DAY_MS = 24 * 60 * 60 * 1000

/** The Recent filter window each Recent shortcut picks; `null` turns the filter off. */
export const RECENT_FILTER_SHORTCUT_WINDOWS: Readonly<Partial<Record<PanelToggleId, number | null>>> = {
  'recent-day': DAY_MS,
  'recent-week': 7 * DAY_MS,
  'recent-off': null,
}

/**
 * Ask the session list to set its Recent filter, as picking the preset in its
 * filter menu (or turning the chip off) would. Returns whether a list claimed
 * the request (it calls `preventDefault()` on the event), so the caller claims
 * the keystroke only then: with no session list mounted the chord stays the page's.
 */
export function requestRecentFilter(windowMs: number | null): boolean {
  if (typeof window === 'undefined') return false
  const event = new CustomEvent<RecentFilterRequest>(RECENT_FILTER_EVENT, { cancelable: true, detail: { windowMs } })
  return !window.dispatchEvent(event)
}

/** What a reply shortcut asks of the open main chat's latest finished reply. */
export type ReplyAction = 'quote' | 'copy-markdown' | 'copy-rich' | 'copy-command'

/** Window event, `detail` a {@link ReplyActionRequest}, answered by the open main
 *  chat's latest finished reply. */
export const REPLY_ACTION_EVENT = 'mc:reply-action'

export interface ReplyActionRequest {
  action: ReplyAction
  /** The keydown is a held key's auto-repeat: claim it, but act only once. */
  repeat: boolean
}

/** The reply action each reply shortcut asks for. */
export const REPLY_ACTION_SHORTCUTS: Readonly<Partial<Record<PanelToggleId, ReplyAction>>> = {
  'quote-last-reply': 'quote',
  'copy-last-reply-markdown': 'copy-markdown',
  'copy-last-reply-rich': 'copy-rich',
  'copy-last-reply-command': 'copy-command',
}

/**
 * Ask the open main chat's latest finished reply to run one of its own actions,
 * as a press on that button or chip would. Returns whether a reply claimed the
 * request (it calls `preventDefault()` on the event), so the caller claims the
 * keystroke only then: with no such reply the chord stays the page's.
 */
export function requestReplyAction(action: ReplyAction, repeat: boolean): boolean {
  if (typeof window === 'undefined') return false
  const event = new CustomEvent<ReplyActionRequest>(REPLY_ACTION_EVENT, { cancelable: true, detail: { action, repeat } })
  return !window.dispatchEvent(event)
}
