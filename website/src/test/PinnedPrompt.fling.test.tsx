import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, cleanup } from '@testing-library/react'
import PinnedPrompt from '../pages/chat/PinnedPrompt'

// A touch the card takes over (preventDefault) loses the browser's own fling, so the
// card adds one after the finger lifts. jsdom neither scrolls nor flings, so these
// drive the frames by hand and assert what reaches the host: more deltas in the
// flick's direction after the lift, none for a finger that stopped first, and none
// once new input or an edge ends the fling.
let frames: FrameRequestCallback[] = []
let now = 0
beforeEach(() => {
  frames = []
  now = 1000
  vi.spyOn(window, 'requestAnimationFrame').mockImplementation((cb: FrameRequestCallback) => { frames.push(cb); return frames.length })
  vi.spyOn(window, 'cancelAnimationFrame').mockImplementation(() => { frames = [] })
  vi.spyOn(performance, 'now').mockImplementation(() => now)
})
afterEach(() => { cleanup(); vi.restoreAllMocks() })

function runFrames(n: number) {
  for (let i = 0; i < n; i++) {
    const due = frames
    frames = []
    now += 16
    for (const cb of due) cb(now)
  }
}

function renderCard(scrollTranscriptBy = vi.fn((_dy: number): boolean => true), onReaderInput?: () => void) {
  render(
    <PinnedPrompt
      text="a prompt"
      fullText="a prompt"
      images={[]}
      bodyBeyondPreview={false}
      pushUp={0}
      bannerH={40}
      expanded={false}
      onToggleExpanded={() => {}}
      onJump={() => {}}
      onCollapsedHeight={() => {}}
      scrollTranscriptBy={scrollTranscriptBy}
      onReaderInput={onReaderInput}
    />,
  )
  const box = screen.getByTestId('pinned-prompt').firstElementChild
  if (!box) throw new Error('pinned card rendered no box')
  return { box, scrollTranscriptBy }
}

function touch(box: Element, type: string, clientY: number | null, t: number) {
  const e = new Event(type, { cancelable: true })
  Object.defineProperty(e, 'touches', { value: clientY == null ? [] : [{ clientY }], configurable: true })
  Object.defineProperty(e, 'timeStamp', { value: t, configurable: true })
  box.dispatchEvent(e)
}

// A downward flick: the finger moves 40 px every 8 ms, so content scrolls up (negative deltas).
function flick(box: Element, liftAt: number) {
  touch(box, 'touchstart', 100, 0)
  for (let i = 1; i <= 6; i++) touch(box, 'touchmove', 100 + i * 40, i * 8)
  touch(box, 'touchend', null, liftAt)
}

describe('PinnedPrompt — a flick on the card keeps going after the lift', () => {
  it('scrolls on in the flick direction, slowing each frame', () => {
    const { box, scrollTranscriptBy } = renderCard()
    flick(box, 50)
    const during = scrollTranscriptBy.mock.calls.length
    runFrames(5)
    const after = scrollTranscriptBy.mock.calls.slice(during).map(c => c[0] as number)
    expect(after.length).toBe(5)
    expect(after.every(dy => dy < 0)).toBe(true)
    expect(Math.abs(after[4])).toBeLessThan(Math.abs(after[0]))
  })

  it('comes to a stop by itself, as a native fling does', () => {
    const { box, scrollTranscriptBy } = renderCard()
    flick(box, 50)
    // 5000 px/s on this curve stops well inside 3 s (180 frames of 16 ms).
    runFrames(180)
    const n = scrollTranscriptBy.mock.calls.length
    expect(frames.length).toBe(0)
    runFrames(5)
    expect(scrollTranscriptBy.mock.calls.length).toBe(n)
  })

  it('adds nothing when the finger stopped before lifting', () => {
    const { box, scrollTranscriptBy } = renderCard()
    flick(box, 400)
    const during = scrollTranscriptBy.mock.calls.length
    runFrames(5)
    expect(scrollTranscriptBy.mock.calls.length).toBe(during)
  })

  it('stops at an edge, when the host reports the transcript did not move', () => {
    const scrollBy = vi.fn((_dy: number): boolean => true)
    const { box } = renderCard(scrollBy)
    flick(box, 50)
    scrollBy.mockImplementation(() => false)
    runFrames(1)
    const n = scrollBy.mock.calls.length
    runFrames(5)
    expect(scrollBy.mock.calls.length).toBe(n)
  })

  it('stops when a new touch lands anywhere', () => {
    const { box, scrollTranscriptBy } = renderCard()
    flick(box, 50)
    runFrames(2)
    window.dispatchEvent(new Event('touchstart'))
    const n = scrollTranscriptBy.mock.calls.length
    runFrames(5)
    expect(scrollTranscriptBy.mock.calls.length).toBe(n)
  })
})

describe('PinnedPrompt — a gesture the card forwards counts as the reader input', () => {
  it('reports each forwarded touch move and wheel', () => {
    const onReaderInput = vi.fn()
    const { box } = renderCard(undefined, onReaderInput)
    touch(box, 'touchstart', 100, 0)
    touch(box, 'touchmove', 140, 8)
    touch(box, 'touchmove', 180, 16)
    expect(onReaderInput).toHaveBeenCalledTimes(2)
    box.dispatchEvent(new WheelEvent('wheel', { deltaY: 40, cancelable: true }))
    expect(onReaderInput).toHaveBeenCalledTimes(3)
  })

  it('does not report the fling frames, which are not input', () => {
    const onReaderInput = vi.fn()
    const { box } = renderCard(undefined, onReaderInput)
    flick(box, 50)
    const n = onReaderInput.mock.calls.length
    runFrames(5)
    expect(onReaderInput.mock.calls.length).toBe(n)
  })
})
