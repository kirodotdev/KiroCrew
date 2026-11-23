/**
 * The composer's `/workflow-*` intercept follows the Kiro Workflows switch: off,
 * a typed command goes to the model as it does without the feature; on, the
 * composer handles it itself.
 */
import { afterEach, describe, expect, it, vi } from 'vitest'
import { QueryClient } from '@tanstack/react-query'

import { api } from '../api/client'
import { queryClient } from '../api/queryClient'
import { KAS_ENGINE_KEY, kasWorkflowsOnNow } from '../components/workflows/kas/useKasWorkflows'
import { interceptSlashCommand, isInterceptedSlashCommand } from '../pages/chat/ChatInput'
import { createTestStore } from './helpers'

afterEach(() => {
  queryClient.removeQueries({ queryKey: KAS_ENGINE_KEY })
  vi.restoreAllMocks()
})

describe('kasWorkflowsOnNow', () => {
  it('reads on only when the engine probe answered kas', () => {
    // Given: a client with no probe, one that answered crew and one that answered kas
    const unanswered = new QueryClient()
    const crew = new QueryClient()
    crew.setQueryData(KAS_ENGINE_KEY, { engine: 'crew' })
    const kas = new QueryClient()
    kas.setQueryData(KAS_ENGINE_KEY, { engine: 'kas' })
    // When / Then: only the kas answer reads as on
    expect(kasWorkflowsOnNow(unanswered)).toBe(false)
    expect(kasWorkflowsOnNow(crew)).toBe(false)
    expect(kasWorkflowsOnNow(kas)).toBe(true)
  })
})

describe('the /workflow-* intercept', () => {
  it('leaves /workflow-status to the model while Kiro Workflows is off', async () => {
    // Given: the engine probe answered crew (the switch is off)
    queryClient.setQueryData(KAS_ENGINE_KEY, { engine: 'crew' })
    const state = vi.spyOn(api, 'kasState').mockResolvedValue({ runs: [], approvals: [], revision: 0 })
    const store = createTestStore()
    // When: the person sends /workflow-status
    const intercepted = isInterceptedSlashCommand('/workflow-status')
    const result = await interceptSlashCommand('/workflow-status', 'chat-1', store.dispatch)
    // Then: nothing intercepts it and no Kiro Workflows route is called
    expect(intercepted).toBe(false)
    expect(result).toEqual({ intercepted: false })
    expect(state).not.toHaveBeenCalled()
  })

  it('handles /workflow-status itself while Kiro Workflows is on', async () => {
    // Given: the engine probe answered kas (the switch is on)
    queryClient.setQueryData(KAS_ENGINE_KEY, { engine: 'kas' })
    const store = createTestStore()
    // When: the person sends /workflow-status
    const intercepted = isInterceptedSlashCommand('/workflow-status')
    const result = await interceptSlashCommand('/workflow-status', 'chat-1', store.dispatch)
    // Then: the composer takes it and opens the side panel's Workflows tab
    expect(intercepted).toBe(true)
    expect(result).toEqual({ intercepted: true })
    expect(store.getState().chat.activityTab).toBe('workflows')
  })
})
