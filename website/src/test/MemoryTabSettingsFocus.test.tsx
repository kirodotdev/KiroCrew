/**
 * `?focus=settings` opens the global Memory view on its inner Settings tab, where
 * the Pinned memory switch sits, so the settings search entry for that switch lands
 * on a visible row it can highlight. No focus still opens Memories, and the other
 * focus values keep their tabs.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { fireEvent, screen, waitFor } from '@testing-library/react'
import { renderWithProviders } from './helpers'

const { api } = vi.hoisted(() => ({
  api: {
    lessons: vi.fn(),
    memoryPreferences: vi.fn(),
    memoryProjects: vi.fn(),
    memoryHistory: vi.fn(),
    memorySettings: vi.fn(),
    saveMemorySettings: vi.fn(),
    sessions: vi.fn(),
    memoryStores: vi.fn(),
    memoryRetired: vi.fn(),
    memoryBackups: vi.fn(),
    memoryCarve: vi.fn(),
    vectorContextPreview: vi.fn(),
  },
}))
vi.mock('../api/client', () => ({ api }))
vi.mock('../pages/overview/useVectorMemoryState', async importOriginal => ({
  ...await importOriginal<typeof import('../pages/overview/useVectorMemoryState')>(),
  useVectorMemoryState: () => ({ active: false, migrated: false, settled: true }),
}))
vi.mock('../pages/overview/EmbeddingModelCard', () => ({ default: () => <div /> }))
vi.mock('../pages/overview/memoryPage/MemoryList', () => ({ default: () => <div data-testid="memory-list" /> }))
vi.mock('../pages/overview/memoryPage/MemoryGraphPanel', () => ({ MemoryGraphPanel: () => <div data-testid="memory-graph" /> }))
vi.mock('../pages/overview/MemoryFailuresCard', () => ({ default: () => <div data-testid="memory-failures" /> }))
const { default: MemoryTab, MEMORY_FOCUS_SETTINGS } = await import('../pages/overview/MemoryTab')

beforeEach(() => {
  vi.clearAllMocks()
  api.lessons.mockResolvedValue({ lessons: [] })
  api.memoryPreferences.mockResolvedValue({ content: '' })
  api.memoryProjects.mockResolvedValue({ content: '' })
  api.memoryHistory.mockResolvedValue({ content: '' })
  // Reset first: a test's one-shot re-read answer must not reach the next test.
  api.memorySettings.mockReset()
  api.memorySettings.mockResolvedValue({ history_idle_hours: 3, history_max_days: 90, migrated: false, pinned_memory: 'off' })
  api.saveMemorySettings.mockResolvedValue({ ok: true })
  api.sessions.mockResolvedValue({ sessions: [] })
  api.memoryStores.mockResolvedValue({ stores: [{ name: 'default', is_default: true, lineage: 'v1', exists: true }] })
  api.memoryRetired.mockResolvedValue({ retired: [] })
  api.memoryBackups.mockResolvedValue({ backups: [] })
  api.memoryCarve.mockResolvedValue({ counts: {} })
  api.vectorContextPreview.mockResolvedValue({ session_start: { parts: [] } })
})

function selectedTab() {
  return screen.getByRole('tab', { selected: true }).textContent
}

/** The Pinned memory row, by the anchor the settings search highlights. */
function pinnedRow() {
  return document.querySelector<HTMLElement>('[data-setting-key="memory.pinned_memory"]')
}

describe('?focus=settings', () => {
  it('opens the inner Settings tab with the Pinned memory row shown and anchored', async () => {
    expect(MEMORY_FOCUS_SETTINGS).toBe('settings')
    renderWithProviders(<MemoryTab refreshTrigger={0} focus="settings" />)
    await waitFor(() => expect(pinnedRow()).not.toBeNull())
    expect(selectedTab()).toBe('Settings')
    const row = pinnedRow()!
    expect(row).toBeVisible()
    expect(row.getAttribute('data-setting-label')).toBe('Pinned memory')
    expect(screen.getByRole('switch', { name: 'Pinned memory' })).toBeVisible()
  })

  it('still opens Memories when the link names no focus', async () => {
    renderWithProviders(<MemoryTab refreshTrigger={0} />)
    await waitFor(() => expect(pinnedRow()).not.toBeNull())
    expect(selectedTab()).toBe('Memories')
    expect(pinnedRow()).not.toBeVisible()
  })

  it.each([
    ['failures', 'Failures'],
    ['graph', 'Graph'],
    ['lessons', 'Memories'],
    ['no-such-focus', 'Memories'],
  ])('keeps ?focus=%s on its own tab', async (focus, tab) => {
    renderWithProviders(<MemoryTab refreshTrigger={0} focus={focus} />)
    await waitFor(() => expect(selectedTab()).toBe(tab))
  })
})

describe('Pinned memory switch', () => {
  it.each([
    // A half-read config: the save lands, the runtime still reads off.
    ['off', false],
    ['enforce', true],
  ])('shows the re-read mode %s after a save, not the value it asked for', async (reread, checked) => {
    renderWithProviders(<MemoryTab refreshTrigger={0} focus="settings" />)
    const toggle = await screen.findByRole('switch', { name: 'Pinned memory' })
    expect(toggle).toHaveAttribute('aria-checked', 'false')
    api.memorySettings.mockResolvedValueOnce({ history_idle_hours: 3, history_max_days: 90, migrated: false, pinned_memory: reread })
    fireEvent.click(toggle)
    await waitFor(() => expect(api.saveMemorySettings).toHaveBeenCalledWith({ pinned_memory: 'enforce' }))
    await waitFor(() => expect(api.memorySettings).toHaveBeenCalledTimes(2))
    await waitFor(() => expect(screen.getByRole('switch', { name: 'Pinned memory' })).toHaveAttribute('aria-checked', String(checked)))
  })
})
