/**
 * The click that brings the panel its keys, on a card (`useFirstClick`,
 * `firstClickCounts`): on an approval and on a question it does what any click does once the card
 * was in sight as it is for more than `IN_SIGHT_MS` and the pointer came onto it since. In every
 * other case, and on anything that is no such card, it only brings the keys. Which click that is,
 * where the pointer is and the click itself are the app's (`desktop-agent-hide.test.js`); the
 * real layout is the harness's (`check-first-click`).
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, render } from '@testing-library/react'
import type { ReactNode } from 'react'
import { AWAY_ATTR, IN_SIGHT_MS, firstClickCounts, MOVING_ATTR, usePressArm } from '../components/pressArm'
import CompactQuestionCard from '../components/CompactQuestionCard'
import { ApprovalCard, type Approval } from '../pages/desktop-agent/DesktopAgentApproval'
import { useFirstClick } from '../pages/desktop-agent/DesktopAgentHide'
import PermissionsCard from '../pages/desktop-agent/PermissionsCard'
import type { DesktopAgentPanel } from '../pages/desktop-agent/useDesktopAgentPanel'
import { renderWithProviders } from './helpers'

type At = { x: number; y: number }
const ON: At = { x: 150, y: 110 }
const OFF: At = { x: 20, y: 110 }
/** On another row of the panel's face, under the card. */
const BELOW: At = { x: 150, y: 150 }
/** Where the pointer is, and what the app says of it. */
let pointer: At = OFF
let says: () => Promise<At | null>
/** How far the card moved. */
let moved = 0
let firstClick: (at: At & { down: boolean; when: number }) => void = () => {}
const pressAgain = vi.fn(async () => true)

const approval = (label: string) => ({
  pendingApproval: { role: 'permission', content: '' }, approvalLabel: label, approvalSubmitting: false, approvalDenyRule: '', approvalDenyFamily: '', approvalDenyDetail: '',
  approvalDenyCommand: '', approvalNotice: null, approvalNoticeKind: 'status', handleApprovalAction: () => {}, setApprovalNotice: () => {},
}) as unknown as Approval
const panel = { stopping: false, cardsOpen: () => true } as unknown as DesktopAgentPanel
const FACE = '[data-desktop-agent-face]'
const noAct = () => null
const noActs = {}
/** The panel's one face with *children* on it. */
function Panel({ children, away = false, growing = false }: { children: ReactNode; away?: boolean; growing?: boolean }) {
  useFirstClick(noAct, noActs)
  return <div {...(away ? { [AWAY_ATTR]: '' } : {})} {...{ [MOVING_ATTR]: String(growing) }}><div data-desktop-agent-face="">{children}</div></div>
}
const cards: [string, (id: string, words: string) => ReactNode, string][] = [
  ['an approval', (id, words) => <ApprovalCard key={id} approval={approval(words)} panel={panel} />, 'Allow'],
  ['a question', (id, words) => <CompactQuestionCard key={id} questions={[{ question: words, options: [{ label: 'Groceries' }] }]} askId={id} onSubmit={() => {}} />, 'Groceries'],
]

beforeEach(() => {
  vi.useFakeTimers()
  vi.setSystemTime(new Date('2026-01-01T00:00:00Z'))
  pointer = OFF
  says = async () => pointer
  moved = 0
  pressAgain.mockClear()
  window.desktopAgentAPI = {
    onFirstClick: (cb: typeof firstClick) => { firstClick = cb; return () => {} }, pressAgain, pointerAt: () => says(),
  } as unknown as typeof window.desktopAgentAPI
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
    const [left, top, right, bottom] = [100, 100 + moved, 200, (this.matches(FACE) ? 160 : 128) + moved]
    return { left, top, right, bottom, x: left, y: top, width: right - left, height: bottom - top, toJSON: () => ({}) } as DOMRect
  })
})
afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
  delete window.desktopAgentAPI
  delete (document as { elementFromPoint?: unknown }).elementFromPoint
})

/** The pointer goes to *at*, as the page hears of it. */
async function go(at: At) {
  pointer = at
  const face = document.querySelector(FACE) as Element
  const on = at === ON ? face.firstElementChild ?? face : at === BELOW ? face : document.body
  await act(async () => { on.dispatchEvent(new MouseEvent('pointermove', { bubbles: true, clientX: at.x, clientY: at.y })) })
}
const wait = (ms: number) => act(async () => { vi.advanceTimersByTime(ms) })
const named = (name: string) => {
  const button = [...document.querySelectorAll('button')].find(b => b.textContent === name || b.getAttribute('aria-label') === name)
  if (!button) throw new Error(`no ${name} in ${document.body.textContent}`)
  return button
}
/** Whether the first click, on the button *name* or on *el*, does what any click does. The page
 *  hears of it *late* by so many ms. */
async function counts(name: string, el?: Element, late = 0) {
  const on = el ?? named(name)
  document.elementFromPoint = () => on
  const before = pressAgain.mock.calls.length
  await act(async () => { firstClick({ down: true, ...ON, when: Date.now() - late }) })
  await act(async () => { firstClick({ down: false, ...ON, when: Date.now() }) })
  return pressAgain.mock.calls.length > before
}

describe.each(cards)('the first click on %s', (_what, card, button) => {
  const shown = async (words = 'Type milk in Notes', id = 'one') => {
    const view = render(<Panel>{card(id, words)}</Panel>)
    await act(async () => {})
    return { ...view, show: async (next: ReactNode) => { view.rerender(next); await act(async () => {}) } }
  }

  it('counts once the card was in sight for more than a second and the pointer came onto it since', async () => {
    await shown()
    await go(ON)
    await wait(IN_SIGHT_MS)
    expect(await counts(button)).toBe(false)
    await wait(1)
    expect(await counts(button)).toBe(true)
  })

  it('counts from the press itself, however late the page hears of it', async () => {
    await shown()
    await go(ON)
    await wait(IN_SIGHT_MS + 50)
    expect(await counts(button, undefined, 50)).toBe(false)
    expect(await counts(button, undefined, 49)).toBe(true)
  })

  it('counts for a pointer that came late, too', async () => {
    await shown()
    await wait(5 * IN_SIGHT_MS)
    await go(ON)
    expect(await counts(button)).toBe(true)
  })

  it('counts for a pointer that came from another row of the panel', async () => {
    pointer = BELOW
    await shown()
    await go(ON)
    await wait(IN_SIGHT_MS + 1)
    expect(await counts(button)).toBe(true)
  })

  it('never counts for a pointer that was there as the card came, until it left and came back', async () => {
    pointer = ON
    await shown()
    await wait(5 * IN_SIGHT_MS)
    await go(ON)
    expect(await counts(button)).toBe(false)
    await go(OFF)
    await go(ON)
    expect(await counts(button)).toBe(true)
  })

  it.each<[string, (show: (next: ReactNode) => Promise<void>) => Promise<void>]>([
    ['another card took its place', show => show(<Panel>{card('two', 'Type milk in Notes')}</Panel>)],
    ['its words changed', show => show(<Panel>{card('one', 'Delete the note')}</Panel>)],
    ['it moved', async () => { moved = 4; await act(async () => { window.dispatchEvent(new Event('resize')) }) }],
    ['it moved with no word of it', async () => { moved = 4 }],
    ['what it holds was scrolled', async () => {
      const parent = named(button).parentElement as HTMLElement
      parent.scrollTop = 40
      await act(async () => { parent.dispatchEvent(new Event('scroll')) })
    }],
    ['the panel went out of sight and came back', async show => {
      await show(<Panel away>{card('one', 'Type milk in Notes')}</Panel>)
      await wait(IN_SIGHT_MS)
      await show(<Panel>{card('one', 'Type milk in Notes')}</Panel>)
    }],
  ])('starts over under the pointer once %s', async (_change, change) => {
    const { show } = await shown()
    await go(ON)
    await wait(2 * IN_SIGHT_MS)
    await change(show)
    expect(await counts(button)).toBe(false)
    await wait(5 * IN_SIGHT_MS)
    await go(ON)
    expect(await counts(button)).toBe(false)
    await go(OFF)
    await go(ON)
    expect(await counts(button)).toBe(true)
  })

  // The card comes lower by so many px than where the panel, once grown, holds it.
  it.each<[string, number, At, At | null, boolean]>([
    ['went to it from beside it', 34, OFF, ON, true],
    ['went to one that keeps its place', 0, OFF, ON, true],
    ['rested where it grew to', 34, { x: 150, y: 104 }, null, false],
    ['came to rest where it grew to', 34, OFF, { x: 150, y: 104 }, false],
  ])('while the panel grew to it, a pointer that %s: the second runs from the end of that', async (_how, lower, from, to, takes) => {
    moved = lower
    pointer = from
    const { show } = await shown()
    await show(<Panel growing>{card('one', 'Type milk in Notes')}</Panel>)
    if (to) await go(to)
    await wait(300)
    moved = 0
    await show(<Panel>{card('one', 'Type milk in Notes')}</Panel>)
    await wait(IN_SIGHT_MS)
    expect(await counts(button)).toBe(false)
    await wait(1)
    expect(await counts(button)).toBe(takes)
  })

  it('a scroll before the card stood still puts a choice under the pointer all the same', async () => {
    await shown()
    await go(ON)
    const parent = named(button).parentElement as HTMLElement
    parent.scrollTop = 40
    await act(async () => { parent.dispatchEvent(new Event('scroll')) })
    await wait(5 * IN_SIGHT_MS)
    expect(await counts(button)).toBe(false)
  })

  it.each<[string, () => void]>([
    ['cannot say where the pointer is', () => { says = async () => null }],
    ['does not answer', () => { says = () => new Promise(() => {}) }],
    ['fails to say it', () => { says = async () => { throw new Error('gone') } }],
    ['is from before it says it', () => { delete window.desktopAgentAPI?.pointerAt }],
  ])('only brings the keys when the app %s', async (_app, set) => {
    set()
    await shown()
    await go(ON)
    await wait(5 * IN_SIGHT_MS)
    expect(await counts(button)).toBe(false)
  })

  it('only brings the keys beside the card', async () => {
    await shown()
    await go(ON)
    await wait(5 * IN_SIGHT_MS)
    expect(await counts(button, document.querySelector(FACE) as Element)).toBe(false)
  })
})

it('a card that went and came back under the pointer is one that came', async () => {
  const pointerAt = () => says()
  const Card = ({ on }: { on: boolean }) => {
    const arm = usePressArm(0, pointerAt)
    return <Panel>{on && <div ref={arm.ref}>Allow</div>}</Panel>
  }
  const view = render(<Card on />)
  await go(ON)
  await wait(IN_SIGHT_MS + 1)
  document.elementFromPoint = () => document.querySelector(FACE)?.firstElementChild ?? null
  expect(firstClickCounts(ON.x, ON.y, Date.now())).toBe(true)
  view.rerender(<Card on={false} />)
  expect(firstClickCounts(ON.x, ON.y, Date.now())).toBe(false)
  view.rerender(<Card on />)
  await wait(IN_SIGHT_MS + 1)
  expect(firstClickCounts(ON.x, ON.y, Date.now())).toBe(false)
})

it('the first click on the permissions card only brings the keys', async () => {
  window.computerUseGrantAPI = {
    state: async () => ({ accessibility: 'missing', screen_recording: 'missing' }), ask: async () => 'asked', onChanged: () => () => {},
  } as unknown as typeof window.computerUseGrantAPI
  renderWithProviders(<Panel><PermissionsCard /></Panel>)
  await act(async () => {})
  await go(ON)
  await wait(5 * IN_SIGHT_MS)
  const allow = document.querySelector('[data-testid="permissions-allow-accessibility"]')
  expect(allow).not.toBeNull()
  expect(await counts('Allow', allow as Element)).toBe(false)
  delete window.computerUseGrantAPI
})
