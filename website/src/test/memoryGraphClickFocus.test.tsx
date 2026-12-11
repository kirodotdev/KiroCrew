import { fireEvent, render, screen, within } from '@testing-library/react'
import { describe, expect, it, onTestFinished, vi } from 'vitest'

import { CONNECTED_LIST_PX, ConnectedMemories } from '../pages/overview/memoryPage/ConnectedMemories'
import { MORE_BELOW_MASK } from '../components/ModelEffortDropdown'
import { installInitialResizeObserver } from './initialResizeObserver'
import { connectedOf, connectedView, isClickedLink, keptIds, mixInto, ownLinesFrom, rowTitle, withClickedLinks } from '../pages/overview/memoryGraph/clickFocus'
import { SELECTION_DIM_SHARE, VEIL } from '../pages/overview/memoryGraph/SelectionDim'
import { GraphLabels } from '../pages/overview/memoryGraph/GraphLabels'

describe('a clicked memory\'s connected memories', () => {
  it('come strongest first, each once, never itself, ties in a fixed order', () => {
    const row = { id: 'a', links: [['c', 0.6], ['b', 0.9], ['a', 1], ['d', 0.6], ['b', 0.9]] as [string, number][] }
    expect(connectedOf(row).map(c => c.id)).toEqual(['b', 'c', 'd'])
    expect(connectedOf({ id: 'a' })).toEqual([])
    expect([...keptIds('a', connectedOf(row))].sort()).toEqual(['a', 'b', 'c', 'd'])
  })

  it('put its own lines last, after a topic link it is the hub of, so only those grow', () => {
    const items = ['a', 'b', 'c', 'd'].map(id => ({ id, cluster: 0 }))
    // a is its topic's hub: the topic link a-d keeps it as first end, as the shader's growth test reads.
    const view = [{ a: 1, b: 2, sim: 0.7, cluster: 0 }, { a: 0, b: 3, sim: 0.6, cluster: 0, hub: true }]
    const drawn = withClickedLinks(view, items, 0, [{ id: 'b', sim: 0.9 }, { id: 'c', sim: 0.8 }])
    const from = ownLinesFrom(drawn, 0)
    expect(drawn.slice(from).map(l => [l.a, l.b])).toEqual([[0, 1], [0, 2]])
    expect(drawn.slice(0, from).some(l => l.hub && l.a === 0)).toBe(true)
    expect(ownLinesFrom(view, -1)).toBe(view.length)
  })

  it('draw one line from the clicked memory to each connected memory drawn, and none of its others', () => {
    const items = ['a', 'b', 'c', 'd', 'e'].map(id => ({ id, cluster: 0 }))
    // The view drew a-b, b-c, a-e (e is not in a's list) and a topic link.
    const view = [{ a: 0, b: 1, sim: 0.9, cluster: 0 }, { a: 1, b: 2, sim: 0.8, cluster: 0 }, { a: 0, b: 4, sim: 0.6, cluster: 0 }, { a: 0, b: 3, sim: 1, cluster: 0, hub: true }]
    const drawn = withClickedLinks(view, items, 0, [{ id: 'b', sim: 0.9 }, { id: 'c', sim: 0.7 }, { id: 'gone', sim: 0.6 }])
    expect(drawn.map(l => `${l.a}-${l.b}${l.hub ? ' hub' : ''}`).sort()).toEqual(['0-1', '0-2', '0-3 hub', '1-2'])
    expect(drawn.filter(l => isClickedLink(l, 0)).map(l => `${l.a}-${l.b}`).sort()).toEqual(['0-1', '0-2'])
    // A clicked memory with a higher index than its neighbours still starts each of its lines.
    const fromC = withClickedLinks(view, items, 2, [{ id: 'a', sim: 0.9 }, { id: 'b', sim: 0.8 }])
    expect(fromC.filter(l => isClickedLink(l, 2)).map(l => `${l.a}-${l.b}`)).toEqual(['2-0', '2-1'])
    expect(isClickedLink(view[3], 0)).toBe(false)
    expect(withClickedLinks(view, items, -1, [])).toBe(view)
  })

  it('send the view to a picked memory the view does not draw, where the picture places it', () => {
    const view = { cx: 0, cy: 0, k: 4 }
    // Not drawn: only its place is known. On a phone (no side card) it lands mid-view, at the same zoom.
    expect(connectedView(undefined, { x: 900, y: -300 }, view, 1400, 0)).toEqual({ cx: 900, cy: -300, k: 4 })
    // Beside a 384 px card on a 1400 px canvas: 192 screen px further right, so the memory sits mid free area.
    expect(connectedView(undefined, { x: 900, y: -300 }, view, 1400, 384)).toEqual({ cx: 900 + 192 / 4, cy: -300, k: 4 })
    // Drawn: its drawn place wins over the picture's.
    expect(connectedView({ x: 10, y: 20 }, { x: 900, y: -300 }, view, 1400, 0)).toEqual({ cx: 10, cy: 20, k: 4 })
    // Placed nowhere: the view stays.
    expect(connectedView(undefined, null, view, 1400, 0)).toBeNull()
  })

  it('share one dim with the box selection\'s veil', () => {
    expect(VEIL).toContain(`var(--bg-elevated)_${Math.round(SELECTION_DIM_SHARE * 100)}%`)
  })

  it('dim by the box selection\'s share: a colour drawn under its veil', () => {
    const out = new Float32Array(3)
    mixInto(out, 0, [1, 0.5, 0], [0, 0, 0.5], SELECTION_DIM_SHARE)
    // The veil lays the canvas colour over at SELECTION_DIM_SHARE: what shows is that mix.
    expect(Array.from(out).map(x => +x.toFixed(4))).toEqual([0.45, 0.225, 0.275])
  })

  it('read a fact by its value and anything else by its first line; an unread memory has no line yet', () => {
    expect(rowTitle({ kind: 'fact', label: 'user.travel.n7 = arrive early' })).toBe('arrive early')
    expect(rowTitle({ kind: 'episode', label: '\nfirst line\nsecond' })).toBe('first line')
    expect(rowTitle({ kind: 'lesson', label: '' })).toBeNull()
    expect(rowTitle(undefined)).toBeNull()
  })
})

describe('the names under a click\'s dim', () => {
  it('dim a memory\'s name outside the kept set, never a topic\'s name or a kept memory\'s', () => {
    const box = { x: 0, y: 0, width: 40, height: 18 }
    const labels = [
      { id: 'a', at: { x: 0, y: 0 }, text: 'kept', rank: 1, box },
      { id: 'b', at: { x: 0, y: 0 }, text: 'other', rank: 1, box },
      { id: 't', at: { x: 0, y: 0 }, text: 'topic', rank: 1, centred: true, box },
    ]
    render(<GraphLabels sink={{ current: () => {} }} initial={{ current: labels }} track={() => {}} kept={new Set(['a'])} />)
    const dimmed = (text: string) => screen.getByText(text).closest('[data-dimmed]') !== null
    expect([dimmed('kept'), dimmed('other'), dimmed('topic')]).toEqual([false, true, false])
  })
})

describe('the card\'s list of connected memories', () => {
  it('shows nothing, not even a heading, for a memory with no line', () => {
    const { container } = render(<ConnectedMemories rows={[]} onPick={() => {}} />)
    expect(container.innerHTML).toBe('')
  })

  it.each([1, 5, 40])('lists all %i rows in order, each a button that picks its memory, inside its own scroll box', n => {
    const rows = Array.from({ length: n }, (_, i) => ({ id: `m${i}`, title: `memory ${i}` }))
    const onPick = vi.fn()
    render(<ConnectedMemories rows={rows} onPick={onPick} />)
    const list = screen.getByTestId('memory-graph-connected')
    const buttons = within(list).getAllByRole('button')
    // No count cap and no "showing N of M" line.
    expect(buttons.map(b => b.textContent)).toEqual(rows.map(r => r.title))
    expect(list.textContent).not.toMatch(/\bof\b/)
    expect(list.querySelector('ul')!.style.maxHeight).toBe(`${CONNECTED_LIST_PX}px`)
    expect(list.querySelector('ul')!.className).toMatch(/overflow-y-auto/)
    fireEvent.click(buttons[n - 1])
    expect(onPick).toHaveBeenCalledWith(`m${n - 1}`)
  })

  it.each([
    ['longer than its box', 40 * 48, true],
    ['that fits its box', 3 * 48, false],
  ])('fades its bottom edge only for a list %s, and cuts the last visible row part way', (_name, content, cue) => {
    installInitialResizeObserver()
    // jsdom does no layout: the list's box and content heights are stubbed before it mounts.
    const proto = HTMLUListElement.prototype
    vi.spyOn(proto, 'clientHeight', 'get').mockReturnValue(Math.min(content, CONNECTED_LIST_PX))
    vi.spyOn(proto, 'scrollHeight', 'get').mockReturnValue(content)
    vi.spyOn(proto, 'scrollTop', 'get').mockReturnValue(0)
    onTestFinished(() => { vi.restoreAllMocks(); vi.unstubAllGlobals() })
    const rows = Array.from({ length: Math.round(content / 48) }, (_, i) => ({ id: `m${i}`, title: `memory ${i}` }))
    render(<ConnectedMemories rows={rows} onPick={() => {}} />)
    const list = screen.getByTestId('memory-graph-connected-list')
    expect(list.className.includes(MORE_BELOW_MASK)).toBe(cue)
    // 44 px rows 4 px apart: the box's edge falls inside a row, never on a row's edge.
    expect(CONNECTED_LIST_PX % 48).toBeGreaterThan(8)
    expect(CONNECTED_LIST_PX % 48).toBeLessThan(44 - 8)
  })

  it('marks every row with a chevron that it opens something, and adds no words', () => {
    render(<ConnectedMemories rows={[{ id: 'a', title: 'arrive early' }]} onPick={() => {}} />)
    const button = screen.getByRole('button')
    expect(button.textContent).toBe('arrive early')
    expect(button.querySelector('svg[aria-hidden="true"]')).not.toBeNull()
  })

  it('offers Select all in its header only when given, and a press calls it', () => {
    const onSelectAll = vi.fn()
    const { rerender } = render(<ConnectedMemories rows={[{ id: 'a', title: 'arrive early' }]} onPick={() => {}} />)
    expect(screen.queryByRole('button', { name: 'Select all' })).toBeNull()
    rerender(<ConnectedMemories rows={[{ id: 'a', title: 'arrive early' }]} onPick={() => {}} onSelectAll={onSelectAll} />)
    fireEvent.click(within(screen.getByTestId('panel-section-header')).getByRole('button', { name: 'Select all' }))
    expect(onSelectAll).toHaveBeenCalledTimes(1)
  })

  it('keeps each row a full tap target at a phone width', () => {
    render(<div style={{ width: 360 }}><ConnectedMemories rows={[{ id: 'a', title: 'a very long memory title '.repeat(8) }]} onPick={() => {}} /></div>)
    const button = screen.getByRole('button')
    expect(button.className).toMatch(/min-h-11/)
    expect(button.className).toMatch(/w-full/)
    expect(button.querySelector('span')!.className).toMatch(/line-clamp-2/)
  })
})
