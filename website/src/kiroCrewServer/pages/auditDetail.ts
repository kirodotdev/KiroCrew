/**
 * The audit log's detail line, in words: each detail the server recorded reads
 * as a short phrase ("With a password", "Shared with Priya Nair"), a detail that
 * says nothing a reader can act on (a false flag, a share's grantee type) is
 * left out, and one this build does not know reads as "Label: value".
 *
 * Also the two things the page does with a whole page of entries: fold a run of
 * the same thing done by the same person into one row, and write the entries
 * out as CSV.
 */
import { i18nT } from '../../i18n/t'
import type { AuditEntry, ProviderInfo } from '../types'

/** The provider ids the server reserves (`ids.py`): the rest are an admin's own, by name. */
const PROVIDER_KEYS: Readonly<Record<string, string>> = {
  dev: 'kiroCrewServer.auditDetail.provider_dev',
  local: 'kiroCrewServer.auditDetail.provider_local',
}


/** A recorded reason code, in words; an unknown one reads as its words. */
const REASON_KEYS: Readonly<Record<string, string>> = {
  rate_limited: 'kiroCrewServer.auditDetail.reason_rate_limited',
  bad_password: 'kiroCrewServer.auditDetail.reason_bad_password',
}

/** How a member signs in, by name: the reserved ids in words, an admin's provider by its own name. */
export function providerLabel(id: string, providers: readonly ProviderInfo[] = []): string {
  const known = PROVIDER_KEYS[id]
  if (known) return i18nT(known)
  return providers.find(p => p.id === id)?.name ?? id
}

function words(code: string): string {
  const text = code.replace(/[_.]+/g, ' ').trim()
  return text ? text[0].toUpperCase() + text.slice(1) : text
}

function valueText(value: unknown, labels: Record<string, string>): string {
  if (typeof value === 'string') return labels[value] ?? value
  if (typeof value === 'number' || typeof value === 'boolean') return String(value)
  if (Array.isArray(value)) return value.map(v => valueText(v, labels)).join(', ')
  return JSON.stringify(value)
}

/** One detail as a phrase, or null when it says nothing worth reading. */
export function detailPhrase(key: string, value: unknown, labels: Record<string, string>, providers: readonly ProviderInfo[] = []): string | null {
  if (value === null || value === undefined || value === '' || value === false) return null
  const text = valueText(value, labels)
  switch (key) {
    case 'admin':
      return value === true ? i18nT('kiroCrewServer.auditDetail.as_admin') : null
    case 'provider':
      return i18nT('kiroCrewServer.auditDetail.provider', { name: typeof value === 'string' ? providerLabel(value, providers) : text })
    case 'grantee':
      return i18nT('kiroCrewServer.auditDetail.grantee', { name: text })
    // Who the grantee is already reads from its name; the type is the server's bookkeeping.
    case 'grantee_type':
      return null
    case 'credentials_confirmed':
      return value === true ? i18nT('kiroCrewServer.auditDetail.credentials_confirmed') : null
    case 'folder':
      return i18nT('kiroCrewServer.auditDetail.folder', { name: text })
    case 'profile':
      return i18nT('kiroCrewServer.auditDetail.profile', { name: text })
    case 'run_as':
      return value === 'owner' ? i18nT('kiroCrewServer.auditDetail.run_as_owner') : i18nT('kiroCrewServer.auditDetail.run_as', { name: text })
    case 'reason': {
      const known = typeof value === 'string' ? REASON_KEYS[value] : undefined
      return known ? i18nT(known) : words(text)
    }
    case 'role':
      return i18nT(value === 'admin' ? 'kiroCrewServer.auditDetail.role_admin' : 'kiroCrewServer.auditDetail.role_member')
    case 'pool':
      return i18nT('kiroCrewServer.auditDetail.pool', { name: text })
    case 'runner':
      return i18nT('kiroCrewServer.auditDetail.runner', { name: text })
    case 'minutes':
    case 'idle_minutes':
      return typeof value === 'number' ? i18nT('kiroCrewServer.auditDetail.minutes', { n: value }) : words(text)
    case 'seconds':
      return typeof value === 'number' ? i18nT('kiroCrewServer.auditDetail.seconds', { n: value }) : words(text)
    case 'attempt':
      return typeof value === 'number' ? i18nT('kiroCrewServer.auditDetail.attempt', { n: value }) : null
    default:
      if (value === true) return words(key)
      return i18nT('kiroCrewServer.auditDetail.other', { label: words(key), value: text })
  }
}

/** Every phrase an entry's detail reads as, in the order it was recorded. */
export function detailPhrases(entry: AuditEntry, labels: Record<string, string>, providers: readonly ProviderInfo[] = []): string[] {
  return Object.entries(entry.detail ?? {})
    .map(([k, v]) => detailPhrase(k, v, labels, providers))
    .filter((p): p is string => p !== null)
}

/** One row of the log: an entry and how many more like it came straight before it. */
export interface AuditGroup { entry: AuditEntry; count: number; oldest: number }

/**
 * Fold a run of entries that read the same (same person, same action, same
 * target, same detail) into one row: five sign-ins in two minutes buried the
 * share that came between them.
 */
export function groupRuns(entries: AuditEntry[], labels: Record<string, string>, providers: readonly ProviderInfo[] = []): AuditGroup[] {
  const out: AuditGroup[] = []
  let lastKey = ''
  for (const e of entries) {
    const key = JSON.stringify([e.actor, e.action, e.target, detailPhrases(e, labels, providers)])
    const last = out[out.length - 1]
    if (last && key === lastKey) {
      last.count += 1
      last.oldest = e.at
    } else {
      out.push({ entry: e, count: 1, oldest: e.at })
      lastKey = key
    }
  }
  return out
}

function csvCell(text: string): string {
  // A cell that starts like a formula is quoted with a leading apostrophe, so a
  // spreadsheet never runs a name someone chose for their Crew.
  const safe = /^[=+\-@\t\r]/.test(text) ? `'${text}` : text
  return /[",\n\r]/.test(safe) ? `"${safe.replace(/"/g, '""')}"` : safe
}

/** The entries as CSV: time (ISO, UTC), who, action, target, details. */
export function auditCsv(entries: AuditEntry[], labels: Record<string, string>, actionLabel: (a: string) => string, providers: readonly ProviderInfo[] = []): string {
  const head = [
    i18nT('kiroCrewServer.audit.csv_time'),
    i18nT('kiroCrewServer.audit.csv_who'),
    i18nT('kiroCrewServer.audit.csv_action'),
    i18nT('kiroCrewServer.audit.csv_target'),
    i18nT('kiroCrewServer.audit.csv_details'),
  ]
  const rows = entries.map(e => [
    new Date(e.at * 1000).toISOString(),
    e.actor_label || e.actor || i18nT('kiroCrewServer.audit.system'),
    actionLabel(e.action),
    e.target ? labels[e.target] ?? e.target : '',
    detailPhrases(e, labels, providers).join('; '),
  ])
  return [head, ...rows].map(r => r.map(csvCell).join(',')).join('\r\n') + '\r\n'
}
