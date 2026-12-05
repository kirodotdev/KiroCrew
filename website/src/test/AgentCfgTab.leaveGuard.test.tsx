/**
 * The agent config editor holds unsaved JSON in local state, and a Settings
 * rail click unmounts it. Its sibling KiroCrewCfgTab on the same page asks
 * through `useSidePanelLeaveGuard` before that happens; this pins the same ask
 * for the JSON editor.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, act, within } from '@testing-library/react'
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
const clickOther = () => fireEvent.click(screen.getByRole('button', { name: 'Other' }))

describe('AgentCfgTab leave guard', () => {
  // Query results reach the component on a microtask, so an act() that awaits
  // the fetch also commits the render and the effect that records the load.
  beforeEach(() => { notifyManager.setScheduler(queueMicrotask) })
  afterEach(() => { notifyManager.setScheduler(defaultScheduler) })

  beforeEach(() => {
    vi.mocked(api.agentConfig).mockReset().mockResolvedValue({ model: 'm1' })
    vi.mocked(api.saveAgentConfig).mockReset().mockResolvedValue({ ok: true })
  })

  it('refuses the tab switch for an edited config and asks to discard', async () => {
    renderPage()
    const box = await editor()
    await waitFor(() => expect(box.value).toContain('m1'))
    fireEvent.change(box, { target: { value: '{"model":"edited"}' } })
    clickOther()
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText('Discard unsaved changes?')).toBeInTheDocument()
    expect(within(dialog).getByText('Agent Config (kirocrew.json)')).toBeInTheDocument()
    expect(screen.queryByTestId('other-pane')).toBeNull()
    expect((await editor()).value).toBe('{"model":"edited"}')
  })

  it('keeps the text on Cancel, and opens the picked tab on a confirmed Discard', async () => {
    renderPage()
    const box = await editor()
    await waitFor(() => expect(box.value).toContain('m1'))
    fireEvent.change(box, { target: { value: '{"model":"edited"}' } })
    clickOther()
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel' }))
    expect((await editor()).value).toBe('{"model":"edited"}')
    expect(screen.queryByTestId('other-pane')).toBeNull()
    clickOther()
    fireEvent.click(await screen.findByRole('button', { name: 'Discard' }))
    expect(await screen.findByTestId('other-pane')).toBeInTheDocument()
    expect(screen.queryByLabelText('Agent config JSON')).toBeNull()
  })

  it('does not ask for an untouched config', async () => {
    renderPage()
    const box = await editor()
    await waitFor(() => expect(box.value).toContain('m1'))
    clickOther()
    expect(screen.queryByText('Discard unsaved changes?')).toBeNull()
    expect(await screen.findByTestId('other-pane')).toBeInTheDocument()
  })

  it('does not ask once the edit is saved', async () => {
    renderPage()
    const box = await editor()
    await waitFor(() => expect(box.value).toContain('m1'))
    fireEvent.change(box, { target: { value: '{"model":"edited"}' } })
    fireEvent.click(screen.getByText('Save'))
    await waitFor(() => expect(api.saveAgentConfig).toHaveBeenCalled())
    await screen.findByText('Saved')
    clickOther()
    expect(screen.queryByText('Discard unsaved changes?')).toBeNull()
    expect(await screen.findByTestId('other-pane')).toBeInTheDocument()
  })

  it('asks for an edit typed and cleared before the config loaded', async () => {
    let finish!: (value: { model: string }) => void
    const pending = new Promise<{ model: string }>(resolve => { finish = resolve })
    vi.mocked(api.agentConfig).mockReturnValueOnce(pending)
    const qc = renderPage()
    const box = await editor()
    fireEvent.change(box, { target: { value: '{draft' } })
    fireEvent.change(box, { target: { value: '' } })
    await act(async () => { finish({ model: 'm1' }); await pending })
    await act(async () => { await qc.refetchQueries({ queryKey: ['agent-config'] }) })
    expect(box.value).toBe('')
    clickOther()
    expect(await screen.findByText('Discard unsaved changes?')).toBeInTheDocument()
    expect(screen.queryByTestId('other-pane')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Discard' }))
    expect(await screen.findByTestId('other-pane')).toBeInTheDocument()
  })

  it('keeps the draft and still asks when the save fails', async () => {
    vi.mocked(api.saveAgentConfig).mockRejectedValue(new Error('disk full'))
    renderPage()
    const box = await editor()
    await waitFor(() => expect(box.value).toContain('m1'))
    fireEvent.change(box, { target: { value: '{"model":"edited"}' } })
    fireEvent.click(screen.getByText('Save'))
    expect(await screen.findByTestId('agent-config-save-error')).toBeInTheDocument()
    clickOther()
    expect(await screen.findByText('Discard unsaved changes?')).toBeInTheDocument()
    expect(screen.queryByTestId('other-pane')).toBeNull()
    expect((await editor()).value).toBe('{"model":"edited"}')
  })
})
