/**
 * The single gateway opt-in that replaced the per-device preview flag and the
 * separate chat-workflows toggle.
 *
 * Two things under test: the Feature Previews toggle reads `agent.kas_workflows`
 * from the engine probe and writes it through config (never localStorage), and
 * `useKasWorkflowsEnabled` gates purely on the gateway's engine answer with no
 * per-device flag.
 */
import { afterEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor, renderHook, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import type { ReactNode } from 'react'

import { ApiError } from '../../../api/apiError'
import { api } from '../../../api/client'
import { i18nT } from '../../../i18n/t'
import { FeaturePreviewsSection } from '../../../pages/settings/FeaturePreviewsSection'
import { attachReport, consumeChatHandoff, recordError } from '../../../utils/errorReport'
import { useKasWorkflowsEnabled } from './useKasWorkflows'

type Engine = Awaited<ReturnType<typeof api.workflowEngine>>

afterEach(() => {
  vi.restoreAllMocks()
  localStorage.clear()
})

const stubCard = (engine: Partial<Engine>) => {
  // The other cards' reads, stubbed so only the KAS card is under test.
  vi.spyOn(api, 'dashboardConfig').mockResolvedValue({ decisions_enabled: false } as never)
  vi.spyOn(api, 'kirocrewConfig').mockResolvedValue({} as never)
  vi.spyOn(api, 'getDecisionsConsent').mockResolvedValue({
    enabled: false, endpoint: '', configured_endpoint: '', permits: false,
  } as never)
  vi.spyOn(api, 'workflowEngine').mockResolvedValue(engine as Engine)
  return vi.spyOn(api, 'patchConfig').mockResolvedValue({ ok: true } as never)
}

const renderSection = () =>
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <MemoryRouter><FeaturePreviewsSection /></MemoryRouter>
    </QueryClientProvider>,
  )

/** The switch, once the saved value is read and it takes a press. */
const openSwitch = async () => {
  await waitFor(() => expect(kasSwitch()).not.toHaveAttribute('aria-disabled', 'true'))
  return kasSwitch()
}
const kasSwitch = () =>
  screen.getByRole('switch', { name: /^use kiro workflows$/i })

describe('Kiro Workflows on Kiro Agent — the single Feature Previews toggle', () => {
  it('reflects the stored agent.kas_workflows value from the engine probe', async () => {
    stubCard({ engine: 'kas', backend: 'kas', kas_backend: true, kas_workflows: true })
    renderSection()
    await waitFor(() => expect(kasSwitch().getAttribute('aria-checked')).toBe('true'))
  })

  it('writes agent.kas_workflows (not localStorage) when toggled', async () => {
    const patch = stubCard({ engine: 'crew', backend: 'kas', kas_backend: true, kas_workflows: false })
    renderSection()
    const off = await openSwitch()
    expect(off.getAttribute('aria-checked')).toBe('false')
    off.click()
    await waitFor(() => expect(patch).toHaveBeenCalledWith('agent.kas_workflows', true))
    // The opt-in is gateway config, so nothing is written to localStorage.
    expect(localStorage.getItem('mc-preview-kas-workflows')).toBeNull()
  })

  it("says the setting could not be read, with the reason, when the engine read fails", async () => {
    // Given: the engine read refused
    stubCard({})
    vi.spyOn(api, 'workflowEngine').mockRejectedValue(new Error('engine probe unavailable'))
    // When: the section draws
    renderSection()
    // Then: beside the setting's name, a notice titled as a settings read failure carries the reason
    const reason = await screen.findByText('engine probe unavailable')
    expect(reason.closest('[role="alert"]')).toHaveTextContent('Could not load the settings.')
    expect(screen.getByText('Use Kiro Workflows')).toBeInTheDocument()
    // And: no switch stands there reading Off
    expect(screen.queryByRole('switch', { name: /kiro workflows/i })).toBeNull()
  })

  it('shows no switch when the read after a save fails, rather than the value from before it', async () => {
    // Given: the switch read as off
    const patch = stubCard({ engine: 'crew', backend: 'kas', kas_backend: true, kas_workflows: false })
    renderSection()
    const off = await openSwitch()
    // When: the save goes through and the read after it does not
    vi.spyOn(api, 'workflowEngine').mockRejectedValue(new Error('engine probe unavailable'))
    fireEvent.click(off)
    // Then: the row says so
    expect(await screen.findByText('engine probe unavailable')).toBeInTheDocument()
    expect(patch).toHaveBeenCalledWith('agent.kas_workflows', true)
    expect(screen.queryByRole('switch', { name: /kiro workflows/i })).toBeNull()
  })

  it('takes no press until the saved value is read', async () => {
    // Given: an engine read that is still out
    let answer: (engine: Engine) => void = () => {}
    const patch = stubCard({})
    vi.spyOn(api, 'workflowEngine').mockReturnValue(new Promise(resolve => { answer = resolve }))
    renderSection()
    // When: the person presses the switch before the answer
    expect(kasSwitch()).toHaveAttribute('aria-disabled', 'true')
    fireEvent.click(kasSwitch())
    expect(patch).not.toHaveBeenCalled()
    // Then: the answer shows the saved value and opens the switch
    answer({ engine: 'kas', backend: 'kas', kas_backend: true, kas_workflows: true } as Engine)
    expect((await openSwitch()).getAttribute('aria-checked')).toBe('true')
  })

  it('says why a save failed, and hands the agent that failure', async () => {
    // Given: a gateway that refuses to save the switch
    const reason = 'This setting is locked by your organization.'
    const patch = stubCard({ engine: 'crew', backend: 'kas', kas_backend: true, kas_workflows: false })
    patch.mockRejectedValue(attachReport(
      new ApiError(403, reason),
      recordError({ source: 'api', message: reason, status: 403, code: 'policy_locked', endpoint: '/api/config' }),
    ))
    renderSection()
    // When: the person turns it on, then asks the agent
    fireEvent.click(await openSwitch())
    // Then: the notice names what failed and why, and the agent gets the failed request
    const notice = (await screen.findByText(reason)).closest<HTMLElement>('[role="alert"]')!
    expect(notice).toHaveTextContent(i18nT('pages.developer.featurePreviewsTab.kas_workflows_failed'))
    fireEvent.click(within(notice).getByRole('button', { name: i18nT('components.askAgent.ask_the_agent') }))
    const prompt = consumeChatHandoff() ?? ''
    expect(prompt).toContain('HTTP 403')
    expect(prompt).toContain('policy_locked')
  })

  it('says it has no effect until the backend is Kiro Agent', async () => {
    stubCard({ engine: 'crew', backend: 'builtin', kas_backend: false, kas_workflows: false })
    renderSection()
    await waitFor(() =>
      expect(
        screen.getByText(new RegExp(i18nT('pages.developer.featurePreviewsTab.kas_workflows_off_backend'), 'i')),
      ).toBeInTheDocument(),
    )
  })

  it('stays usable off a Kiro Agent backend', async () => {
    stubCard({ engine: 'crew', backend: 'builtin', kas_backend: false, kas_workflows: false })
    renderSection()
    expect(await openSwitch()).toBeInTheDocument()
  })
  it('says open chats pick up the change on their next session', () => {
    expect(i18nT('pages.developer.featurePreviewsTab.kas_workflows_desc')).toMatch(/next session/i)
  })
})

describe('useKasWorkflowsEnabled — gateway answer, no localStorage', () => {
  const wrap = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      {children}
    </QueryClientProvider>
  )

  it('enables on engine=kas and never reads a preview flag from storage', async () => {
    const getItem = vi.spyOn(Storage.prototype, 'getItem')
    vi.spyOn(api, 'workflowEngine').mockResolvedValue({ engine: 'kas', backend: 'kas', kas_backend: true, kas_workflows: true } as Engine)
    const { result } = renderHook(() => useKasWorkflowsEnabled(), { wrapper: wrap })
    await waitFor(() => expect(result.current.enabled).toBe(true))
    expect(getItem.mock.calls.some(c => String(c[0]).includes('kas-workflows'))).toBe(false)
  })

  it('stays disabled on any non-kas engine', async () => {
    vi.spyOn(api, 'workflowEngine').mockResolvedValue({ engine: 'crew', backend: '', kas_backend: false, kas_workflows: false } as Engine)
    const { result } = renderHook(() => useKasWorkflowsEnabled(), { wrapper: wrap })
    await waitFor(() => expect(api.workflowEngine).toHaveBeenCalled())
    expect(result.current.enabled).toBe(false)
  })
})
