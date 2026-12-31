/**
 * The Knowledge graph, drawn as the Memory page draws its graph (cosmos.gl,
 * names placed over the canvas, the same zoom controls). cosmos.gl draws with
 * WebGL, which the test DOM lacks, so a stand-in records what the graph hands
 * it; the layout (graphology, Louvain, ForceAtlas2) runs for real.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { useState } from 'react'
import { render, screen, fireEvent, waitFor, within, act } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { GraphData, KnowledgeItem, Source } from '../pages/knowledge/types'

const device = vi.hoisted(() => ({ noDevice: false }))
const cosmos = vi.hoisted(() => {
  const instances: FakeGraph[] = []
  class FakeGraph {
    config: Record<string, unknown>
    positions = new Float32Array()
    shapes = new Float32Array()
    sizes = new Float32Array()
    colors = new Float32Array()
    links = new Float32Array()
    linkColors = new Float32Array()
    destroyed = false
    // `noDevice` stands for a browser without WebGL: the constructor returns, the device fails after.
    ready = device.noDevice ? Promise.reject(new Error('no WebGL device')) : Promise.resolve()
    constructor(_el: HTMLElement, config: Record<string, unknown>) { this.config = { ...config }; instances.push(this) }
    setConfigPartial(c: Record<string, unknown>) { Object.assign(this.config, c) }
    transforms: { k: number; x: number; y: number }[] = []
    setViewTransform(t: { k: number; x: number; y: number }) { this.transforms.push(t) }
    setPointPositions(p: Float32Array) { this.positions = p }
    setPointShapes(s: Float32Array) { this.shapes = s }
    setPointSizes(s: Float32Array) { this.sizes = s }
    setPointColors(c: Float32Array) { this.colors = c }
    setLinks(l: Float32Array) { this.links = l }
    setLinkColors(c: Float32Array) { this.linkColors = c }
    render() {}
    destroy() { this.destroyed = true }
  }
  return { instances, FakeGraph }
})
vi.mock('@cosmos.gl/graph', () => ({ Graph: cosmos.FakeGraph }))

const view = vi.hoisted(() => ({ phone: false, touch: false, reduced: false }))
vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => view.phone }))
vi.mock('../hooks/useIsTouchDevice', () => ({ useIsTouchDevice: () => view.touch }))
vi.mock('../hooks/useReducedMotion', () => ({ useReducedMotion: () => view.reduced }))

const mockKnowledgeApi = vi.fn()
vi.mock('../pages/knowledge/api', () => ({ knowledgeApi: (...args: unknown[]) => mockKnowledgeApi(...args) }))

import KnowledgeGraph, { charLines } from '../pages/knowledge/KnowledgeGraph'
import { documentLine } from '../pages/knowledge/KnowledgeEntityDetail'
import { LAYOUT_HALF, layoutKnowledgeGraph } from '../pages/knowledge/knowledgeGraphLayout'
import { COSMOS_SPACE, PANEL_PX } from '../pages/overview/memoryGraph/graphTabConfig'
import { toScreen } from '../pages/overview/memoryGraph/graphView'

const GRAPH: GraphData = {
  nodes: [
    { id: 'e1', name: 'Kiro Crew', type: 'service' },
    { id: 'e2', name: 'Python', type: 'technology' },
    { id: 'e3', name: 'Memory', type: 'concept' },
    { id: 'e4', name: 'Amazon', type: 'org' },
    { id: 'e5', name: 'Loner', type: 'weird' },
  ],
  edges: [
    { source: 'e1', target: 'e2', type: 'uses' },
    { source: 'e1', target: 'e3', type: 'has' },
    { source: 'e2', target: 'e3', type: 'rel' },
    { source: 'e1', target: 'e4', type: 'by' },
    // A repeat in the other direction is one link.
    { source: 'e2', target: 'e1', type: 'used_by' },
  ],
}
const SOURCES: Source[] = [{ id: 's1', name: 'notes', source_type: 'local_folder', sync_status: 'idle' }]
const DOCS: KnowledgeItem[] = [
  { id: 'i1', title: 'Setup', item_type: 'doc', status: 'active', created_at: '', updated_at: '', source_id: 's1', _file_path: '/data/notes/setup.md' },
  { id: 'i2', title: 'Pasted note', item_type: 'doc', status: 'active', created_at: '', updated_at: '' },
]

function api(path: string) {
  if (path === '/sources') return Promise.resolve(SOURCES)
  if (path.startsWith('/graph')) return Promise.resolve(GRAPH)
  if (path.startsWith('/entities/by-name/')) return Promise.resolve(DOCS)
  return Promise.reject(new Error(`unexpected ${path}`))
}

function renderGraph(props: Partial<Parameters<typeof KnowledgeGraph>[0]> = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return { client, ...render(<QueryClientProvider client={client}><KnowledgeGraph {...props} /></QueryClientProvider>) }
}
/** Where layout point `p` lands on the 800 x 500 test canvas under cosmos.gl transform `t` (KnowledgeGraph's applyView, inverted). */
function onScreen(t: { k: number; x: number; y: number }, p: { x: number; y: number }) {
  const w = 800, h = 500, o = COSMOS_SPACE / 2
  const v = { k: t.k, cx: (w / 2 + t.k * o - (t.k * w) / 2 - t.x) / t.k, cy: (t.y - h / 2 + t.k * o + (t.k * h) / 2) / t.k }
  return toScreen(v, { width: w, height: h }, p)
}
// The canvas starts after the graph query resolves, the layout memo runs, GraphCanvas's effect
// mounts and `import('@cosmos.gl/graph')` loads: a dynamic-import chain, so an explicit
// 5000ms ceiling for a loaded shard, not the 1000ms default.
const CHAIN = { timeout: 5000 }
const canvas = async () => { await waitFor(() => expect(cosmos.instances.length).toBeGreaterThan(0), CHAIN); return cosmos.instances[cosmos.instances.length - 1] }
type Handlers = { onPointClick: (i: number) => void; onBackgroundClick: () => void }

beforeEach(() => {
  cosmos.instances.length = 0
  device.noDevice = false
  view.phone = false
  view.touch = false
  view.reduced = false
  mockKnowledgeApi.mockReset()
  mockKnowledgeApi.mockImplementation(api)
})

describe('knowledgeGraphLayout', () => {
  it('scales every entity into one frame and keeps one link per pair', () => {
    const l = layoutKnowledgeGraph(GRAPH)
    expect(l.nodes).toHaveLength(5)
    expect(l.links).toHaveLength(4)
    for (const n of l.nodes) {
      expect(Math.abs(n.x)).toBeLessThanOrEqual(LAYOUT_HALF + 1e-6)
      expect(Math.abs(n.y)).toBeLessThanOrEqual(LAYOUT_HALF + 1e-6)
    }
    const kiro = l.nodes.findIndex(n => n.name === 'Kiro Crew')
    expect(l.nodes[kiro].degree).toBe(3)
    expect([...l.neighbours[kiro]].map(i => l.nodes[i].name).sort()).toEqual(['Amazon', 'Memory', 'Python'])
    // An entity with no link is in no group: it takes the plain colour.
    expect(l.nodes.find(n => n.name === 'Loner')!.group).toBe(-1)
  })
})

describe('KnowledgeGraph', () => {
  it('reads the top entities and hands each to the canvas, shaped by its type', async () => {
    renderGraph()
    const g = await canvas()
    expect(mockKnowledgeApi).toHaveBeenCalledWith('/graph?limit=200')
    expect(g.positions).toHaveLength(10)
    expect(g.links).toHaveLength(8)
    const l = layoutKnowledgeGraph(GRAPH)
    // service ●, technology ■, concept ▲, org ◆; a type the extractor does not name is a cross, not a service's circle.
    expect([...g.shapes]).toEqual(l.nodes.map(n => ({ service: 0, technology: 1, concept: 2, org: 3 } as Record<string, number>)[n.type] ?? 7))
    // The memory graph's own camera owns the view; cosmos.gl's is off.
    expect(g.config.enableZoom).toBe(false)
    expect(g.config.enableSimulation).toBe(false)
  })

  it('shows the counts and a legend entry for each type', async () => {
    renderGraph()
    await canvas()
    expect(screen.getByText('5 nodes, 5 edges')).toBeInTheDocument()
    for (const t of ['service', 'technology', 'concept', 'org', 'person', 'api']) expect(screen.getByText(t)).toBeInTheDocument()
    // A type the extractor does not name is listed under its own name, not folded into another.
    expect(screen.getByText('weird')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Fit to view' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Zoom in' })).toBeInTheDocument()
  })

  it('gives person and api entities shapes of their own, apart from a service', async () => {
    mockKnowledgeApi.mockImplementation((path: string) => path.startsWith('/graph')
      ? Promise.resolve({ nodes: [{ id: 'p', name: 'Ray', type: 'person' }, { id: 'a', name: 'Graph API', type: 'api' }, { id: 's', name: 'Gateway', type: 'service' }], edges: [] })
      : api(path))
    renderGraph()
    const g = await canvas()
    const l = layoutKnowledgeGraph({ nodes: [{ id: 'p', name: 'Ray', type: 'person' }, { id: 'a', name: 'Graph API', type: 'api' }, { id: 's', name: 'Gateway', type: 'service' }], edges: [] })
    // person ⬟ (cosmos.gl Pentagon), api ⬢ (Hexagon), service ● (Circle).
    expect([...g.shapes]).toEqual(l.nodes.map(n => ({ person: 4, api: 5, service: 0 } as Record<string, number>)[n.type]))
  })

  it('names an entity whose long name has no spaces, broken by character, the second line ending in "…"', async () => {
    view.phone = true
    const long = '知识图谱里一个非常长而且中间没有任何空格的中文实体名称用来测试换行'.repeat(3)
    mockKnowledgeApi.mockImplementation((path: string) => path.startsWith('/graph')
      ? Promise.resolve({ nodes: [{ id: 'x', name: long, type: 'concept' }], edges: [] })
      : api(path))
    const w = vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(320)
    const h = vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(400)
    try {
      renderGraph()
      await canvas()
      const names = await screen.findByTestId('memory-graph-labels')
      const label = await waitFor(() => { const el = names.querySelector('span[style]'); expect(el).not.toBeNull(); return el as HTMLElement }, CHAIN)
      const lines = [...label.children].map(c => c.textContent ?? '')
      expect(lines).toHaveLength(2)
      expect(lines[1].endsWith('…')).toBe(true)
      expect(long.startsWith(lines.join('').slice(0, -1))).toBe(true)
      expect(parseFloat(label.style.left)).toBeGreaterThanOrEqual(0)
      expect(parseFloat(label.style.left) + parseFloat(label.style.width)).toBeLessThanOrEqual(320)
    } finally { w.mockRestore(); h.mockRestore() }
  })

  it('breaks a name by character into at most two lines that fit, marking a cut with "…"', () => {
    const m = (line: string) => [...line].length * 12
    const { lines, cut } = charLines('知识图谱实体名称非常长的中文名字没有任何空格', m, 120)
    expect(cut).toBe(true)
    expect(lines).toHaveLength(2)
    expect(lines[1].endsWith('…')).toBe(true)
    for (const line of lines) expect(m(line)).toBeLessThanOrEqual(120)
    expect(charLines('短名', m, 120)).toEqual({ lines: ['短名'], cut: false })
  })

  it('names an entity whose name is wider than a phone canvas, by its leading words on two lines', async () => {
    view.phone = true
    const long = 'Alpha Bravo Charlie Delta Echo Foxtrot Golf Hotel India'
    mockKnowledgeApi.mockImplementation((path: string) => path.startsWith('/graph')
      ? Promise.resolve({ nodes: [{ id: 'x', name: long, type: 'service' }], edges: [] })
      : api(path))
    const w = vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockReturnValue(320)
    const h = vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(400)
    try {
      renderGraph()
      await canvas()
      const names = await screen.findByTestId('memory-graph-labels')
      const label = await waitFor(() => { const el = names.querySelector('span[style]'); expect(el).not.toBeNull(); return el as HTMLElement }, CHAIN)
      const lines = [...label.children].map(c => c.textContent ?? '')
      expect(lines.length).toBeGreaterThanOrEqual(1)
      expect(lines.length).toBeLessThanOrEqual(2)
      // Whole words from the start of the name, in a box that stays on the 320 px canvas.
      expect(long.startsWith(lines.join(' '))).toBe(true)
      expect(parseFloat(label.style.left)).toBeGreaterThanOrEqual(0)
      expect(parseFloat(label.style.left) + parseFloat(label.style.width)).toBeLessThanOrEqual(320)
    } finally { w.mockRestore(); h.mockRestore() }
  })

  it('lists the documents of an entity opened while the graph is still loading', async () => {
    mockKnowledgeApi.mockImplementation((path: string) => path.startsWith('/graph') ? new Promise(() => {}) : api(path))
    renderGraph({ selectedEntity: 'Kiro Crew', onOpenItem: () => {} })
    expect(screen.getByText('Loading graph...')).toBeInTheDocument()
    expect(await within(await screen.findByTestId('knowledge-entity-detail', {}, CHAIN)).findByText('setup.md', {}, CHAIN)).toBeInTheDocument()
    expect(mockKnowledgeApi).toHaveBeenCalledWith('/entities/by-name/Kiro%20Crew/items')
  })

  it('on a phone, a sheet opened while the graph loads stays open once the graph is drawn', async () => {
    view.phone = true
    let release: (g: GraphData) => void = () => {}
    mockKnowledgeApi.mockImplementation((path: string) => path.startsWith('/graph') ? new Promise<GraphData>(r => { release = r }) : api(path))
    renderGraph({ selectedEntity: 'Kiro Crew', onOpenItem: () => {} })
    const peek = await screen.findByTestId('memory-graph-peek', {}, CHAIN)
    fireEvent.click(within(peek).getByRole('button', { name: /Details/ }))
    await screen.findByRole('dialog', {}, CHAIN)
    await act(async () => { release(GRAPH) })
    await canvas()
    const sheet = screen.getByRole('dialog')
    expect(within(sheet).getByText('setup.md')).toBeInTheDocument()
    // Escape goes back to the card, not out of the entity.
    fireEvent.keyDown(document, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(screen.getByTestId('memory-graph-peek')).toBeInTheDocument()
  })

  it('on a phone, an entity opened while the graph loads shows its small card, not a sheet', async () => {
    view.phone = true
    mockKnowledgeApi.mockImplementation((path: string) => path.startsWith('/graph') ? new Promise(() => {}) : api(path))
    renderGraph({ selectedEntity: 'Kiro Crew', onOpenItem: () => {} })
    const peek = await screen.findByTestId('memory-graph-peek', {}, CHAIN)
    await waitFor(() => expect(peek.textContent).toContain('setup.md'), CHAIN)
    expect(screen.queryByRole('dialog')).toBeNull()
  })

  it('says the sources read failed over the graph with no entity open, where the filter would be', async () => {
    mockKnowledgeApi.mockImplementation((path: string) => path === '/sources' ? Promise.reject(new Error('sources down')) : api(path))
    renderGraph()
    await canvas()
    const notice = await screen.findByTestId('knowledge-graph-sources-error', {}, CHAIN)
    expect(notice).toHaveTextContent("Couldn't load the source names")
    expect(notice).toHaveTextContent('sources down')
  })

  it('names entities over the canvas, the most linked first', async () => {
    renderGraph()
    await canvas()
    const names = await screen.findByTestId('memory-graph-labels')
    await waitFor(() => expect(within(names).getByText('Kiro Crew')).toBeInTheDocument())
  })

  it('a tap on an entity opens it; a tap on empty canvas closes it', async () => {
    const onSelectEntity = vi.fn()
    renderGraph({ onSelectEntity })
    const g = await canvas()
    const l = layoutKnowledgeGraph(GRAPH)
    act(() => { (g.config as unknown as Handlers).onPointClick(l.nodes.findIndex(n => n.name === 'Python')) })
    expect(onSelectEntity).toHaveBeenLastCalledWith('Python')
    act(() => { (g.config as unknown as Handlers).onBackgroundClick() })
    expect(onSelectEntity).toHaveBeenLastCalledWith(null)
  })

  it('lists the documents that mention the open entity by file and source, each opening that document', async () => {
    const onOpenItem = vi.fn()
    renderGraph({ selectedEntity: 'Kiro Crew', onOpenItem })
    // The panel beside the drawn graph (one opened while the graph loads is a test of its own).
    await canvas()
    const panel = await screen.findByTestId('knowledge-entity-detail', {}, CHAIN)
    expect(mockKnowledgeApi).toHaveBeenCalledWith('/entities/by-name/Kiro%20Crew/items')
    const file = await within(panel).findByText('setup.md', {}, CHAIN)
    // The source name is a separate read (/sources): wait for it on its own.
    expect(await within(panel).findByText('notes · Setup', {}, CHAIN)).toBeInTheDocument()
    expect(within(panel).getByText('Pasted note')).toBeInTheDocument()
    fireEvent.click(file)
    expect(onOpenItem).toHaveBeenCalledWith('i1')
  })

  it('dims every entity but the open one and its neighbours, and lights only its links', async () => {
    renderGraph({ selectedEntity: 'Python', onOpenItem: () => {} })
    const g = await canvas()
    const l = layoutKnowledgeGraph(GRAPH)
    const loner = l.nodes.findIndex(n => n.name === 'Loner')
    await waitFor(() => expect(g.config.focusedPointIndex).toBe(l.nodes.findIndex(n => n.name === 'Python')))
    const lit = l.links.map(([a, b]) => [a, b].includes(l.nodes.findIndex(n => n.name === 'Python')))
    lit.forEach((on, i) => expect(g.linkColors[i * 4 + 3]).toBeCloseTo(on ? 0.9 : 0.04))
    // Loner is not a neighbour: its colour went toward the canvas's (dark test theme fallback).
    const open = layoutKnowledgeGraph(GRAPH).nodes.findIndex(n => n.name === 'Python')
    expect(g.colors.slice(loner * 4, loner * 4 + 3)).not.toEqual(g.colors.slice(open * 4, open * 4 + 3))
  })

  it('says a failed read of the documents failed, instead of "No items found"', async () => {
    mockKnowledgeApi.mockImplementation((path: string) => path.startsWith('/entities/by-name/') ? Promise.reject(new Error('entity lookup failed')) : api(path))
    renderGraph({ selectedEntity: 'Python', onOpenItem: () => {} })
    const notice = await screen.findByTestId('knowledge-entity-items-error', {}, CHAIN)
    expect(notice).toHaveTextContent("Couldn't load the items for this entity")
    expect(notice).toHaveTextContent('entity lookup failed')
    expect(screen.queryByText('No items found')).toBeNull()
  })

  it('lists the documents of an entity the graph does not draw (past the top 200, or filtered out)', async () => {
    renderGraph({ selectedEntity: 'Not Drawn', onOpenItem: () => {} })
    await canvas()
    const panel = await screen.findByTestId('knowledge-entity-detail', {}, CHAIN)
    expect(within(panel).getByRole('heading', { name: 'Not Drawn' })).toBeInTheDocument()
    expect(await within(panel).findByText('setup.md', {}, CHAIN)).toBeInTheDocument()
    expect(mockKnowledgeApi).toHaveBeenCalledWith('/entities/by-name/Not%20Drawn/items')
  })

  it('lists the documents of an opened entity when the graph is empty', async () => {
    mockKnowledgeApi.mockImplementation((path: string) => path.startsWith('/graph') ? Promise.resolve({ nodes: [], edges: [] }) : api(path))
    renderGraph({ selectedEntity: 'Kiro Crew', onOpenItem: () => {} })
    expect(await screen.findByText('No graph data yet', {}, CHAIN)).toBeInTheDocument()
    expect(await within(await screen.findByTestId('knowledge-entity-detail', {}, CHAIN)).findByText('setup.md', {}, CHAIN)).toBeInTheDocument()
  })

  it('lists the documents of an opened entity when the graph read failed', async () => {
    mockKnowledgeApi.mockImplementation((path: string) => path.startsWith('/graph') ? Promise.reject(new Error('graph down')) : api(path))
    const onSelectEntity = vi.fn()
    renderGraph({ selectedEntity: 'Kiro Crew', onSelectEntity, onOpenItem: () => {} })
    expect(await screen.findByTestId('knowledge-graph-load-error', {}, CHAIN)).toHaveTextContent('graph down')
    expect(await within(await screen.findByTestId('knowledge-entity-detail', {}, CHAIN)).findByText('setup.md', {}, CHAIN)).toBeInTheDocument()
    // Escape closes it here too, as over an empty graph.
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(onSelectEntity).toHaveBeenCalledWith(null)
  })

  it('says why source names are missing when the sources read failed, once, and still lists the files', async () => {
    mockKnowledgeApi.mockImplementation((path: string) => path === '/sources' ? Promise.reject(new Error('sources down')) : api(path))
    renderGraph({ selectedEntity: 'Not Drawn', onOpenItem: () => {} })
    await canvas()
    const panel = await screen.findByTestId('knowledge-entity-detail', {}, CHAIN)
    const notice = await screen.findByTestId('knowledge-graph-sources-error', {}, CHAIN)
    expect(notice).toHaveTextContent("Couldn't load the source names")
    expect(notice).toHaveTextContent('sources down')
    // Said over the graph only: the open entity's panel does not repeat it.
    expect(panel.contains(notice)).toBe(false)
    expect(screen.getAllByText("Couldn't load the source names")).toHaveLength(1)
    // The documents are a separate read from the sources: wait for them on their own.
    expect(await within(panel).findByText('setup.md', {}, CHAIN)).toBeInTheDocument()
  })

  it('zooms with + and - and fits with 0, the keys the buttons name', async () => {
    renderGraph()
    const g = await canvas()
    await waitFor(() => expect(g.transforms.length).toBeGreaterThan(0))
    const el = screen.getByTestId('knowledge-graph-canvas')
    const before = g.transforms.length
    fireEvent.keyDown(el, { key: '+' })
    await waitFor(() => expect(g.transforms.length).toBeGreaterThan(before))
    const zoomed = g.transforms[g.transforms.length - 1].k
    expect(zoomed).toBeGreaterThan(g.transforms[before - 1].k)
    const mid = g.transforms.length
    fireEvent.keyDown(el, { key: '0' })
    await waitFor(() => expect(g.transforms.length).toBeGreaterThan(mid))
    await waitFor(() => expect(g.transforms[g.transforms.length - 1].k).toBeLessThan(zoomed))
  })

  it('on a phone, a failed read of the documents opens the sheet with its error, not a line in the small card', async () => {
    view.phone = true
    mockKnowledgeApi.mockImplementation((path: string) => path.startsWith('/entities/by-name/') ? Promise.reject(new Error('entity lookup failed')) : api(path))
    renderGraph({ selectedEntity: 'Python', onOpenItem: () => {} })
    await canvas()
    const sheet = await screen.findByRole('dialog', {}, CHAIN)
    expect(await within(sheet).findByTestId('knowledge-entity-items-error', {}, CHAIN)).toHaveTextContent('entity lookup failed')
    expect(screen.queryByTestId('memory-graph-peek')).toBeNull()
  })

  it('flies an entity opened before the canvas was up in, from the fit view, once the canvas is up', async () => {
    renderGraph({ selectedEntity: 'Loner', onOpenItem: () => {} })
    const g = await canvas()
    // The first view handed over is the fit view; the flight then zooms in on Loner.
    await waitFor(() => expect(g.transforms.length).toBeGreaterThan(1))
    await waitFor(() => expect(g.transforms[g.transforms.length - 1].k).toBeGreaterThan(g.transforms[0].k))
  })

  it('on a wide touch screen keeps the panel above the row of fit and zoom buttons', async () => {
    view.touch = true
    renderGraph({ selectedEntity: 'Python', onOpenItem: () => {} })
    await canvas()
    const panel = await screen.findByTestId('knowledge-entity-detail')
    expect(panel.style.bottom).toBe('64px')
    expect(panel).not.toHaveClass('right-14')
  })

  it('closes the open entity from its panel', async () => {
    const onSelectEntity = vi.fn()
    renderGraph({ selectedEntity: 'Python', onSelectEntity, onOpenItem: () => {} })
    // The panel beside the drawn graph, not the one shown while it loads.
    await canvas()
    const panel = await screen.findByTestId('knowledge-entity-detail', {}, CHAIN)
    fireEvent.click(within(panel).getByRole('button', { name: 'Clear entity selection' }))
    expect(onSelectEntity).toHaveBeenCalledWith(null)
  })

  it('on a phone shows a small card between the header and the canvas, whose Details opens the full list', async () => {
    view.phone = true
    renderGraph({ selectedEntity: 'Kiro Crew', onOpenItem: () => {} })
    await canvas()
    const peek = await screen.findByTestId('memory-graph-peek', {}, CHAIN)
    // The card covers neither the header (counts, source filter, legend) nor the canvas.
    const header = screen.getByText(/nodes, .* edges/).parentElement!
    expect(header.contains(peek)).toBe(false)
    expect(screen.getByTestId('knowledge-graph-canvas').parentElement!.contains(peek)).toBe(false)
    await waitFor(() => expect(peek.textContent).toContain('setup.md'), CHAIN)
    expect(screen.queryByTestId('knowledge-entity-detail')).toBeNull()
    fireEvent.click(within(peek).getByRole('button', { name: /Details/ }))
    const sheet = await screen.findByRole('dialog', {}, CHAIN)
    // The card shows only file names; the source name is a separate read.
    expect(await within(sheet).findByText('notes · Setup', {}, CHAIN)).toBeInTheDocument()
  })

  it('fits the open entity and its neighbours beside the panel, none under it', async () => {
    view.reduced = true
    renderGraph({ selectedEntity: 'Kiro Crew', onOpenItem: () => {} })
    const g = await canvas()
    const l = layoutKnowledgeGraph(GRAPH)
    const open = l.nodes.findIndex(n => n.name === 'Kiro Crew')
    const kept = [open, ...l.neighbours[open]]
    // The panel's left edge on the 800 px test canvas with a mouse: PANEL_PX wide, 56 px from the right edge.
    const panelLeft = 800 - 56 - PANEL_PX
    await waitFor(() => {
      expect(g.config.focusedPointIndex).toBe(open)
      const t = g.transforms[g.transforms.length - 1]
      for (const i of kept) {
        const at = onScreen(t, l.nodes[i])
        expect(at.x).toBeGreaterThanOrEqual(0)
        expect(at.x).toBeLessThanOrEqual(panelLeft)
        expect(at.y).toBeGreaterThanOrEqual(0)
        expect(at.y).toBeLessThanOrEqual(500)
      }
    })
  })

  it('a click on the canvas with an entity open leaves the view beside the panel', async () => {
    view.reduced = true
    renderGraph({ selectedEntity: 'Kiro Crew', onOpenItem: () => {} })
    const g = await canvas()
    const l = layoutKnowledgeGraph(GRAPH)
    const open = l.nodes.findIndex(n => n.name === 'Kiro Crew')
    await waitFor(() => expect(g.config.focusedPointIndex).toBe(open))
    const el = screen.getByTestId('knowledge-graph-canvas')
    fireEvent.pointerDown(el, { pointerId: 1, pointerType: 'mouse', button: 0, clientX: 200, clientY: 200 })
    fireEvent.pointerUp(el, { pointerId: 1, pointerType: 'mouse', button: 0, clientX: 200, clientY: 200 })
    const panelLeft = 800 - 56 - PANEL_PX
    await waitFor(() => {
      const t = g.transforms[g.transforms.length - 1]
      for (const i of [open, ...l.neighbours[open]]) expect(onScreen(t, l.nodes[i]).x).toBeLessThanOrEqual(panelLeft)
    })
  })

  it('with an entity open that the graph does not draw, fits the whole graph beside its panel, none under it', async () => {
    view.reduced = true
    renderGraph({ selectedEntity: 'Not Drawn', onOpenItem: () => {} })
    const g = await canvas()
    await screen.findByTestId('knowledge-entity-detail', {}, CHAIN)
    const l = layoutKnowledgeGraph(GRAPH)
    const panelLeft = 800 - 56 - PANEL_PX
    const el = screen.getByTestId('knowledge-graph-canvas')
    await waitFor(() => expect(g.transforms.length).toBeGreaterThan(0))
    const before = g.transforms.length
    fireEvent.keyDown(el, { key: '0' })
    await waitFor(() => expect(g.transforms.length).toBeGreaterThan(before))
    const t = g.transforms[g.transforms.length - 1]
    for (const n of l.nodes) {
      const at = onScreen(t, n)
      expect(at.x).toBeGreaterThanOrEqual(0)
      expect(at.x).toBeLessThanOrEqual(panelLeft)
    }
  })

  it('in a browser without WebGL shows the notice with no names over it, and lets the graph go', async () => {
    device.noDevice = true
    renderGraph()
    const g = await canvas()
    expect(await screen.findByTestId('knowledge-graph-canvas-error')).toHaveTextContent('no WebGL device')
    expect(screen.queryByTestId('memory-graph-labels')).toBeNull()
    expect(screen.queryByText('Kiro Crew')).toBeNull()
    expect(g.destroyed).toBe(true)
  })

  it('after the canvas failed, tries it again for the next graph', async () => {
    device.noDevice = true
    const { client } = renderGraph()
    await canvas()
    await screen.findByTestId('knowledge-graph-canvas-error')
    device.noDevice = false
    // A new graph for the same mounted canvas, as a cached source picked in the filter gives.
    act(() => { client.setQueryData(['knowledge-graph', ''], { nodes: GRAPH.nodes.slice(0, 3), edges: GRAPH.edges.slice(0, 3) }) })
    await waitFor(() => expect(cosmos.instances).toHaveLength(2), CHAIN)
    expect(await screen.findByTestId('knowledge-graph-canvas')).toBeInTheDocument()
    expect(screen.queryByTestId('knowledge-graph-canvas-error')).toBeNull()
    expect(cosmos.instances[1].positions).toHaveLength(6)
  })

  it('names two entities whose long names shorten to the same words, and one whose name holds a "…"', async () => {
    const lead = 'Alpha Bravo Charlie Delta Echo Foxtrot Golf Hotel India Juliet Kilo Lima Mike November Oscar Papa'
    mockKnowledgeApi.mockImplementation((path: string) => path.startsWith('/graph')
      ? Promise.resolve({ nodes: [{ id: 'a', name: `${lead} One`, type: 'service' }, { id: 'b', name: `${lead} Two`, type: 'service' }, { id: 'c', name: 'Wait… what', type: 'concept' }], edges: [] })
      : api(path))
    renderGraph()
    await canvas()
    const names = await screen.findByTestId('memory-graph-labels')
    await waitFor(() => {
      const shown = [...names.querySelectorAll(':scope > span[style]')].map(el => el.textContent ?? '')
      expect(shown.filter(t => t.startsWith('Alpha'))).toHaveLength(2)
      expect(shown).toContain('Wait… what')
    }, CHAIN)
  })

  it('keeps a fitted graph on screen when its canvas narrows with nothing open', async () => {
    view.reduced = true
    const observers: ResizeObserverCallback[] = []
    vi.stubGlobal('ResizeObserver', class { constructor(cb: ResizeObserverCallback) { observers.push(cb) } observe() {} unobserve() {} disconnect() {} })
    let width = 800
    const w = vi.spyOn(HTMLElement.prototype, 'clientWidth', 'get').mockImplementation(() => width)
    const h = vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(500)
    try {
      mockKnowledgeApi.mockImplementation((path: string) => path.startsWith('/graph')
        ? Promise.resolve({ nodes: [{ id: 'a', name: 'Left', type: 'service' }, { id: 'b', name: 'Right', type: 'service' }], edges: [] })
        : api(path))
      renderGraph()
      const g = await canvas()
      await waitFor(() => expect(observers.length).toBeGreaterThan(0), CHAIN)
      const l = layoutKnowledgeGraph({ nodes: [{ id: 'a', name: 'Left', type: 'service' }, { id: 'b', name: 'Right', type: 'service' }], edges: [] })
      width = 320
      const before = g.transforms.length
      act(() => { for (const cb of observers) cb([], {} as ResizeObserver) })
      await waitFor(() => expect(g.transforms.length).toBeGreaterThan(before))
      const t = g.transforms[g.transforms.length - 1], o = COSMOS_SPACE / 2, H = 500
      // KnowledgeGraph's applyView, inverted, for the 320 x 500 canvas.
      const v = { k: t.k, cx: (width / 2 + t.k * o - (t.k * width) / 2 - t.x) / t.k, cy: (t.y - H / 2 + t.k * o + (t.k * H) / 2) / t.k }
      for (const n of l.nodes) {
        const at = toScreen(v, { width, height: H }, n)
        expect(at.x).toBeGreaterThanOrEqual(0)
        expect(at.x).toBeLessThanOrEqual(width)
        expect(at.y).toBeGreaterThanOrEqual(0)
        expect(at.y).toBeLessThanOrEqual(H)
      }
    } finally { w.mockRestore(); h.mockRestore(); vi.unstubAllGlobals() }
  })

  it('on a phone, one Escape closes the sheet of a documents read that failed after Details opened it', async () => {
    view.phone = true
    let fail: (e: Error) => void = () => {}
    mockKnowledgeApi.mockImplementation((path: string) => path.startsWith('/entities/by-name/') ? new Promise<KnowledgeItem[]>((_r, j) => { fail = j }) : api(path))
    function Host() {
      const [open, setOpen] = useState<string | null>('Kiro Crew')
      return <KnowledgeGraph selectedEntity={open} onSelectEntity={setOpen} onOpenItem={() => {}} />
    }
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(<QueryClientProvider client={client}><Host /></QueryClientProvider>)
    await canvas()
    const peek = await screen.findByTestId('memory-graph-peek', {}, CHAIN)
    fireEvent.click(within(peek).getByRole('button', { name: /Details/ }))
    await screen.findByRole('dialog', {}, CHAIN)
    await act(async () => { fail(new Error('entity lookup failed')) })
    const sheet = await screen.findByRole('dialog', {}, CHAIN)
    expect(await within(sheet).findByTestId('knowledge-entity-items-error', {}, CHAIN)).toBeInTheDocument()
    fireEvent.keyDown(document, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(screen.queryByTestId('memory-graph-peek')).toBeNull()
  })
})

describe('documentLine', () => {
  it('names a document by its file first, then its source and passage', () => {
    expect(documentLine(DOCS[0], id => (id === 's1' ? 'notes' : undefined))).toEqual({ file: 'setup.md', where: 'notes · Setup' })
    expect(documentLine(DOCS[1], () => undefined)).toEqual({ file: 'Pasted note', where: '' })
  })
})
