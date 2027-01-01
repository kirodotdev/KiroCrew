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
import { createElement, type ReactNode } from 'react'
import { ARM_MS, AWAY_ATTR, IN_SIGHT_MS, firstClickCounts, MOVING_ATTR, usePressArm } from '../components/pressArm'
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
/** How tall the panel's face is, and the card on it. */
let faceHeight = 60
let cardHeight = 28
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
/** Each card, with an answer that waits for nothing last. */
const cards: [string, (id: string, words: string) => ReactNode, string, string][] = [
  ['an approval', (id, words) => <ApprovalCard key={id} approval={approval(words)} panel={panel} />, 'Allow', 'Deny'],
  ['a question', (id, words) => <CompactQuestionCard key={id} questions={[{ question: words, options: [{ label: 'Groceries' }] }]} askId={id} onSubmit={() => {}} />, 'Groceries', 'Groceries'],
]

beforeEach(() => {
  vi.useFakeTimers()
  vi.setSystemTime(new Date('2026-01-01T00:00:00Z'))
  pointer = OFF
  says = async () => pointer
  moved = 0
  faceHeight = 60
  cardHeight = 28
  pressAgain.mockReset().mockResolvedValue(true)
  window.desktopAgentAPI = {
    onFirstClick: (cb: typeof firstClick) => { firstClick = cb; return () => {} }, pressAgain, pointerAt: () => says(),
  } as unknown as typeof window.desktopAgentAPI
  vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) {
    const [left, top, right, bottom] = [100, 100 + moved, 200, 100 + (this.matches(FACE) ? faceHeight : this.matches(`${FACE} > *`) ? cardHeight : 28) + moved]
    return { left, top, right, bottom, x: left, y: top, width: right - left, height: bottom - top, toJSON: () => ({}) } as DOMRect
  })
  vi.spyOn(HTMLElement.prototype, 'offsetWidth', 'get').mockReturnValue(100)
  vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockReturnValue(28)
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

const PRESS = ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click']
/** A click on *el*, and how many of its events that hears. */
async function click(el: Element, at: At) {
  document.elementFromPoint = () => el
  const heard = vi.fn()
  for (const type of PRESS) el.addEventListener(type, heard, { once: true })
  await act(async () => { for (const type of PRESS) el.dispatchEvent(new MouseEvent(type, { bubbles: true, detail: 1, clientX: at.x, clientY: at.y })) })
  return heard.mock.calls.length
}

describe.each(cards)('the first click on %s', (_what, card, button, atOnce) => {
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
    ['the window moved with it', async () => { vi.spyOn(window, 'screenY', 'get').mockReturnValue(40) }],
    ['it alone grew', async () => { cardHeight = 36 }],
    ['less of it was in sight', async () => { faceHeight = 14 }],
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
  it.each<[string, number, At, At | null, At | null, boolean]>([
    ['went to it once that was over', 34, OFF, null, ON, true],
    ['went to it once that was over, though it kept its place', 0, OFF, null, ON, true],
    ['went to it before that was over', 10, OFF, ON, null, false],
    ['went to it before that was over, once it stood in its place', 0, OFF, ON, null, true],
    ['rested where it grew to', 34, { x: 150, y: 104 }, null, null, false],
    ['came to rest where it grew to', 34, OFF, { x: 150, y: 104 }, null, false],
  ])('while the panel grew to it, a pointer that %s: the second runs from the end of that', async (_how, lower, from, meanwhile, after, takes) => {
    moved = lower
    pointer = from
    const { show } = await shown()
    await show(<Panel growing>{card('one', 'Type milk in Notes')}</Panel>)
    if (meanwhile) await go(meanwhile)
    await wait(300)
    moved = 0
    await show(<Panel>{card('one', 'Type milk in Notes')}</Panel>)
    if (after) await go(after)
    await wait(IN_SIGHT_MS)
    expect(await counts(button)).toBe(false)
    await wait(1)
    expect(await counts(button)).toBe(takes)
    await go(OFF)
    await go(ON)
    expect(await counts(button)).toBe(true)
  })

  it('while the panel grew, a pointer that stopped where the card then slid to does not count, though the page heard nothing of it', async () => {
    moved = 34
    const { show } = await shown()
    await show(<Panel growing>{card('one', 'Type milk in Notes')}</Panel>)
    pointer = { x: 150, y: 104 }
    moved = 0
    await show(<Panel>{card('one', 'Type milk in Notes')}</Panel>)
    await wait(5 * IN_SIGHT_MS)
    expect(await counts(button)).toBe(false)
  })

  it.each<[string, number, At, At]>([
    ['was off it then and is on it now', 34, OFF, { x: 150, y: 104 }],
    ['was on it then, where it is no more, and never left it', 10, { x: 150, y: 137 }, ON],
  ])('what the app says late of a pointer that %s is of the card before it moved', async (_how, lower, then, now) => {
    moved = lower
    let late = () => {}
    says = () => new Promise(resolve => { late = () => resolve(then) })
    const { show } = await shown()
    await show(<Panel growing>{card('one', 'Type milk in Notes')}</Panel>)
    says = async () => pointer
    pointer = now
    moved = 0
    await show(<Panel>{card('one', 'Type milk in Notes')}</Panel>)
    await wait(ARM_MS)
    await act(async () => { late() })
    await wait(5 * IN_SIGHT_MS)
    expect(await counts(button)).toBe(false)
    await go(OFF)
    await go(ON)
    expect(await counts(button)).toBe(true)
  })

  it('a row that went from under the card starts the second over and leaves the pointer on it', async () => {
    await shown()
    await go(ON)
    await wait(2 * IN_SIGHT_MS)
    faceHeight = 40
    await act(async () => { window.dispatchEvent(new Event('resize')) })
    await wait(IN_SIGHT_MS)
    expect(await counts(button)).toBe(false)
    await wait(1)
    expect(await counts(button)).toBe(true)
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

  const other = <Panel>{card('two', 'Type milk in Notes')}</Panel>
  it.each<[string, boolean, (show: (next: ReactNode) => Promise<void>) => Promise<void>, number]>([
    ['whose card is there still', true, async () => {}, PRESS.length],
    ['whose card gave its place to another', true, show => show(other), 0],
    ['that another press of the person came before', true, () => click(document.body, OFF), 0],
    ['of the person, once the app sent none', false, show => show(other), PRESS.length],
  ])('the next click there, one %s', async (_whose, sends, meanwhile, takes) => {
    pressAgain.mockResolvedValueOnce(sends)
    const { show } = await shown()
    await go(ON)
    await wait(IN_SIGHT_MS + 1)
    expect(await counts(atOnce)).toBe(true)
    await meanwhile(show)
    expect(await click(named(atOnce), ON)).toBe(takes)
    expect(await click(named(atOnce), ON)).toBe(PRESS.length)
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

it.each(['summary', 'p'])('the click the app sends is not for a <%s> that took the place of the one it was for', async tag => {
  const pointerAt = () => says()
  const Card = ({ line }: { line: string }) => {
    const arm = usePressArm(0, pointerAt)
    return <Panel><div ref={arm.ref}><div key={line}>{createElement(tag, null, 'Details')}</div></div></Panel>
  }
  const view = render(<Card line="one" />)
  await go(ON)
  await wait(IN_SIGHT_MS + 1)
  const on = () => document.querySelector(tag) as Element
  expect(await counts('Details', on())).toBe(true)
  view.rerender(<Card line="two" />)
  expect(await click(on(), ON)).toBe(0)
  const keyed = vi.fn()
  on().addEventListener('click', keyed, { once: true })
  await act(async () => { on().dispatchEvent(new MouseEvent('click', { bubbles: true })) })
  expect(keyed).toHaveBeenCalledOnce()
  expect(await counts('Details', on())).toBe(true)
  expect(await click(on(), ON)).toBe(PRESS.length)
})

it('the click the app sends is not for the Details that scrolled to where the words of its warning were', async () => {
  const pointerAt = () => says()
  const Card = () => {
    const arm = usePressArm(0, pointerAt)
    return <Panel><div ref={arm.ref}><div role="alert"><p>A rule says no</p><details><summary>Details</summary></details></div></div></Panel>
  }
  render(<Card />)
  await go(ON)
  await wait(IN_SIGHT_MS + 1)
  expect(await counts('the words', document.querySelector('p') as Element)).toBe(true)
  expect(await click(document.querySelector('summary') as Element, ON)).toBe(0)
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
