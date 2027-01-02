/**
 * The composer chips' model pin write (pages/chat/page/composerChips.ts): the
 * model picker's "set as this agent's default" row, driven as a hook.
 *
 * The dropdown closes the moment the row is clicked, so the outcome has to be
 * visible elsewhere:
 *  - success refreshes the dashboard and invalidates every resolved-model query,
 *    so a slot showing an inherited model picks the new pin up without a reload;
 *  - failure is said on the page (the action-error notice, titled) AND as a
 *    critical agent notification, both naming the agent and the server's message.
 */
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { renderHook, act, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

const apiMock = vi.hoisted(() => ({ updateKirocrewAgent: vi.fn(), projectGit: vi.fn(), kirocrewConfig: vi.fn() }))
vi.mock('../api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../api/client')>()
  return { ...actual, api: { ...actual.api, ...apiMock } }
})

import { useComposerChips } from '../pages/chat/page/composerChips'
import { triggerRefresh } from '../store/dashboardSlice'
import type { ChatSlot } from '../types'

type Opts = Parameters<typeof useComposerChips>[0]

function harness(over: Partial<Opts> = {}) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  const invalidate = vi.spyOn(queryClient, 'invalidateQueries')
  const provider = {
    id: 'test-provider',
    capabilities: { reasoningEffort: false },
    resolveModel: vi.fn().mockResolvedValue('m-1'),
  }
  const opts: Opts = {
    currentSlot: { key: 'slot-a', agent: 'builder', model: 'm-2' } as ChatSlot,
    defaultAgent: 'default',
    pendingAgent: '',
    installedAgents: [{ name: 'builder', kiro_agent: 'kirocrew', workspace: 'default', memory_store: 'default', selection_kind: 'member' }],
    provider: provider as never,
    availableModels: [],
    codexPairModels: false,
    selectionCapabilities: undefined,
    selectionCapabilitiesQ: { isError: false },
    dispatch: vi.fn() as never,
    queryClient,
    showActionError: vi.fn(),
    ...over,
  }
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  )
  const hook = renderHook((p: Opts) => useComposerChips(p), { initialProps: opts, wrapper })
  return { opts, hook, invalidate }
}

beforeEach(() => {
  apiMock.updateKirocrewAgent.mockReset()
  apiMock.projectGit.mockReset()
  apiMock.kirocrewConfig.mockReset()
})

describe('pinning the shown model to the agent', () => {
  it('writes agents.<name>.model, then refreshes and invalidates resolved models', async () => {
    apiMock.updateKirocrewAgent.mockResolvedValue({})
    const { opts, hook, invalidate } = harness()
    expect(hook.result.current._modelPinAgent).toBe('builder')
    act(() => { hook.result.current.pinModelToAgentMut.mutate({ agent: 'builder', model: 'm-2' }) })
    await waitFor(() => expect(invalidate).toHaveBeenCalledWith({ queryKey: ['resolved-model'] }))
    expect(apiMock.updateKirocrewAgent).toHaveBeenCalledWith('builder', { model: 'm-2' })
    expect(opts.dispatch).toHaveBeenCalledWith(triggerRefresh())
    expect(opts.showActionError).not.toHaveBeenCalled()
  })

  it('says a failed write on the page and as a critical notification', async () => {
    apiMock.updateKirocrewAgent.mockRejectedValue(new Error('config.json is read-only'))
    const { opts, hook } = harness()
    act(() => { hook.result.current.pinModelToAgentMut.mutate({ agent: 'builder', model: 'm-2' }) })
    await waitFor(() => expect(opts.showActionError).toHaveBeenCalledTimes(1))
    const [body, title] = (opts.showActionError as ReturnType<typeof vi.fn>).mock.calls[0]
    expect(body).toBe('builder: config.json is read-only')
    expect(title).toMatch(/./)
    const note = (opts.dispatch as ReturnType<typeof vi.fn>).mock.calls.map(c => c[0]).find(a => a.type?.endsWith('addNotification'))
    expect(note.payload).toMatchObject({ kind: 'agent', priority: 'critical', title, body })
    expect(typeof note.payload.ts).toBe('string')
  })
})

describe('which agent the pin row may target (#25099)', () => {
  const templateRow = { name: 'kirocrew', kiro_agent: 'kirocrew', workspace: 'default', memory_store: 'default', selection_kind: 'template' as const }

  it('offers no target on a template-bound session, so the row is withheld', () => {
    const { hook } = harness({
      currentSlot: { key: 'slot-t', agent: 'kirocrew', agent_kind: 'template', model: 'm-2' } as ChatSlot,
      installedAgents: [templateRow],
    })
    expect(hook.result.current._modelPinAgent).toBe('')
    expect(hook.result.current._modelPinPinned).toBe(false)
  })

  it('offers no target when the slot kind is unset but the name is only a template', () => {
    const { hook } = harness({
      currentSlot: { key: 'slot-t', agent: 'kirocrew', model: 'm-2' } as ChatSlot,
      installedAgents: [templateRow],
    })
    expect(hook.result.current._modelPinAgent).toBe('')
  })

  it('offers no target for a template-bound slot even when a crew agent shares its name', () => {
    const { hook } = harness({
      currentSlot: { key: 'slot-t', agent: 'kirocrew', agent_kind: 'template', model: 'm-2' } as ChatSlot,
      installedAgents: [{ ...templateRow, selection_kind: 'member' }],
    })
    expect(hook.result.current._modelPinAgent).toBe('')
  })

  it('keeps the crew agent as the target on a member session', () => {
    const { hook } = harness({
      currentSlot: { key: 'slot-m', agent: 'builder', agent_kind: 'member', model: 'm-2' } as ChatSlot,
    })
    expect(hook.result.current._modelPinAgent).toBe('builder')
  })
})

describe('effort control gate on the capability read', () => {
  it('keeps effort available while the read 404s for a not-yet-registered slot (#14817)', () => {
    const { opts, hook } = harness()
    const base: Opts = {
      ...opts,
      provider: { ...(opts.provider as object), capabilities: { reasoningEffort: true } } as never,
      selectionCapabilities: { known: true, effort_supported: true, effort_levels: ['low', 'high'] } as never,
    }
    const notFound = Object.assign(new Error('not found'), { status: 404 })
    hook.rerender({ ...base, selectionCapabilitiesQ: { isError: true, error: notFound } })
    expect(hook.result.current.effortSupported).toBe(true)
    const peerDown = Object.assign(new Error('peer unavailable'), { status: 503 })
    hook.rerender({ ...base, selectionCapabilitiesQ: { isError: true, error: peerDown } })
    expect(hook.result.current.effortSupported).toBe(false)
  })
})

describe('a picked level the serving model does not offer (#42115)', () => {
  it('names the level that runs, and keeps the pick on the slot', () => {
    const { opts, hook } = harness({
      currentSlot: { key: 'slot-a', agent: 'builder', model: 'm-2', reasoning_effort: 'max' } as ChatSlot,
    })
    expect(hook.result.current.effectiveEffort).toBe('max')
    expect(hook.result.current.effortNotOffered).toBe('')
    hook.rerender({
      ...opts,
      selectionCapabilities: {
        known: true, effort_supported: true, effort_levels: ['low', 'high'],
        effort_unapplied: 'max', effort_running: 'high',
      } as never,
    })
    expect(hook.result.current.effectiveEffort).toBe('high')
    expect(hook.result.current.effortNotOffered).toBe('max')
    expect(opts.currentSlot?.reasoning_effort).toBe('max')
  })

  it('uses the server pair when the inherited default differs from the resolved crew level', async () => {
    apiMock.kirocrewConfig.mockResolvedValue({ agent: { reasoning_effort: 'medium' } })
    const { opts, hook } = harness()
    const provider = {
      ...(opts.provider as object),
      capabilities: { reasoningEffort: true },
    }
    hook.rerender({
      ...opts,
      provider: provider as never,
      selectionCapabilities: {
        known: true, effort_supported: true, effort_levels: ['low', 'high'],
        effort_unapplied: 'max', effort_running: 'high', effort_inherited: true,
      } as never,
    })
    await waitFor(() => expect(hook.result.current.defaultEffort).toBe('medium'))
    expect(hook.result.current.effectiveEffort).toBe('high')
    expect(hook.result.current.effortNotOffered).toBe('max')
  })

  it('drops the pick\'s pair once the pick is cleared elsewhere', async () => {
    apiMock.kirocrewConfig.mockResolvedValue({ agent: { reasoning_effort: 'medium' } })
    const picked = { key: 'slot-a', agent: 'builder', model: 'm-2', reasoning_effort: 'max' } as ChatSlot
    const { opts, hook } = harness({ currentSlot: picked })
    // The answer cached for the pick: checked for `max`, not for an inherited level.
    const pickCaps = {
      known: true, effort_supported: true, effort_levels: ['low', 'high'],
      effort_unapplied: 'max', effort_running: 'high',
    } as never
    const withEffort = {
      ...opts,
      provider: { ...(opts.provider as object), capabilities: { reasoningEffort: true } } as never,
      selectionCapabilities: pickCaps,
    }
    hook.rerender(withEffort)
    await waitFor(() => expect(hook.result.current.defaultEffort).toBe('medium'))
    expect(hook.result.current.effectiveEffort).toBe('high')
    expect(hook.result.current.effortNotOffered).toBe('max')
    // Another tab clears the pick; the slot updates before the answer does.
    hook.rerender({ ...withEffort, currentSlot: { ...picked, reasoning_effort: undefined } as ChatSlot })
    expect(hook.result.current.effectiveEffort).toBe('medium')
    expect(hook.result.current.effortNotOffered).toBe('')
  })
})

describe('the level Default runs when the harness chose it (#61350)', () => {
  function withHarnessDefault(opts: Opts) {
    return {
      ...opts,
      provider: { ...(opts.provider as object), capabilities: { reasoningEffort: true } } as never,
      selectionCapabilities: {
        known: true, effort_supported: true, effort_levels: ['default', 'low', 'medium', 'high'],
        effort_harness_default: 'low',
      } as never,
    }
  }

  it('is the default the composer names and the switch keeps, with none in Settings', async () => {
    apiMock.kirocrewConfig.mockResolvedValue({ agent: { reasoning_effort: '' } })
    const { opts, hook } = harness()
    hook.rerender(withHarnessDefault(opts))
    await waitFor(() => expect(opts.queryClient.getQueryState(['kirocrewConfig'])?.status).toBe('success'))
    expect(hook.result.current.defaultEffort).toBe('low')
    expect(hook.result.current.effectiveEffort).toBe('low')
  })

  it('gives way to the Default Reasoning Effort set in Settings (#35068)', async () => {
    apiMock.kirocrewConfig.mockResolvedValue({ agent: { reasoning_effort: 'high' } })
    const { opts, hook } = harness()
    hook.rerender(withHarnessDefault(opts))
    await waitFor(() => expect(hook.result.current.defaultEffort).toBe('high'))
    expect(hook.result.current.effectiveEffort).toBe('high')
  })
})

describe('the inherited model a slot shows', () => {
  it('asks for the owning app, so an app session names its own model setting', async () => {
    const { opts, hook } = harness()
    const provider = opts.provider as unknown as { resolveModel: ReturnType<typeof vi.fn> }
    hook.rerender({ ...opts, currentSlot: { key: 'slot-b', agent: '', app: 'demo-app' } as ChatSlot })
    await waitFor(() => expect(provider.resolveModel).toHaveBeenCalledWith('default', 'demo-app', undefined))
  })

  it('names the model the engine promoted, and keeps the agent\'s model for the pin row', async () => {
    const slot = { key: 'slot-d', agent: 'builder', model: '' } as ChatSlot
    const { opts, hook } = harness({
      availableModels: [{ name: 'm-1' }, { name: 'm-3' }] as never,
      currentSlot: { ...slot, served_model: 'm-3', engine_promoted_model: 'm-3' } as ChatSlot,
    })
    await waitFor(() => expect(hook.result.current._modelPinActive).toBe('m-1'))
    expect(hook.result.current.shownModel).toBe('m-3')
    hook.rerender({ ...opts, currentSlot: { ...slot, served_model: '' } as ChatSlot })
    expect(hook.result.current.shownModel).toBe('m-1')
  })

  it('names the inherited model over a served model no engine promotion left', async () => {
    const slot = { key: 'slot-e', agent: 'builder', model: '', served_model: 'm-3' } as ChatSlot
    const { opts, hook } = harness({
      availableModels: [{ name: 'm-1' }, { name: 'm-3' }] as never,
      currentSlot: slot,
    })
    await waitFor(() => expect(hook.result.current._modelPinActive).toBe('m-1'))
    expect(hook.result.current.shownModel).toBe('m-1')
    // An earlier promotion's model, while the session serves another one.
    hook.rerender({ ...opts, currentSlot: { ...slot, engine_promoted_model: 'm-2' } as ChatSlot })
    expect(hook.result.current.shownModel).toBe('m-1')
  })

  it('asks for no app on a slot no app owns', async () => {
    const { opts, hook } = harness()
    const provider = opts.provider as unknown as { resolveModel: ReturnType<typeof vi.fn> }
    hook.rerender({ ...opts, currentSlot: { key: 'slot-c', agent: 'builder' } as ChatSlot })
    await waitFor(() => expect(provider.resolveModel).toHaveBeenCalledWith('builder', undefined, undefined))
  })

  it('pins an old advertised [ultra] pair as itself and tells it apart from the bare model', () => {
    const astra = 'us.openai.gpt-6.3-astra'
    const member = { name: 'builder', kiro_agent: 'kirocrew', workspace: 'default', memory_store: 'default', selection_kind: 'member' as const }
    const pair = {
      availableModels: [{ name: `${astra}[high]` }, { name: `${astra}[ultra]` }] as never,
      codexPairModels: true,
    }
    const pinned = harness({ ...pair, currentSlot: { key: 'slot-u', agent: 'builder', model: `${astra}[ultra]` } as ChatSlot })
    expect(pinned.hook.result.current._modelPinActive).toBe(`${astra}[ultra]`)
    const bare = harness({
      ...pair,
      currentSlot: { key: 'slot-v', agent: 'builder', model: astra } as ChatSlot,
      installedAgents: [{ ...member, model: `${astra}[ultra]` }] as never,
    })
    expect(bare.hook.result.current._modelPinActive).toBe(astra)
    expect(bare.hook.result.current._modelPinPinned).toBe(false)
  })

  it('asks in the namespace the slot was stamped in, as its turn resolves the name', async () => {
    const { opts, hook } = harness()
    const provider = opts.provider as unknown as { resolveModel: ReturnType<typeof vi.fn> }
    hook.rerender({ ...opts, currentSlot: { key: 'slot-t', agent: 'builder', agent_kind: 'template' } as ChatSlot })
    await waitFor(() => expect(provider.resolveModel).toHaveBeenCalledWith('builder', undefined, 'template'))
  })
})
