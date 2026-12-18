/**
 * A smooth SVG path through an open polyline, curving through the midpoints of
 * its segments. Excalidraw renders freedraw with perfect-freehand; a quadratic
 * midpoint smooth gets the same soft feel without adding that dependency. Used
 * for Excalidraw freedraw and for the canvas pen's strokes.
 */

const num = (v: unknown): number => (typeof v === 'number' && Number.isFinite(v) ? v : 0)

export function smoothPath(points: number[][]): string {
  const pts = points.filter(p => Array.isArray(p) && p.length >= 2)
  if (pts.length === 0) return ''
  if (pts.length === 1) return `M ${num(pts[0][0])} ${num(pts[0][1])}`
  if (pts.length === 2) {
    return `M ${num(pts[0][0])} ${num(pts[0][1])} L ${num(pts[1][0])} ${num(pts[1][1])}`
  }
  let d = `M ${num(pts[0][0])} ${num(pts[0][1])}`
  for (let i = 1; i < pts.length - 1; i++) {
    const cx = num(pts[i][0]), cy = num(pts[i][1])
    const mx = (cx + num(pts[i + 1][0])) / 2
    const my = (cy + num(pts[i + 1][1])) / 2
    d += ` Q ${cx} ${cy} ${mx} ${my}`
  }
  const last = pts[pts.length - 1]
  d += ` L ${num(last[0])} ${num(last[1])}`
  return d
}
