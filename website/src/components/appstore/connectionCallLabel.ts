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

export { connectionSlugOf, connectionCallSelectable, connectionCallGrantsShown, type ConnectionCallsGrant } from './connectionCallGrant'
