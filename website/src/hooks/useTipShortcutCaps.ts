import { useActionShortcutHint } from './useActionShortcutHint'
import { formatChordCaps } from './useKeyboardShortcuts'
import { useKeyboardLayout, useShortcutsEnabled } from './useNavShortcutHint'
import { usePanelToggleShortcuts } from './usePanelToggleShortcuts'
import { useQuickSearchShortcut } from './useQuickSearchShortcut'
import { isMac } from '../utils/platform'
import { chordReachable, formatChordKeys, formatQuickSearchKeys } from '../lib/quickSearchShortcut'
import { chordCode, type LayoutMap } from '../lib/shortcutRegistry'

/**
 * Tip `shortcut` names that are not rebindable registry actions. Any other name
 * is a registry id (`shortcutRegistry.ts`) read through `useActionShortcutHint`.
 *  - `toggle-terminal`: the docked terminal's rebindable panel toggle.
 *  - `open-command-bar`: the Command Bar's gesture; double-Shift is a gesture,
 *    not a chord, so it shows nothing.
 *  - `split-view`: the fixed split chord (`splitChord.ts`). It does nothing while
 *    Split View is off (`dashboard.session_grid`), so `ThinkingTipController`
 *    drops it from the tip then.
 */
export const TIP_SHORTCUT_ALIASES: readonly string[] = ['toggle-terminal', 'open-command-bar', 'split-view']

/**
 * The keycaps of the live chord for the shortcut action a tip names, in the
 * user's platform glyphs, or null when the tip has none, shortcuts are off, the
 * action is unbound, or no key of the user's layout types the chord. A tip
 * never advertises a keypress that does nothing.
 */
export function useTipShortcutCaps(action: string | undefined): string[] | null {
  const caps = useChordCaps(action)
  // macOS spells a chord as one run of glyphs (⌘D), which is one keycap; elsewhere each key is a cap.
  return caps && isMac ? [caps.join('')] : caps
}

/**
 * Whether a key of `layout` types `letter`. `isSplitChord` and `isModKEvent` match the typed
 * letter (`e.key`), not the key's position. As in `layoutReaches`, a letter whose own key the
 * map does not report counts as typed: headless Chromium reports an empty map.
 */
export const typesLetter = (layout: LayoutMap | null, letter: string) =>
  !layout?.get(chordCode(letter, '')) || [...layout.values()].includes(letter)

function useChordCaps(action: string | undefined): string[] | null {
  const layout = useKeyboardLayout()
  const enabled = useShortcutsEnabled()
  const hint = useActionShortcutHint(action ?? '')
  const { bindings: panel } = usePanelToggleShortcuts()
  const { config } = useQuickSearchShortcut()
  if (!action || !enabled) return null
  if (action === 'split-view') return typesLetter(layout, 'd') ? formatChordCaps({ key: 'd', mod: true }, action) : null
  if (action === 'toggle-terminal') {
    const chord = panel.terminal
    return chord && chordReachable(chord) ? formatChordKeys(chord) : null
  }
  if (action === 'open-command-bar') {
    if (config.mode === 'double-shift' || (config.mode === 'mod-k' && !typesLetter(layout, 'k'))) return null
    const keys = formatQuickSearchKeys(config)
    return keys.length > 0 ? keys : null
  }
  return hint && chordReachable(hint.chord) ? formatChordCaps(hint.chord, action) : null
}
