import { describe, it, expect, vi, afterEach } from 'vitest'
import { createElement, type ReactNode } from 'react'
import { renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { api } from '../api/client'
import { useSettingsDefaultModel } from '../hooks/useSettingsDefaultModel'
import { displayModel, modelChipMarker } from '../lib/model'

/** The composer chip's ` · default` marker must mean the Settings default, and
 *  nothing else. A model the backend or a router picked on its own (an Auto
 *  pick, a withheld pin's fallback) is named with an `auto` marker instead, so a
 *  reader can tell "the model I configured" from "a model chosen for me". */
describe('modelChipMarker', () => {
  const list = [
    { name: 'auto' },
    { name: 'claude-sonnet-5' },
    { name: 'claude-opus-4.8' },
  ]
  // Mirrors the hosts: the chip's name, and what the pin alone would say.
  const chip = (
    slotModel: string,
    served: string,
    withheld: boolean | null,
    settingsDefault: string | null,
    pin = slotModel,
    agentPinned = false,
  ) =>
    modelChipMarker(
      slotModel,
      displayModel(pin, list, false, withheld, served),
      displayModel(pin, list, false, withheld),
      settingsDefault,
      agentPinned,
    )

  it('labels a model the router chose for an Auto slot as auto, not default', () => {
    expect(chip('auto', 'claude-sonnet-5', null, 'claude-opus-4.8')).toBe('auto')
  })

  it('labels a withheld pin\'s fallback as auto when it is not the Settings default', () => {
    expect(chip('claude-opus-5', 'claude-sonnet-5', true, 'claude-opus-5')).toBe('auto')
  })

  it('says default when the served model is the Settings default', () => {
    expect(chip('auto', 'claude-opus-4.8', null, 'claude-opus-4.8')).toBe('default')
  })

  it('says default for a fresh slot resolved to the Settings default', () => {
    // A new chat stores no model; the host displays the resolved chain's model.
    expect(chip('', '', null, 'claude-opus-4.8', 'claude-opus-4.8')).toBe('default')
  })

  it('puts no marker on a fresh slot whose agent pins the same model as the default', () => {
    expect(chip('', '', null, 'claude-opus-4.8', 'claude-opus-4.8', true)).toBeNull()
  })

  it('puts no marker on an agent-pinned slot the engine moved onto the default', () => {
    expect(modelChipMarker('', 'claude-opus-4.8', 'claude-sonnet-5', 'claude-opus-4.8', true)).toBeNull()
  })

  it('puts no marker on a fresh slot whose agent names its own model', () => {
    expect(chip('', '', null, 'claude-opus-4.8', 'claude-sonnet-5')).toBeNull()
  })

  it('puts no marker on an unpinned slot served a model other than the default', () => {
    // The pane has no resolved pin for such a slot, so it cannot say who chose.
    expect(chip('', 'claude-sonnet-5', null, 'claude-opus-4.8')).toBeNull()
  })

  it('puts no marker on a pin, even one equal to the Settings default', () => {
    expect(chip('claude-opus-4.8', 'claude-opus-4.8', false, 'claude-opus-4.8')).toBeNull()
  })

  it('puts no marker when the chip already reads auto', () => {
    expect(chip('auto', '', null, 'claude-opus-4.8')).toBeNull()
  })

  it('claims nothing while the Settings default is unknown', () => {
    expect(chip('auto', 'claude-sonnet-5', null, null)).toBeNull()
    expect(chip('auto', 'claude-opus-4.8', null, null)).toBeNull()
  })

  it('never says default when Settings names no default', () => {
    expect(chip('auto', 'claude-sonnet-5', null, '')).toBe('auto')
    expect(chip('', '', null, '', 'claude-sonnet-5')).toBeNull()
  })
})

/** A chat with no model of its own that runs on the model its agent sets (the
 *  agent file's `model`, the template setting, or the Bot's pin) says so, even
 *  when that model happens to equal the Default Model: it does not follow it. */
describe('modelChipMarker on a model the agent set', () => {
  const list = [{ name: 'auto' }, { name: 'claude-sonnet-5' }, { name: 'claude-opus-4.8' }]
  // The hosts' two readings: the chip's name, and what the pin alone would say.
  const chip = (slotModel: string, pin: string, served: string, settingsDefault: string | null, agentModel: string) =>
    modelChipMarker(
      slotModel,
      displayModel(pin, list, false, null, served),
      displayModel(pin, list, false, null),
      settingsDefault,
      !!agentModel,
      agentModel,
    )

  it('marks the agent\'s model on a chat with no pick', () => {
    expect(chip('', 'claude-opus-4.8', '', 'claude-sonnet-5', 'claude-opus-4.8')).toBe('agent')
  })

  it('marks it agent, not default, when it equals the Default Model', () => {
    expect(chip('', 'claude-opus-4.8', '', 'claude-opus-4.8', 'claude-opus-4.8')).toBe('agent')
  })

  it('marks it while the Default Model read is still unknown', () => {
    expect(chip('', 'claude-opus-4.8', '', null, 'claude-opus-4.8')).toBe('agent')
  })

  it('marks the served model of a pane slot when it is the agent\'s model', () => {
    // The split pane has no resolved pin for an inheriting slot: it names the served model.
    expect(chip('', '', 'claude-opus-4.8', 'claude-sonnet-5', 'claude-opus-4.8')).toBe('agent')
  })

  it('puts no agent marker on the chat\'s own pick of the same model', () => {
    expect(chip('claude-opus-4.8', 'claude-opus-4.8', '', 'claude-sonnet-5', 'claude-opus-4.8')).toBeNull()
  })

  it('puts no agent marker on a served model that replaced the agent\'s', () => {
    expect(modelChipMarker('', 'claude-sonnet-5', 'claude-opus-4.8', 'claude-opus-4.8', true, 'claude-opus-4.8')).toBeNull()
    expect(modelChipMarker('', 'claude-sonnet-5', 'auto', 'claude-sonnet-5', true, 'claude-opus-4.8')).toBe('default')
  })

  it('keeps today\'s answers when the agent sets no model', () => {
    expect(chip('', 'claude-opus-4.8', '', 'claude-opus-4.8', '')).toBe('default')
    expect(chip('', 'claude-sonnet-5', '', 'claude-opus-4.8', '')).toBeNull()
    expect(chip('auto', 'auto', 'claude-sonnet-5', 'claude-opus-4.8', '')).toBe('auto')
  })
})

/** Both chat hosts read the chip's default through this hook, so a failed read
 *  must reach them as `failed` rather than as a silently missing marker. */
function run(agentName: string, stripEffort = false) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const wrapper = ({ children }: { children: ReactNode }) =>
    createElement(QueryClientProvider, { client }, children)
  return renderHook(() => useSettingsDefaultModel(agentName, stripEffort), { wrapper })
}

afterEach(() => vi.restoreAllMocks())

describe('useSettingsDefaultModel', () => {
  it('reports a failed config read instead of claiming no default', async () => {
    vi.spyOn(api, 'kirocrewConfig').mockRejectedValue(new Error('503'))
    const { result } = run('')
    await waitFor(() => expect(result.current.failed).toBe(true))
    expect(result.current.settingsDefault).toBeNull()
  })

  it('reports a failed agent pin read and claims no default until it lands', async () => {
    vi.spyOn(api, 'kirocrewConfig').mockResolvedValue({ agent: { model: 'claude-sonnet-5' } } as never)
    vi.spyOn(api, 'agentResolvedModel').mockRejectedValue(new Error('500'))
    const { result } = run('kirocrew')
    await waitFor(() => expect(result.current.failed).toBe(true))
    expect(result.current.settingsDefault).toBeNull()
  })

  it('returns the default and the agent pin once both reads land', async () => {
    vi.spyOn(api, 'kirocrewConfig').mockResolvedValue({ agent: { model: 'gpt-5-codex[high]' } } as never)
    vi.spyOn(api, 'agentResolvedModel').mockResolvedValue({ pinned: true } as never)
    const { result } = run('kirocrew', true)
    await waitFor(() => expect(result.current.settingsDefault).toBe('gpt-5-codex'))
    expect(result.current).toEqual({ settingsDefault: 'gpt-5-codex', agentPinned: true, failed: false })
  })

  it('returns the agent\'s own model, which also counts as the agent pinning', async () => {
    vi.spyOn(api, 'kirocrewConfig').mockResolvedValue({ agent: { model: 'claude-opus-4.8' } } as never)
    vi.spyOn(api, 'agentResolvedModel').mockResolvedValue(
      { model: 'claude-opus-4.8', pinned: false, agent_model: true } as never,
    )
    const { result } = run('pinned-demo')
    await waitFor(() => expect(result.current.settingsDefault).toBe('claude-opus-4.8'))
    expect(result.current).toEqual({
      settingsDefault: 'claude-opus-4.8', agentPinned: true, agentModel: 'claude-opus-4.8', failed: false,
    })
  })

  it('returns no agent model when the answer came from the Default Model', async () => {
    vi.spyOn(api, 'kirocrewConfig').mockResolvedValue({ agent: { model: 'claude-opus-4.8' } } as never)
    vi.spyOn(api, 'agentResolvedModel').mockResolvedValue(
      { model: 'claude-opus-4.8', pinned: false, agent_model: false } as never,
    )
    const { result } = run('plain-demo')
    await waitFor(() => expect(result.current.settingsDefault).toBe('claude-opus-4.8'))
    expect(result.current.agentModel).toBeUndefined()
    expect(result.current.agentPinned).toBe(false)
  })
})
