import { safeGetItem } from '../utils/safeStorage'
import { registerModuleStateReset } from './moduleStateReset'

/**
 * Shortcut registry — the ONE table behind every built-in dashboard chord.
 *
 * Before this module each chord was a literal somewhere: `e.code === 'KeyN' &&
 * e.shiftKey` in the keydown handler, a `{ key: 'n', alt: true, shift: true }`
 * entry in the display list, an accelerator string in the Electron menu. Three
 * copies, no owner, and nothing a rebind UI could read (#4608). The registry
 * gives each shortcut one record — default chord per platform, legacy aliases,
 * where it fires — and the display surfaces (Alt+K modal, Settings → Shortcuts,
 * nav hover hints) and the keydown handler both read it, so they cannot drift.
 *
 * Two dispatch kinds. A `registry` entry is matched here, by
 * {@link matchShortcutEvent}: the handler asks "which id is this keystroke?" and
 * never spells the chord. A `code` entry is a FAMILY the handler matches itself —
 * the digit/letter session jumps (one entry, nine-plus keys, an input gate that
 * depends on which letter), the MRU walk, Alt+arrow, panel navigation, the
 * bracket cycle, the instance switcher. The registry describes those for display
 * and deliberately never claims them, so their contextual gating stays where it
 * is legible. They become registry entries when their modifier is made
 * rebindable (P3 of #4608).
 *
 * Conventional defaults (Joseph Dombroski, Slack; #4608): app-level commands use
 * the platform primary modifier — ⌘ on macOS, Ctrl elsewhere — the way VS Code,
 * Slack, Claude Code and Codex do, and Option/Alt is left to text editing. Every
 * chord that moved keeps the old Option/Alt chord as an ALIAS for one release, so
 * nobody's hands break; aliases render muted in the modal.
 *
 * `browserReserved` marks chords a browser never delivers to the page (⌘N/Ctrl+N,
 * ⌘W/Ctrl+W: new window, close tab). Only the desktop shell can honour them —
 * `electron/app-menu.js` leaves them unclaimed so the keydown reaches the
 * renderer — and a browser host advertises the alias first instead.
 *
 * User overrides ({@link loadShortcutOverrides}) are the #4488 panel-toggle
 * pattern generalized: localStorage holds OVERRIDES only, `null` is a deliberate
 * "unbound", an absent id falls through to the platform default, and a writer
 * broadcasts {@link SHORTCUT_OVERRIDES_EVENT} so live readers refresh. This module
 * ships the READ side only — the writer arrives with the Settings → Keyboard UI
 * (P3) that is its sole caller.
 */

/**
 * Which section of the shortcuts reference an entry belongs to.
 *
 * A STABLE, NON-LOCALISED ID — deliberately not the displayed heading. The value is
 * a discriminant first and a label never: `INSTANCE_SHORTCUTS` and
 * `groupShortcuts()` in ShortcutsModal both select entries by comparing it, so a
 * localised value would make every one of those comparisons miss in every
 * non-English locale and silently render an empty shortcuts modal. The heading text
 * lives in `SHORTCUT_GROUP_LABEL_KEY` (useKeyboardShortcuts) and resolves per render.
 */
export type ShortcutGroup = 'chat-navigation' | 'panel-navigation' | 'actions' | 'remote-crews'

/** Shortcut groups in display order — the canonical id set and ordering. */
export const SHORTCUT_GROUPS: readonly ShortcutGroup[] = [
  'chat-navigation', 'panel-navigation', 'actions', 'remote-crews',
]

export type ShortcutPlatform = 'mac' | 'other'

/**
 * One key combination. `key` is the token {@link eventKeyToken} reads from a
 * keydown: a letter is the one the layout types ({@link chordLetter}), every
 * other key is its physical position, so a punctuation chord keeps working on
 * layouts where the glyph sits elsewhere.
 */
export interface Chord {
  /**
   * A lowercase letter, a digit, a punctuation glyph in its US-QWERTY position
   * (`,` `/` `[` `]` `` ` ``), or a named key (`Enter`, `Escape`, `ArrowLeft`).
   */
  key: string
  /** The platform primary modifier: ⌘ on macOS, Ctrl on Windows/Linux. */
  mod?: boolean
  /**
   * LITERAL Control on macOS (⌃). Only the chords that must be Control on a
   * Mac use it (⌃G — the backend prints "ctrl+g"; ⌃1–9 — Option+digit types
   * characters on non-US layouts; ⌃⇧B — Option+Shift+B types a character). Off macOS `ctrl` and `mod` are the same key;
   * an `other` default should say `mod`.
   */
  ctrl?: boolean
  /** Option on macOS, Alt elsewhere. */
  alt?: boolean
  shift?: boolean
}

export type ShortcutDispatch = 'registry' | 'code'

export interface ShortcutEntry {
  /** Stable id, e.g. `new-chat`. The handler, the label table and overrides key on it. */
  id: string
  group: ShortcutGroup
  /** Factory default per platform. `null` = no chord on that platform. */
  defaults: Readonly<Record<ShortcutPlatform, Chord | null>>
  /** Legacy chords still accepted for one release, rendered muted after the primary. */
  aliases?: Readonly<Partial<Record<ShortcutPlatform, readonly Chord[]>>>
  /** See the module doc: `registry` is matched here; `code` is matched by the handler. */
  dispatch: ShortcutDispatch
  /** Browsers never deliver this chord to the page; only the desktop shell can. */
  browserReserved?: boolean
  /**
   * Interpolation count for an indexed label — the N in "Jump to chat {{n}}". Set
   * only on the entries whose label carries a number, so the nine chat-jump chords
   * share ONE catalog key instead of nine near-identical ones.
   */
  n?: number
}

const mac = (chord: Chord | null, other: Chord | null = chord): ShortcutEntry['defaults'] => ({ mac: chord, other })
const both = (chord: Chord): ShortcutEntry['defaults'] => ({ mac: chord, other: chord })
const alias = (...chords: Chord[]): ShortcutEntry['aliases'] => ({ mac: chords, other: chords })

/**
 * The table. Order is display order within a group. Every id here has a label
 * key in `SHORTCUT_LABEL_KEY` (useKeyboardShortcuts) — `shortcutLabelKeys.test`
 * pins the two in step.
 */
export const SHORTCUT_REGISTRY: readonly ShortcutEntry[] = [
  // ---- Chat navigation ------------------------------------------------------
  // Digits use literal Ctrl on macOS: Option+number produces characters on
  // non-US keyboards (UK: ⌥3 → #). Code-driven: the handler owns the
  // Ctrl-vs-Option toggle (MAC_CTRL_DIGITS_KEY) and the letters-for-10+ walk.
  ...[1, 2, 3, 4, 5, 6, 7, 8, 9].map((n): ShortcutEntry => ({
    id: `chat-${n}`, group: 'chat-navigation', dispatch: 'code', n,
    defaults: mac({ key: String(n), ctrl: true }, { key: String(n), alt: true }),
  })),
  // Sessions 10+ get letters (a–z minus letters other chords own — see
  // jumpLetters). One summarizing row instead of ~20 near-identical ones.
  { id: 'chat-letters', group: 'chat-navigation', dispatch: 'code',
    defaults: mac({ key: 'a…z', ctrl: true }, { key: 'a…z', alt: true }) },
  { id: 'chat-prev', group: 'chat-navigation', dispatch: 'code', defaults: both({ key: 'ArrowLeft', alt: true }) },
  { id: 'chat-next', group: 'chat-navigation', dispatch: 'code', defaults: both({ key: 'ArrowRight', alt: true }) },
  { id: 'chat-prev-bracket', group: 'chat-navigation', dispatch: 'code', defaults: both({ key: '[', mod: true }) },
  { id: 'chat-next-bracket', group: 'chat-navigation', dispatch: 'code', defaults: both({ key: ']', mod: true }) },
  // MRU walk. On macOS Option+` is the grave-accent dead key: it composes è
  // instead of reaching the handler as a clean chord, and claiming it would
  // eat the accent for anyone typing one. Holding Control takes the key out of
  // the layout's dead-key map. ⌃` alone is the terminal toggle
  // (panelToggleShortcuts), and ⌘` is the OS window cycler, so the Mac chord
  // is ⌃⌥`. Alt+` stays the chord on Windows/Linux.
  { id: 'chat-mru', group: 'chat-navigation', dispatch: 'code',
    defaults: mac({ key: '`', ctrl: true, alt: true }, { key: '`', alt: true }) },
  { id: 'chat-mru-back', group: 'chat-navigation', dispatch: 'code',
    defaults: mac({ key: '`', ctrl: true, alt: true, shift: true }, { key: '`', alt: true, shift: true }) },
  // Previous/next turn of the open chat — the pinned-prompt jump, stepped from
  // the keyboard (pages/chat/turnStep). Alt+↑/↓ on both platforms, the vertical
  // twin of Alt+←/→ above, and like it kept out of text fields, where
  // Option+↑/↓ is paragraph movement on macOS.
  { id: 'turn-prev', group: 'chat-navigation', dispatch: 'code', defaults: both({ key: 'ArrowUp', alt: true }) },
  { id: 'turn-next', group: 'chat-navigation', dispatch: 'code', defaults: both({ key: 'ArrowDown', alt: true }) },
  // ---- Panel navigation (code-driven: CORE_PANEL_MAP + the extension seam) ---
  { id: 'nav-chat', group: 'panel-navigation', dispatch: 'code', defaults: both({ key: 'c', alt: true }) },
  { id: 'nav-notifications', group: 'panel-navigation', dispatch: 'code', defaults: both({ key: 'n', alt: true }) },
  { id: 'nav-projects', group: 'panel-navigation', dispatch: 'code', defaults: both({ key: 'p', alt: true }) },
  { id: 'nav-schedule', group: 'panel-navigation', dispatch: 'code', defaults: both({ key: 's', alt: true }) },
  // ---- Actions --------------------------------------------------------------
  { id: 'focus-input', group: 'actions', dispatch: 'registry', defaults: both({ key: 'Enter', alt: true }) },
  // The shifted variant of focus-input. It MOVES FOCUS ONLY: see
  // queryPendingApprovalAction for why approving a prompt is not something a
  // chord should be able to do.
  { id: 'focus-approval', group: 'actions', dispatch: 'registry', defaults: both({ key: 'Enter', alt: true, shift: true }) },
  // Rejects the pending tool call once; see rejectPendingApproval.
  { id: 'reject-approval', group: 'actions', dispatch: 'registry', defaults: both({ key: 'r', alt: true, shift: true }) },
  // ⌘N / Ctrl+N — new session, the chord every editor and chat client uses.
  // Was ⌥⇧N; kept as an alias. Browser-reserved: a browser tab opens a new
  // window on it, so there the alias is the working chord.
  { id: 'new-chat', group: 'actions', dispatch: 'registry', browserReserved: true,
    defaults: both({ key: 'n', mod: true }), aliases: alias({ key: 'n', alt: true, shift: true }) },
  // ⌘W / Ctrl+W — close session (the tab-close convention). Was ⌥⇧W; alias.
  // Browser-reserved: closes the tab. On Windows/Linux the desktop shell moves
  // its window-close role to Ctrl+Shift+W so this reaches the renderer.
  { id: 'close-chat', group: 'actions', dispatch: 'registry', browserReserved: true,
    defaults: both({ key: 'w', mod: true }), aliases: alias({ key: 'w', alt: true, shift: true }) },
  // ⌘⇧T / Ctrl+Shift+T — reopen the session closed most recently (#18969), the
  // browser/editor reopen-closed-tab chord, so the inverse of ⌘W sits one key
  // over from it. Browser-reserved (a browser reopens ITS closed tab), so the
  // Option/Alt+Shift+T alias is the working chord there, the same shape as the
  // new-chat and close-chat aliases. The desktop menu's Refresh Token moved off
  // this chord to Cmd+Alt+T (macOS) / Ctrl+Alt+Shift+T so the keystroke reaches
  // the renderer.
  { id: 'reopen-chat', group: 'actions', dispatch: 'registry', browserReserved: true,
    defaults: both({ key: 't', mod: true, shift: true }), aliases: alias({ key: 't', alt: true, shift: true }) },
  // ⌘/ / Ctrl+/ — the shortcuts reference (Slack, Notion, Linear, GitHub). Was
  // ⌥K; alias. Both fire even while shortcuts are globally disabled, so the user
  // can always reach the toggle that re-enables them.
  { id: 'shortcuts-modal', group: 'actions', dispatch: 'registry',
    defaults: both({ key: '/', mod: true }), aliases: alias({ key: 'k', alt: true }) },
  // ⌘, on macOS (the OS-standard Preferences chord, and the one
  // electron/app-menu.js advertises); Option/Alt+, stays a Mac alias because a
  // Mac browser can claim ⌘, as its own Preferences accelerator before the page
  // sees it, which would leave no keyboard route to Settings. With shortcuts off
  // that alias obeys the toggle like every other shortcut; the on/off switch
  // stays reachable by keyboard through the shortcuts reference (its
  // Option/Alt+K alias), which holds it.
  //
  // Windows/Linux is DELIBERATELY Alt+, not the Ctrl+, conventional default (see
  // PR #783). Ctrl+, is how a Chinese IME types a comma, so a Ctrl+, binding is a
  // full comma-input blocker for CJK users (#9824) — and this chord fires ahead
  // of the global enable/disable gate (so it stays reachable to re-enable
  // shortcuts), meaning turning shortcuts off cannot even work around it.
  // Nothing CLAIMS Ctrl+, off macOS: electron/app-menu.js shows Alt+, on its
  // File > Settings… item with `registerAccelerator: false`, a Linux/Windows
  // option that displays a chord without binding it, keyed off the same `isMac`
  // predicate. So the caption tells a user where the chord went, this handler
  // keeps Alt+, with its gates, and a Ctrl+, keystroke still reaches the IME.
  { id: 'open-settings', group: 'actions', dispatch: 'registry',
    defaults: mac({ key: ',', mod: true }, { key: ',', alt: true }),
    aliases: { mac: [{ key: ',', alt: true }] } },
  // Route-history Back/Forward (#8258) — ⌘←/⌘→ on macOS, Ctrl+←/→ elsewhere,
  // matching browser convention (⌘[/⌘] being taken by session cycling above).
  // Registry-dispatched, so the P3 rebind UI covers them for free. The handler
  // adds gates the matcher cannot know. Text fields UNCLAIM the hit (the field
  // consumes ⌘←/→ as caret line-start/line-end on macOS, Ctrl+←/→ as word-jump
  // elsewhere; no navigation can result), and terminals keep the PTY. A narrow
  // viewport — where the top-bar arrows are hidden — is different: the chord is
  // CLAIMED and does nothing. On macOS an unclaimed ⌘← is the browser's own
  // Back, which would pop past an unarmed draft trap; claiming-as-no-op is what
  // keeps the two affordances agreeing without opening that hole.
  { id: 'history-back', group: 'actions', dispatch: 'registry', defaults: both({ key: 'ArrowLeft', mod: true }) },
  { id: 'history-forward', group: 'actions', dispatch: 'registry', defaults: both({ key: 'ArrowRight', mod: true }) },
  { id: 'cycle-agent', group: 'actions', dispatch: 'registry', defaults: both({ key: 'a', alt: true, shift: true }) },
  { id: 'cycle-prev-agent', group: 'actions', dispatch: 'registry', defaults: both({ key: 'z', alt: true, shift: true }) },
  { id: 'cycle-reasoning', group: 'actions', dispatch: 'registry', defaults: both({ key: 'd', alt: true, shift: true }) },
  { id: 'cycle-prev-reasoning', group: 'actions', dispatch: 'registry', defaults: both({ key: 'c', alt: true, shift: true }) },
  { id: 'cycle-approval', group: 'actions', dispatch: 'registry', defaults: both({ key: 'f', alt: true, shift: true }) },
  { id: 'cycle-prev-approval', group: 'actions', dispatch: 'registry', defaults: both({ key: 'v', alt: true, shift: true }) },
  { id: 'cycle-model', group: 'actions', dispatch: 'registry', defaults: both({ key: 's', alt: true, shift: true }) },
  { id: 'cycle-prev-model', group: 'actions', dispatch: 'registry', defaults: both({ key: 'x', alt: true, shift: true }) },
  // Deliberately not a macOS dead key. Option+E/I/U/N compose an accent, and
  // keydown.preventDefault() cannot cancel a composed character — this chord
  // fires from inside the composer, so it must not be able to leave one behind.
  { id: 'toggle-focus-mode', group: 'actions', dispatch: 'registry', defaults: both({ key: 'm', alt: true, shift: true }) },
  // Mute or unmute the dictation in progress (lib/dictationMute). Fires from
  // inside the composer, where dictation lands. The macOS chord carries no
  // Option: the default push-to-talk key there is a bare right Option, and a
  // press of it during a recording stops the recording, so an Option chord
  // would end the dictation it was meant to pause. Off macOS the push-to-talk
  // default is a chord of its own, which Alt+Shift+Q does not match.
  { id: 'toggle-dictation-mute', group: 'actions', dispatch: 'registry',
    defaults: mac({ key: 'm', ctrl: true, shift: true }, { key: 'q', alt: true, shift: true }) },
  // ⌘O / Ctrl+O ("out") — pop the current session out to its own window, or
  // focus that window when it is already out (#28521): the keyboard twin of the
  // chat header's pop-out button. Not browser-reserved: a browser tab hands the
  // keydown to the page, and claiming it cancels the browser's Open File.
  { id: 'pop-out-session', group: 'actions', dispatch: 'registry', defaults: both({ key: 'o', mod: true }) },
  // ⌘⇧F / Ctrl+Shift+F — Search all chats: the cross-chat twin of ⌘F, which
  // searches the open chat (useMessageSearch reads `e.key === 'f'`, and Shift
  // makes it `F`, so the two never fire together).
  { id: 'search-all-chats', group: 'actions', dispatch: 'registry', defaults: both({ key: 'f', mod: true, shift: true }) },
  // Dispatched by ChatInput, not the global handler; listed for the reference.
  { id: 'optimize-prompt', group: 'actions', dispatch: 'code', defaults: both({ key: 'Enter', mod: true, shift: true }) },
  // ⌘↑ on macOS / Ctrl+↑ elsewhere — edit the last user message.
  // Dispatched by the composer (both the Lexical editor and the textarea
  // fallback), not the global handler; listed for the reference so the
  // shortcuts modal advertises it alongside the other composer bindings.
  { id: 'edit-last-message', group: 'actions', dispatch: 'code', defaults: both({ key: 'ArrowUp', mod: true }) },
  // ⌘⇧U / Ctrl+Shift+U opens the composer's Upload file picker. Dispatched by
  // ChatInput (chat-input/attach.tsx), not the global handler; listed for the
  // reference. Not ⌘U / Ctrl+U: browsers bind that to View Source.
  { id: 'upload-file', group: 'actions', dispatch: 'code', defaults: both({ key: 'u', mod: true, shift: true }) },
  // ⌘↩ / Ctrl+Enter sends pending comments: the keyboard twin of a file's
  // Submit All and an artifact's Submit. Dispatched by the list that holds the
  // batch (`useSubmitCommentsChord`), not the global handler; listed for the
  // reference.
  { id: 'submit-comments', group: 'actions', dispatch: 'code', defaults: both({ key: 'Enter', mod: true }) },
  // Bare Tab / Shift+Tab on a list line, handled by the composer's own key
  // handler (chat-input/keyboard.ts); listed for the reference.
  { id: 'list-indent', group: 'actions', dispatch: 'code', defaults: both({ key: 'Tab' }) },
  { id: 'list-outdent', group: 'actions', dispatch: 'code', defaults: both({ key: 'Tab', shift: true }) },
  // Dispatched by ChatInput's composer (usePromptStash), not the global handler;
  // listed for the reference. Claimed only while the composer has focus.
  { id: 'stash-prompt', group: 'actions', dispatch: 'code', defaults: both({ key: 's', mod: true }) },
  // Split View (⌘D on macOS, Ctrl+D or ⌘D elsewhere), handled by isSplitChord
  // (hooks/splitChord.ts); listed only while Settings → Chat → Split View is on.
  { id: 'split-view', group: 'actions', dispatch: 'code', defaults: both({ key: 'd', mod: true }) },
  // Literal Ctrl on every platform — see isAgentMonitorChord for why this one
  // does NOT follow the ⌘-on-Mac convention (`ctrl`, not `mod`, on both).
  { id: 'agent-monitor', group: 'actions', dispatch: 'code', defaults: both({ key: 'g', ctrl: true }) },
  // Move the open chat's running shell calls to the background, kiro-cli's
  // Ctrl+B with an empty prompt. Not Ctrl/⌘+B: that toggles the session list.
  // Literal ⌃⇧B on macOS, where ⌥⇧B types a character and ⌘⇧B is the
  // browser's bookmarks bar; Alt+Shift+B elsewhere. Claimed only while the
  // open chat's engine can move a call
  // (pages/chat/backgroundTasks/moveAllToBackground.ts), else it falls through.
  { id: 'move-to-background', group: 'actions', dispatch: 'registry', defaults: mac({ key: 'b', ctrl: true, shift: true }, { key: 'b', alt: true, shift: true }) },
  // Bare Escape, handled by a capture-phase listener; listed for the reference.
  { id: 'stop-speaking', group: 'actions', dispatch: 'code', defaults: both({ key: 'Escape' }) },
  // Bare Up/Down, handled by NotificationFeed while one of its rows has focus
  // (inbox page and bell sheet); listed for the reference.
  { id: 'notification-prev', group: 'actions', dispatch: 'code', defaults: both({ key: 'ArrowUp' }) },
  { id: 'notification-next', group: 'actions', dispatch: 'code', defaults: both({ key: 'ArrowDown' }) },
  // ---- Remote instances (useInstanceShortcuts, Electron only) ---------------
  // 1 = Local, 2..6 = the 1st..5th remote instance, matching the InstanceTabBar
  // left-to-right order.
  { id: 'instance-1', group: 'remote-crews', dispatch: 'code', defaults: both({ key: '1', mod: true }) },
  ...[2, 3, 4, 5, 6].map((d): ShortcutEntry => ({
    id: `instance-${d}`, group: 'remote-crews', dispatch: 'code', n: d - 1, defaults: both({ key: String(d), mod: true }),
  })),
]

const BY_ID: ReadonlyMap<string, ShortcutEntry> = new Map(SHORTCUT_REGISTRY.map(e => [e.id, e]))

export function shortcutEntry(id: string): ShortcutEntry | undefined {
  return BY_ID.get(id)
}

// ---- Overrides (P3 writes them; the resolver honours them today) -----------

/** localStorage key holding the JSON-serialized {@link ShortcutOverrides}. */
export const SHORTCUT_OVERRIDES_KEY = 'mc-shortcut-overrides'

/** Window event dispatched after an override changes, so live readers refresh. */
export const SHORTCUT_OVERRIDES_EVENT = 'mc-shortcut-overrides-changed'

/**
 * User overrides by id. A present key wins over the default — including an
 * explicit `null`, which means the user cleared that shortcut to unbound. An
 * absent key falls through to the platform default.
 */
export type ShortcutOverrides = Partial<Record<string, Chord | null>>

/**
 * A chord a user may store: a non-empty key plus at least one non-shift
 * modifier. A bare key or Shift+key would fire mid-typing. `stop-speaking`
 * (bare Escape) is a `code` entry and never reaches this check.
 */
export function isValidChord(c: Partial<Chord> | null | undefined): c is Chord {
  if (!c || typeof c.key !== 'string' || c.key.trim() === '') return false
  return c.mod === true || c.ctrl === true || c.alt === true
}

/** Canonical form: lowercase key, only the modifiers that are on. */
export function normalizeChord(c: Chord): Chord {
  const out: Chord = { key: c.key.length === 1 ? c.key.toLowerCase() : c.key }
  if (c.mod) out.mod = true
  if (c.ctrl) out.ctrl = true
  if (c.alt) out.alt = true
  if (c.shift) out.shift = true
  return out
}

/**
 * Read the stored overrides, dropping any malformed entry rather than throwing.
 * A value survives only if its id is a `registry` entry and it is `null`
 * (unbound) or a valid chord; anything else — a bad key, an unknown or
 * code-driven id, a non-object payload — is discarded so a corrupt or hostile
 * entry degrades to the code default rather than breaking keyboard input.
 */
export function loadShortcutOverrides(): ShortcutOverrides {
  const raw = safeGetItem(SHORTCUT_OVERRIDES_KEY)
  if (!raw) return {}
  const out: ShortcutOverrides = {}
  try {
    const parsed = JSON.parse(raw) as Record<string, unknown> | null
    if (!parsed || typeof parsed !== 'object') return {}
    for (const [id, value] of Object.entries(parsed)) {
      if (BY_ID.get(id)?.dispatch !== 'registry') continue
      if (value === null) out[id] = null
      else if (isValidChord(value as Partial<Chord>)) out[id] = normalizeChord(value as Chord)
    }
  } catch {
    return {}
  }
  return out
}

// No writer here on purpose: nothing in the product records an override until the
// Settings → Keyboard UI (P3 of #4608) exists, and a write API with zero callers
// cannot be tested against a real one. That PR adds the writer beside its form;
// the contract it must honour is the reader above (registry ids only, `null` =
// unbound, valid chords normalized, broadcast SHORTCUT_OVERRIDES_EVENT after
// writing SHORTCUT_OVERRIDES_KEY). The same change must also list
// SHORTCUT_OVERRIDES_KEY in `DURABLE_PREF_KEYS` (lib/uiPrefs.ts), so a rebound
// shortcut survives an upgrade like the other Settings → Shortcuts choices. A
// key joins that allowlist together with its writer.

// ---- Resolution -------------------------------------------------------------

/** The chords one shortcut currently answers to. */
export interface ResolvedShortcut {
  id: string
  /** The advertised chord; `null` when unbound (by default or by the user). */
  primary: Chord | null
  /** Legacy chords still accepted; empty once the user has overridden the primary. */
  aliases: readonly Chord[]
}

/**
 * The effective chords for `id` on `platform`: an override if present (even
 * `null`), else the default. A user override REPLACES the alias set too — a
 * rebound shortcut answers to exactly the chord the user chose, so the muted
 * legacy chord cannot keep firing behind their back.
 */
export function resolveShortcut(id: string, overrides: ShortcutOverrides, platform: ShortcutPlatform): ResolvedShortcut {
  const entry = BY_ID.get(id)
  if (!entry) return { id, primary: null, aliases: [] }
  if (entry.dispatch === 'registry' && Object.prototype.hasOwnProperty.call(overrides, id)) {
    return { id, primary: overrides[id] ?? null, aliases: [] }
  }
  return { id, primary: entry.defaults[platform], aliases: entry.aliases?.[platform] ?? [] }
}

/** Every registry entry resolved — the shape display surfaces and the handler hold. */
export function resolveShortcuts(overrides: ShortcutOverrides, platform: ShortcutPlatform): Record<string, ResolvedShortcut> {
  const out: Record<string, ResolvedShortcut> = {}
  for (const e of SHORTCUT_REGISTRY) out[e.id] = resolveShortcut(e.id, overrides, platform)
  return out
}

// ---- Matching ---------------------------------------------------------------

/**
 * `KeyboardEvent.code` → chord key token, for the punctuation the chords use.
 * Positional by design: on layouts where the glyph sits elsewhere (or needs
 * AltGr) the physical US-QWERTY key still works. A key that types a Latin
 * letter is that letter instead ({@link chordLetter}). Not mapped: `NumpadEnter`
 * (the handler compares `code === 'Enter'`, so the numpad key is not the same
 * chord) and the numpad digits. Shared with the panel-toggle / quick-search
 * recorder (`quickSearchShortcut.eventKeyToken`) so both chord families read
 * punctuation the same way.
 */
export const CODE_TOKENS: Readonly<Record<string, string>> = {
  Comma: ',', Period: '.', Slash: '/', Backslash: '\\', BracketLeft: '[', BracketRight: ']',
  Backquote: '`', Minus: '-', Equal: '=', Semicolon: ';', Quote: "'",
}

/**
 * The letter a keydown is for a chord: the Latin letter the layout types
 * (`key`), so on Dvorak the key that types `r` is R wherever it sits. Only
 * when the key types no Latin letter (a Cyrillic or Greek layout, a macOS
 * Option glyph, a dead key, punctuation on a letter position) is it the letter
 * of its physical position (`KeyO` → `o`). `null` for any other key. The
 * browser, the OS and the dashboard's terminal read letters the same way.
 */
export function chordLetter(key: string, code: string): string | null {
  const k = key.toLowerCase()
  if (k.length === 1 && k >= 'a' && k <= 'z') return k
  return /^Key[A-Z]$/.test(code) ? code.slice(3).toLowerCase() : null
}

/** The `KeyboardEvent.code` a code-keyed chord reads a keydown as: the position code of {@link chordLetter}'s
 *  letter (on Dvorak the key that types `c` is `KeyC`), else the event's own code. */
export function chordCode(key: string, code: string): string {
  const letter = chordLetter(key, code)
  // `concat`, not a template literal: the i18n lint reads a template's text as copy.
  return letter ? 'Key'.concat(letter.toUpperCase()) : code
}

/**
 * The chord key token a keydown carries, or `null` for a bare modifier. A
 * letter is {@link chordLetter}'s, digits come from `code` (`Digit1` → `1`),
 * punctuation from {@link CODE_TOKENS}, and named keys (`Enter`, `Escape`,
 * `ArrowLeft`) are their own code. Falls back to `key` only for an event with
 * no usable code (a synthetic event in a test).
 */
export function eventKeyToken(e: Pick<KeyboardEvent, 'code' | 'key'>): string | null {
  const code = e.code
  if (code) {
    const letter = chordLetter(e.key, code)
    if (letter) return letter
    if (/^Digit\d$/.test(code)) return code.slice(5)
    const punct = CODE_TOKENS[code]
    if (punct) return punct
    return code
  }
  const key = e.key
  if (!key || key === 'Shift' || key === 'Control' || key === 'Alt' || key === 'Meta') return null
  return key.length === 1 ? key.toLowerCase() : key
}

// ---- Labels -----------------------------------------------------------------

export type LayoutMap = ReadonlyMap<string, string>

/**
 * The user's keyboard layout (`navigator.keyboard.getLayoutMap()`, Chromium and
 * Electron), so a chord is labelled with the character its key prints:
 * AZERTY's `BracketLeft` is `^`. `null` until it loads and wherever the
 * API is missing or refuses, which keeps the US glyph. Read once per page load.
 */
let layoutMap: LayoutMap | null = null
const layoutListeners = new Set<() => void>()
/** Bumped by the test reset, so a read an earlier test started cannot set this test's layout. */
let layoutResets = 0

export async function loadKeyboardLayout(): Promise<void> {
  const startedIn = layoutResets
  const keyboard = (globalThis.navigator as { keyboard?: { getLayoutMap?: () => Promise<LayoutMap> } } | undefined)?.keyboard
  let next: LayoutMap | null
  try {
    next = (await keyboard?.getLayoutMap?.()) ?? null
  } catch {
    next = null
  }
  if (startedIn !== layoutResets) return
  layoutMap = next
  for (const listener of layoutListeners) listener()
}
void loadKeyboardLayout()

export function subscribeKeyboardLayout(listener: () => void): () => void {
  layoutListeners.add(listener)
  return () => { layoutListeners.delete(listener) }
}

export function keyboardLayoutSnapshot(): LayoutMap | null {
  return layoutMap
}

/** Test seam: no layout read, the US glyphs, as at load where the API is missing. */
export function __resetKeyboardLayoutForTests(): void {
  layoutResets += 1
  layoutMap = null
}
registerModuleStateReset(__resetKeyboardLayoutForTests)

/** What the layout prints on the key that fires `token`, or undefined when no key of `layout` does. */
function layoutGlyph(token: string, positional: boolean, layout: LayoutMap | null): string | undefined {
  const keys = [...(layout ?? [])]
  if (!positional && /^[a-z]$/.test(token) && keys.some(([, typed]) => typed === token)) return token
  return keys.find(([code, typed]) => eventKeyToken({ code, key: positional ? code : typed }) === token)?.[1]
}

/**
 * Whether some key of the user's layout fires the chord key `token`. False only
 * when the layout map says a {@link CODE_TOKENS} token's own position types a
 * Latin letter and no other key reaches it (Dvorak types `z` at the US `/`
 * position, so no key is `/`). Any other token, a chord matched by position, and
 * a position the map does not report are reachable.
 */
export function layoutReaches(token: string, positional = false, layout: LayoutMap | null = layoutMap): boolean {
  const code = Object.keys(CODE_TOKENS).find(c => CODE_TOKENS[c] === token)
  const typed = code ? layout?.get(code) : undefined
  if (positional || !typed || chordLetter(typed, '') === null) return true
  return layoutGlyph(token, false, layout) !== undefined
}

/**
 * The keycap for a chord key token: what the layout prints on the key that
 * fires it (the key {@link eventKeyToken} reads as `token` when it types that
 * glyph), else `token.toUpperCase()` (the US glyph). A letter some key types is
 * shown as itself; a letter no key types (Cyrillic, Greek) as the glyph on its
 * position. `positional` is for a chord whose modifier changes what a key types
 * (a macOS Option chord), so {@link chordLetter} matches it by position: its
 * keycap is the glyph on that physical key. Letter positions render upper-case
 * where that is reversible (Greek `ς` and Turkish `ı` would read as another
 * key's letter), other positions verbatim (AZERTY `Digit2` is `é`).
 */
export function keyCapGlyph(token: string, positional = false, layout: LayoutMap | null = layoutMap): string {
  const glyph = layoutGlyph(token, positional, layout)
  if (!glyph) return token.toUpperCase()
  const upper = glyph.toUpperCase()
  return /^[a-z]$/i.test(token) && upper.toLowerCase() === glyph ? upper : glyph
}

/**
 * True when `e` is EXACTLY `chord` on `platform`. Every modifier must match —
 * a ⌘⌥N miss never satisfies ⌘N, and Shift is significant — and the primary
 * modifier the chord does not name must be up: on macOS `mod` is Meta and
 * `ctrl` is Control, held independently; off macOS both mean Control and Meta
 * (the Windows key) must not be held, mirroring `chordMatchesEvent` in
 * quickSearchShortcut.
 */
export function chordMatchesEvent(
  e: Pick<KeyboardEvent, 'code' | 'key' | 'metaKey' | 'ctrlKey' | 'altKey' | 'shiftKey'>,
  chord: Chord,
  platform: ShortcutPlatform,
): boolean {
  const token = eventKeyToken(e)
  if (token === null) return false
  if ((token.length === 1 ? token.toLowerCase() : token) !== (chord.key.length === 1 ? chord.key.toLowerCase() : chord.key)) return false
  if (!!chord.alt !== e.altKey || !!chord.shift !== e.shiftKey) return false
  if (platform === 'mac') {
    return !!chord.mod === e.metaKey && !!chord.ctrl === e.ctrlKey
  }
  if (e.metaKey) return false
  return (!!chord.mod || !!chord.ctrl) === e.ctrlKey
}

/**
 * The `registry`-dispatched id whose resolved primary OR alias matches this
 * keydown, or `null`. Registry order wins a tie — there is no collision guard
 * yet (P3 adds one at record time), so two ids resolved to one chord give it to
 * the earlier entry. `code` entries are never returned: their handler branches
 * own them.
 */
export function matchShortcutEvent(
  e: Pick<KeyboardEvent, 'code' | 'key' | 'metaKey' | 'ctrlKey' | 'altKey' | 'shiftKey'>,
  resolved: Readonly<Record<string, ResolvedShortcut>>,
  platform: ShortcutPlatform,
): string | null {
  for (const entry of SHORTCUT_REGISTRY) {
    if (entry.dispatch !== 'registry') continue
    const r = resolved[entry.id]
    if (!r) continue
    if (r.primary && chordMatchesEvent(e, r.primary, platform)) return entry.id
    for (const a of r.aliases) if (chordMatchesEvent(e, a, platform)) return entry.id
  }
  return null
}

/**
 * The KEY TOKENS of every non-shift Option/Alt chord the registry's
 * `registry`-dispatched entries consume (primaries and aliases, either platform).
 * `RESERVED_PANEL_CODES` in useKeyboardShortcuts must reserve the `code` of each
 * — an Alt+<letter> panel registered on one would be advertised yet never fire,
 * because the registry match runs before panel routing. `extensionSeams.test`
 * maps these back to codes (via {@link eventKeyToken}) and asserts the containment.
 */
export function registryAltNonShiftKeys(): string[] {
  const out = new Set<string>()
  for (const entry of SHORTCUT_REGISTRY) {
    if (entry.dispatch !== 'registry') continue
    const chords: Chord[] = []
    for (const p of ['mac', 'other'] as const) {
      const d = entry.defaults[p]
      if (d) chords.push(d)
      for (const a of entry.aliases?.[p] ?? []) chords.push(a)
    }
    for (const c of chords) if (c.alt && !c.shift && !c.mod && !c.ctrl) out.add(c.key)
  }
  return [...out]
}
