import { useQuery } from '@tanstack/react-query'
import { configuredAcpBackend, type AcpBackendConfig } from '../../api/acpBackend'
import { api } from '../../api/client'
import { useConfigSchemaQuery } from '../settingRef/useConfigSchema'
import { harnessList } from './harnessList'

/**
 * The names of the harnesses in *ids* (stored spelling) that Settings > Agent
 * Harness gives a row of its own (`harnessList`'s `rows`) with a Use button the
 * reader can press, in that page's order. A row the page shows with its button
 * disabled (`cannotUse`) or with no button (`buildExcluded`) is not named. The
 * saved choice's row has no Use button either and is still named: the server
 * leaves the harness that cannot apply the limits out of *ids*, and a bot can be
 * set to the install's own harness.
 * Reads the page's own queries (`['acpBackends']`, `['kirocrewConfig']`, the
 * config schema), so a card that names harnesses names only ones the reader can
 * find there. Asks nothing while *ids* is empty.
 *
 * Empty until those reads answer. The page lists no rows while the config loads
 * or fails, so neither does this; until the probe and the schema settle, the
 * rows would be `harnessList`'s floor, which can name a row the page then hides.
 * A probe or schema that fails (403 for a non-owner, 404) falls open, as on the
 * page.
 */
export function useListedHarnessNames(ids: readonly string[]): string[] {
  const enabled = ids.length > 0
  const { schema, error: schemaError } = useConfigSchemaQuery()
  const cfgQ = useQuery<AcpBackendConfig>({ queryKey: ['kirocrewConfig'], queryFn: () => api.kirocrewConfig(), enabled })
  // `retry: false` as on the page: a 403 (not the owner) or 404 is a final answer.
  const probeQ = useQuery({ queryKey: ['acpBackends'], queryFn: () => api.acpBackends(), retry: false, enabled })
  if (!enabled || !cfgQ.isSuccess || probeQ.isPending || (schema === undefined && !schemaError)) return []
  const { rows, nameOf, cannotUse, buildExcluded } = harnessList({
    backends: probeQ.data?.backends,
    selectable: schema?.get('agent.acp_backend')?.enum,
    current: configuredAcpBackend(cfgQ.data),
  })
  return rows.filter(id => ids.includes(id) && !cannotUse(id) && !buildExcluded(id)).map(nameOf)
}
