import { useState, useEffect, useCallback, useRef, useSyncExternalStore } from 'react'
import { useAppSelector } from '../store'
import { SHORTCUTS_ENABLED_EVENT, SHORTCUTS_ENABLED_KEY } from './useKeyboardShortcuts'
import { safeGetItem } from '../utils/safeStorage'
import {
  chordMatchesEvent,
  hasCustomChord,
  isModKEvent,
  loadQuickSearchConfig,
} from '../lib/quickSearchShortcut'

/**
 * Global trigger + open/close state for the Search Everywhere command palette.
 * The activation gesture is user-configurable (Settings → Shortcuts); this hook
 * reads the stored {@link QuickSearchConfig} live per keystroke and dispatches
 * accordingly. The three preset modes are:
 *
 *  - **`mod-k`** (default): ⌘K (macOS) / Ctrl+K (Windows/Linux) toggles the
 *    palette; double-Shift is off.
 *  - **`double-shift`** (opt-in): two bare `Shift` keydowns within
 *    {@link DOUBLE_SHIFT_WINDOW_MS}. This is the IntelliJ "Search Everywhere"
 *    gesture and is page-safe — a lone Shift has no default browser action, so
 *    nothing needs cancelling and it never collides with a real shortcut. It was
 *    the shipped default until remote-desktop sessions (RDP/ICA/PCoIP) were found
 *    to synthesise spurious repeat Shift events and open the palette by
 *    themselves.
 *  - **`custom`**: a user-recorded chord toggles the palette; double-Shift is
 *    off.
 *
 * **⌘K / Ctrl+K toggles the palette ONLY in `mod-k` mode**, where it is the
 * chosen gesture: `preventDefault()` keeps a browser/extension binding (e.g.
 * some "focus search") from stealing it, and it is cancelable in a real Chrome
 * tab unlike reserved combos (⌘P print, ⌘W close tab, ⌘1–9 tab switch). In
 * `double-shift` and `custom` the user picked a different trigger to reclaim
 * Ctrl+K — it is the terminal "clear to end of line" and many text inputs' own
 * binding — so the hook lets it fall through to the focused input rather than
 * opening the palette. Choosing `custom` only enters the recorder; it does not
 * persist `custom` until a valid chord is captured, so the PREVIOUS preset
 * stays live meanwhile (and a persisted-but-invalid custom chord falls back to
 * `mod-k` in {@link loadQuickSearchConfig}), and the palette's nav button
 * (openPalette) is always a trigger-independent route.
 *
 * All bindings honour the global "Enable shortcuts" toggle
 * ({@link SHORTCUTS_ENABLED_KEY}, shared with useKeyboardShortcuts /
 * useInstanceShortcuts and surfaced by the Settings → Shortcuts "Search
 * Everywhere" row). Both the flag and the shortcut config are read live per
 * keystroke — a Settings change takes effect without re-registering the
 * listener — so when shortcuts are off, every binding falls through to the
 * browser. The palette stays reachable via its nav button, which calls
 * `openPalette` directly and is unaffected by the gate.
 *
 * The listener is attached to `window` (not an element) so the gesture works
 * regardless of focus — including while a chat textarea or a nav row is
 * focused — matching the "search everywhere" intent.
 *
 * Mount the returned `open`/`close` into a single `<CommandPalette/>` at the
 * app shell; the palette itself owns the in-modal keyboard nav (arrows / Enter
 * / Tab / Esc) via `useListKeyboardNav`, so this hook deliberately stops at the
 * trigger + visibility toggle.
 */

/**
 * Max gap between the two Shift keydowns to count as a double-tap. Kept
 * deliberately tight (250ms): a wider window makes the palette pop open on
 * incidental Shift taps (e.g. reaching for a capital, then hesitating) that
 * were never meant as the gesture. 250ms is comfortably reachable as an
 * intentional double-tap while cutting most accidental opens; the nav button
 * remains as an unambiguous alternative.
 */
export const DOUBLE_SHIFT_WINDOW_MS = 250

/** Live read of the global shortcuts toggle (default on; '0' means disabled). */
const shortcutsEnabled = () => safeGetItem(SHORTCUTS_ENABLED_KEY) !== '0'

function subscribePaletteShortcuts(onChange: () => void): () => void {
  // `key === null` is a `localStorage.clear()` in another tab.
  const onStorage = (e: StorageEvent) => { if (e.key === SHORTCUTS_ENABLED_KEY || e.key === null) onChange() }
  window.addEventListener(SHORTCUTS_ENABLED_EVENT, onChange)
  window.addEventListener('storage', onStorage)
  return () => {
    window.removeEventListener(SHORTCUTS_ENABLED_EVENT, onChange)
    window.removeEventListener('storage', onStorage)
  }
}

/**
 * Whether the palette's keyboard bindings open it in this tab right now, as a
 * render value. The keydown handler below reads the flag from storage on every
 * keystroke, so a change made in ANOTHER tab applies here at once; this view
 * follows the same read, re-rendering on the same-tab event Settings fires and
 * on the `storage` event another tab's write fires. That differs on purpose
 * from useShortcutsEnabled (useNavShortcutHint), which follows only the same-tab
 * event because the chords it advertises do. Consumers that hide another route
 * into the palette while the chord is live (the top-bar search trigger,
 * useAppShell) read this one, so the route comes back the moment the chord stops.
 */
export function usePaletteShortcutsEnabled(): boolean {
  return useSyncExternalStore(subscribePaletteShortcuts, shortcutsEnabled, shortcutsEnabled)
}

export interface UseCommandPalette {
  /** Whether the palette is currently shown. */
  open: boolean
  /** Force the palette open (e.g. from a nav button). */
  openPalette: () => void
  /** Close the palette (Escape / overlay click / post-activation). */
  close: () => void
  /** Flip open ⇄ closed (backs the ⌘K alias). */
  toggle: () => void
  /**
   * The control that held focus when the last gesture fired: the header button,
   * a nav row, the chat composer. Read here, at the gesture, because by the time
   * the surface mounts, its loading field or its own autofocused input holds
   * focus. The surface returns focus to it when dismissed.
   */
  opener: HTMLElement | null
}

/** The focused control, or null when focus is on the page itself. */
function focusedControl(): HTMLElement | null {
  const el = document.activeElement
  return el instanceof HTMLElement && el !== document.body ? el : null
}

/** `enabled: false` (the desktop agent's panel window): no chord opens the palette. */
export function useCommandPalette({ enabled = true }: { enabled?: boolean } = {}): UseCommandPalette {
  const [open, setOpen] = useState(false)
  const [opener, setOpener] = useState<HTMLElement | null>(null)
  // Timestamp of the last *bare* Shift keydown, for double-tap detection.
  // 0 means "no pending first tap".
  const lastShiftRef = useRef(0)
  // Which pane this document is showing. Top-level dashboards own `activeId`;
  // embedded panes receive the parent-owned identity through `host.activeId`.
  // Stable fallbacks keep partial test stores supported.
  const activeInstanceId = useAppSelector(s => s.instances?.activeId ?? null)
  const hostActiveInstanceId = useAppSelector(s => s.instances?.host?.activeId)
  const hostModelPresent = hostActiveInstanceId !== undefined
  const visibleActiveInstanceId = hostModelPresent ? hostActiveInstanceId : activeInstanceId
  // The pane identity this hook last saw, including which model supplied it. A
  // newly relayed host model establishes the embedded baseline rather than
  // representing a pane switch. Seeded at mount to suppress the initial effect.
  const lastInstanceRef = useRef({ hostModelPresent, activeId: visibleActiveInstanceId })

  const openPalette = useCallback(() => {
    setOpener(focusedControl())
    setOpen(true)
  }, [])
  const close = useCallback(() => setOpen(false), [])
  const toggle = useCallback(() => {
    setOpener(focusedControl())
    setOpen(v => !v)
  }, [])

  // Switching the visible pane dismisses the palette.
  //
  // ⌘/Ctrl+digit (useInstanceShortcuts) is a GLOBAL chord bound on `document`, so it
  // fires while the palette is open and does exactly what it promises — the pane
  // behind changes — but the modal stayed up, over the instance the user had just
  // asked to look at, still offering that instance's predecessor's sessions.
  //
  // Keyed on the visible pane identity rather than on the keystroke. The chord is
  // Electron-only and is bound in two documents: the top-level listener dispatches
  // `setActiveId`, while the embedded listener relays `mc-switch-instance` to the
  // parent. The parent updates its `activeId` and broadcasts an `mc-host-model`;
  // `EmbeddedHostBridge` writes that model to `host` in the pane's store. Tracking
  // the active id from the model owned by this document covers both routes.
  //
  // Note the tab strip is NOT such a door while the palette is up: the overlay is
  // modal and intercepts the pointer, so the topbar cannot be clicked (measured in
  // scripts/capture-command-bar-recent-switch.mjs). The keyboard is the only way to
  // switch panes from behind the palette, which is why the bug was reachable at all.
  //
  // This belongs to the hook that OWNS the open state rather than to the app shell:
  // the palette and any app overlay that replaces it share this state, so both are
  // dismissed by one rule instead of each growing its own.
  useEffect(() => {
    const current = { hostModelPresent, activeId: visibleActiveInstanceId }
    const last = lastInstanceRef.current
    lastInstanceRef.current = current

    // A host model arriving or disappearing changes which store field is
    // authoritative, not which pane is visible. Use its first value as the new
    // baseline so relay initialization cannot dismiss an open palette.
    if (last.hostModelPresent !== current.hostModelPresent) return
    if (last.activeId === current.activeId) return
    setOpen(false)
  }, [hostModelPresent, visibleActiveInstanceId])

  useEffect(() => {
    if (!enabled) return
    const onKeyDown = (e: KeyboardEvent) => {
      // Honour the global "Enable shortcuts" toggle. Read live so a Settings
      // change applies without re-registering. When off, every binding falls
      // through to the browser; the palette's nav button (openPalette) is
      // unaffected. Reset any pending first Shift tap so re-enabling can't
      // resume a half-formed double-tap from across the disabled window.
      if (!shortcutsEnabled()) {
        lastShiftRef.current = 0
        return
      }

      // Read the activation preference live, so a Settings change takes effect
      // on the very next keystroke without re-registering this listener.
      const config = loadQuickSearchConfig()
      const customBound = hasCustomChord(config)

      // ⌘K / Ctrl+K — toggle. Active ONLY in `mod-k` mode, where it is the
      // chosen gesture. In `double-shift` and `custom` the user has selected a
      // different trigger precisely to free this chord (Ctrl+K is the terminal
      // "clear to end of line" and many inputs' own binding), so it must pass
      // through to the focused input instead of opening the palette. Require no
      // other modifiers so it doesn't swallow richer combos. Cancelable in a
      // real Chrome tab.
      if (config.mode === 'mod-k' && isModKEvent(e)) {
        e.preventDefault()
        lastShiftRef.current = 0
        toggle()
        return
      }

      // Custom chord — toggle. Only when the user has recorded a valid chord.
      if (customBound && config.custom && chordMatchesEvent(e, config.custom)) {
        e.preventDefault()
        lastShiftRef.current = 0
        toggle()
        return
      }

      // double-Shift — open. Only in `double-shift` mode. Two bare Shift presses
      // in quick succession. Modifier-combined Shift (Shift+Enter, Shift+letter
      // for capitals, Alt+Shift+… app shortcuts) is excluded via the modifier
      // guard, and held-Shift auto-repeat is ignored.
      if (
        config.mode === 'double-shift' &&
        e.key === 'Shift' &&
        !e.metaKey &&
        !e.ctrlKey &&
        !e.altKey
      ) {
        if (e.repeat) return
        const now = Date.now()
        if (lastShiftRef.current !== 0 && now - lastShiftRef.current <= DOUBLE_SHIFT_WINDOW_MS) {
          lastShiftRef.current = 0
          openPalette()
        } else {
          lastShiftRef.current = now
        }
        return
      }

      // Any other key between the two taps cancels the pending first tap, so
      // "Shift, type something, Shift" never spuriously opens the palette.
      lastShiftRef.current = 0
    }

    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [enabled, openPalette, toggle])

  return { open, openPalette, close, toggle, opener }
}
