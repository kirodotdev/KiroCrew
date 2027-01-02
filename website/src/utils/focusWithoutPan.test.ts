import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { focusInPlace, focusWithoutPan, takeover, watchFieldTaps } from './focusWithoutPan'

describe('focusing a tapped field without moving the page', () => {
  let field: HTMLTextAreaElement
  let onTap: ReturnType<typeof vi.fn<(field: HTMLTextAreaElement, x: number, y: number) => boolean>>
  let stop = () => {}
  const watch = (ios = true) => {
    vi.stubGlobal('CSS', { supports: () => ios })
    stop = watchFieldTaps(document.body, '[data-mine]', onTap)
  }
  beforeEach(() => {
    vi.useFakeTimers()
    onTap = vi.fn(() => true)
    field = document.createElement('textarea')
    field.dataset.mine = ''
    document.body.append(field)
  })
  afterEach(() => {
    stop()
    document.body.replaceChildren()
    vi.unstubAllGlobals()
    vi.useRealTimers()
  })
  function press(target: HTMLElement, { dx = 0, held = 50, fingers = 1 } = {}) {
    const at = (x: number) => ({ clientX: x, clientY: 20 })
    const send = (type: string, timeStamp: number, lists: object) => {
      const event = Object.assign(new Event(type, { bubbles: true, cancelable: true }), lists)
      Object.defineProperty(event, 'timeStamp', { value: timeStamp })
      target.dispatchEvent(event)
      return event
    }
    send('touchstart', 1000, { touches: Array.from({ length: fingers }, () => at(10)) })
    return send('touchend', 1000 + held, { touches: [], changedTouches: [at(10 + dx)] })
  }

  it('takes over a plain tap', () => {
    watch()
    expect(press(field).defaultPrevented).toBe(true)
    expect(onTap).toHaveBeenCalledExactlyOnceWith(field, 10, 20)
  })

  it.each([
    ['a scroll', { dx: 30 }],
    ['a long press', { held: 600 }],
    ['two fingers', { fingers: 2 }],
  ])('leaves %s to the phone', (_name, how) => {
    watch()
    expect(press(field, how).defaultPrevented).toBe(false)
    expect(onTap).not.toHaveBeenCalled()
  })

  it('leaves a field that has focus, is read-only, is not a text box or is another one to the phone', () => {
    watch()
    field.focus()
    press(field)
    field.blur()
    field.readOnly = true
    press(field)
    const button = document.createElement('button')
    const other = document.createElement('textarea')
    document.body.append(button, other)
    press(button)
    press(other)
    expect(onTap).not.toHaveBeenCalled()
  })

  it('is focused from code as any other field once the phone did not play along', () => {
    vi.stubGlobal('CSS', { supports: () => true })
    const focus = vi.spyOn(field, 'focus').mockImplementationOnce(() => {})
    focusInPlace(field)
    expect(focus).toHaveBeenCalledTimes(2)
    expect(document.activeElement).toBe(field)
    expect(field.style.transform).toBe('')
    expect(takeover.trusted).toBe(false)
  })

  it('does nothing in browsers that do not pan', () => {
    watch(false)
    expect(press(field).defaultPrevented).toBe(false)
    expect(onTap).not.toHaveBeenCalled()
  })

  it.each([[true, '-2000px'], [false, '']])('focused from code, is out of sight only where the page would pan (%s)', (ios, away) => {
    vi.stubGlobal('CSS', { supports: () => ios })
    let seen = 'none'
    field.addEventListener('focus', () => { seen = field.style.transform })
    focusInPlace(field)
    expect(document.activeElement).toBe(field)
    expect(seen).toBe(away && `translateY(${away})`)
    vi.advanceTimersToNextFrame()
    expect(field.style.transform).toBe('')
  })

  it('is out of sight only while it takes focus, and still gets its mouse events', () => {
    let seen = ''
    const sent: string[] = []
    field.addEventListener('focus', () => { seen = field.style.transform })
    // As a menu that closes on a press outside it listens.
    for (const type of ['mousedown', 'mouseup', 'click']) document.addEventListener(type, () => sent.push(type), { once: true })
    focusWithoutPan(field, 10, 20)
    expect(document.activeElement).toBe(field)
    expect(seen).toContain('-2000px')
    expect(sent).toEqual(['mousedown', 'mouseup', 'click'])
    vi.advanceTimersToNextFrame()
    expect(field.style.transform).toBe('')
  })

  describe('when the phone does not play along', () => {
    /** A view that a keyboard makes shorter, and a finger on the field as the phone would treat it. */
    const view = Object.assign(new EventTarget(), { height: 800, scale: 1 })
    const shrink = (height: number) => { view.height = height; view.dispatchEvent(new Event('resize')) }
    const keyboard = (up: boolean) => shrink(up ? 460 : 800)
    const tap = (target: HTMLElement = field) => {
      const taken = press(target).defaultPrevented
      if (!taken) target.focus()
      return taken
    }
    /** Past the time a keyboard has to show. */
    const late = () => vi.advanceTimersByTime(800)
    const state = (trusted: boolean, waitingOn: HTMLElement | undefined, focused: HTMLElement | null = field) => {
      expect(takeover.trusted).toBe(trusted)
      expect(takeover.waiting?.field).toBe(waitingOn)
      expect(document.activeElement).toBe(focused ?? document.body)
    }
    beforeEach(() => {
      view.height = 800
      vi.stubGlobal('visualViewport', view)
      vi.stubGlobal('CSS', { supports: () => true })
      stop = watchFieldTaps(document.body, '[data-mine]', focusWithoutPan)
    })

    it('hands the same tap on when the field does not take focus, and takes no more', () => {
      const clicked = vi.fn()
      field.addEventListener('click', clicked)
      const focus = vi.spyOn(field, 'focus').mockImplementation(() => {})
      const first = press(field)
      expect(first.defaultPrevented).toBe(false)
      expect(field.style.transform).toBe('')
      expect(clicked).not.toHaveBeenCalled()
      // The phone's own focus works.
      focus.mockRestore()
      field.focus()
      expect(document.activeElement).toBe(field)
      field.blur()
      expect(tap()).toBe(false)
      expect(document.activeElement).toBe(field)
    })

    it('loses one tap at most when no keyboard follows', () => {
      expect(tap()).toBe(true)
      late()
      const left = vi.fn()
      field.addEventListener('blur', left)
      // The next tap starts from no focus, so the phone brings the keyboard up itself.
      expect(tap()).toBe(false)
      expect(left).toHaveBeenCalledTimes(1)
      state(false, undefined)
      field.blur()
      expect(tap()).toBe(false)
    })

    it.each([
      ['a double tap', 2, ''],
      ['a triple tap', 3, ''],
      ['a double tap on a word', 2, 'two words'],
    ])('leaves the rest of %s to the phone while the keyboard is due, and takes the next tap after it', (_name, taps, text) => {
      field.value = text
      expect(tap()).toBe(true)
      for (let i = 1; i < taps; i++) {
        vi.advanceTimersByTime(100)
        expect(tap()).toBe(false)
        state(true, field)
      }
      keyboard(true)
      state(true, undefined)
      field.blur()
      keyboard(false)
      expect(tap()).toBe(true)
    })

    it('leaves a second tap to the phone while the view is getting shorter', () => {
      expect(tap()).toBe(true)
      vi.advanceTimersByTime(100)
      shrink(760)
      expect(tap()).toBe(false)
      state(true, field)
      keyboard(true)
      state(true, undefined)
    })

    it('passes no verdict when focus leaves at once, and takes a tap much later', () => {
      expect(tap()).toBe(true)
      vi.advanceTimersByTime(50)
      press(document.body)
      field.blur()
      state(true, undefined, null)
      vi.advanceTimersByTime(5000)
      expect(tap()).toBe(true)
      state(true, field)
    })

    it('keeps the verdict for a plain tap after a late long press or scroll', () => {
      expect(tap()).toBe(true)
      late()
      expect(press(field, { held: 600 }).defaultPrevented).toBe(false)
      expect(press(field, { dx: 30 }).defaultPrevented).toBe(false)
      state(true, field)
      expect(tap()).toBe(false)
      state(false, undefined)
    })

    it('waits for the next field when the first one has no keyboard yet', () => {
      const other = document.createElement('textarea')
      other.dataset.mine = ''
      document.body.append(other)
      expect(tap()).toBe(true)
      vi.advanceTimersByTime(100)
      expect(tap(other)).toBe(true)
      state(true, other, other)
      late()
      expect(tap(other)).toBe(false)
      state(false, undefined, other)
    })

    it('still hands over after quick early taps when no keyboard comes at all', () => {
      expect(tap()).toBe(true)
      vi.advanceTimersByTime(100)
      expect(tap()).toBe(false)
      vi.advanceTimersByTime(100)
      expect(tap()).toBe(false)
      state(true, field)
      late()
      const left = vi.fn()
      field.addEventListener('blur', left)
      expect(tap()).toBe(false)
      expect(left).toHaveBeenCalledTimes(1)
      state(false, undefined)
    })

    it('takes no more after a tap elsewhere, when no keyboard followed', () => {
      tap()
      late()
      field.blur()
      press(document.body)
      expect(tap()).toBe(false)
    })

    it('goes on taking taps while the keyboard comes', () => {
      expect(tap()).toBe(true)
      vi.advanceTimersByTime(120)
      keyboard(true)
      vi.advanceTimersByTime(2000)
      field.blur()
      keyboard(false)
      expect(tap()).toBe(true)
    })

    it('does not wait for a keyboard that another field already has up', () => {
      const other = document.createElement('input')
      document.body.append(other)
      other.focus()
      expect(tap()).toBe(true)
      vi.advanceTimersByTime(2000)
      field.blur()
      expect(tap()).toBe(true)
    })
  })
})
