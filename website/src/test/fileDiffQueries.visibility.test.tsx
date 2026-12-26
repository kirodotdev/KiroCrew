/**
 * `useFileDiffSummary`: which views let the shared summary poll ask the gateway.
 *
 * Two views of one file (its ordinary tab and its working-tree diff tab) share
 * one query and one in-flight poll. The poll must ask while ANY of them is on
 * screen, and wait while none is, whichever view started it.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, render } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

const seen = vi.hoisted(() => ({ visible: [] as Array<() => boolean> }))

vi.mock('../api/fileDiff', async importOriginal => ({
  ...(await importOriginal<Record<string, unknown>>()),
  // Records the poll's visibility callback and never settles, so the query stays in flight.
  pollFileDiffSummary: (_params: unknown, options: { visible?: () => boolean }) => {
    if (options.visible) seen.visible.push(options.visible)
    return new Promise(() => {})
  },
}))

const { useFileDiffSummary } = await import('../components/largeDiff/fileDiffQueries')

const PARAMS = { path: '/repo/big.ts', base: 'head' as const }

function View({ visible, path = PARAMS.path }: { visible: boolean; path?: string }) {
  useFileDiffSummary({ ...PARAMS, path }, true, visible)
  return null
}

function mount(views: Array<{ visible: boolean; path?: string }>) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const tree = (list: typeof views) => (
    <QueryClientProvider client={qc}>
      {list.map((v, i) => <View key={i} {...v} />)}
    </QueryClientProvider>
  )
  const utils = render(tree(views))
  return { ...utils, set: (list: typeof views) => act(() => { utils.rerender(tree(list)) }) }
}

beforeEach(() => { seen.visible.length = 0 })

describe('useFileDiffSummary visibility', () => {
  it('lets the poll ask while its own view is on screen', () => {
    mount([{ visible: true }])
    expect(seen.visible).toHaveLength(1)
    expect(seen.visible[0]()).toBe(true)
  })

  it('waits while the only view is hidden, and asks again when it comes back', () => {
    const { set } = mount([{ visible: false }])
    expect(seen.visible[0]()).toBe(false)
    set([{ visible: true }])
    expect(seen.visible[0]()).toBe(true)
    set([{ visible: false }])
    expect(seen.visible[0]()).toBe(false)
  })

  it('keeps asking for a hidden view that started the poll while another view of the file is visible', () => {
    // The ordinary tab starts the poll, then the working-tree diff tab opens and
    // the first one is hidden: the shared poll must serve the visible one.
    const { set } = mount([{ visible: true }])
    const poll = seen.visible[0]
    set([{ visible: false }, { visible: true }])
    expect(poll()).toBe(true)
    set([{ visible: false }, { visible: false }])
    expect(poll()).toBe(false)
  })

  it('does not count a visible view of another file', () => {
    const { set } = mount([{ visible: false }])
    set([{ visible: false }, { visible: true, path: '/repo/other.ts' }])
    expect(seen.visible[0]()).toBe(false)
  })

  it('counts a view that unmounts out of the visible ones', () => {
    const { set } = mount([{ visible: true }, { visible: false }])
    expect(seen.visible[0]()).toBe(true)
    set([{ visible: false }])
    expect(seen.visible[0]()).toBe(false)
  })
})
