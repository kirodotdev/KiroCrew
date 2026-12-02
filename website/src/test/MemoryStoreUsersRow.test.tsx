import { beforeEach, describe, expect, it, vi } from 'vitest'
import { screen, waitFor, within } from '@testing-library/react'
import { renderHookWithProviders, renderWithProviders } from './helpers'
import { MemoryStoreSwitcher, MemoryStoreUsersRow, useStoreNameKey } from '../pages/overview/MemoryStoreCard'
import type { MemoryStoreSummary } from '../types'
import { i18nT } from '../i18n/t'

const { api, viewport } = vi.hoisted(() => ({ viewport: { mobile: false }, api: { memoryStores: vi.fn() } }))
vi.mock('../api/client', () => ({ api }))
vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => viewport.mobile }))

const base = { exists: true, lineage: 'crew', semantic_count: 0, episodic_count: 0, lessons_count: 0, facets_supported: true, backup_count: 0, newest_backup: null }
const STORES: MemoryStoreSummary[] = [
  { ...base, name: 'default', is_default: true, lineage: 'v1', memory_version: 1 },
  { ...base, name: 'member-reviewer', is_default: false, owner_member: 'reviewer', owner_display_name: 'Reviewer', memory_version: 2 },
  { ...base, name: 'team-notes', is_default: false, lineage: 'v1', memory_version: 1 },
  { ...base, name: 'member-reviewer-2', is_default: false, owner_member: 'reviewer-2', owner_display_name: 'Reviewer', memory_version: 2 },
]

function mount(store: string) {
  renderWithProviders(<>
    <MemoryStoreSwitcher store={store} onStoreChange={() => {}} />
    <MemoryStoreUsersRow store={store} />
  </>)
  return screen.getByTestId('memory-store-switcher')
}

beforeEach(() => {
  viewport.mobile = false
  api.memoryStores.mockReset()
  api.memoryStores.mockResolvedValue({ stores: STORES, active: 'default' })
})

describe('the store switcher line that says who uses a store', () => {
  it.each(['', 'member-reviewer'])('sits inside the switcher on a wide layout (%s)', async store => {
    const switcher = mount(store)
    expect(await within(switcher).findByTestId('memory-store-users')).toBeInTheDocument()
    expect(screen.queryByTestId('memory-store-users-row')).toBeNull()
  })

  it('draws Global memory\'s name and line in the pill as before, from their one merged key', async () => {
    const switcher = mount('')
    const users = await within(switcher).findByTestId('memory-store-users')
    const name = within(switcher).getByTestId('memory-store-name')
    expect(name).toHaveTextContent(i18nT('memoryPage.global_memory'))
    expect(name).toHaveClass('block', 'truncate', 'px-1')
    expect(users).toHaveTextContent(i18nT('memoryPage.global_users'))
    expect(users).toHaveClass('text-muted', 'truncate')
    expect(name.parentElement).toBe(users.parentElement)
  })

  it.each(['', 'member-reviewer'])('moves to its own row under the header on a phone (%s)', async store => {
    viewport.mobile = true
    const switcher = mount(store)
    const row = await screen.findByTestId('memory-store-users-row')
    expect(switcher).not.toContainElement(row)
    expect(within(switcher).queryByTestId('memory-store-users')).toBeNull()
    expect(row).not.toHaveClass('truncate')
    expect(screen.getByRole('combobox')).toHaveAttribute('aria-describedby', row.id)
  })

  it.each([false, true])('shows no line and leaves no row for a store with no owner (phone: %s)', async mobile => {
    viewport.mobile = mobile
    const switcher = mount('team-notes')
    await waitFor(() => expect(api.memoryStores).toHaveBeenCalled())
    await waitFor(() => expect(screen.getByRole('combobox')).not.toBeDisabled())
    expect(within(switcher).queryByTestId('memory-store-users')).toBeNull()
    expect(screen.queryByTestId('memory-store-users-row')).toBeNull()
    expect(screen.getByRole('combobox')).not.toHaveAttribute('aria-describedby')
  })
})

describe('two bots of one display name in the switcher', () => {
  it('shows the config key in the pill on a wide layout', async () => {
    const wide = mount('member-reviewer')
    expect(await within(wide).findByText('reviewer')).toBeInTheDocument()
  })

  it('leaves the key out of the pill on a phone', async () => {
    viewport.mobile = true
    const switcher = mount('member-reviewer')
    await screen.findByTestId('memory-store-users-row')
    expect(within(switcher).queryByText('reviewer')).toBeNull()
    expect(within(switcher).getByTestId('memory-store-name')).toHaveTextContent('Reviewer')
  })
})

describe('useStoreNameKey', () => {
  it('reads the whole listing, so a store the caller leaves out still counts as a duplicate', async () => {
    const { result } = renderHookWithProviders(() => useStoreNameKey())
    const reviewer = STORES[1]
    await waitFor(() => expect(result.current(reviewer)).toBe('reviewer'))
    expect(result.current(STORES[3])).toBe('reviewer-2')
    expect(result.current(STORES[0])).toBeUndefined()
    expect(result.current(STORES[2])).toBeUndefined()
  })
})

describe('a long name on a phone', () => {
  it('lets the name and the users row break anywhere instead of overflowing', async () => {
    viewport.mobile = true
    const switcher = mount('member-reviewer')
    expect(await screen.findByTestId('memory-store-users-row')).toHaveClass('[overflow-wrap:anywhere]')
    expect(within(switcher).getByTestId('memory-store-name')).toHaveClass('[overflow-wrap:anywhere]')
  })
})
