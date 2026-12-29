/**
 * Isometric drawing primitives for the "How approvals work" figure.
 *
 * Adapted to TypeScript from the Anatomy kit (`kit/iso-kit.mjs` and the sphere
 * from `kit/lathe.mjs`, github.com/wheresryan22/anatomy at 1482e84), keeping only
 * what the figure draws. The functions return SVG markup; the figure sanitizes
 * it once before it reaches the DOM. Colours are not here: every class maps to a
 * theme token in `approvalFlow.css`.
 *
 * MIT License
 *
 * Copyright (c) 2026 Ryan
 *
 * Permission is hereby granted, free of charge, to any person obtaining a copy
 * of this software and associated documentation files (the "Software"), to deal
 * in the Software without restriction, including without limitation the rights
 * to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 * copies of the Software, and to permit persons to whom the Software is
 * furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all
 * copies or substantial portions of the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
 * IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
 * FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
 * LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
 * OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
 * SOFTWARE.
 */

export type P2 = [number, number]
export type P3 = [number, number, number]
export interface Plan { x: number; y: number; w: number; d: number; r: number }
export interface Projection { origin: P2; scale: number; azimuth: number; elevation: number }
export interface SolidPaths {
  fill: string
  outline: string
  crease: string
  top: string
  shades: string[]
  bevel?: string
  seamless?: boolean
}
export type Tone = 'hi' | 'mid' | 'lo' | 'faint' | 'lit' | 'none'

const SHADES = 4
const RADIANS = Math.PI / 180
const UNIT = Math.sqrt(1.6)

function cameraOf({ scale, azimuth, elevation }: Projection) {
  const a = azimuth * RADIANS
  const e = elevation * RADIANS
  return { sinA: Math.sin(a), cosA: Math.cos(a), sinE: Math.sin(e), cosE: Math.cos(e), k: scale * UNIT }
}

export function iso([x, y, z]: P3, projection: Projection): P2 {
  const { origin } = projection
  const { sinA, cosA, sinE, cosE, k } = cameraOf(projection)
  return [origin[0] + (x * sinA - y * cosA) * k, origin[1] + ((x * cosA + y * sinA) * sinE - z * cosE) * k]
}

export function towardViewer(projection: Projection): P2 {
  const { sinA, cosA } = cameraOf(projection)
  return [cosA, sinA]
}

export function depthOf([x, y, z]: P3, projection: Projection): number {
  const { sinA, cosA, sinE, cosE } = cameraOf(projection)
  return (x * cosA + y * sinA) * cosE + z * sinE
}

const tenth = (value: number): string => {
  const text = (Math.round(value * 10) / 10).toFixed(1).replace(/\.0$/, '')
  return text === '-0' ? '0' : text
}

export function pathOf(points: readonly P2[], closed = false): string {
  if (!points.length) return ''
  return points.map(([x, y], at) => `${at ? 'L' : 'M'}${tenth(x)} ${tenth(y)}`).join('') + (closed ? 'Z' : '')
}

function roundedPlan({ x, y, w, d, r }: Plan, steps = 8): P2[] {
  const radius = Math.max(0, Math.min(r, w / 2, d / 2))
  const cornersAt: [number, number, number][] = [
    [x + w - radius, y + radius, -90],
    [x + w - radius, y + d - radius, 0],
    [x + radius, y + d - radius, 90],
    [x + radius, y + radius, 180],
  ]
  const out: P2[] = []
  for (const [cx, cy, start] of cornersAt) {
    const count = radius > 0 ? steps : 0
    for (let step = 0; step <= count; step++) {
      const angle = (start + (count ? (90 * step) / count : 45)) * RADIANS
      out.push([cx + radius * Math.cos(angle), cy + radius * Math.sin(angle)])
    }
  }
  return out
}

function signedArea(points: readonly P2[]): number {
  let area = 0
  for (let index = 0; index < points.length; index++) {
    const [ax, ay] = points[index]
    const [bx, by] = points[(index + 1) % points.length]
    area += ax * by - bx * ay
  }
  return area / 2
}

const oriented = (points: P2[]): P2[] => (signedArea(points) < 0 ? [...points].reverse() : points)

function convexHull(points: readonly P2[], epsilon = 0): P2[] {
  const sorted = [...points].sort((a, b) => a[0] - b[0] || a[1] - b[1])
  if (sorted.length < 3) return sorted
  const cross = (o: P2, a: P2, b: P2) => (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])
  const lower: P2[] = []
  for (const point of sorted) {
    while (lower.length >= 2 && cross(lower[lower.length - 2], lower[lower.length - 1], point) <= epsilon) lower.pop()
    lower.push(point)
  }
  const upper: P2[] = []
  for (let index = sorted.length - 1; index >= 0; index--) {
    const point = sorted[index]
    while (upper.length >= 2 && cross(upper[upper.length - 2], upper[upper.length - 1], point) <= epsilon) upper.pop()
    upper.push(point)
  }
  return [...lower.slice(0, -1), ...upper.slice(0, -1)]
}

function runsOf(flags: readonly boolean[], want: boolean): number[][] {
  const count = flags.length
  const runs: number[][] = []
  const start = flags.findIndex((flag, index) => flag !== flags[(index + count - 1) % count])
  if (start < 0) return flags[0] === want ? [Array.from({ length: count + 1 }, (_, index) => index % count)] : []
  let current: number[] | null = null
  for (let step = 0; step < count; step++) {
    const index = (start + step) % count
    if (flags[index] === want) {
      if (!current) current = [index]
      current.push((index + 1) % count)
    } else if (current) {
      runs.push(current)
      current = null
    }
  }
  if (current) runs.push(current)
  return runs
}

/** A prism over `ring` from `z` up by `height`: the paths a solid is painted from. */
export function extrude(ring: readonly P2[], z: number, height: number, projection: Projection, options: { convex?: boolean; bevel?: number } = {}): SolidPaths {
  const convex = options.convex ?? true
  const count = ring.length
  const counter = signedArea(ring) > 0
  const [vx, vy] = towardViewer(projection)
  const { sinA, cosA } = cameraOf(projection)
  const normals: P2[] = ring.map(([ax, ay], index) => {
    const [bx, by] = ring[(index + 1) % count]
    const dx = bx - ax
    const dy = by - ay
    const length = Math.hypot(dx, dy) || 1
    return counter ? [dy / length, -dx / length] : [-dy / length, dx / length]
  })
  const facing = normals.map(([nx, ny]) => nx * vx + ny * vy > 1e-9)
  const top = ring.map(([x, y]) => iso([x, y, z + height], projection))
  const bottom = ring.map(([x, y]) => iso([x, y, z], projection))
  const outline: string[] = []
  const crease: string[] = []
  for (const run of runsOf(facing, false)) outline.push(pathOf(run.map(index => top[index])))
  for (const run of runsOf(facing, true)) {
    crease.push(pathOf(run.map(index => top[index])))
    if (height > 0) outline.push(pathOf(run.map(index => bottom[index])))
  }
  if (height > 0) {
    for (let index = 0; index < count; index++) {
      if (facing[(index + count - 1) % count] !== facing[index]) outline.push(pathOf([top[index], bottom[index]]))
    }
  }
  let fill: string
  if (convex) {
    fill = pathOf(convexHull([...top, ...bottom]), true)
  } else {
    const parts = [pathOf(oriented(top), true), pathOf(oriented(bottom), true)]
    for (let index = 0; index < count; index++) {
      if (!facing[index]) continue
      const next = (index + 1) % count
      parts.push(pathOf(oriented([top[index], top[next], bottom[next], bottom[index]]), true))
    }
    fill = parts.join('')
  }
  const buckets: string[][] = Array.from({ length: SHADES }, () => [])
  if (height > 0) {
    const [lx, ly] = [-sinA, cosA]
    for (let index = 0; index < count; index++) {
      if (!facing[index]) continue
      const [nx, ny] = normals[index]
      const lit = (nx * lx + ny * ly + 1) / 2
      const shade = Math.min(SHADES - 1, Math.max(0, Math.floor(lit * SHADES)))
      const next = (index + 1) % count
      buckets[shade].push(pathOf(oriented([top[index], top[next], bottom[next], bottom[index]]), true))
    }
  }
  let bevel: string | undefined
  if (options.bevel && options.bevel > 0) {
    const by = options.bevel
    const inset: P2[] = ring.map(([x, y], index) => {
      const [ax, ay] = normals[(index + count - 1) % count]
      const [bx, by2] = normals[index]
      const mx = ax + bx
      const my = ay + by2
      const length = Math.hypot(mx, my) || 1
      return [x - (mx / length) * by, y - (my / length) * by]
    })
    const insetTop = inset.map(([x, y]) => iso([x, y, z + height], projection))
    bevel = runsOf(facing, true)
      .map(run => pathOf([top[run[0]], ...run.slice(1, -1).map(index => insetTop[index]), top[run[run.length - 1]]]))
      .join('')
  }
  return { fill, outline: outline.join(''), crease: crease.join(''), top: pathOf(oriented(top), true), shades: buckets.map(paths => paths.join('')), bevel }
}

export const ringOf = (plan: Plan, steps = 8): P2[] => roundedPlan(plan, steps)
export const slabOf = (plan: Plan, z: number, height: number, projection: Projection, steps = 8, bevel = 0): SolidPaths =>
  extrude(ringOf(plan, steps), z, height, projection, { convex: true, bevel })

export function circleRing(cx: number, cy: number, radius: number, steps = 40): P2[] {
  return Array.from({ length: steps }, (_, step) => {
    const angle = (step / steps) * Math.PI * 2
    return [cx + radius * Math.cos(angle), cy + radius * Math.sin(angle)] as P2
  })
}

export const cylinder = (cx: number, cy: number, radius: number, z: number, height: number, projection: Projection, steps = 32, bevel = 0): SolidPaths =>
  extrude(circleRing(cx, cy, radius, steps), z, height, projection, { convex: true, bevel })

export const insetPlan = ({ x, y, w, d, r }: Plan, by: number): Plan => ({ x: x + by, y: y + by, w: w - by * 2, d: d - by * 2, r: Math.max(0, r - by) })
export const onTop = (points: readonly P2[], z: number, projection: Projection, closed = false): string =>
  pathOf(points.map(([x, y]) => iso([x, y, z], projection)), closed)
export const planOutline = (plan: Plan, z: number, projection: Projection, steps = 8): string => onTop(ringOf(plan, steps), z, projection, true)
export const lineOnTop = (from: P2, to: P2, z: number, projection: Projection): string => onTop([from, to], z, projection)
export const segment = (from: P3, to: P3, projection: Projection): string => pathOf([iso(from, projection), iso(to, projection)])
export const ring = (cx: number, cy: number, radius: number, z: number, projection: Projection, steps = 40): string =>
  onTop(circleRing(cx, cy, radius, steps), z, projection, true)

export function corners({ x, y, w, d }: Plan, inset = 0): P2[] {
  return [[x + inset, y + inset], [x + w - inset, y + inset], [x + inset, y + d - inset], [x + w - inset, y + d - inset]]
}

export function boxCorners({ x, y, w, d }: Plan, z0: number, z1: number): P3[] {
  const out: P3[] = []
  for (const px of [x, x + w]) for (const py of [y, y + d]) for (const z of [z0, z1]) out.push([px, py, z])
  return out
}

export function knurl(cx: number, cy: number, radius: number, z0: number, z1: number, count: number, projection: Projection, inset = 0.4): string {
  const [vx, vy] = towardViewer(projection)
  const lines: string[] = []
  for (let index = 0; index < count; index++) {
    const angle = (index / count) * Math.PI * 2
    const nx = Math.cos(angle)
    const ny = Math.sin(angle)
    if (nx * vx + ny * vy < 0.15) continue
    lines.push(segment([cx + radius * nx, cy + radius * ny, z0 + inset], [cx + radius * nx, cy + radius * ny, z1 - inset], projection))
  }
  return lines.join('')
}

export function sideArc(cx: number, cy: number, radius: number, z: number, projection: Projection, steps = 24): string {
  const [vx, vy] = towardViewer(projection)
  const facing = Math.atan2(vy, vx)
  const points: P2[] = []
  for (let step = 0; step <= steps; step++) {
    const angle = facing - Math.PI / 2 + (step / steps) * Math.PI
    points.push(iso([cx + radius * Math.cos(angle), cy + radius * Math.sin(angle), z], projection))
  }
  return pathOf(points)
}

function ringSeam(points: readonly P2[], z: number, projection: Projection): string {
  const count = points.length
  const counter = signedArea(points) > 0
  const [vx, vy] = towardViewer(projection)
  const facing = points.map(([ax, ay], index) => {
    const [bx, by] = points[(index + 1) % count]
    const dx = bx - ax
    const dy = by - ay
    const [nx, ny] = counter ? [dy, -dx] : [-dy, dx]
    return nx * vx + ny * vy > 1e-9
  })
  return runsOf(facing, true).map(run => pathOf(run.map(index => iso([points[index][0], points[index][1], z], projection)))).join('')
}
export const sideSeam = (plan: Plan, z: number, projection: Projection, steps = 8): string => ringSeam(ringOf(plan, steps), z, projection)

export function topTicks(from: number, to: number, step: number, every: number, edge: number, z: number, lengths: [number, number], projection: Projection): { minor: string; major: string } {
  const minor: string[] = []
  const major: string[] = []
  const first = Math.ceil(from / step) * step
  for (let at = first, index = Math.round(first / step); at <= to + 1e-9; at += step, index++) {
    const big = index % every === 0
    const length = big ? lengths[1] : lengths[0];
    (big ? major : minor).push(lineOnTop([at, edge], [at, edge + length], z, projection))
  }
  return { minor: minor.join(''), major: major.join('') }
}

export function radialTicks(cx: number, cy: number, radius: number, count: number, every: number, z: number, lengths: [number, number], projection: Projection, from = 0, span = Math.PI * 2): { minor: string; major: string } {
  const minor: string[] = []
  const major: string[] = []
  const closed = Math.abs(span - Math.PI * 2) < 1e-9
  const steps = closed ? count : count + 1
  for (let index = 0; index < steps; index++) {
    const angle = from + (index / count) * span
    const big = index % every === 0
    const inner = radius - (big ? lengths[1] : lengths[0])
    const sx = Math.sin(angle)
    const sy = -Math.cos(angle);
    (big ? major : minor).push(lineOnTop([cx + sx * inner, cy + sy * inner], [cx + sx * radius, cy + sy * radius], z, projection))
  }
  return { minor: minor.join(''), major: major.join('') }
}

export const haloOf = (plan: Plan, z: number, height: number, projection: Projection): string => slabOf(plan, z, height, projection).fill

/** A world-space offset as a screen-space offset. */
export function axisVector(projection: Projection, [dx, dy, dz]: P3): P2 {
  const origin = iso([0, 0, 0], projection)
  const moved = iso([dx, dy, dz], projection)
  return [moved[0] - origin[0], moved[1] - origin[1]]
}

const fine = (value: number) => Math.round(value * 100) / 100
export function translateAlong(projection: Projection, by: P3): string {
  const [x, y] = axisVector(projection, by)
  return `translate(${fine(x)} ${fine(y)})`
}

const thousandth = (value: number) => Math.round(value * 1000) / 1000
function axesAt(at: P2, z: number, projection: Projection) {
  const origin = iso([at[0], at[1], z], projection)
  const along = (point: P3): P2 => {
    const [px, py] = iso(point, projection)
    return [px - origin[0], py - origin[1]]
  }
  return { origin, x: along([at[0] + 1, at[1], z]), y: along([at[0], at[1] + 1, z]), z: along([at[0], at[1], z + 1]) }
}
const matrixOf = (u: P2, v: P2, origin: P2) =>
  `matrix(${thousandth(u[0])} ${thousandth(u[1])} ${thousandth(v[0])} ${thousandth(v[1])} ${thousandth(origin[0])} ${thousandth(origin[1])})`

/** A transform that lays text flat on a top face at `at`, `z`. */
export function topMatrix(at: P2, z: number, projection: Projection): string {
  const { origin, x, y } = axesAt(at, z, projection)
  return matrixOf(x, y, origin)
}

/** A transform that stands text on a vertical face whose normal is +y. */
export function sideMatrix(at: P2, z: number, projection: Projection): string {
  const { origin, x, z: up } = axesAt(at, z, projection)
  return matrixOf(x, [-up[0], -up[1]], origin)
}

export function fitProjection(points: readonly P3[], width: number, height: number, { pad = 24, azimuth = 45, elevation = 30 } = {}): Projection {
  const unit: Projection = { origin: [0, 0], scale: 1, azimuth, elevation }
  const flat = points.map(point => iso(point, unit))
  const xs = flat.map(([x]) => x)
  const ys = flat.map(([, y]) => y)
  const left = Math.min(...xs)
  const right = Math.max(...xs)
  const up = Math.min(...ys)
  const down = Math.max(...ys)
  const scale = Math.min((width - pad * 2) / (right - left), (height - pad * 2) / (down - up))
  return { origin: [width / 2 - ((left + right) / 2) * scale, height / 2 - ((up + down) / 2) * scale], scale, azimuth, elevation }
}

export const escapeXml = (text: string): string =>
  text.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;')

const attrs = (pairs: Record<string, string | undefined>): string =>
  Object.entries(pairs)
    .filter(([, value]) => value !== undefined)
    .map(([key, value]) => ` ${key}="${escapeXml(String(value))}"`)
    .join('')

export interface SolidStyle { tone?: Tone; crease?: Tone; halo?: boolean; lit?: boolean; className?: string; inner?: string }

/** One shaded solid: a paper fill, up to four side shades, a top, creases and an edge. */
export function solidSvg(paths: SolidPaths, { tone = 'hi', crease = 'faint', halo = false, lit = false, className, inner = '' }: SolidStyle = {}): string {
  const parts: string[] = []
  if (halo) parts.push(`<path class="iso-halo" d="${paths.fill}"/>`)
  parts.push(`<path class="iso-fill" d="${paths.fill}"/>`)
  paths.shades.forEach((d, shade) => {
    if (d) parts.push(`<path class="iso-shade" data-shade="${shade}" d="${d}"/>`)
  })
  if (paths.top) parts.push(`<path class="iso-top" d="${paths.top}"/>`)
  if (crease !== 'none' && paths.crease) parts.push(`<path class="iso-line iso-crease" data-tone="${crease}" d="${paths.crease}"/>`)
  if (crease !== 'none' && paths.bevel) parts.push(`<path class="iso-line iso-bevel" data-tone="${crease}" d="${paths.bevel}"/>`)
  if (inner) parts.push(inner)
  parts.push(`<path class="iso-line iso-edge" data-tone="${tone}" d="${paths.outline}"/>`)
  return `<g${attrs({ class: className ? `iso-solid ${className}` : 'iso-solid', 'data-lit': lit ? '' : undefined, 'data-seamless': paths.seamless ? '' : undefined })}>${parts.join('')}</g>`
}

export function lineSvg(d: string, { tone = 'lo' }: { tone?: Tone } = {}): string {
  if (!d) return ''
  return `<path class="iso-line" data-tone="${tone}" d="${d}"/>`
}

export function dotsSvg(points: readonly P2[], { size = 0.5, tone = 'mid' }: { size?: number; tone?: Tone } = {}): string {
  const dots = points.map(([x, y]) => `<circle cx="${tenth(x)}" cy="${tenth(y)}" r="${size}"/>`).join('')
  return `<g class="iso-dots" data-tone="${tone}">${dots}</g>`
}

export function faceTextSvg(transform: string, text: string, { size = 3, tone = 'mid', anchor = 'start', caps = false }: { size?: number; tone?: Tone; anchor?: 'start' | 'middle'; caps?: boolean } = {}): string {
  return `<text class="iso-face-text" data-tone="${tone}"${caps ? ' data-caps=""' : ''} transform="${transform}" font-size="${size}" text-anchor="${anchor}">${escapeXml(text)}</text>`
}

/* ── the sphere (from lathe.mjs) ── */

const LIGHT_UP = 1.2
const BANDS = [0, 0.2, 0.42, 0.62]
const dot3 = (a: P3, b: P3) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
const add3 = (a: P3, b: P3): P3 => [a[0] + b[0], a[1] + b[1], a[2] + b[2]]
const sub3 = (a: P3, b: P3): P3 => [a[0] - b[0], a[1] - b[1], a[2] - b[2]]
const mul3 = (a: P3, k: number): P3 => [a[0] * k, a[1] * k, a[2] * k]
const unit3 = (a: P3): P3 => {
  const length = Math.hypot(a[0], a[1], a[2]) || 1
  return [a[0] / length, a[1] / length, a[2] / length]
}
const cross3 = (a: P3, b: P3): P3 => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]

function frameAlong(o: P3, a: P3) {
  const axis = unit3(a)
  const helper: P3 = Math.abs(axis[2]) > 0.9 ? [1, 0, 0] : [0, 0, 1]
  const u = unit3(cross3(helper, axis))
  const v = cross3(axis, u)
  return { o, a: axis, u, v }
}

function pointOf(F: ReturnType<typeof frameAlong>, s: number, r: number, angle: number): P3 {
  const c = Math.cos(angle)
  const n = Math.sin(angle)
  return [
    F.o[0] + F.a[0] * s + r * (c * F.u[0] + n * F.v[0]),
    F.o[1] + F.a[1] * s + r * (c * F.u[1] + n * F.v[1]),
    F.o[2] + F.a[2] * s + r * (c * F.u[2] + n * F.v[2]),
  ]
}

/** A lit sphere: an outline plus three nested highlight caps. */
export function sphereOf(centre: P3, r: number, P: Projection, steps = 48): SolidPaths {
  const { sinA, cosA, sinE, cosE } = cameraOf(P)
  const V: P3 = [cosA * cosE, sinA * cosE, sinE]
  const L = unit3([-sinA, cosA, LIGHT_UP])
  const F = frameAlong(centre, V)
  const flat = (p: P3) => iso(p, P)
  const rim = Array.from({ length: steps }, (_, index) => pointOf(F, 0, r, (index / steps) * Math.PI * 2))
  const outline = pathOf(rim.map(flat), true)
  const capOf = (threshold: number) => {
    const points = rim.filter(p => dot3(sub3(p, centre), L) / r >= threshold).map(flat)
    const c = dot3(L, V)
    const LF = frameAlong(add3(centre, mul3(L, r * threshold)), L)
    const radius = r * Math.sqrt(Math.max(0, 1 - threshold * threshold))
    for (let index = 0; index < steps; index++) {
      const p = pointOf(LF, 0, radius, (index / steps) * Math.PI * 2)
      if (dot3(sub3(p, centre), V) >= -1e-9) points.push(flat(p))
    }
    if (c > threshold) points.push(flat(add3(centre, mul3(V, r))))
    return points.length > 2 ? pathOf(convexHull(points, 1e-9), true) : ''
  }
  const shades = [outline, capOf(BANDS[1]), capOf(BANDS[2]), capOf(BANDS[3])]
  return { fill: outline, outline, crease: '', top: '', shades, seamless: true }
}
