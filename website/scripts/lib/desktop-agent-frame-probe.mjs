/**
 * What the desktop agent panel's screenshot harness reads on each frame it
 * shoots, and on every frame of its videos (`capture-53569-desktop-agent.mjs`).
 *
 * The surface's edge follows what it shows, so no frame may show the surface
 * wider than its visible content and the face's own padding: `slack`, how far
 * the surface's right edge runs past the right-most thing in view, stays
 * within `EDGE_SLACK`, and within `MOVE_SLACK` more while the surface moves
 * (`moving`), whose last frames ease out. What the edge cuts off counts: a
 * face the surface grows into, or a copy it shrinks from, is laid out larger
 * than the surface, and its rows past the bottom edge or the right one show
 * how wide it is; what runs past the right edge reaches it.
 *
 * The surface's edge rings only for the request field's focus (`ring`): a
 * press on any other control inside draws no ring around the whole panel.
 *
 * The orb always shows a ghost: `ghost`, the opacities of the ghost's poses
 * in view added up (two while one dissolves into the next), stays at
 * `GHOST_SEEN` or more, so no frame shows an empty orb.
 *
 * An ending that fades out never comes back: `fadingOut`, what the screen
 * shows of a face marked as fading (`data-fading`, the face or a copy of it,
 * every opacity up to the page included), never rises from one frame to the
 * next by more than `FADE_RISE`, whatever takes the fade back.
 *
 * What counts as in view is drawn (text, an image, an icon, a field with
 * words or a placeholder that shows, a fill or a border), at an opacity a
 * person sees (`SEEN`, the product of
 * every opacity from it up to the surface, a fade under way included), and
 * clipped by every clipping box on its way up to the surface. The
 * surface's own fill and edge are the surface, not what it shows.
 *
 * `textLines` counts the lines a text takes, for a scene that checks a line
 * does not wrap while the panel has room for it. `freeze` and `thaw` hold a
 * moment still for its shot.
 */

/** How far past the right-most thing in view the surface's edge may run, in
 *  CSS px: the widest padding a face keeps at its far end, and a pixel. */
export const EDGE_SLACK = 16
/** How much farther it may run while the surface moves: the last pixels of a
 *  move, which ends easing out, once what it leaves is out of sight. */
export const MOVE_SLACK = 10
/** The least opacity a person sees. */
export const SEEN = 0.04
/** The least the ghost's poses in view add up to: well clear of none, and
 *  under a pulse's dim to 0.4 under reduced motion. */
export const GHOST_SEEN = 0.35
/** The most a fading ending may come back from one frame to the next: the
 *  rounding of a fade drawn to a curve, far under what a person sees. */
export const FADE_RISE = 0.01

/** Reads the frame now. Runs in the page, on its own: it names nothing from
 *  this module. Null while the page has no surface. */
export function readFrame({ seen }) {
  const surface = document.querySelector('[data-desktop-agent-surface]')
  if (!surface) return null
  const box = surface.getBoundingClientRect()
  const cut = (a, b) => ({ left: Math.max(a.left, b.left), right: Math.min(a.right, b.right), top: Math.max(a.top, b.top), bottom: Math.min(a.bottom, b.bottom) })
  // A computed colour's alpha: `rgba(r, g, b, a)`, or `/ a` in the newer forms.
  const alpha = colour => {
    if (!colour || colour === 'transparent') return 0
    const inner = colour.slice(colour.indexOf('(') + 1, colour.lastIndexOf(')'))
    const parts = inner.includes('/') ? inner.split('/') : inner.split(',')
    if (!inner.includes('/') && parts.length < 4) return 1
    const last = parts.at(-1).trim()
    return last.endsWith('%') ? Number.parseFloat(last) / 100 : Number.parseFloat(last)
  }
  // A node's opacity as drawn: its own and every one up to the surface.
  const shownOpacity = el => {
    let opacity = 1
    for (let node = el; node && node !== surface; node = node.parentElement) opacity *= Number(getComputedStyle(node).opacity)
    return opacity
  }
  let ghost = 0
  for (const pose of surface.querySelectorAll('[data-desktop-agent-ghost-spot] img')) {
    if (pose.complete && pose.naturalWidth > 0) ghost += shownOpacity(pose)
  }
  // What the screen shows of an ending as it fades: every opacity up to the page.
  let fadingOut = null
  for (const fade of surface.querySelectorAll('[data-fading="true"]')) {
    let opacity = 1
    for (let node = fade; node; node = node.parentElement) opacity *= Number(getComputedStyle(node).opacity)
    fadingOut = (fadingOut ?? 0) + opacity
  }
  let right = box.left
  const take = (rect, clip) => {
    const shown = cut(rect, clip)
    if (shown.right - shown.left >= 1 && shown.bottom - shown.top >= 1) right = Math.max(right, Math.min(shown.right, box.right))
  }
  // What the surface's edge cuts off, at its right or its bottom, still counts:
  // the surface shows part of a face laid out larger than itself, and what
  // runs past its right edge reaches that edge.
  const surfaceClip = { left: -Infinity, right: Infinity, top: -Infinity, bottom: Infinity }
  for (const el of surface.querySelectorAll('*')) {
    if (el.closest('[data-desktop-agent-edge]')) continue
    let opacity = 1
    let clip = surfaceClip
    let hidden = false
    for (let node = el; node && node !== surface; node = node.parentElement) {
      const style = getComputedStyle(node)
      if (style.display === 'none' || style.visibility === 'hidden') { hidden = true; break }
      opacity *= Number(style.opacity)
      if (node !== el && (style.overflowX !== 'visible' || style.overflowY !== 'visible')) clip = cut(clip, node.getBoundingClientRect())
    }
    if (hidden || opacity < seen) continue
    const style = getComputedStyle(el)
    const own = el.getBoundingClientRect()
    // A field draws its words, or its placeholder while it has none and the
    // placeholder shows; an empty field with an unseen one draws only its fill and border.
    const field = el instanceof HTMLInputElement || el instanceof HTMLTextAreaElement
    const words = field && (el.value !== '' || (el.placeholder !== '' && alpha(getComputedStyle(el, '::placeholder').color) > seen))
    const draws = el instanceof HTMLImageElement || el instanceof SVGSVGElement || el instanceof HTMLCanvasElement
      || words
      || alpha(style.backgroundColor) > seen
      || (Number.parseFloat(style.borderRightWidth) > 0 && alpha(style.borderRightColor) > seen)
    if (draws && !(el.closest('svg') && !(el instanceof SVGSVGElement))) take(own, clip)
    for (const node of el.childNodes) {
      if (node.nodeType !== Node.TEXT_NODE || !node.textContent.trim()) continue
      const range = document.createRange()
      range.selectNodeContents(node)
      const rects = [...range.getClientRects()]
      // Words that wrap fill their box's lines: the box, less its padding, is what they hold.
      if (new Set(rects.map(rect => Math.round(rect.top))).size > 1) {
        take({ ...own.toJSON(), right: own.right - Number.parseFloat(style.paddingRight) }, clip)
        continue
      }
      for (const rect of rects) take(rect, cut(clip, own))
    }
  }
  return {
    face: surface.getAttribute('data-face'),
    width: Math.round(box.width * 10) / 10,
    slack: Math.round((box.right - right) * 10) / 10,
    moving: surface.getAttribute('data-morphing') === 'true' || Boolean(surface.querySelector('[data-testid="desktop-agent-leaving"] > *')),
    ghost: Math.round(ghost * 100) / 100,
    fadingOut: fadingOut === null ? null : Math.round(fadingOut * 1000) / 1000,
    // The edge's focus ring, and whether the field's focus is what draws it.
    ring: getComputedStyle(surface.querySelector('[data-desktop-agent-edge]')).boxShadow !== 'none'
      && !surface.querySelector('[data-desktop-agent-field]:focus-visible') ? 'stray' : 'ok',
  }
}

/** The frame on *page* now, checked: the surface no wider than what it
 *  shows, a ghost in the orb, and the edge's ring for the field alone. */
export async function assertFrame(page, assert, label = 'the surface') {
  const frame = await page.evaluate(readFrame, { seen: SEEN })
  assert(`${label} is no wider than what it shows`, frame && frame.slack <= EDGE_SLACK + (frame.moving ? MOVE_SLACK : 0), JSON.stringify(frame))
  assert(`${label} shows a ghost in the orb`, frame.ghost >= GHOST_SEEN, JSON.stringify(frame))
  assert(`${label} rings its edge for the field's focus alone`, frame.ring === 'ok', JSON.stringify(frame))
  return frame
}

/** Runs in the page: reads every frame from now on into `window.__daFrames`,
 *  keeping each frame past the limit. */
function watch(read, opts) {
  const seenFrames = { frames: 0, wide: [], blank: [], stray: [], rose: [], fading: 0, worst: null, faintest: null, since: performance.now() }
  let fadedTo = null
  window.__daFrames = seenFrames
  // The frame after this one is asked for once this one is done, so the read
  // comes after every script that moves something in that frame. Asked for in
  // the read itself, it could come before them, and then it saw the new
  // frame's fades with the last frame's width, which no frame draws.
  const after = new MessageChannel()
  after.port1.onmessage = () => requestAnimationFrame(tick)
  const tick = () => {
    if (seenFrames.done) return
    const frame = read(opts)
    if (frame) {
      const at = Math.round(performance.now() - seenFrames.since)
      seenFrames.frames += 1
      if (frame.slack > opts.slack + (frame.moving ? opts.move : 0)) seenFrames.wide.push({ at, ...frame })
      if (frame.ghost < opts.ghost) seenFrames.blank.push({ at, ...frame })
      if (frame.ring !== 'ok') seenFrames.stray.push({ at, ...frame })
      if (frame.fadingOut !== null) {
        seenFrames.fading += 1
        if (fadedTo !== null && frame.fadingOut > fadedTo + opts.rise) seenFrames.rose.push({ at, from: fadedTo, ...frame })
      }
      fadedTo = frame.fadingOut
      if (!seenFrames.worst || frame.slack > seenFrames.worst.slack) seenFrames.worst = { at, ...frame }
      if (!seenFrames.faintest || frame.ghost < seenFrames.faintest.ghost) seenFrames.faintest = { at, ...frame }
    }
    after.port2.postMessage(null)
  }
  requestAnimationFrame(tick)
}

/** Starts reading every frame *page* draws. */
export function watchFrames(page) {
  const opts = { seen: SEEN, slack: EDGE_SLACK, move: MOVE_SLACK, ghost: GHOST_SEEN, rise: FADE_RISE }
  return page.evaluate(`(${watch})(${readFrame}, ${JSON.stringify(opts)})`)
}

/** Stops reading frames, and checks every one read: none showed the surface
 *  wider than what it shows, an orb with no ghost, the edge's ring for
 *  anything but the field, or a fading ending coming back. Returns what was
 *  read, `fading` the frames that showed an ending fading. */
export async function assertFramesFollow(page, assert, label) {
  const seenFrames = await page.evaluate(() => {
    const now = window.__daFrames
    if (now) now.done = true
    return now
  })
  assert(`${label}: frames were read`, seenFrames && seenFrames.frames > 0)
  assert(`${label}: no frame shows the surface wider than what it shows`, seenFrames.wide.length === 0, JSON.stringify(seenFrames.wide.slice(0, 8)))
  assert(`${label}: every frame shows a ghost in the orb`, seenFrames.blank.length === 0, JSON.stringify(seenFrames.blank.slice(0, 8)))
  assert(`${label}: no frame rings the edge but for the field's focus`, seenFrames.stray.length === 0, JSON.stringify(seenFrames.stray.slice(0, 8)))
  assert(`${label}: no fading ending shows more than the frame before`, seenFrames.rose.length === 0, JSON.stringify(seenFrames.rose.slice(0, 8)))
  return seenFrames
}

/** How many lines *locator*'s text takes as laid out now. */
export function textLines(locator) {
  return locator.evaluate(el => {
    const tops = new Set()
    const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT)
    for (let node = walker.nextNode(); node; node = walker.nextNode()) {
      if (!node.textContent.trim()) continue
      const range = document.createRange()
      range.selectNodeContents(node)
      for (const rect of range.getClientRects()) if (rect.width >= 1) tops.add(Math.round(rect.top))
    }
    return tops.size
  })
}

/** Holds *page*'s clock, which its context installed before the page loaded:
 *  no timer fires and no script's frame runs until `thaw` or `clock.runFor`. */
export async function holdClock(page) {
  // The page's clock runs on while a call comes back, and it pauses only at a
  // time still to come: a little past what it reads now, further if that passed too.
  for (const ahead of [5, 20, 60]) {
    const at = await page.evaluate(() => Date.now()) + ahead
    if (await page.clock.pauseAt(at).then(() => true, () => false)) return
  }
  await page.clock.pauseAt(await page.evaluate(() => Date.now()) + 120)
}

/** Holds *page* still for a moment's shot, from the first frame the surface
 *  has settled (its size reached, the face it left gone): no animation runs
 *  from that frame on and the clock holds, so what the moment reads is what
 *  the shot shows. `thaw` lets it go on. */
export async function freeze(page) {
  await page.evaluate(() => new Promise(resolve => {
    const hold = () => {
      const leaving = document.querySelector('[data-testid="desktop-agent-leaving"]')
      if (!document.querySelector('[data-desktop-agent-surface][data-morphing="false"]') || leaving?.childElementCount) {
        requestAnimationFrame(hold)
        return
      }
      window.__daHeld = document.getAnimations().filter(motion => motion.playState === 'running')
      for (const motion of window.__daHeld) motion.pause()
      resolve()
    }
    hold()
  }))
  await holdClock(page)
}

/** Holds *page* *ms* after a new face comes into view, on a clock that
 *  `holdClock` already holds: the clock goes on in steps to the one that
 *  shows the face, then *ms* more, and the browser's own animations, which do
 *  not follow that clock, are set to *ms* after their start, which is that
 *  step. So the shot shows one fixed time, however fast the machine is.
 *  *face*: a selector for something on the new face. */
export async function freezeAt(page, ms, face) {
  const shown = () => page.evaluate(sel => {
    const el = document.querySelector(`[data-desktop-agent-surface] ${sel}`)
    return Boolean(el) && !el.closest('[data-away]')
  }, face)
  // A step is a frame; between two the page's own work (a socket's message,
  // a render) takes real time.
  let steps = 0
  for (; steps < 200 && !(await shown()); steps += 1) {
    await page.clock.runFor(16)
    await page.waitForTimeout(20)
  }
  if (!(await shown())) throw new Error(`${face} never came into view`)
  await page.evaluate(at => {
    window.__daHeld = document.getAnimations().filter(motion => motion.playState === 'running')
    for (const motion of window.__daHeld) { motion.pause(); motion.currentTime = at }
  }, ms)
  await page.clock.runFor(ms)
}

/** Lets *page* go on after `freeze` or `freezeAt`: the animations it held, and the clock. */
export async function thaw(page) {
  await page.evaluate(() => { for (const motion of window.__daHeld ?? []) motion.play() })
  await page.clock.resume()
}
