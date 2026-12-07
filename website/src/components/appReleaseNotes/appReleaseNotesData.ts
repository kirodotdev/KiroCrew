/**
 * The wire shapes of the owner's app release-notes routes, and the client half of
 * their caps (rfc-app-release-notes §6). The server caps every response already;
 * these are enforced again here because the body is app text and a cap only one
 * side enforces is not a cap.
 *
 * `GET /api/release-notes/apps` lists, for at most three apps, each app's newest
 * unseen sections and the other unseen keys (`omittedKeys`), which closing the
 * dialog acknowledges without showing them. `baselinePending` names the apps the
 * dashboard must baseline: their first sight is silent.
 */
import { truncateUnits } from '../../messageActions/messageText'

/** Apps per dialog; the rest wait for the next page load. */
export const MAX_APPS_PER_DIALOG = 3
/** Newest unseen sections one app shows. */
export const MAX_SHOWN_SECTIONS = 10
/** A section title, in UTF-16 units. */
export const MAX_HEADING_UNITS = 200
/** A section body, in UTF-16 units, cut at a line boundary. */
export const MAX_BODY_UNITS = 20_000
/** An app's `displayName` in its part's header, in UTF-16 units. */
export const MAX_DISPLAY_NAME_UNITS = 40
/** Keys one `seen` post may carry; the server refuses a longer list outright. */
export const MAX_SEEN_KEYS = 200
/** One key's length the server accepts. */
export const MAX_KEY_CHARS = 1024

export interface AppReleaseNotesSection {
  key: string
  title: string
  body: string
  /** The body was cut, by the server or here. */
  truncated?: boolean
}

export interface AppReleaseNotesPart {
  /** The install name: a slug the app cannot choose to match another app. */
  name: string
  displayName: string
  /** The first page's `icon`, as the app wrote it. */
  glyph: string
  hasPage: boolean
  /** False until the owner has once marked this app's notes seen or muted it. */
  introduced: boolean
  sections: AppReleaseNotesSection[]
  omittedKeys: string[]
}

export interface AppReleaseNotesListing {
  apps: AppReleaseNotesPart[]
  baselinePending: string[]
}

/** `GET /api/release-notes/apps/{name}`: what the Permissions card's switch reads. */
export interface AppReleaseNotesState {
  declared: boolean
  baselined: boolean
  introduced: boolean
  muted: boolean
}

export type AppReleaseNotesSeenBody = { keys: string[] } | { baseline: true }

const str = (v: unknown): string => (typeof v === 'string' ? v : '')

const isKey = (v: unknown): v is string => typeof v === 'string' && v.length > 0 && v.length <= MAX_KEY_CHARS

/** `displayName` within the header cap, an ellipsis marking a cut, as the server cuts it. */
export function capDisplayName(name: string): string {
  if (name.length <= MAX_DISPLAY_NAME_UNITS) return name
  return truncateUnits(name, MAX_DISPLAY_NAME_UNITS - 1).text + '…'
}

/** The body within its cap, cut after the last whole line that fits. */
export function capBody(body: string): { body: string; truncated: boolean } {
  const cut = truncateUnits(body, MAX_BODY_UNITS)
  if (!cut.truncated) return { body, truncated: false }
  const lastBreak = cut.text.lastIndexOf('\n')
  return { body: (lastBreak > 0 ? cut.text.slice(0, lastBreak) : cut.text).trimEnd(), truncated: true }
}

function normalizeSection(raw: unknown): AppReleaseNotesSection | null {
  if (!raw || typeof raw !== 'object') return null
  const r = raw as Record<string, unknown>
  if (!isKey(r.key)) return null
  const { body, truncated } = capBody(str(r.body))
  return {
    key: r.key,
    title: truncateUnits(str(r.title), MAX_HEADING_UNITS).text,
    body,
    truncated: truncated || r.truncated === true,
  }
}

function normalizePart(raw: unknown): AppReleaseNotesPart | null {
  if (!raw || typeof raw !== 'object') return null
  const r = raw as Record<string, unknown>
  const name = str(r.name)
  if (!name) return null
  const all = (Array.isArray(r.sections) ? r.sections : []).map(normalizeSection).filter((s): s is AppReleaseNotesSection => s !== null)
  if (all.length === 0) return null
  const shown = all.slice(0, MAX_SHOWN_SECTIONS)
  // A section past the shown cap is acknowledged with the server's omitted keys.
  const omitted = [...all.slice(MAX_SHOWN_SECTIONS).map(s => s.key), ...(Array.isArray(r.omittedKeys) ? r.omittedKeys.filter(isKey) : [])]
  return {
    name,
    displayName: capDisplayName(str(r.displayName) || name),
    glyph: str(r.glyph),
    hasPage: r.hasPage === true,
    introduced: r.introduced === true,
    sections: shown,
    omittedKeys: [...new Set(omitted)],
  }
}

/**
 * The listing with every cap applied: at most three apps in install-name order,
 * each with at most ten sections that carry a key. An app left with no section to
 * show is dropped, so it is neither shown nor marked seen.
 */
export function normalizeListing(raw: unknown): AppReleaseNotesListing {
  const r = (raw && typeof raw === 'object' ? raw : {}) as Record<string, unknown>
  const apps = (Array.isArray(r.apps) ? r.apps : [])
    .map(normalizePart)
    .filter((p): p is AppReleaseNotesPart => p !== null)
    // Byte order of the install names, the order the server lists them in.
    .sort((a, b) => (a.name < b.name ? -1 : a.name > b.name ? 1 : 0))
    .slice(0, MAX_APPS_PER_DIALOG)
  const pending = Array.isArray(r.baselinePending) ? r.baselinePending.filter((n): n is string => typeof n === 'string' && n.length > 0) : []
  return { apps, baselinePending: [...new Set(pending)] }
}

/** What closing the dialog acknowledges for one shown app: its shown keys, then its omitted ones. */
export function seenKeysFor(part: AppReleaseNotesPart): string[] {
  return [...new Set([...part.sections.map(s => s.key), ...part.omittedKeys])].slice(0, MAX_SEEN_KEYS)
}
