import { chordLetter } from '../lib/shortcutRegistry'

/** Pure rules for the terminal's find and fullscreen affordances (the layout
 *  rules, the per-platform find/fullscreen chord match and the keycaps the
 *  dock shows) and the chord-letter match its key handler shares, kept out of
 *  the components so they unit-test without rendering. */

/** Whether a keydown is the lowercase Latin `letter` of a terminal chord, by
 *  the dashboard's one letter rule ({@link chordLetter}): the letter TYPED, so
 *  on a remapped Latin layout such as Dvorak, Ctrl+U on QWERTY's F position
 *  still reaches the shell as kill-line, and the key that types `f` opens find;
 *  the physical position only when the typed key is not a Latin letter, so
 *  non-Latin layouts (and macOS Option glyphs) keep a working chord. */
export function isChordLetter(key: string, code: string, letter: string): boolean {
  return chordLetter(key, code) === letter
}

/** Whether a keydown is the F of the find/fullscreen chord. */
export function isFindChordKey(key: string, code: string): boolean {
  return isChordLetter(key, code, 'f')
}

/** What a keydown in a focused terminal (or its find bar) asks for, if
 *  anything. Per platform, because the shell owns bare Ctrl+F everywhere
 *  (readline forward-char, page-forward in less/man/vim):
 *  - macOS: Cmd+F finds, Cmd+Shift+F toggles fullscreen. Ctrl+F is the shell's.
 *  - Linux/Windows: Ctrl+Shift+F finds. Bare Ctrl+F is the shell's and passes
 *    through unchanged. Fullscreen has no chord there; its overflow-menu item
 *    is the way in.
 *  Alt, and Cmd+Ctrl together, never match. */
export type TerminalChord = 'find' | 'fullscreen' | null

export function terminalChord(
  e: { key: string; code: string; ctrlKey: boolean; metaKey: boolean; shiftKey: boolean; altKey: boolean },
  mac: boolean,
): TerminalChord {
  if (e.altKey || !isFindChordKey(e.key, e.code)) return null
  if (mac) {
    if (!e.metaKey || e.ctrlKey) return null
    return e.shiftKey ? 'fullscreen' : 'find'
  }
  if (e.ctrlKey && !e.metaKey && e.shiftKey) return 'find'
  return null
}

/** The keycap the overflow menu shows next to Find. Keycap data, not copy. */
export function findKeycap(mac: boolean): string {
  return mac ? '⌘F' : 'Ctrl+Shift+F'
}

/** The keycap the Fullscreen menu row and the Exit fullscreen tooltip show, or null where the
 *  platform has no fullscreen chord (Linux/Windows). */
export function fullscreenKeycap(mac: boolean): string | null {
  return mac ? '⇧⌘F' : null
}

/** The fullscreen chord in `aria-keyshortcuts` form, or undefined where the
 *  platform has none. */
export function fullscreenAriaKeyshortcuts(mac: boolean): string | undefined {
  return mac ? ['Meta', 'Shift', 'F'].join('+') : undefined
}

/** Whether the dock terminal may go fullscreen. Fullscreen fills the dashboard
 *  content area, whose stacking context only exists on desktop; on a mobile
 *  viewport the shell's nav drawer and scrims must paint over the content, so a
 *  maximized terminal there would cover them. Desktop only. */
export function isTerminalFullscreenAllowed(isMobile: boolean): boolean {
  return !isMobile
}

/** The stacking-context class `<main>` carries. Isolate while a relay connection
 *  retries: main is inert and covered, so its inline modals and drawers must stay
 *  under the reconnecting view. Otherwise isolate only when the dock terminal is
 *  actually rendered AND maximized: the maximized panel is a later sibling of
 *  `<main>` and must paint above the in-content chat layers it covers.
 *  Track the dock's render condition (`terminalEnabled && !terminalPoppedOut`),
 *  not the bare fullscreen flag, which persists across a pop-out and a disable.
 *  Without either covering surface, add no stacking context so page-level inline
 *  modals can paint over the dock. */
export function mainStackingClass(opts: {
  isTerminalFullscreen: boolean
  terminalEnabled: boolean
  terminalPoppedOut: boolean
  relayRetrying?: boolean
}): string {
  const maximizedPanelOnScreen =
    opts.isTerminalFullscreen && opts.terminalEnabled && !opts.terminalPoppedOut
  return maximizedPanelOnScreen || opts.relayRetrying ? 'isolate' : ''
}
