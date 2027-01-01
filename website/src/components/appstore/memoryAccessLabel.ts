import { i18nT } from '../../i18n/t'

// One whole sentence per manifest `permissions.memory` value. `true` and the
// documented strings get their own wording; any other string is shown as it is
// inside the sentence, so a new value never renders blank.
const MEMORY_ACCESS_KEYS = {
  'app-scoped': 'components.appstore.permissionTitles.memory_own',
  shared: 'components.appstore.permissionTitles.memory_shared',
} as const

/** The title (`permissionTitles`) of a truthy `permissions.memory` value. */
export function memoryAccessLabel(value: boolean | string): string {
  const text = String(value)
  // A plain `true` reaches here as "True" from the installed manifest, and as "yes"
  // from an app card's row (`change_card_app_plans._grant_text`).
  if (text === 'yes' || text.toLowerCase() === 'true') return i18nT('components.appstore.permissionTitles.memory_yes')
  return Object.hasOwn(MEMORY_ACCESS_KEYS, text)
    ? i18nT(MEMORY_ACCESS_KEYS[text as keyof typeof MEMORY_ACCESS_KEYS])
    : i18nT('components.appstore.permissionTitles.memory_value', { value: text })
}

/**
 * Whether a `permissions.memory` value asks for memory access at all. The
 * manifest parser stores the field with `str()`, so a JSON `false` or `null` in
 * app.json arrives as the text "False" or "None". The stored text stays as it
 * is, because the app's signature covers it; only the page reads it as no
 * request.
 */
export function memoryRequested(value: unknown): boolean {
  if (value === true) return true
  if (typeof value !== 'string') return false
  const text = value.trim().toLowerCase()
  return text !== '' && text !== 'false' && text !== 'none'
}
