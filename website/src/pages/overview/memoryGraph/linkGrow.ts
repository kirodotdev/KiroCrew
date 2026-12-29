/**
 * A clicked memory's lines grow out of it: each runs from the clicked dot
 * along its own bowed curve until it reaches the other dot, all at once, on
 * the reveal the phone's sidebar opens with (useDrawerSwipe's SETTLE_EASE over
 * SETTLE_IN_SECS). The patched line shader reads `uniform` each draw
 * (scripts/cosmos-graph-activity.mjs LINK_GROW_GLSL): a line at `firstOwn` or
 * after it whose first end is the point at `from` is drawn to `share` of its
 * curve. While `held` (a position morph whose links are still staged, at most
 * its own length) the lines wait unseen and the clock has not started. When the growth ends,
 * share is 1, no frame is asked for again, and the picture is the static one.
 */
import { cubicBezier } from 'framer-motion'
import { SETTLE_EASE, SETTLE_IN_SECS } from '../../../hooks/useDrawerSwipe'

export const LINK_GROW_MS = SETTLE_IN_SECS * 1000
const ease = cubicBezier(...SETTLE_EASE)

/** How much of its curve a growing line covers `elapsed` ms after the click. */
export const growShare = (elapsed: number) => (elapsed <= 0 ? 0 : elapsed >= LINK_GROW_MS ? 1 : ease(elapsed / LINK_GROW_MS))

export class LinkGrowth {
  /** The shown index of the memory whose lines grow (-1: none); the tab sets it with the links it draws. */
  from = -1
  /** The index of the first of its own lines in the drawn links; the ones before are not its own. */
  firstOwn = 0
  share = 1
  private frame: number | null = null
  private readonly out = [-1, -1, 1, 0]
  constructor(private readonly draw: () => void, private readonly held: () => boolean = () => false) {}
  /** The shader's `kcGrow`: the point's texel in cosmos.gl's positions texture, the share, and `firstOwn`. */
  uniform(textureSize: number): number[] {
    const at = this.share < 1 && this.from >= 0 && textureSize > 0 ? this.from : -1
    this.out[0] = at < 0 ? -1 : at % textureSize
    this.out[1] = at < 0 ? -1 : Math.floor(at / textureSize)
    this.out[2] = this.share
    this.out[3] = this.firstOwn
    return this.out
  }
  /** Grow the lines from the start, or (`reduced`) show them whole at once. */
  start(reduced: boolean) {
    this.stop()
    if (reduced) return
    this.share = 0
    let t0: number | null = null
    const step = (now: number) => {
      if (this.held()) { this.frame = requestAnimationFrame(step); return }
      t0 ??= now
      this.share = growShare(now - t0)
      this.frame = this.share < 1 ? requestAnimationFrame(step) : null
      this.draw()
    }
    this.frame = requestAnimationFrame(step)
  }
  /** Lines whole, no frame asked for. */
  stop() {
    if (this.frame !== null) cancelAnimationFrame(this.frame)
    this.frame = null
    this.share = 1
  }
}
