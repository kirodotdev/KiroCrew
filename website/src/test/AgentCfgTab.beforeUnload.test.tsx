/**
 * The agent config editor holds unsaved JSON in local state. A Settings rail
 * click asks before it unmounts the editor (`useSidePanelLeaveGuard`), but a
 * reload or a tab close unmounts it too. The Prompts, Memory, Agent templates
 * and Workflow library editors arm `beforeunload` while they hold an edit; this
 * pins the same question for the JSON editor.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider, defaultScheduler, notifyManager } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import AgentCfgTab from '../pages/overview/AgentCfgTab'
import SidePanelLayout, { type SidePanelTab } from '../components/SidePanelLayout'
import { api } from '../api/client'

vi.mock('../api/client', () => ({
  api: {
    agentConfig: vi.fn(),
    saveAgentConfig: vi.fn(),
  },
}))

const TABS: SidePanelTab[] = [
  { key: 'cfg', label: 'Config', icon: null },
  { key: 'other', label: 'Other', icon: null },
]

function renderPage() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={['/settings']}>
        <SidePanelLayout title="Settings" tabs={TABS}>
          {tab => (tab === 'cfg' ? <AgentCfgTab /> : <div data-testid="other-pane">other</div>)}
        </SidePanelLayout>
      </MemoryRouter>
    </QueryClientProvider>,
  )
  return qc
}

const editor = () => screen.findByLabelText('Agent config JSON') as Promise<HTMLTextAreaElement>
/** A reload or tab close fires `beforeunload`; the page asks when the handler cancels it. */
const unload = () => {
  const event = new Event('beforeunload', { cancelable: true })
  window.dispatchEvent(event)
  return event.defaultPrevented
}

describe('AgentCfgTab reload guard', () => {
  beforeEach(() => { notifyManager.setScheduler(queueMicrotask) })
  afterEach(() => { notifyManager.setScheduler(defaultScheduler) })
  beforeEach(() => {
    vi.mocked(api.agentConfig).mockReset().mockResolvedValue({ model: 'm1' })
    vi.mocked(api.saveAgentConfig).mockReset().mockResolvedValue({ ok: true })
  })

  it('asks before a reload while the JSON holds an edit, and not for an untouched editor', async () => {
    renderPage()
    const box = await editor()
    await waitFor(() => expect(box.value).toContain('m1'))
    expect(unload()).toBe(false)
    fireEvent.change(box, { target: { value: '{"model":"edited"}' } })
    expect(unload()).toBe(true)
  })

  it('stops asking once the edit is saved', async () => {
    renderPage()
    const box = await editor()
    await waitFor(() => expect(box.value).toContain('m1'))
    fireEvent.change(box, { target: { value: '{"model":"edited"}' } })
    expect(unload()).toBe(true)
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(unload()).toBe(false))
  })

  it('stops asking once a Settings rail click discarded the edit', async () => {
    renderPage()
    const box = await editor()
    await waitFor(() => expect(box.value).toContain('m1'))
    fireEvent.change(box, { target: { value: '{"model":"edited"}' } })
    expect(unload()).toBe(true)
    fireEvent.click(screen.getByRole('button', { name: 'Other' }))
    fireEvent.click(await screen.findByRole('button', { name: 'Discard' }))
    expect(await screen.findByTestId('other-pane')).toBeInTheDocument()
    expect(unload()).toBe(false)
  })

  it('stops asking once the edit is typed back to the saved text', async () => {
    renderPage()
    const box = await editor()
    await waitFor(() => expect(box.value).toContain('m1'))
    const saved = box.value
    fireEvent.change(box, { target: { value: 'x' } })
    expect(unload()).toBe(true)
    fireEvent.change(box, { target: { value: saved } })
    expect(unload()).toBe(false)
  })
})
