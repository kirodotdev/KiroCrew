/**
 * An app's guide on its own page: the steps its page starts (`AppGuide`), drawn
 * by the dashboard or by the app's own components (`useGuideUi`). The agent's
 * `app.show` through the same components is in `appDrawing.appShow.test.tsx`.
 *
 * happy-dom lays nothing out, so each control fakes its own box.
 */
import { describe, it, expect, afterEach, beforeEach, vi } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import { useLayoutEffect, useRef, useState } from 'react'
import { AppGuide, useGuideUi, type AppGuideStep, type GuideStepProps, type GuideUi } from '../app-sdk/appGuide'
import AppGuideHost from './AppGuideHost'
import { setGuideLayerBusy } from './appGuideStore'
import { appTargetRef, guideAppRootProps } from './appTargets'
import { GUIDE_TARGET_WAIT_MS } from './useGuideStepTracker'
import { GuidePanel, nearbyControlBoxes, pageChromeBoxes } from './GuideLayer'
import { inSight } from './openModalDialog'
import { PAGE_AREA_LAYER_CLASS } from './pageAreaLayer'
import { tickTracker } from '../test/GuideLayerTestUtils'
import { mainStackingClass } from '../utils/terminalFullscreen'
import { MORE_BELOW_MASK } from '../hooks/useScrollEdges'
import { Dialog, DialogContent, DialogTitle } from '../components/ui/dialog'
import './PageGuide'

const APP = 'ledger-lens'
const STEPS: readonly AppGuideStep[] = [
  { target: 'filter', text: 'Pick a month here.' },
  { target: 'export', text: 'Export sends that month as a file.' },
]
const BOX = { top: 100, left: 120, width: 60, height: 24 }

function Control({ id }: { id: string }) {
  const own = appTargetRef(APP, id)
  return (
    <button type="button" ref={(el) => {
      if (el) el.getBoundingClientRect = () => ({ ...BOX, right: 180, bottom: 124, x: 120, y: 100, toJSON: () => ({}) }) as DOMRect
      own?.(el)
    }}>{id}</button>
  )
}

const onStep = vi.fn()

function Page({ steps = STEPS, ui, controls = ['filter', 'export'] }: { steps?: readonly AppGuideStep[]; ui?: GuideUi; controls?: readonly string[] }) {
  const [step, setStep] = useState<number | null>(null)
  useGuideUi(ui ?? {})
  return (
    <>
      <button type="button" onClick={() => setStep(0)}>Show me around</button>
      <button type="button" onClick={() => setStep(9)}>Bad step</button>
      <input aria-label="draft" />
      {controls.map((id, i) => <Control key={i} id={id} />)}
      <AppGuide steps={steps} step={step} onStep={(next, finished) => { onStep(next, finished); setStep(next) }} />
    </>
  )
}

/** happy-dom opens a `<dialog>` but answers no to `:modal`; a browser tells `showModal()` from `show()`. */
function realNativeDialogs() {
  const modal = new WeakSet<Element>()
  const matches = Element.prototype.matches
  vi.spyOn(HTMLDialogElement.prototype, 'showModal').mockImplementation(function (this: HTMLDialogElement) { modal.add(this); this.open = true })
  vi.spyOn(HTMLDialogElement.prototype, 'show').mockImplementation(function (this: HTMLDialogElement) { modal.delete(this); this.open = true })
  vi.spyOn(Element.prototype, 'matches').mockImplementation(function (this: Element, q: string) {
    return q === ':modal' ? modal.has(this) && this.hasAttribute('open') : matches.call(this, q)
  })
}

/** A `<dialog>` an app opens itself; the browser adds only `open` to it. */
function NativeDialog({ modal = true }: { modal?: boolean }) {
  const ref = useRef<HTMLDialogElement>(null)
  useLayoutEffect(() => { if (modal) ref.current?.showModal(); else ref.current?.show() }, [modal])
  return <dialog ref={ref}>A native dialog</dialog>
}

const DIALOGS = {
  native: <NativeDialog />,
  // Radix's AlertDialog, which an app may bring along.
  alert: <div role="alertdialog" data-state="open">Sure?</div>,
  aria: <div role="dialog" aria-modal="true">A dialog</div>,
  // `ui/dialog`, as "Search all chats" renders it.
  radix: <div role="dialog" data-state="open">A dialog</div>,
  popover: <div data-radix-popper-content-wrapper=""><div role="dialog" data-state="open">A popover</div></div>,
}

function Host({ active = true, dialog, ...page }: { active?: boolean; dialog?: keyof typeof DIALOGS } & Parameters<typeof Page>[0]) {
  return (
    <>
      <AppGuideHost app={APP} displayName="Ledger Lens" active={active}>
        <div {...guideAppRootProps(APP)}><Page {...page} /></div>
      </AppGuideHost>
      {dialog && DIALOGS[dialog]}
    </>
  )
}

const Bubble = ({ app, text, step, total, next, close }: GuideStepProps) => (
  <div data-testid="bubble">
    <p>{`${app}: ${text} (${step}/${total})`}</p>
    <button type="button" onClick={next}>Go on</button>
    <button type="button" onClick={close}>Stop</button>
  </div>
)
const Circle = ({ rect }: GuideStepProps) => <i data-testid="circle" data-rect={JSON.stringify(rect)} />
const Broken = () => { throw new Error('bad drawing') }

const card = () => screen.queryByTestId('guide-pill')

/** Fakes the box of the dashboard's page area (`#main-content`); `set` changes it. */
function mainContent(box: { top: number; left: number; width: number; height: number }) {
  const main = document.createElement('div')
  main.id = 'main-content'
  let b = box
  main.getBoundingClientRect = () => ({ ...b, right: b.left + b.width, bottom: b.top + b.height, x: b.left, y: b.top, toJSON: () => ({}) }) as DOMRect
  document.body.appendChild(main)
  return { set: (next: typeof box) => { b = next }, remove: () => main.remove() }
}

async function start() {
  const button = screen.getByText('Show me around')
  button.focus()
  fireEvent.click(button)
  await tickTracker(2)
}

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true })
  onStep.mockReset()
  realNativeDialogs()
})

afterEach(() => {
  vi.restoreAllMocks()
  vi.useRealTimers()
})

describe('the page starts its own steps, drawn by the dashboard', () => {
  it('walks to Done, names the app, and gives the keyboard back', async () => {
    render(<Host />)
    expect(card()).toBeNull()
    await start()
    expect(screen.getByTestId('guide-from-app').textContent).toBe('From Ledger Lens')
    expect(screen.getByTestId('guide-step-text').textContent).toBe('Pick a month here.')
    expect(screen.getByTestId('guide-target-outline')).toBeTruthy()
    expect(document.activeElement).toBe(card())

    fireEvent.click(screen.getByTestId('guide-next'))
    await tickTracker(2)
    expect(onStep).toHaveBeenLastCalledWith(1, false)
    expect(screen.getByTestId('guide-next').textContent).toBe('Done')
    screen.getByTestId('guide-next').focus()
    fireEvent.click(screen.getByTestId('guide-next'))
    await tickTracker()
    expect(onStep).toHaveBeenLastCalledWith(null, true)
    expect(card()).toBeNull()
    expect(document.activeElement).toBe(screen.getByText('Show me around'))
  })

  it('Close and Escape end it early', async () => {
    render(<Host />)
    await start()
    fireEvent.click(screen.getByTestId('guide-app-close'))
    expect(onStep).toHaveBeenLastCalledWith(null, false)
    expect(card()).toBeNull()

    await start()
    onStep.mockReset()
    fireEvent.keyDown(document.body, { key: 'Escape' })
    expect(onStep).toHaveBeenCalledTimes(1)
    expect(onStep).toHaveBeenLastCalledWith(null, false)
    expect(card()).toBeNull()
  })

  it('leaves the screen with its page, dead to Escape, and returns at the same step', async () => {
    const view = render(<Host />)
    await start()
    fireEvent.click(screen.getByTestId('guide-next'))
    onStep.mockReset()
    view.rerender(<Host active={false} />)
    expect(card()).toBeNull()
    fireEvent.keyDown(document.body, { key: 'Escape' })
    expect(onStep).not.toHaveBeenCalled()
    view.rerender(<Host />)
    await tickTracker(2)
    expect(screen.getByTestId('guide-step-text').textContent).toBe(STEPS[1].text)
    view.unmount()
    expect(card()).toBeNull()
  })

  it.each([
    ['a modal dialog', (view: ReturnType<typeof render>, on: boolean) => view.rerender(<Host dialog={on ? 'aria' : undefined} />)],
    ['a Radix dialog', (view: ReturnType<typeof render>, on: boolean) => view.rerender(<Host dialog={on ? 'radix' : undefined} />)],
    ['a native modal dialog', (view: ReturnType<typeof render>, on: boolean) => view.rerender(<Host dialog={on ? 'native' : undefined} />)],
    ['a Radix alert dialog', (view: ReturnType<typeof render>, on: boolean) => view.rerender(<Host dialog={on ? 'alert' : undefined} />)],
    ['the dashboard\'s own guide', (_: ReturnType<typeof render>, on: boolean) => setGuideLayerBusy(on)],
  ])('waits behind %s and comes back at the same step', async (_name, toggle) => {
    const view = render(<Host />)
    await start()
    fireEvent.click(screen.getByTestId('guide-next'))
    await tickTracker(2)
    await act(async () => { toggle(view, true) })
    expect(card()).toBeNull()
    expect(screen.queryByTestId('guide-target-outline')).toBeNull()
    await act(async () => { toggle(view, false) })
    await tickTracker(2)
    expect(screen.getByTestId('guide-step-text').textContent).toBe(STEPS[1].text)
  })

  describe('never scrolls the page behind an open dialog', () => {
    const scrolls = () => {
      const spy = vi.fn()
      vi.spyOn(HTMLElement.prototype, 'scrollIntoView').mockImplementation(spy)
      return spy
    }

    it.each(['aria', 'radix', 'native', 'alert'] as const)('a dialog (%s) open before the guide mounts', async (dialog) => {
      const scrolled = scrolls()
      const view = render(<Host dialog={dialog} />)
      await start()
      expect(card()).toBeNull()
      expect(scrolled).not.toHaveBeenCalled()
      view.rerender(<Host />)
      await tickTracker(2)
      expect(screen.getByTestId('guide-step-text').textContent).toBe(STEPS[0].text)
      expect(scrolled).toHaveBeenCalledTimes(1)
    })

    it('a dialog opened while the guide\'s page was hidden', async () => {
      const view = render(<Host />)
      await start()
      view.rerender(<Host active={false} />)
      view.rerender(<Host active={false} dialog="aria" />)
      const scrolled = scrolls()
      view.rerender(<Host dialog="aria" />)
      await tickTracker(2)
      expect(card()).toBeNull()
      expect(scrolled).not.toHaveBeenCalled()
      view.rerender(<Host />)
      await tickTracker(2)
      expect(scrolled).toHaveBeenCalledTimes(1)
    })

    it.each([
      ['a dialog', () => DIALOGS.aria],
      ['a native modal dialog', () => DIALOGS.native],
      // Its portal puts it in the page one commit later, with the guide's own.
      ['a `ui/dialog`', () => <Dialog open><DialogContent aria-describedby={undefined}><DialogTitle>Sure?</DialogTitle></DialogContent></Dialog>],
    ])('%s that appears together with the next step', async (_name, dialog) => {
      let show: (on: boolean) => void = () => {}
      function Beside() {
        const [on, setOn] = useState(false)
        show = setOn
        return on ? dialog() : null
      }
      render(<><Host /><Beside /></>)
      await start()
      const scrolled = scrolls()
      onStep.mockImplementation(() => show(true))
      fireEvent.click(screen.getByTestId('guide-next'))
      await tickTracker(2)
      expect(card()).toBeNull()
      expect(scrolled).not.toHaveBeenCalled()
      await act(async () => { show(false) })
      await tickTracker(2)
      expect(screen.getByTestId('guide-step-text').textContent).toBe(STEPS[1].text)
      expect(scrolled).toHaveBeenCalledTimes(1)
    })
  })

  describe('does not wait for a dialog nobody can see', () => {
    beforeEach(() => {
      // The browser's own rule for the attribute, which happy-dom leaves out.
      const css = document.createElement('style')
      css.textContent = '[hidden] { display: none }'
      document.head.appendChild(css)
      return () => css.remove()
    })

    it.each([
      ['another app\'s page, kept alive under a `hidden` element', (el: HTMLElement, off: boolean) => { el.hidden = off }],
      ['a part of the page that is not displayed', (el: HTMLElement, off: boolean) => { el.style.display = off ? 'none' : '' }],
      ['a part of the page made invisible', (el: HTMLElement, off: boolean) => { el.style.visibility = off ? 'hidden' : '' }],
    ])('%s', async (_name, turn) => {
      const scrolled = vi.spyOn(HTMLElement.prototype, 'scrollIntoView').mockImplementation(() => {})
      render(<><Host /><div data-testid="around">{DIALOGS.aria}{DIALOGS.radix}</div></>)
      const around = screen.getByTestId('around')
      turn(around, true)
      await start()
      expect(screen.getByTestId('guide-step-text').textContent).toBe(STEPS[0].text)
      expect(scrolled).toHaveBeenCalledTimes(1)
      // By hand, with no render: only the watch on the document can tell.
      await act(async () => { turn(around, false) })
      await tickTracker(2)
      expect(card()).toBeNull()
      await act(async () => { turn(around, true) })
      await tickTracker(2)
      expect(screen.getByTestId('guide-step-text').textContent).toBe(STEPS[0].text)
    })

    it('a dialog that fades to invisible, and says so only when the fade ends', async () => {
      // A class or style change starts the fade; the dialog is still seen then.
      let seen = true
      vi.spyOn(Element.prototype, 'checkVisibility').mockImplementation(() => seen)
      render(<Host dialog="aria" />)
      await start()
      expect(card()).toBeNull()
      seen = false
      await act(async () => { screen.getByText('A dialog').dispatchEvent(new Event('transitionend', { bubbles: true })) })
      await tickTracker(2)
      expect(screen.getByTestId('guide-step-text').textContent).toBe(STEPS[0].text)
    })
  })

  describe('Escape belongs to what can be seen', () => {
    // The browser's own rule for the attribute, which happy-dom leaves out.
    beforeEach(() => {
      const css = document.createElement('style')
      css.textContent = '[hidden] { display: none }'
      document.head.appendChild(css)
      return () => css.remove()
    })

    it.each([
      ['a popover dialog', <div key="d" data-radix-popper-content-wrapper=""><div role="dialog" data-state="open">A dialog</div></div>],
      ['a `[data-escape-owner]` surface', <div key="o" data-escape-owner="">A search</div>],
    ])('%s: parked with another app it is skipped, in sight it goes first', async (_name, owner) => {
      render(<><Host /><div data-testid="around" hidden>{owner}</div></>)
      const around = screen.getByTestId('around')
      await start()
      around.hidden = false
      fireEvent.keyDown(document.body, { key: 'Escape' })
      expect(onStep).not.toHaveBeenCalled()
      expect(card()).toBeTruthy()
      around.hidden = true
      fireEvent.keyDown(document.body, { key: 'Escape' })
      expect(onStep).toHaveBeenLastCalledWith(null, false)
      expect(card()).toBeNull()
    })

    it('the app\'s own card marked as a dialog does not keep Escape from the guide', async () => {
      render(<Host ui={{ showStep: () => <div role="dialog">An app card</div> }} />)
      await start()
      expect(screen.getByText('An app card')).toBeTruthy()
      fireEvent.keyDown(document.body, { key: 'Escape' })
      expect(onStep).toHaveBeenLastCalledWith(null, false)
    })

    it('an inline, non-modal dialog panel on the page does not keep Escape from the guide', async () => {
      render(<><Host /><div role="dialog" aria-label="Details">An inline panel</div></>)
      await start()
      expect(screen.getByText('An inline panel')).toBeTruthy()
      fireEvent.keyDown(document.body, { key: 'Escape' })
      expect(onStep).toHaveBeenLastCalledWith(null, false)
      expect(card()).toBeNull()
    })

    it.each([
      ['a modal dialog', <div key="m" role="dialog" aria-modal="true">A modal</div>],
      ['an open Radix dialog', <div key="r" role="dialog" data-state="open">A Radix dialog</div>],
      ['an open Radix popover', <div key="p" data-radix-popper-content-wrapper=""><div role="dialog" data-state="open">A popover</div></div>],
    ])('%s in sight still takes Escape first', async (_name, owner) => {
      render(<><Host />{owner}</>)
      await start()
      fireEvent.keyDown(document.body, { key: 'Escape' })
      expect(onStep).not.toHaveBeenCalled()
    })
  })

  describe('is placed by what can be seen', () => {
    const boxed = (el: HTMLElement, top: number, left: number, width: number, height: number) => {
      el.getBoundingClientRect = () => ({ top, left, width, height, right: left + width, bottom: top + height, x: left, y: top, toJSON: () => ({}) }) as DOMRect
      return el
    }
    const add = (to: HTMLElement, tag: string, attrs: Record<string, string>) => {
      const el = document.createElement(tag)
      for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v)
      to.appendChild(el)
      return el
    }

    it('keeps clear of the page\'s header, not of a parked page\'s', async () => {
      const main = mainContent({ top: 0, left: 0, width: 1024, height: 768 })
      const el = document.getElementById('main-content')!
      try {
        boxed(add(el, 'header', {}), 128, 0, 1024, 80)
        // Parked, as the browser measures it: no box.
        boxed(add(el, 'div', { 'data-testid': 'page-header', style: 'display: none' }), 0, 0, 0, 0)
        vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockReturnValue(60)
        render(<Host />)
        await start()
        const top = parseFloat(card()!.style.top)
        expect(top + 60 <= 128 || top >= 208).toBe(true)
        const header = { top: 128, left: 0, bottom: 208, right: 1024 }
        expect(pageChromeBoxes({ width: 1024, height: 768 }, document, inSight)).toContainEqual(header)
        // The dashboard's own guides measure as before.
        expect(pageChromeBoxes({ width: 1024, height: 768 })).not.toContainEqual(header)
      } finally {
        main.remove()
      }
    })

    it('leaves no room for a control or a composer made invisible', async () => {
      const main = mainContent({ top: 0, left: 0, width: 1024, height: 768 })
      const el = document.getElementById('main-content')!
      try {
        const button = boxed(add(el, 'button', { style: 'visibility: hidden' }), 40, 120, 60, 24)
        const at = { top: 100, left: 120, width: 60, height: 24 }
        const vp = { width: 1024, height: 768 }
        expect(nearbyControlBoxes(at, document, Infinity, vp, inSight)).toEqual([])
        button.style.visibility = ''
        expect(nearbyControlBoxes(at, document, Infinity, vp, inSight)).toHaveLength(1)

        // Waiting for its control, the card sits at the page's bottom.
        const composer = boxed(add(el, 'div', { 'data-guide-keep-clear': '' }), 640, 0, 1024, 128)
        vi.spyOn(console, 'warn').mockImplementation(() => {})
        const view = render(<Host controls={[]} />)
        await start()
        await act(async () => { await vi.advanceTimersByTimeAsync(GUIDE_TARGET_WAIT_MS) })
        const above = parseFloat(card()!.style.bottom)
        expect(above).toBeGreaterThan(128)
        composer.style.visibility = 'hidden'
        view.rerender(<Host controls={[]} steps={[{ target: 'filter', text: 'Other words.' }]} />)
        await tickTracker(2)
        expect(card()!.style.bottom === '' || parseFloat(card()!.style.bottom) < 128).toBe(true)
      } finally {
        main.remove()
      }
    })
  })

  it('waits for a native dialog its app opens and closes by itself, not for one that is not modal', async () => {
    render(<><Host /><dialog data-testid="own">Own</dialog></>)
    const own = screen.getByTestId<HTMLDialogElement>('own')
    await start()
    await act(async () => { own.showModal() })
    expect(card()).toBeNull()
    await act(async () => { own.close() })
    await tickTracker(2)
    expect(screen.getByTestId('guide-step-text').textContent).toBe(STEPS[0].text)
    await act(async () => { own.show() })
    await tickTracker(2)
    expect(screen.getByTestId('guide-step-text').textContent).toBe(STEPS[0].text)
  })

  it('stays over a Radix popover, which is not modal', async () => {
    const view = render(<Host />)
    await start()
    view.rerender(<Host dialog="popover" />)
    await tickTracker(2)
    expect(screen.getByTestId('guide-step-text').textContent).toBe(STEPS[0].text)
  })

  it('stays usable with the control missing, and finds one that comes very late', async () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    const view = render(<Host controls={[]} />)
    await start()
    // Past every attempt the tracker would make for a guide that gives up.
    for (let i = 0; i < 6; i++) await act(async () => { await vi.advanceTimersByTimeAsync(GUIDE_TARGET_WAIT_MS) })
    expect(screen.getByTestId('guide-step-text').textContent).toBe(STEPS[0].text)
    expect(screen.queryByTestId('guide-target-outline')).toBeNull()
    expect(warn).toHaveBeenCalledTimes(1)
    expect(warn.mock.calls[0].join(' ')).toContain('no single control marked')
    expect(warn.mock.calls[0]).toContain('filter')
    view.rerender(<Host controls={['filter']} />)
    await tickTracker(2)
    expect(screen.getByTestId('guide-target-outline')).toBeTruthy()
  })

  it('says when several copies are shown, and draws nothing for a step that is not there', async () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    render(<Host controls={['filter', 'filter']} />)
    await start()
    await act(async () => { await vi.advanceTimersByTimeAsync(GUIDE_TARGET_WAIT_MS * 2) })
    expect(warn.mock.calls[0].join(' ')).toContain('no single control marked')
    fireEvent.click(screen.getByText('Bad step'))
    expect(card()).toBeNull()
    expect(warn.mock.calls.at(-1)?.join(' ')).toContain('no step 9')
  })

  it('draws nothing off the app\'s own page, and says so', () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {})
    render(<AppGuide steps={STEPS} step={0} onStep={onStep} />)
    expect(card()).toBeNull()
    expect(warn.mock.calls[0].join(' ')).toContain('only on the app\'s own page')
  })

  it('keeps the card inside the app\'s page area, never over the dashboard beside it', async () => {
    // A page area from x=100 to x=500; centred on the control (x=150) the card
    // would start left of it, over the sidebar.
    const main = mainContent({ top: 0, left: 100, width: 400, height: 768 })
    try {
      render(<Host />)
      await start()
      const style = card()!.style
      const left = parseFloat(style.left)
      expect(left).toBeGreaterThanOrEqual(108)
      expect(left + parseFloat(style.width)).toBeLessThanOrEqual(492)
      // The tracker's next tick updates the page's guide: let it land in act.
      await tickTracker()
    } finally {
      main.remove()
    }
  })

  // A terminal docked under the page: the page area ends at y=500 of 768.
  const DOCKED = { top: 0, left: 0, width: 1024, height: 500 }

  it('keeps the card above a terminal docked under the page, waiting for its control or not', async () => {
    vi.spyOn(console, 'warn').mockImplementation(() => {})
    const main = mainContent(DOCKED)
    try {
      const view = render(<Host controls={[]} />)
      await start()
      await act(async () => { await vi.advanceTimersByTimeAsync(GUIDE_TARGET_WAIT_MS) })
      expect(card()!.dataset.placement).toBe('chip')
      // Its bottom edge 8px above the area's, its top inside the area.
      expect(card()!.style.bottom).toBe('276px')
      expect(card()!.style.maxHeight).toBe('484px')
      view.rerender(<Host />)
      await tickTracker(2)
      expect(card()!.dataset.placement).not.toBe('chip')
      expect(card()!.style.maxHeight).toBe('484px')
    } finally {
      main.remove()
    }
  })

  it('follows the page area when it changes size while the control is missing', async () => {
    vi.spyOn(console, 'warn').mockImplementation(() => {})
    const observers: ResizeObserverCallback[] = []
    vi.stubGlobal('ResizeObserver', class {
      constructor(cb: ResizeObserverCallback) { observers.push(cb) }
      observe() {}
      unobserve() {}
      disconnect() {}
    })
    const main = mainContent({ ...DOCKED, height: 768 })
    try {
      render(<Host controls={[]} />)
      await start()
      await act(async () => { await vi.advanceTimersByTimeAsync(GUIDE_TARGET_WAIT_MS) })
      expect(card()!.style.bottom).toBe('')
      main.set(DOCKED)
      await act(async () => { for (const cb of observers) cb([], {} as ResizeObserver) })
      expect(card()!.style.bottom).toBe('276px')
      // The tracker's next tick updates the page's guide: let it land in act.
      await tickTracker()
    } finally {
      main.remove()
      vi.unstubAllGlobals()
    }
  })

  it('places the dashboard\'s own panel as before: no `area`, no bound but the window', () => {
    const main = mainContent(DOCKED)
    try {
      const props = { obstacles: [], reserved: [], label: 'Guide', reduceMotion: true, panelRef: { current: null } }
      const view = render(<GuidePanel rect={null} {...props}>step</GuidePanel>)
      expect(card()!.style.bottom).toBe('')
      expect(card()!.style.maxHeight).toBe('752px')
      view.rerender(<GuidePanel rect={{ top: 100, left: 120, width: 60, height: 24 }} {...props}>step</GuidePanel>)
      expect(card()!.dataset.placement).not.toBe('chip')
      expect(card()!.style.maxHeight).toBe('752px')
    } finally {
      main.remove()
    }
  })

  it('scrolls only the step\'s text in a card cut short, keeping Close and Next in view', async () => {
    render(<Host />)
    await start()
    const body = screen.getByTestId('guide-step-body')
    expect(body.className).toContain('min-h-0')
    expect(body.className).toContain('overflow-y-auto')
    expect(body.contains(screen.getByTestId('guide-step-text'))).toBe(true)
    expect(body.contains(screen.getByTestId('guide-app-close'))).toBe(false)
    expect(body.contains(screen.getByTestId('guide-next'))).toBe(false)
  })
})

describe('the app draws its own look', () => {
  it('keeps our strip with Close at the top while the app\'s part scrolls', async () => {
    render(<Host ui={{ showStep: Bubble }} />)
    await start()
    const strip = screen.getByTestId('guide-app-strip')
    expect(strip.className).toContain('sticky')
    expect(strip.className).toContain('top-0')
    expect(strip.contains(screen.getByTestId('guide-app-close'))).toBe(true)
  })

  it('draws both parts, under our strip, and reports through the same calls', async () => {
    render(<Host ui={{ highlight: Circle, showStep: Bubble }} />)
    await start()
    expect(screen.getByTestId('bubble').textContent).toContain('Ledger Lens: Pick a month here. (1/2)')
    expect(JSON.parse(screen.getByTestId('circle').dataset.rect!)).toEqual(BOX)
    expect(screen.queryByTestId('guide-target-outline')).toBeNull()
    expect(screen.queryByTestId('guide-step-text')).toBeNull()
    // Ours whatever the app draws, and outside the app's elements.
    expect(screen.getByTestId('guide-from-app').textContent).toBe('From Ledger Lens')
    expect(screen.getByTestId('guide-app-step').contains(screen.getByTestId('guide-app-close'))).toBe(false)
    expect(screen.getByTestId('guide-app-highlight').hasAttribute('inert')).toBe(true)

    fireEvent.click(screen.getByText('Go on'))
    await tickTracker(2)
    expect(onStep).toHaveBeenLastCalledWith(1, false)
    expect(screen.getByTestId('bubble').textContent).toContain('(2/2)')
    fireEvent.click(screen.getByText('Go on'))
    expect(onStep).toHaveBeenLastCalledWith(null, true)
    expect(screen.queryByTestId('bubble')).toBeNull()

    await start()
    fireEvent.click(screen.getByText('Stop'))
    expect(onStep).toHaveBeenLastCalledWith(null, false)
  })

  it('keeps our part for the one the app leaves out', async () => {
    render(<Host ui={{ showStep: Bubble }} />)
    await start()
    expect(screen.getByTestId('bubble')).toBeTruthy()
    expect(screen.getByTestId('guide-target-outline')).toBeTruthy()
  })

  it('warns about a control that removes data in both looks, and tells the app', async () => {
    const steps = [{ ...STEPS[0], caution: true }, STEPS[1]]
    const CautionBubble = ({ caution, next }: GuideStepProps) => <button type="button" onClick={next}>{caution ? 'careful' : 'safe'}</button>
    const view = render(<Host steps={steps} />)
    await start()
    expect(screen.getByTestId('guide-step-caution')).toBeTruthy()
    view.rerender(<Host steps={steps} ui={{ showStep: CautionBubble }} />)
    await tickTracker(2)
    expect(screen.getByTestId('guide-step-caution')).toBeTruthy()
    fireEvent.click(screen.getByText('careful'))
    await tickTracker(2)
    expect(screen.getByText('safe')).toBeTruthy()
    expect(screen.queryByTestId('guide-step-caution')).toBeNull()
  })

  it('scrolls the caution with the app\'s part, outside the app\'s box, and keeps Close in the strip', async () => {
    render(<Host steps={[{ ...STEPS[0], caution: true }, STEPS[1]]} ui={{ showStep: Bubble }} />)
    await start()
    const caution = screen.getByTestId('guide-step-caution')
    const strip = screen.getByTestId('guide-app-strip')
    const scroll = screen.getByTestId('guide-app-scroll')
    expect(scroll.contains(caution)).toBe(true)
    expect(screen.getByTestId('guide-app-step').contains(caution)).toBe(false)
    expect(strip.contains(caution)).toBe(false)
    expect(caution.closest('[data-guide-untrusted]')).toBeNull()
    expect(strip.contains(screen.getByTestId('guide-app-close'))).toBe(true)
    expect(scroll.contains(screen.getByTestId('guide-app-close'))).toBe(false)
  })

  it('uses our card while the control is not on screen', async () => {
    render(<Host ui={{ showStep: Bubble }} controls={[]} />)
    await start()
    await tickTracker(4)
    expect(screen.queryByTestId('bubble')).toBeNull()
    expect(screen.getByTestId('guide-step-text').textContent).toBe(STEPS[0].text)
  })

  it('falls back to ours at the same step when a part throws, and the page keeps its input', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {})
    render(<Host ui={{ highlight: Broken, showStep: Broken }} />)
    const draft = screen.getByLabelText<HTMLInputElement>('draft')
    fireEvent.change(draft, { target: { value: 'half typed' } })
    await start()
    expect(screen.getByTestId('guide-step-text').textContent).toBe(STEPS[0].text)
    expect(screen.getByTestId('guide-target-outline')).toBeTruthy()
    expect(screen.getByLabelText('draft')).toBe(draft)
    expect(draft.value).toBe('half typed')
  })

  it('ignores a next() that comes after another step is shown', async () => {
    const got: GuideStepProps[] = []
    const Keeps = (props: GuideStepProps) => { got.push(props); return <button type="button" onClick={props.next}>Go on</button> }
    render(<Host ui={{ showStep: Keeps }} />)
    await start()
    const late = got[0]
    fireEvent.click(screen.getByText('Go on'))
    await tickTracker(2)
    onStep.mockReset()
    act(() => { late.next(); late.close() })
    expect(onStep).not.toHaveBeenCalled()
    fireEvent.click(screen.getByText('Go on'))
    expect(onStep).toHaveBeenLastCalledWith(null, true)
  })

  it('ignores a next() kept from a step after the person closed the guide', async () => {
    const got: GuideStepProps[] = []
    const Keeps = (props: GuideStepProps) => { got.push(props); return <button type="button" onClick={props.next}>Go on</button> }
    render(<Host ui={{ showStep: Keeps }} />)
    await start()
    const late = got[0]
    fireEvent.click(screen.getByTestId('guide-app-close'))
    expect(onStep).toHaveBeenLastCalledWith(null, false)
    onStep.mockReset()
    act(() => { late.next() })
    await tickTracker(2)
    expect(onStep).not.toHaveBeenCalled()
    expect(card()).toBeNull()
  })

  it('ignores a next() kept from a drawing whose control went away, also once it is drawn again', async () => {
    const got: GuideStepProps[] = []
    const Keeps = (props: GuideStepProps) => { got.push(props); return <button type="button" onClick={props.next}>Go on</button> }
    const view = render(<Host ui={{ showStep: Keeps }} />)
    await start()
    const late = got[0]
    view.rerender(<Host ui={{ showStep: Keeps }} controls={['export']} />)
    await tickTracker(4)
    expect(screen.getByTestId('guide-step-text').textContent).toBe(STEPS[0].text)
    act(() => { late.next(); late.close() })
    expect(onStep).not.toHaveBeenCalled()

    view.rerender(<Host ui={{ showStep: Keeps }} />)
    await tickTracker(2)
    expect(screen.getByText('Go on')).toBeTruthy()
    act(() => { late.next() })
    expect(onStep).not.toHaveBeenCalled()
    fireEvent.click(screen.getByText('Go on'))
    expect(onStep).toHaveBeenLastCalledWith(1, false)
  })

  it('ignores a next() kept from another AppGuide whose first step is on the same control', async () => {
    const got: GuideStepProps[] = []
    const Keeps = (props: GuideStepProps) => { got.push(props); return <button type="button" onClick={props.next}>Go on</button> }
    // The same words on the same control: only which AppGuide it is differs.
    function Tours() {
      const [tour, setTour] = useState(0)
      const [step, setStep] = useState<number | null>(0)
      useGuideUi({ showStep: Keeps })
      return (
        <>
          <button type="button" onClick={() => setTour(1)}>Other tour</button>
          <Control id="filter" />
          <Control id="export" />
          <AppGuide key={tour} steps={STEPS} step={step} onStep={(next, finished) => { onStep(tour, next, finished); setStep(next) }} />
        </>
      )
    }
    render(<AppGuideHost app={APP} displayName="Ledger Lens" active><div {...guideAppRootProps(APP)}><Tours /></div></AppGuideHost>)
    await tickTracker(2)
    const late = got.at(-1)!
    fireEvent.click(screen.getByText('Other tour'))
    await tickTracker(2)
    expect(screen.getByText('Go on')).toBeTruthy()
    act(() => { late.next(); late.close() })
    expect(onStep).not.toHaveBeenCalled()
    fireEvent.click(screen.getByText('Go on'))
    expect(onStep).toHaveBeenLastCalledWith(1, 1, false)
  })

  it.each<[string, readonly AppGuideStep[]]>([
    ['other words', [{ target: 'filter', text: 'Another tour starts here.' }, STEPS[1]]],
    ['another length', [...STEPS, { target: 'export', text: 'One more.' }]],
  ])('ignores a next() kept from before the steps were swapped for a tour with %s on the same control', async (_name, other) => {
    const got: GuideStepProps[] = []
    const Keeps = (props: GuideStepProps) => { got.push(props); return <button type="button" onClick={props.next}>Go on</button> }
    const view = render(<Host ui={{ showStep: Keeps }} />)
    await start()
    const late = got.at(-1)!
    view.rerender(<Host ui={{ showStep: Keeps }} steps={other} />)
    await tickTracker(2)
    expect(got.at(-1)!.text).toBe(other[0].text)
    onStep.mockReset()
    act(() => { late.next(); late.close() })
    expect(onStep).not.toHaveBeenCalled()
    fireEvent.click(screen.getByText('Go on'))
    expect(onStep).toHaveBeenLastCalledWith(1, false)
  })

  it('keeps next() and close() through a re-render with the same steps', async () => {
    const got: GuideStepProps[] = []
    const Keeps = (props: GuideStepProps) => { got.push(props); return <button type="button" onClick={props.next}>Go on</button> }
    const view = render(<Host ui={{ showStep: Keeps }} />)
    await start()
    const kept = got.at(-1)!
    const drawn = got.length
    view.rerender(<Host ui={{ showStep: Keeps }} steps={STEPS.map(s => ({ ...s }))} />)
    await tickTracker(2)
    expect(got.length).toBeGreaterThan(drawn)
    for (const props of got.slice(drawn)) {
      expect(props.next).toBe(kept.next)
      expect(props.close).toBe(kept.close)
    }
    act(() => { kept.next() })
    expect(onStep).toHaveBeenLastCalledWith(1, false)
  })

  it.each<[string, GuideUi]>([
    ['card', { showStep: () => <div role="dialog" data-state="open">An app card</div> }],
    ['highlight', { highlight: () => <div role="dialog" data-state="open">An app ring</div> }],
  ])('stays shown when the app\'s %s is itself marked as an open dialog', async (_name, ui) => {
    render(<Host ui={ui} />)
    await start()
    await tickTracker(2)
    expect(card()).toBeTruthy()
    expect(screen.getByText(/An app (card|ring)/)).toBeTruthy()
  })

  it('keeps the keyboard in the panel when the next step is drawn, and leaves it on the page', async () => {
    render(<Host ui={{ showStep: Bubble }} />)
    await start()
    screen.getByText('Go on').focus()
    fireEvent.click(screen.getByText('Go on'))
    await tickTracker(2)
    expect(screen.getByTestId('bubble').textContent).toContain('(2/2)')
    expect(document.activeElement).toBe(card())

    fireEvent.click(screen.getByText('Stop'))
    await start()
    const draft = screen.getByLabelText<HTMLInputElement>('draft')
    draft.focus()
    fireEvent.click(screen.getByText('Go on'))
    await tickTracker(2)
    expect(screen.getByTestId('bubble').textContent).toContain('(2/2)')
    expect(document.activeElement).toBe(draft)
  })
})

// The real sources, so a surface's level is read where it is set, not copied.
const SOURCES = import.meta.glob(
  ['../components/BottomTerminalPanel.tsx', '../pages/chat/page/ChatSidePanels.tsx', '../components/ui/dialog.tsx', '../components/Modal.tsx', '../components/QuickSearchSurface.tsx', '../shell/nav/navRail.tsx'],
  { query: '?raw', import: 'default', eager: true },
) as Record<string, string>

/** The z-index the class *near* in *file* sets. */
function levelIn(file: string, near: RegExp): number {
  const m = SOURCES[file].match(near)
  if (!m) throw new Error(`no ${near} in ${file}`)
  return Number(m[1])
}

const z = (cls: string) => Number(/(?:^| )z-\[(\d+)\]/.exec(cls)![1])
const layer = () => document.querySelector<HTMLElement>('[data-testid="guide-page-area-layer"]')

/** What is drawn at a point: *cover* while set, as a surface over the page answers a hit test. */
function hitTest() {
  const saved = Object.getOwnPropertyDescriptor(document, 'elementFromPoint')
  let cover: Element | null = null
  Object.defineProperty(document, 'elementFromPoint', { configurable: true, value: () => cover })
  return {
    set: (el: Element | null) => { cover = el },
    restore: () => {
      if (saved) Object.defineProperty(document, 'elementFromPoint', saved)
      else delete (document as unknown as Record<string, unknown>).elementFromPoint
    },
  }
}

describe('drawn at the page area\'s own level, under what the dashboard puts over the page', () => {
  it('sits inside main in a stacking context of its own, and leaves the page\'s chrome to the page', async () => {
    const main = mainContent({ top: 0, left: 0, width: 1024, height: 768 })
    try {
      render(<Host ui={{ highlight: Circle }} />)
      await start()
      const el = layer()!
      expect(el.parentElement).toBe(document.getElementById('main-content'))
      expect(el.className).toBe(PAGE_AREA_LAYER_CLASS)
      // `position: fixed` with a z-index is a stacking context; no size, no clicks.
      expect(el.className.split(' ')).toEqual(expect.arrayContaining(['fixed', 'pointer-events-none', 'h-0', 'w-0']))
      expect(el.matches('[data-guide-layer]')).toBe(true)
      expect(el.contains(card())).toBe(true)
      expect(el.contains(screen.getByTestId('guide-app-highlight'))).toBe(true)
      // The card stays over the outline and the app's ring inside it.
      expect(z(card()!.className)).toBeGreaterThan(z(screen.getByTestId('guide-app-highlight').className))
    } finally {
      main.remove()
    }
  })

  it('never takes its own parts for the page\'s chrome', () => {
    const main = mainContent({ top: 0, left: 0, width: 1024, height: 768 })
    try {
      const box = (el: HTMLElement, b: { top: number; height: number }) => {
        el.getBoundingClientRect = () => ({ top: b.top, left: 0, width: 1024, height: b.height, right: 1024, bottom: b.top + b.height, x: 0, y: b.top, toJSON: () => ({}) }) as DOMRect
        return el
      }
      const own = document.createElement('div')
      own.setAttribute('data-guide-layer', '')
      for (const [tag, cls] of [['div', 'sticky'], ['div', 'fixed'], ['header', ''], ['nav', '']]) {
        const el = box(document.createElement(tag), { top: 0, height: 60 })
        el.className = cls
        own.appendChild(el)
      }
      document.getElementById('main-content')!.appendChild(own)
      expect(pageChromeBoxes({ width: 1024, height: 768 })).toEqual([])
    } finally {
      main.remove()
    }
  })

  it('isolates main while the terminal is full-screen, so the terminal stays over the guide', () => {
    expect(mainStackingClass({ isTerminalFullscreen: true, terminalEnabled: true, terminalPoppedOut: false }).split(' ')).toContain('isolate')
  })

  const COVERS: [string, number | 'route'][] = [
    ['the full-screen terminal', levelIn('../components/BottomTerminalPanel.tsx', /fullscreen \? 'absolute inset-0 z-\[(\d+)\]'/)],
    ['the full-screen side panel', levelIn('../pages/chat/page/ChatSidePanels.tsx', /'fixed top-safe bottom-safe inset-x-safe-shell z-\[(\d+)\]/)],
    ['the phone side panel', levelIn('../pages/chat/page/ChatSidePanels.tsx', /'fixed top-safe-offset-\[42px\] bottom-safe inset-x-safe-shell z-\[(\d+)\]/)],
    ['the phone nav drawer\'s scrim', levelIn('../shell/nav/navRail.tsx', /"fixed inset-0 z-\[(\d+)\] bg-black\/50/)],
    ['a dialog', levelIn('../components/ui/dialog.tsx', /'fixed inset-0 z-\[(\d+)\] bg-bg\/60/)],
    ['a Modal', levelIn('../components/Modal.tsx', /'z-\[10000\]' : 'z-\[(\d+)\]'/)],
    ['the command palette', levelIn('../components/QuickSearchSurface.tsx', /"fixed left-safe right-safe z-\[(\d+)\]/)],
    ['settings', 'route'],
    ['another route', 'route'],
  ]

  it.each(COVERS)('under %s: no Escape, no focus, no callback, and the same step after', async (_name, level) => {
    const hits = hitTest()
    try {
      if (level !== 'route') expect(level).toBeGreaterThan(z(PAGE_AREA_LAYER_CLASS))
      const view = render(<Host />)
      const cover = document.createElement('div')
      document.body.appendChild(cover)
      // Covered from the first showing: the keyboard stays where the person pressed.
      if (level === 'route') view.rerender(<Host active={false} />)
      else hits.set(cover)
      await start()
      if (level === 'route') {
        expect(card()).toBeNull()
      } else {
        expect(card()).toBeTruthy()
        expect(document.activeElement).toBe(screen.getByText('Show me around'))
      }
      onStep.mockReset()
      fireEvent.keyDown(document.body, { key: 'Escape' })
      expect(onStep).not.toHaveBeenCalled()
      // The cover goes: the same step, and Escape is the guide's again.
      if (level === 'route') view.rerender(<Host />)
      else hits.set(null)
      await tickTracker(2)
      expect(screen.getByTestId('guide-step-text').textContent).toBe(STEPS[0].text)
      fireEvent.keyDown(document.body, { key: 'Escape' })
      expect(onStep).toHaveBeenLastCalledWith(null, false)
      cover.remove()
    } finally {
      hits.restore()
    }
  })

  it('leaves the dashboard\'s own panel where it was, with the same classes', () => {
    const main = mainContent({ top: 0, left: 0, width: 1024, height: 768 })
    try {
      const props = { obstacles: [], reserved: [], label: 'Guide', reduceMotion: true, panelRef: { current: null } }
      render(<GuidePanel rect={{ top: 100, left: 120, width: 60, height: 24 }} {...props}>step</GuidePanel>)
      expect(layer()).toBeNull()
      expect(card()!.parentElement).toBe(document.body)
      expect(card()!.className).toBe('pointer-events-auto fixed z-[10003] flex flex-col overflow-y-auto rounded-xl text-[13px] text-text focus:outline-none focus-visible:ring-2 focus-visible:ring-ring gap-2 border border-border bg-card px-3 py-2.5 shadow-lg  ')
    } finally {
      main.remove()
    }
  })
})

describe('a card cut short says there is more', () => {
  const MASK = MORE_BELOW_MASK.split(' ')[0]

  /** Fakes *el*'s scroll box and tells it the box scrolled. */
  function scrollBox(el: HTMLElement, { scrollHeight, clientHeight, scrollTop = 0 }: { scrollHeight: number; clientHeight: number; scrollTop?: number }) {
    Object.defineProperty(el, 'scrollHeight', { configurable: true, value: scrollHeight })
    Object.defineProperty(el, 'clientHeight', { configurable: true, value: clientHeight })
    Object.defineProperty(el, 'scrollTop', { configurable: true, writable: true, value: scrollTop })
    fireEvent.scroll(el)
  }

  it.each([
    ['our card\'s text', undefined, 'guide-step-body'],
    ['the app\'s part', { showStep: Bubble }, 'guide-app-scroll'],
  ] as const)('fades %s while text is hidden below, and is a Tab stop while it hides any', async (_name, ui, id) => {
    render(<Host ui={ui} />)
    await start()
    const box = screen.getByTestId(id)
    scrollBox(box, { scrollHeight: 300, clientHeight: 100 })
    expect(box.classList.contains(MASK)).toBe(true)
    expect(box.tabIndex).toBe(0)
    scrollBox(box, { scrollHeight: 300, clientHeight: 100, scrollTop: 200 })
    expect(box.classList.contains(MASK)).toBe(false)
    expect(box.getAttribute('tabindex')).toBe('0')
    scrollBox(box, { scrollHeight: 100, clientHeight: 100 })
    expect(box.classList.contains(MASK)).toBe(false)
    expect(box.hasAttribute('tabindex')).toBe(false)
    // Close and Next are outside what fades.
    expect(box.contains(screen.getByTestId('guide-app-close'))).toBe(false)
    if (!ui) expect(box.contains(screen.getByTestId('guide-next'))).toBe(false)
  })
})
