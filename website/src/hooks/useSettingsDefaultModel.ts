import { useQuery } from '@tanstack/react-query'
import { api } from '../api/client'
import type { AgentResolvedModel } from '../api/client/agents'
import type { ChatSlot } from '../types'
import { modelWithoutEffort } from './useInteractiveModels'

/**
 * What the composer chip needs to tell the Settings default from a pin, for
 * both chat hosts. `settingsDefault` is Settings → Chat → Default Model from
 * the shared `['kirocrewConfig']` entry, which every Settings write updates:
 * `''` when none is set (unset or `auto`), effort-stripped when the host shows
 * models without their effort. It is `null` while a read it depends on is
 * unknown -- loading or failed -- so no caller claims a default it cannot see.
 *
 * `agentName` is the agent a slot with no model of its own resolves through
 * (`''` for a slot that holds a model). `agentModel` is the model that agent
 * sets itself (its crew pin, template setting or template file), effort-stripped
 * like the default, absent when it sets none. `agentPinned` says that agent pins
 * its own model: a pin equal to the Settings default does not move when the
 * default does, so it is no default. `failed` is set when a read errored with
 * no answer on hand, for the host's notice.
 *
 * `agentKind` is the namespace the slot was stamped in (its `agent_kind`), so a
 * template chat named like a Bot reads the template's model, as its turn runs.
 */
export function useSettingsDefaultModel(
  agentName: string,
  stripEffort: boolean,
  agentKind: ChatSlot['agent_kind'] = '',
): { settingsDefault: string | null; agentPinned: boolean; agentModel?: string; failed: boolean } {
  const configQ = useQuery({
    queryKey: ['kirocrewConfig'],
    queryFn: () => api.kirocrewConfig(),
  })
  const kind = (agentName && agentKind) || ''
  const resolvedQ = useQuery<Pick<AgentResolvedModel, 'model' | 'pinned' | 'agent_model'>>({
    queryKey: ['agent-resolved-model', agentName, kind],
    queryFn: () => api.agentResolvedModel(agentName, undefined, kind),
    enabled: !!agentName,
  })
  const failed = (
    (configQ.isError && !configQ.data) || (!!agentName && resolvedQ.isError && !resolvedQ.data)
  )
  const ownModel = (agentName && resolvedQ.data?.agent_model && resolvedQ.data.model) || ''
  const agentModel = ownModel ? (stripEffort ? modelWithoutEffort(ownModel) : ownModel) : undefined
  const agentPinned = !!agentName && (!!resolvedQ.data?.pinned || !!agentModel)
  if (!configQ.data || (agentName && !resolvedQ.data)) {
    return { settingsDefault: null, agentPinned, agentModel, failed }
  }
  const model = (configQ.data as { agent?: { model?: unknown } }).agent?.model
  const settingsDefault = typeof model === 'string' && model !== 'auto'
    ? (stripEffort ? modelWithoutEffort(model) : model)
    : ''
  return { settingsDefault, agentPinned, agentModel, failed }
}

export function useAgentSetsModel(agentName: string, agentKind: ChatSlot['agent_kind'] = ''): boolean | undefined {
  const kind = (agentName && agentKind) || ''
  const resolvedQ = useQuery<Pick<AgentResolvedModel, 'model' | 'pinned' | 'agent_model'>>({
    queryKey: ['agent-resolved-model', agentName, kind],
    queryFn: () => api.agentResolvedModel(agentName, undefined, kind),
    enabled: !!agentName,
  })
  return resolvedQ.data ? !!resolvedQ.data.agent_model : undefined
}
