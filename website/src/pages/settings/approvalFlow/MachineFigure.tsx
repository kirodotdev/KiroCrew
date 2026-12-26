/**
 * The machine drawing and its motion. The static drawing is built once per
 * language (`buildFigure`) and sanitized before it reaches the DOM; React never
 * re-renders its ~2,000 paths. Between steps only the tagged parts move: their
 * `transform` / `d` attributes are written from Framer Motion's `animate()`
 * frames, the ball rolling first and the stations moving after it.
 *
 * Under reduced motion every change is a jump to the step's final pose.
 */
import React, { useEffect, useLayoutEffect, useMemo, useRef } from 'react'
import { animate, type AnimationPlaybackControls } from 'framer-motion'
import { sanitize } from '../../../api/helpers'
import type { P3 } from './isoKit'
import {
  ANCHOR, BALL0, PIN_STEP, partsOf, RAIL_SLOTS, TURNTABLES, along, keyPath, needlePath, pointerPath, railSlotPaths, ttRailPaths,
  type CaseRun, type Pose,
} from './machine'
import type { Part } from './model'

type Num = Pick<Pose, 'beam' | 'div' | 'cls' | 'needle' | 'key' | 'rod' | 'gate' | 'feel' | 'flag' | 'ram' | 'sel' | 'rej' | 'fin' | 'card'> & { pins: number[] }
const NUM_KEYS = ['beam', 'div', 'cls', 'needle', 'key', 'rod', 'gate', 'feel', 'flag', 'ram', 'sel', 'rej', 'fin', 'card'] as const
const TT_KEY = { diverter: 'div', classifier: 'cls', reject: 'rej', final: 'fin' } as const

interface Els {
  /** The figure's host element: carries `data-final`, the scope for the dimming rules. */
  host: HTMLElement
  pins: SVGGElement[]
  beam: SVGGElement | null
  rod: SVGGElement | null
  gate: SVGGElement | null
  feel: SVGGElement | null
  flag: SVGGElement | null
  ram: SVGGElement | null
  card: SVGGElement | null
  key: SVGPathElement | null
  pointer: SVGPathElement | null
  needle: SVGPathElement | null
  ball: SVGGElement | null
  tt: Partial<Record<keyof typeof TURNTABLES, SVGGElement>>
  parts: SVGGElement[]
  lamps: SVGGElement[]
  tags: SVGGElement[]
}

function collect(host: HTMLElement): Els {
  const one = <T extends Element>(sel: string) => host.querySelector<T>(sel)
  const all = <T extends Element>(sel: string) => Array.from(host.querySelectorAll<T>(sel))
  const tt: Els['tt'] = {}
  for (const g of all<SVGGElement>('[data-tt]')) tt[g.dataset.tt as keyof typeof TURNTABLES] = g
  return {
    host,
    pins: all<SVGGElement>('[data-pin]').sort((a, b) => Number(a.dataset.pin) - Number(b.dataset.pin)),
    beam: one('[data-beam]'), rod: one('[data-rod]'), gate: one('[data-gate]'), feel: one('[data-feel]'),
    flag: one('[data-flag]'), ram: one('[data-ram]'), card: one('[data-card]'),
    key: one('[data-key]'), pointer: one('[data-pointer]'), needle: one('[data-needle]'), ball: one('[data-ball]'),
    tt,
    parts: all<SVGGElement>('[data-part]'),
    lamps: all<SVGGElement>('[data-lamp]'),
    tags: all<SVGGElement>('[data-tag]'),
  }
}

const numOf = (p: Pose): Num => ({ ...Object.fromEntries(NUM_KEYS.map(key => [key, p[key]])), pins: [...p.pins] } as Num)
const lerp = (a: number, b: number, t: number) => a + (b - a) * t
const mix = (a: Num, b: Num, t: number): Num =>
  ({ ...Object.fromEntries(NUM_KEYS.map(key => [key, lerp(a[key], b[key], t)])), pins: a.pins.map((v, i) => lerp(v, b.pins[i], t)) } as Num)
const dist3 = (a: P3, b: P3) => Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2])
function pointAt(path: P3[], s: number): P3 {
  let left = s
  for (let i = 1; i < path.length; i++) {
    const d = dist3(path[i - 1], path[i])
    if (left <= d || i === path.length - 1) {
      const t = Math.min(1, left / (d || 1))
      return [lerp(path[i - 1][0], path[i][0], t), lerp(path[i - 1][1], path[i][1], t), lerp(path[i - 1][2], path[i][2], t)]
    }
    left -= d
  }
  return path[path.length - 1]
}
const pathLength = (path: P3[]) => path.slice(1).reduce((sum, q, i) => sum + dist3(path[i], q), 0)

function ballAfter(run: CaseRun, step: number): P3 {
  for (let j = step; j >= 0; j--) {
    const path = run.poses[j].path
    if (path) return path[path.length - 1]
  }
  return BALL0
}

/** Rail angle each turntable was last drawn at, so an unchanged one is not rewritten. */
type Drawn = Partial<Record<keyof typeof TURNTABLES, number>>

function draw(els: Els, n: Num, ball: P3, drawn: Drawn) {
  els.pins.forEach((g, i) => g.setAttribute('transform', along([0, 0, n.pins[i] * PIN_STEP])))
  els.beam?.setAttribute('transform', along([0, 0, n.beam * PIN_STEP]))
  for (const part of Object.keys(TURNTABLES) as (keyof typeof TURNTABLES)[]) {
    const g = els.tt[part]
    const angle = n[TT_KEY[part]]
    if (!g || drawn[part] === angle) continue
    drawn[part] = angle
    ttRailPaths(TURNTABLES[part], angle).forEach((paths, i) => {
      const rail = g.querySelector(`[data-rail="${i}"]`)
      const d = railSlotPaths(paths)
      for (const slot of RAIL_SLOTS) rail?.querySelector(`[data-slot="${slot}"]`)?.setAttribute('d', d[slot])
    })
  }
  els.needle?.setAttribute('d', needlePath(n.needle))
  els.key?.setAttribute('d', keyPath(n.key))
  els.pointer?.setAttribute('d', pointerPath(n.sel))
  els.rod?.setAttribute('transform', along([n.rod * ANCHOR.rodDx, 0, 0]))
  els.gate?.setAttribute('transform', along([0, 0, n.gate * ANCHOR.gateRise]))
  els.feel?.setAttribute('transform', along([0, 0, -n.feel * ANCHOR.feelDrop]))
  els.flag?.setAttribute('transform', along([0, 0, n.flag * ANCHOR.flagRise]))
  els.ram?.setAttribute('transform', along([0, 0, -n.ram * ANCHOR.ramDrop]))
  els.card?.setAttribute('transform', along([0, 0, n.card * ANCHOR.cardRise]))
  els.ball?.setAttribute('transform', along([ball[0] - BALL0[0], ball[1] - BALL0[1], ball[2] - BALL0[2]]))
}

function paint(els: Els, run: CaseRun, step: number) {
  const final = step === run.poses.length - 1
  const reached = new Set(run.result.steps.slice(0, step + 1).flatMap(s => partsOf(s.part)))
  const now = step >= 0 ? partsOf(run.result.steps[step].part) : []
  for (const g of els.parts) {
    const part = g.dataset.part as Part
    g.toggleAttribute('data-idle', final && !reached.has(part))
    g.toggleAttribute('data-now', now.includes(part))
  }
  els.host.toggleAttribute('data-final', final)
  const pose = step >= 0 ? run.poses[step] : run.pose0
  for (const lamp of els.lamps) {
    if (pose.lamp && lamp.dataset.lamp === pose.lamp) lamp.dataset.on = run.result.outcome
    else delete lamp.dataset.on
  }
  for (const tag of els.tags) {
    const on = tag.dataset.tag === 'auto' ? pose.auto : pose.consent
    if (on) tag.dataset.on = 'tag'
    else delete tag.dataset.on
  }
}

const PART_EASE = [0.32, 0.72, 0, 1] as const

export interface FigureProps {
  markup: string
  run: CaseRun
  step: number
  /** Animate into `step` from the step before it; otherwise jump. */
  animated: boolean
  /** Names the pose being asked for; handed back to `onSettled` once it is drawn. */
  poseKey: string
  /** Fires once the figure has settled on `poseKey`. */
  onSettled: (poseKey: string) => void
  onHoverPart: (part: Part | null) => void
}

export function MachineFigure({ markup, run, step, poseKey, animated, onSettled, onHoverPart }: FigureProps) {
  const hostRef = useRef<HTMLDivElement>(null)
  const elsRef = useRef<Els | null>(null)
  const drawnRef = useRef<Drawn>({})
  const curRef = useRef<{ n: Num; ball: P3 }>({ n: numOf(run.pose0), ball: BALL0 })
  const animRef = useRef<AnimationPlaybackControls[]>([])
  const shownHtmlRef = useRef<{ __html: string } | null>(null)
  const settledRef = useRef(onSettled)
  useEffect(() => { settledRef.current = onSettled }, [onSettled])
  // The markup is built here from fixed geometry and catalog words, never from
  // user input; it is still sanitized like any other HTML the dashboard inserts.
  const html = useMemo(() => ({ __html: sanitize(markup) }), [markup])

  const stopAll = () => {
    for (const a of animRef.current) a.stop()
    animRef.current = []
  }

  useLayoutEffect(() => {
    const host = hostRef.current
    elsRef.current = host ? collect(host) : null
    drawnRef.current = {}
    // A new drawing starts at rest; the effect below (which also depends on
    // `html`) paints and poses it for the current step in the same commit.
  }, [html])

  useLayoutEffect(() => {
    const els = elsRef.current
    if (!els) return
    stopAll()
    paint(els, run, step)
    const target = numOf(step >= 0 ? run.poses[step] : run.pose0)
    const end = ballAfter(run, step)
    // A freshly built drawing (first mount, a language switch) is posed, not animated.
    const fresh = shownHtmlRef.current !== html
    shownHtmlRef.current = html
    if (!animated || step < 0 || fresh) {
      curRef.current = { n: target, ball: end }
      draw(els, target, end, drawnRef.current)
      settledRef.current(poseKey)
      return
    }
    const from = curRef.current
    const path = run.poses[step].path
    const moveParts = () => {
      const start = curRef.current.n
      animRef.current = [animate(0, 1, {
        duration: 0.45,
        ease: PART_EASE,
        onUpdate: t => {
          curRef.current = { n: mix(start, target, t), ball: end }
          draw(els, curRef.current.n, end, drawnRef.current)
        },
        onComplete: () => settledRef.current(poseKey),
      })]
    }
    if (!path) {
      moveParts()
      return stopAll
    }
    const full = [from.ball, ...path]
    const length = pathLength(full)
    animRef.current = [animate(0, length, {
      duration: Math.min(1.6, Math.max(0.35, length / 140)),
      ease: 'easeInOut',
      onUpdate: s => {
        curRef.current = { n: from.n, ball: pointAt(full, s) }
        draw(els, from.n, curRef.current.ball, drawnRef.current)
      },
      onComplete: moveParts,
    })]
    return stopAll
  }, [run, step, poseKey, animated, html])

  const onPointerOver = (e: React.PointerEvent) => {
    const g = (e.target as Element).closest?.('[data-part]')
    onHoverPart(g ? (g.getAttribute('data-part') as Part) : null)
  }

  return (
    // Decorative: the words engraved on the drawing are texture at its scale,
    // and the sanitizer may drop the <svg>'s own aria-hidden. Every part is
    // named in text by the readout, the trace and the parts list beside it.
    <div
      ref={hostRef}
      aria-hidden="true"
      className="pa-figure"
      onPointerOver={onPointerOver}
      onPointerLeave={() => onHoverPart(null)}
      dangerouslySetInnerHTML={html}
    />
  )
}
