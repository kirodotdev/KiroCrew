/**
 * Paint for the MCP loading ring (`McpLoadingBar.tsx`): CSS values only, never
 * copy. The ring is a conic-gradient masked to a ring rather than an inline
 * svg: it is a chart, so lucide has no equivalent.
 */

export const RING_SIZE = 15
const RING_STROKE = 2.5
export const RING_MASK = `radial-gradient(farthest-side, transparent calc(100% - ${RING_STROKE}px), black calc(100% - ${RING_STROKE}px))`
const RING_LIT = 'var(--ok)'
const RING_DIM = 'color-mix(in srgb, var(--muted) 35%, transparent)'

/**
 * The ring's fill: one arc per server, clockwise from the top, the ready ones
 * first and lit. A long list keeps every arc: the gap between them shrinks
 * with their length instead.
 */
export function mcpRingGradient(ready: number, total: number): string {
  const step = 360 / total
  const gap = total > 1 ? Math.min(15, step * 0.35) : 0
  const stops = Array.from({ length: total }, (_, i) => {
    const from = i * step
    const to = from + step - gap
    const color = i < ready ? RING_LIT : RING_DIM
    return `${color} ${from}deg ${to}deg, transparent ${to}deg ${from + step}deg`
  })
  return `conic-gradient(${stops.join(', ')})`
}
