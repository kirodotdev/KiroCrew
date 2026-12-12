/**
 * The decor slot's `clip-path` text (lib/themeDecorKeepClear.ts). Data in, CSS
 * out: no catalog import, no JSX, no DOM access, so every literal here is CSS
 * handed to the style parser and never read as words.
 */

/**
 * A box to keep clear. `radii` are its corner radii in px, clockwise from the
 * top-left, as drawn (`border-*-radius`); absent or all zero is a square box.
 */
export interface DecorHole {
  top: number; left: number; bottom: number; right: number
  radii?: readonly [number, number, number, number]
}

type Cut = { top: number; left: number; bottom: number; right: number; r: [number, number, number, number] }

/**
 * Corner radii scaled down together when adjacent ones would overlap, the way
 * CSS draws them (css-backgrounds, "corner overlap"), and rounded to tenths so
 * the path text stays short and stable.
 */
function fitRadii(radii: DecorHole['radii'], w: number, h: number): [number, number, number, number] {
  const [tl, tr, br, bl] = (radii ?? [0, 0, 0, 0]).map(v => (Number.isFinite(v) && v > 0 ? v : 0))
  const f = Math.min(1, w / (tl + tr || 1), w / (bl + br || 1), h / (tl + bl || 1), h / (tr + br || 1))
  return [tl, tr, br, bl].map(v => Math.round(v * f * 10) / 10) as [number, number, number, number]
}

/** One hole as a closed subpath, its corners drawn as quarter arcs. */
function roundedRect({ top: t, left: l, bottom: b, right: r, r: [tl, tr, br, bl] }: Cut): string {
  const arc = (rad: number, x: number, y: number) => (rad > 0 ? ` A ${rad} ${rad} 0 0 1 ${x} ${y}` : '')
  return `M ${l + tl} ${t} H ${r - tr}${arc(tr, r, t + tr)} V ${b - br}${arc(br, r - br, b)}`
    + ` H ${l + bl}${arc(bl, l, b - bl)} V ${t + tl}${arc(tl, l + tl, t)} Z`
}

/**
 * The whole viewport minus each hole. Square holes only: one even-odd polygon,
 * each hole traced from the outline's start corner and back, so the connecting
 * edges have no area. Any rounded hole: one even-odd `path()`, the viewport and
 * each hole as their own subpaths with a rounded hole's corners as arcs, so
 * theme art behind a rounded composer follows its corners instead of showing a
 * square notch there. Undefined when there is nothing to cut.
 */
export function decorClipPath(holes: readonly DecorHole[], width: number, height: number): string | undefined {
  // Round to the nearest pixel, not outward: two boxes that touch at a
  // fractional edge then share one integer edge. Rounded outward, they overlap
  // by a pixel, and `evenodd` paints that shared strip back in.
  const cut: Cut[] = holes
    .map(h => {
      const box = {
        top: Math.max(0, Math.round(h.top)),
        left: Math.max(0, Math.round(h.left)),
        bottom: Math.min(height, Math.round(h.bottom)),
        right: Math.min(width, Math.round(h.right)),
      }
      return { ...box, r: fitRadii(h.radii, box.right - box.left, box.bottom - box.top) }
    })
    .filter(h => h.right > h.left && h.bottom > h.top)
  if (cut.length === 0) return undefined
  if (cut.some(h => h.r.some(v => v > 0))) {
    const subpaths = [`M 0 0 H ${width} V ${height} H 0 Z`, ...cut.map(roundedRect)]
    return `path(evenodd, "${subpaths.join(' ')}")`
  }
  const pts = ['0px 0px', `${width}px 0px`, `${width}px ${height}px`, `0px ${height}px`, '0px 0px']
  for (const h of cut) {
    pts.push(
      `${h.left}px ${h.top}px`, `${h.right}px ${h.top}px`, `${h.right}px ${h.bottom}px`,
      `${h.left}px ${h.bottom}px`, `${h.left}px ${h.top}px`, '0px 0px',
    )
  }
  return `polygon(evenodd, ${pts.join(', ')})`
}
