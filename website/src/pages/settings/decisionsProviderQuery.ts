import type { QueryClient } from '@tanstack/react-query'

import { fmtList } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { channelBrandLabel } from '../../utils/channelOrigin'
import type { DecisionsLocalRuntimeData, DecisionsProviderData, DecisionsRuntimeStatus } from '../../api/client/decisions'
import type { DecisionsView } from './decisionsPreview'

/**
 * Query key for `GET /api/decisions/provider`, shared by the Decisions card and its
 * lazily loaded model picker. It lives outside the picker module so the card can
 * read the provider without pulling the picker into its own chunk.
 */
export const DECISIONS_PROVIDER_QUERY_KEY = ['decisionsProvider'] as const

/**
 * Re-read everything the Decisions card writes its lines from. No read holds a whole line:
 * the consent answer carries each row's status and lane, which follow the share and the
 * judge in config.json, and the provider answer says who is still sent to, which follows
 * the share and the consent. None of the three goes stale on its own, so every write that
 * changes one of these refreshes all of them. Returned, so a mutation stays pending until
 * the card shows the new state.
 */
export const refreshDecisionsReads = (qc: QueryClient) =>
  Promise.all(
    [['kirocrewConfig'], ['decisionsConsent'], DECISIONS_PROVIDER_QUERY_KEY].map(queryKey =>
      qc.invalidateQueries({ queryKey }),
    ),
  )

/** The catalog phrase for each `still_sending` surface that is not a messaging channel. */
const SURFACE_NAME_KEY: Record<string, string> = {
  cli: 'pages.developer.featurePreviewsTab.decisions_still_sent_cli',
  cron: 'pages.developer.featurePreviewsTab.decisions_still_sent_cron',
  subagent: 'pages.developer.featurePreviewsTab.decisions_still_sent_subagent',
  taskrunner: 'pages.developer.featurePreviewsTab.decisions_still_sent_taskrunner',
  background: 'pages.developer.featurePreviewsTab.decisions_still_sent_background',
  heartbeat: 'pages.developer.featurePreviewsTab.decisions_still_sent_heartbeat',
}

const surfaceName = (id: string): string =>
  Object.prototype.hasOwnProperty.call(SURFACE_NAME_KEY, id) ? i18nT(SURFACE_NAME_KEY[id]) : channelBrandLabel(id) || id

/**
 * The sentence naming where messages are still sent from to a model the dashboard
 * refuses, under the recorded consent (`still_sending`), or `null` when nowhere is.
 */
export function stillSendingSentence(data: {
  still_sending?: { surfaces: string[]; unbound: boolean } | null
}): string | null {
  const reading = data.still_sending
  if (!reading) return null
  const items = reading.surfaces.map(surfaceName)
  if (reading.unbound) items.push(i18nT('pages.developer.featurePreviewsTab.decisions_still_sent_unbound'))
  if (items.length === 0) return null
  return i18nT('pages.developer.featurePreviewsTab.decisions_still_sent', { surfaces: fmtList(items) })
}

/** Preset id for "no decision model"; the gateway's `local_models.PRESET_NONE`. */
export const PRESET_NONE = 'none'

/**
 * Whether the hosted default, or a SageMaker address, is still configured while the
 * ceiling refuses its host, or an edition's entry is still configured while it is not
 * available or the policy refuses it. The gateway reports `active: "none"` for it
 * without rewriting the config, so the provider's own `configured_endpoint` is what
 * tells it from a deliberate "No model".
 */
export function isRefusedHostedDefault(data: {
  active: string
  hosted_permitted?: boolean
  configured_refused?: boolean
  configured_endpoint?: string
  saved_entry?: string
}): boolean {
  if (data.active !== PRESET_NONE || typeof data.configured_endpoint !== 'string') return false
  const endpoint = data.configured_endpoint.trim()
  if (endpoint === PRESET_NONE) return false
  if (savedEntryNotAnswering(data) !== null) return true
  return data.hosted_permitted === false || (data.configured_refused === true && endpoint.startsWith('sagemaker://'))
}

/**
 * The id of the edition entry the config names while nothing is sent to it (the
 * gateway reports `active: "none"`), or `null`. Which of the two reasons holds is
 * `providerPermitted` for that id: refused by policy, else not available now.
 */
export function savedEntryNotAnswering(data: { active: string; saved_entry?: string }): string | null {
  return data.active === PRESET_NONE && typeof data.saved_entry === 'string' && data.saved_entry !== ''
    ? data.saved_entry
    : null
}

/**
 * The label of the listed edition entry *endpoint* names (`edition://<id>`), or `null`:
 * the address is another kind, the read has not answered, or no entry with that id is
 * listed. The id is not a host, so the "Sent to" line names the entry as the list does.
 */
export function sentToEntryLabel(
  data: { entries?: { id: string; label: string }[] } | undefined,
  endpoint: string | undefined,
): string | null {
  const address = (endpoint ?? '').trim()
  return data?.entries?.find(e => `edition://${e.id}` === address)?.label ?? null
}

/**
 * The decision model *endpoint* belongs to, by the name the picker shows it with, or by the
 * address itself while the read has not answered or the address was written by hand; and
 * whether it is a local model the gateway runs. `null` with no model.
 */
export function chosenModel(
  data: DecisionsProviderData | undefined,
  endpoint: string,
): { name: string; local: boolean } | null {
  const address = endpoint.trim()
  if (address === '' || address === PRESET_NONE) return null
  const entry = sentToEntryLabel(data, address)
  if (entry !== null) return { name: entry, local: false }
  const preset = data?.presets.find(p => p.id === data.active)
  if (preset) return { name: preset.name, local: true }
  if (data?.active === PRESET_HOSTED) return { name: i18nT('pages.developer.featurePreviewsTab.decisions_provider_jev'), local: false }
  if (data?.active === 'sagemaker') return { name: i18nT('pages.developer.featurePreviewsTab.decisions_provider_sagemaker'), local: false }
  return { name: address, local: false }
}

/** Whether the refused option is the configured SageMaker endpoint, not the hosted default. */
export function isRefusedSageMaker(data: { configured_refused?: boolean; configured_endpoint?: string }): boolean {
  return data.configured_refused === true && (data.configured_endpoint ?? '').trim().startsWith('sagemaker://')
}

/**
 * Whether the model the config names is one the administrator's policy does not
 * allow. "No model" is never refused, nor is an endpoint the owner wrote by hand
 * (`active: "custom"`, which the list does not govern); a refused hosted default or
 * SageMaker address already reads as "No model" (`isRefusedHostedDefault`), so this is
 * the case of a configured local preset the policy refuses.
 */
export function configuredModelRefused(data: Parameters<typeof providerPermitted>[0] & { active: string }): boolean {
  return data.active !== PRESET_NONE && !providerPermitted(data, data.active)
}

/**
 * Whether the policy refuses every model the picker LISTS: the hosted provider, every
 * local preset, and SageMaker when the gateway offers it. "No model" is then the only
 * choice in the list. It says nothing about an endpoint the owner wrote by hand, which
 * the list does not govern and which may still be sent to.
 */
export function allModelsRefused(
  data: Parameters<typeof providerPermitted>[0] & {
    presets: { id: string }[]
    sagemaker_available?: boolean
    entries?: { id: string }[]
  },
): boolean {
  return (
    !providerPermitted(data, PRESET_HOSTED) &&
    data.presets.every(p => !providerPermitted(data, p.id)) &&
    (typeof data.sagemaker_available !== 'boolean' || !providerPermitted(data, 'sagemaker')) &&
    (data.entries ?? []).every(e => !providerPermitted(data, e.id))
  )
}

/** Preset id for the hosted provider; the gateway's `capability.PROVIDER_HOSTED`. */
export const PRESET_HOSTED = 'jev'
/** The provider read's `active` for an endpoint the owner wrote by hand. Not an
 *  allow-list id: the list does not govern it, so it is always allowed here. */
export const ACTIVE_CUSTOM = 'custom'

/**
 * Whether the administrator's policy allows decision model `id`.
 *
 * The gateway's per-model answer (`provider_permitted`) when it sends one. An older
 * gateway sends the three side answers instead, which are read as before: hosted
 * by `hosted_permitted`, SageMaker by `sagemaker_permitted`, a local preset by
 * `local_permitted`. An absent answer allows, which is what that gateway did.
 * "No model" is always allowed: it sends and runs nothing.
 */
export function providerPermitted(
  data: {
    provider_permitted?: Record<string, boolean>
    hosted_permitted?: boolean
    local_permitted?: boolean
    sagemaker_permitted?: boolean
  },
  id: string,
): boolean {
  if (id === PRESET_NONE || id === ACTIVE_CUSTOM) return true
  const answer = data.provider_permitted?.[id]
  if (typeof answer === 'boolean') return answer
  if (id === PRESET_HOSTED) return data.hosted_permitted !== false
  if (id === 'sagemaker') return (data.sagemaker_permitted ?? data.hosted_permitted) !== false
  return data.local_permitted !== false
}

/** The gateway's status of the local model it runs, polled while one is being prepared. */
export const DECISIONS_RUNTIME_QUERY_KEY = [...DECISIONS_PROVIDER_QUERY_KEY, 'runtime'] as const

/** States in which the runtime is still working toward `running`. */
export const RUNTIME_BUSY: ReadonlySet<string> = new Set(['downloading', 'installing', 'starting'])

/** The newer of the two runtime answers: the poll while the provider read still shows a
 *  model being prepared, else the provider read's own. */
export function currentRuntime(
  provider: Pick<DecisionsProviderData, 'runtime'>,
  polled: DecisionsLocalRuntimeData | undefined,
): DecisionsRuntimeStatus | undefined {
  const busy = RUNTIME_BUSY.has(provider.runtime?.state ?? '')
  return busy && polled?.runtime && typeof polled.runtime === 'object' ? polled.runtime : provider.runtime
}

/**
 * Why the decision model gets nothing from this dashboard, or `clear` when nothing holds
 * it. The first reason that holds, in the order in which an owner can act on them:
 *
 * - `unknown`: the answers do not say yet. No line may claim a reason, or a send.
 * - `refused`: the policy does not allow the model the settings name.
 * - `unavailable`: the policy allows it, but its own check, or this machine, does not.
 * - `no_model`: none is chosen.
 * - `moved`: consent stands for another address.
 * - `unsampled`: the share of sessions is 0%.
 * - `failed`, `preparing`, `not_answering`: a local model the gate cannot ask now (`notServing`).
 */
export type DecisionsHold =
  | 'unknown' | 'refused' | 'unavailable' | 'no_model' | 'moved' | 'unsampled' | NotServing | 'clear'

/** Why the gate cannot ask the chosen local model now. */
export type NotServing = 'failed' | 'preparing' | 'not_answering'

/**
 * Whether the gate cannot ask the chosen local model now, and why; `null` when it can. The
 * verdict is the gate's own (`serving`, from `gate.preset_answers`), so the card cannot
 * call a model ready that is sent nothing. The runtime's report only says what is known
 * beyond that: it is being prepared, or it failed. Anything else, such as a model that
 * runs on another port than the configured one, is `not_answering`: waiting ends none of it.
 */
export function notServing(
  serving: boolean | null,
  provider: Pick<DecisionsProviderData, 'active' | 'presets'> | undefined,
  runtime: DecisionsRuntimeStatus | undefined,
): NotServing | null {
  // An older gateway gives no verdict: nothing is known against the model.
  if (serving !== false) return null
  if (!runtime || runtime.preset !== provider?.active) return 'not_answering'
  if (runtime.state === 'error') return 'failed'
  return RUNTIME_BUSY.has(runtime.state) ? 'preparing' : 'not_answering'
}

/** See `DecisionsHold`. *provider* is the answer about `view.configuredEndpoint`, if any. */
export function decisionsHold(
  view: Pick<DecisionsView, 'supported' | 'configuredEndpoint' | 'endpointMoved' | 'withdrawn' | 'bucket' | 'serving'>,
  provider: DecisionsProviderData | undefined,
  runtime: DecisionsRuntimeStatus | undefined,
): DecisionsHold {
  if (!view.supported) return 'unknown'
  if (provider !== undefined) {
    const saved = savedEntryNotAnswering(provider)
    if (saved !== null) return providerPermitted(provider, saved) ? 'unavailable' : 'refused'
    if (isRefusedHostedDefault(provider) || configuredModelRefused(provider)) return 'refused'
    if (provider.host_glibc && provider.presets.some(p => p.id === provider.active)) return 'unavailable'
    if (provider.active === PRESET_NONE) return 'no_model'
  }
  if (view.configuredEndpoint === PRESET_NONE) return 'no_model'
  if (view.withdrawn) return provider === undefined ? 'unknown' : 'refused'
  if (view.endpointMoved) return 'moved'
  if (view.bucket === 0) return 'unsampled'
  return notServing(view.serving, provider, runtime) ?? 'clear'
}
