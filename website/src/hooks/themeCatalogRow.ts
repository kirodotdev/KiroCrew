/**
 * One row of `GET /api/themes`, and the picker entry `useTheme` builds from it.
 */
import type { ThemeEntry } from './useTheme'

/** Where an installed pack's install recorded it came from; null for a pack
 *  installed before sources were recorded. `url` / `path` are sent only to the
 *  owner or a teammate; any other dashboard session gets `type` alone. */
export interface ThemeInstallSource {
  type: string
  url?: string
  path?: string
}

export interface ThemeListRow {
  slug: string
  name: string
  emoji: string
  /** `'installed'` for a pack directory; absent for an editor-created theme. */
  source?: string
  refreshable?: boolean
  install_source?: ThemeInstallSource | null
  /** True for a pack that ships with Kiro Crew (read-only; not in the custom list). */
  official?: boolean
}

/** The picker entry for one listed theme. */
export function themeEntryFromRow(t: ThemeListRow): ThemeEntry {
  const installed = t.source === 'installed'
  const entry: ThemeEntry = { value: `custom-${t.slug}`, label: `${t.emoji} ${t.name}`, custom: true, installed }
  if (t.official === true) entry.official = true
  if (!installed) return entry
  entry.refreshable = t.refreshable === true
  entry.sourceRecorded = t.install_source != null
  const label = t.install_source?.url ?? t.install_source?.path
  if (label) entry.sourceLabel = label
  return entry
}
