import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, render, renderHook, screen } from '@testing-library/react'
import CrewmateLiveActivity from './CrewmateLiveActivity'
import { HOLD_PREAMBLE_MS, HOLD_STEP_MS, useHeldActivity } from './useHeldActivity'
import { STREAM_IDLE_MS } from '../../pages/chat/ChatFooter'
import type { PillActivity } from '../../pages/members/pillActivity'

const tool = (title: string): PillActivity => ({ kind: 'tool', text: title, fullText: title })
const THINKING: PillActivity = { kind: 'thinking', text: 'Thinking…' }
const line = () => screen.getByTestId('crewmate-live-activity')
const bubble = () => screen.getByTestId('crewmate-typing-bubble')
const lastStep = () => screen.queryByTestId('crewmate-last-step')
const thinkingRow = () => screen.getByTestId('crewmate-thinking-row')
const elapsed = () => screen.queryByTestId('crewmate-thinking-elapsed')
const advance = (ms: number) => act(() => { vi.advanceTimersByTime(ms) })

describe('CrewmateLiveActivity holds each step so the line stays calm', () => {
  beforeEach(() => { vi.useFakeTimers() })
  afterEach(() => { vi.useRealTimers() })

  it('when its call returns, the step stays where it was, marked done, and the thinking line joins it at once', () => {
    const { rerender } = render(<CrewmateLiveActivity activity={tool('Read README.md')} />)
    expect(lastStep()).toBeNull()
    rerender(<CrewmateLiveActivity activity={THINKING} />)
    advance(0)
    expect(line()).toHaveAttribute('data-activity', 'thinking')
    expect(lastStep()).toHaveTextContent('Read README.md')
    expect(lastStep()?.querySelector('svg')).not.toBeNull()
    expect(thinkingRow()).toHaveTextContent('Thinking…')
  })

  it('no preamble flashes shorter than the hold: each tool title stays the full hold before the next one replaces it', () => {
    const { rerender } = render(<CrewmateLiveActivity activity={tool('Step A')} />)
    rerender(<CrewmateLiveActivity activity={THINKING} />)
    advance(50)
    rerender(<CrewmateLiveActivity activity={tool('Step B')} />)
    advance(HOLD_PREAMBLE_MS - 51)
    expect(line()).toHaveTextContent('Step A')
    expect(line()).not.toHaveTextContent('Step B')
    advance(1)
    expect(line()).toHaveTextContent('Step B')
    expect(line()).not.toHaveTextContent('Step A')
    expect(line()).toHaveAttribute('data-activity', 'tool')
  })

  it('a tool that started and ended inside the hold still gets its turn, as the step the thinking sits under', () => {
    const { rerender } = render(<CrewmateLiveActivity activity={tool('Step A')} />)
    rerender(<CrewmateLiveActivity activity={tool('Step B')} />)
    advance(100)
    rerender(<CrewmateLiveActivity activity={THINKING} />)
    advance(HOLD_PREAMBLE_MS - 101)
    expect(line()).toHaveTextContent('Step A')
    expect(line()).toHaveAttribute('data-activity', 'tool')
    advance(1)
    expect(line()).toHaveAttribute('data-activity', 'thinking')
    expect(lastStep()).toHaveTextContent('Step B')
    expect(line()).not.toHaveTextContent('Step A')
  })

  it('a call that ran inside the hold is still the step after a burst of text that never reached the line', () => {
    const { rerender } = render(<CrewmateLiveActivity activity={tool('Step A')} />)
    rerender(<CrewmateLiveActivity activity={THINKING} />)
    advance(100)
    rerender(<CrewmateLiveActivity activity={tool('Step B')} />)
    advance(100)
    rerender(<CrewmateLiveActivity activity={THINKING} />)
    advance(100)
    rerender(<CrewmateLiveActivity activity={{ kind: 'writing' }} />)
    advance(100)
    rerender(<CrewmateLiveActivity activity={THINKING} />)
    advance(HOLD_PREAMBLE_MS - 400)
    expect(line()).toHaveAttribute('data-activity', 'thinking')
    expect(lastStep()).toHaveTextContent('Step B')
    expect(line()).not.toHaveTextContent('Step A')
  })

  it('a newer reading supersedes a pending swap: the old timer is cleared, never fires late', () => {
    const { rerender } = render(<CrewmateLiveActivity activity={tool('Step A')} />)
    rerender(<CrewmateLiveActivity activity={THINKING} />)
    advance(100)
    // Step B waits out Step A's hold; the writing that follows it replaces it first.
    rerender(<CrewmateLiveActivity activity={tool('Step B')} />)
    advance(50)
    rerender(<CrewmateLiveActivity activity={{ kind: 'writing' }} />)
    advance(HOLD_PREAMBLE_MS - 150)
    expect(line()).toHaveAttribute('data-activity', 'writing')
    advance(HOLD_PREAMBLE_MS)
    expect(line()).toHaveAttribute('data-activity', 'writing')
    expect(line()).not.toHaveTextContent('Step B')
  })

  it('a step that is not a tool holds for the shorter step hold', () => {
    const { rerender } = render(<CrewmateLiveActivity activity={THINKING} />)
    rerender(<CrewmateLiveActivity activity={{ kind: 'writing' }} />)
    advance(HOLD_STEP_MS - 1)
    expect(line()).toHaveAttribute('data-activity', 'thinking')
    advance(1)
    expect(line()).toHaveAttribute('data-activity', 'writing')
  })

  it('swaps to stopping at once, the caption spells it (no footer under it does), and the dots fold', () => {
    const { rerender } = render(<CrewmateLiveActivity activity={tool('Step A')} />)
    expect(bubble().dataset.shown).toBe('true')
    rerender(<CrewmateLiveActivity activity={{ kind: 'stopping' }} />)
    advance(0)
    expect(line()).toHaveAttribute('data-activity', 'stopping')
    expect(line()).toHaveTextContent('Stopping…')
    expect(line()).not.toHaveTextContent('Step A')
    // Nothing is being typed while a Stop lands: dots under "Stopping…" would contradict it.
    expect(bubble().dataset.shown).toBe('false')
    expect(line().querySelector('.animate-pulse')).not.toBeNull()
  })

  it('folds the dots while compacting too; the caption then carries the motion (pulse + hourglass)', () => {
    const { rerender } = render(<CrewmateLiveActivity activity={THINKING} />)
    expect(line().querySelector('.animate-pulse')).toBeNull()
    rerender(<CrewmateLiveActivity activity={{ kind: 'compacting' }} />)
    advance(0)
    expect(line()).toHaveTextContent('Compacting…')
    expect(bubble().dataset.shown).toBe('false')
    expect(line().querySelector('.animate-pulse')).not.toBeNull()
    expect(line().querySelector('.animate-pulse svg')).not.toBeNull()
  })
})

describe('CrewmateLiveActivity says what the thinking is about and for how long', () => {
  beforeEach(() => { vi.useFakeTimers() })
  afterEach(() => { vi.useRealTimers() })

  it('after a tool step, the step stays in place marked done and the thinking line under it counts and names the thought', () => {
    const thought = 'I need to check whether the config names a second region'
    const { rerender } = render(<CrewmateLiveActivity activity={tool('Read README.md')} />)
    rerender(<CrewmateLiveActivity activity={THINKING} thought={thought} />)
    advance(0)
    expect(lastStep()).toHaveTextContent('Read README.md')
    expect(thinkingRow()).toHaveTextContent('Thinking…')
    expect(thinkingRow()).toHaveTextContent(thought)
    advance(2000)
    expect(elapsed()).toHaveTextContent('2s')
    advance(3000)
    expect(elapsed()).toHaveTextContent('5s')
    expect(screen.getByTestId('crewmate-thought')).toHaveAttribute('title', thought)
  })

  it('"Thinking…" stands alone only until reasoning arrives; the thought then shows at once, inside the step\'s hold, and follows the stream', () => {
    const { rerender } = render(<CrewmateLiveActivity activity={tool('Read README.md')} />)
    rerender(<CrewmateLiveActivity activity={THINKING} />)
    advance(0)
    expect(thinkingRow()).toHaveTextContent('Thinking…')
    expect(screen.queryByTestId('crewmate-thought')).toBeNull()
    // No timer runs between these renders: the thought is never held back.
    rerender(<CrewmateLiveActivity activity={THINKING} thought="The README names" />)
    expect(screen.getByTestId('crewmate-thought')).toHaveTextContent('The README names')
    rerender(<CrewmateLiveActivity activity={THINKING} thought="The README names two config files" />)
    expect(screen.getByTestId('crewmate-thought')).toHaveTextContent('The README names two config files')
    expect(lastStep()).toHaveTextContent('Read README.md')
  })

  it('with no thought yet, the thinking line is still the count', () => {
    const { rerender } = render(<CrewmateLiveActivity activity={tool('Read README.md')} />)
    rerender(<CrewmateLiveActivity activity={THINKING} />)
    advance(HOLD_PREAMBLE_MS)
    expect(thinkingRow()).toHaveTextContent('Thinking…')
    expect(screen.queryByTestId('crewmate-thought')).toBeNull()
    expect(elapsed()).toHaveTextContent('2s')
  })

  it('a tool that starts and returns while the line says Thinking still gets its turn, and the count starts from its return', () => {
    // Read from the hook itself: the rendered count rides a shared 1 Hz clock.
    const t0 = Date.UTC(2026, 0, 1)
    vi.setSystemTime(t0)
    const { result, rerender } = renderHook(({ a }: { a: PillActivity }) => useHeldActivity(a), { initialProps: { a: tool('Step A') } })
    advance(50)
    rerender({ a: THINKING })
    advance(450)
    expect(result.current.preamble?.text).toBe('Step A')
    expect(result.current.thinkingSince).toBe(t0 + 50)
    // Step B runs for 100 ms while Step A is still in its hold.
    rerender({ a: tool('Step B') })
    advance(100)
    rerender({ a: THINKING })
    advance(HOLD_PREAMBLE_MS - 601)
    expect(result.current.preamble?.text).toBe('Step A')
    advance(1)
    expect(result.current.shown.kind).toBe('thinking')
    expect(result.current.preamble?.text).toBe('Step B')
    expect(result.current.thinkingSince).toBe(t0 + 600)
  })

  it('the count stands until the line swaps: a step arriving inside the hold does not blank it first', () => {
    const { rerender } = render(<CrewmateLiveActivity activity={tool('Step A')} />)
    advance(50)
    rerender(<CrewmateLiveActivity activity={THINKING} />)
    advance(1450)
    // Step B starts while Step A is in its hold, so it waits until 2 s.
    rerender(<CrewmateLiveActivity activity={tool('Step B')} />)
    advance(499)
    expect(line()).toHaveAttribute('data-activity', 'thinking')
    expect(elapsed()).toHaveTextContent('1s')
    advance(1)
    expect(line()).toHaveTextContent('Step B')
  })

  it('the next tool step takes the first row back and empties the thinking row; the count starts over next time', () => {
    const { rerender } = render(<CrewmateLiveActivity activity={tool('Step A')} />)
    rerender(<CrewmateLiveActivity activity={THINKING} thought="Looking at what came back from step A" />)
    advance(HOLD_PREAMBLE_MS + 5000)
    rerender(<CrewmateLiveActivity activity={tool('Step B')} />)
    advance(HOLD_STEP_MS)
    expect(line()).toHaveAttribute('data-activity', 'tool')
    expect(line()).toHaveTextContent('Step B')
    expect(lastStep()).toBeNull()
    expect(thinkingRow()).toHaveAttribute('data-shown', 'false')
    expect(thinkingRow()).toHaveStyle({ height: '0px' })
    expect(thinkingRow().textContent).toBe('')
    rerender(<CrewmateLiveActivity activity={THINKING} />)
    advance(HOLD_PREAMBLE_MS)
    expect(lastStep()).toHaveTextContent('Step B')
    expect(elapsed()).toHaveTextContent('2s')
  })

  it('shows no second row while there is nothing in it: folded to no height and empty, open only under a done step', () => {
    const { rerender } = render(<CrewmateLiveActivity activity={tool('Read README.md')} />)
    // A running step: one row.
    expect(thinkingRow()).toHaveAttribute('data-shown', 'false')
    expect(thinkingRow().textContent).toBe('')
    expect(thinkingRow()).toHaveStyle({ height: '0px' })
    // Its call returned: the thinking line opens the second row under the done step.
    rerender(<CrewmateLiveActivity activity={THINKING} />)
    advance(0)
    expect(thinkingRow()).toHaveAttribute('data-shown', 'true')
    expect(thinkingRow()).toHaveTextContent('Thinking…')
    // The reply starts: the step goes, and the second row folds away empty again.
    rerender(<CrewmateLiveActivity activity={{ kind: 'writing' }} />)
    advance(HOLD_PREAMBLE_MS)
    expect(line()).toHaveAttribute('data-activity', 'writing')
    expect(thinkingRow()).toHaveAttribute('data-shown', 'false')
    expect(thinkingRow()).toHaveStyle({ height: '0px' })
    expect(thinkingRow().textContent).toBe('')
  })

  it('the second row closes from its own height: its pinned row stays mounted under the fold and only the line leaves it', () => {
    const { rerender } = render(<CrewmateLiveActivity activity={tool('Step A')} />)
    rerender(<CrewmateLiveActivity activity={THINKING} />)
    advance(0)
    const row = thinkingRow().firstElementChild
    expect(row).toHaveClass('h-5')
    expect(row).toHaveTextContent('Thinking…')
    // The next call takes the line. The fold measures the `auto` height it
    // closes from after this commit, so the same row is still there to measure.
    rerender(<CrewmateLiveActivity activity={tool('Step B')} />)
    advance(HOLD_PREAMBLE_MS)
    expect(line()).toHaveTextContent('Step B')
    expect(thinkingRow()).toHaveAttribute('data-shown', 'false')
    expect(thinkingRow().firstElementChild).toBe(row)
    expect(row?.textContent).toBe('')
  })

  it('thinking that follows no tool step is the caption itself, on its first row', () => {
    render(<CrewmateLiveActivity activity={THINKING} thought="The user wants a shorter reply" />)
    advance(1000)
    expect(lastStep()).toBeNull()
    expect(thinkingRow()).toHaveAttribute('data-shown', 'false')
    expect(thinkingRow()).toHaveStyle({ height: '0px' })
    expect(thinkingRow().textContent).toBe('')
    expect(line()).toHaveTextContent('Thinking…')
    expect(line()).toHaveTextContent('The user wants a shorter reply')
    expect(elapsed()).toHaveTextContent('1s')
  })

  it('writing drops the step: the thinking after it has no step to sit under', () => {
    const { rerender } = render(<CrewmateLiveActivity activity={tool('Step A')} />)
    rerender(<CrewmateLiveActivity activity={{ kind: 'writing' }} />)
    advance(HOLD_PREAMBLE_MS)
    expect(line()).toHaveAttribute('data-activity', 'writing')
    rerender(<CrewmateLiveActivity activity={THINKING} />)
    advance(HOLD_STEP_MS)
    expect(line()).toHaveAttribute('data-activity', 'thinking')
    expect(lastStep()).toBeNull()
    expect(line()).not.toHaveTextContent('Step A')
  })

  it('the count and the thought sit outside the announced text: only the steps are announced', () => {
    const { rerender } = render(<CrewmateLiveActivity activity={tool('Step A')} />)
    rerender(<CrewmateLiveActivity activity={THINKING} thought="Looking at what came back" />)
    advance(HOLD_PREAMBLE_MS + 1000)
    const quiet = elapsed()?.closest('[aria-live="off"]')
    expect(quiet).toBeTruthy()
    expect(quiet).toContainElement(screen.getByTestId('crewmate-thought'))
  })
})

describe('CrewmateLiveActivity draws the typing bubble over the caption', () => {
  beforeEach(() => { vi.useFakeTimers() })
  afterEach(() => { vi.useRealTimers() })

  it('three dots in the mate\'s own bubble, decorative; the caption is the live region', () => {
    render(<CrewmateLiveActivity activity={THINKING} />)
    const dots = bubble().querySelector('.message-bubble.crewmate-bubble .typing-dots')
    expect(dots?.children).toHaveLength(3)
    expect(bubble()).toHaveAttribute('aria-hidden', 'true')
    expect(bubble().dataset.shown).toBe('true')
    expect(line().querySelector('[role="status"]')).toHaveTextContent('Thinking')
  })

  it('folds the bubble while the reply\'s text is arriving and brings it back once the stream goes quiet', () => {
    const { rerender } = render(<CrewmateLiveActivity activity={{ kind: 'writing' }} streamingText streamTick={1} />)
    expect(bubble().dataset.shown).toBe('false')
    // Still folded while chunks keep landing: each tick restarts the quiet clock.
    advance(STREAM_IDLE_MS - 1)
    rerender(<CrewmateLiveActivity activity={{ kind: 'writing' }} streamingText streamTick={2} />)
    advance(STREAM_IDLE_MS - 1)
    expect(bubble().dataset.shown).toBe('false')
    advance(1)
    expect(bubble().dataset.shown).toBe('true')
    // The caption stays mounted throughout: it is the row that never moves.
    expect(line()).toHaveTextContent('Writing…')
  })
})
