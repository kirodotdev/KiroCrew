/**
 * Geometry of the "How approvals work" figure: a two-bench ball run.
 *
 * The steel ball is one tool call. It enters from a hopper on the Kiro Agent
 * bench, where eight scope pins rise at once under one merge beam (the beam
 * rests on the tallest pin, so the strictest rule wins wherever it lives). A
 * turntable sends it to a cup (runs / refused inside Kiro Agent), to the trust
 * classifier, or across the request_permission bridge to the Kiro Crew bench:
 * the person-only latch, the deny-row feelers, the read-only sorter, the hook
 * press and the chat-mode selector, ending in a cup or at the approval card.
 *
 * `buildFigure` draws every part once, at rest, as SVG markup in painter's order
 * (three layers sorted by depth, cups split so the ball drops inside them).
 * `poseFor` turns a model run into one pose per step; the figure component moves
 * the tagged parts (`data-pin`, `data-beam`, `data-tt`, ...) between poses.
 */
import * as k from './isoKit'
import type { P2, P3, Projection, SolidPaths, Tone } from './isoKit'
import { LEVEL, MODES, SCOPES, run, type Case, type Edition, type Mode, type Part, type Result, type Scope } from './model'

// ---------- world ----------
export const WIDTH = 1040
export const HEIGHT = 370
const BY = 18 // track centre line
const RAIL_Z = 20 // rail top
const BALL_R = 4.2
const BZ = RAIL_Z + Math.sqrt(BALL_R * BALL_R - 4) // ball centre on two rails 4 apart
const KA = { x: -352, y: -66, w: 322, d: 136, r: 8 }
const CR = { x: 30, y: -66, w: 344, d: 136, r: 8 }
const PLATE_H = 10
const FOOT_H = 5

const HOP = -336
const RACK0 = -306
const RACK_STEP = 21
const DIV = -100
const CLS = -58
const LATCH = 64
const COMB = 104
const SORT = 142
const PRESS = 180
const REJ = 216
const SEL: P2 = [252, -26]
const FIN = 290
const CARD_X = 352
const TT_R = 10.5

type CupPart = 'cupKaRun' | 'cupKaRefused' | 'cupCrewRefused' | 'cupCrewRun'
const CUPS: Record<CupPart, P2> = {
  cupKaRun: [-140, 47],
  cupKaRefused: [-80, 47],
  cupCrewRefused: [196, 47],
  cupCrewRun: [312, 47],
}
const CUP_R = 10.5
const CUP_H = 14

const PIN_Z0 = 8
export const PIN_STEP = 8.5
const PIN_H = 5

export const P: Projection = k.fitProjection(
  [...k.boxCorners(KA, -PLATE_H - FOOT_H, 0), ...k.boxCorners(CR, -PLATE_H - FOOT_H, 0), [RACK0 - 16, -31, 76], [CARD_X - 10, -10, 40], [HOP, BY, 60]],
  WIDTH,
  HEIGHT,
  { pad: 18, azimuth: 71 },
)

const at = (p: P3) => k.iso(p, P)
const S = (paths: SolidPaths, style?: k.SolidStyle) => k.solidSvg(paths, style)
const L = (d: string, tone: Tone = 'lo') => k.lineSvg(d, { tone })
const D = (pts: P2[], style?: { size?: number; tone?: Tone }) => k.dotsSvg(pts, style)
const depth = (p: P3) => k.depthOf(p, P)
const deg = Math.PI / 180

/**
 * Words engraved on the figure. Short: they sit on plates a few units wide.
 * They are decorative texture at the drawing's scale (a few px tall); the figure
 * is aria-hidden, and the section names every part, scope, mode and edition in
 * readable text (readout, trace, parts list, case line).
 */
export interface EngravedLabels {
  agentBench: string
  agentBenchSub: string
  crewBench: string
  crewBenchSub: string
  scope: Record<Scope, string>
  trust: string
  mode: Record<Mode, string>
  edition: Record<Edition, string>
}

// ---------- turntables and spurs (shared by the drawing and the poses) ----------
const exitAngle = (from: number, to: P2) => Math.atan2(to[1] - BY, to[0] - from) / deg
const A_KA_RUN = exitAngle(DIV, CUPS.cupKaRun)
const A_KA_DENY = exitAngle(DIV, CUPS.cupKaRefused)
const A_CLS_UNSAFE = exitAngle(CLS, CUPS.cupKaRefused)
const A_REJ = exitAngle(REJ, CUPS.cupCrewRefused)
const A_FIN_RUN = exitAngle(FIN, CUPS.cupCrewRun)

interface Spur { start: P3; end: P3; cup: P2 }
function spurGeometry(cx: number, cup: P2) {
  const a = exitAngle(cx, cup) * deg
  const u: P2 = [Math.cos(a), Math.sin(a)]
  const n: P2 = [-u[1], u[0]]
  const s0 = TT_R + 0.6
  const s1 = Math.hypot(cup[0] - cx, cup[1] - BY) - CUP_R + 3.5
  const p = (s: number, o: number): P2 => [cx + u[0] * s + n[0] * o, BY + u[1] * s + n[1] * o]
  const spur: Spur = { start: [cx, BY, BZ], end: [...p(s1 - 1, 0), BZ], cup }
  return { p, s0, s1, spur }
}
const SPUR_FROM: Record<'divRun' | 'divDeny' | 'clsUnsafe' | 'rej' | 'finRun', [number, CupPart]> = {
  divRun: [DIV, 'cupKaRun'],
  divDeny: [DIV, 'cupKaRefused'],
  clsUnsafe: [CLS, 'cupKaRefused'],
  rej: [REJ, 'cupCrewRefused'],
  finRun: [FIN, 'cupCrewRun'],
}
const SPURS = Object.fromEntries(
  Object.entries(SPUR_FROM).map(([name, [cx, cup]]) => [name, spurGeometry(cx, CUPS[cup]).spur]),
) as Record<keyof typeof SPUR_FROM, Spur>

/** The two rails across a turntable at `angle`, far rail first. */
export function ttRailPaths(cx: number, angle: number): SolidPaths[] {
  const a = angle * deg
  const u: P2 = [Math.cos(a), Math.sin(a)]
  const n: P2 = [-u[1], u[0]]
  const quad = (o0: number, o1: number): P2[] => {
    const p = (s: number, o: number): P2 => [cx + u[0] * s + n[0] * o, BY + u[1] * s + n[1] * o]
    return [p(-TT_R + 0.4, o0), p(TT_R - 0.4, o0), p(TT_R - 0.4, o1), p(-TT_R + 0.4, o1)]
  }
  return [quad(-4.4, -2), quad(2, 4.4)]
    .sort((q1, q2) => depth([...q1[0], 0]) + depth([...q1[2], 0]) - depth([...q2[0], 0]) - depth([...q2[2], 0]))
    .map(ring => k.extrude(ring, RAIL_Z - 2, 2, P, { bevel: 0.3 }))
}

/** Path slots of one rail solid, in paint order. The figure fills them per frame. */
export const RAIL_SLOTS = ['fill', 'shade0', 'shade1', 'shade2', 'shade3', 'top', 'crease', 'bevel', 'edge'] as const
export function railSlotPaths(paths: SolidPaths): Record<typeof RAIL_SLOTS[number], string> {
  return {
    fill: paths.fill,
    shade0: paths.shades[0], shade1: paths.shades[1], shade2: paths.shades[2], shade3: paths.shades[3],
    top: paths.top, crease: paths.crease, bevel: paths.bevel ?? '', edge: paths.outline,
  }
}
function railSkeleton(cx: number, angle: number): string {
  // Fixed slots (one path per class) so a turn only rewrites `d` attributes.
  return ttRailPaths(cx, angle).map((paths, i) => {
    const d = railSlotPaths(paths)
    return `<g class="iso-solid" data-rail="${i}">`
      + `<path class="iso-fill" data-slot="fill" d="${d.fill}"/>`
      + [0, 1, 2, 3].map(s => `<path class="iso-shade" data-shade="${s}" data-slot="shade${s}" d="${d[`shade${s}` as 'shade0']}"/>`).join('')
      + `<path class="iso-top" data-slot="top" d="${d.top}"/>`
      + `<path class="iso-line iso-crease" data-tone="faint" data-slot="crease" d="${d.crease}"/>`
      + `<path class="iso-line iso-bevel" data-tone="faint" data-slot="bevel" d="${d.bevel}"/>`
      + `<path class="iso-line iso-edge" data-tone="hi" data-slot="edge" d="${d.edge}"/>`
      + '</g>'
  }).join('')
}

// ---------- moving-part anchors the figure needs ----------
export const SEL_ANG: Record<Mode, number> = { normal: -60, trust_reads: -30, trust: 0, yolo: 30, afm: 60 }
export const BALL0: P3 = [HOP + 12, BY, BZ]
export const ANCHOR = {
  clsHead: [CLS, -17, 23.4] as P3,
  key: [LATCH - 5, -37, 18.4] as P3,
  sel: SEL,
  rodDx: 8,
  cardRise: 17,
  ramDrop: 5.2,
  feelDrop: 1.4,
  gateRise: 9,
  flagRise: 7,
}
export const TURNTABLES = { diverter: DIV, classifier: CLS, reject: REJ, final: FIN } as const

/** The needle / key / pointer: a short line on a top face, turned by `angle` degrees. */
export function needlePath(angle: number): string {
  const a = angle * deg
  const [hx, hy, hz] = ANCHOR.clsHead
  return k.lineOnTop([hx - Math.sin(a) * 1.4, hy + Math.cos(a) * 1.4], [hx + Math.sin(a) * 6.6, hy - Math.cos(a) * 6.6], hz + 0.2, P)
}
export function keyPath(angle: number): string {
  const a = angle * deg
  const [kx, ky, kz] = ANCHOR.key
  return k.lineOnTop([kx - Math.sin(a) * 2.6, ky + Math.cos(a) * 2.6], [kx + Math.sin(a) * 2.6, ky - Math.cos(a) * 2.6], kz, P)
}
export function pointerPath(angle: number): string {
  const a = angle * deg
  const [sx, sy] = SEL
  return k.lineOnTop([sx, sy - 2], [sx + Math.sin(a) * 8.6, sy - 2 - Math.cos(a) * 8.6], 17, P)
}
export const along = (by: P3): string => k.translateAlong(P, by)

// ---------- the drawing ----------
type Layer = 'floor' | 'back' | 'front'
interface Item { key: number; part: Part | null; svg: string }

export function buildFigure(labels: EngravedLabels): string {
  const items: Record<Layer, Item[]> = { floor: [], back: [], front: [] }
  const put = (layer: Layer, key: P3 | number, part: Part | null, svg: string) =>
    items[layer].push({ key: typeof key === 'number' ? key : depth(key), part, svg })
  const byDepth = (pts: P2[]) => [...pts].sort((a, b) => depth([a[0], a[1], 0]) - depth([b[0], b[1], 0]))
  const tag = (plan: k.Plan, z: number, text: string, size = 2.1) => {
    // a small engraved name plate lying on a top face
    const out = [S(k.slabOf(plan, z, 0.7, P, 3, 0.3), { tone: 'lo', crease: 'none' })]
    out.push(L(k.planOutline(k.insetPlan(plan, 0.8), z + 0.7, P, 3), 'faint'))
    out.push(k.faceTextSvg(k.topMatrix([plan.x + plan.w / 2, plan.y + plan.d / 2 + size * 0.36], z + 0.7, P), text, { size, tone: 'mid', anchor: 'middle', caps: true }))
    return out.join('')
  }
  const faceTag = (x0: number, x1: number, y: number, z0: number, z1: number, text: string, size = 2.2) =>
    // engraved text on a vertical front face (normal +y)
    k.faceTextSvg(k.sideMatrix([(x0 + x1) / 2, y], (z0 + z1) / 2 - size * 0.36, P), text, { size, tone: 'mid', anchor: 'middle' })
  const voidPath = (d: string) => `<path class="pa-void" d="${d}"/>`

  // ---------- plates ----------
  function plate(plan: k.Plan, name: string, sub: string) {
    const out = [`<path class="iso-halo" d="${k.haloOf(plan, -PLATE_H - FOOT_H, PLATE_H, P)}"/>`]
    for (const [x, y] of byDepth(k.corners(plan, 24))) {
      out.push(S(k.cylinder(x, y, 7.5, -PLATE_H - FOOT_H, 1.6, P, 28), { tone: 'lo' }))
      out.push(S(k.cylinder(x, y, 5.8, -PLATE_H - FOOT_H + 1.6, FOOT_H - 1.6, P, 28), { tone: 'mid' }))
    }
    out.push(S(k.slabOf(plan, -PLATE_H, PLATE_H, P, 8, 1.6), { tone: 'mid', inner: L(k.sideSeam(plan, -PLATE_H + 3, P, 8), 'faint') }))
    out.push(L(k.planOutline(k.insetPlan(plan, 5), 0, P), 'lo'))
    const screws = k.corners(plan, 11)
    out.push(L(screws.map(([x, y]) => k.ring(x, y, 2.4, 0, P, 16)).join(''), 'lo'))
    out.push(D(screws.map(([x, y]) => at([x, y, 0])), { size: 0.55 }))
    // ruler strip along the front edge
    const strip = { x: plan.x + 74, y: plan.y + plan.d - 12, w: plan.w - 96, d: 6, r: 1 }
    out.push(S(k.slabOf(strip, 0, 0.6, P, 3), { tone: 'lo', crease: 'none' }))
    const t = k.topTicks(strip.x + 3, strip.x + strip.w - 3, 4, 5, strip.y + 0.6, 0.6, [1.8, 3.4], P)
    out.push(L(t.minor, 'lo'), L(t.major, 'mid'))
    out.push(D([at([strip.x + 1.6, strip.y + 3, 0.6]), at([strip.x + strip.w - 1.6, strip.y + 3, 0.6])], { size: 0.45 }))
    // bench name plate, front left
    const lp = { x: plan.x + 14, y: plan.y + plan.d - 22, w: 52, d: 14, r: 1.5 }
    out.push(S(k.slabOf(lp, 0, 0.9, P, 4, 0.4), { tone: 'lo' }))
    out.push(L(k.planOutline(k.insetPlan(lp, 1.4), 0.9, P, 4), 'faint'))
    out.push(k.faceTextSvg(k.topMatrix([lp.x + 4, lp.y + 6.4], 0.9, P), name, { size: 4.2, tone: 'hi', caps: true }))
    out.push(k.faceTextSvg(k.topMatrix([lp.x + 4, lp.y + 11.2], 0.9, P), sub, { size: 2.4, tone: 'mid' }))
    out.push(D([at([lp.x + lp.w - 3, lp.y + 3, 0.9]), at([lp.x + lp.w - 3, lp.y + lp.d - 3, 0.9])], { size: 0.45 }))
    return out.join('')
  }

  // ---------- track ----------
  const BACK_RAIL = { y: BY - 4.4, d: 2.4 }
  const FRONT_RAIL = { y: BY + 2, d: 2.4 }
  const railRun = (x0: number, x1: number, which: 'back' | 'front', tone: Tone = 'mid') => {
    const r = which === 'back' ? BACK_RAIL : FRONT_RAIL
    return S(k.slabOf({ x: x0, y: r.y, w: x1 - x0, d: r.d, r: 0.6 }, RAIL_Z - 2, 2, P, 3, 0.3), { tone, crease: 'faint' })
  }
  const railPost = (x: number) => {
    const out: string[] = []
    out.push(S(k.cylinder(x, BY, 3.2, 0, 1.4, P, 20), { tone: 'lo' }))
    out.push(S(k.cylinder(x, BY, 1.7, 1.4, RAIL_Z - 2 - 1.6 - 1.4, P, 16), { tone: 'mid', crease: 'none' }))
    const br = { x: x - 3, y: BY - 6.4, w: 6, d: 12.8, r: 1 }
    out.push(S(k.slabOf(br, RAIL_Z - 3.6, 1.6, P, 2, 0.3), { tone: 'mid' }))
    out.push(D([at([x, br.y + 0.9, RAIL_Z - 2]), at([x, br.y + br.d - 0.9, RAIL_Z - 2])], { size: 0.4 }))
    put('back', [x, BY, 6], null, out.join(''))
  }
  // main track, with gaps where the turntables sit
  const trackSegments = (from: number, to: number): [number, number][] => {
    const cuts = [DIV, CLS, REJ, FIN].filter(x => x > from && x < to).sort((a, b) => a - b)
    const segs: [number, number][] = []
    let x = from
    for (const c of cuts) {
      segs.push([x, c - TT_R - 0.6])
      x = c + TT_R + 0.6
    }
    segs.push([x, to])
    return segs
  }
  for (const [a, b] of [...trackSegments(KA.x + 22, KA.x + KA.w - 4), ...trackSegments(CR.x + 4, CARD_X + 4)]) {
    put('back', [(a + b) / 2, BACK_RAIL.y, RAIL_Z], null, railRun(a, b, 'back'))
    put('front', [(a + b) / 2, FRONT_RAIL.y, RAIL_Z], null, railRun(a, b, 'front'))
  }
  for (const x of [-318, -262, -206, -160, -124, -40, 40, 84, 124, 160, 236, 268, 330]) railPost(x)

  // ---------- turntable switches ----------
  const turntable = (cx: number, part: Part, marks: number[]) => {
    const out: string[] = []
    out.push(S(k.cylinder(cx, BY, TT_R + 2.6, 0, 2, P, 40), { tone: 'lo' }))
    out.push(S(k.cylinder(cx, BY, TT_R + 0.6, 2, 11, P, 48), { tone: 'mid', inner: L(k.sideArc(cx, BY, TT_R + 0.6, 7, P, 32), 'faint') }))
    out.push(L(k.knurl(cx, BY, TT_R + 0.6, 9, 13, 40, P, 0.3), 'lo'))
    out.push(S(k.cylinder(cx, BY, TT_R, 13, RAIL_Z - 2 - 13, P, 56, 0.5), { tone: 'hi', crease: 'lo' }))
    const t = k.radialTicks(cx, BY, TT_R - 0.6, 36, 3, RAIL_Z - 2, [0.9, 1.8], P)
    out.push(L(t.minor, 'faint'), L(t.major, 'lo'))
    // detent marks for each exit, on the base flange
    for (const m of marks) {
      const a = m * deg
      out.push(L(k.lineOnTop([cx + Math.cos(a) * (TT_R + 0.9), BY + Math.sin(a) * (TT_R + 0.9)], [cx + Math.cos(a) * (TT_R + 2.4), BY + Math.sin(a) * (TT_R + 2.4)], 2, P), 'hi'))
    }
    put('back', [cx, BY, 8], part, out.join(''))
    put('back', [cx, BY, 19], part, `<g data-tt="${part}">${railSkeleton(cx, 0)}</g>` + D([at([cx, BY, RAIL_Z])], { size: 0.8, tone: 'hi' }))
  }
  turntable(DIV, 'diverter', [0, A_KA_RUN, A_KA_DENY])
  turntable(CLS, 'classifier', [0, A_CLS_UNSAFE])
  turntable(REJ, 'reject', [0, A_REJ])
  turntable(FIN, 'final', [0, A_FIN_RUN])

  // spurs from a turntable rim to a cup
  for (const [cx, cup] of Object.values(SPUR_FROM)) {
    const { p, s0, s1 } = spurGeometry(cx, CUPS[cup])
    const quads = ([[-4.4, -2], [2, 4.4]] as const).map(([o0, o1]) => [p(s0, o0), p(s1, o0), p(s1, o1), p(s0, o1)])
    const rails = quads.map(ringPts => S(k.extrude(ringPts, RAIL_Z - 2, 2, P, { bevel: 0.3 }), { tone: 'mid' })).join('')
    // post under the spur's far end
    const e = p(s1 - 7, 0)
    put('back', [e[0], e[1], 4], cup, S(k.cylinder(e[0], e[1], 3, 0, 1.4, P, 20), { tone: 'lo' }) + S(k.cylinder(e[0], e[1], 1.6, 1.4, RAIL_Z - 2 - 1.4, P, 16), { tone: 'mid', crease: 'none' }))
    put('back', [...p((s0 + s1) / 2, 0), RAIL_Z], cup, rails)
  }

  // ---------- cups (outcome bins) ----------
  const cup = ([cx, cy]: P2, part: CupPart) => {
    const top = CUP_H
    const [vx, vy] = k.towardViewer(P)
    const face = Math.atan2(vy, vx)
    const arc = (r: number, z: number, from: number, to: number, n = 40) =>
      Array.from({ length: n + 1 }, (_, i) => at([cx + r * Math.cos(from + ((to - from) * i) / n), cy + r * Math.sin(from + ((to - from) * i) / n), z]))
    const body = k.cylinder(cx, cy, CUP_R, 0, top, P, 56, 0)
    const inR = CUP_R - 1.6
    // back: paper fill, rim top, the dark inside with its far wall
    const back: string[] = []
    back.push(`<path class="iso-halo pa-halo-soft" d="${k.haloOf({ x: cx - CUP_R, y: cy - CUP_R, w: CUP_R * 2, d: CUP_R * 2, r: CUP_R }, 0, 1, P)}"/>`)
    back.push(`<path class="iso-fill" d="${body.fill}"/>`)
    back.push(`<path class="iso-top" d="${k.pathOf(arc(CUP_R, top, 0, Math.PI * 2, 64), true)}"/>`)
    back.push(voidPath(k.pathOf(arc(inR, top, 0, Math.PI * 2, 64), true)))
    back.push(`<path class="pa-wall" d="${k.pathOf([...arc(inR, top, face + Math.PI / 2, face + (3 * Math.PI) / 2), ...arc(inR, 3, face + (3 * Math.PI) / 2, face + Math.PI / 2)], true)}"/>`)
    back.push(L(k.pathOf(arc(inR, top, 0, Math.PI * 2, 64), true), 'lo'))
    put('back', [cx, cy - CUP_R, 4], part, back.join(''))
    // front: the near wall and the near half of the rim, drawn after the ball
    const front: string[] = []
    front.push(`<path class="iso-fill" d="${k.pathOf([...arc(CUP_R, top, face - Math.PI / 2, face + Math.PI / 2), ...arc(CUP_R, 0, face + Math.PI / 2, face - Math.PI / 2)], true)}"/>`)
    body.shades.forEach((d, i) => { if (d) front.push(`<path class="iso-shade" data-shade="${i}" d="${d}"/>`) })
    front.push(`<path class="iso-top" d="${k.pathOf([...arc(CUP_R, top, face - Math.PI / 2, face + Math.PI / 2), ...arc(inR, top, face + Math.PI / 2, face - Math.PI / 2)], true)}"/>`)
    front.push(L(k.pathOf(arc(inR, top, face - Math.PI / 2, face + Math.PI / 2)), 'lo'))
    front.push(L(k.sideArc(cx, cy, CUP_R, 4, P, 40), 'faint'))
    front.push(`<path class="iso-line iso-edge" data-tone="hi" d="${body.outline}"/>`)
    // the bin's lamp: lights in the outcome colour
    const lamp: P2 = [cx + Math.cos(face) * (CUP_R + 4.5), cy + Math.sin(face) * (CUP_R + 4.5)]
    front.push(S(k.cylinder(lamp[0], lamp[1], 2.6, 0, 1.2, P, 20), { tone: 'mid' }))
    front.push(`<g class="pa-lamp" data-lamp="${part}">${S(k.cylinder(lamp[0], lamp[1], 1.6, 1.2, 1.4, P, 20, 0.3), { tone: 'hi' })}</g>`)
    put('front', [cx, cy + CUP_R, 4], part, `<g class="iso-solid">${front.join('')}</g>`)
  }
  for (const part of Object.keys(CUPS) as CupPart[]) cup(CUPS[part], part)

  // ---------- hopper (the call enters) ----------
  {
    const out: string[] = []
    const base = { x: HOP - 10, y: BY - 10, w: 20, d: 20, r: 2.5 }
    out.push(S(k.slabOf(base, 0, RAIL_Z - 2, P, 4, 0.6), { tone: 'mid', inner: L(k.sideSeam(base, 6, P, 4), 'faint') }))
    out.push(D(k.corners(base, 2.6).map(([x, y]) => at([x, y, RAIL_Z - 2])), { size: 0.45 }))
    out.push(S(k.cylinder(HOP, BY, 8.6, RAIL_Z - 2, 3, P, 40), { tone: 'mid' }))
    out.push(S(k.cylinder(HOP, BY, 7, RAIL_Z + 1, 30, P, 48), { tone: 'mid', crease: 'none', inner: L([30, 40].map(z => k.sideArc(HOP, BY, 7, z, P, 28)).join(''), 'faint') }))
    out.push(S(k.cylinder(HOP, BY, 8.2, RAIL_Z + 31, 3.4, P, 40, 0.5), { tone: 'mid' }))
    out.push(L(k.knurl(HOP, BY, 8.2, RAIL_Z + 31, RAIL_Z + 34.4, 40, P, 0.3), 'lo'))
    out.push(voidPath(k.pathOf(k.circleRing(HOP, BY, 5.6, 40).map(([x, y]) => at([x, y, RAIL_Z + 34.4])), true)))
    out.push(S(k.sphereOf([HOP, BY, RAIL_Z + 33.2], 4.2, P), { tone: 'mid' }))
    // release knob on the side
    out.push(S(k.slabOf({ x: HOP - 1.6, y: BY + 7, w: 3.2, d: 4, r: 0.8 }, RAIL_Z + 8, 4, P, 2), { tone: 'mid', crease: 'none' }))
    out.push(S(k.cylinder(HOP, BY + 12.6, 3, RAIL_Z + 6.6, 6.8, P, 24), { tone: 'mid' }))
    out.push(L(k.knurl(HOP, BY + 12.6, 3, RAIL_Z + 6.6, RAIL_Z + 13.4, 20, P), 'lo'))
    put('back', [HOP, BY - 4, 10], 'hopper', out.join(''))
  }

  // ---------- scope rack: one pin per scope, all read at once ----------
  const colX = (i: number) => RACK0 + i * RACK_STEP
  const PIN_Y = -33
  const PIN_D = 7
  {
    const bed = { x: RACK0 - 22, y: -50, w: RACK_STEP * 7 + 44, d: 34, r: 2 }
    const out = [S(k.slabOf(bed, 0, 4, P, 4, 0.6), { tone: 'mid', inner: L(k.sideSeam(bed, 2, P, 4), 'faint') })]
    out.push(D(k.corners(bed, 3).map(([x, y]) => at([x, y, 4])), { size: 0.45 }))
    put('back', [bed.x + bed.w / 2, bed.y, 0], 'rack', out.join(''))
  }
  SCOPES.forEach((scope, i) => {
    const cx = colX(i)
    const part: Part = scope === 'afm' ? 'afmpin' : 'rack'
    const out: string[] = []
    out.push(S(k.slabOf({ x: cx - 7, y: -46, w: 14, d: 28, r: 1.5 }, 4, 4, P, 3, 0.5), { tone: 'mid' }))
    out.push(S(k.slabOf({ x: cx - 5, y: -44, w: 10, d: 4, r: 0.8 }, 8, 54, P, 3, 0.4), { tone: 'mid' }))
    // slot on the guide's front face: a closed outline
    const slot: P3[] = []
    for (let j = 0; j <= 10; j++) slot.push([cx + 1.3 * Math.cos(Math.PI + (j / 10) * Math.PI), -40, 14 - 1.3 * Math.sin((j / 10) * Math.PI)])
    for (let j = 0; j <= 10; j++) slot.push([cx + 1.3 * Math.cos((j / 10) * Math.PI), -40, 56 + 1.3 * Math.sin((j / 10) * Math.PI)])
    out.push(voidPath(k.pathOf(slot.map(at), true)))
    out.push(L(k.pathOf(slot.map(at), true), 'lo'))
    // level dots beside the slot: none, evaluate, allow, ask, deny
    out.push(D([0, 1, 2, 3, 4].map(l => at([cx + 3.4, -40, PIN_Z0 + l * PIN_STEP + PIN_H / 2])), { size: 0.5, tone: 'mid' }))
    out.push(S(k.slabOf({ x: cx - 4.4, y: -44.6, w: 8.8, d: 5.2, r: 0.8 }, 62, 1.6, P, 3, 0.3), { tone: 'mid' }))
    out.push(tag({ x: cx - 6.4, y: -25.2, w: 12.8, d: 6, r: 0.8 }, 8, labels.scope[scope], 2.1))
    put('back', [cx, -44, 30], part, out.join(''))
    // the pin itself, lifted per case
    const pin = { x: cx - 4, y: PIN_Y, w: 8, d: PIN_D, r: 1 }
    const pinSvg = S(k.slabOf(pin, PIN_Z0, PIN_H, P, 3, 0.5), { tone: 'hi', crease: 'lo' }) + D([at([cx, PIN_Y + PIN_D / 2, PIN_Z0 + PIN_H])], { size: 0.5, tone: 'mid' })
    put('back', [cx, PIN_Y, 31], part, `<g data-pin="${i}">${pinSvg}</g>`)
  })
  // merge beam on two guide posts: it rests on the tallest pin
  {
    const BEAM_X0 = colX(0) - 14
    const BEAM_X1 = colX(7) + 14
    const BEAM_Z0 = PIN_Z0 + PIN_H
    for (const px of [BEAM_X0 - 6, BEAM_X1 + 6]) {
      const out: string[] = []
      out.push(S(k.cylinder(px, PIN_Y + PIN_D / 2, 5, 4, 3, P, 28), { tone: 'mid' }))
      out.push(S(k.cylinder(px, PIN_Y + PIN_D / 2, 2.4, 7, 64, P, 24), { tone: 'mid', crease: 'none' }))
      out.push(S(k.cylinder(px, PIN_Y + PIN_D / 2, 3.4, 71, 2, P, 24), { tone: 'mid' }))
      put('back', [px, PIN_Y - 2, 34], 'beam', out.join(''))
    }
    const out: string[] = []
    const beam = { x: BEAM_X0, y: PIN_Y, w: BEAM_X1 - BEAM_X0, d: PIN_D, r: 1.4 }
    out.push(S(k.slabOf(beam, BEAM_Z0, 5, P, 3, 0.6), { tone: 'hi', crease: 'lo', inner: L(k.sideSeam(beam, BEAM_Z0 + 2.5, P, 3), 'faint') }))
    for (const px of [BEAM_X0 - 6, BEAM_X1 + 6]) {
      out.push(S(k.slabOf({ x: px === BEAM_X0 - 6 ? px : BEAM_X1, y: PIN_Y + 1, w: 6, d: PIN_D - 2, r: 0.6 }, BEAM_Z0 + 1, 3, P, 2), { tone: 'mid', crease: 'none' }))
      out.push(S(k.cylinder(px, PIN_Y + PIN_D / 2, 4.6, BEAM_Z0 - 1, 7, P, 28, 0.4), { tone: 'mid' }))
    }
    out.push(D([0.2, 0.4, 0.6, 0.8].map(f => at([BEAM_X0 + f * (BEAM_X1 - BEAM_X0), PIN_Y + PIN_D, BEAM_Z0 + 5])), { size: 0.45 }))
    // pointer on the right bushing, reading the scale plate
    out.push(S(k.slabOf({ x: BEAM_X1 + 10, y: PIN_Y - 1.6, w: 9, d: 2.2, r: 0.5 }, BEAM_Z0 + 1.8, 1.4, P, 2), { tone: 'hi', lit: true, crease: 'none' }))
    put('back', [BEAM_X1, PIN_Y, 40], 'beam', `<g data-beam>${out.join('')}</g>`)
    // the scale the pointer reads: rule effects, as written in a permission file
    const sx0 = BEAM_X1 + 12
    const fy = PIN_Y - 2
    const sc = { x: sx0, y: fy - 4, w: 20, d: 4, r: 0.8 }
    const s = [S(k.slabOf({ x: sx0 - 2, y: fy - 7, w: 24, d: 9, r: 1.4 }, 4, 3, P, 3, 0.4), { tone: 'mid' })]
    const lv = ['none', 'evaluate', 'allow', 'ask', 'deny']
    const ticks = lv.map((_, l) => L(k.segment([sx0 + 4, fy, BEAM_Z0 + l * PIN_STEP + 2.5], [sx0 + 8, fy, BEAM_Z0 + l * PIN_STEP + 2.5], P), l === 4 ? 'hi' : 'mid')).join('')
    const names = lv.map((name, l) => k.faceTextSvg(k.sideMatrix([sx0 + 9.4, fy], BEAM_Z0 + l * PIN_STEP + 2.5 - 0.7, P), name, { size: 2, tone: 'mid', caps: true })).join('')
    const spine = L(k.segment([sx0 + 4, fy, BEAM_Z0 + 2.5], [sx0 + 4, fy, BEAM_Z0 + 4 * PIN_STEP + 2.5], P), 'lo')
    s.push(S(k.slabOf(sc, 7, 58, P, 3, 0.4), { tone: 'mid', inner: ticks + spine }))
    s.push(names)
    s.push(D([at([sx0 + 2, fy, 62]), at([sx0 + 18, fy, 62]), at([sx0 + 2, fy, 10]), at([sx0 + 18, fy, 10])], { size: 0.4 }))
    put('back', depth([BEAM_X1, PIN_Y - 12, 20]), 'beam', s.join(''))
  }

  // ---------- classifier head (behind its turntable) ----------
  {
    const out: string[] = []
    const cx = CLS
    const cy = -16
    const ped = { x: cx - 12, y: cy - 12, w: 24, d: 22, r: 3 }
    out.push(S(k.slabOf(ped, 0, 10, P, 5, 0.6), { tone: 'mid', inner: L(k.sideSeam(ped, 4, P, 5), 'faint') }))
    out.push(S(k.cylinder(cx, cy - 1, 10, 10, 12, P, 56, 0.6), { tone: 'mid', inner: L(k.sideArc(cx, cy - 1, 10, 14, P, 40), 'faint') }))
    out.push(L(k.knurl(cx, cy - 1, 10, 18, 22, 56, P, 0.3), 'lo'))
    out.push(S(k.cylinder(cx, cy - 1, 8.4, 22, 1.4, P, 56), { tone: 'hi', crease: 'lo' }))
    const t = k.radialTicks(cx, cy - 1, 7.8, 12, 3, 23.4, [0.9, 1.9], P, -Math.PI / 2, Math.PI)
    out.push(L(t.minor, 'lo'), L(t.major, 'mid'))
    out.push(L(k.ring(cx, cy - 1, 1.4, 23.4, P, 16), 'mid'))
    out.push(k.faceTextSvg(k.topMatrix([cx, cy + 3.6], 23.4, P), labels.trust, { size: 1.7, tone: 'lo', anchor: 'middle', caps: true }))
    out.push(D(k.corners(ped, 2.6).map(([x, y]) => at([x, y, 10])), { size: 0.45 }))
    out.push(`<path class="iso-line pa-needle" data-tone="hi" data-needle d="${needlePath(0)}"/>`)
    put('back', [cx, cy - 6, 12], 'classifier', out.join(''))
  }

  // ---------- handoff bridge: request_permission ----------
  {
    const x0 = KA.x + KA.w - 14
    const x1 = CR.x + 14
    for (const [a, b] of [[x0 - 4, x0 + 10], [x1 - 10, x1 + 4]]) {
      const ab = { x: a, y: BY - 9, w: b - a, d: 18, r: 1.4 }
      put('back', [(a + b) / 2, BY - 9, 6], 'chute', S(k.slabOf(ab, 0, 11.6, P, 3, 0.5), { tone: 'mid' }) + D(k.corners(ab, 2.4).map(([x, y]) => at([x, y, 11.6])), { size: 0.45 }))
    }
    const back = { x: x0, y: BY - 9, w: x1 - x0, d: 2.4, r: 0.5 }
    put('back', [0, back.y, 14], 'chute', S(k.slabOf(back, 11.6, 6.4, P, 2, 0.3), { tone: 'mid' }))
    put('back', [0, BACK_RAIL.y, RAIL_Z], 'chute', railRun(x0, x1, 'back', 'hi'))
    put('front', [0, FRONT_RAIL.y, RAIL_Z], 'chute', railRun(x0, x1, 'front', 'hi'))
    const front = { x: x0, y: BY + 6.6, w: x1 - x0, d: 2.4, r: 0.5 }
    const fr = [S(k.slabOf(front, 11.6, 6.4, P, 2, 0.3), { tone: 'mid' })]
    const ties: string[] = []
    for (let x = x0 + 6; x < x1 - 4; x += 10) ties.push(S(k.slabOf({ x: x - 1.2, y: BY - 6.6, w: 2.4, d: 13.2, r: 0.4 }, 16, 2, P, 2), { tone: 'lo', crease: 'none' }))
    put('back', [0, BY, 16], 'chute', ties.join(''))
    // manifest plate on the front girder, with two tag lamps
    const mp = { x: -17, y: BY + 9, w: 34, d: 1.2, r: 0.3 }
    fr.push(S(k.slabOf(mp, 10.6, 8, P, 2, 0.2), { tone: 'lo', crease: 'none' }))
    fr.push(faceTag(-17, 17, BY + 10.2, 10.6, 18.6, 'request_permission', 2.1))
    fr.push(D([at([-15.6, BY + 10.2, 17.4]), at([15.6, BY + 10.2, 17.4]), at([-15.6, BY + 10.2, 11.8]), at([15.6, BY + 10.2, 11.8])], { size: 0.35 }))
    for (const [x, name] of [[-22, 'auto'], [22, 'consent']] as const) {
      fr.push(S(k.cylinder(x, BY + 7.8, 1.9, 18, 0.8, P, 20), { tone: 'mid' }))
      fr.push(`<g class="pa-lamp" data-tag="${name}">${S(k.cylinder(x, BY + 7.8, 1.3, 18.8, 1.2, P, 20, 0.3), { tone: 'hi' })}</g>`)
    }
    put('front', [0, BY + 8, 14], 'chute', fr.join(''))
  }

  // ---------- Crew: person-only latch with edition key + lock rod ----------
  {
    const ROD = { x: LATCH + 8, y: -9, w: FIN - LATCH - 8 + 6, d: 3, r: 1 }
    const out: string[] = []
    const blk = { x: LATCH - 14, y: -48, w: 28, d: 22, r: 2.5 }
    out.push(S(k.slabOf(blk, 0, 14, P, 5, 0.8), { tone: 'mid', inner: L(k.sideSeam(blk, 5, P, 5), 'faint') }))
    out.push(D(k.corners(blk, 2.6).map(([x, y]) => at([x, y, 14])), { size: 0.45 }))
    // key switch
    out.push(S(k.cylinder(LATCH - 5, -37, 5, 14, 2, P, 36), { tone: 'mid' }))
    out.push(S(k.cylinder(LATCH - 5, -37, 3.6, 16, 2.4, P, 36, 0.4), { tone: 'hi', crease: 'lo' }))
    out.push(k.faceTextSvg(k.topMatrix([LATCH - 12.6, -30.2], 14, P), labels.edition.oss, { size: 1.9, tone: 'lo' }))
    out.push(k.faceTextSvg(k.topMatrix([LATCH - 2.8, -30.2], 14, P), labels.edition.lts, { size: 1.9, tone: 'lo' }))
    // latch housing where the rod leaves
    out.push(S(k.slabOf({ x: LATCH + 2, y: -14, w: 10, d: 13, r: 1.5 }, 0, 9, P, 3, 0.5), { tone: 'mid' }))
    out.push(S(k.slabOf({ x: LATCH + 4, y: -26, w: 6, d: 12, r: 1 }, 6, 3, P, 2, 0.3), { tone: 'mid' }))
    put('back', [LATCH, -40, 8], 'latch', out.join(''))
    put('back', [LATCH - 5, -37, 19], 'latch', `<path class="iso-line pa-needle" data-tone="hi" data-key d="${keyPath(-30)}"/>`)
    // rod standoffs
    const st: string[] = []
    for (const x of [LATCH + 40, SORT, PRESS + 22, REJ + 22, FIN - 18]) {
      st.push(S(k.slabOf({ x: x - 3, y: ROD.y - 2, w: 6, d: ROD.d + 4, r: 1 }, 0, 3, P, 2, 0.3), { tone: 'lo' }), S(k.slabOf({ x: x - 3, y: ROD.y - 2, w: 6, d: 1.4, r: 0.4 }, 3, 4.6, P, 2), { tone: 'mid', crease: 'none' }))
    }
    put('back', [LATCH + 120, ROD.y - 2, 2], 'latch', st.join(''))
    // the lock rod: slides +x when the latch engages
    const rod = [S(k.slabOf(ROD, 4, 3, P, 3, 0.4), { tone: 'hi', crease: 'lo' })]
    // shutter on the rod at the sorter window
    rod.push(S(k.slabOf({ x: SORT - 10, y: ROD.y - 1.2, w: 7, d: 1.2, r: 0.3 }, 4, 10, P, 2, 0.2), { tone: 'hi', crease: 'lo' }))
    rod.push(D([at([ROD.x + 3, ROD.y + 1.5, 7]), at([ROD.x + ROD.w - 3, ROD.y + 1.5, 7])], { size: 0.45 }))
    put('back', [LATCH + 120, ROD.y, 6], 'latch', `<g data-rod>${rod.join('')}</g>`)
    // gate pin at the run exit of the final switch (raised when locked)
    const ga = A_FIN_RUN * deg
    const gp: P2 = [FIN + Math.cos(ga) * (TT_R + 5), BY + Math.sin(ga) * (TT_R + 5)]
    put('back', [gp[0], gp[1], 2], 'latch', S(k.cylinder(gp[0], gp[1], 3.4, 0, 6, P, 24, 0.3), { tone: 'mid' }))
    put('front', [gp[0], gp[1], 22], 'latch', `<g data-gate>${S(k.cylinder(gp[0], gp[1], 1.4, 6, 12, P, 20, 0.3), { tone: 'hi', crease: 'lo' })}</g>`)
  }

  // ---------- Crew: deny rows (comb of six feelers over the track) ----------
  {
    const back: string[] = []
    for (const x of [COMB - 16, COMB + 16]) {
      back.push(S(k.slabOf({ x: x - 4, y: -6, w: 8, d: 8, r: 1 }, 0, 3, P, 2, 0.4), { tone: 'lo' }))
      back.push(S(k.slabOf({ x: x - 2.4, y: -4.4, w: 4.8, d: 4.8, r: 0.8 }, 3, 36, P, 2, 0.3), { tone: 'mid' }))
    }
    put('back', [COMB, -4, 20], 'comb', back.join(''))
    const head = { x: COMB - 20, y: -6, w: 40, d: 30, r: 2 }
    const fr = [S(k.slabOf(head, 39, 5, P, 4, 0.6), { tone: 'mid', inner: L(k.sideSeam(head, 41.5, P, 4), 'faint') })]
    fr.push(D(k.corners({ x: head.x, y: head.y, w: head.w, d: 8, r: 0 }, 2.2).map(([x, y]) => at([x, y, 44])), { size: 0.45 }))
    const fx = [0, 1, 2, 3, 4, 5].map(i => COMB - 14 + i * 5.6)
    fr.push(L(fx.map(x => k.ring(x, BY, 1.5, 44, P, 16)).join(''), 'lo'))
    put('front', [COMB, BY - 4, 42], 'comb', fr.join(''))
    // feelers hang under the head: drawn before it (they come out of its bottom)
    const fl = fx.map(x => S(k.cylinder(x, BY, 1.2, 30.5, 8.5, P, 16), { tone: 'hi', crease: 'none' }) + S(k.cylinder(x, BY, 1.6, 29.4, 1.1, P, 16), { tone: 'hi' })).join('')
    put('front', [COMB, BY - 4, 36], 'comb', `<g data-feel>${fl}</g>`)
  }

  // ---------- Crew: read-only sorter ----------
  {
    const out: string[] = []
    const body = { x: SORT - 12, y: -24, w: 20, d: 16, r: 2 }
    out.push(S(k.slabOf(body, 0, 22, P, 4, 0.7), { tone: 'mid', inner: L(k.sideSeam(body, 8, P, 4), 'faint') }))
    // window on the front face where the flag shows
    const win: P3[] = [[SORT - 9, -8, 10], [SORT - 1, -8, 10], [SORT - 1, -8, 20], [SORT - 9, -8, 20]]
    out.push(voidPath(k.pathOf(win.map(at), true)))
    out.push(L(k.pathOf(win.map(at), true), 'lo'))
    // gauge arm reaching over the track
    out.push(S(k.slabOf({ x: SORT - 3, y: -10, w: 6, d: 26, r: 1 }, 22, 3, P, 2, 0.4), { tone: 'mid' }))
    out.push(S(k.cylinder(SORT, BY, 2.6, 25, 1.6, P, 20), { tone: 'mid' }))
    out.push(S(k.cylinder(SORT, BY, 1.1, 26.6, 2.4, P, 16), { tone: 'hi', crease: 'none' }))
    out.push(D(k.corners(body, 2.6).map(([x, y]) => at([x, y, 22])), { size: 0.45 }))
    put('back', [SORT, -16, 11], 'sorter', out.join(''))
    // the approve flag, rises in the window for a provable read
    const flag = S(k.slabOf({ x: SORT - 7.4, y: -8.8, w: 4.8, d: 0.8, r: 0.2 }, 6, 6, P, 2), { tone: 'hi', lit: true, crease: 'none' })
    put('back', [SORT, -8, 12], 'sorter', `<g data-flag>${flag}</g>`)
  }

  // ---------- Crew: hook press ----------
  {
    const back: string[] = []
    back.push(S(k.slabOf({ x: PRESS - 5, y: -4, w: 10, d: 8, r: 1 }, 0, 3, P, 2, 0.4), { tone: 'lo' }))
    back.push(S(k.cylinder(PRESS, 0, 2.4, 3, 44, P, 20), { tone: 'mid', crease: 'none' }))
    put('back', [PRESS, 0, 20], 'press', back.join(''))
    const fr: string[] = []
    fr.push(S(k.slabOf({ x: PRESS - 5, y: 32, w: 10, d: 8, r: 1 }, 0, 3, P, 2, 0.4), { tone: 'lo' }))
    fr.push(S(k.cylinder(PRESS, 36, 2.4, 3, 44, P, 20), { tone: 'mid', crease: 'none' }))
    put('front', [PRESS, 36, 20], 'press', fr.join(''))
    const head = { x: PRESS - 6, y: -4, w: 12, d: 44, r: 2 }
    const hd = [S(k.slabOf(head, 47, 6, P, 3, 0.6), { tone: 'mid', inner: L(k.sideSeam(head, 50, P, 3), 'faint') })]
    hd.push(S(k.cylinder(PRESS, BY, 5, 53, 3, P, 32), { tone: 'mid' }))
    hd.push(S(k.cylinder(PRESS, BY, 3.2, 56, 4, P, 28, 0.4), { tone: 'mid' }))
    hd.push(L(k.knurl(PRESS, BY, 3.2, 56, 60, 24, P), 'lo'))
    hd.push(D([at([PRESS, -1, 53]), at([PRESS, 37, 53])], { size: 0.5 }))
    put('front', [PRESS, BY, 50], 'press', hd.join(''))
    const pl = [S(k.cylinder(PRESS, BY, 1.6, 36, 11, P, 20), { tone: 'hi', crease: 'none' }), S(k.cylinder(PRESS, BY, 3.6, 33, 3, P, 28, 0.4), { tone: 'hi', crease: 'lo' })]
    put('front', [PRESS, BY, 40], 'press', `<g data-ram>${pl.join('')}</g>`)
  }

  // ---------- Crew: chat-mode selector ----------
  {
    const [cx, cy] = SEL
    const out: string[] = []
    const blk = { x: cx - 18, y: cy - 18, w: 36, d: 32, r: 3 }
    out.push(S(k.slabOf(blk, 0, 10, P, 5, 0.8), { tone: 'mid', inner: L(k.sideSeam(blk, 4, P, 5), 'faint') }))
    out.push(D(k.corners(blk, 2.6).map(([x, y]) => at([x, y, 10])), { size: 0.45 }))
    out.push(S(k.cylinder(cx, cy - 2, 13, 10, 2, P, 64, 0.6), { tone: 'hi', crease: 'lo' }))
    out.push(L(k.ring(cx, cy - 2, 11.6, 12, P, 64), 'faint'))
    for (const m of MODES) {
      const a = SEL_ANG[m] * deg
      out.push(L(k.lineOnTop([cx + Math.sin(a) * 9.4, cy - 2 - Math.cos(a) * 9.4], [cx + Math.sin(a) * 11.6, cy - 2 - Math.cos(a) * 11.6], 12, P), 'mid'))
      out.push(k.faceTextSvg(k.topMatrix([cx + Math.sin(a) * 15.6, cy - 2 - Math.cos(a) * 15.6 + 0.6], 10, P), labels.mode[m], { size: 1.8, tone: 'mid', anchor: 'middle', caps: true }))
    }
    out.push(S(k.cylinder(cx, cy - 2, 6, 12, 5, P, 40), { tone: 'mid' }))
    out.push(L(k.knurl(cx, cy - 2, 6, 12, 17, 40, P), 'lo'))
    // link block toward the final switch
    out.push(S(k.slabOf({ x: cx + 18, y: cy + 4, w: 20, d: 5, r: 1 }, 3, 3, P, 2, 0.3), { tone: 'mid' }))
    put('back', [cx, cy - 10, 8], 'selector', out.join(''))
    put('back', [cx, cy - 2, 18], 'selector', `<path class="iso-line pa-pointer" data-tone="hi" data-pointer d="${pointerPath(0)}"/>` + D([at([cx, cy - 2, 17])], { size: 0.6, tone: 'hi' }))
  }

  // ---------- Crew: card station at the end ----------
  {
    const CARD_HOUSE = { x: CARD_X - 16, y: -20, w: 28, d: 16, r: 2 }
    const CARD_PLAN = { x: CARD_X - 11, y: -13.2, w: 18, d: 1.4, r: 0.3 }
    const CARD_TOP = 16
    const out: string[] = []
    out.push(S(k.slabOf(CARD_HOUSE, 0, CARD_TOP, P, 4, 0.7), { tone: 'mid', inner: L(k.sideSeam(CARD_HOUSE, 6, P, 4), 'faint') }))
    out.push(voidPath(k.pathOf(k.ringOf(k.insetPlan(CARD_PLAN, -0.8), 2).map(([x, y]) => at([x, y, CARD_TOP])), true)))
    out.push(L(k.planOutline(k.insetPlan(CARD_PLAN, -0.8), CARD_TOP, P, 2), 'lo'))
    out.push(D(k.corners(CARD_HOUSE, 2.6).map(([x, y]) => at([x, y, CARD_TOP])), { size: 0.45 }))
    put('back', [CARD_X, -14, 8], 'card', out.join(''))
    // the card: clipped at the slot so it rises out of the housing
    const clip = ([[CARD_X - 30, -12.5, CARD_TOP], [CARD_X + 30, -12.5, CARD_TOP], [CARD_X + 30, -12.5, 120], [CARD_X - 30, -12.5, 120]] as P3[]).map(at)
    const card = [S(k.slabOf(CARD_PLAN, CARD_TOP - 20, 20, P, 2, 0.2), { tone: 'hi', lit: true, crease: 'lo' })]
    card.push(L(k.segment([CARD_PLAN.x + 2.4, CARD_PLAN.y + CARD_PLAN.d, CARD_TOP - 3.2], [CARD_PLAN.x + 13, CARD_PLAN.y + CARD_PLAN.d, CARD_TOP - 3.2], P), 'mid'))
    card.push(L(k.segment([CARD_PLAN.x + 2.4, CARD_PLAN.y + CARD_PLAN.d, CARD_TOP - 5.6], [CARD_PLAN.x + 9, CARD_PLAN.y + CARD_PLAN.d, CARD_TOP - 5.6], P), 'lo'))
    card.push(S(k.slabOf({ x: CARD_PLAN.x + 2.4, y: CARD_PLAN.y + CARD_PLAN.d - 0.1, w: 5, d: 0.5, r: 0.2 }, CARD_TOP - 11, 3, P, 2), { tone: 'hi', crease: 'none' }))
    card.push(S(k.slabOf({ x: CARD_PLAN.x + 9, y: CARD_PLAN.y + CARD_PLAN.d - 0.1, w: 5, d: 0.5, r: 0.2 }, CARD_TOP - 11, 3, P, 2), { tone: 'mid', crease: 'none' }))
    put('back', [CARD_X, -12, 17], 'card', `<clipPath id="pa-card-clip"><path d="${k.pathOf(clip, true)}"/></clipPath><g clip-path="url(#pa-card-clip)"><g data-card>${card.join('')}</g></g>`)
    // end stop for the ball
    const stop = { x: CARD_X + 1, y: BY - 8, w: 5, d: 16, r: 1 }
    put('front', [CARD_X + 3, BY, 12], 'card', S(k.slabOf(stop, 0, 21, P, 2, 0.5), { tone: 'mid' }) + D([at([CARD_X + 3.5, BY - 5, 21]), at([CARD_X + 3.5, BY + 5, 21])], { size: 0.45 }))
    const lamp: P2 = [CARD_X + 3.5, BY + 13]
    put('front', [lamp[0], lamp[1], 2], 'card', S(k.cylinder(lamp[0], lamp[1], 2.6, 0, 1.2, P, 20), { tone: 'mid' }) + `<g class="pa-lamp" data-lamp="card">${S(k.cylinder(lamp[0], lamp[1], 1.6, 1.2, 1.4, P, 20, 0.3), { tone: 'hi' })}</g>`)
  }

  // ---------- the call: a steel ball ----------
  const ballSvg = `<g data-ball><path class="iso-halo pa-halo-ball" d="${k.pathOf(k.circleRing(BALL0[0], BALL0[1], 3.4, 24).map(([x, y]) => at([x, y, RAIL_Z - 1.5])), true)}"/>${S(k.sphereOf(BALL0, BALL_R, P), { tone: 'hi', lit: true, className: 'pa-ball' })}</g>`

  const sorted = (list: Item[]) => [...list].sort((a, b) => a.key - b.key).map(it => (it.part ? `<g data-part="${it.part}">${it.svg}</g>` : it.svg)).join('')
  const body = [
    plate(KA, labels.agentBench, labels.agentBenchSub),
    plate(CR, labels.crewBench, labels.crewBenchSub),
    sorted(items.floor),
    sorted(items.back),
    ballSvg,
    sorted(items.front),
  ].join('')
  return `<svg xmlns="http://www.w3.org/2000/svg" class="iso-svg" viewBox="0 0 ${WIDTH} ${HEIGHT}" aria-hidden="true" focusable="false">${body}</svg>`
}

/** The drawn groups a step's part lights: the selector turns the final switch, the rack carries the AFM pin. */
const ALIAS: Partial<Record<Part, Part[]>> = { selector: ['selector', 'final'], rack: ['rack', 'afmpin'], cupCrewRefused: ['cupCrewRefused', 'reject'] }
export const partsOf = (part: Part): Part[] => ALIAS[part] ?? [part]

// ---------- per-case poses ----------
export interface Pose {
  pins: number[]
  beam: number
  div: number
  cls: number
  needle: number
  key: number
  rod: number
  gate: number
  feel: number
  flag: number
  ram: number
  sel: number
  rej: number
  fin: number
  card: number
  auto: boolean
  consent: boolean
  lamp: Part | null
  /** The ball's path this step, from where the previous step left it. */
  path: P3[] | null
}

export interface CaseRun {
  result: Result
  pose0: Pose
  poses: Pose[]
}

const onTrack = (x: number): P3 => [x, BY, BZ]
const intoCup = (s: Spur): P3[] => [s.end, [s.cup[0], s.cup[1], BZ - 3], [s.cup[0], s.cup[1], 3 + BALL_R]]

export function poseFor(c: Case): CaseRun {
  const result = run(c)
  const pins = SCOPES.map(s => LEVEL[result.rules[s]])
  const pose0: Pose = {
    pins: SCOPES.map(() => 0), beam: 0, div: 0, cls: 0, needle: 0, key: c.edition === 'lts' ? 30 : -30, rod: 0, gate: 0,
    feel: 0, flag: 0, ram: 0, sel: SEL_ANG[result.mode], rej: 0, fin: 0, card: 0, auto: false, consent: false, lamp: null, path: null,
  }
  const poses: Pose[] = []
  let pose = { ...pose0 }
  const viaClassifier = result.steps.some(s => s.part === 'classifier')
  for (const step of result.steps) {
    let path: P3[] | null = null
    pose = { ...pose, feel: 0, ram: 0 }
    switch (step.part) {
      case 'rack':
        pose.pins = pins
        path = [onTrack(DIV)]
        break
      case 'beam':
        pose.beam = result.level
        break
      case 'diverter':
        pose.div = step.verdict === 'allow' ? A_KA_RUN : step.verdict === 'deny' ? A_KA_DENY : 0
        break
      case 'classifier':
        path = [onTrack(CLS)]
        pose.needle = step.verdict === 'safe' ? -60 : step.verdict === 'unsafe' ? 60 : 0
        pose.cls = step.verdict === 'unsafe' ? A_CLS_UNSAFE : 0
        break
      case 'chute':
        path = [onTrack(0)]
        pose.auto = !!step.auto
        pose.consent = !!step.consent
        break
      case 'latch':
        path = [onTrack(LATCH)]
        pose.rod = step.locked ? 1 : 0
        pose.gate = step.locked ? 1 : 0
        break
      case 'comb':
        path = [onTrack(COMB)]
        pose.feel = 1
        break
      case 'sorter':
        path = [onTrack(SORT)]
        pose.flag = step.verdict === 'approve' ? 1 : 0
        break
      case 'press':
        path = [onTrack(PRESS)]
        pose.ram = step.verdict === 'idle' ? 0 : 1
        break
      case 'selector':
        path = [onTrack(FIN)]
        pose.fin = step.verdict === 'run' ? A_FIN_RUN : 0
        break
      case 'cupKaRun':
        pose.lamp = step.part
        path = intoCup(SPURS.divRun)
        break
      case 'cupKaRefused':
        pose.lamp = step.part
        path = intoCup(viaClassifier ? SPURS.clsUnsafe : SPURS.divDeny)
        break
      case 'cupCrewRefused':
        pose.lamp = step.part
        pose.rej = A_REJ
        path = [onTrack(REJ), ...intoCup(SPURS.rej)]
        break
      case 'cupCrewRun':
        pose.lamp = step.part
        path = intoCup(SPURS.finRun)
        break
      case 'card':
        pose.lamp = step.part
        path = [onTrack(CARD_X - 3.6)]
        pose.card = 1
        break
      default:
        break
    }
    poses.push({ ...pose, path })
  }
  return { result, pose0, poses }
}
