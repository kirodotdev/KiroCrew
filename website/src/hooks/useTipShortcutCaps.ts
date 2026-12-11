import { useActionShortcutHint } from './useActionShortcutHint'
import { formatChordCaps } from './useKeyboardShortcuts'
import { useKeyboardLayout, useShortcutsEnabled } from './useNavShortcutHint'
import { usePanelToggleShortcuts } from './usePanelToggleShortcuts'
import { useQuickSearchShortcut } from './useQuickSearchShortcut'
import { isMac } from '../utils/platform'
import { chordReachable, formatChordKeys } from '../lib/quickSearchShortcut'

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

function useChordCaps(action: string | undefined): string[] | null {
  useKeyboardLayout()
  const enabled = useShortcutsEnabled()
  const hint = useActionShortcutHint(action ?? '')
  const { bindings: panel } = usePanelToggleShortcuts()
  const { config } = useQuickSearchShortcut()
  if (!action || !enabled) return null
  if (action === 'split-view') return formatChordCaps({ key: 'd', mod: true }, action)
  if (action === 'toggle-terminal') {
    const chord = panel.terminal
    return chord && chordReachable(chord) ? formatChordKeys(chord) : null
  }
  if (action === 'open-command-bar') {
    const chord = config.mode === 'mod-k' ? { key: 'k', mod: true } : config.mode === 'custom' ? config.custom : undefined
    return chord && chordReachable(chord) ? formatChordKeys(chord) : null
  }
  return hint && chordReachable(hint.chord) ? formatChordCaps(hint.chord, action) : null
}
