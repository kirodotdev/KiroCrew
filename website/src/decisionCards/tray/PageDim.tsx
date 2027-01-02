/**
 * The dimmed page under a phone's open card, drawn in the page's shell and not on the window.
 *
 * iOS lays the page out above its keyboard and paints a fixed layer down to there only, however tall what it holds is.
 * The shell keeps its height behind the keyboard (`useKeyboardChatViewport`), and what is in it is painted all the way down.
 */
import { useCallback, useLayoutEffect, useRef } from 'react'
import { createPortal } from 'react-dom'
import { AnimatePresence, cancelFrame, frame, motion, type HTMLMotionProps } from 'framer-motion'
import { FOOT_FADE_PX } from './constants'
import { DIM, footFade } from './trayPaint'

type Dims = Pick<HTMLMotionProps<'div'>, 'initial' | 'animate' | 'exit'>

/**
 * The dimming itself. Where the page is laid out above the keyboard, its own ground is all there is behind that, and it is
 * dimmed too (`tray.css`): in each frame as far as this is drawn, so the two come and go as one.
 */
function Dim({ foot, dims }: { foot: number; dims: Dims }) {
  const layer = useRef<HTMLDivElement>(null)
  const way = useRef<unknown>(null)
  const ground = useCallback(() => {
    if (layer.current) document.body.style.setProperty('--page-dim', `${Number(getComputedStyle(layer.current).opacity) * 100}%`)
  }, [])
  useLayoutEffect(() => {
    const body = document.body
    body.setAttribute('data-page-dim', '')
    ground()
    return () => {
      cancelFrame(ground)
      body.removeAttribute('data-page-dim')
      body.style.removeProperty('--page-dim')
    }
  }, [ground])
  return (
    <motion.div ref={layer} aria-hidden data-testid="decision-tray-dim" data-tray-floats="" className="absolute inset-0 z-[64] pointer-events-none" {...dims}
      onAnimationStart={to => { way.current = to; frame.postRender(ground, true) }}
      // One that another took over from tells of its end too, with the other on its way.
      onAnimationComplete={to => { if (way.current === to) { cancelFrame(ground); ground() } }}>
      {/* Under the dimming, so the line under the cards stands on the page's own dimmed colour and not on the input box. */}
      <div data-testid="decision-tray-foot" className="absolute inset-x-0 bottom-0" style={{ height: foot + FOOT_FADE_PX, background: footFade(foot) }} />
      <div className={`absolute inset-0 ${DIM}`} />
    </motion.div>
  )
}

/** *foot*: how far up from its bottom the line under the cards needs the page's own colour. *dims*: how it comes and goes. */
export function PageDim({ slot, on, foot, dims }: { slot: HTMLElement; on: boolean; foot: number; dims: Dims }) {
  return createPortal(<AnimatePresence>{on && <Dim key="dim" foot={foot} dims={dims} />}</AnimatePresence>, slot)
}
