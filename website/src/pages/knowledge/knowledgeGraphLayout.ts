/**
 * Where each entity of the Knowledge graph sits, and which group it is in.
 * The memory graph's server lays its memories out; the Knowledge graph has no
 * such layout, so it is made here, once per read: Louvain groups entities that
 * link to each other, each group starts around its own point on a ring, and a
 * ForceAtlas2 pass (linLog, Barnes-Hut) pulls the groups apart. The canvas
 * (KnowledgeGraph, drawn as the memory graph is) then shows these places as
 * they are; nothing moves after the first frame.
 */
import Graph from 'graphology'
import louvain from 'graphology-communities-louvain'
import forceAtlas2 from 'graphology-layout-forceatlas2'
import type { GraphBbox, GraphCluster } from '../../api/client/memory'
import type { GraphData } from './types'

/** One entity on the canvas. `group` is its Louvain group (-1: none). */
export type KnowledgeNode = { id: string; name: string; type: string; x: number; y: number; group: number; degree: number }
export type KnowledgeLayout = {
  nodes: KnowledgeNode[]
  /** Index pairs into `nodes`, one per relation drawn. */
  links: [number, number][]
  /** Each node index's neighbour indices. */
  neighbours: Set<number>[]
  bounds: GraphBbox
  /** Each group's centre, the shape `topicColors` reads to give it a hue. */
  groups: GraphCluster[]
}

/** Half the width the layout is scaled to, in the canvas's layout units. */
export const LAYOUT_HALF = 1000

/** ForceAtlas2 passes by graph size: enough to settle, bounded on a big graph. */
export const layoutIterations = (order: number) => (order > 3000 ? 40 : order > 800 ? 80 : order > 300 ? 140 : 220)

export function layoutKnowledgeGraph(data: GraphData): KnowledgeLayout {
  const graph = new Graph()
  for (const n of data.nodes) if (!graph.hasNode(n.id)) graph.addNode(n.id, { name: n.name, type: n.type })
  for (const e of data.edges) {
    if (e.source === e.target || !graph.hasNode(e.source) || !graph.hasNode(e.target) || graph.hasEdge(e.source, e.target) || graph.hasEdge(e.target, e.source)) continue
    graph.addEdge(e.source, e.target, { weight: e.weight || 1 })
  }
  const ids = graph.nodes()
  let community: Record<string, number> = {}
  // Louvain needs a link; with none every entity stands alone.
  if (graph.size > 0) {
    try { community = louvain(graph) as Record<string, number> } catch { community = {} }
  }
  // A group of one is no group: it takes the plain colour, as an unclustered memory does.
  const members = new Map<number, string[]>()
  for (const id of ids) {
    const c = community[id]
    if (c === undefined) continue
    members.set(c, [...(members.get(c) ?? []), id])
  }
  const groupOf = new Map<string, number>()
  let next = 0
  for (const list of [...members.values()].sort((a, b) => b.length - a.length)) {
    if (list.length < 2) continue
    const g = next++
    for (const id of list) groupOf.set(id, g)
  }
  // Seeds: each group around its own point on a ring, the rest on a golden-angle disc.
  const GOLD = Math.PI * (3 - Math.sqrt(5))
  const R = 240
  const placedIn = new Map<number, number>()
  ids.forEach((id, i) => {
    const g = groupOf.get(id)
    if (g === undefined) {
      const r = 12 * Math.sqrt(i + 0.5)
      graph.mergeNodeAttributes(id, { x: Math.cos(i * GOLD) * r, y: Math.sin(i * GOLD) * r })
      return
    }
    const a = (g / Math.max(1, next)) * 2 * Math.PI, m = placedIn.get(g) ?? 0
    placedIn.set(g, m + 1)
    const r = 8 * Math.sqrt(m + 0.5)
    graph.mergeNodeAttributes(id, { x: Math.cos(a) * R + Math.cos(m * GOLD) * r, y: Math.sin(a) * R + Math.sin(m * GOLD) * r })
  })
  if (graph.size > 0) {
    forceAtlas2.assign(graph, {
      iterations: layoutIterations(graph.order),
      settings: { linLogMode: true, gravity: 1, scalingRatio: 20, barnesHutOptimize: true, outboundAttractionDistribution: true, edgeWeightInfluence: 1.5 },
    })
  }
  // Scaled into one frame, centred on 0, so the same view maths fits every graph.
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity
  graph.forEachNode((_, a) => { x0 = Math.min(x0, a.x); y0 = Math.min(y0, a.y); x1 = Math.max(x1, a.x); y1 = Math.max(y1, a.y) })
  const span = Math.max(x1 - x0, y1 - y0) || 1
  const scale = (2 * LAYOUT_HALF) / span, mx = (x0 + x1) / 2, my = (y0 + y1) / 2
  const index = new Map<string, number>()
  const nodes: KnowledgeNode[] = ids.map((id, i) => {
    index.set(id, i)
    const a = graph.getNodeAttributes(id)
    return { id, name: a.name, type: a.type, x: (a.x - mx) * scale, y: (a.y - my) * scale, group: groupOf.get(id) ?? -1, degree: graph.degree(id) }
  })
  const links: [number, number][] = []
  const neighbours = nodes.map(() => new Set<number>())
  graph.forEachEdge((_, __, s, t) => {
    const a = index.get(s)!, b = index.get(t)!
    links.push([a, b]); neighbours[a].add(b); neighbours[b].add(a)
  })
  const sums = new Map<number, { x: number; y: number; count: number }>()
  for (const n of nodes) {
    if (n.group < 0) continue
    const s = sums.get(n.group) ?? { x: 0, y: 0, count: 0 }
    s.x += n.x; s.y += n.y; s.count++
    sums.set(n.group, s)
  }
  const groups: GraphCluster[] = [...sums.entries()].map(([id, s]) => ({ id, x: s.x / s.count, y: s.y / s.count, r: 0, count: s.count, label: null }))
  const bounds: GraphBbox = nodes.length
    ? [Math.min(...nodes.map(n => n.x)), Math.min(...nodes.map(n => n.y)), Math.max(...nodes.map(n => n.x)), Math.max(...nodes.map(n => n.y))]
    : [-LAYOUT_HALF, -LAYOUT_HALF, LAYOUT_HALF, LAYOUT_HALF]
  return { nodes, links, neighbours, bounds, groups }
}
