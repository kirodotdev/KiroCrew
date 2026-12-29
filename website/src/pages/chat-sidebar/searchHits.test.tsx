/**
 * The search lane's pieces at their interfaces: what one search reply keeps, which
 * lane an active query draws, and what a row's tail shows with and without a snippet.
 */
import type { ReactNode } from 'react'
import { describe, it, expect } from 'vitest'
import { render } from '@testing-library/react'
import { sessionSemanticCoverage, sidebarSearchHits } from './search'
import { renderedLane } from './lanes'
import { makeSidebarSearchView, SearchHitTail, SearchResultsHeader, SidebarSearchContext } from './searchHits'
import type { Slot } from './types'

const local = (key: string): Slot => ({ key, title: key, running: false }) as Slot
const peer = (key: string): Slot => ({ key, title: key, running: false, peer_id: 'inst-a', row_identity: `inst-a:${key}` }) as Slot

describe('sidebarSearchHits', () => {
  it('keeps the rank and the trimmed snippet per local key, first hit winning', () => {
    const hits = sidebarSearchHits([
      { key: 'dashboard_a', snippet: '  …the memory store…  ' },
      { key: 'b' },
      { key: 'a', snippet: 'a weaker duplicate' },
      { key: 'c', snippet: '   ' },
    ], null)
    expect([...hits.ranks]).toEqual([['a', 0], ['b', 1], ['c', 3]])
    expect([...hits.snippets]).toEqual([['a', '…the memory store…']])
  })

  it('keeps the spans of a snippet the trim left as it was sent, and none for one it changed', () => {
    const hits = sidebarSearchHits([
      { key: 'a', snippet: 'the memory store', marks: [[4, 10]] },
      { key: 'b', snippet: '  padded memory', marks: [[9, 15]] },
      { key: 'c', snippet: 'no spans' },
    ], null)
    expect([...hits.marks]).toEqual([['a', [[4, 10]]]])
  })

  it('marks the local keys the search found by meaning, and keeps the coverage', () => {
    const semantic = { complete: false } as const
    const hits = sidebarSearchHits([
      { key: 'dashboard_a', snippet: 'a passage', match: 'meaning' },
      { key: 'b', snippet: 'the query', match: 'text' },
      { key: 'c' },
      { key: 'd', match: 'meaning', instance_id: 'inst-a' },
    ], null, semantic)
    expect([...hits.related]).toEqual(['a'])
    expect(hits.semantic).toBe(semantic)
    expect(sidebarSearchHits([], null).semantic).toBeNull()
  })

  it('drops a remote row, whose key names a session on another gateway', () => {
    const hits = sidebarSearchHits([{ key: 'a', snippet: 'peer text', instance_id: 'inst-a' }], null)
    expect(hits.ranks.size).toBe(0)
    expect(hits.snippets.size).toBe(0)
  })
})

describe('sessionSemanticCoverage', () => {
  it.each([
    [{ semantic: { complete: true } }],
    [{ semantic: { complete: 'false' } }],
    [{ semantic: { indexed: 3, eligible: 4 } }],
    [{ semantic: {} }],
    [{ semantic: null }],
    [null],
  ])('rejects %j', (d) => {
    expect(sessionSemanticCoverage(d)).toBeNull()
  })

  it('reads an incomplete index, local or not, and keeps no other field', () => {
    expect(sessionSemanticCoverage({ semantic: { complete: false } })).toEqual({ complete: false })
    expect(sessionSemanticCoverage({ semantic: { complete: false, scope: 'local', indexed: 3 } })).toEqual({ complete: false })
  })
})

describe('renderedLane while searching', () => {
  const base = { boardColumns: 0, folders: 2, lineageAvailable: true }
  it('draws the flat lane in place of the folder tree', () => {
    expect(renderedLane({ ...base, lane: 'tree', searching: true })).toBe('flat')
    expect(renderedLane({ ...base, folders: 0, lane: 'tree', searching: true })).toBe('flat')
    // A conductor preference with no edges falls to the tree, so it searches flat too.
    expect(renderedLane({ ...base, lineageAvailable: false, lane: 'conductor', searching: true })).toBe('flat')
  })
  it('keeps the conductor lane (which flattens itself), the board, and every lane once cleared', () => {
    expect(renderedLane({ ...base, lane: 'conductor', searching: true })).toBe('conductor')
    expect(renderedLane({ ...base, boardColumns: 1, lane: 'tree', searching: true })).toBe('board')
    expect(renderedLane({ ...base, lane: 'tree', searching: false })).toBe('tree')
    expect(renderedLane({ ...base, lane: 'conductor' })).toBe('conductor')
  })
})

describe('makeSidebarSearchView', () => {
  it('never hands a peer row the snippet or folder of a local key it collides with', () => {
    const view = makeSidebarSearchView(' mem ', new Map([['k', 'memory']]), { k: 'f1' }, new Map([['f1', 'Writing']]))
    expect(view.query).toBe('mem')
    expect(view.snippetOf(local('k'))).toBe('memory')
    expect(view.folderLabelOf(local('k'))).toBe('Writing')
    expect(view.snippetOf(peer('k'))).toBeUndefined()
    expect(view.folderLabelOf(peer('k'))).toBeUndefined()
  })
})

describe('SearchHitTail', () => {
  const preview = <div data-testid="preview">last message</div>
  const state = <div data-testid="state">Needs approval</div>
  const dot = <span data-testid="dot" />
  const view = makeSidebarSearchView('memory', new Map([['k', '…the memory store…']]), {}, new Map())
  const tail = (slot: Slot, t: ReactNode, v = view) => render(
    <SidebarSearchContext.Provider value={v}>
      <SearchHitTail slot={slot} tail={t} preview={preview} dot={dot} />
    </SidebarSearchContext.Provider>,
  )

  it('replaces the last-message preview with the snippet, query highlighted, dot kept', () => {
    const { queryByTestId, container } = tail(local('k'), preview)
    expect(queryByTestId('preview')).toBeNull()
    expect(queryByTestId('dot')).not.toBeNull()
    expect(container.querySelector('[data-session-search-snippet]')?.textContent).toBe('…the memory store…')
    expect(container.querySelector('[data-session-search-snippet] strong')?.textContent).toBe('memory')
  })

  it('marks the spans the gateway sent, so two words that match apart are both marked', () => {
    const text = '…we retry the call because the budget is low…'
    const marks = new Map([['k', [[4, 9], [31, 37]] as Array<[number, number]>]])
    const marked = makeSidebarSearchView('retry budget', new Map([['k', text]]), {}, new Map(), marks)
    const { container } = tail(local('k'), preview, marked)
    expect([...container.querySelectorAll('[data-session-search-snippet] strong')].map(n => n.textContent)).toEqual(['retry', 'budget'])
  })

  it('labels a meaning row Related and draws its passage with no highlight', () => {
    // The passage holds the query here, so only the meaning rule keeps it unmarked.
    const related = makeSidebarSearchView('deploy', new Map([['k', 'the deploy went through the pipeline']]), {}, new Map(), undefined, new Set(['k']))
    const { container, getByTestId } = tail(local('k'), preview, related)
    expect(getByTestId('session-search-related')).toHaveTextContent('Related')
    expect(container.querySelector('[data-session-search-snippet]')?.textContent).toBe('the deploy went through the pipeline')
    expect(container.querySelector('[data-session-search-snippet] strong')).toBeNull()
    expect(tail(peer('k'), preview, related).container.querySelector('[data-testid="session-search-related"]')).toBeNull()
  })

  it('keeps a state line as the one tail line, drawing no snippet beside it', () => {
    const { queryByTestId, container } = tail(local('k'), state)
    expect(queryByTestId('state')).not.toBeNull()
    expect(container.querySelector('[data-session-search-snippet]')).toBeNull()
    expect(container.children).toHaveLength(1)
  })

  it('falls back to the preview for a row with no snippet, and outside a search', () => {
    // Queried per container: both renders share the document body.
    expect(tail(local('title-only'), preview).container.querySelector('[data-testid="preview"]')).not.toBeNull()
    const outside = render(<SearchHitTail slot={local('k')} tail={preview} preview={preview} dot={dot} />)
    expect(outside.container.querySelector('[data-testid="preview"]')).not.toBeNull()
    expect(outside.container.querySelector('[data-session-search-snippet]')).toBeNull()
  })
})

describe('SearchResultsHeader', () => {
  const header = (semantic: { complete: false } | null, failed = false) => render(
    <SearchResultsHeader count={2} filtersOn={false} onClearFilters={() => {}} failed={failed} scan={null} semantic={semantic} />,
  )

  it('says the meaning index is still being built', () => {
    expect(header({ complete: false }).getByTestId('sidebar-search-semantic-note'))
      .toHaveTextContent('Meaning search is still indexing some sessions.')
  })

  it('says nothing about it once complete, or after a failed search', () => {
    expect(header(null).queryByTestId('sidebar-search-semantic-note')).toBeNull()
    expect(header({ complete: false }, true).queryByTestId('sidebar-search-semantic-note')).toBeNull()
  })
})
