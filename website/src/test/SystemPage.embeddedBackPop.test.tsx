/**
 * Settings > Developer > System on a phone: the plane rail must not cost the
 * page its way back.
 *
 * On a narrow screen SettingsSubNav PUSHES `/settings/developer/system` with
 * the SUBNAV_PUSH_STATE marker, and its Back control pops that entry only when
 * the marker is still on it; without the marker it replace-writes the list,
 * which leaves [list, list] twins in the history, so the next platform back
 * lands on the Developer list a second time instead of leaving Settings.
 *
 * SystemPage's plane rail writes `?plane=` with a replace. A replace that does
 * not carry `location.state` drops the marker (SecretsPanel's sub-nav writes
 * and the Members page's param writes carry it for this reason).
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { render, screen, cleanup, fireEvent, act } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter, useLocation, useNavigate, useNavigationType } from 'react-router-dom'
import { SettingsSubNav } from '../components/SettingsSubNav'
import { SUBNAV_PUSH_STATE } from '../components/subNavParams'
import SystemPage from '../pages/SystemPage'
import { pressMouse } from './mousePress'

globalThis.ResizeObserver = class {
  observe() {}
  unobserve() {}
  disconnect() {}
} as typeof ResizeObserver

let mockWidth = 400
let mobile = true
vi.mock('../hooks/useContainerWidth', () => ({
  useContainerWidth: () => [{ current: null }, mockWidth],
}))
vi.mock('../hooks/useIsMobile', () => ({
  useIsMobile: () => mobile,
  useIsNarrowViewport: () => mobile,
}))

vi.mock('../api/client', () => ({
  api: {
    sessionsMemory: () => Promise.resolve({
      sessions: [],
      tasks: [],
      totals: { rss_mb: 0, runtimes: 0, host_mb: 16384, host_pct: 0, rss_is_upper_bound: false },
      history: [],
    }),
    system: () => Promise.resolve({
      cpu_pct: 10, mem_used_gb: 4, mem_total_gb: 16, mem_free_gb: 12,
      disk_total_gb: 500, disk_free_gb: 300, net_rx_kbs: 0, net_tx_kbs: 0,
      hostname: 'test', os: 'linux', python: '3.12', cwd: '/tmp',
      arch: 'x86_64', cpu_count: 8, load_1m: 1, load_5m: 1, load_15m: 1,
      proc_cpu_pct: 1, proc_mem_mb: 200, thread_count: 10, ip: '127.0.0.1',
      mcp_total: 2,
    }),
    // The Disk pane's storage row and the Storage screen: never answered, the
    // test reads only the URL and history state they write.
    sessionStorage: () => new Promise(() => {}),
    sessionInventory: () => new Promise(() => {}),
    sessionStorageEmptyStatus: () => new Promise(() => {}),
  },
}))

const ITEMS = [
  { key: 'logs', label: 'Logs' },
  { key: 'system', label: 'System' },
] as const

function Probe() {
  const loc = useLocation()
  const navType = useNavigationType()
  const navigate = useNavigate()
  const marker = (loc.state as Record<string, unknown> | null)?.[SUBNAV_PUSH_STATE]
  return (
    <>
      <div data-testid="probe">{loc.pathname + loc.search}|{navType}|{marker ? 'marked' : 'unmarked'}</div>
      {/* The platform back gesture / browser Back. */}
      <button type="button" data-testid="platform-back" onClick={() => navigate(-1)}>platform back</button>
    </>
  )
}

function renderDeveloperSystem(entries: string[]) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={entries} initialIndex={entries.length - 1}>
        <SettingsSubNav items={ITEMS} listLabel="Developer" backLabel="Developer" basePath="/settings">
          {active => (active === 'system' ? <SystemPage embedded /> : <div data-testid="pane">{active ?? 'none'}</div>)}
        </SettingsSubNav>
        <Probe />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

const probe = () => screen.getByTestId('probe').textContent
const planeTab = (label: string) => screen.getAllByRole('tab').find(t => t.textContent?.includes(label))!
const backBar = () => screen.getByRole('button', { name: /^Developer$/ })

async function pickPlane(label: string) {
  await act(async () => { pressMouse(planeTab(label)) })
}

describe('Settings > Developer > System keeps the drill-in Back after a plane flip', () => {
  afterEach(() => {
    mockWidth = 400
    mobile = true
    cleanup()
  })

  it('a plane flip keeps the push marker on the entry', async () => {
    renderDeveloperSystem(['/chat', '/settings/developer'])
    fireEvent.click(screen.getByRole('button', { name: /System/ }))
    expect(probe()).toBe('/settings/developer/system|PUSH|marked')

    await pickPlane('Performance')
    expect(probe()).toBe('/settings/developer/system?plane=performance|REPLACE|marked')

    // Back to Sessions deletes ?plane=; the marker must survive that write too.
    await pickPlane('Sessions')
    expect(probe()).toBe('/settings/developer/system|REPLACE|marked')
  })

  it('Back after a plane flip pops, so the next platform back leaves Settings', async () => {
    renderDeveloperSystem(['/chat', '/settings/developer'])
    fireEvent.click(screen.getByRole('button', { name: /System/ }))
    await pickPlane('Performance')

    fireEvent.click(backBar())
    // POP to the list entry the drill-in left, not a REPLACE twin of it.
    expect(probe()).toBe('/settings/developer|POP|unmarked')

    // What the person sees: one platform back from the Developer list leaves
    // Settings. With the twin it shows the same Developer list again.
    fireEvent.click(screen.getByTestId('platform-back'))
    expect(probe()).toBe('/chat|POP|unmarked')
  })

  it('opening Storage from the Disk pane keeps the push marker, so Back still pops', async () => {
    renderDeveloperSystem(['/chat', '/settings/developer'])
    fireEvent.click(screen.getByRole('button', { name: /System/ }))
    await pickPlane('Performance')
    fireEvent.click(await screen.findByRole('radio', { name: /^Disk/ }))
    fireEvent.click(await screen.findByRole('button', { name: /Session storage/ }))
    expect(probe()).toBe('/settings/developer/system?plane=performance&view=storage|REPLACE|marked')

    fireEvent.click(backBar())
    expect(probe()).toBe('/settings/developer|POP|unmarked')
  })

  it('Back with no plane flip pops as before', async () => {
    renderDeveloperSystem(['/chat', '/settings/developer'])
    fireEvent.click(screen.getByRole('button', { name: /System/ }))
    fireEvent.click(backBar())
    expect(probe()).toBe('/settings/developer|POP|unmarked')
  })

  it('a cold deep link (no marker) still replaces to the list after a plane flip', async () => {
    renderDeveloperSystem(['/settings/developer/system'])
    await pickPlane('Performance')
    expect(probe()).toBe('/settings/developer/system?plane=performance|REPLACE|unmarked')
    fireEvent.click(backBar())
    // SettingsSubNav's replace keeps the query string.
    expect(probe()).toBe('/settings/developer?plane=performance|REPLACE|unmarked')
  })

  it('the wide two-pane rail writes no marker, before or after a plane flip', async () => {
    mockWidth = 1200
    mobile = false
    renderDeveloperSystem(['/chat', '/settings/developer'])
    // The rail's own pick (an option in the two-pane listbox), not a deep link.
    fireEvent.click(screen.getByRole('option', { name: /System/ }))
    expect(probe()).toBe('/settings/developer/system|REPLACE|unmarked')
    await pickPlane('Performance')
    expect(probe()).toBe('/settings/developer/system?plane=performance|REPLACE|unmarked')
  })
})
