import { AnimatePresence, motion } from 'framer-motion'
import { useLayoutEffect, useRef, useState } from 'react'
import { useReducedMotion } from '../../../hooks/useReducedMotion'
import { DIMMED_NAME_OPACITY } from './clickFocus'
import { easeOut } from './graphLight'
import { LABEL_PX, MOTION_MS, TOPIC_LINE_HEIGHT, type PlacedLabel } from './graphView'

/** The names drawn over the canvas, re-rendered on their own when they move. */
/** `kept`: while a clicked memory dims the rest (clickFocus), the memories that keep their colour; every other memory's name dims with its mark. */
export function GraphLabels({ sink, initial, track, focused, kept }: { sink: React.MutableRefObject<(labels: PlacedLabel[]) => void>; initial: React.MutableRefObject<PlacedLabel[]>; track: (l: PlacedLabel, el: HTMLElement | null) => void; focused?: string | null; kept?: ReadonlySet<string> | null }) {
  const [labels, setLabels] = useState(initial.current)
  const reduced = useReducedMotion()
  useLayoutEffect(() => { sink.current = setLabels; return () => { sink.current = () => {} } }, [sink])
  return <div data-testid="memory-graph-labels"><AnimatePresence initial={false}>
    {labels.map(l => <GraphLabel key={`${l.id}:${l.anchor ?? ''}:${l.text}`} label={l} reduced={reduced} track={track} focused={l.centred && l.id === focused} dimmed={!!kept && !l.centred && !kept.has(l.id)} />)}
  </AnimatePresence></div>
}

/** Placement and rendering use the same padded box, including hover names. */
export function GraphLabel({ label: l, reduced, testId, track, focused, dimmed }: { label: PlacedLabel; reduced: boolean; testId?: string; track?: (l: PlacedLabel, el: HTMLElement | null) => void; focused?: boolean; dimmed?: boolean }) {
  // The element follows the label it shows now, bound after each render. Through a
  // ref callback on the motion element, a name kept across placements went on riding
  // its first placement's box and camera in Chromium, beside its disc.
  const ref = useRef<HTMLElement | null>(null)
  useLayoutEffect(() => {
    const el = ref.current
    if (!track || !el) return
    track(l, el)
    return () => track(l, null)
  }, [l, track])
  // A keyboard-focused topic name is ringed in the accent, as a focused dot is (`focusedPointRingColor`).
  return <motion.span ref={ref} data-testid={testId} data-focused={focused || undefined} initial={{ opacity: reduced ? 1 : 0 }} animate={{ opacity: dimmed ? DIMMED_NAME_OPACITY : 1 }} exit={{ opacity: 0 }} data-dimmed={dimmed || undefined}
    transition={{ duration: reduced ? 0 : MOTION_MS / 1000, ease: easeOut }}
    // A topic's name glows in a tint of its own hue (`glow`); any other name keeps a halo of the canvas colour.
    className={`absolute box-border px-1.5 text-text transition-[filter] duration-150 motion-reduce:transition-none ${l.glow ? '' : '[text-shadow:0_0_3px_var(--bg-elevated),0_0_3px_var(--bg-elevated),0_0_6px_var(--bg-elevated)] '}flex flex-col justify-center whitespace-nowrap ${l.centred ? 'font-semibold items-center text-center' : 'items-start text-left'}${focused ? ' rounded-sm ring-2 ring-accent' : ''}`}
    style={{ left: l.box.x, top: l.box.y, width: l.box.width, height: l.box.height, fontSize: l.px ?? LABEL_PX, lineHeight: TOPIC_LINE_HEIGHT, color: l.color, textShadow: l.glow }}>
    {(l.lines ?? [l.text]).map((line, i) => <span key={i}>{line}</span>)}
  </motion.span>
}
