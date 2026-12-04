/**
 * The composer's model chip (pages/chat/page/composerChips.ts) on a chat started
 * on a template whose name a Bot also uses.
 *
 * The session runs the template's model (`served_model`). The resolved-model
 * stand-ins answer as GET /api/agents/resolved-model does for that config: the
 * Bot's model for the bare name, and the template's model only when the request
 * says the name is a template.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { renderHook, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

const BOT_MODEL = 'bot-model'
const TEMPLATE_MODEL = 'template-model'

const namesTemplate = (rest: unknown[]) => JSON.stringify(rest).includes('template')

const apiMock = vi.hoisted(() => ({
  projectGit: vi.fn(),
  kirocrewConfig: vi.fn(),
  agentResolvedModel: vi.fn(),
}))
vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, api: { ...actual.api, ...apiMock } }
})

import { useComposerChips } from '../pages/chat/page/composerChips'
import type { ChatSlot } from '../types'

type Opts = Parameters<typeof useComposerChips>[0]

function harness(slot: Partial<ChatSlot>) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  const provider = {
    id: 'test-provider',
    capabilities: { reasoningEffort: false },
    resolveModel: vi.fn((_agent: string, ...rest: unknown[]) =>
      Promise.resolve(namesTemplate(rest) ? TEMPLATE_MODEL : BOT_MODEL)),
  }
  const opts: Opts = {
    currentSlot: { key: 'slot-t', agent: 'worker', model: '', ...slot } as ChatSlot,
    defaultAgent: 'default',
    pendingAgent: '',
    installedAgents: [
      { name: 'worker', kiro_agent: 'worker', workspace: 'default', memory_store: 'default', selection_kind: 'member', model: BOT_MODEL },
    ] as never,
    provider: provider as never,
    availableModels: [{ name: BOT_MODEL }, { name: TEMPLATE_MODEL }] as never,
    codexPairModels: false,
    selectionCapabilities: undefined,
    selectionCapabilitiesQ: { isError: false },
    dispatch: vi.fn() as never,
    queryClient,
    showActionError: vi.fn(),
  }
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  )
  const hook = renderHook((p: Opts) => useComposerChips(p), { initialProps: opts, wrapper })
  return { hook, provider }
}

beforeEach(() => {
  apiMock.projectGit.mockReset()
  apiMock.kirocrewConfig.mockReset().mockResolvedValue({ agent: { model: BOT_MODEL } })
  apiMock.agentResolvedModel.mockReset().mockImplementation((_agent: string, ...rest: unknown[]) =>
    Promise.resolve(namesTemplate(rest)
      ? { model: TEMPLATE_MODEL, agent_model: true, pinned: false }
      : { model: BOT_MODEL, agent_model: true, pinned: true }))
})

describe('the model chip on a template chat named like a Bot', () => {
  it('names the model the template chat runs on', async () => {
    const { hook, provider } = harness({ agent_kind: 'template', served_model: TEMPLATE_MODEL })
    await waitFor(() => expect(provider.resolveModel).toHaveBeenCalled())
    await waitFor(() => expect(hook.result.current.shownModel).not.toBe('auto'))
    expect(hook.result.current.shownModel).toBe(TEMPLATE_MODEL)
    // The `· agent` marker reads the template's own model, not the Bot's.
    await waitFor(() => expect(hook.result.current.chipDefault.agentModel).toBe(TEMPLATE_MODEL))
    expect(hook.result.current.modelMarker).toBe('agent')
  })

  it("names the Bot's model on a slot with no stamp, as its turn resolves Bot-first", async () => {
    const { hook, provider } = harness({ agent_kind: '', served_model: BOT_MODEL })
    await waitFor(() => expect(provider.resolveModel).toHaveBeenCalled())
    await waitFor(() => expect(hook.result.current.shownModel).toBe(BOT_MODEL))
    await waitFor(() => expect(hook.result.current.chipDefault.agentModel).toBe(BOT_MODEL))
  })

  it("names the Bot's model on a chat started on the Bot", async () => {
    const { hook, provider } = harness({ agent_kind: 'member', served_model: BOT_MODEL })
    await waitFor(() => expect(provider.resolveModel).toHaveBeenCalled())
    await waitFor(() => expect(hook.result.current.shownModel).toBe(BOT_MODEL))
  })
})
