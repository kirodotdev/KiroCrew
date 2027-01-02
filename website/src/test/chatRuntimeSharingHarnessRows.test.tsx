/**
 * The per-harness sharing switches: shown under main's ACP runtime sharing row while
 * that preview is on or the gateway runs with Runtime Fabric on, each reading and writing
 * `agent.chat_runtime_sharing_harnesses.<name>`, KAS on when nothing is stored.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, screen, act, waitFor, cleanup } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

import { api } from '../api/client'
import { __resetPreviewFlagServerSyncForTests } from '../hooks/usePreviewFlagServerSync'
import { FeaturePreviewsSection } from '../pages/settings/FeaturePreviewsSection'
import { PREVIEW_CHAT_RUNTIME_SHARING, PREVIEW_RUNTIME_FABRIC, readPreviewFlag, setPreviewFlag } from '../utils/previewFlags'

function renderSection() {
  return render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })}>
      <MemoryRouter initialEntries={['/settings']}>
        <FeaturePreviewsSection />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

function mockConfig(harnesses?: Record<string, unknown>) {
  vi.spyOn(api, 'kirocrewConfig').mockResolvedValue({
    dashboard: { feature_previews: {} },
    agent: harnesses === undefined ? {} : { chat_runtime_sharing_harnesses: harnesses },
  } as never)
  // A gateway restarted since the last flip: it runs with the saved value.
  vi.spyOn(api, 'status').mockImplementation(
    async () => (readPreviewFlag(PREVIEW_RUNTIME_FABRIC) ? { runtime_fabric_at_start: true } : {}) as never,
  )
}

const kasSwitch = () => screen.getByRole('switch', { name: /Chats using Kiro Agent/i })
const codexSwitch = () => screen.getByRole('switch', { name: /Chats using OpenAI Codex/i })
const claudeSwitch = () => screen.getByRole('switch', { name: /Chats using Claude Code/i })
const gooseSwitch = () => screen.getByRole('switch', { name: /Chats using Goose/i })
const deepseekSwitch = () => screen.getByRole('switch', { name: /Chats using DeepSeek Harness/i })

beforeEach(() => {
  localStorage.clear()
  __resetPreviewFlagServerSyncForTests()
  vi.spyOn(api, 'dashboardConfig').mockResolvedValue({ decisions_enabled: true } as never)
  vi.spyOn(api, 'getDecisionsConsent').mockResolvedValue({
    enabled: false, endpoint: '', configured_endpoint: 'https://api.typesafe.ai/v1/systemone', permits: false,
  })
})

afterEach(() => {
  cleanup()
  act(() => { __resetPreviewFlagServerSyncForTests() })
  vi.restoreAllMocks()
})

describe('Runtime Fabric row', () => {
  it('keeps only the restart note on the row; how it works stays in the tip', async () => {
    mockConfig()
    renderSection()
    const row = await waitFor(() => screen.getByRole('switch', { name: /Runtime Fabric/i }))
    const ids = (row.getAttribute('aria-describedby') ?? '').split(' ').filter(Boolean)
    const shown = ids.map(id => document.getElementById(id)?.textContent?.trim() ?? '')
    expect(shown).toEqual(['Takes effect after a restart.'])
  })
})

describe('ACP runtime sharing row (main)', () => {
  it('is shown beside the Runtime Fabric row', async () => {
    mockConfig()
    renderSection()
    await waitFor(() => expect(screen.getByRole('switch', { name: /ACP runtime sharing/i })).toBeTruthy())
    expect(screen.getByRole('switch', { name: /Runtime Fabric/i })).toBeTruthy()
  })

  it('shows on and cannot be toggled while Runtime Fabric is on, and a click writes nothing', async () => {
    mockConfig()
    const patch = vi.spyOn(api, 'patchConfig').mockResolvedValue({} as never)
    act(() => { setPreviewFlag(PREVIEW_RUNTIME_FABRIC, true) })
    renderSection()
    const row = await waitFor(() => screen.getByRole('switch', { name: /ACP runtime sharing/i }))
    await waitFor(() => expect(row.getAttribute('aria-checked')).toBe('true'))
    expect(row.getAttribute('aria-disabled')).toBe('true')
    await act(async () => { row.click() })
    expect(localStorage.getItem(PREVIEW_CHAT_RUNTIME_SHARING)).toBeNull()
    expect(patch).not.toHaveBeenCalled()
  })

  it('with Runtime Fabric off, shows the saved value and toggles it as on main', async () => {
    mockConfig()
    renderSection()
    const row = await waitFor(() => screen.getByRole('switch', { name: /ACP runtime sharing/i }))
    expect(row.getAttribute('aria-checked')).toBe('false')
    expect(row.hasAttribute('aria-disabled')).toBe(false)
    await act(async () => { row.click() })
    await waitFor(() => expect(screen.getByRole('switch', { name: /ACP runtime sharing/i }).getAttribute('aria-checked')).toBe('true'))
    expect(localStorage.getItem(PREVIEW_CHAT_RUNTIME_SHARING)).toBe('1')
  })

  it('shows the per-harness switches while it is on', async () => {
    mockConfig()
    act(() => { setPreviewFlag(PREVIEW_CHAT_RUNTIME_SHARING, true) })
    renderSection()
    await waitFor(() => expect(kasSwitch().getAttribute('aria-checked')).toBe('true'))
  })
})

describe('ACP runtime sharing per-harness switches', () => {
  it('are hidden while the preview is off', async () => {
    mockConfig()
    renderSection()
    await waitFor(() => expect(screen.getByRole('switch', { name: /Runtime Fabric/i })).toBeTruthy())
    expect(screen.queryByTestId('chat-sharing-harnesses')).toBeNull()
  })

  it('show KAS on when nothing is stored, once the preview is on', async () => {
    mockConfig()
    act(() => { setPreviewFlag(PREVIEW_RUNTIME_FABRIC, true) })
    renderSection()
    await waitFor(() => expect(kasSwitch().getAttribute('aria-checked')).toBe('true'))
  })

  it('show the stored value', async () => {
    mockConfig({ kas: false })
    act(() => { setPreviewFlag(PREVIEW_RUNTIME_FABRIC, true) })
    renderSection()
    await waitFor(() => expect(api.kirocrewConfig).toHaveBeenCalled())
    await act(async () => {})
    await waitFor(() => expect(kasSwitch().getAttribute('aria-checked')).toBe('false'))
  })

  it('write the harness key on toggle', async () => {
    mockConfig({ kas: true })
    const patch = vi.spyOn(api, 'patchConfig').mockResolvedValue({} as never)
    act(() => { setPreviewFlag(PREVIEW_RUNTIME_FABRIC, true) })
    renderSection()
    await waitFor(() => expect(kasSwitch().getAttribute('aria-checked')).toBe('true'))
    await act(async () => { kasSwitch().click() })
    await waitFor(() => expect(patch).toHaveBeenCalledWith('agent.chat_runtime_sharing_harnesses.kas', false))
  })

  it('show a load error and an unchecked switch when the config read fails', async () => {
    mockConfig()
    vi.spyOn(api, 'kirocrewConfig').mockRejectedValue(new Error('boom'))
    act(() => { setPreviewFlag(PREVIEW_RUNTIME_FABRIC, true) })
    renderSection()
    await waitFor(() => expect(screen.getByTestId('chat-sharing-harness-load-error')).toBeTruthy())
    expect(screen.getByTestId('chat-sharing-harness-load-error').textContent).toMatch(/Couldn't load these switches/)
    expect(kasSwitch().getAttribute('aria-checked')).toBe('false')
  })

  it('show codex off when nothing is stored, and write its own key', async () => {
    mockConfig()
    const patch = vi.spyOn(api, 'patchConfig').mockResolvedValue({} as never)
    act(() => { setPreviewFlag(PREVIEW_RUNTIME_FABRIC, true) })
    renderSection()
    await waitFor(() => expect(codexSwitch().getAttribute('aria-checked')).toBe('false'))
    // Enabled once the config read answers.
    await waitFor(() => expect(codexSwitch().hasAttribute('disabled')).toBe(false))
    await act(async () => { codexSwitch().click() })
    await waitFor(() => expect(patch).toHaveBeenCalledWith('agent.chat_runtime_sharing_harnesses.codex', true))
  })

  it('show claude off when nothing is stored, and write its own key', async () => {
    mockConfig()
    const patch = vi.spyOn(api, 'patchConfig').mockResolvedValue({} as never)
    act(() => { setPreviewFlag(PREVIEW_RUNTIME_FABRIC, true) })
    renderSection()
    await waitFor(() => expect(claudeSwitch().getAttribute('aria-checked')).toBe('false'))
    // Enabled once the config read answers.
    await waitFor(() => expect(claudeSwitch().hasAttribute('disabled')).toBe(false))
    await act(async () => { claudeSwitch().click() })
    await waitFor(() => expect(patch).toHaveBeenCalledWith('agent.chat_runtime_sharing_harnesses.claude', true))
  })

  it('show goose off when nothing is stored, and write its own key', async () => {
    mockConfig()
    const patch = vi.spyOn(api, 'patchConfig').mockResolvedValue({} as never)
    act(() => { setPreviewFlag(PREVIEW_RUNTIME_FABRIC, true) })
    renderSection()
    await waitFor(() => expect(gooseSwitch().getAttribute('aria-checked')).toBe('false'))
    // Enabled once the config read answers.
    await waitFor(() => expect(gooseSwitch().hasAttribute('disabled')).toBe(false))
    await act(async () => { gooseSwitch().click() })
    await waitFor(() => expect(patch).toHaveBeenCalledWith('agent.chat_runtime_sharing_harnesses.goose', true))
  })

  it('show deepseek off when nothing is stored, and write its own key', async () => {
    mockConfig()
    const patch = vi.spyOn(api, 'patchConfig').mockResolvedValue({} as never)
    act(() => { setPreviewFlag(PREVIEW_RUNTIME_FABRIC, true) })
    renderSection()
    await waitFor(() => expect(deepseekSwitch().getAttribute('aria-checked')).toBe('false'))
    // Enabled once the config read answers.
    await waitFor(() => expect(deepseekSwitch().hasAttribute('disabled')).toBe(false))
    await act(async () => { deepseekSwitch().click() })
    await waitFor(() =>
      expect(patch).toHaveBeenCalledWith('agent.chat_runtime_sharing_harnesses.deepseek', true),
    )
  })
})

describe('where the per-harness switches show', () => {
  const sharingRow = () => screen.getByRole('switch', { name: /ACP runtime sharing/i })
  const fabricRow = () => screen.getByRole('switch', { name: /Runtime Fabric/i })

  // The nearest element holding both the harness switch and *owner*, which must not hold *other*.
  function underOnly(owner: HTMLElement, other: HTMLElement): boolean {
    let node: HTMLElement | null = kasSwitch().parentElement
    while (node && !node.contains(owner)) node = node.parentElement
    return !!node && !node.contains(other)
  }

  it.each([
    { sharing: false, fabric: false, rows: 0, under: '' },
    { sharing: true, fabric: false, rows: 1, under: 'sharing' },
    { sharing: false, fabric: true, rows: 1, under: 'fabric' },
    { sharing: true, fabric: true, rows: 1, under: 'sharing' },
  ])('sharing $sharing, fabric $fabric: $rows set under $under', async ({ sharing, fabric, rows, under }) => {
    mockConfig()
    act(() => {
      setPreviewFlag(PREVIEW_CHAT_RUNTIME_SHARING, sharing)
      setPreviewFlag(PREVIEW_RUNTIME_FABRIC, fabric)
    })
    renderSection()
    await waitFor(() => expect(fabricRow()).toBeTruthy())
    if (rows) await waitFor(() => expect(kasSwitch().getAttribute('aria-checked')).toBe('true'))
    expect(screen.queryAllByRole('switch', { name: /Chats using Kiro Agent/i })).toHaveLength(rows)
    if (under === 'sharing') expect(underOnly(sharingRow(), fabricRow())).toBe(true)
    if (under === 'fabric') expect(underOnly(fabricRow(), sharingRow())).toBe(true)
  })
})

describe('a saved Runtime Fabric flip the gateway has not restarted for', () => {
  const sharingRow = () => screen.getByRole('switch', { name: /ACP runtime sharing/i })
  const fabricRow = () => screen.getByRole('switch', { name: /Runtime Fabric/i })
  // The gateway names the field only while it runs with the fabric on.
  const statusOf = (inForce: boolean) => (inForce ? { runtime_fabric_at_start: true } : {}) as never

  function expectSharing(inForce: boolean) {
    expect(sharingRow().getAttribute('aria-checked')).toBe(String(inForce))
    expect(sharingRow().getAttribute('aria-disabled')).toBe(inForce ? 'true' : null)
    expect(screen.queryAllByTestId('chat-sharing-harnesses')).toHaveLength(inForce ? 1 : 0)
  }

  it.each([
    { saved: true, before: false },
    { saved: false, before: true },
  ])('saved $saved, running $before: sharing follows the gateway until the restart', async ({ saved, before }) => {
    mockConfig()
    const status = vi.spyOn(api, 'status').mockResolvedValue(statusOf(before))
    act(() => { setPreviewFlag(PREVIEW_RUNTIME_FABRIC, saved) })
    const first = renderSection()
    await waitFor(() => expectSharing(before))
    expect(fabricRow().getAttribute('aria-checked')).toBe(String(saved))

    first.unmount()
    status.mockResolvedValue(statusOf(saved))
    renderSection()
    await waitFor(() => expectSharing(saved))
    expect(fabricRow().getAttribute('aria-checked')).toBe(String(saved))
  })

  it.each(['pending', 'failed'])('with the status read %s, sharing shows its own saved value and stays open', async state => {
    mockConfig()
    vi.spyOn(api, 'status').mockImplementation(() => (state === 'pending' ? new Promise<never>(() => {}) : Promise.reject(new Error('down'))))
    act(() => { setPreviewFlag(PREVIEW_RUNTIME_FABRIC, true) })
    renderSection()
    await waitFor(() => expect(fabricRow().getAttribute('aria-checked')).toBe('true'))
    await waitFor(() => expect(api.status).toHaveBeenCalled())
    expectSharing(false)
  })
})
