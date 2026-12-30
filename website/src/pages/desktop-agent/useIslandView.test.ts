/**
 * Which face the desktop agent panel shows (`useIslandView`): the icon while
 * nobody attends to it, whatever its state; else the pill, the mark for a live
 * run, the island the mark opens, a card that opens the island and closes it
 * once answered, an error that opens it, and how a run ended with whether it is
 * unread. What the person opened closes, and what they read is over, as their
 * attention ends. Plus the pure rulings the mark reads (`desktopAgentIsland.ts`).
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import { useLayoutEffect } from 'react'
import type { DesktopAgentStep } from './desktopAgentSteps'
import { islandEnding, STOPPED_MS, useIslandView, type IslandViewInputs } from './useIslandView'
import { ghostMood, GHOST_POSE, markMood, markWordKey } from './desktopAgentIsland'

const step = (id: string, extra: Partial<DesktopAgentStep> = {}): DesktopAgentStep =>
  ({ id, tool: 'computer_click', app: 'Notes', key: '', done: true, failed: false, ...extra })

const idle = (): IslandViewInputs => ({
  live: false, chat: 'desktop-1', steps: [], reply: '', replyLast: true, request: '', reason: '', failure: '', alert: '', inView: true, cardUp: false, cardFace: false, summons: 0, attended: true, held: true, empty: true,
})

function render(initial: Partial<IslandViewInputs> = {}) {
  let props = { ...idle(), ...initial }
  /** The surface holds the face out of view for the window's room. */
  const waits = { room: false }
  const hook = renderHook((p: IslandViewInputs) => {
    const view = useIslandView(p)
    // The surface says so in every commit, before a paint.
    useLayoutEffect(() => { view.show(!waits.room) })
    return view
  }, { initialProps: props })
  const set = (next: Partial<IslandViewInputs>) => {
    props = { ...props, ...next }
    hook.rerender(props)
  }
  return { hook, set, waits, now: () => hook.result.current }
}

beforeEach(() => { vi.useFakeTimers() })
afterEach(() => { vi.useRealTimers() })

describe('useIslandView: a second request in the same chat', () => {
  it('shows no step of the run before while its words are on their way, and its own once they come', () => {
    const { set, now } = render()
    set({ live: true, request: 'open Notes', steps: [step('a')] })
    expect(now().stale).toBe(false)
    set({ live: false })
    // The send: live again, and the feed is still the first run's.
    set({ live: true })
    expect(now().stale).toBe(true)
    expect(now().caption).toBe('')
    set({ request: 'open Mail', steps: [] })
    expect(now().stale).toBe(false)
    expect(now().caption).toBe('')
  })
})

describe('useIslandView: an ending is unread only while its run is the one on screen', () => {
  const ways: [string, Partial<IslandViewInputs>][] = [
    ['New, or its rows gone', { request: '', steps: [], reply: '' }],
    ['another chat', { chat: 'desktop-2', request: 'r9', steps: [step('z')], reply: 'Other.' }],
    ['the same words in another chat', { chat: 'desktop-2' }],
    ['another request in the chat', { request: 'r2', steps: [step('b')], reply: 'It is 5.' }],
    ['another request with no answer yet', { request: 'r2', steps: [], reply: '' }],
  ]
  const ended = (reason: string, last: DesktopAgentStep) => {
    const r = render({ attended: false })
    r.set({ live: true, request: 'r1', steps: [step('a')] })
    r.set({ live: false, steps: [step('a'), last], reply: 'It is 4.', reason })
    return r
  }

  it.each(ways.flatMap(way => [['done', ...way], ['not done', ...way]] as [string, string, Partial<IslandViewInputs>][]))('%s, left by %s: no mark for it, and the next summons shows the input', (how, _way, next) => {
    const r = ended('done', step('b', { failed: how === 'not done' }))
    expect(r.now().unread).toBe(how === 'done' ? 'done' : 'not-done')
    r.set(next)
    expect(r.now().unread).toBeNull()
    expect(r.now().ending).toBeNull()
    r.set({ summons: 1, attended: true })
    expect(r.now().view).toBe('pill')
  })

  it('a history read that stamps the request anew leaves the same run unread', () => {
    const r = ended('done', step('b'))
    r.set({ request: 'r1, stamped anew' })
    expect(r.now().unread).toBe('done')
    r.set({ summons: 1, attended: true })
    expect(r.now().view).toBe('island')
  })

  it('so does one of a run with no step, by its reply', () => {
    const r = render({ attended: false })
    r.set({ live: true, request: 'r1' })
    r.set({ live: false, reply: 'It is 4.', reason: 'done' })
    r.set({ request: 'r1, stamped anew' })
    expect(r.now().unread).toBe('done')
    r.set({ request: 'r2', reply: 'It is 5.' })
    expect(r.now().unread).toBeNull()
  })
})

describe('useIslandView: runs in a row in one chat', () => {
  type Kind = 'done' | 'not done' | 'stopped' | 'refused'
  const KINDS: Kind[] = ['done', 'not done', 'stopped', 'refused']
  const ENDS: Record<Kind, { ending: string; unread: string | null }> = {
    done: { ending: 'done', unread: 'done' }, 'not done': { ending: 'not-done', unread: 'not-done' }, stopped: { ending: 'stopped', unread: null }, refused: { ending: 'not-done', unread: 'not-done' },
  }
  type View = ReturnType<typeof render>
  /** What the person did with the ending before. */
  const BETWEEN: Record<string, (v: View) => void> = {
    unread: () => {},
    read: v => { v.set({ attended: true }); v.set({ attended: false }) },
    'read as it came': v => { v.set({ attended: true }) },
    expanded: v => { v.set({ attended: true }); act(() => { v.now().expand() }) },
  }
  /** Run *n*: sent, on its way with the feed still the run's before, then its own steps, then its end. */
  function runs(v: View, n: number, kind: Kind) {
    v.set({ live: true, reason: '', failure: '' })
    v.set({ request: `r${n}`, steps: [], reply: '' })
    v.set({ steps: [step(`s${n}`, { done: false })] })
    v.set({
      live: false, steps: [step(`s${n}`, { failed: kind === 'refused' })], reply: kind === 'done' ? `Answer ${n}.` : '',
      reason: kind === 'stopped' ? 'person' : 'done', failure: kind === 'not done' ? 'It did not go through.' : '',
    })
  }

  const cells = KINDS.flatMap(first => KINDS.flatMap(then => Object.keys(BETWEEN).flatMap(left => [false, true].map(fresh => [first, then, left, fresh] as const))))
  it.each(cells)('%s, then %s; the first left %s; New between: %s. Each of four endings shows as its own', (first, then, left, fresh) => {
    const v = render({ attended: false })
    for (let n = 1; n <= 4; n += 1) {
      const kind = n % 2 === 1 ? first : then
      v.set({ attended: false })
      runs(v, n, kind)
      const { ending, unread } = ENDS[kind]
      expect([n, v.now().view, v.now().ending, v.now().unread]).toEqual([n, 'orb', ending, unread])
      expect(v.now().caption).toBe(kind === 'done' ? `Answer ${n}.` : kind === 'refused' ? 'Click in Notes' : '')
      BETWEEN[left](v)
      if (fresh) {
        v.set({ request: '', steps: [], reply: '', failure: '', reason: 'done' })
        expect([v.now().ending, v.now().unread]).toEqual([null, null])
      }
    }
  })

})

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

  it('an error at a run\'s end is never its caption: the reply, or else the failed step\'s words', () => {
    const capture = render()
    capture.set({ live: true })
    capture.set({ live: false, steps: [step('a')], reply: '', reason: 'done', alert: 'Listening stopped' })
    expect(capture.now().ending).toBe('done')
    expect(capture.now().caption).toBe('')
    const own = render()
    own.set({ live: true })
    own.set({ live: false, steps: [step('a')], reason: 'done', failure: 'Could not send that.', alert: 'Could not send that.' })
    expect(own.now().ending).toBe('not-done')
    expect(own.now().caption).toBe('')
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

  it('a summons shows the pill, whatever the mark was showing, once the ending was seen', () => {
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
    const { set, now } = render({ request: 'r1', steps: [step('a')], reply: 'It is 4.', reason: 'done' })
    set({ summons: 1 })
    expect(now().view).toBe('pill')
    set({ live: true })
    for (const next of ends) set(next)
    expect(now().view).toBe('pill')
    expect(now().ending).toBeNull()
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

describe('useIslandView: what an ending says', () => {
  it('says nothing while the run is live: the newest step is the row\'s own', () => {
    const { set, now } = render()
    set({ live: true, steps: [step('a')] })
    expect(now().caption).toBe('')
  })

  it('done: the reply, for as long as nobody has read it, on the icon as well', () => {
    const { set, now } = render({ attended: false })
    set({ live: true, steps: [step('a')] })
    set({ live: false, reply: 'It is 4.', reason: 'done' })
    act(() => { vi.advanceTimersByTime(24 * 3_600_000) })
    expect([now().view, now().ending, now().unread, now().caption]).toEqual(['orb', 'done', 'done', 'It is 4.'])
    set({ attended: true })
    expect([now().view, now().unread, now().caption]).toEqual(['mark', null, 'It is 4.'])
    act(() => { vi.advanceTimersByTime(3_600_000) })
    expect(now().view).toBe('mark')
    set({ attended: false })
    expect([now().view, now().ending, now().caption]).toEqual(['orb', null, ''])
  })

  it('a run that ends while the person has it open stays open until they leave it', () => {
    const { set, now } = render()
    set({ live: true, request: 'r1', steps: [step('a')] })
    act(() => { now().expand() })
    set({ live: false, reply: 'Done.', reason: 'done' })
    act(() => { vi.advanceTimersByTime(3_600_000) })
    expect([now().view, now().unread]).toEqual(['island', null])
    set({ attended: false })
    expect([now().view, now().ending]).toEqual(['orb', null])
    set({ attended: true, held: false })
    expect(now().view).toBe('orb')
  })

  it('a run whose last step failed says that step, not words from before it; words after it say why', () => {
    const failed = [step('a'), step('b', { failed: true })]
    for (const [replyLast, said] of [[false, 'Click in Notes'], [true, 'The list is unchanged.']] as const) {
      const { set, now } = render()
      set({ live: true, request: 'r1', steps: [step('a')] })
      set({ live: false, steps: failed, reply: 'The list is unchanged.', replyLast, reason: 'done' })
      expect([now().ending, now().caption]).toEqual(['not-done', said])
    }
  })

  it('an opened run that ends while nobody can see the panel stays unread, and the next summons opens it', () => {
    const { set, now } = render()
    set({ live: true, request: 'r1', steps: [step('a')] })
    act(() => { now().expand() })
    set({ inView: false })
    set({ live: false, reply: 'Done.', reason: 'done' })
    expect(now().unread).toBe('done')
    // The shell sends the summons first, then that the panel shows.
    set({ summons: 1 })
    set({ inView: true })
    expect([now().view, now().unread]).toEqual(['island', null])
  })

  it('an opened run that waits for the window\'s room reads no ending: left again it is unread still, and shown it is read', () => {
    const r = render({ attended: false })
    r.set({ live: true, steps: [step('a')] })
    r.set({ live: false, reply: 'It is 4.', reason: 'done' })
    r.waits.room = true
    r.set({ summons: 1, attended: true })
    expect([r.now().view, r.now().unread]).toEqual(['island', 'done'])
    r.set({ attended: false })
    // The icon keeps its mark, and a hover the reply.
    expect([r.now().view, r.now().unread, r.now().ending]).toEqual(['orb', 'done', 'done'])
    r.set({ attended: true, held: false })
    expect([r.now().view, r.now().caption]).toEqual(['mark', 'It is 4.'])
    r.set({ attended: false })
    act(() => r.now().expand())
    r.set({ attended: false })
    expect([r.now().unread, r.now().ending]).toEqual(['done', 'done'])
    r.set({ summons: 2, attended: true, held: true })
    expect([r.now().view, r.now().unread]).toEqual(['island', 'done'])
    r.waits.room = false
    r.set({})
    expect(r.now().unread).toBeNull()
  })

  it('a run the person stopped before its first step says so as any other; a request that never went on its way does not', () => {
    const r = render({ attended: false })
    r.set({ live: true, reason: '' })
    r.set({ request: 'r1' })
    r.set({ live: false, reason: 'person' })
    expect([r.now().view, r.now().ending, r.now().unread]).toEqual(['orb', 'stopped', null])
    r.set({ request: 'r2' })
    expect(r.now().ending).toBeNull()
    const sent = render({ attended: false })
    sent.set({ live: true })
    sent.set({ live: false, reason: 'person' })
    expect(sent.now().ending).toBeNull()
  })

  it('nothing reads an ending out of view: it stays unread', () => {
    const r = render()
    r.set({ live: true, steps: [step('a')] })
    r.set({ inView: false })
    r.set({ live: false, reply: 'It is 4.', reason: 'done' })
    expect([r.now().view, r.now().unread]).toEqual(['mark', 'done'])
  })

  it('a summons that shows a card over an unread ending leaves it unread until the run shows', () => {
    const { set, now } = render()
    set({ live: true, request: 'r1', steps: [step('a')] })
    set({ live: false, reply: 'Done.', reason: 'done', cardUp: true, cardFace: true })
    set({ summons: 1 })
    expect(now().unread).toBe('done')
    set({ cardUp: false, cardFace: false })
    expect([now().view, now().unread]).toEqual(['island', null])
  })

  it('the reply\'s caption is its plain words, not its markdown', () => {
    const { set, now } = render()
    set({ live: true, steps: [step('a')] })
    set({ live: false, reply: 'I added **milk** to [your note](https://example.com).', reason: 'done' })
    expect(now().caption).toBe('I added milk to your note.')
  })

  it('a stop the person made says so on the icon for a moment, and rests; on the face it stays while they look', () => {
    const { set, now } = render()
    set({ live: true, steps: [step('a')] })
    set({ live: false, reason: 'person' })
    act(() => { vi.advanceTimersByTime(STOPPED_MS * 2) })
    expect([now().view, now().ending]).toEqual(['mark', 'stopped'])
    set({ attended: false })
    expect(now().ending).toBeNull()
    const away = render({ attended: false })
    away.set({ live: true, steps: [step('a')] })
    away.set({ live: false, reason: 'person' })
    expect(away.now().ending).toBe('stopped')
    act(() => { vi.advanceTimersByTime(STOPPED_MS) })
    expect(away.now().ending).toBeNull()
  })

  it('an ending that is not done keeps what it says until the person opens it', () => {
    const { set, now } = render({ attended: false })
    set({ live: true, steps: [step('a', { failed: true })] })
    set({ live: false })
    act(() => { vi.advanceTimersByTime(3_600_000) })
    expect([now().ending, now().caption]).toEqual(['not-done', 'Click in Notes'])
    set({ attended: true })
    expect(now().view).toBe('mark')
    act(() => now().expand())
    expect(now().view).toBe('island')
    expect(now().ending).toBeNull()
  })
})

describe('the island\'s rulings', () => {
  it('a run ends done, stopped, or not done', () => {
    expect(islandEnding('done', [step('a')], '')).toBe('done')
    expect(islandEnding('', [], '')).toBe('done')
    expect(islandEnding('person', [step('a')], '')).toBe('stopped')
    expect(islandEnding('computer_use_off', [step('a')], '')).toBe('not-done')
    expect(islandEnding('not-done', [step('a')], '')).toBe('not-done')
    expect(islandEnding('needs-you', [step('a', { failed: true })], '')).toBe('needs-you')
    expect(islandEnding('needs-you', [step('a')], 'Could not send that.')).toBe('not-done')
    // The person's Stop refused the card the last step waited on: still stopped.
    expect(islandEnding('person', [step('a', { failed: true })], '')).toBe('stopped')
    expect(islandEnding('done', [step('a', { failed: true })], '')).toBe('not-done')
    expect(islandEnding('person', [step('a')], 'Could not send that.')).toBe('not-done')
    expect(islandEnding('done', [step('a')], 'Could not send that.')).toBe('not-done')
    // Only the last step decides.
    expect(islandEnding('done', [step('a', { failed: true }), step('b')], '')).toBe('done')
  })

  it('a step left to the person stays unread for as long as nobody looks', () => {
    vi.useFakeTimers()
    try {
      const { now, set } = render({ attended: false })
      set({ live: true, steps: [step('a')] })
      set({ live: false, reply: 'I did not press it.', reason: 'needs-you' })
      act(() => { vi.advanceTimersByTime(3_600_000) })
      expect([now().view, now().ending, now().unread]).toEqual(['orb', 'needs-you', 'needs-you'])
    } finally {
      vi.useRealTimers()
    }
  })

  it('the mark\'s word: what a live run does, or how it ended', () => {
    expect(markWordKey('working', true, null)).toBe('desktopAgent.panel.status_working')
    expect(markWordKey('paused', true, null)).toBe('desktopAgent.panel.status_paused')
    expect(markWordKey('stopped', true, null)).toBe('desktopAgent.panel.status_stopping')
    expect(markWordKey('done', false, 'done')).toBe('desktopAgent.panel.status_done')
    expect(markWordKey('stopped', false, 'stopped')).toBe('desktopAgent.panel.status_stopped')
    expect(markWordKey('done', false, 'not-done')).toBe('desktopAgent.panel.step_not_done')
    expect(markWordKey('done', false, 'needs-you')).toBe('pages.chatSidebar.needsMeCard.needs_you')
  })

  it('the mark\'s pose: how the run ended, whatever the status line says', () => {
    expect(markMood('done', 'not-done')).toBe('stopped')
    expect(markMood('done', 'needs-you')).toBe('waiting')
    expect(markMood('idle', 'stopped')).toBe('stopped')
    // An ending with no reason on the State is still done.
    expect(markMood('idle', 'done')).toBe('done')
    expect(markMood('working', null)).toBe('working')
    // 0-based: reading aloud is pose-1 and a waiting card pose-8.
    expect(GHOST_POSE).toEqual({ idle: 1, listening: 5, speaking: 0, working: 4, paused: 3, stopped: 6, done: 2, waiting: 7 })
  })

  it('the ghost\'s mood follows the status line', () => {
    expect(ghostMood('desktopAgent.panel.status_listening', false)).toBe('listening')
    expect(ghostMood('desktopAgent.panel.status_speaking', false)).toBe('speaking')
    expect(ghostMood('desktopAgent.panel.status_paused', true)).toBe('paused')
    expect(ghostMood('desktopAgent.panel.status_stopping', true)).toBe('stopped')
    expect(ghostMood('desktopAgent.panel.status_stopped', false)).toBe('stopped')
    expect(ghostMood('desktopAgent.panel.status_working_in', true)).toBe('working')
    expect(ghostMood('desktopAgent.panel.status_done', false)).toBe('done')
    expect(ghostMood(null, true)).toBe('working')
    expect(ghostMood(null, false)).toBe('idle')
  })

})

describe('useIslandView: the icon', () => {
  const STATES: [string, Partial<IslandViewInputs>, string][] = [
    ['nothing at all', {}, 'pill'],
    ['a draft, a notice or a microphone that is on', { empty: false }, 'pill'],
    ['a live run', { live: true }, 'mark'],
    ['a card', { live: true, cardUp: true, cardFace: true }, 'island'],
    ['an error during a run', { live: true, alert: 'Could not send that.' }, 'island'],
  ]
  it.each(STATES)('with %s it is all the panel shows until the person attends, and again after', (_what, input, face) => {
    const { set, now } = render({ attended: false })
    set(input)
    act(() => { vi.advanceTimersByTime(3_600_000) })
    expect(now().view).toBe('orb')
    set({ attended: true })
    expect(now().view).toBe(face)
    set({ attended: false })
    expect(now().view).toBe('orb')
    set({ attended: true })
    expect(now().view).toBe(face)
  })

  it('a hover with nothing to read opens no field: that takes a press or a summons', () => {
    const { set, now } = render({ attended: false })
    set({ attended: true, held: false })
    expect(now().view).toBe('orb')
    set({ held: true })
    expect(now().view).toBe('pill')
  })

  it('a draft shows on a hover', () => {
    expect(render({ held: false, empty: false }).now().view).toBe('pill')
  })

  it('a run the person opened is closed once they left it', () => {
    const { set, now } = render()
    set({ live: true })
    act(() => now().expand())
    expect(now().view).toBe('island')
    set({ attended: false })
    set({ attended: true })
    expect(now().view).toBe('mark')
  })
})

describe('useIslandView: an unread ending', () => {
  const endDone = (r: ReturnType<typeof render>) => {
    r.set({ live: true, steps: [step('a')] })
    r.set({ live: false, reply: 'It is 4.', reason: 'done' })
  }

  it('a done or not done ending is unread until the person looks at it; a stop of theirs never is', () => {
    const done = render({ attended: false })
    endDone(done)
    expect(done.now().unread).toBe('done')
    done.set({ attended: true })
    expect(done.now().unread).toBeNull()
    const notDone = render({ attended: false })
    notDone.set({ live: true, steps: [step('a', { failed: true })] })
    notDone.set({ live: false })
    expect(notDone.now().unread).toBe('not-done')
    const stopped = render({ attended: false })
    stopped.set({ live: true, steps: [step('a')] })
    stopped.set({ live: false, reason: 'person' })
    expect([stopped.now().ending, stopped.now().unread]).toEqual(['stopped', null])
  })

  it('a summons opens the run that ended, and a new run clears it', () => {
    const r = render({ attended: false })
    endDone(r)
    r.set({ summons: 1, attended: true })
    expect([r.now().view, r.now().unread]).toEqual(['island', null])
    r.set({ attended: false })
    r.set({ live: true, steps: [], reply: '' })
    expect([r.now().ending, r.now().unread]).toEqual([null, null])
  })

  it('an ending that comes while the person looks at the run is read: the next summons shows the input', () => {
    const r = render()
    endDone(r)
    expect(r.now().unread).toBeNull()
    r.set({ summons: 1 })
    expect(r.now().view).toBe('pill')
  })

  it('a card\'s own face shows the card alone: the ending under it stays unread until the run shows', () => {
    const { set, now } = render()
    set({ live: true, steps: [step('a')], cardUp: true, cardFace: true })
    set({ live: false, reply: 'It is 4.', reason: 'done' })
    expect([now().view, now().unread]).toEqual(['island', 'done'])
    set({ cardUp: false, cardFace: false })
    expect([now().view, now().unread]).toEqual(['mark', null])
  })

  it('a question\'s notice alone shows on the run, with its ending: it is read', () => {
    const { set, now } = render()
    set({ live: true, steps: [step('a')], cardUp: true })
    set({ live: false, reply: 'It is 4.', reason: 'done' })
    expect(now().unread).toBeNull()
  })
})
