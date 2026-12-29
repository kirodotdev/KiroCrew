import { savePrefExplicitly } from '../lib/uiPrefs'
import { safeGetItem } from '../utils/safeStorage'
import { Fragment, useEffect, useRef, useState, useMemo } from 'react'
import { useSplitChordWorks } from '../hooks/splitChord'
import { X, Keyboard } from 'lucide-react'
import { DEFAULT_SHORTCUTS, formatShortcut, formatChordCaps, isMacPlatform, resolveShortcutDef, SHORTCUT_GROUPS, shortcutGroupLabel, shortcutLabel, SHORTCUTS_ENABLED_KEY, SHORTCUTS_ENABLED_EVENT, IS_MAC, MAC_CTRL_DIGITS_KEY, type ShortcutDef } from '../hooks/useKeyboardShortcuts'
import { useQuickSearchShortcut } from '../hooks/useQuickSearchShortcut'
import { usePanelToggleShortcuts } from '../hooks/usePanelToggleShortcuts'
import { canRecordGlobalHotkey, useGlobalHotkey } from '../hooks/useGlobalHotkey'
import { chordReachable, formatQuickSearchKeys, formatChordKeys } from '../lib/quickSearchShortcut'
import { PANEL_TOGGLE_IDS, TERMINAL_FOCUS_PANEL_TOGGLE_IDS, TERMINAL_PANEL_TOGGLE_IDS, type PanelToggleId } from '../lib/panelToggleShortcuts'
import { formatAcceleratorKeys, type GlobalHotkeyInfo } from '../lib/globalHotkey'
import { isElectron } from '../lib/electron'
import { loadChatConfig } from '../pages/chat/ChatSettings'
import { useTerminalEnabled } from '../utils/terminalRegistry'
import { Btn, Toggle, SearchInput, FilteredEmpty } from './ui'
import ErrorNotice from './ErrorNotice'
import { useDialogFocusTrap } from '../hooks/useDialogFocusTrap'
import { ESCAPE_PRIORITY, useEscapeLayer } from '../hooks/useEscapeLayer'
import { escapeFromAnotherDialog } from './chat-input/escapeOwners'
import { useKeyboardLayout } from '../hooks/useNavShortcutHint'
import { shortcutPlatform, useShortcutBindings } from '../hooks/useKeyboardShortcuts'
import { matchShortcutEvent } from '../lib/shortcutRegistry'
import { isSubmitCommentsChordTaken, useSubmitCommentsChordTaken } from './submitCommentsShortcut'

import { i18nT } from '../i18n/t'

// Escape stays on the modal's own Escape-stack layer, which clears the search
// before it closes, so the trap is wired with Escape off and a no-op in its place.
const NO_ESCAPE = () => {}
/**
 * Shortcut group ids + heading resolver, re-exported from the hook that owns
 * them.
 *
 * `useKeyboardShortcuts` is the single source of truth: `SHORTCUT_GROUPS` is the
 * canonical id set and display order, and the ids are the discriminant matched
 * against `ShortcutDef.group` in `groupShortcuts()` below — never display copy.
 * The heading is resolved by `shortcutGroupLabel()` at render. They are re-exported
 * here because `Settings → Shortcuts` (`pages/settings/ShortcutsPanel.tsx`) imports
 * the group list from this module.
 */
export { SHORTCUT_GROUPS, shortcutGroupLabel }

export function Kbd({ children }: { children: string }) {
  return <kbd className="inline-flex items-center justify-center min-w-[24px] h-6 px-1.5 rounded-md bg-bg border border-border text-[12px] font-mono font-medium text-text-strong shadow-sm">{children}</kbd>
}

/**
 * Shortcut preference state (enable/disable + the macOS Ctrl-vs-Option digit
 * binding), persisted to localStorage and broadcast via
 * SHORTCUTS_ENABLED_EVENT. Shared by the Alt+K modal and Settings → Shortcuts
 * so both surfaces stay in sync.
 *
 * A save the browser refuses (storage full) changes nothing: the switch keeps
 * showing the stored value, which is what the shortcut hook reads, and
 * `saveError` carries the message the surface renders through `ErrorNotice`.
 */
export function useShortcutPrefs() {
  const [enabled, setEnabled] = useState(() => safeGetItem(SHORTCUTS_ENABLED_KEY) !== '0')
  const [macCtrl, setMacCtrl] = useState(() => safeGetItem(MAC_CTRL_DIGITS_KEY) !== '0')
  const [saveError, setSaveError] = useState<string | null>(null)

  // The other surface using this hook (the Alt+K modal opens over Settings →
  // Shortcuts) saves through the same keys and fires the same event: re-read
  // the stored values so both switches show what is stored.
  useEffect(() => {
    const onChange = () => {
      setEnabled(safeGetItem(SHORTCUTS_ENABLED_KEY) !== '0')
      setMacCtrl(safeGetItem(MAC_CTRL_DIGITS_KEY) !== '0')
    }
    window.addEventListener(SHORTCUTS_ENABLED_EVENT, onChange)
    return () => window.removeEventListener(SHORTCUTS_ENABLED_EVENT, onChange)
  }, [])

  const save = (key: string, v: boolean, apply: (v: boolean) => void) => {
    if (!savePrefExplicitly(key, v ? '1' : '0')) {
      setSaveError(i18nT('components.shortcutsModal.save_refused'))
      return
    }
    setSaveError(null)
    apply(v)
    window.dispatchEvent(new Event(SHORTCUTS_ENABLED_EVENT))
  }
  const toggle = (v: boolean) => save(SHORTCUTS_ENABLED_KEY, v, setEnabled)
  const toggleMacCtrl = (v: boolean) => save(MAC_CTRL_DIGITS_KEY, v, setMacCtrl)

  return { enabled, macCtrl, toggle, toggleMacCtrl, saveError }
}

/**
 * Shortcuts in `group`, with the Mac Ctrl/Option digit display adjustment
 * applied and the user's registry overrides resolved (a rebound entry shows the
 * chord the user chose; an entry the user unbound is not listed).
 */
export function groupShortcuts(group: string, macCtrl: boolean, opts?: { splitViewEnabled?: boolean }): ShortcutDef[] {
  // The Instances chord (⌘/Ctrl+digit) only works in the Electron shell — in a
  // plain browser those chords are reserved for browser tab switching and the
  // handler never binds (see useInstanceShortcuts). Don't advertise a binding
  // the host environment will steal.
  if (group === 'remote-crews' && !isElectron) return []
  // Only the plain message input indents a list line on Tab; with Style Markdown
  // While Typing on, Tab leaves the editor, so the two Tab rows are not listed.
  const chatCfg = loadChatConfig()
  const tabIndents = !chatCfg.inlineMarkdown
  const out: ShortcutDef[] = []
  for (const s of DEFAULT_SHORTCUTS.filter(s => s.group === group)) {
    if (!tabIndents && (s.id === 'list-indent' || s.id === 'list-outdent')) continue
    // Split View is opt-in; its chord only fires while Settings → Chat → Split View is on.
    if (s.id === 'split-view' && opts?.splitViewEnabled !== true) continue
    // Bound to another action in Settings: that action has the key, so the row would name one that sends nothing.
    if (s.id === 'submit-comments' && isSubmitCommentsChordTaken()) continue
    // When Mac user toggles back to Alt+digit, adjust the display
    if (IS_MAC && !macCtrl && s.id.startsWith('chat-') && s.ctrl) {
      out.push({ ...s, ctrl: false, alt: true })
      continue
    }
    // A registry-dispatched entry renders its LIVE binding. `resolveShortcutDef`
    // is null for an unknown id (an extension-seam panel registration, which
    // has no registry record) — those keep their static def — and for an entry
    // the user cleared to unbound, which is then omitted.
    const live = resolveShortcutDef(s.id)
    if (live) out.push(live)
    else if (s.label !== undefined) out.push(s)
  }
  return out
}

/**
 * How one entry's chords are shown. The primary is the advertised chord and the
 * aliases follow it muted — except in a BROWSER host for a browser-reserved
 * chord (⌘N, ⌘W): the browser takes that keystroke before the page sees it, so
 * advertising it first would advertise a chord that does not work here. There
 * the alias leads and the reserved chord is the muted one, with the reason.
 */
export interface SecondaryChord {
  caps: string[]
  /**
   * Inline tag rendered after the caps. Set on a browser-reserved chord shown in
   * a browser host ("Desktop app"): a muted chord otherwise reads as "also
   * works", and this one does not work here — the tag says where it does.
   */
  tag?: string
}

export function displayChords(def: ShortcutDef): { primary: string[]; secondary: SecondaryChord[]; reservedInBrowser: boolean } {
  const mac = isMacPlatform()
  const aliases = (def.aliases ?? [])
    .filter(a => chordReachable(a, mac))
    .map(a => ({ caps: formatChordCaps(a, def.id) }))
  // A chord no key of the user's layout can type is not advertised, so its alias
  // leads: on Dvorak no key is `/`, and the shortcuts reference is Option/Alt+K.
  if (!chordReachable(def, mac)) {
    return { primary: aliases[0]?.caps ?? [], secondary: aliases.slice(1), reservedInBrowser: false }
  }
  const primary = formatShortcut(def).split(' + ')
  const reservedInBrowser = !!def.browserReserved && !isElectron
  if (reservedInBrowser && aliases.length > 0) {
    // No tooltip: the explainer renders inline directly under the last demoted
    // row (ShortcutGroupRows), so a title here would only restate it.
    const reserved: SecondaryChord = { caps: primary, tag: i18nT('components.shortcutsModal.desktop_app_only') }
    return { primary: aliases[0].caps, secondary: [reserved, ...aliases.slice(1)], reservedInBrowser }
  }
  return { primary, secondary: aliases, reservedInBrowser }
}

/**
 * The rows of one group. In a browser host the explainer for the demoted
 * browser-reserved chords renders DIRECTLY UNDER the last such row, not at the
 * group's end: the Actions group runs ~16 rows past "Close session", and a
 * sentence about "this shortcut" sitting under "Stop speaking" points at nothing.
 * `hintClass` lets the two hosts (modal, Settings card) keep their own spacing.
 */
export function ShortcutGroupRows({ entries, hintClass }: { entries: readonly ShortcutDef[]; hintClass: string }) {
  const lastReserved = isElectron ? -1 : entries.reduce((acc, e, i) => (e.browserReserved ? i : acc), -1)
  return (
    <>
      {entries.map((s, i) => (
        <Fragment key={s.id}>
          <ShortcutDefRow def={s} />
          {i === lastReserved && (
            <div className={hintClass}>{i18nT('components.shortcutsModal.browser_reserved_hint')}</div>
          )}
        </Fragment>
      ))}
    </>
  )
}

/**
 * One reference row: label left, key caps right. `secondary` chords follow the
 * primary after an "or", muted. A legacy alias is just muted (it works too); a
 * browser-reserved chord demoted in a browser host carries an inline tag naming
 * where it works, because muted alone would read as "also works" there.
 *
 * Below `sm`, the row stacks a full-width label above its chords so narrow
 * windows never squeeze a short label into a one-word column. From the `sm`
 * breakpoint up the label does not shrink: when two full chords plus a tag
 * outrun the row (reopen-chat in a browser host), the caps column wraps onto a
 * second line while the short label stays on one. There it is also capped at
 * 55% of the row. At every width, a combo never breaks: its keys stay together
 * and the caps line breaks only between combos ("or" and a tag), never between
 * "Alt" and "S". `tag` is a short muted note after the primary chord.
 */
export function ShortcutRow({ label, keys, secondary, status, tag }: { label: string; keys: string[]; secondary?: readonly SecondaryChord[]; status?: string; tag?: string }) {
  return (
    <div className="flex flex-col items-stretch justify-between gap-1 py-1.5 px-2 rounded-md hover:bg-bg-hover transition-colors sm:flex-row sm:items-center sm:gap-3">
      <span className="w-full text-[13px] text-text sm:w-auto sm:shrink-0 sm:max-w-[55%]">{label}</span>
      <span className="flex w-full items-center gap-1 flex-wrap justify-start sm:w-auto sm:justify-end">
        {/* `status` renders muted text (e.g. "Off") in the value slot instead of
            a Kbd cap, so a disabled shortcut does not read as a key literally
            named "Off". It is mutually exclusive with `keys`. */}
        {status
          ? <span className="text-[12px] text-muted">{status}</span>
          : (
            <span data-testid="shortcut-combo" className="flex items-center gap-1 flex-nowrap">
              {keys.map((p, i) => <span key={i} className="flex items-center gap-1">{i > 0 && <span className="text-muted text-[11px]">+</span>}<Kbd>{p}</Kbd></span>)}
            </span>
          )}
        {/* A div for the same reason as the secondary tag below. */}
        {tag && <div className="text-muted text-[10px] uppercase tracking-wider ml-1">{tag}</div>}
        {secondary?.map((sc, j) => (
          <span key={j} className="flex items-center gap-1 flex-wrap justify-start sm:justify-end opacity-60">
            <span className="text-muted text-[11px] mx-1">{i18nT('components.shortcutsModal.or')}</span>
            <span data-testid="shortcut-combo" className="flex items-center gap-1 flex-nowrap">
              {sc.caps.map((p, i) => <span key={i} className="flex items-center gap-1">{i > 0 && <span className="text-muted text-[11px]">+</span>}<Kbd>{p}</Kbd></span>)}
            </span>
            {/* A div, not a span: "or" and the tag are separate catalog units, and a
                block element ends the inline text run so the i18n render gate never
                sees them glued into one string (it is a flex item, so layout is the same). */}
            {sc.tag && <div className="text-muted text-[10px] uppercase tracking-wider ml-1">{sc.tag}</div>}
          </span>
        ))}
      </span>
    </div>
  )
}

/** A registry entry's row: primary caps, muted aliases, browser-host demotion. */
export function ShortcutDefRow({ def }: { def: ShortcutDef }) {
  const { primary, secondary } = displayChords(def)
  return <ShortcutRow label={shortcutLabel(def)} keys={primary} secondary={secondary} />
}

/**
 * Render a sequence of key caps. `plus` inserts a "+" between caps (a chord like
 * ⌘ + K); without it the caps sit adjacent (the double-⇧ gesture). The cap
 * strings come from {@link formatQuickSearchKeys} / {@link formatChordKeys} —
 * dynamic values, never JSX string literals, so they carry no translatable copy.
 */
export function KeyCapSequence({ caps, plus }: { caps: string[]; plus?: boolean }) {
  return (
    <>
      {caps.map((cap, i) => (
        <span key={i} className="flex items-center gap-1">
          {i > 0 && plus && <span className="text-muted text-[11px]">+</span>}
          <Kbd>{cap}</Kbd>
        </span>
      ))}
    </>
  )
}

/**
 * Search Everywhere reference row. Its bindings live outside DEFAULT_SHORTCUTS:
 * the activation gesture is wired in useCommandPalette (not the Alt-based
 * useKeyboardShortcuts handler), so it is documented with this dedicated row.
 *
 * The caps reflect the user's configured preset live (edited in
 * Settings → Shortcuts). ⌘K / Ctrl+K is the primary gesture in `mod-k` mode and
 * is no longer a cross-mode alias, so no extra "or ⌘K" is advertised in
 * `double-shift` or `custom`. A `custom` mode awaiting a recorded chord shows
 * the record prompt.
 */
export function SearchEverywhereRow() {
  const { config } = useQuickSearchShortcut()
  // Keycaps for the configured gesture (⌘K / Ctrl+K, double-Shift as ⇧⇧). This
  // is a key legend, so it shows physical keys; the top-bar trigger separately
  // spells double-Shift as the word "Double Shift" because that chip is prose,
  // not a legend. The only change here vs. before the PR is that the ⌘K alias
  // is no longer advertised in double-Shift mode (it no longer fires there).
  const caps = formatQuickSearchKeys(config)

  return (
    <div className="flex items-center justify-between py-1.5 px-2 rounded-md hover:bg-bg-hover transition-colors">
      <span className="text-[13px] text-text">{i18nT('components.shortcutsModal.search_everywhere')}</span>
      <span className="flex items-center gap-1">
        {caps.length > 0 ? (
          <KeyCapSequence caps={caps} plus={config.mode !== 'double-shift'} />
        ) : (
          <span className="text-muted text-[11px]">{i18nT('pages.settings.shortcutsPanel.record_prompt')}</span>
        )}
      </span>
    </div>
  )
}

/**
 * The chords that open this reference UNCONDITIONALLY — for the footer's "always
 * works" line and the Settings toggle description. The ⌘/ / Ctrl+/ primary yields
 * to an embedded terminal or an editor that already claimed the key, so naming it
 * here would make the recovery instruction lie exactly where a user is stuck; the
 * Option/Alt aliases fire everywhere. Only when an entry has no Alt alias (a P3
 * rebind cleared it) does the line fall back to whatever primary is bound.
 */
export function shortcutsHelpChords(): string[][] {
  const def = resolveShortcutDef('shortcuts-modal')
  if (!def) return []
  const unconditional = (def.aliases ?? []).filter(a => a.alt && !a.mod && !a.ctrl).map(a => formatChordCaps(a, def.id))
  return unconditional.length > 0 ? unconditional : [formatShortcut(def).split(' + ')]
}

/** {@link shortcutsHelpChords} as one display string: "Ctrl + / or Alt + K". */
export function shortcutsHelpText(): string {
  const sep = IS_MAC ? '' : ' + '
  return shortcutsHelpChords().map(caps => caps.join(sep)).join(` ${i18nT('components.shortcutsModal.or')} `)
}

/** The chord the shortcuts reference leads with for `id`, as one display
 *  string, or `''` when the id is unbound. In a browser host a browser-reserved
 *  chord yields its alias, which is the one that works there. */
export function primaryChordText(id: string): string {
  const def = resolveShortcutDef(id)
  if (!def) return ''
  return displayChords(def).primary.join(IS_MAC ? '' : ' + ')
}

/**
 * Catalog KEY for each panel-toggle's display label. Kept beside the shortcut
 * display surfaces (not in the pure `panelToggleShortcuts` lib, which carries no
 * i18n) and shared by the Alt+K modal and Settings → Shortcuts so their labels
 * cannot drift.
 */
export const PANEL_TOGGLE_LABEL_KEY: Record<PanelToggleId, string> = {
  'left-sidebar': 'hooks.useKeyboardShortcuts.toggle_left_sidebar',
  'session-panel': 'hooks.useKeyboardShortcuts.toggle_session_panel',
  'side-panel': 'hooks.useKeyboardShortcuts.toggle_side_panel',
  'terminal': 'hooks.useKeyboardShortcuts.toggle_terminal',
  // Reuses the terminal panel's own "+" button label, so every locale already has it.
  'terminal-new': 'components.bottomTerminalPanel.new_terminal',
  // Reuses the tab's own × label, for the same reason.
  'terminal-close': 'components.bottomTerminalPanel.close_terminal',
  'terminal-prev': 'hooks.useKeyboardShortcuts.previous_terminal',
  'terminal-next': 'hooks.useKeyboardShortcuts.next_terminal',
  'side-terminal': 'hooks.useKeyboardShortcuts.toggle_side_terminal',
  'stop-turn': 'hooks.useKeyboardShortcuts.stop_reply',
  'recent-day': 'hooks.useKeyboardShortcuts.recent_filter_day',
  'recent-week': 'hooks.useKeyboardShortcuts.recent_filter_week',
  'recent-off': 'hooks.useKeyboardShortcuts.recent_filter_off',
  'terminal-clear': 'hooks.useKeyboardShortcuts.clear_terminal',
}

/**
 * Read-only reference rows for the user-rebindable panel toggles. Their
 * bindings live outside DEFAULT_SHORTCUTS (they are user-configurable and may be
 * unbound), so the caps reflect the live binding — or a muted "not set" when the
 * user has cleared it. Editing happens in Settings → Shortcuts.
 */
export function PanelToggleRows({ ids }: { ids: PanelToggleId[] }) {
  const { bindings } = usePanelToggleShortcuts()

  if (ids.length === 0) return null

  return (
    <>
      {ids.map(id => {
        const chord = bindings[id]
        return (
          <div key={id} className="flex items-center justify-between py-1.5 px-2 rounded-md hover:bg-bg-hover transition-colors">
            {/* A div, not a span: the label and the "Not set" state are separate
                catalog units; a block label ends the inline text run so the i18n
                render gate never sees them joined into one string. */}
            {/* A terminal-focus command can share its chord with a global one
                (Clear terminal and Search Everywhere on Cmd+K), so say which fires. */}
            {TERMINAL_FOCUS_PANEL_TOGGLE_IDS.has(id)
              ? (
                  <div>
                    <div className="text-[13px] text-text">{i18nT(PANEL_TOGGLE_LABEL_KEY[id])}</div>
                    <div className="text-muted text-[11px]">{i18nT('components.shortcutsModal.terminal_focus_only')}</div>
                  </div>
                )
              : <div className="text-[13px] text-text">{i18nT(PANEL_TOGGLE_LABEL_KEY[id])}</div>}
            {chord && chordReachable(chord)
              ? <span className="flex items-center gap-1"><KeyCapSequence caps={formatChordKeys(chord)} plus /></span>
              : <div className="text-muted text-[11px]">{i18nT('components.shortcutsModal.unset')}</div>}
          </div>
        )
      })}
    </>
  )
}

/**
 * Desktop-only reference row for the system-wide summon hotkey. Lives outside
 * DEFAULT_SHORTCUTS because it is not a renderer chord at all: the desktop
 * shell's main process registers it OS-wide (electron/global-hotkey.js) and it
 * works while the app is in the background. Renders the accelerator as
 * ACTUALLY bound, plus {@link GlobalHotkeyNotice} when that is not what the
 * stored preference asked for. A bound chord carries the "always works" tag:
 * the shell holds it, so the "Enable shortcuts" switch does not turn it off.
 * {@link useGlobalHotkey} returns null in a plain browser, which hides the row.
 * `onHandoff` lets an overlay host (the shortcuts modal) close itself once the
 * notice hands off to the chat underneath it.
 */
export function GlobalHotkeyRow({ onHandoff }: { onHandoff?: () => void } = {}) {
  const hotkey = useGlobalHotkey()
  if (!hotkey) return null
  const { accelerator } = hotkey
  return (
    <>
      {/* Unbound shows "Off" rather than hiding: a hidden switch cannot be turned back on. */}
      <ShortcutRow
        label={i18nT('components.shortcutsModal.show_or_focus_the_kiro_crew_window')}
        keys={formatAcceleratorKeys(accelerator, IS_MAC)}
        status={accelerator ? undefined : i18nT('components.shortcutsModal.global_hotkey_off')}
        tag={accelerator ? i18nT('components.shortcutsModal.always_works') : undefined}
      />
      <GlobalHotkeyNotice hotkey={hotkey} onHandoff={onHandoff} className="px-2" />
    </>
  )
}

/**
 * One line under the summon-hotkey row when the bound chord is not the one the
 * stored preference asked for: it fell back to the default, or nothing could be
 * registered. Shared by the reference row above and the recorder in Settings →
 * Shortcuts. An older shell sends no `requested`, so it never shows there.
 */
export function GlobalHotkeyNotice({ hotkey, onHandoff, className }: { hotkey: GlobalHotkeyInfo; onHandoff?: () => void; className?: string }) {
  const { accelerator, requested } = hotkey
  if (!requested || requested === accelerator) return null
  const message = i18nT(accelerator ? 'components.shortcutsModal.global_hotkey_fell_back' : 'components.shortcutsModal.global_hotkey_unavailable')
  return <ErrorNotice variant="inline" message={message} askAgent onHandoff={onHandoff} testId="global-hotkey-notice" className={className} />
}

/**
 * The help line under the summon-hotkey row in the shortcuts modal. A window
 * that can record the hotkey points at Settings → Shortcuts; elsewhere (a window
 * on a remote host, an older shell) the desktop config file is the way.
 */
function globalHotkeyModalHint(hotkey: GlobalHotkeyInfo | null): string {
  if (canRecordGlobalHotkey()) return i18nT('components.shortcutsModal.global_hotkey_hint_settings')
  return i18nT(hotkey?.accelerator ? 'components.shortcutsModal.global_hotkey_hint' : 'components.shortcutsModal.global_hotkey_hint_off')
}

function matchesQuery(text: string, query: string, queryWithoutPlus: string): boolean {
  if (!query) return true
  return text.includes(query) || (Boolean(queryWithoutPlus) && text.includes(queryWithoutPlus))
}

export default function ShortcutsModal({ onClose }: { onClose: () => void }) {
  const layout = useKeyboardLayout()
  const { enabled, macCtrl, toggle, toggleMacCtrl, saveError } = useShortcutPrefs()
  const { config: quickSearchConfig } = useQuickSearchShortcut()
  const { bindings: panelBindings } = usePanelToggleShortcuts()
  const terminalEnabled = useTerminalEnabled()
  const globalHotkey = useGlobalHotkey()
  const [searchQuery, setSearchQuery] = useState('')
  const normalizedQuery = searchQuery.trim().toLowerCase()
  const queryWithoutPlus = normalizedQuery.replace(/\+/g, ' ').replace(/\s+/g, ' ').trim()

  // Tab stays inside the dialog and focus returns to the opener on close.
  const dialogRef = useRef<HTMLDivElement>(null)
  useDialogFocusTrap(dialogRef, NO_ESCAPE, { handleEscape: false })
  // Escape answers through the page-wide Escape stack (#25202): the modal is
  // the newest layer, so one press clears its search or closes it, and a
  // flyout or menu still open underneath stays open. A press from inside
  // another dialog in front is that dialog's.
  useEscapeLayer(true, e => {
    if (e.isComposing || escapeFromAnotherDialog(e, dialogRef.current)) return 'yield'
    if (searchQuery) setSearchQuery('')
    else onClose()
    return 'take'
  }, ESCAPE_PRIORITY.dialog)
  // The search box takes the first focus, not the trap's first control (the
  // close button). Declared after the trap, so it runs after the trap's
  // focus-in, which has already captured the opener to restore.
  useEffect(() => {
    dialogRef.current?.querySelector<HTMLInputElement>('input')?.focus({ preventScroll: true })
  }, [])

  // Keep keystrokes inside the dialog away from the page's global shortcuts,
  // as `Modal` does: one of those (the command palette) would open a second
  // trapped overlay that fights this one for Tab. Two keys still travel:
  // Escape, for the layer above, and the chord that opened this dialog,
  // which closes it again.
  const bindings = useShortcutBindings()
  const isolateKeys = (e: React.KeyboardEvent) => {
    if (e.key === 'Escape') return
    if (matchShortcutEvent(e.nativeEvent, bindings, shortcutPlatform()) === 'shortcuts-modal') return
    e.stopPropagation()
  }

  const submitCommentsTaken = useSubmitCommentsChordTaken()
  const { works: splitWorks, unread: splitUnread, query: splitQuery } = useSplitChordWorks()
  const filteredGroups = useMemo(() => {
    void layout // chord glyphs follow the keyboard layout
    void submitCommentsTaken // `groupShortcuts` leaves the row out while it is taken
    return SHORTCUT_GROUPS.map(group => {
      const entries = groupShortcuts(group, macCtrl, { splitViewEnabled: splitWorks })
      const groupName = shortcutGroupLabel(group).toLowerCase()
      const matchingEntries = entries.filter(s => {
        if (!normalizedQuery) return true
        const label = shortcutLabel(s).toLowerCase()
        const { primary, secondary } = displayChords(s)
        const primaryStr = primary.join(' ').toLowerCase()
        const secondaryStr = secondary.map(sc => sc.caps.join(' ')).join(' ').toLowerCase()
        return (
          matchesQuery(label, normalizedQuery, queryWithoutPlus) ||
          matchesQuery(primaryStr, normalizedQuery, queryWithoutPlus) ||
          matchesQuery(secondaryStr, normalizedQuery, queryWithoutPlus) ||
          matchesQuery(groupName, normalizedQuery, queryWithoutPlus)
        )
      })
      return { group, entries: matchingEntries }
    }).filter(g => g.entries.length > 0)
  }, [layout, macCtrl, normalizedQuery, queryWithoutPlus, submitCommentsTaken, splitWorks])

  const showSearchEverywhere = useMemo(() => {
    void layout
    if (!normalizedQuery) return true
    const label = i18nT('components.shortcutsModal.search_everywhere').toLowerCase()
    const sectionName = i18nT('components.shortcutsModal.search').toLowerCase()
    const capsStr = formatQuickSearchKeys(quickSearchConfig).join(' ').toLowerCase()
    return (
      matchesQuery(label, normalizedQuery, queryWithoutPlus) ||
      matchesQuery(sectionName, normalizedQuery, queryWithoutPlus) ||
      matchesQuery(capsStr, normalizedQuery, queryWithoutPlus)
    )
  }, [layout, normalizedQuery, queryWithoutPlus, quickSearchConfig])

  const matchingPanelToggleIds = useMemo(() => {
    void layout
    const activeIds = PANEL_TOGGLE_IDS.filter(id => !TERMINAL_PANEL_TOGGLE_IDS.has(id) || terminalEnabled)
    if (!normalizedQuery) return activeIds
    const sectionName = i18nT('components.shortcutsModal.panel_toggles').toLowerCase()
    if (matchesQuery(sectionName, normalizedQuery, queryWithoutPlus)) return activeIds
    return activeIds.filter(id => {
      const label = i18nT(PANEL_TOGGLE_LABEL_KEY[id]).toLowerCase()
      const qualifier = TERMINAL_FOCUS_PANEL_TOGGLE_IDS.has(id) ? i18nT('components.shortcutsModal.terminal_focus_only').toLowerCase() : ''
      const chord = panelBindings[id]
      const chordStr = chord && chordReachable(chord) ? formatChordKeys(chord).join(' ').toLowerCase() : ''
      return (
        matchesQuery(label, normalizedQuery, queryWithoutPlus) ||
        (qualifier !== '' && matchesQuery(qualifier, normalizedQuery, queryWithoutPlus)) ||
        matchesQuery(chordStr, normalizedQuery, queryWithoutPlus)
      )
    })
  }, [layout, normalizedQuery, panelBindings, queryWithoutPlus, terminalEnabled])

  const showGlobalHotkey = useMemo(() => {
    if (!globalHotkey) return false
    if (!normalizedQuery) return true
    const label = i18nT('components.shortcutsModal.show_or_focus_the_kiro_crew_window').toLowerCase()
    const sectionName = i18nT('components.shortcutsModal.desktop_app').toLowerCase()
    // When unbound, the row shows an "Off" cap instead of key caps — match that
    // word so searching still surfaces the section a user came to turn on.
    const keys = globalHotkey.accelerator
      ? formatAcceleratorKeys(globalHotkey.accelerator, IS_MAC).join(' ').toLowerCase()
      : i18nT('components.shortcutsModal.global_hotkey_off').toLowerCase()
    return (
      matchesQuery(label, normalizedQuery, queryWithoutPlus) ||
      matchesQuery(sectionName, normalizedQuery, queryWithoutPlus) ||
      matchesQuery(keys, normalizedQuery, queryWithoutPlus)
    )
  }, [globalHotkey, normalizedQuery, queryWithoutPlus])

  const hasAnyResults =
    filteredGroups.length > 0 ||
    showSearchEverywhere ||
    matchingPanelToggleIds.length > 0 ||
    showGlobalHotkey

  return (
    // Backdrop click-to-dismiss is a supplementary mouse affordance; keyboard
    // users close via Escape, already wired through the Escape-stack
    // layer above, so the dialog role stays keyboard-accessible.
    // eslint-disable-next-line jsx-a11y/no-noninteractive-element-interactions
    <div ref={dialogRef} className="fixed inset-0 z-[100] flex items-center justify-center bg-bg/60 backdrop-blur-xs animate-rise p-safe" role="dialog" aria-modal="true" aria-label={i18nT('components.shortcutsModal.keyboard_shortcuts')} onClick={onClose} onKeyDown={isolateKeys}>
      {/* onClick only stops propagation so inner clicks don't hit the backdrop
          dismiss handler; it is event plumbing, not an interactive control. */}
      {/* eslint-disable-next-line jsx-a11y/click-events-have-key-events, jsx-a11y/no-static-element-interactions */}
      <div className="bg-card border border-border rounded-xl p-6 max-w-lg w-full mx-4 shadow-xl max-h-[80vh] overflow-y-auto" onClick={e => e.stopPropagation()}>
        <div className="flex justify-between items-center mb-4">
          <div className="flex items-center gap-2 text-sm font-bold text-text-strong"><Keyboard size={16} /> {i18nT('components.shortcutsModal.keyboard_shortcuts_2')}</div>
          <button className="text-muted cursor-pointer hover:text-text bg-transparent border-none" onClick={onClose} aria-label={i18nT('components.shortcutsModal.close')}><X size={16} /></button>
        </div>
        {/* Instant Search Filter */}
        <div className="relative mb-4">
          <SearchInput
            value={searchQuery}
            onChange={e => setSearchQuery(e.target.value)}
            placeholder={i18nT('components.shortcutsModal.search')}
            aria-label={i18nT('components.shortcutsModal.search')}
            className="[&>input]:pr-8"
          />
          {searchQuery && (
            <button
              type="button"
              onClick={() => setSearchQuery('')}
              className="absolute right-2.5 top-1/2 -translate-y-1/2 text-muted hover:text-text bg-transparent border-none cursor-pointer flex items-center justify-center p-0.5"
              aria-label={i18nT('components.ui.clear_filter')}
              data-testid="shortcuts-search-clear"
            >
              <X size={14} />
            </button>
          )}
        </div>

        {!hasAnyResults && normalizedQuery ? (
          <FilteredEmpty query={searchQuery} onClear={() => setSearchQuery('')} />
        ) : (
          <>
            {filteredGroups.map(({ group, entries }) => (
              <div key={group} className="mb-5 last:mb-0">
                <div className="text-[12px] font-medium text-muted uppercase tracking-wider mb-2">{shortcutGroupLabel(group)}</div>
                <div className="grid gap-1">
                  <ShortcutGroupRows entries={entries} hintClass="text-[11px] text-muted px-2 pb-1" />
                </div>
              </div>
            ))}
            {showSearchEverywhere && (
              <div className="mb-5 last:mb-0">
                <div className="text-[12px] font-medium text-muted uppercase tracking-wider mb-2">{i18nT('components.shortcutsModal.search')}</div>
                <div className="grid gap-1">
                  <SearchEverywhereRow />
                </div>
              </div>
            )}
            {matchingPanelToggleIds.length > 0 && (
              <div className="mb-5 last:mb-0">
                <div className="text-[12px] font-medium text-muted uppercase tracking-wider mb-2">{i18nT('components.shortcutsModal.panel_toggles')}</div>
                <div className="grid gap-1">
                  <PanelToggleRows ids={matchingPanelToggleIds} />
                </div>
              </div>
            )}
            {showGlobalHotkey && (
              <div className="mb-5 last:mb-0">
                <div className="text-[12px] font-medium text-muted uppercase tracking-wider mb-2">{i18nT('components.shortcutsModal.desktop_app')}</div>
                <div className="grid gap-1">
                  <GlobalHotkeyRow onHandoff={onClose} />
                </div>
                <div className="text-[11px] text-muted mt-1 px-2">{globalHotkeyModalHint(globalHotkey)}</div>
              </div>
            )}
          </>
        )}
        <div className="mt-4 pt-3 border-t border-border flex items-center justify-between">
          <span className="flex items-center gap-2 text-[12px] text-muted cursor-pointer">
            <Toggle checked={enabled} onChange={toggle} label={i18nT('components.shortcutsModal.enable_shortcuts')} />
            <span>{i18nT('components.shortcutsModal.enable_shortcuts')}</span>
          </span>
          <span className="text-[12px] text-muted flex items-center gap-1 flex-wrap justify-end">
            {shortcutsHelpChords().map((caps, i) => (
              <span key={i} className="flex items-center gap-1">
                {i > 0 && <span className="text-[11px] mx-1">{i18nT('components.shortcutsModal.or')}</span>}
                <KeyCapSequence caps={caps} plus />
              </span>
            ))}
            {/* Block element for the same reason as the tag in ShortcutRow: it must not
                read as one string with the "or" between the chords. */}
            <div>{i18nT('components.shortcutsModal.always_works')}</div>
          </span>
        </div>
        {IS_MAC && (
          <div className="mt-2 flex items-center">
            <span className="flex items-center gap-2 text-[12px] text-muted cursor-pointer">
              <Toggle checked={macCtrl} onChange={toggleMacCtrl} label={i18nT('components.shortcutsModal.use_ctrl_not_option_for_chat_1_to_9')} />
              <span>{i18nT('components.shortcutsModal.use_ctrl_not_option_for_chat_1_9')}</span>
            </span>
          </div>
        )}
        {/* No hand-off: this window opens over any page, and leaving that page would discard an
            unsaved draft on it (the allowed handles in IMessagePanel). */}
        {splitUnread && (
          <ErrorNotice impact="partial" message={i18nT('components.shortcutsModal.split_view_read_failed')} read testId="split-view-read-error" className="mt-3"
            actions={<Btn type="button" busy={splitQuery.isFetching} onClick={() => { void splitQuery.refetch() }}>{i18nT('components.mobileConnect.try_again')}</Btn>} />
        )}
        {saveError && (
          <ErrorNotice variant="inline" message={saveError} askAgent testId="shortcut-pref-save-error" className="mt-2" />
        )}
      </div>
    </div>
  )
}
