import { CONNECTION_PROVIDERS } from '../../pages/connections/registry'

/**
 * A `permissions.connectionCalls` entry (`<slug>/<tool>`) as the owner reads it: the
 * Connection's display name from the registry, then the tool. The slug stands in only
 * when the registry has no name for it.
 */
export function connectionCallLabel(entry: string): string {
  const cut = entry.indexOf('/')
  if (cut < 0) return entry
  return `${connectionName(entry.slice(0, cut))} · ${entry.slice(cut + 1)}`
}

/** A Connection's display name from the registry; the slug when the registry has none. */
export function connectionName(slug: string): string {
  return CONNECTION_PROVIDERS.find(provider => provider.slug === slug)?.name || slug
}

/** The Connection slug of a `<slug>/<tool>` entry. */
export function connectionSlugOf(entry: string): string {
  const cut = entry.indexOf('/')
  return cut < 0 ? entry : entry.slice(0, cut)
}

export type ConnectionCallsGrant = {
  approved: string[]
  staged: string[]
  /** The id of the sign-in Crew holds per Connection; `null` when none is held. */
  grants?: Record<string, string | null>
  /** Connections whose sign-in could not be read this time. */
  unreadable?: string[]
}

/** Whether a held-back entry can be approved now: its Connection's sign-in is held and was read. */
export function connectionCallSelectable(grant: ConnectionCallsGrant | undefined, entry: string): boolean {
  const slug = connectionSlugOf(entry)
  return typeof grant?.grants?.[slug] === 'string' && !(grant.unreadable || []).includes(slug)
}

/** The `{slug: grant id}` the page sends back with an approval of *entries*. */
export function connectionCallGrantsShown(grant: ConnectionCallsGrant | undefined, entries: string[]): Record<string, string> {
  const shown: Record<string, string> = {}
  for (const entry of entries) {
    const id = grant?.grants?.[connectionSlugOf(entry)]
    if (typeof id === 'string') shown[connectionSlugOf(entry)] = id
  }
  return shown
}
