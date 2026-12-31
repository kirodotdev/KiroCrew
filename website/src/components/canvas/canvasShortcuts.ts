/**
 * How the canvas spells a keyboard shortcut. A Mac shows the modifier symbols;
 * elsewhere a shortcut is spelled in words, which some keyboards print
 * differently (German "Strg" for Ctrl), so each whole shortcut is one catalog
 * string with the key filled in.
 */

import { useTranslation } from 'react-i18next'

export function useShortcutLabels() {
  const { t } = useTranslation()
  const isMac = typeof navigator !== 'undefined' && /Mac|iPhone|iPad/.test(navigator.platform)
  return {
    ctrl: (key: string) => (isMac ? `⌘${key}` : t('components.canvas.shortcut_ctrl', { key })),
    shiftCtrl: (key: string) => (isMac ? `⇧⌘${key}` : t('components.canvas.shortcut_shift_ctrl', { key })),
    altShiftCtrl: (key: string) => (isMac ? `⌥⇧⌘${key}` : t('components.canvas.shortcut_alt_shift_ctrl', { key })),
  }
}
