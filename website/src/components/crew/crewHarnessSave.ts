import type { QueryClient } from '@tanstack/react-query'

import { api } from '../../api/client'

/** Model ids compare as the server's pin check does (`model_is_unusable`): trimmed
 *  and lower-cased, so a stored case variant of a served id is kept. */
export const modelKey = (m: string) => m.trim().toLowerCase()

/** The description `/api/models` gives a configured default it adds itself (`cli_models.py` reads it too). */
const ADDED_DEFAULT = 'Configured default'

/**
 * The models a harness's own list names, as `modelKey`s. `null` for a cold catalog (no
 * session has advertised yet): it holds `auto` and the default model the server adds
 * itself, so it is not proof a pin is gone.
 */
export function servedModels(rows: { model_name: string; description?: string }[]): Set<string> | null {
  if (!rows.some((m) => m.model_name && m.model_name !== 'auto' && m.description !== ADDED_DEFAULT)) return null
  return new Set(rows.map((m) => m.model_name).filter(Boolean).map(modelKey))
}

/**
 * The models *harness* serves, read raw from that harness's own list. A list
 * that cannot be read throws, so a save stops and no pin is cleared on a guess.
 * Inherited (`''`) serves nothing here: the server judges an unpinned Bot's models
 * on a route the page cannot see, so its pins go back to Inherited, which the server
 * always accepts.
 */
async function harnessServes(qc: QueryClient, harness: string): Promise<Set<string> | null> {
  if (!harness) return new Set()
  return servedModels(await qc.fetchQuery({
    queryKey: ['available-models', 'harness', harness],
    queryFn: () => api.harnessModels(harness),
  }))
}

/**
 * The model pins a Bot loses when it moves to *harness*, as the fields its save
 * clears: a pin that harness serves too is kept, because the server refuses a model
 * the new harness does not serve. *model* and *workerModel* are the Bot's own pins
 * (`''` for none; `auto` as a worker model runs anywhere).
 */
export async function modelPinsToClear(
  qc: QueryClient,
  harness: string,
  { model, workerModel }: { model: string; workerModel: string },
): Promise<{ model?: ''; worker_model?: '' }> {
  const pinnedWorker = workerModel === 'auto' ? '' : workerModel
  if (!model && !pinnedWorker) return {}
  const served = await harnessServes(qc, harness)
  if (served === null) return {}
  return {
    ...(model && !served.has(modelKey(model)) ? { model: '' as const } : {}),
    ...(pinnedWorker && !served.has(modelKey(pinnedWorker)) ? { worker_model: '' as const } : {}),
  }
}
