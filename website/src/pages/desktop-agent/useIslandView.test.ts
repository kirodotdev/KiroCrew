/**
 * Which face the desktop agent panel shows (`useIslandView`): the pill while
 * nothing runs, the mark for a live run, the island the mark opens, a card
 * that opens the island and closes it once answered, an error that opens it,
 * and the ending's mark. Also the caption's timers, on fake timers: a step's
 * words for STEP_CAPTION_MS, the reply for REPLY_CAPTION_MS, then the fade
 * and the hide. Plus the pure rulings the mark reads (`desktopAgentIsland.ts`).
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import { useLayoutEffect } from 'react'
import type { DesktopAgentStep } from './desktopAgentSteps'
import { islandEnding, MARK_FADE_MS, REPLY_CAPTION_MS, STEP_CAPTION_MS, useIslandView, type IslandViewInputs } from './useIslandView'
import { ghostMood, GHOST_POSE, markMood, markWordKey, runRowText } from './desktopAgentIsland'

const step = (id: string, extra: Partial<DesktopAgentStep> = {}): DesktopAgentStep =>
  ({ id, tool: 'computer_click', app: 'Notes', key: '', done: true, failed: false, ...extra })

const idle = (): IslandViewInputs => ({
  live: false, steps: [], reply: '', request: '', reason: '', failure: '', alert: '', cardUp: false, summons: 0, still: false, hide: vi.fn(),
})

function render(initial: Partial<IslandViewInputs> = {}) {
  let props = { ...idle(), ...initial }
  const hook = renderHook((p: IslandViewInputs) => useIslandView(p), { initialProps: props })
  const set = (next: Partial<IslandViewInputs>) => {
    props = { ...props, ...next }
    hook.rerender(props)
  }
  return { hook, set, now: () => hook.result.current, hide: props.hide as ReturnType<typeof vi.fn> }
}

beforeEach(() => { vi.useFakeTimers() })
afterEach(() => { vi.useRealTimers() })

describe('useIslandView: the faces', () => {
  it('is the pill while nothing runs, and the mark once a run is live', () => {
    const { set, now } = render()
    expect(now().view).toBe('pill')
    set({ live: true })
    expect(now().view).toBe('mark')
    expect(now().expanded).toBe(false)
  })

  it('the mark opens into the island, and closes back to the mark', () => {
    const { set, now } = render()
    set({ live: true })
    act(() => now().expand())
    expect(now().view).toBe('island')
    expect(now().expanded).toBe(true)
    act(() => now().collapse())
    expect(now().view).toBe('mark')
  })

  it('a card the run waits on opens the island by itself and closes it once answered', () => {
    const { set, now } = render()
    set({ live: true })
    set({ cardUp: true })
    expect(now().view).toBe('island')
    // Closing does nothing while the card waits.
    act(() => now().collapse())
    expect(now().view).toBe('island')
    set({ cardUp: false })
    expect(now().view).toBe('mark')
  })

  it('a card left when nothing runs still shows, in the island', () => {
    const { set, now } = render()
    set({ cardUp: true })
    expect(now().view).toBe('island')
    set({ cardUp: false })
    expect(now().view).toBe('pill')
  })

  it('an error during a run opens the island once; the person may close it', () => {
    const { set, now } = render()
    set({ live: true })
    set({ alert: 'Could not send that.' })
    expect(now().view).toBe('island')
    act(() => now().collapse())
    expect(now().view).toBe('mark')
    // An error while nothing runs stays on the pill.
    set({ live: false, alert: '' })
    set({ alert: 'Still working on the last request' })
    expect(now().view).not.toBe('mark')
  })

  it('a capture\'s error at a run\'s end shows and leaves a run that answered done; the run\'s own failure leaves it not done', () => {
    const answered = { live: false, steps: [step('a')], reply: 'It is 4.', reason: 'done' }
    const capture = render()
    capture.set({ live: true })
    capture.set({ ...answered, alert: 'Listening stopped' })
    expect(capture.now().ending).toBe('done')
    const own = render()
    own.set({ live: true })
    own.set({ ...answered, failure: 'Could not send that.', alert: 'Could not send that.' })
    expect(own.now().ending).toBe('not-done')
  })

  it('a new run starts at the mark, closed, whatever the last one left open', () => {
    const { set, now } = render()
    set({ live: true })
    act(() => now().expand())
    set({ live: false, steps: [step('a')], reply: 'Done.' })
    expect(now().view).toBe('island')
    set({ live: true, steps: [], reply: '' })
    expect(now().view).toBe('mark')
    expect(now().ending).toBeNull()
  })

  it('a summons shows the pill, whatever the mark was showing', () => {
    const { set, now } = render()
    set({ live: true, steps: [step('a')] })
    set({ live: false, reply: 'It is 4.' })
    expect(now().view).toBe('mark')
    set({ summons: 1 })
    expect(now().view).toBe('pill')
    expect(now().caption).toBe('')
  })

  it.each([
    ['in the render the send ends', [{ live: false, alert: 'Still working on the last request' }]],
    ['after a request row came and went', [{ request: 'r2', steps: [], reply: '' }, { request: 'r1', steps: [step('a')], reply: 'It is 4.' }, { live: false }]],
  ] as const)('a span that ends on the feed it started on is no run\'s ending, %s: the pill, not the earlier run\'s mark', (_when, ends) => {
    const { set, now, hide } = render({ request: 'r1', steps: [step('a')], reply: 'It is 4.', reason: 'done' })
    set({ summons: 1 })
    expect(now().view).toBe('pill')
    set({ live: true })
    for (const next of ends) set(next)
    expect(now().view).toBe('pill')
    expect(now().ending).toBeNull()
    act(() => { vi.advanceTimersByTime(REPLY_CAPTION_MS + MARK_FADE_MS) })
    expect(hide).not.toHaveBeenCalled()
  })

  it('a new request that comes to the same reply ends on its mark', () => {
    const { set, now } = render({ request: 'r1', reply: 'It is 4.', reason: 'done' })
    set({ live: true })
    set({ request: 'r2', reply: '' })
    set({ reply: 'It is 4.' })
    set({ live: false })
    expect(now().view).toBe('mark')
    expect(now().ending).toBe('done')
  })

  it('a panel that opens on a live run ends on that run\'s mark', () => {
    const { set, now } = render({ live: true, steps: [step('a')], reply: 'Done.', reason: 'done' })
    set({ live: false })
    expect(now().view).toBe('mark')
    expect(now().ending).toBe('done')
  })

  it('a run that ends goes from its mark straight to its ending: no render in between shows the pill', () => {
    const seen: string[] = []
    let props = { ...idle(), live: true, steps: [step('a')] }
    const hook = renderHook((p: IslandViewInputs) => {
      const view = useIslandView(p)
      useLayoutEffect(() => { seen.push(view.view) })
      return view
    }, { initialProps: props })
    seen.length = 0
    props = { ...props, live: false, reply: 'Done.' }
    hook.rerender(props)
    expect(seen.length).toBeGreaterThan(0)
    expect(seen.filter(view => view !== 'mark')).toEqual([])
    expect(hook.result.current.ending).toBe('done')
  })

  it('a run that ends with nothing to show goes back to the pill', () => {
    const { set, now } = render()
    set({ live: true })
    set({ live: false })
    expect(now().view).toBe('pill')
    expect(now().ending).toBeNull()
  })
})

describe('useIslandView: the caption and its timers', () => {
  it('shows each new step\'s words for STEP_CAPTION_MS', () => {
    const { set, now } = render()
    set({ live: true, steps: [step('a')] })
    expect(now().caption).toBe('Click in Notes')
    act(() => { vi.advanceTimersByTime(STEP_CAPTION_MS - 1) })
    expect(now().caption).toBe('Click in Notes')
    act(() => { vi.advanceTimersByTime(1) })
    expect(now().caption).toBe('')
    // A new step brings it back, for its own full time.
    set({ steps: [step('a'), step('b', { tool: 'computer_launch_app', app: 'Safari' })] })
    expect(now().caption).not.toBe('')
    act(() => { vi.advanceTimersByTime(STEP_CAPTION_MS - 1) })
    expect(now().caption).not.toBe('')
    act(() => { vi.advanceTimersByTime(1) })
    expect(now().caption).toBe('')
  })

  it('no caption while the island is open, and none for the same step again', () => {
    const { set, now } = render()
    set({ live: true, steps: [step('a')] })
    act(() => now().expand())
    expect(now().caption).toBe('')
    act(() => now().collapse())
    expect(now().caption).toBe('Click in Notes')
    act(() => { vi.advanceTimersByTime(STEP_CAPTION_MS) })
    set({ steps: [step('a', { done: false })] })
    expect(now().caption).toBe('')
  })

  it('done: the reply for REPLY_CAPTION_MS, then the mark fades and the panel hides', () => {
    const { set, now, hide } = render()
    set({ live: true, steps: [step('a')] })
    set({ live: false, reply: 'It is 4.', reason: 'done' })
    expect(now().view).toBe('mark')
    expect(now().ending).toBe('done')
    expect(now().caption).toBe('It is 4.')
    act(() => { vi.advanceTimersByTime(REPLY_CAPTION_MS - 1) })
    expect(now().fading).toBe(false)
    act(() => { vi.advanceTimersByTime(1) })
    expect(now().fading).toBe(true)
    expect(hide).not.toHaveBeenCalled()
    act(() => { vi.advanceTimersByTime(MARK_FADE_MS) })
    expect(hide).toHaveBeenCalledTimes(1)
    expect(now().view).toBe('pill')
  })

  it('the reply\'s caption is its plain words, not its markdown', () => {
    const { set, now } = render()
    set({ live: true, steps: [step('a')] })
    set({ live: false, reply: 'I added **milk** to [your note](https://example.com).', reason: 'done' })
    expect(now().caption).toBe('I added milk to your note.')
  })

  it('under reduced motion the mark hides with no fade time', () => {
    const { set, hide } = render({ still: true })
    set({ live: true, steps: [step('a')] })
    set({ live: false, reply: 'It is 4.' })
    act(() => { vi.advanceTimersByTime(REPLY_CAPTION_MS) })
    act(() => { vi.advanceTimersByTime(0) })
    expect(hide).toHaveBeenCalledTimes(1)
  })

  it('a stop the person made hides the same way', () => {
    const { set, now, hide } = render()
    set({ live: true, steps: [step('a')] })
    set({ live: false, reason: 'person' })
    expect(now().ending).toBe('stopped')
    act(() => { vi.advanceTimersByTime(REPLY_CAPTION_MS) })
    act(() => { vi.advanceTimersByTime(MARK_FADE_MS) })
    expect(hide).toHaveBeenCalledTimes(1)
  })

  it('an ending that is not done keeps its caption until the person opens it', () => {
    const { set, now, hide } = render()
    set({ live: true, steps: [step('a', { failed: true })] })
    set({ live: false })
    expect(now().ending).toBe('not-done')
    expect(now().caption).toBe('Click in Notes')
    act(() => { vi.advanceTimersByTime(60_000) })
    expect(now().view).toBe('mark')
    expect(now().caption).toBe('Click in Notes')
    expect(hide).not.toHaveBeenCalled()
    act(() => now().expand())
    expect(now().view).toBe('island')
    expect(now().ending).toBeNull()
  })

  it('opening the finished mark stops its fade', () => {
    const { set, now, hide } = render()
    set({ live: true, steps: [step('a')] })
    set({ live: false, reply: 'It is 4.' })
    act(() => { vi.advanceTimersByTime(REPLY_CAPTION_MS - 10) })
    act(() => now().expand())
    act(() => { vi.advanceTimersByTime(REPLY_CAPTION_MS) })
    act(() => { vi.advanceTimersByTime(MARK_FADE_MS) })
    expect(hide).not.toHaveBeenCalled()
    expect(now().view).toBe('island')
  })

  it('a card that holds the island open holds off the hide', () => {
    const { set, hide } = render()
    set({ live: true, steps: [step('a')] })
    set({ live: false, reply: 'It is 4.', cardUp: true })
    act(() => { vi.advanceTimersByTime(REPLY_CAPTION_MS) })
    act(() => { vi.advanceTimersByTime(MARK_FADE_MS) })
    expect(hide).not.toHaveBeenCalled()
    // Answered, the mark's own time starts.
    set({ cardUp: false })
    act(() => { vi.advanceTimersByTime(REPLY_CAPTION_MS) })
    act(() => { vi.advanceTimersByTime(MARK_FADE_MS) })
    expect(hide).toHaveBeenCalledTimes(1)
  })
})

describe('the island\'s rulings', () => {
  it('a run ends done, stopped, or not done', () => {
    expect(islandEnding('done', [step('a')], '')).toBe('done')
    expect(islandEnding('', [], '')).toBe('done')
    expect(islandEnding('person', [step('a')], '')).toBe('stopped')
    expect(islandEnding('computer_use_off', [step('a')], '')).toBe('not-done')
    // The person's Stop refused the card the last step waited on: still stopped.
    expect(islandEnding('person', [step('a', { failed: true })], '')).toBe('stopped')
    expect(islandEnding('done', [step('a', { failed: true })], '')).toBe('not-done')
    expect(islandEnding('person', [step('a')], 'Could not send that.')).toBe('not-done')
    expect(islandEnding('done', [step('a')], 'Could not send that.')).toBe('not-done')
    // Only the last step decides.
    expect(islandEnding('done', [step('a', { failed: true }), step('b')], '')).toBe('done')
  })

  it('the mark\'s word: what a live run does, or how it ended', () => {
    expect(markWordKey('working', true, null)).toBe('desktopAgent.panel.status_working')
    expect(markWordKey('paused', true, null)).toBe('desktopAgent.panel.status_paused')
    expect(markWordKey('stopped', true, null)).toBe('desktopAgent.panel.status_stopping')
    expect(markWordKey('done', false, 'done')).toBe('desktopAgent.panel.status_done')
    expect(markWordKey('stopped', false, 'stopped')).toBe('desktopAgent.panel.status_stopped')
    expect(markWordKey('done', false, 'not-done')).toBe('desktopAgent.panel.step_not_done')
  })

  it('the mark\'s pose: how the run ended, whatever the status line says', () => {
    expect(markMood('done', 'not-done')).toBe('stopped')
    expect(markMood('idle', 'stopped')).toBe('stopped')
    // An ending with no reason on the State is still done.
    expect(markMood('idle', 'done')).toBe('done')
    expect(markMood('working', null)).toBe('working')
    expect(GHOST_POSE).toEqual({ idle: 1, listening: 5, working: 4, paused: 3, stopped: 6, done: 2 })
  })

  it('the ghost\'s mood follows the status line', () => {
    expect(ghostMood('desktopAgent.panel.status_listening', false)).toBe('listening')
    expect(ghostMood('desktopAgent.panel.status_paused', true)).toBe('paused')
    expect(ghostMood('desktopAgent.panel.status_stopping', true)).toBe('stopped')
    expect(ghostMood('desktopAgent.panel.status_stopped', false)).toBe('stopped')
    expect(ghostMood('desktopAgent.panel.status_working_in', true)).toBe('working')
    expect(ghostMood('desktopAgent.panel.status_done', false)).toBe('done')
    expect(ghostMood(null, true)).toBe('working')
    expect(ghostMood(null, false)).toBe('idle')
  })

  it('the island\'s row: the step running now, or the status words', () => {
    expect(runRowText('Working', 'working', [])).toEqual({ text: 'Working', step: false })
    expect(runRowText('Working', 'working', [step('a', { done: false })])).toEqual({ text: 'Click in Notes', step: true })
    // A step that returned is not running: the status words, until the next.
    expect(runRowText('Working', 'working', [step('a')])).toEqual({ text: 'Working', step: false })
    expect(runRowText('Paused', 'paused', [step('a', { done: false })])).toEqual({ text: 'Paused', step: false })
    expect(runRowText('Stopping', 'stopped', [step('a', { done: false })])).toEqual({ text: 'Stopping', step: false })
  })
})
