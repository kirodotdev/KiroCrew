import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { renderHookWithProviders, renderWithProviders } from './helpers'
import { MemoryStoreSwitcher, MemoryStoreUsersRow, storeDisplayName, storeUsersLine, useStoreNameKey } from '../pages/overview/MemoryStoreCard'
import type { MemoryStoreSummary } from '../types'
import { i18nT } from '../i18n/t'

const { api, viewport } = vi.hoisted(() => ({ viewport: { mobile: false, touch: false }, api: { memoryStores: vi.fn() } }))
vi.mock('../api/client', () => ({ api }))
vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => viewport.mobile }))
vi.mock('../hooks/useIsTouchDevice', () => ({ useIsTouchDevice: () => viewport.touch }))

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
  viewport.touch = false
  api.memoryStores.mockReset()
  api.memoryStores.mockResolvedValue({ stores: STORES, active: 'default' })
})

// A pair whose rows read the same: a bot named by its key beside a store with
// no owner declared under that name.
const notesBot: MemoryStoreSummary = { ...base, name: 'member-notes', is_default: false, owner_member: 'notes', owner_display_name: '', memory_version: 2 }
const notesDeclared: MemoryStoreSummary = { ...base, name: 'notes', is_default: false, lineage: 'v1', memory_version: 1 }
const firstBot: MemoryStoreSummary = { ...base, name: 'member-mate', is_default: false, owner_member: 'mate', owner_display_name: '', memory_version: 2 }

const VIEWPORTS = [[false, false], [false, true], [true, false], [true, true]] as const

/** Wait until the selected store has loaded into the pill, so a missing line is not a missing listing. */
async function settled(switcher: HTMLElement, summary: MemoryStoreSummary) {
  await waitFor(() => expect(within(switcher).getByTestId('memory-store-name')).toHaveTextContent(storeDisplayName(summary)))
}

describe('the closed store switcher', () => {
  describe.each(VIEWPORTS)('phone: %s, touch: %s', (mobile, touch) => {
    beforeEach(() => {
      viewport.mobile = mobile
      viewport.touch = touch
      api.memoryStores.mockResolvedValue({ stores: [...STORES, firstBot], active: 'default' })
    })

    it.each([
      ['Global memory', '', STORES[0]],
      ['a bot\'s store', 'member-reviewer', STORES[1]],
      ['the first bot\'s store', 'member-mate', firstBot],
      ['a store with no owner', 'team-notes', STORES[2]],
    ])('names %s and says nothing about who uses it', async (_case, store, summary) => {
      const switcher = mount(store)
      await settled(switcher, summary)
      expect(within(switcher).queryByTestId('memory-store-users')).toBeNull()
      expect(screen.queryByTestId('memory-store-users-row')).toBeNull()
      expect(screen.getByRole('combobox')).not.toHaveAttribute('aria-describedby')
      expect(screen.getByRole('combobox')).toHaveAttribute('title', storeDisplayName(summary))
    })

    it('says who uses the selected store when its row reads like another, and is described by it', async () => {
      api.memoryStores.mockResolvedValue({ stores: [STORES[0], notesBot, notesDeclared], active: 'default' })
      const switcher = mount('member-notes')
      await settled(switcher, notesBot)
      const line = mobile ? await screen.findByTestId('memory-store-users-row') : within(switcher).getByTestId('memory-store-users')
      expect(line.textContent).toBe(storeUsersLine(notesBot))
      if (mobile) expect(switcher).not.toContainElement(line)
      expect(mobile ? within(switcher).queryByTestId('memory-store-users') : screen.queryByTestId('memory-store-users-row')).toBeNull()
      expect(line.id).not.toBe('')
      expect(screen.getByRole('combobox')).toHaveAttribute('aria-describedby', line.id)
    })

    it('leaves the other store of that pair without a line, since it has none to give', async () => {
      api.memoryStores.mockResolvedValue({ stores: [STORES[0], notesBot, notesDeclared], active: 'default' })
      const switcher = mount('notes')
      await settled(switcher, notesDeclared)
      expect(within(switcher).queryByTestId('memory-store-users')).toBeNull()
      expect(screen.queryByTestId('memory-store-users-row')).toBeNull()
      expect(screen.getByRole('combobox')).not.toHaveAttribute('aria-describedby')
    })
  })

  it.each([false, true])('describes the switcher by the line when the selected bot reads like Global memory but for spacing (phone: %s)', async mobile => {
    viewport.mobile = mobile
    const spaced: MemoryStoreSummary = { ...base, name: 'member-spaced', is_default: false, owner_member: 'spaced', owner_display_name: i18nT('memoryPage.global_memory').replace(' ', '  '), memory_version: 2 }
    api.memoryStores.mockResolvedValue({ stores: [STORES[0], spaced], active: 'default' })
    const switcher = mount('member-spaced')
    const line = mobile ? await screen.findByTestId('memory-store-users-row') : await within(switcher).findByTestId('memory-store-users')
    expect(line.textContent).toBe(storeUsersLine(spaced))
    expect(screen.getByRole('combobox')).toHaveAttribute('aria-describedby', line.id)
    // Read once: the line is the description, not part of the control's own text.
    expect(line).toHaveAttribute('aria-hidden', 'true')
  })

  it('gives Global memory no line beside a bot named like it but for spacing, and keeps the bot\'s', async () => {
    const spaced: MemoryStoreSummary = { ...base, name: 'member-spaced', is_default: false, owner_member: 'spaced', owner_display_name: i18nT('memoryPage.global_memory').replace(' ', '  '), memory_version: 2 }
    api.memoryStores.mockResolvedValue({ stores: [STORES[0], spaced], active: 'default' })
    mount('')
    await waitFor(() => expect(screen.getByRole('combobox')).not.toBeDisabled())
    expect(screen.queryByTestId('memory-store-users')).toBeNull()
    expect(screen.getByRole('combobox')).not.toHaveAttribute('aria-describedby')
    fireEvent.click(screen.getByRole('combobox'))
    const options = await screen.findAllByRole('option')
    expect(options.map(o => o.querySelector('[data-option-subline]')?.textContent)).toEqual([undefined, storeUsersLine(spaced)])
  })

  it('draws the line of a same-reading store as a muted span beside the name in the desktop pill', async () => {
    api.memoryStores.mockResolvedValue({ stores: [STORES[0], notesBot, notesDeclared], active: 'default' })
    const switcher = mount('member-notes')
    const users = await within(switcher).findByTestId('memory-store-users')
    const name = within(switcher).getByTestId('memory-store-name')
    expect(name).toHaveClass('block', 'truncate', 'px-1')
    expect(users).toHaveClass('text-muted', 'truncate')
    expect(name.parentElement).toBe(users.parentElement)
  })

  it('lets the phone row break anywhere instead of overflowing', async () => {
    viewport.mobile = true
    api.memoryStores.mockResolvedValue({ stores: [STORES[0], notesBot, notesDeclared], active: 'default' })
    mount('member-notes')
    const row = await screen.findByTestId('memory-store-users-row')
    expect(row).toHaveClass('[overflow-wrap:anywhere]')
    expect(row).not.toHaveClass('truncate')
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
    await settled(switcher, STORES[1])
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
  it('lets the name break anywhere instead of overflowing', async () => {
    viewport.mobile = true
    const switcher = mount('member-reviewer')
    await settled(switcher, STORES[1])
    expect(within(switcher).getByTestId('memory-store-name')).toHaveClass('[overflow-wrap:anywhere]')
  })
})

describe('the open store list', () => {
  /** What a row must read: the store's name as the data gives it (the bot's
   *  display name, the global store's name, a declared name), plus the bot's
   *  key where another row shows the same name. Nothing about who uses it. */
  const NAMES = [i18nT('memoryPage.global_memory'), 'Reviewer reviewer', 'team-notes', 'Reviewer reviewer-2']

  it('names each store and nothing else in the pointer list', async () => {
    mount('')
    await waitFor(() => expect(screen.getByRole('combobox')).not.toBeDisabled())
    fireEvent.click(screen.getByRole('combobox'))
    const options = await screen.findAllByRole('option')
    expect(options.map(o => o.textContent)).toEqual(NAMES)
    for (const option of options) expect(option.querySelector('[data-option-subline]')).toBeNull()
  })

  it('names each store and nothing else in the native list', async () => {
    viewport.touch = true
    mount('')
    await waitFor(() => expect(screen.getByRole('combobox')).not.toBeDisabled())
    const options = within(screen.getByRole('combobox')).getAllByRole('option')
    expect(options.map(o => o.textContent)).toEqual(NAMES)
  })

  const bot: MemoryStoreSummary = { ...base, name: 'member-notes', is_default: false, owner_member: 'notes', owner_display_name: '', memory_version: 2 }
  const declared: MemoryStoreSummary = { ...base, name: 'notes', is_default: false, lineage: 'v1', memory_version: 1 }
  // Two bots named Ops read "Ops west" and "Ops east"; a third is named "Ops west".
  const ops = (key: string, display: string): MemoryStoreSummary => ({ ...base, name: `member-${key}`, is_default: false, owner_member: key, owner_display_name: display, memory_version: 2 })
  const west = ops('west', 'Ops'), east = ops('east', 'Ops'), third = ops('third', 'Ops west')

  it.each([
    ['a bot named by its key beside a declared store of that name', [bot, declared], [storeUsersLine(bot), undefined]],
    ['a bot named like another bot\'s name and key', [west, east, third], [storeUsersLine(west), undefined, storeUsersLine(third)]],
    // Same name, but one row carries a key: the two already read differently.
    ['a keyed row beside a keyless row of its name', [ops('other', 'notes'), declared], [undefined, undefined]],
    // The list draws a run of spaces as one, so these two bots read the same.
    ['two bots whose names differ only in spacing', [ops('one', 'Night  Shift'), ops('two', 'Night Shift')], [storeUsersLine(ops('one', 'Night  Shift')), storeUsersLine(ops('two', 'Night Shift'))]],
  ])('keeps the users line only on rows that read like another row: %s', async (_case, stores, lines) => {
    api.memoryStores.mockResolvedValue({ stores: [STORES[0], ...stores], active: 'default' })
    mount('')
    await waitFor(() => expect(screen.getByRole('combobox')).not.toBeDisabled())
    fireEvent.click(screen.getByRole('combobox'))
    const options = await screen.findAllByRole('option')
    expect(options.map(o => o.querySelector('[data-option-subline]')?.textContent)).toEqual([undefined, ...lines])
  })

  it.each([
    ['a bot named by its key beside a declared store of that name', [bot, declared]],
    ['a bot named like another bot\'s name and key', [west, east, third]],
  ])('reads every row differently in the native list too: %s', async (_case, stores) => {
    viewport.touch = true
    api.memoryStores.mockResolvedValue({ stores: [STORES[0], ...stores], active: 'default' })
    mount('')
    await waitFor(() => expect(screen.getByRole('combobox')).not.toBeDisabled())
    const texts = within(screen.getByRole('combobox')).getAllByRole('option').map(o => o.textContent)
    expect(new Set(texts).size).toBe(texts.length)
    // Each row that reads like another carries its own line, and no other row does.
    const names = [storeDisplayName(STORES[0]), ...stores.map(s => [storeDisplayName(s), s === west || s === east ? s.owner_member : undefined].filter(Boolean).join(' '))]
    const clash = (i: number) => names.some((n, j) => j !== i && n === names[i])
    texts.forEach((text, i) => {
      const line = i > 0 && clash(i) ? storeUsersLine(stores[i - 1]) : undefined
      expect(text).toBe(line ? `${names[i]} — ${line}` : names[i])
    })
  })
})
