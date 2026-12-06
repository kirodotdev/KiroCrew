/**
 * Settings > Developer > Config holds the agent config JSON editor, which asks
 * before a Settings rail click drops its unsaved edits (`useSidePanelLeaveGuard`).
 * The Developer page's own sub-rail (`SettingsSubNav`) unmounts the same editor
 * on a click to Logs, System and the other pages; this pins that it asks too.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider, defaultScheduler, notifyManager } from '@tanstack/react-query'
import { MemoryRouter, Routes, Route } from 'react-router-dom'
import { DeveloperPanel } from '../pages/settings/DeveloperPanel'
import SidePanelLayout, { type SidePanelTab } from '../components/SidePanelLayout'
import { api } from '../api/client'

vi.mock('../api/client', () => ({
  api: {
    agentConfig: vi.fn(),
    saveAgentConfig: vi.fn(),
  },
}))

// The Config page renders the real AgentCfgTab beside KiroCrewCfgTab; the
// latter needs config and roster queries this test does not cover.
vi.mock('../pages/overview', async () => {
  const real = await import('../pages/overview/AgentCfgTab')
  return { KiroCrewCfgTab: () => <div />, AgentCfgTab: real.default }
})
vi.mock('../pages/overview/MemoryGraphTab', () => ({ default: () => <div /> }))
vi.mock('../pages/LogsPage', () => ({ LogViewer: () => <div data-testid="logs-pane" /> }))
vi.mock('../pages/SystemPage', () => ({ default: () => <div /> }))
vi.mock('../pages/TelemetryPanel', () => ({ default: () => <div /> }))
vi.mock('../pages/SessionArchive', () => ({ default: () => <div /> }))
vi.mock('../pages/LocalStorageDebug', () => ({ default: () => <div /> }))
vi.mock('../pages/settings/McpManagement', () => ({ McpManagement: () => <div /> }))
vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => false }))
// null reads as wide (two panes); a number under 760 puts the sub-nav in its narrow list-and-back-bar shape.
const container = vi.hoisted(() => ({ width: null as number | null }))
vi.mock('../hooks/useContainerWidth', () => ({
  useContainerWidth: () => [() => undefined, container.width],
}))

const TABS: SidePanelTab[] = [
  // Not 'Developer': the narrow sub-nav's back bar carries that name.
  { key: 'developer', label: 'Developer tab', icon: null },
  { key: 'other', label: 'Other', icon: null },
]

function renderPage() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={['/settings/developer/config']}>
        <Routes>
          <Route
            path="/settings/*"
            element={(
              <SidePanelLayout title="Settings" tabs={TABS} basePath="/settings">
                {tab => (tab === 'developer' ? <DeveloperPanel basePath="/settings" /> : <div data-testid="other-pane">other</div>)}
              </SidePanelLayout>
            )}
          />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

const editor = () => screen.findByLabelText('Agent config JSON') as Promise<HTMLTextAreaElement>
const subRow = (name: string) => screen.getByRole('option', { name })
// The editor waits on DeveloperPanel's React.lazy ConfigPage, then the async
// '../pages/overview' mock importing the real AgentCfgTab: past Testing Library's 1 s.
const LAZY_PAGE_TIMEOUT_MS = 5000
// The Logs page waits on DeveloperPanel's React.lazy import of '../LogsPage'.
const logsPane = () => screen.findByTestId('logs-pane', {}, { timeout: LAZY_PAGE_TIMEOUT_MS })

async function openEditedConfig() {
  renderPage()
  const box = await screen.findByLabelText('Agent config JSON', {}, { timeout: LAZY_PAGE_TIMEOUT_MS }) as HTMLTextAreaElement
  await waitFor(() => expect(box.value).toContain('m1'))
  fireEvent.change(box, { target: { value: '{"model":"edited"}' } })
  return box
}

describe('Settings > Developer sub-rail leave guard', () => {
  beforeEach(() => { notifyManager.setScheduler(queueMicrotask) })
  afterEach(() => { notifyManager.setScheduler(defaultScheduler) })

  beforeEach(() => { container.width = null })

  beforeEach(() => {
    vi.mocked(api.agentConfig).mockReset().mockResolvedValue({ model: 'm1' })
    vi.mocked(api.saveAgentConfig).mockReset().mockResolvedValue({ ok: true })
  })

  it('asks before a sub-rail click drops an edited agent config', async () => {
    await openEditedConfig()
    fireEvent.click(subRow('Logs'))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText('Discard unsaved changes?')).toBeInTheDocument()
    expect(screen.queryByTestId('logs-pane')).toBeNull()
    expect((await editor()).value).toBe('{"model":"edited"}')
  })

  it('keeps the text on Cancel and opens the page on a confirmed Discard', async () => {
    await openEditedConfig()
    fireEvent.click(subRow('Logs'))
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel' }))
    expect((await editor()).value).toBe('{"model":"edited"}')
    expect(screen.queryByTestId('logs-pane')).toBeNull()
    fireEvent.click(subRow('Logs'))
    fireEvent.click(await screen.findByRole('button', { name: 'Discard' }))
    expect(await logsPane()).toBeInTheDocument()
    expect(screen.queryByLabelText('Agent config JSON')).toBeNull()
  })

  it('does not ask for an untouched config', async () => {
    renderPage()
    const box = await screen.findByLabelText('Agent config JSON', {}, { timeout: LAZY_PAGE_TIMEOUT_MS }) as HTMLTextAreaElement
    await waitFor(() => expect(box.value).toContain('m1'))
    fireEvent.click(subRow('Logs'))
    expect(await logsPane()).toBeInTheDocument()
    expect(screen.queryByText('Discard unsaved changes?')).toBeNull()
  })

  it('does not ask once the edit is saved', async () => {
    await openEditedConfig()
    fireEvent.click(screen.getByText('Save'))
    await waitFor(() => expect(api.saveAgentConfig).toHaveBeenCalled())
    await screen.findByText('Saved')
    fireEvent.click(subRow('Logs'))
    expect(await logsPane()).toBeInTheDocument()
    expect(screen.queryByText('Discard unsaved changes?')).toBeNull()
  })

  it('does not ask when the page already shown is clicked again', async () => {
    await openEditedConfig()
    fireEvent.click(subRow('Config'))
    expect(screen.queryByText('Discard unsaved changes?')).toBeNull()
    expect((await editor()).value).toBe('{"model":"edited"}')
  })

  it('still asks on the outer Settings rail', async () => {
    await openEditedConfig()
    fireEvent.click(screen.getByRole('button', { name: 'Other' }))
    expect(await screen.findByText('Discard unsaved changes?')).toBeInTheDocument()
    expect(screen.queryByTestId('other-pane')).toBeNull()
  })

  it('asks before the narrow-width back bar drops an edited agent config', async () => {
    container.width = 500
    await openEditedConfig()
    fireEvent.click(screen.getByRole('button', { name: 'Developer' }))
    expect(await screen.findByText('Discard unsaved changes?')).toBeInTheDocument()
    expect((await editor()).value).toBe('{"model":"edited"}')
    fireEvent.click(screen.getByRole('button', { name: 'Discard' }))
    expect(await screen.findByRole('list', { name: 'Developer' })).toBeInTheDocument()
    expect(screen.queryByLabelText('Agent config JSON')).toBeNull()
  })
})
