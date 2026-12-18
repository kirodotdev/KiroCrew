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
/** The caption: the live region, which is its one row. */
const caption = () => line().querySelector<HTMLElement>('[role="status"]')!
const elapsed = () => screen.queryByTestId('crewmate-thinking-elapsed')
/** Whether each element comes after the one before it in the document. */
const inOrder = (...els: (Element | null)[]) =>
  els.every((el, i) => i === 0 || (!!el && !!els[i - 1] && !!(els[i - 1]!.compareDocumentPosition(el) & Node.DOCUMENT_POSITION_FOLLOWING)))
const advance = (ms: number) => act(() => { vi.advanceTimersByTime(ms) })

describe('CrewmateLiveActivity holds each step so the line stays calm', () => {
  beforeEach(() => { vi.useFakeTimers() })
  afterEach(() => { vi.useRealTimers() })

  it('when its call returns, the step stays where it was, marked done, and the thinking line joins it at once', () => {
    const { rerender } = render(<CrewmateLiveActivity activity={tool('Read README.md')} />)
    expect(lastStep()).toBeNull()
    const running = screen.getByText('Read README.md')
    rerender(<CrewmateLiveActivity activity={THINKING} />)
    advance(0)
    expect(line()).toHaveAttribute('data-activity', 'thinking')
    // The same element: it neither fades in again nor is announced again.
    expect(lastStep()).toBe(running)
    expect(lastStep()).toHaveTextContent('Read README.md')
    expect(lastStep()?.querySelector('svg')).not.toBeNull()
    expect(caption()).toContainElement(lastStep())
    expect(caption()).toHaveTextContent('Thinking…')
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

  it('after a tool step, the step stays in place marked done and the thinking line after it, on the same row, counts and names the thought', () => {
    const thought = 'I need to check whether the config names a second region'
    const { rerender } = render(<CrewmateLiveActivity activity={tool('Read README.md')} />)
    rerender(<CrewmateLiveActivity activity={THINKING} thought={thought} />)
    advance(0)
    expect(lastStep()).toHaveTextContent('Read README.md')
    expect(caption()).toHaveTextContent('Thinking…')
    expect(caption()).toHaveTextContent(thought)
    advance(2000)
    expect(elapsed()).toHaveTextContent('2s')
    advance(3000)
    expect(elapsed()).toHaveTextContent('5s')
    // ✓ Read README.md · Thinking… 5s · <thought>, all on the caption's one row.
    const check = lastStep()?.querySelector('svg') ?? null
    const word = screen.getByText('Thinking…')
    const thoughtSpan = screen.getByTestId('crewmate-thought')
    expect(lastStep()?.firstElementChild).toBe(check)
    for (const el of [lastStep(), word, elapsed(), thoughtSpan]) expect(caption()).toContainElement(el as HTMLElement)
    expect(inOrder(lastStep(), check, word, elapsed(), thoughtSpan)).toBe(true)
    expect(thoughtSpan).toHaveAttribute('title', thought)
    expect(lastStep()).toHaveAttribute('title', 'Read README.md')
  })

  it('"Thinking…" stands alone only until reasoning arrives; the thought then shows at once, inside the step\'s hold, and follows the stream', () => {
    const { rerender } = render(<CrewmateLiveActivity activity={tool('Read README.md')} />)
    rerender(<CrewmateLiveActivity activity={THINKING} />)
    advance(0)
    expect(caption()).toHaveTextContent('Thinking…')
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
    expect(caption()).toHaveTextContent('Thinking…')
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

  it('the next tool step takes the row back and the thinking line leaves it; the count starts over next time', () => {
    const { rerender } = render(<CrewmateLiveActivity activity={tool('Step A')} />)
    rerender(<CrewmateLiveActivity activity={THINKING} thought="Looking at what came back from step A" />)
    advance(HOLD_PREAMBLE_MS + 5000)
    rerender(<CrewmateLiveActivity activity={tool('Step B')} />)
    advance(HOLD_STEP_MS)
    expect(line()).toHaveAttribute('data-activity', 'tool')
    expect(caption().textContent).toBe('Step B')
    expect(lastStep()).toBeNull()
    expect(elapsed()).toBeNull()
    expect(screen.queryByTestId('crewmate-thought')).toBeNull()
    rerender(<CrewmateLiveActivity activity={THINKING} />)
    advance(HOLD_PREAMBLE_MS)
    expect(lastStep()).toHaveTextContent('Step B')
    expect(elapsed()).toHaveTextContent('2s')
  })

  it('keeps one caption row for the whole live turn: the same row holds a running step, the done step with its thinking line, and the reply\'s phase', () => {
    const { rerender } = render(<CrewmateLiveActivity activity={tool('Read README.md')} />)
    const row = caption()
    const oneRow = () => {
      expect(caption()).toBe(row)
      expect(line().querySelectorAll('.h-5')).toHaveLength(1)
      expect(screen.queryByTestId('crewmate-thinking-row')).toBeNull()
    }
    // A running step.
    oneRow()
    expect(row.textContent).toBe('Read README.md')
    // Its call returned: the thinking line joins the done step on the same row.
    rerender(<CrewmateLiveActivity activity={THINKING} thought="The README names two config files" />)
    advance(1000)
    oneRow()
    expect(row).toContainElement(lastStep())
    expect(row).toContainElement(screen.getByTestId('crewmate-thought'))
    // The reply starts: the step and the thinking line go, and the row stays.
    rerender(<CrewmateLiveActivity activity={{ kind: 'writing' }} />)
    advance(HOLD_PREAMBLE_MS)
    expect(line()).toHaveAttribute('data-activity', 'writing')
    oneRow()
    expect(row.textContent).toBe('Writing…')
  })

  const longTitle = 'Read the deploy pipeline build log and the integration test report for this release'

  it('pins the row at h-5 and truncates its texts: with Show Thinking Inline on, the done step keeps at most 45% before and after the thought arrives, and Thinking… and the count never shrink', () => {
    const title = longTitle
    const thought = 'The build log shows the integration tests passed, but the deploy step never started, so the pipeline is waiting'
    const { rerender } = render(<CrewmateLiveActivity activity={tool(title)} reasoning />)
    expect(caption()).toHaveClass('h-5', 'overflow-hidden')
    expect(screen.getByText(title)).toHaveClass('min-w-0', 'truncate')
    // The call returns: the count comes first, with no thought yet.
    rerender(<CrewmateLiveActivity activity={THINKING} reasoning />)
    advance(2000)
    expect(lastStep()).toHaveClass('min-w-0', 'truncate', 'shrink-0', 'max-w-[45%]')
    expect(elapsed()?.closest('[aria-live="off"]')).toHaveClass('shrink-0')
    const share = lastStep()?.className
    // Reasoning arrives: the step keeps the same share, so it and Thinking… stay put.
    rerender(<CrewmateLiveActivity activity={THINKING} thought={thought} reasoning />)
    expect(caption()).toHaveClass('h-5', 'overflow-hidden')
    expect(lastStep()).toHaveClass('truncate', 'shrink-0', 'max-w-[45%]')
    expect(lastStep()?.className).toBe(share)
    expect(lastStep()).toHaveAttribute('title', title)
    expect(screen.getByText('Thinking…')).toHaveClass('shrink-0')
    expect(elapsed()).toHaveClass('shrink-0')
    expect(screen.getByTestId('crewmate-thought')).toHaveClass('min-w-0', 'truncate')
    expect(screen.getByTestId('crewmate-thought')).toHaveAttribute('title', thought)
  })

  it('with Show Thinking Inline off, the default, the done step is not capped: it takes the room Thinking… and the count leave', () => {
    const { rerender } = render(<CrewmateLiveActivity activity={tool(longTitle)} />)
    rerender(<CrewmateLiveActivity activity={THINKING} />)
    advance(2000)
    expect(caption()).toHaveClass('h-5', 'overflow-hidden')
    expect(lastStep()).toHaveClass('min-w-0', 'truncate')
    expect(lastStep()).not.toHaveClass('shrink-0')
    expect(lastStep()).not.toHaveClass('max-w-[45%]')
    expect(lastStep()).toHaveAttribute('title', longTitle)
    expect(screen.getByText('Thinking…')).toHaveClass('shrink-0')
    expect(elapsed()?.closest('[aria-live="off"]')).toHaveClass('shrink-0')
  })

  it('thinking that follows no tool step is the caption itself: Thinking…, the count and the thought on its one row', () => {
    render(<CrewmateLiveActivity activity={THINKING} thought="The user wants a shorter reply" />)
    advance(1000)
    expect(lastStep()).toBeNull()
    expect(caption()).toHaveTextContent('Thinking…')
    expect(caption()).toHaveTextContent('The user wants a shorter reply')
    expect(elapsed()).toHaveTextContent('1s')
    expect(inOrder(screen.getByText('Thinking…'), elapsed(), screen.getByTestId('crewmate-thought'))).toBe(true)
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
    // The done step and Thinking… are in the live region and announced.
    expect(caption()).toHaveAttribute('aria-live', 'polite')
    expect(lastStep()?.closest('[aria-live="off"]')).toBeNull()
    expect(screen.getByText('Thinking…').closest('[aria-live="off"]')).toBeNull()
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
