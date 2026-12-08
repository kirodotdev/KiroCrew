import { CONNECTION_PROVIDERS } from '../../pages/connections/registry'

/**
 * A `permissions.connectionCalls` entry (`<slug>/<tool>`) as the owner reads it: the
 * Connection's display name from the registry, then the tool. The slug stands in only
 * when the registry has no name for it.
 */
export function connectionCallLabel(entry: string): string {
  const cut = entry.indexOf('/')
  if (cut < 0) return entry
  const slug = entry.slice(0, cut)
  const tool = entry.slice(cut + 1)
  const name = CONNECTION_PROVIDERS.find(provider => provider.slug === slug)?.name || slug
  return `${name} · ${tool}`
}
