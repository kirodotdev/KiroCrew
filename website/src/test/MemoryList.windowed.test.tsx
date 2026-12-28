import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { forwardRef, useImperativeHandle } from 'react'
import { renderWithProviders } from './helpers'

/**
 * With a scrolling container around it, the memory list windows its rows
 * (react-virtuoso): the list hands the rows, the divider and the footer to it as
 * one flat list, and each item stays the row's own <li> inside the page's <ul>.
 */
const { api, seen } = vi.hoisted(() => ({
  api: { memoryRecords: vi.fn(), memoryStores: vi.fn(), memoryRecordHistory: vi.fn() },
  seen: { scrollParent: null as HTMLElement | null, count: 0, scrolledTo: [] as number[], endReached: undefined as undefined | (() => void) },
}))
vi.mock('../api/client', () => ({ api }))
// While `deferred.freeze` is set, the list's useDeferredValue keeps returning the answer
// it held when the freeze began, the way React shows the last answer until a background pass.
const deferred = vi.hoisted(() => ({ freeze: false, held: undefined as unknown }))
vi.mock('react', async importOriginal => {
  const actual = await importOriginal<typeof import('react')>()
  return {
    ...actual,
    useDeferredValue: <T,>(value: T): T => {
      // Only the list's own answer (`{ rows, searching, ... }`) is held.
      if (!(value && typeof value === 'object' && 'rows' in value && 'searching' in value)) return value
      if (!deferred.freeze) deferred.held = value
      return (deferred.freeze ? deferred.held : value) as T
    },
  }
})
// The test DOM has no layout, so Virtuoso itself would render no rows: this
// stand-in renders every item through the list's own List and Item components.
vi.mock('react-virtuoso', () => ({
  Virtuoso: forwardRef(function Virtuoso({ data, itemContent, components, context, customScrollParent, endReached }: {
    endReached?: () => void
    data: unknown[]; itemContent: (i: number, d: unknown) => React.ReactNode; context: unknown; customScrollParent: HTMLElement
    components: { List: React.ComponentType<{ children: React.ReactNode; context: unknown }>; Item: React.ComponentType<Record<string, unknown>> }
  }, ref) {
    useImperativeHandle(ref, () => ({ scrollToIndex: ({ index }: { index: number }) => { seen.scrolledTo.push(index) } }))
    seen.scrollParent = customScrollParent
    seen.endReached = endReached
    seen.count = data.length
    const { List, Item } = components
    return <List context={context}>{data.map((item, i) => <Item key={i} data-index={i} data-item-index={i} data-known-size={0} style={ITEM_STYLE} item={item} context={context}>{itemContent(i, item)}</Item>)}</List>
  }),
}))
// The style react-virtuoso gives every item.
const ITEM_STYLE = { overflowAnchor: 'none' }
const { default: MemoryList } = await import('../pages/overview/memoryPage/MemoryList')

const row = (i: number, importance?: number) => ({ kind: 'fact', id: `fact.${i}`, key: `fact.${i}`, value_json: JSON.stringify(`Value ${i}`), text: '', importance, source: 'user_explicit', updated_at: '2026-11-20T10:00:00Z', created_at: '2026-11-01T10:00:00Z', revision: 'a'.repeat(64) })

const ancestorStyle = window.getComputedStyle
beforeEach(() => {
  vi.clearAllMocks()
  seen.scrolledTo = []
  deferred.freeze = false
  sessionStorage.clear()
  api.memoryStores.mockResolvedValue({ stores: [], active: 'default' })
  api.memoryRecordHistory.mockResolvedValue({ entries: [], has_more: false, current_revision: 1 })
  // The element marked as the page scroller scrolls and has a height.
  vi.spyOn(window, 'getComputedStyle').mockImplementation((el: Element) => {
    const style = ancestorStyle(el)
    return (el as HTMLElement).dataset?.scroller ? { ...style, overflowY: 'auto' } as CSSStyleDeclaration : style
  })
  vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockImplementation(function (this: HTMLElement) { return this.dataset.scroller ? 800 : 0 })
})
afterEach(() => { vi.restoreAllMocks() })

describe('the windowed memory list', () => {
  it('windows the rows inside the page scroller and keeps the divider in its place', async () => {
    api.memoryRecords.mockResolvedValue({ entries: [row(1, 0.9), row(2, 0.8), row(3)], total: 3, has_more: false, facets: {} })
    sessionStorage.setItem('kirocrew:memory-page-view:member-x', JSON.stringify({ q: '', kind: 'all', sort: 'confidence', order: 'desc', filters: {}, mode: 'words' }))
    renderWithProviders(<div data-scroller="1"><MemoryList store="member-x" storeName="x" privateMemory selecting={false} onSelectingChange={() => {}} /></div>)
    const list = await screen.findByRole('list', { name: 'Memories' })
    await within(list).findByText('Value 3')
    expect(seen.scrollParent).toBe(document.querySelector('[data-scroller]'))
    const items = list.querySelectorAll(':scope > li')
    // Three rows plus the divider before the first row without a score.
    expect(seen.count).toBe(4)
    expect(items).toHaveLength(4)
    expect(items[2]).toHaveAttribute('data-index', '2')
    expect(items[2].textContent).toMatch(/No confidence/i)
    expect(within(items[3] as HTMLElement).getByText('Value 3')).toBeInTheDocument()
  })

  it('is no live region, so rows entering the window as it scrolls are not read out', async () => {
    api.memoryRecords.mockResolvedValue({ entries: [row(1)], total: 1, has_more: false, facets: {} })
    renderWithProviders(<div data-scroller="1"><MemoryList store="member-x" storeName="x" privateMemory selecting={false} onSelectingChange={() => {}} /></div>)
    const list = await screen.findByRole('list', { name: 'Memories' })
    await within(list).findByText('Value 1')
    expect(list).not.toHaveAttribute('aria-live')
  })

  it('keeps the style the windowed list gives each row beside the row\'s own columns', async () => {
    api.memoryRecords.mockResolvedValue({ entries: [row(1)], total: 1, has_more: false, facets: {} })
    renderWithProviders(<div data-scroller="1"><MemoryList store="member-x" storeName="x" privateMemory selecting={false} onSelectingChange={() => {}} /></div>)
    const list = await screen.findByRole('list', { name: 'Memories' })
    const item = (await within(list).findByText('Value 1')).closest('li') as HTMLElement
    // Without it the browser anchors scrolling on a row the list re-measures, and the list jumps.
    expect(item.style.getPropertyValue('overflow-anchor')).toBe('none')
    expect(item.style.gridTemplateColumns).not.toBe('')
  })

  it('puts the Strength divider before the first row that does not fade', async () => {
    const decay = { strength: 0.4, start: 0.85, rate: 0.03, rate_tag: null, days_old: 20, days_to_line: 10, state: 'fading' }
    const episode = { ...row(1), kind: 'episode', id: 'ep.1', text: 'Value 1', decay }
    api.memoryRecords.mockResolvedValue({ entries: [episode, row(2)], total: 2, has_more: false, facets: {}, decay: { fade_line: 0.26, importance: 0.5, start: 0.85, rates: [] } })
    sessionStorage.setItem('kirocrew:memory-page-view:member-x', JSON.stringify({ q: '', kind: 'all', sort: 'strength', order: 'desc', filters: {}, mode: 'words' }))
    renderWithProviders(<div data-scroller="1"><MemoryList store="member-x" storeName="x" privateMemory selecting={false} onSelectingChange={() => {}} /></div>)
    const list = await screen.findByRole('list', { name: 'Memories' })
    await within(list).findByText('Value 2')
    const items = list.querySelectorAll(':scope > li')
    expect(items).toHaveLength(3)
    expect(items[1].textContent).toBe("Facts and lessons don't fade · newest first")
    expect(within(items[2] as HTMLElement).getByText('Value 2')).toBeInTheDocument()
  })

  it('lands a graph pick on its row: the list narrows to it and scrolls the row into view', async () => {
    api.memoryRecords.mockResolvedValue({ entries: [row(1), row(2), row(3)], total: 3, has_more: false, facets: {} })
    const jump = { refs: ['fact:fact.1', 'fact:fact.2', 'fact:fact.3'], open: { kind: 'fact' as const, id: 'fact.3' }, seq: 1 }
    renderWithProviders(<div data-scroller="1"><MemoryList jump={jump} store="member-x" storeName="x" privateMemory selecting={false} onSelectingChange={() => {}} /></div>)
    const list = await screen.findByRole('list', { name: 'Memories' })
    await within(list).findByText('Value 3')
    const asked = api.memoryRecords.mock.calls.at(-1)!
    expect(asked[1].filters).toEqual({ ref: jump.refs })
    expect(list.querySelector('[data-memory-focus]')?.textContent).toMatch(/Value 3/)
    expect(seen.scrolledTo).toEqual([2])
  })

  it('mounts a cached list straight into the window, never every row first', async () => {
    api.memoryRecords.mockResolvedValue({ entries: [row(1), row(2), row(3)], total: 3, has_more: false, facets: {} })
    const page = (store: string) => <div data-scroller="1"><MemoryList store={store} storeName="x" privateMemory selecting={false} onSelectingChange={() => {}} /></div>
    const view = renderWithProviders(page('member-x'))
    await screen.findByText('Value 3')
    // Leave the list (switching stores remounts it), then come back to the cached answer.
    view.rerender(<div />)
    expect(screen.queryByText('Value 3')).toBeNull()
    // A row that mounts and is then thrown away while the cached store comes back.
    let discarded = 0
    const observer = new MutationObserver(changes => changes.forEach(change => change.removedNodes.forEach(node => {
      if (node instanceof HTMLElement) discarded += [...(node.matches('li') ? [node] : []), ...node.querySelectorAll('li')].filter(li => /Value \d/.test(li.textContent ?? '')).length
    })))
    observer.observe(document.body, { childList: true, subtree: true })
    view.rerender(page('member-x'))
    await screen.findByText('Value 1')
    observer.disconnect()
    expect(discarded).toBe(0)
  })

  it('scrolls a graph pick to its place in the new answer, not to its place in the list on screen', async () => {
    api.memoryRecords.mockResolvedValue({ entries: [row(1), row(2), row(3)], total: 3, has_more: false, facets: {} })
    const page = (jump?: { refs: string[]; open: { kind: 'fact'; id: string }; seq: number }) => <div data-scroller="1"><MemoryList jump={jump} store="member-x" storeName="x" privateMemory selecting={false} onSelectingChange={() => {}} /></div>
    const view = renderWithProviders(page())
    const list = await screen.findByRole('list', { name: 'Memories' })
    await within(list).findByText('Value 3')
    // The pick's answer puts the record first; on screen it is third.
    api.memoryRecords.mockResolvedValue({ entries: [row(3), row(1)], total: 2, has_more: false, facets: {} })
    view.rerender(page({ refs: ['fact:fact.3', 'fact:fact.1'], open: { kind: 'fact', id: 'fact.3' }, seq: 1 }))
    await waitFor(() => expect(document.querySelector('[data-memory-focus]')?.textContent).toMatch(/Value 3/))
    await waitFor(() => expect(seen.scrolledTo).toEqual([0]))
  })

  it('selects the page on screen, not rows that have not been shown yet', async () => {
    const page = (from: number, n: number, more: boolean) => ({ entries: Array.from({ length: n }, (_, i) => row(from + i)), total: 65, has_more: more, facets: {} })
    let nextPage = false
    api.memoryRecords.mockImplementation((_store: string, _query: unknown, offset: number) => {
      if (offset) nextPage = true
      return Promise.resolve(offset ? page(51, 15, false) : page(1, 50, true))
    })
    renderWithProviders(<div data-scroller="1"><MemoryList store="member-x" storeName="x" privateMemory selecting onSelectingChange={() => {}} /></div>)
    const list = await screen.findByRole('list', { name: 'Memories' })
    await within(list).findByText('Value 50')
    // The next page lands, but the list on screen still shows the first 50.
    deferred.freeze = true
    seen.endReached!()
    await waitFor(() => expect(nextPage).toBe(true))
    await act(async () => {})
    expect(within(list).queryByText('Value 51')).toBeNull()
    fireEvent.click(screen.getByRole('checkbox', { name: 'Select this page' }))
    expect(await screen.findByText('Selected: 50')).toBeInTheDocument()
  })

  it('loads the next page when the windowed list reaches its end, not before', async () => {
    const page = (from: number, n: number, more: boolean) => ({ entries: Array.from({ length: n }, (_, i) => row(from + i)), total: 65, has_more: more, facets: {} })
    api.memoryRecords.mockImplementation((_store: string, _query: unknown, offset: number) => Promise.resolve(offset ? page(51, 15, false) : page(1, 50, true)))
    renderWithProviders(<div data-scroller="1"><MemoryList store="member-x" storeName="x" privateMemory selecting={false} onSelectingChange={() => {}} /></div>)
    const list = await screen.findByRole('list', { name: 'Memories' })
    await within(list).findByText('Value 50')
    expect(screen.getByText('1–50 of 65')).toBeInTheDocument()
    expect(api.memoryRecords.mock.calls.filter(call => call[2] === 50)).toHaveLength(0)
    seen.endReached!()
    expect(await screen.findByText('1–65 of 65')).toBeInTheDocument()
  })
})
