import { useLayoutEffect, useRef, useState, type ComponentPropsWithoutRef } from 'react'
import { useScrollEdgesY } from '../../hooks/useScrollEdges'
import { MORE_BELOW_MASK } from '../ModelEffortDropdown'
import { DOCK_CARD_ATTR, DOCK_CARD_CAP_H } from '../../pages/chat/composerDockMetrics'

/** The mirror's title line and the first row of the call's details, in px. */
const MIRROR_MIN_PX = 72
/**
 * The room a cut mirror needs before it is drawn again. The three heights the
 * room is read from are each rounded to a whole pixel on their own, so the same
 * layout can read up to 3 px apart with the mirror drawn and with it cut.
 */
const MIRROR_BACK_PX = MIRROR_MIN_PX + 4

/**
 * A box of a security-rule override card that gives way and scrolls when the
 * card is capped to a short pane: the mirror of the tool call and the warning.
 * It fades its bottom edge while more sits below, because the scrollbar is
 * hidden at rest and a cut between two blocks would read as the end. The inner
 * wrapper is what the edge measurement watches: the content grows (a payload
 * that mounts late, an opened details row) without the box itself resizing.
 */
export function OverrideScrollBox({ children, className = '', ...props }: ComponentPropsWithoutRef<'div'>) {
  const [attachScroller, edges, , attachContent] = useScrollEdgesY<HTMLDivElement>()
  return (
    <div {...props} ref={attachScroller} className={`${className} min-h-0 overflow-y-auto${edges.bottom ? ` ${MORE_BELOW_MASK}` : ''}`}>
      <div ref={attachContent}>{children}</div>
    </div>
  )
}

/**
 * The mirror of the tool call. It repeats the command that the warning shows in
 * full, so it is the box that goes once the card has no room for its title line
 * and one row of details. A cut mirror is not drawn and takes no room
 * (`hidden`), and carries `data-cut` so the card's buttons row shows the title.
 *
 * The room is the card's cap, read off a zero-width probe as tall as the cap,
 * less what the card's other parts take: cap - (card - wrapper), the wrapper
 * being the probe's parent. Drawing or hiding the mirror changes the card and
 * the wrapper by the same amount, so the room is the same either way but for
 * rounding. A cut mirror comes back only at `MIRROR_BACK_PX`, which is more
 * than rounding can move the room, so the two states cannot chase each other.
 */
export function OverrideMirrorBox(props: ComponentPropsWithoutRef<'div'>) {
  const probeRef = useRef<HTMLSpanElement>(null)
  const [cut, setCut] = useState(false)
  // At commit, so the room is read in the frame the mirror mounts, before it is painted.
  useLayoutEffect(() => {
    const probe = probeRef.current
    const wrapper = probe?.parentElement
    const card = probe?.closest(`[${DOCK_CARD_ATTR}]`)
    if (!probe || !wrapper || !(card instanceof HTMLElement) || typeof ResizeObserver === 'undefined') return
    const measure = () => {
      const cap = probe.offsetHeight
      // No layout (a DOM that does not compute boxes): decide nothing.
      if (cap === 0) return
      const room = cap - (card.offsetHeight - wrapper.offsetHeight)
      setCut(was => room < (was ? MIRROR_BACK_PX : MIRROR_MIN_PX))
    }
    const ro = new ResizeObserver(measure)
    ro.observe(probe)
    ro.observe(wrapper)
    ro.observe(card)
    return () => ro.disconnect()
  }, [])
  const { className = '', ...rest } = props
  return (
    <>
      <span ref={probeRef} aria-hidden="true" data-testid="approval-ghost-probe" className={`absolute top-0 left-0 w-0 invisible pointer-events-none ${DOCK_CARD_CAP_H}`} />
      <OverrideScrollBox {...rest} {...(cut ? { 'data-cut': '' } : {})} className={cut ? `${className} hidden` : className} />
    </>
  )
}
