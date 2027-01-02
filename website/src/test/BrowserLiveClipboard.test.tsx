import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { act, cleanup, createEvent, fireEvent, render, screen } from '@testing-library/react'
import '../i18n/all'

import BrowserLiveCardCanvas from '../pages/chat/BrowserLiveCardCanvas'
import { browserLiveStore } from '../hooks/useBrowserLive'
import { LONG_PRESS_MS, MAX_PASTE_CHARS, type BrowserInputEvent } from '../hooks/useBrowserLive.input'
import type { DecodedBrowserFrame } from '../hooks/useBrowserLive.frame'

/**
 * The person's clipboard during a takeover. The page's browser has a clipboard of
 * its own, so a forwarded Ctrl+V pasted nothing and Ctrl+C copied nothing of use:
 * the text itself crosses, by key, by right click and by long press.
 */

const S = 'slot:clip'
const frame: DecodedBrowserFrame = {
  header: { type: 'browser_frame', session_key: S, seq: 1, w: 640, h: 400, mask: [] },
  jpeg: new Uint8Array([1]),
  receivedAt: 1,
}

let input: ReturnType<typeof vi.fn>
let selection: ReturnType<typeof vi.fn>
let restore: ReturnType<typeof browserLiveStore.__setWritesForTests>
let clipboard: { readText?: ReturnType<typeof vi.fn>; writeText: ReturnType<typeof vi.fn> }

beforeEach(() => {
  browserLiveStore.__resetForTests()
  browserLiveStore.applyEvent({ session_key: S, turn_id: 't1', state: 'in_control', url: 'https://x.test/' })
  input = vi.fn(async () => ({ sent: 1, focus: { editable: true, kind: 'text', mode: '' } }))
  selection = vi.fn(async () => ({ text: 'picked', id: 'p1' }))
  restore = browserLiveStore.__setWritesForTests({ input, selection, ack: vi.fn(async () => ({ ok: true })) })
  clipboard = { readText: vi.fn(async () => 'mine'), writeText: vi.fn(async () => undefined) }
  Object.defineProperty(navigator, 'clipboard', { value: clipboard, configurable: true })
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null)
  vi.spyOn(HTMLCanvasElement.prototype, 'getBoundingClientRect').mockReturnValue({ left: 0, top: 0, width: 320, height: 200, right: 320, bottom: 200, x: 0, y: 0, toJSON: () => ({}) })
})
afterEach(() => {
  cleanup()
  browserLiveStore.__setWritesForTests(restore)
  browserLiveStore.__resetForTests()
  // Back to the one on the prototype.
  delete (navigator as { clipboard?: unknown }).clipboard
  vi.useRealTimers()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

const settle = () => act(async () => { for (let i = 0; i < 40; i += 1) await Promise.resolve() })
const sent = () => input.mock.calls.map(c => c[1] as BrowserInputEvent)
const mount = (over: Partial<React.ComponentProps<typeof BrowserLiveCardCanvas>> = {}) => {
  const onHandBack = vi.fn()
  const card = (more: typeof over) => <BrowserLiveCardCanvas sessionKey={S} turnId="t1" visible interactive onHandBack={onHandBack} aria-label="frame" {...over} {...more} />
  const view = render(card({}))
  act(() => browserLiveStore.applyFrame(frame))
  return { onHandBack, rerender: (more: typeof over) => view.rerender(card(more)), canvas: screen.getByTestId('browser-live-canvas'), proxy: screen.getByTestId('browser-live-type-proxy') as HTMLInputElement }
}
const menu = () => screen.queryByTestId('browser-live-edit-menu')
/** The name the last right click gave its field. */
let pressed: string | undefined
/** The field under it takes focus first; the events after that are the test's. */
const rightClick = async (el: HTMLElement, at = { clientX: 100, clientY: 100 }) => {
  fireEvent.contextMenu(el, at)
  await settle()
  pressed = sent().find(e => e.type === 'focus')?.id
  input.mockClear()
}
const touch = (el: HTMLElement, type: string, ended = false) => {
  const e = new Event(type, { bubbles: true, cancelable: true })
  const list = [{ identifier: 0, clientX: 160, clientY: 100 }]
  Object.defineProperty(e, 'touches', { value: ended ? [] : list })
  Object.defineProperty(e, 'changedTouches', { value: list })
  act(() => { el.dispatchEvent(e) })
}

describe('clipboard keys', () => {
  it('the paste key is left to the browser, whose paste event sends the text whole', async () => {
    const { proxy } = mount()
    for (const key of [{ key: 'v', code: 'KeyV', ctrlKey: true }, { key: 'Insert', code: 'Insert', shiftKey: true }]) {
      const down = createEvent.keyDown(proxy, key)
      fireEvent(proxy, down)
      expect(down.defaultPrevented).toBe(false)
    }
    fireEvent.paste(proxy, { clipboardData: { getData: () => 'a\nb' } })
    await settle()
    // One event, its line break inside: an Enter key would submit a form.
    expect(sent()).toEqual([{ type: 'paste', text: 'a\nb' }])
  })

  it('a paste reaches the page only while in control', async () => {
    const { proxy } = mount({ interactive: false })
    fireEvent.paste(proxy, { clipboardData: { getData: () => 'x' } })
    await settle()
    expect(input).not.toHaveBeenCalled()
  })

  it('the cut key reads the selection before the page has the key', async () => {
    const { proxy } = mount()
    const order: string[] = []
    selection.mockImplementation(async () => { order.push('read'); return { text: 'picked', id: 'p1' } })
    input.mockImplementation(async (_k: string, e: BrowserInputEvent) => { order.push(`${e.type} ${e.id}`); return { sent: 1 } })
    fireEvent.keyDown(proxy, { key: 'x', code: 'KeyX', ctrlKey: true })
    await settle()
    expect(clipboard.writeText).toHaveBeenCalledWith('picked')
    // Not the cut key itself: it would fill the clipboard of the browser's own computer.
    expect(order).toEqual(['read', 'cut p1'])
  })

  it('input after a cut waits until the cut has reached the page', async () => {
    let wrote: () => void = () => {}
    clipboard.writeText.mockReturnValue(new Promise<void>(r => { wrote = r }))
    const { canvas, proxy } = mount()
    fireEvent.keyDown(proxy, { key: 'x', code: 'KeyX', ctrlKey: true })
    fireEvent.pointerDown(canvas, { pointerType: 'mouse', button: 0, clientX: 9, clientY: 9 })
    await settle()
    expect(input).not.toHaveBeenCalled()
    wrote()
    await settle()
    expect(sent().map(e => e.type)).toEqual(['cut', 'mouse'])
  })

  it('a copy keeps the key from the page, whose browser would copy it too', async () => {
    const { proxy } = mount()
    fireEvent.keyDown(proxy, { key: 'c', code: 'KeyC', ctrlKey: true })
    await settle()
    expect(clipboard.writeText).toHaveBeenCalledWith('picked')
    expect(input).not.toHaveBeenCalled()
  })

  it('a paste over the limit is said, not cut', async () => {
    const { proxy } = mount()
    fireEvent.paste(proxy, { clipboardData: { getData: () => 'x'.repeat(MAX_PASTE_CHARS + 1) } })
    await settle()
    expect(input).not.toHaveBeenCalled()
    expect(screen.getByTestId('browser-live-edit-limit').textContent).toContain('100,000')
    expect(screen.queryByTestId('browser-live-edit-problem')).toBeNull()
  })

  it('a copy that is refused sends no key either: the other computer would copy', async () => {
    clipboard.writeText.mockRejectedValue(new DOMException('no', 'NotAllowedError'))
    const { proxy } = mount()
    fireEvent.keyDown(proxy, { key: 'c', code: 'KeyC', ctrlKey: true })
    await settle()
    expect(input).not.toHaveBeenCalled()
    expect(screen.getByTestId('browser-live-edit-problem').textContent).toContain('Could not copy')
  })

  it('a paste right after a cut pastes what was cut', async () => {
    const { proxy } = mount()
    fireEvent.keyDown(proxy, { key: 'x', code: 'KeyX', ctrlKey: true })
    fireEvent.paste(proxy, { clipboardData: { getData: () => 'older' } })
    await settle()
    expect(sent()).toEqual([{ type: 'cut', id: 'p1' }, { type: 'paste', text: 'picked' }])
    fireEvent.paste(proxy, { clipboardData: { getData: () => 'newer' } })
    await settle()
    expect(sent().at(-1)).toEqual({ type: 'paste', text: 'newer' })
  })

  it.each(['refused', 'late'])('a paste behind a copy that is %s does not paste what was there before', async (how) => {
    vi.useFakeTimers()
    clipboard.writeText.mockImplementation(() => how === 'late' ? new Promise(() => {}) : Promise.reject(new DOMException('no', 'NotAllowedError')))
    const { proxy } = mount()
    fireEvent.keyDown(proxy, { key: 'c', code: 'KeyC', ctrlKey: true })
    fireEvent.paste(proxy, { clipboardData: { getData: () => 'old secret' } })
    await settle()
    act(() => { vi.runAllTimers() })
    await settle()
    expect(input).not.toHaveBeenCalled()
  })

  it.each(['paste', 'cut', 'select all'])('a keyboard correction after a %s does not reach back across it', async (what) => {
    const { canvas, proxy } = mount()
    fireEvent.input(proxy, { target: { value: `${proxy.value}teh` } })
    if (what === 'paste') fireEvent.paste(proxy, { clipboardData: { getData: () => '1234' } })
    else if (what === 'cut') fireEvent.keyDown(proxy, { key: 'x', code: 'KeyX', ctrlKey: true })
    else { await rightClick(canvas); fireEvent.click(screen.getByTestId('browser-live-edit-select-all')) }
    await settle()
    input.mockClear()
    // The keyboard swaps the word it still sees: here, nothing but what follows.
    expect(proxy.value).not.toContain('teh')
    fireEvent.input(proxy, { target: { value: 'the' } })
    await settle()
    expect(sent().some(e => e.text === 'the')).toBe(true)
    expect(sent().filter(e => e.key === 'Backspace')).toEqual([])
  })

  it('lets the IME finish correcting its word before the paste reaches the page', async () => {
    vi.useFakeTimers()
    const { proxy } = mount()
    const prefix = proxy.value
    fireEvent.compositionStart(proxy)
    fireEvent.input(proxy, { target: { value: `${prefix}a` } })
    fireEvent.paste(proxy, { clipboardData: { getData: () => '1234' } })
    fireEvent.compositionEnd(proxy, { data: 'あ' })
    fireEvent.input(proxy, { target: { value: `${prefix}あ` } })
    act(() => vi.advanceTimersByTime(0))
    await settle()
    expect(sent().at(-1)).toEqual({ type: 'paste', text: '1234' })
    expect(sent().some(e => e.text === 'あ')).toBe(true)
    expect(proxy.value).toBe(prefix)
  })

  it.each(['long press', 'tap', 'mouse press'])('sends a composing word and pending paste before a %s elsewhere', async (gesture) => {
    vi.useFakeTimers()
    const { canvas, proxy } = mount()
    act(() => proxy.focus())
    fireEvent.compositionStart(proxy)
    proxy.value += 'あ'
    fireEvent.paste(proxy, { clipboardData: { getData: () => '1234' } })
    await settle()
    expect(sent()).toEqual([])
    if (gesture === 'mouse press') {
      fireEvent.pointerDown(canvas, { pointerType: 'mouse', button: 0, clientX: 9, clientY: 9 })
    } else {
      touch(canvas, 'touchstart')
      if (gesture === 'long press') act(() => { vi.advanceTimersByTime(LONG_PRESS_MS) })
      else touch(canvas, 'touchend', true)
    }
    await settle()
    expect(sent().slice(0, 3)).toEqual([
      expect.objectContaining({ type: 'key', action: 'press', text: 'あ' }), { type: 'paste', text: '1234' },
      expect.objectContaining(gesture === 'long press' ? { type: 'focus' } : { type: 'mouse', action: 'down' }),
    ])
  })

  it('a selection too long to copy is said, and nothing is copied', async () => {
    selection.mockResolvedValue({ text: '', id: 'too_long' })
    const { canvas, proxy } = mount()
    fireEvent.keyDown(proxy, { key: 'c', code: 'KeyC', ctrlKey: true })
    await settle()
    expect(screen.getByTestId('browser-live-edit-limit').textContent).toContain('Too long to copy: at most 1,000,000')
    expect(input).not.toHaveBeenCalled()
    await rightClick(canvas)
    fireEvent.click(screen.getByTestId('browser-live-edit-copy'))
    await settle()
    expect(screen.getByTestId('browser-live-edit-limit').textContent).toContain('Too long to copy')
    expect(selection.mock.calls.map(c => c[1])).toEqual([false, false])
  })

  it('a paste nothing took is said', async () => {
    input.mockResolvedValue({ sent: 0 })
    const { proxy } = mount()
    fireEvent.paste(proxy, { clipboardData: { getData: () => 'x' } })
    await settle()
    expect(screen.getByTestId('browser-live-edit-problem').textContent).toContain('did not take')
  })

  it('a late yes does not cut what a paste was already refused for', async () => {
    vi.useFakeTimers()
    let wrote: () => void = () => {}
    clipboard.writeText.mockReturnValue(new Promise<void>(r => { wrote = r }))
    const { proxy } = mount()
    fireEvent.keyDown(proxy, { key: 'x', code: 'KeyX', ctrlKey: true })
    fireEvent.paste(proxy, { clipboardData: { getData: () => '' } })
    await settle()
    act(() => { vi.runAllTimers() })
    await settle()
    wrote()
    await settle()
    expect(input).not.toHaveBeenCalled()
  })

  it('a cut that waits for a yes is dropped with its card', async () => {
    vi.useFakeTimers()
    let wrote: () => void = () => {}
    clipboard.writeText.mockReturnValue(new Promise<void>(r => { wrote = r }))
    const { proxy } = mount()
    fireEvent.keyDown(proxy, { key: 'x', code: 'KeyX', ctrlKey: true })
    await settle()
    act(() => { vi.runAllTimers() })
    await settle()
    cleanup()
    wrote()
    await settle()
    expect(input).not.toHaveBeenCalled()
  })

  it('a copy in a secret field sends no key: the other computer would copy it', async () => {
    selection.mockResolvedValue({ text: '', id: 'masked' })
    const { proxy } = mount()
    fireEvent.keyDown(proxy, { key: 'c', code: 'KeyC', ctrlKey: true })
    await settle()
    expect(input).not.toHaveBeenCalled()
  })

  it('a copy that still waits for a yes does not hold the pastes of the next takeover', async () => {
    vi.useFakeTimers()
    clipboard.writeText.mockReturnValue(new Promise<void>(() => {}))
    const { proxy, rerender } = mount()
    fireEvent.keyDown(proxy, { key: 'c', code: 'KeyC', ctrlKey: true })
    await settle()
    act(() => { vi.runAllTimers() })
    await settle()
    rerender({ interactive: false })
    rerender({ interactive: true })
    fireEvent.paste(screen.getByTestId('browser-live-type-proxy'), { clipboardData: { getData: () => 'new' } })
    await settle()
    expect(sent()).toEqual([{ type: 'paste', text: 'new' }])
  })

  it('a cut with nothing selected sends no key', async () => {
    selection.mockResolvedValue({ text: '', id: '' })
    const { proxy } = mount()
    fireEvent.keyDown(proxy, { key: 'x', code: 'KeyX', ctrlKey: true })
    await settle()
    expect(input).not.toHaveBeenCalled()
  })

  it('a paste while the clipboard still waits for a yes pastes nothing older', async () => {
    vi.useFakeTimers()
    let wrote: () => void = () => {}
    clipboard.writeText.mockReturnValue(new Promise<void>(r => { wrote = r }))
    const { proxy } = mount()
    fireEvent.keyDown(proxy, { key: 'c', code: 'KeyC', ctrlKey: true })
    await settle()
    act(() => { vi.runAllTimers() })
    await settle()
    fireEvent.paste(proxy, { clipboardData: { getData: () => 'old secret' } })
    await settle()
    expect(input).not.toHaveBeenCalled()
    expect(screen.getByTestId('browser-live-edit-problem').textContent).toContain('did not take')
    wrote()
    await settle()
    fireEvent.paste(proxy, { clipboardData: { getData: () => 'picked' } })
    await settle()
    expect(sent()).toEqual([{ type: 'paste', text: 'picked' }])
  })

  it('a paste behind a copy of nothing is an ordinary paste', async () => {
    selection.mockResolvedValue({ text: '', id: '' })
    const { proxy } = mount()
    fireEvent.keyDown(proxy, { key: 'c', code: 'KeyC', ctrlKey: true })
    fireEvent.paste(proxy, { clipboardData: { getData: () => 'mine' } })
    await settle()
    expect(sent().at(-1)).toEqual({ type: 'paste', text: 'mine' })
  })

  it('letting go of Cmd keeps the keys that were down before it', async () => {
    const { canvas, proxy } = mount()
    fireEvent.pointerDown(canvas, { pointerType: 'mouse', button: 0, clientX: 5, clientY: 5 })
    for (const key of [{ key: 'Shift', code: 'ShiftLeft' }, { key: 'z', code: 'KeyZ', metaKey: true, shiftKey: true }]) fireEvent.keyDown(proxy, key)
    await settle()
    fireEvent.keyUp(proxy, { key: 'Meta', code: 'MetaLeft' })
    await settle()
    expect(sent().filter(e => e.type === 'key' && e.action === 'up').map(e => e.key)).toEqual(['z'])
    fireEvent.keyUp(proxy, { key: 'Shift', code: 'ShiftLeft' })
    await settle()
    expect(sent().at(-1)).toMatchObject({ key: 'Shift', action: 'up' })
  })

  it('a selection that never comes holds later input for the wait alone, and copies nothing late', async () => {
    vi.useFakeTimers()
    let answer: (r: { text: string; id: string }) => void = () => {}
    selection.mockReturnValue(new Promise(r => { answer = r }))
    const { canvas, proxy } = mount()
    fireEvent.keyDown(proxy, { key: 'x', code: 'KeyX', ctrlKey: true })
    fireEvent.pointerDown(canvas, { pointerType: 'mouse', button: 0, clientX: 9, clientY: 9 })
    await settle()
    expect(input).not.toHaveBeenCalled()
    act(() => { vi.runAllTimers() })
    await settle()
    expect(sent().map(e => e.type)).toEqual(['mouse'])
    answer({ text: 'picked', id: 'p1' })
    await settle()
    expect(clipboard.writeText).not.toHaveBeenCalled()
  })

  it('a cut whose clipboard waits for a yes lets input go on, and follows the yes', async () => {
    vi.useFakeTimers()
    let wrote: () => void = () => {}
    clipboard.writeText.mockReturnValue(new Promise<void>(r => { wrote = r }))
    const { proxy } = mount()
    fireEvent.keyDown(proxy, { key: 'x', code: 'KeyX', ctrlKey: true })
    await settle()
    act(() => { vi.runAllTimers() })
    await settle()
    expect(menu()).toBeNull()
    expect(input).not.toHaveBeenCalled()
    wrote()
    await settle()
    expect(menu()).toBeNull()
    expect(sent()).toEqual([{ type: 'cut', id: 'p1' }])
  })

  it('a copy still queued when its takeover ends reads nothing of the next one', async () => {
    let land: () => void = () => {}
    input.mockImplementationOnce(() => new Promise(r => { land = () => r({ sent: 1 }) }))
    const { proxy, rerender } = mount()
    fireEvent.keyDown(proxy, { key: 'F2', code: 'F2' })
    fireEvent.keyDown(proxy, { key: 'c', code: 'KeyC', ctrlKey: true })
    rerender({ interactive: false })
    rerender({ interactive: true })
    land()
    await settle()
    expect(selection).not.toHaveBeenCalled()
    expect(clipboard.writeText).not.toHaveBeenCalled()
  })

  it.each([
    ['a Russian layout', { key: 'с', code: 'KeyC', ctrlKey: true }, []],
    ['Ctrl+Insert', { key: 'Insert', code: 'Insert', ctrlKey: true }, []],
    ['Shift+Delete', { key: 'Delete', code: 'Delete', shiftKey: true }, [{ type: 'cut', id: 'p1' }]],
  ])('%s copies to this clipboard too', async (_name, key, then) => {
    const { proxy } = mount()
    fireEvent.keyDown(proxy, key)
    await settle()
    expect(clipboard.writeText).toHaveBeenCalledWith('picked')
    expect(sent()).toEqual(then)
  })

  it('the paste key of a Russian layout is left to the browser', () => {
    const { proxy } = mount()
    const down = createEvent.keyDown(proxy, { key: 'м', code: 'KeyV', ctrlKey: true })
    fireEvent(proxy, down)
    expect(down.defaultPrevented).toBe(false)
  })

  it('in a human check no clipboard text leaves this computer', async () => {
    const { proxy } = mount({ clipboard: false })
    const getData = vi.fn(() => 'secret')
    fireEvent.paste(proxy, { clipboardData: { getData } })
    fireEvent.keyDown(proxy, { key: 'c', code: 'KeyC', ctrlKey: true })
    await settle()
    expect(getData).not.toHaveBeenCalled()
    expect(selection).not.toHaveBeenCalled()
    expect(input).not.toHaveBeenCalled()
  })

  it('a cut whose copy is refused takes nothing from the page and offers the menu', async () => {
    clipboard.writeText.mockRejectedValue(new DOMException('no', 'NotAllowedError'))
    const { proxy } = mount()
    fireEvent.keyDown(proxy, { key: 'x', code: 'KeyX', ctrlKey: true })
    await settle()
    expect(input).not.toHaveBeenCalled()
    expect(screen.getByTestId('browser-live-edit-problem').textContent).toContain('Could not copy')
    expect(screen.getByTestId('browser-live-edit-copy')).not.toBeNull()
  })

  it('a copy with nothing selected leaves the clipboard alone', async () => {
    selection.mockResolvedValue({ text: '', id: '' })
    const { proxy } = mount()
    fireEvent.keyDown(proxy, { key: 'c', code: 'KeyC', ctrlKey: true })
    await settle()
    expect(clipboard.writeText).not.toHaveBeenCalled()
    expect(sent().map(e => [e.key, e.primary])).toEqual([['c', undefined], ['c', undefined]])
  })

  it('a chord on the shortcut key says so, and a plain key does not', async () => {
    const { proxy } = mount()
    fireEvent.pointerDown(screen.getByTestId('browser-live-canvas'), { pointerType: 'mouse', button: 0, clientX: 5, clientY: 5 })
    fireEvent.keyDown(proxy, { key: 'a', code: 'KeyA', ctrlKey: true })
    fireEvent.keyDown(proxy, { key: 'b', code: 'KeyB' })
    await settle()
    expect(sent().filter(e => e.type === 'key').map(e => [e.key, e.primary])).toEqual([['a', true], ['b', undefined]])
  })
})

describe('clipboard menu', () => {
  it('a right click opens it; Paste sends the clipboard and closes it', async () => {
    const { canvas } = mount()
    await rightClick(canvas)
    fireEvent.click(screen.getByTestId('browser-live-edit-paste'))
    await settle()
    // For the field the press named, and no other.
    expect(sent()).toEqual([{ type: 'paste', text: 'mine', id: pressed }])
    expect(menu()).toBeNull()
  })

  it('a right click that gave no field the focus offers no Paste', async () => {
    input.mockResolvedValue({ sent: 0, focus: { editable: false, kind: '', mode: '' } })
    const { canvas } = mount()
    await rightClick(canvas)
    expect(menu()).not.toBeNull()
    expect(screen.queryByTestId('browser-live-edit-paste')).toBeNull()
  })

  it('a press elsewhere before the field answered opens no menu', async () => {
    let answer: () => void = () => {}
    input.mockImplementationOnce(() => new Promise(r => { answer = () => r({ sent: 1, focus: { editable: true, kind: 'text', mode: '' } }) }))
    const { canvas } = mount()
    fireEvent.contextMenu(canvas, { clientX: 100, clientY: 100 })
    fireEvent.pointerDown(canvas, { pointerType: 'mouse', button: 0, clientX: 9, clientY: 9 })
    await settle()
    answer()
    await settle()
    expect(menu()).toBeNull()
  })

  it('a long press the phone cancels opens nothing', async () => {
    vi.useFakeTimers()
    let answer: () => void = () => {}
    input.mockImplementation(() => new Promise(r => { answer = () => r({ sent: 1, focus: { editable: true, kind: 'text', mode: '' } }) }))
    const { canvas } = mount()
    touch(canvas, 'touchstart')
    act(() => { vi.advanceTimersByTime(LONG_PRESS_MS) })
    await settle()
    touch(canvas, 'touchcancel', true)
    answer()
    await settle()
    expect(menu()).toBeNull()
  })

  it('a right click beside the picture opens nothing', async () => {
    vi.spyOn(HTMLCanvasElement.prototype, 'getBoundingClientRect').mockReturnValue({ left: 0, top: 0, width: 320, height: 400, right: 320, bottom: 400, x: 0, y: 0, toJSON: () => ({}) })
    const { canvas } = mount()
    await rightClick(canvas, { clientX: 100, clientY: 20 })
    expect(menu()).toBeNull()
    await rightClick(canvas, { clientX: 100, clientY: 200 })
    expect(menu()).not.toBeNull()
  })

  it('Esc closes it and keeps control; the next Esc hands back', async () => {
    const { canvas, proxy, onHandBack } = mount()
    await rightClick(canvas)
    fireEvent.keyDown(proxy, { key: 'Escape' })
    expect(menu()).toBeNull()
    expect(onHandBack).not.toHaveBeenCalled()
    fireEvent.keyDown(proxy, { key: 'Escape' })
    expect(onHandBack).toHaveBeenCalledTimes(1)
  })

  it.each(['missing', 'refused'])('with clipboard reading %s, a box takes the paste by hand', async (why) => {
    if (why === 'missing') delete clipboard.readText
    else clipboard.readText = vi.fn(async () => { throw new DOMException('no', 'NotAllowedError') })
    const { canvas, proxy } = mount()
    await rightClick(canvas)
    fireEvent.click(screen.getByTestId('browser-live-edit-paste'))
    await settle()
    fireEvent.paste(screen.getByTestId('browser-live-edit-paste-box'), { clipboardData: { getData: () => 'by hand' } })
    await settle()
    expect(sent()).toEqual([{ type: 'paste', text: 'by hand', id: pressed }])
    expect(menu()).toBeNull()
    expect(document.activeElement).toBe(proxy)
  })

  it('a menu paste over the limit keeps its field for the next try; a key paste offers none', async () => {
    clipboard.readText = vi.fn(async () => 'x'.repeat(MAX_PASTE_CHARS + 1))
    const { canvas, proxy } = mount()
    await rightClick(canvas)
    fireEvent.click(screen.getByTestId('browser-live-edit-paste'))
    await settle()
    expect(screen.getByTestId('browser-live-edit-limit')).not.toBeNull()
    clipboard.readText = vi.fn(async () => 'short')
    fireEvent.click(screen.getByTestId('browser-live-edit-paste'))
    await settle()
    expect(sent()).toEqual([{ type: 'paste', text: 'short', id: pressed }])
    fireEvent.paste(proxy, { clipboardData: { getData: () => 'x'.repeat(MAX_PASTE_CHARS + 1) } })
    await settle()
    expect(screen.queryByTestId('browser-live-edit-paste')).toBeNull()
  })

  it('scrolling before the field answered opens no menu', async () => {
    let answer: () => void = () => {}
    input.mockImplementationOnce(() => new Promise(r => { answer = () => r({ sent: 1, focus: { editable: true, kind: 'text', mode: '' } }) }))
    const { canvas } = mount()
    fireEvent.contextMenu(canvas, { clientX: 100, clientY: 100 })
    fireEvent.wheel(canvas, { clientX: 100, clientY: 100, deltaY: 40 })
    await settle()
    answer()
    await settle()
    expect(menu()).toBeNull()
  })

  it('a clipboard read that answers after the menu closed pastes nothing', async () => {
    let answer: (t: string) => void = () => {}
    clipboard.readText = vi.fn(() => new Promise<string>(r => { answer = r }))
    const { canvas, proxy } = mount()
    await rightClick(canvas)
    fireEvent.click(screen.getByTestId('browser-live-edit-paste'))
    fireEvent.keyDown(proxy, { key: 'Escape' })
    answer('late')
    await settle()
    expect(input).not.toHaveBeenCalled()
  })

  it('a long press that found no field offers no Paste', async () => {
    vi.useFakeTimers()
    input.mockResolvedValue({ sent: 0, focus: { editable: false, kind: '', mode: '' } })
    const { canvas } = mount()
    touch(canvas, 'touchstart')
    act(() => { vi.advanceTimersByTime(LONG_PRESS_MS) })
    await settle()
    expect(screen.queryByTestId('browser-live-edit-paste')).toBeNull()
    expect(screen.queryByTestId('browser-live-edit-copy')).not.toBeNull()
  })

  it('Copy, then Paste at once from the menu, pastes what was copied', async () => {
    let answer: (r: { text: string; id: string }) => void = () => {}
    selection.mockReturnValue(new Promise(r => { answer = r }))
    clipboard.readText = vi.fn(async () => 'old secret')
    const { canvas } = mount()
    await rightClick(canvas)
    fireEvent.click(screen.getByTestId('browser-live-edit-copy'))
    fireEvent.click(screen.getByTestId('browser-live-edit-paste'))
    await settle()
    answer({ text: 'picked', id: 'p1' })
    await settle()
    expect(sent()).toEqual([{ type: 'paste', text: 'picked', id: pressed }])
  })

  it('Copy says when nothing is selected', async () => {
    selection.mockResolvedValue({ text: '' })
    const { canvas } = mount()
    await rightClick(canvas)
    fireEvent.click(screen.getByTestId('browser-live-edit-copy'))
    await settle()
    expect(screen.getByRole('status').textContent).toBe('Nothing is selected')
  })

  it('a long press focuses the field without a click and opens it; a tap does not', async () => {
    vi.useFakeTimers()
    const { canvas, proxy } = mount()
    touch(canvas, 'touchstart')
    touch(canvas, 'touchend', true)
    await settle()
    expect(menu()).toBeNull()
    input.mockClear()
    touch(canvas, 'touchstart')
    act(() => { vi.advanceTimersByTime(LONG_PRESS_MS) })
    await settle()
    expect(menu()).not.toBeNull()
    touch(canvas, 'touchend', true)
    await settle()
    expect(sent()).toEqual([{ type: 'focus', x: 320, y: 200, w: 640, id: expect.any(String) }])
    expect(menu()).not.toBeNull()
    expect(document.activeElement).toBe(proxy)
  })

  it('is not offered while only a human check takes input', async () => {
    const { canvas } = mount({ clipboard: false })
    await rightClick(canvas)
    expect(menu()).toBeNull()
  })
})
