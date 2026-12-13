import { useQuery } from '@tanstack/react-query'
import type { useProvider } from '../providers'
import type { ChatSlot } from '../types'

/**
 * The model a chat with no model of its own inherits, for both chat hosts'
 * model chips: `''` while unknown, and for a chat that holds a model.
 *
 * The chat resolves through its agent, else the configured default agent. A
 * chat an app owns also asks for that app's own model setting, which its
 * session starts on, and the name is resolved in the namespace the chat was
 * stamped in (`agent_kind`), as its turn does, so a template chat named like a
 * Bot gets the template's model. One query key for both hosts, so a split pane
 * and the composer of the same chat share one read.
 */
export function useSlotInheritedModel(
  slot: Pick<ChatSlot, 'model' | 'agent' | 'app' | 'agent_kind'> | undefined,
  defaultAgent: string | undefined,
  provider: ReturnType<typeof useProvider>,
): string {
  const agentName = (slot && !slot.model) ? (slot.agent || defaultAgent || 'default') : ''
  const app = (agentName && slot?.app) || ''
  const kind = (agentName && slot?.agent_kind) || ''
  const { data } = useQuery({
    queryKey: ['resolved-model', agentName, provider.id, app, kind],
    queryFn: () => provider.resolveModel(agentName, app || undefined, kind || undefined),
    enabled: !!agentName,
  })
  return data || ''
}
