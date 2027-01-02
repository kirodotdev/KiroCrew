/**
 * What a person does while the page still shows the chat being left.
 *
 * The rule: input ends the hold first, so it meets the chat that was clicked. What is typed or
 * pasted goes to that chat's message box. Nothing is sent, stopped, approved or answered by a
 * key or a press that was aimed at the old picture.
 */
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { setPanelToggleBinding } from '../../lib/panelToggleShortcuts'
import { watchHeldInput } from './viewHoldInput'

let stop = () => {}
const end = vi.fn(() => { stop() })
const handler = vi.fn()

beforeEach(() => {
  end.mockClear()
  handler.mockReset()
  const page = new DOMParser().parseFromString(`
    <nav><button id="nav">nav</button></nav>
    <div id="list">
      <input id="search">
      <div data-session-row="a" tabindex="0" id="row-a"><span id="title-a">A</span></div>
      <div data-session-row="b" tabindex="0" id="row-b" aria-current="true"><span id="title-b">B</span></div>
      <div data-session-row="c" tabindex="0" id="row-c"><span id="title-c">C</span><button id="close-c">x</button></div>
    </div>
    <div data-chat-scope=""><button id="send">Send</button><a id="link" href="#there">link</a><textarea id="box"></textarea></div>
    <div id="activity-bar-slot"><button id="panel">Commit</button></div>
    <div data-chat-side-panel=""><button id="phone-panel">Commit</button></div>`, 'text/html')
  document.body.replaceChildren(...page.body.childNodes)
  for (const type of ['keydown', 'pointerdown', 'mousedown', 'mouseup', 'pointerup', 'click', 'paste', 'drop']) {
    document.addEventListener(type, handler)
  }
  stop = watchHeldInput(end)
})

afterEach(() => {
  stop()
  for (const type of ['keydown', 'pointerdown', 'mousedown', 'mouseup', 'pointerup', 'click', 'paste', 'drop']) {
    document.removeEventListener(type, handler)
  }
  // A press that never got its click leaves its catch armed until the next one.
  window.dispatchEvent(new Event('pointercancel'))
  document.body.replaceChildren()
})

const el = (id: string) => document.getElementById(id)!
const fire = (id: string, event: Event) => { el(id).dispatchEvent(event); return event }
const key = (id: string, init: KeyboardEventInit) => fire(id, new KeyboardEvent('keydown', { bubbles: true, cancelable: true, ...init }))
const mouse = (id: string, type: string, init: MouseEventInit = {}) =>
  fire(id, new (type.startsWith('pointer') ? PointerEvent : MouseEvent)(type, { bubbles: true, cancelable: true, button: 0, ...init }))
/** A whole press, as a browser sends it. */
const press = (id: string, init?: MouseEventInit) =>
  ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click'].map(type => mouse(id, type, init))
const handled = () => handler.mock.calls.map(([e]) => (e as Event).type)

describe('keys', () => {
  it.each(['h', ' ', '/', 'ArrowDown', 'Tab', 'Backspace'])('%s ends the hold and is left to the message box that has the caret then', k => {
    const e = key('row-b', { key: k })
    expect(end).toHaveBeenCalledTimes(1)
    expect(handled()).toEqual([])
    expect(e.defaultPrevented).toBe(false)
  })

  it.each([
    { key: 'Enter' }, { key: 'Enter', metaKey: true }, { key: 'Enter', ctrlKey: true }, { key: 'Escape' },
  ])('%o does nothing else: no send, no steer, no stop, no answer', init => {
    const e = key('box', init)
    expect(end).toHaveBeenCalledTimes(1)
    expect(handled()).toEqual([])
    expect(e.defaultPrevented).toBe(true)
  })

  it.each([{ key: 'k', metaKey: true }, { key: 'v', ctrlKey: true }, { key: 'ArrowDown', altKey: true }])(
    'the shortcut %o works on the chat that was clicked', init => {
      const e = key('row-b', init)
      expect(end).toHaveBeenCalledTimes(1)
      expect(handled()).toEqual(['keydown'])
      expect(e.defaultPrevented).toBe(false)
    })

  it.each(['Shift', 'Control', 'Alt', 'Meta', 'F5'])('%s alone, which push-to-talk can be bound to, starts it for the chat that was clicked', k => {
    const e = key('row-b', { key: k })
    expect(end).toHaveBeenCalledTimes(1)
    expect(handled()).toEqual(['keydown'])
    expect(e.defaultPrevented).toBe(false)
  })

  it('the person\'s own stop shortcut stops nothing', () => {
    setPanelToggleBinding('stop-turn', { key: 'x', alt: true })
    onTestFinished(() => { setPanelToggleBinding('stop-turn', null) })
    const e = key('box', { key: 'x', code: 'KeyX', altKey: true })
    expect(end).toHaveBeenCalledTimes(1)
    expect(handled()).toEqual([])
    expect(e.defaultPrevented).toBe(true)
  })
})

describe('presses', () => {
  it('on another session is the second pick, which the page waits for', () => {
    press('title-c')
    expect(end).not.toHaveBeenCalled()
    expect(handled()).toEqual(['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click'])
  })

  it.each([
    ['the session being opened', 'title-b', {}],
    ['a control of a session row', 'close-c', {}],
    ['a session, to open it elsewhere', 'title-c', { metaKey: true }],
    ['a session, for its menu', 'title-c', { button: 2 }],
    ['the search field of the list', 'search', {}],
    ['the rest of the app', 'nav', {}],
  ])('on %s ends the hold and works as it does without one', (_what, id, init) => {
    press(id, init)
    expect(end).toHaveBeenCalledTimes(1)
    expect(handled()).toEqual(['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click'])
  })

  it.each(['send', 'link', 'panel', 'phone-panel'])('on the old chat (%s) ends the hold and presses nothing', id => {
    const events = press(id)
    expect(end).toHaveBeenCalledTimes(1)
    expect(handled()).toEqual([])
    expect(events.at(-1)!.defaultPrevented).toBe(true)
    // The browser still moves the caret and the focus there.
    expect(events.slice(0, 2).map(e => e.defaultPrevented)).toEqual([false, false])
  })

  it('catches one press only: the next one works', () => {
    press('send')
    press('send')
    expect(handled()).toEqual(['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click'])
  })

  it('lets go of a press that never becomes a click', () => {
    mouse('send', 'pointerdown')
    press('send')
    expect(handled()).toEqual(['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click'])
  })

  it('a click with no press before it (a screen reader) follows the same rule', () => {
    mouse('title-c', 'click')
    expect(end).not.toHaveBeenCalled()
    const e = mouse('send', 'click')
    expect(end).toHaveBeenCalledTimes(1)
    expect(handled()).toEqual(['click'])
    expect(e.defaultPrevented).toBe(true)
  })
})

describe('text and files', () => {
  it.each(['paste', 'drop', 'dragenter', 'dragover', 'beforeinput', 'compositionstart'])('%s goes to the chat that was clicked', type => {
    const e = fire('box', new Event(type, { bubbles: true, cancelable: true }))
    expect(end).toHaveBeenCalledTimes(1)
    expect(e.defaultPrevented).toBe(false)
    expect(handled()).toEqual(['paste', 'drop'].includes(type) ? [type] : [])
  })
})

it('watches nothing once stopped', () => {
  stop()
  key('box', { key: 'Enter' })
  press('send')
  expect(end).not.toHaveBeenCalled()
  expect(handled()).toEqual(['keydown', 'pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click'])
})
