/**
 * The Knowledge graph, drawn as the Memory page draws its graph (cosmos.gl,
 * names placed over the canvas, the same zoom controls). cosmos.gl draws with
 * WebGL, which the test DOM lacks, so a stand-in records what the graph hands
 * it; the layout (graphology, Louvain, ForceAtlas2) runs for real.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within, act } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { GraphData, KnowledgeItem, Source } from '../pages/knowledge/types'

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
    ready = Promise.resolve()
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

const view = vi.hoisted(() => ({ phone: false, touch: false }))
vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => view.phone }))
vi.mock('../hooks/useIsTouchDevice', () => ({ useIsTouchDevice: () => view.touch }))

const mockKnowledgeApi = vi.fn()
vi.mock('../pages/knowledge/api', () => ({ knowledgeApi: (...args: unknown[]) => mockKnowledgeApi(...args) }))

import KnowledgeGraph from '../pages/knowledge/KnowledgeGraph'
import { documentLine } from '../pages/knowledge/KnowledgeEntityDetail'
import { LAYOUT_HALF, layoutKnowledgeGraph } from '../pages/knowledge/knowledgeGraphLayout'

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
  return render(<QueryClientProvider client={client}><KnowledgeGraph {...props} /></QueryClientProvider>)
}
// The canvas starts after the graph query resolves, the layout memo runs, GraphCanvas's effect
// mounts and `import('@cosmos.gl/graph')` loads: a dynamic-import chain, so an explicit
// 5000ms ceiling for a loaded shard, not the 1000ms default.
const CHAIN = { timeout: 5000 }
const canvas = async () => { await waitFor(() => expect(cosmos.instances.length).toBeGreaterThan(0), CHAIN); return cosmos.instances[cosmos.instances.length - 1] }
type Handlers = { onPointClick: (i: number) => void; onBackgroundClick: () => void }

beforeEach(() => {
  cosmos.instances.length = 0
  view.phone = false
  view.touch = false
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
    // service ●, technology ■, concept ▲, org ◆; an unknown type is a circle.
    expect([...g.shapes]).toEqual(l.nodes.map(n => ({ service: 0, technology: 1, concept: 2, org: 3 } as Record<string, number>)[n.type] ?? 0))
    // The memory graph's own camera owns the view; cosmos.gl's is off.
    expect(g.config.enableZoom).toBe(false)
    expect(g.config.enableSimulation).toBe(false)
  })

  it('shows the counts and a legend entry for each type', async () => {
    renderGraph()
    await canvas()
    expect(screen.getByText('5 nodes, 5 edges')).toBeInTheDocument()
    for (const t of ['service', 'technology', 'concept', 'org']) expect(screen.getByText(t)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Fit to view' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Zoom in' })).toBeInTheDocument()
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
    const panel = await screen.findByTestId('knowledge-entity-detail')
    expect(mockKnowledgeApi).toHaveBeenCalledWith('/entities/by-name/Kiro%20Crew/items')
    const file = await within(panel).findByText('setup.md')
    expect(within(panel).getByText('notes · Setup')).toBeInTheDocument()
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
    const notice = await screen.findByTestId('knowledge-entity-items-error')
    expect(notice).toHaveTextContent("Couldn't load the items for this entity")
    expect(notice).toHaveTextContent('entity lookup failed')
    expect(screen.queryByText('No items found')).toBeNull()
  })

  it('lists the documents of an entity the graph does not draw (past the top 200, or filtered out)', async () => {
    renderGraph({ selectedEntity: 'Not Drawn', onOpenItem: () => {} })
    const panel = await screen.findByTestId('knowledge-entity-detail')
    expect(within(panel).getByRole('heading', { name: 'Not Drawn' })).toBeInTheDocument()
    expect(await within(panel).findByText('setup.md')).toBeInTheDocument()
    expect(mockKnowledgeApi).toHaveBeenCalledWith('/entities/by-name/Not%20Drawn/items')
  })

  it('lists the documents of an opened entity when the graph is empty', async () => {
    mockKnowledgeApi.mockImplementation((path: string) => path.startsWith('/graph') ? Promise.resolve({ nodes: [], edges: [] }) : api(path))
    renderGraph({ selectedEntity: 'Kiro Crew', onOpenItem: () => {} })
    expect(await screen.findByText('No graph data yet')).toBeInTheDocument()
    expect(await within(await screen.findByTestId('knowledge-entity-detail')).findByText('setup.md')).toBeInTheDocument()
  })

  it('lists the documents of an opened entity when the graph read failed', async () => {
    mockKnowledgeApi.mockImplementation((path: string) => path.startsWith('/graph') ? Promise.reject(new Error('graph down')) : api(path))
    const onSelectEntity = vi.fn()
    renderGraph({ selectedEntity: 'Kiro Crew', onSelectEntity, onOpenItem: () => {} })
    expect(await screen.findByTestId('knowledge-graph-load-error')).toHaveTextContent('graph down')
    expect(await within(await screen.findByTestId('knowledge-entity-detail')).findByText('setup.md')).toBeInTheDocument()
    // Escape closes it here too, as over an empty graph.
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(onSelectEntity).toHaveBeenCalledWith(null)
  })

  it('says why source names are missing when the sources read failed, and still lists the files', async () => {
    mockKnowledgeApi.mockImplementation((path: string) => path === '/sources' ? Promise.reject(new Error('sources down')) : api(path))
    renderGraph({ selectedEntity: 'Not Drawn', onOpenItem: () => {} })
    const panel = await screen.findByTestId('knowledge-entity-detail')
    const notice = await within(panel).findByTestId('knowledge-entity-sources-error')
    expect(notice).toHaveTextContent("Couldn't load the source names")
    expect(notice).toHaveTextContent('sources down')
    expect(within(panel).getByText('setup.md')).toBeInTheDocument()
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
    const sheet = await screen.findByRole('dialog')
    expect(await within(sheet).findByTestId('knowledge-entity-items-error')).toHaveTextContent('entity lookup failed')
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
    const panel = await screen.findByTestId('knowledge-entity-detail')
    fireEvent.click(within(panel).getByRole('button', { name: 'Clear entity selection' }))
    expect(onSelectEntity).toHaveBeenCalledWith(null)
  })

  it('on a phone shows a small card over the header, whose Details opens the full list', async () => {
    view.phone = true
    renderGraph({ selectedEntity: 'Kiro Crew', onOpenItem: () => {} })
    const peek = await screen.findByTestId('memory-graph-peek')
    await waitFor(() => expect(peek.textContent).toContain('setup.md'))
    expect(screen.queryByTestId('knowledge-entity-detail')).toBeNull()
    fireEvent.click(within(peek).getByRole('button', { name: /Details/ }))
    const sheet = await screen.findByRole('dialog')
    expect(within(sheet).getByText('notes · Setup')).toBeInTheDocument()
  })
})

describe('documentLine', () => {
  it('names a document by its file first, then its source and passage', () => {
    expect(documentLine(DOCS[0], id => (id === 's1' ? 'notes' : undefined))).toEqual({ file: 'setup.md', where: 'notes · Setup' })
    expect(documentLine(DOCS[1], () => undefined)).toEqual({ file: 'Pasted note', where: '' })
  })
})
