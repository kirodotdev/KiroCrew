/**
 * A press on the still copy of the last face, which the surface keeps over a
 * new one while the window makes room. The table holds every control that can
 * stand on that copy (`Act`, so a new one does not compile without its row),
 * drawn by its own component on both faces. Each acts once on a whole click,
 * through the live control of its name, and never on a drag away, a cancelled
 * press or a control the new face does not have. A card's answers have no name
 * and take no press through a copy. The icon is beside the surface, so no copy covers it.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act as run, fireEvent, render, screen } from '@testing-library/react'
import type { ReactNode } from 'react'
import { Btn } from '../../components/ui'
import { actAs, actOf, type Act } from './desktopAgentActs'
import { FieldRow } from './DesktopAgentFieldRow'
import { RunHead, RunLabel } from './DesktopAgentRun'
import { StopButton, VoiceStop } from './DesktopAgentSlot'
import DesktopAgentSurface from './DesktopAgentSurface'
import type { DesktopAgentPanel } from './useDesktopAgentPanel'
import type { IslandView } from './useIslandView'
import type { IslandFit } from './useIslandWindow'

const fn = vi.hoisted(() => ({
  stop: vi.fn(), stopListening: vi.fn(), stopReply: vi.fn(), pause: vi.fn(), resume: vi.fn(), startNew: vi.fn(), submit: vi.fn(),
  toggleMode: vi.fn(), startInput: vi.fn(), openVoiceSettings: vi.fn(), open: vi.fn(), write: vi.fn(), closePanel: vi.fn(),
}))

type Over = Record<string, unknown>
const panelOf = ({ handsFree, ...over }: Over = {}): DesktopAgentPanel => ({
  ...fn, open: undefined, write: undefined, live: false, stoppable: false, run: 'idle', stopping: false, sending: false, speaking: false, listening: false, text: '', mode: 'typing',
  voiceError: null, voiceNeedsSettings: false, feed: { steps: [{}], reply: '' }, fieldRef: () => {}, enter: () => {}, edited: () => {},
  voice: { noteUserInput: () => {} },
  handsFree: { open: false, level: 0, pulse: 0, ...(handsFree as Over | undefined) }, ...over,
}) as unknown as DesktopAgentPanel

const RUNNING = { live: true, stoppable: true, run: 'running' }
const PAUSED = { live: true, stoppable: true, run: 'paused' }
const label = <RunLabel words="Working in Notes" onOpen={fn.open} />
const head = (over: Over) => <RunHead panel={panelOf(over)} answer={false} glyph="none" words="Working" said stopping={false} />
const field = (over: Over, failed = false) => <FieldRow panel={panelOf(over)} failed={failed} />

interface Row { face: IslandView; copy: ReactNode; live: ReactNode; does: ReturnType<typeof vi.fn>; stale?: ReactNode; of?: string | number }
const ROWS: Record<Exclude<Act, 'ask' | 'write' | 'leave-out'>, Row> = {
  stop: { face: 'island', copy: head(RUNNING), live: <StopButton panel={panelOf(RUNNING)} busy={false} />, does: fn.stop },
  'stop-listening': { face: 'island', copy: <VoiceStop panel={panelOf({ listening: true })} />, live: <VoiceStop panel={panelOf({ listening: true })} />, does: fn.stopListening, stale: <VoiceStop panel={panelOf({ speaking: true })} /> },
  'stop-reading': { face: 'island', copy: <VoiceStop panel={panelOf({ speaking: true })} />, live: <VoiceStop panel={panelOf({ speaking: true })} />, does: fn.stopReply, stale: <VoiceStop panel={panelOf({ listening: true })} /> },
  pause: { face: 'island', copy: head(RUNNING), live: head(RUNNING), does: fn.pause, stale: head(PAUSED) },
  resume: { face: 'island', copy: head(PAUSED), live: head(PAUSED), does: fn.resume, stale: head(RUNNING) },
  new: { face: 'pill', copy: field({}), live: field({}), does: fn.startNew },
  send: { face: 'pill', copy: field({ text: 'open Notes' }), live: field({ text: 'open Notes' }), does: fn.submit, stale: field({ text: 'open Mail' }), of: 'open Notes' },
  'use-voice': { face: 'pill', copy: field({}), live: field({}), does: fn.toggleMode, stale: field({ mode: 'voice' }) },
  type: { face: 'pill', copy: field({ mode: 'voice' }), live: field({ mode: 'voice' }), does: fn.toggleMode, stale: field({}) },
  retry: { face: 'pill', copy: field({ mode: 'voice', voiceError: 'No.' }, true), live: field({ mode: 'voice', voiceError: 'No.' }, true), does: fn.startInput },
  'voice-settings': { face: 'pill', copy: field({ mode: 'voice', voiceError: 'No.', voiceNeedsSettings: true }, true), live: field({ mode: 'voice', voiceError: 'No.', voiceNeedsSettings: true }, true), does: fn.openVoiceSettings },
  hide: { face: 'pill', copy: field({}), live: field({}), does: fn.closePanel, stale: head(RUNNING) },
}
const named = (act: string) => (el: HTMLElement) => actOf(el) === act

/** Which control the pointer goes down on; every other stands clear of it. */
let target: (el: HTMLElement) => boolean
beforeEach(() => {
  target = () => false
  for (const spy of Object.values(fn)) spy.mockReset()
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
    if (target(this)) return new DOMRect(0, 0, 20, 20)
    return this instanceof HTMLButtonElement || actOf(this) ? new DOMRect(300, 0, 20, 20) : new DOMRect(0, 0, 480, 200)
  })
})
afterEach(() => { vi.restoreAllMocks() })

const box = { width: 160, height: 80 }
const fit = (held: boolean): IslandFit => ({ box, held, clamp: null, contentRef: () => {}, settled: () => {}, check: () => ({ held, clamp: null, box }) })
/** *copy* on *face*, then *live* on a face that waits for the window under it. */
function covered(face: IslandView, copy: ReactNode, live: ReactNode) {
  const at = (now: IslandView, held: boolean, content: ReactNode) => (
    <DesktopAgentSurface face={now} fit={fit(held)} still={false} onOpen={fn.open} onWrite={fn.write}>{content}</DesktopAgentSurface>
  )
  const shown = render(at(face, false, copy))
  shown.rerender(at(face === 'island' ? 'pill' : 'island', true, live))
  const layer = screen.getByTestId('desktop-agent-leaving')
  expect(layer.style.pointerEvents).toBe('auto')
  return layer
}
const down = (el: Element) => fireEvent.pointerDown(el, { pointerId: 1, button: 0, clientX: 5, clientY: 5 })
const up = (el: Element, x = 6) => fireEvent.pointerUp(el, { pointerId: 1, button: 0, clientX: x, clientY: 5 })
const nothingRan = () => expect(Object.values(fn).filter(spy => spy.mock.calls.length > 0)).toEqual([])

describe('the click that activates the window', () => {
  let firstClick: (at: { down: boolean; x: number; y: number }) => void
  beforeEach(() => {
    window.desktopAgentAPI = { onFirstClick: (cb: typeof firstClick) => { firstClick = cb; return () => {} } } as unknown as DesktopAgentAPI
  })
  afterEach(() => { delete window.desktopAgentAPI; delete (document as { elementFromPoint?: unknown }).elementFromPoint })
  beforeEach(() => { document.elementFromPoint = () => null })
  const click = (down: boolean, x: number) => run(() => firstClick({ down, x, y: 10 }))

  it('opens the run by the copy of its one line, unless it came up outside it', () => {
    target = named('open')
    covered('mark', label, head(RUNNING))
    click(true, 10)
    click(false, 600)
    expect(fn.open).not.toHaveBeenCalled()
    click(true, 10)
    click(false, 10)
    expect(fn.open).toHaveBeenCalledTimes(1)
  })

  it('is the icon\'s where the icon is, though a copy covers the pill beside it', () => {
    target = named('stop')
    covered('island', head(RUNNING), head(RUNNING))
    const icon = document.body.appendChild(document.createElement('div'))
    icon.setAttribute('data-desktop-agent-icon', '')
    icon.appendChild(document.createElement('button'))
    for (const [name, value] of Object.entries(actAs('open'))) icon.firstElementChild!.setAttribute(name, value)
    document.elementFromPoint = () => icon.firstElementChild
    click(true, 10)
    click(false, 10)
    expect(fn.open).toHaveBeenCalledTimes(1)
    icon.remove()
  })

  it('gives the field the keys, by its copy too', () => {
    target = named('write')
    const layer = covered('pill', field({}), field({}))
    click(true, 10)
    click(false, 10)
    expect(fn.write).toHaveBeenCalledTimes(1)
    down(layer)
    up(layer)
    expect(fn.write).toHaveBeenCalledTimes(2)
  })

  it('opens the run also when what it opens changed between down and up', () => {
    const at = (open: () => void) => <DesktopAgentSurface face="mark" fit={fit(false)} still={false} onOpen={open}>{label}</DesktopAgentSurface>
    const before = vi.fn()
    const shown = render(at(before))
    document.elementFromPoint = () => shown.container.querySelector('[data-testid="desktop-agent-run-label"] span')
    click(true, 60)
    shown.rerender(at(fn.open))
    click(false, 60)
    expect(before).not.toHaveBeenCalled()
    expect(fn.open).toHaveBeenCalledTimes(1)
  })
})

describe('a press on the copy of the last face', () => {
  it.each(Object.entries(ROWS) as [Act, Row][])('%s: once on a whole click; never on the way down, dragged away, cancelled, or with no such control left', (act, { face, copy, live, does, stale, of }) => {
    target = named(of === undefined ? act : `${act}:${of}`)
    let layer = covered(face, copy, live)
    down(layer)
    nothingRan()
    up(layer)
    expect(does).toHaveBeenCalledTimes(1)
    expect(Object.values(fn).reduce((n, spy) => n + spy.mock.calls.length, 0)).toBe(1)
    does.mockReset()
    down(layer)
    up(layer, 200)
    down(layer)
    fireEvent.pointerCancel(layer, { pointerId: 1 })
    up(layer)
    nothingRan()
    for (const gone of [<div key="none" />, stale]) {
      if (!gone) continue
      document.body.replaceChildren()
      layer = covered(face, copy, gone)
      down(layer)
      up(layer)
      nothingRan()
    }
  })

  it('the copy that went as the press was held still ends it on the control it began on', () => {
    target = named('stop')
    const at = (now: IslandView, held: boolean, content: ReactNode) => <DesktopAgentSurface face={now} fit={fit(held)} still>{content}</DesktopAgentSurface>
    const shown = render(at('pill', false, ROWS.stop.copy))
    shown.rerender(at('island', true, ROWS.stop.live))
    down(screen.getByTestId('desktop-agent-leaving'))
    shown.rerender(at('island', false, ROWS.stop.live))
    up(screen.getByTestId('desktop-agent-stop'))
    expect(fn.stop).toHaveBeenCalledTimes(1)
  })

  it('the one line opens the run by its own press, with no control of that name on the face that comes', () => {
    target = named('open')
    const layer = covered('mark', label, head(RUNNING))
    down(layer)
    nothingRan()
    up(layer)
    expect(fn.open).toHaveBeenCalledTimes(1)
  })

  // A key's click carries a `detail` of 0, as a screen reader's does.
  const live = (match: (el: HTMLElement) => boolean) => [...screen.getByTestId('desktop-agent-faces').querySelectorAll<HTMLElement>('button')].find(el => !el.closest('[inert]') && match(el))!
  it.each(Object.entries(ROWS) as [Act, Row][])('%s: a key on the face that waits does it while the copy shows it, and nothing while the copy shows another', (act, { face, copy, live: now, does, of }) => {
    const name = named(of === undefined ? act : `${act}:${of}`)
    covered(face, copy, now)
    fireEvent.click(live(name), { detail: 0 })
    expect(does).toHaveBeenCalledTimes(1)
    does.mockReset()
    document.body.replaceChildren()
    covered(face, <p>Reading</p>, now)
    fireEvent.click(live(name), { detail: 0 })
    nothingRan()
  })

  it.each(['Allow', 'Deny', 'Allow once', 'Submit', 'Next', 'Dismiss', 'Groceries', 'Restart Kiro Crew'])('%s, a card\'s own: no key reaches it while its face waits, and one does once it shows', label => {
    const answers = vi.fn()
    const at = (now: IslandView, held: boolean) => (
      <DesktopAgentSurface face={now} fit={fit(held)} still>
        <input aria-label="Ask" data-testid="field" />
        {now === 'island' && <Btn type="button" onClick={answers}>{label}</Btn>}
      </DesktopAgentSurface>
    )
    const shown = render(at('pill', false))
    shown.rerender(at('island', true))
    const field = screen.getByTestId('field')
    run(() => { field.focus() })
    expect(fireEvent.keyDown(field, { key: 'Tab' })).toBe(false)
    expect(fireEvent.keyDown(field, { key: 'a' })).toBe(true)
    expect(field).toHaveFocus()
    fireEvent.click(screen.getByRole('button', { name: label }), { detail: 0 })
    expect(answers).not.toHaveBeenCalled()
    shown.rerender(at('island', false))
    expect(fireEvent.keyDown(field, { key: 'Tab' })).toBe(true)
    fireEvent.click(screen.getByRole('button', { name: label }), { detail: 0 })
    expect(answers).toHaveBeenCalledTimes(1)
  })

  it('every control of those faces has its name', () => {
    target = () => false
    for (const { copy } of Object.values(ROWS)) {
      const shown = render(copy)
      expect(screen.getAllByRole('button').filter(el => !actOf(el))).toEqual([])
      shown.unmount()
    }
  })

  it.each(['Allow', 'Deny', 'Allow once', 'Submit', 'Next', 'Dismiss', 'Groceries', 'Restart Kiro Crew'])('%s, a card\'s own, has no name: a click on its copy answers nothing', label => {
    const answers = vi.fn()
    const card = <><Btn type="button" onClick={answers}>{label}</Btn><Btn type="button" {...actAs('stop')} onClick={fn.stop}>Stop</Btn></>
    target = el => el instanceof HTMLButtonElement && el.textContent === label
    const layer = covered('pill', card, card)
    down(layer)
    up(layer)
    expect(answers).not.toHaveBeenCalled()
    nothingRan()
  })
})
