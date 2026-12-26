/**
 * OverlayDrawer morph clip geometry.
 *
 * The sidebar panel never moves or deforms — only its VISIBLE WINDOW morphs, a
 * clip-path inset animating between the panel rect and the toggle button's
 * rect. This test pins the inset ARITHMETIC, which is where the illusion lives:
 * a wrong side turns "panel converging into the button" into "panel sliding off
 * the wrong edge", and a negative inset drops the clip entirely so the panel
 * flashes full-size.
 *
 * Locks the contract:
 *  (1) The open clip is the full panel rect; the collapse target is the button.
 *  (2) `expandFrom` overrides the OPENING clip only — collapse still converges
 *      on the button, because that is where the button actually is.
 *  (3) A rect wider or taller than the panel clamps instead of emitting a
 *      negative inset.
 *  (4) Reduced motion, a zero width, or a missing morphTarget disables the clip
 *      path entirely rather than emitting a broken one.
 *  (5) A card face tracks the clip's rect, and the content fades out on collapse
 *      and in on open, so the window never shows a hard-edged slab of sliced rows.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render } from '@testing-library/react'
import OverlayDrawer from '../components/OverlayDrawer'
import { paneCovered } from '../hooks/paneVisibility'

let reduceMotion = false
/** A phone/desktop form-switch view transition is in progress (layoutFormTransition). */
let morphing = false

/** The framer-motion props this mock READS; every other prop lands in `rest` and
 *  is forwarded to the plain DOM element, which is what the index signature is for. */
interface MotionMockProps {
  [prop: string]: unknown
  children?: React.ReactNode
  initial?: ({ clipPath?: string } & Record<string, unknown>) | false
  animate?: { clipPath?: string } & Record<string, unknown>
  exit?: { clipPath?: string } | string
  variants?: Record<string, (custom: boolean) => { clipPath?: string; transition?: { duration?: number } } & Record<string, unknown>>
  transition?: unknown
}

// Capture what framer-motion is ASKED to animate. The real library cannot run
// projection in jsdom, so the props are the observable surface.
vi.mock('framer-motion', async () => {
  const React = await import('react')
  const make = (tag: string) =>
    React.forwardRef((props: MotionMockProps, ref: React.Ref<unknown>) => {
      const { children, initial, animate, exit, variants, transition: _transition, ...rest } = props
      // A variant-label exit resolves the way AnimatePresence's `custom` would:
      // with the form-switch flag this test sets.
      const resolved = typeof exit === 'string' ? variants?.[exit]?.(morphing) : exit
      return React.createElement(tag, {
        ...rest,
        ref,
        'data-initial-clip': initial === false ? 'none' : initial?.clipPath ?? '',
        'data-animate-clip': animate?.clipPath ?? '',
        'data-exit-clip': typeof resolved?.clipPath === 'string' ? resolved.clipPath : '',
        'data-exit-duration': resolved?.transition?.duration ?? '',
        // Every non-clip target, for the card face and the content fade.
        'data-initial': initial === false ? 'none' : JSON.stringify(initial ?? null),
        'data-animate': JSON.stringify(animate ?? null),
        'data-exit': JSON.stringify(resolved ? { ...resolved, transition: undefined } : null),
      }, children)
    })
  // One component per tag: a fresh type on every read would remount the subtree.
  const byTag = new Map<string, ReturnType<typeof make>>()
  return {
    motion: new Proxy({}, { get: (_t, tag: string) => { if (!byTag.has(tag)) byTag.set(tag, make(tag)); return byTag.get(tag) } }),
    AnimatePresence: ({ children }: { children?: React.ReactNode }) => React.createElement(React.Fragment, null, children),
    useReducedMotion: () => reduceMotion,
  }
})

beforeEach(() => {
  reduceMotion = false
  morphing = false
})

const BTN = { x: 8, y: 9, size: 28 }

function mount(over: Partial<React.ComponentProps<typeof OverlayDrawer>> = {}) {
  return render(
    <OverlayDrawer
      open
      width={260}
      morph
      morphTarget={BTN}
      contentH={600}
      {...over}
    >
      <div data-testid="panel">panel</div>
    </OverlayDrawer>,
  )
}

/** The clipped inner element is the one carrying clip props. */
const clipped = (c: HTMLElement) => c.querySelector('[data-initial-clip]:not([data-initial-clip=""])')
  ?? c.querySelector('[data-animate-clip]')!

describe('OverlayDrawer morph clip', () => {
  it('animates from the button rect to the full panel rect', () => {
    reduceMotion = false
    const { container } = mount()
    const el = clipped(container)!
    // right = width - x - size = 260 - 8 - 28 = 224
    // bottom = contentH - y - size = 600 - 9 - 28 = 563
    expect(el.getAttribute('data-initial-clip')).toBe('inset(9px 224px 563px 8px round 6px)')
    expect(el.getAttribute('data-animate-clip')).toBe('inset(0px 0px 0px 0px round 12px)')
  })

  it('stands where it does on main, and lower only while a decision card is open', () => {
    // Every class but the one conditional on the tray's mark is main's own, morphing or not.
    const outer = mount().container.firstElementChild!
    const own = [...outer.classList].filter(c => !c.startsWith('in-data-[decision-card-open]:'))
    expect(own).toEqual(['shrink-0', 'pb-2', 'relative', 'z-[60]', 'overflow-visible'])
    expect(outer).toHaveClass('in-data-[decision-card-open]:z-[42]')
    expect(document.documentElement.getAttributeNames().filter(n => n.startsWith('data-'))).not.toContain('data-decision-card-open')
  })

  it('collapses back onto the button rect', () => {
    reduceMotion = false
    const { container } = mount()
    expect(clipped(container)!.getAttribute('data-exit-clip')).toBe('inset(9px 224px 563px 8px round 6px)')
  })

  // During a form switch the view transition slides the drawer, so the drawer
  // neither plays its opening clip nor its collapse.
  it('enters already open and leaves at once while a form switch is being animated', () => {
    reduceMotion = false
    morphing = true
    document.documentElement.dataset.layoutMorph = 'unfold'
    try {
      const { container } = mount()
      const el = clipped(container)!
      expect(el.getAttribute('data-initial-clip')).toBe('none')
      expect(el.getAttribute('data-exit-clip')).toBe('')
      expect(el.getAttribute('data-exit-duration')).toBe('0')
    } finally {
      morphing = false
      delete document.documentElement.dataset.layoutMorph
    }
  })

  it('expandFrom replaces the OPENING clip so the panel grows out of the flyout', () => {
    reduceMotion = false
    const { container } = mount({ expandFrom: { x: 8, y: 9, w: 244, h: 300 } })
    const el = clipped(container)!
    // right = 260 - 8 - 244 = 8, bottom = 600 - 9 - 300 = 291, radius matches
    // the flyout's rounded-xl so corner curvature is continuous.
    expect(el.getAttribute('data-initial-clip')).toBe('inset(9px 8px 291px 8px round 12px)')
  })

  it('expandFrom does NOT change where the panel collapses to', () => {
    reduceMotion = false
    const { container } = mount({ expandFrom: { x: 8, y: 9, w: 244, h: 300 } })
    expect(clipped(container)!.getAttribute('data-exit-clip')).toBe('inset(9px 224px 563px 8px round 6px)')
  })

  it('clamps a rect wider or taller than the panel instead of going negative', () => {
    reduceMotion = false
    const { container } = mount({ expandFrom: { x: 0, y: 0, w: 400, h: 900 } })
    // A negative inset is invalid CSS and drops the clip, flashing the panel
    // full-size. Every side must floor at 0.
    const clip = clipped(container)!.getAttribute('data-initial-clip')!
    expect(clip).toBe('inset(0px 0px 0px 0px round 12px)')
    expect(clip).not.toContain('-')
  })

  it('disables the clip under reduced motion', () => {
    reduceMotion = true
    const { container } = mount()
    expect(container.querySelector('[data-initial-clip]:not([data-initial-clip=""])')).toBeNull()
    reduceMotion = false
  })

  it('disables the clip when there is no morphTarget or no measured height', () => {
    reduceMotion = false
    const noTarget = mount({ morphTarget: undefined })
    expect(noTarget.container.querySelector('[data-initial-clip]:not([data-initial-clip=""])')).toBeNull()
    noTarget.unmount()

    // containerH starts at 0 before the ResizeObserver fires; a 0-height panel
    // would emit a bottom inset larger than the box.
    const unmeasured = mount({ contentH: 0 })
    expect(unmeasured.container.querySelector('[data-initial-clip]:not([data-initial-clip=""])')).toBeNull()
  })

  it('renders children in every mode', () => {
    for (const [reduce, morph] of [[false, true], [true, true], [false, false]] as const) {
      reduceMotion = reduce
      const view = mount({ morph })
      expect(view.getByTestId('panel')).toBeTruthy()
      view.unmount()
    }
    reduceMotion = false
  })
})

describe('OverlayDrawer morph edge and content', () => {
  const edge = (c: HTMLElement) => c.querySelector<HTMLElement>('[data-testid="drawer-morph-edge"]')
  const content = (c: HTMLElement) => c.querySelector<HTMLElement>('[data-testid="drawer-morph-content"]')!
  const json = (el: Element, attr: string) => JSON.parse(el.getAttribute(attr)!)

  it('gives the window a card edge that tracks the clip from the button to the panel and back', () => {
    reduceMotion = false
    const { container } = mount()
    const el = edge(container)!
    expect(el.className).toContain('rounded-xl')
    expect(el.className).toContain('border-border')
    expect(json(el, 'data-initial')).toEqual({ top: 9, left: 8, width: 28, height: 28 })
    expect(json(el, 'data-animate')).toEqual({ top: 0, left: 0, width: 260, height: 600 })
    expect(json(el, 'data-exit')).toEqual({ top: 9, left: 8, width: 28, height: 28 })
  })

  it('starts the card edge on the flyout rect when the open came from it', () => {
    reduceMotion = false
    const { container } = mount({ expandFrom: { x: 8, y: 9, w: 244, h: 300 } })
    expect(json(edge(container)!, 'data-initial')).toEqual({ top: 9, left: 8, width: 244, height: 300 })
  })

  it('fades the content out on collapse and in on open, instead of slicing it', () => {
    reduceMotion = false
    const { container } = mount()
    const el = content(container)
    expect(json(el, 'data-initial')).toEqual({ opacity: 0 })
    expect(json(el, 'data-animate')).toEqual({ opacity: 1 })
    expect(json(el, 'data-exit')).toEqual({ opacity: 0 })
    expect(el.querySelector('[data-testid="panel"]')).toBeTruthy()
  })

  it('skips both during a form switch', () => {
    reduceMotion = false
    morphing = true
    document.documentElement.dataset.layoutMorph = 'unfold'
    try {
      const { container } = mount()
      expect(edge(container)!.getAttribute('data-initial')).toBe('none')
      expect(edge(container)!.getAttribute('data-exit-duration')).toBe('0')
      expect(content(container).getAttribute('data-initial')).toBe('none')
      expect(content(container).getAttribute('data-exit-duration')).toBe('0')
    } finally {
      morphing = false
      delete document.documentElement.dataset.layoutMorph
    }
  })

  it('adds neither when the morph is off', () => {
    reduceMotion = true
    const { container } = mount()
    expect(edge(container)).toBeNull()
    expect(container.querySelector('[data-testid="drawer-morph-content"]')).toBeNull()
    reduceMotion = false
  })
})

describe('OverlayDrawer slide mode', () => {
  // The framer-motion mock forwards every prop it does not read (`style`,
  // `x`, `width`) straight onto the DOM element, so the merged style object is
  // observable there. `x` is a MotionValue in production; here it is passed as a
  // plain value purely to assert it survives the merge and is not overridden by
  // `slideStyle`.
  const X = 'X-MOTION-VALUE' as unknown as import('framer-motion').MotionValue<number>

  const slidePanel = (over: Partial<React.ComponentProps<typeof OverlayDrawer>> = {}) => {
    const { container } = render(
      <OverlayDrawer open width={320} slideX={X} {...over}>
        <div data-testid="panel">panel</div>
      </OverlayDrawer>,
    )
    return container.querySelector('.overflow-hidden') as HTMLElement
  }

  it('merges the caller vertical inset and keeps x/width unoverridden', () => {
    reduceMotion = false
    const panel = slidePanel({ slideStyle: { marginTop: 58, marginBottom: 400 } })
    const style = panel.getAttribute('style') ?? ''
    // The caller's vertical inset lands as BLOCK-AXIS MARGINS, so the panel's own
    // `top`/`bottom` CSS edges (which carry `env()` safe insets no script can
    // read) keep owning where the box starts and ends.
    expect(style).toContain('margin-top: 58px')
    expect(style).toContain('margin-bottom: 400px')
    // …the width the caller passed survives the merge…
    expect(style).toContain('width: 320px')
    // …and `x` (the transform channel, a MotionValue in production) is still
    // applied — slideStyle was spread first, so it cannot displace it. A
    // competing vertical transform would be a bug; the inset is margin-only.
    expect(style).toContain('x: X-MOTION-VALUE')
    expect(style).not.toContain('translateY')
    // The inset must not restate an edge either: `top` belongs to the className.
    // Anchored to a declaration boundary so `margin-top:` does not satisfy it.
    expect(style).not.toMatch(/(?:^|;\s*)top:/)
    expect(panel.querySelector('[data-testid="panel"]')).toBeTruthy()
  })

  it('is a no-op when no vertical inset is supplied (the desktop-free slide branch)', () => {
    reduceMotion = false
    const panel = slidePanel()
    const style = panel.getAttribute('style') ?? ''
    // Nothing forces a margin when the caller passes no slideStyle; x/width remain.
    expect(style).not.toContain('margin')
    expect(style).toContain('width: 320px')
    expect(style).toContain('x: X-MOTION-VALUE')
    expect(panel.querySelector('[data-testid="panel"]')).toBeTruthy()
  })
})

// #23564: the phone's slide-mode drawer is drawn over the chat pane, so it
// marks itself as covering it (paneVisibility); the desktop drawer sits beside
// the pane and does not.
describe('OverlayDrawer: covering the chat pane', () => {
  it('marks the slide-mode drawer as covering only while it is open, and never the desktop drawer', () => {
    // The same stand-in MotionValue the slide-mode test above uses: the
    // framer-motion mock forwards it untouched.
    const X = 'X-MOTION-VALUE' as unknown as import('framer-motion').MotionValue<number>
    const slide = render(<OverlayDrawer open width={320} slideX={X} coversPane><div>x</div></OverlayDrawer>)
    expect(paneCovered(document)).toBe(true)
    // Sliding out: still mounted (the caller holds `open` until the slide-out
    // ends), but no longer covering, so a tap that opened a chat and closed the
    // drawer lands on a visible transcript.
    slide.rerender(<OverlayDrawer open width={320} slideX={X} coversPane={false}><div>x</div></OverlayDrawer>)
    expect(paneCovered(document)).toBe(false)
    slide.unmount()
    render(<OverlayDrawer open width={280}><div>x</div></OverlayDrawer>)
    expect(paneCovered(document)).toBe(false)
  })
})
