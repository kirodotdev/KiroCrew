/**
 * The chat page on a chat far longer than what is loaded, driven as a reader drives
 * it. What is real here and what is a stand-in: `chatPageFlowSetup.tsx`. Each test
 * takes tens of moves, seconds of work on a loaded machine, so each one has more time
 * than the suite's default.
 */
import { endFlowPage, openChat, SHORT, SLOT, startFlowPage } from './chatPageFlowSetup'
import { act, fireEvent, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it } from 'vitest'

import { loadScrollAnchor, saveScrollAnchor } from '../hooks/virtualizer/ScrollAnchorCache'
import { i18nT } from '../i18n/t'
import { requestMessageJump } from '../lib/pendingMessageJump'
import { stepTurn } from '../pages/chat/turnStep'
import { drawnMessages, switchSlot } from '../store/chatSlice'
import type { ChatMessage } from '../types'
import { savedRow } from './fakeTranscriptServer'

type Page = Awaited<ReturnType<typeof openChat>>
type Role = ChatMessage['role']

beforeEach(startFlowPage)
afterEach(endFlowPage)

const SLOW = { timeout: 60_000 }
/** A turn is a prompt, five tool steps and a reply. The steps fold into the reply's block. */
const TURN = 7
const shortTurns = (i: number): Role => (i % TURN === 0 ? 'user' : i % TURN === TURN - 1 ? 'assistant' : 'tool')
/** As above, but one turn goes from row `a` to row `b`: a prompt, then replies and steps by turns. */
const oneLongTurn = (a: number, b: number) => (i: number): Role =>
  i < a || i > b ? shortTurns(i) : i === a ? 'user' : (i - a) % 2 ? 'assistant' : 'tool'

/** A chat of `count` rows, `roleOf` saying what each one is. */
function chatOf(count: number, roleOf: (i: number) => Role = shortTurns) {
  const row = (i: number) => savedRow(i, { role: roleOf(i) })
  /** The rows `from` to `to` that show a bubble. */
  const bubbles = (from: number, to: number) => Array.from({ length: to - from + 1 }, (_, n) => from + n).filter(i => roleOf(i) !== 'tool')
  return {
    rows: Array.from({ length: count }, (_, i) => row(i)),
    row, bubbles,
    arrive: (t: Page) => t.arrive(row(t.server.rows.length)),
    /** The bubbles drawn are a run of the chat: none left out, none twice, in order. */
    expectOneRun: (t: Page) => expect(t.drawn()).toEqual(bubbles(t.drawn()[0], t.drawn().at(-1)!)),
    expectToEnd: (t: Page) => expect(t.drawn().at(-1)).toBe(bubbles(0, t.server.rows.length - 1).at(-1)),
  }
}

/** One move of the wheel: what it brings on screen stays where it is while pages land.
 *  A move up can end with room above the first loaded row, which older rows then fill. */
async function readOn(t: Page, px: number, ms: number, during = () => {}) {
  t.scrollBy(px)
  const onScreen = t.screen()
  during()
  await t.settle(ms)
  expect(t.screen().slice(px < 0 ? -onScreen.length : 0)).toEqual(onScreen)
}

/** Moves the wheel until `done`, at most `atMost` times. */
async function until(done: () => boolean, atMost: number, move: () => void | Promise<void>) {
  for (let moves = 0; !done(); moves++) {
    expect(moves).toBeLessThan(atMost)
    await move()
  }
}

const row = (t: Page, i: number) => t.screen().find(b => b.row === i)
/** The rows of the list on screen, by their ids. A reply that streams has none. */
const ids = (t: Page) => drawnMessages(t.store.getState().chat).map(m => m.meta?.mid ?? m.role)
/** The rows that were asked for by their id. */
const arounds = (t: Page) => t.server.reads.flatMap(q => q.get('around') ?? [])
/** Goes to a message of the long chat, as a hit of Search all chats does. */
const goToHit = (i: number) => act(() => requestMessageJump({ slotKey: SLOT, ts: savedRow(i).ts ?? '', mid: `m-${i}` }))
/** Opens a chat on the page, as a click on its row in the list does. */
async function goTo(t: Page, key: string) {
  act(() => { void t.store.dispatch(switchSlot({ key, gesture: true })) })
  await t.settle()
}

describe('a link to a message far above the loaded rows', () => {
  const COUNT = 650
  const TARGET = 301
  const chat = chatOf(COUNT)
  const openedBy = ['limit=100', `around=m-${TARGET}&around_ts=${encodeURIComponent(String(chat.row(TARGET).ts))}&limit=200`]
  const openLink = () => openChat(chat.rows, { link: chat.row(TARGET) })

  it('opens with one request, and reads down to the live end while rows arrive', SLOW, async () => {
    const t = await openLink()
    await t.settle()
    expect(t.server.reads.map(String)).toEqual(openedBy)
    expect(row(t, TARGET)).toBeDefined()

    const seen = new Set(t.drawn())
    const first = Math.min(...seen)
    let joins = 0
    await until(() => !t.inHistory() && t.below() <= 1, 40, async () => {
      const inHistory = t.inHistory()
      chat.arrive(t)
      await readOn(t, 900, 600)
      chat.expectOneRun(t)
      for (const i of t.drawn()) seen.add(i)
      if (inHistory && !t.inHistory()) joins += 1
    })

    expect(joins).toBe(1)
    expect([...seen].sort((a, b) => a - b)).toEqual(chat.bubbles(first, t.server.rows.length - 1))
    // Read down to the live rows in pages of a hundred, and the live rows once.
    expect(t.server.reads.slice(2).map(String)).toEqual(['limit=101&before=501', 'limit=101&before=601'])

    // At the live end the list follows what arrives.
    for (let i = 0; i < TURN; i++) chat.arrive(t)
    await t.settle()
    expect(t.below()).toBeLessThanOrEqual(1)
    chat.expectToEnd(t)
  })

  it('reads up from the message: older rows land above the reader and move nothing', SLOW, async () => {
    const t = await openLink()
    await t.settle(6000)
    await until(() => Math.min(...t.drawn()) <= 190, 20, async () => {
      chat.arrive(t)
      await readOn(t, -900, 1600)
      chat.expectOneRun(t)
    })
    expect(t.inHistory()).toBe(true)
    expect(t.server.reads.slice(2).map(String)).toEqual(['limit=101&before=202'])
  })

  it('at the foot of the window the wait shows, then a failed read, and neither moves a row; Retry reads on, and jump-to-latest goes to the live end', SLOW, async () => {
    const t = await openLink()
    await t.settle()
    /** What the line below the rows shows: queries by role leave out what is there unseen. */
    const line = () => {
      const { queryByRole } = within(t.view.getByTestId('below-old-rows'))
      return {
        wait: queryByRole('status')?.getAttribute('aria-label'),
        failure: queryByRole('alert')?.textContent,
        retry: queryByRole('button', { name: i18nT('pages.chat.earlierMessagesBar.retry') }),
      }
    }
    const nothing = { wait: undefined, failure: undefined, retry: null }
    expect(line()).toEqual(nothing)
    // Unseen, not gone: the bar keeps its height in the line.
    expect(t.view.getByTestId('load-newer-messages').closest('.invisible')).not.toBeNull()
    chat.arrive(t)
    // Nothing answers, so the foot of these rows stays the end of what there is to scroll.
    t.hold()
    await until(() => t.below() <= 0, 20, () => t.scrollBy(900))
    await t.settle()
    expect(t.below()).toBe(0)
    expect(t.inHistory()).toBe(true)
    expect(t.view.getByTestId('jump-to-bottom')).toBeDefined()
    const foot = t.screen()
    const expectSameFoot = () => {
      expect(t.screen()).toEqual(foot)
      expect(t.below()).toBeCloseTo(0)
    }
    expect(line()).toEqual({ ...nothing, wait: i18nT('pages.chatPage.loading') })
    t.server.failWith = 503
    t.answer()
    await t.settle()
    const failed = line()
    const retry = failed.retry!
    expect(failed.wait).toBeUndefined()
    expect(failed.failure).toContain(i18nT('pages.chat.earlierMessagesBar.load_newer_failed'))
    expectSameFoot()
    t.server.failWith = null
    t.hold()
    retry.focus()
    fireEvent.click(retry)
    await t.settle()
    expect(retry.getAttribute('aria-busy')).toBe('true')
    expect(line()).toEqual(failed)
    expectSameFoot()
    t.answer()
    await t.settle()
    expect(line()).toEqual(nothing)
    expect(document.activeElement).toBe(t.scroller())
    expect(t.screen().slice(0, foot.length)).toEqual(foot)
    expect(t.below()).toBeGreaterThan(0)

    fireEvent.click(t.view.getByTestId('jump-to-bottom'))
    await t.settle()
    expect(t.inHistory()).toBe(false)
    expect(t.below()).toBeLessThanOrEqual(1)
    chat.expectToEnd(t)
    chat.expectOneRun(t)
    for (const id of ['jump-to-bottom', 'below-old-rows']) expect(t.view.queryByTestId(id)).toBeNull()
  })
})

describe('two old messages with one id', () => {
  const [FIRST, SECOND] = [119, 161]
  const rows = chatOf(650).rows.map((m, i) => (i === FIRST || i === SECOND ? { ...m, meta: { mid: 'one' } } : m))

  it.each([['first', FIRST], ['second', SECOND]])('a link to the %s opens at it', SLOW, async (_which, asked) => {
    const t = await openChat(rows, { link: rows[asked] })
    await t.settle(3000)
    expect(row(t, asked)).toBeDefined()
  })
})

describe('a reader of old rows who goes away and comes back', () => {
  const chat = chatOf(650)
  /** A reader at a row far above the live ones. */
  const reader = async () => {
    const t = await openChat(chat.rows, { link: chat.row(301) })
    await t.settle()
    return t
  }
  const visitAnotherChat = async (t: Page) => {
    await goTo(t, SHORT)
    await goTo(t, SLOT)
  }

  it.each([
    ['another chat', visitAnotherChat],
    ['another page', (t: Page) => t.visitAnotherPage()],
  ])('from %s: is at the row they read, with one request', SLOW, async (_where, visit) => {
    const t = await reader()
    t.scrollBy(430)
    await t.settle()
    t.scrollBy(300)
    const onScreen = t.screen()
    t.server.reads.length = 0
    fireEvent.pointerDown(document.body)
    await visit(t)
    await t.settle()
    expect(t.inHistory()).toBe(true)
    expect(t.screen()).toEqual(onScreen)
    expect(arounds(t)).toHaveLength(1)
  })

  it('picks the chat that is open again: stays at the row, and the live end behind it is whole', SLOW, async () => {
    const t = await reader()
    const place = t.screen()
    chat.arrive(t)
    await goTo(t, SLOT)
    expect(t.screen()).toEqual(place)
    fireEvent.click(t.view.getByTestId('jump-to-bottom'))
    await t.settle()
    chat.expectOneRun(t)
    chat.expectToEnd(t)
  })

  it('from a recent message they went to from there: is at that message', SLOW, async () => {
    const t = await reader()
    goToHit(588)
    await t.settle(6000)
    const onScreen = t.screen()
    expect(onScreen.some(b => b.row === 588)).toBe(true)
    await visitAnotherChat(t)
    await t.settle(3000)
    expect(t.screen()).toEqual(onScreen)
  })

  it('goes to the live end for good when they ask for it while a jump is on its way', SLOW, async () => {
    const t = await reader()
    t.hold()
    goToHit(126)
    await t.settle()
    fireEvent.click(t.view.getByTestId('jump-to-bottom'))
    t.answer()
    await t.settle(3000)
    // The next message would ask for it again if it still waited.
    chat.arrive(t)
    await t.settle()
    expect(t.inHistory()).toBe(false)
    chat.expectToEnd(t)
    expect(arounds(t)).toEqual(['m-301', 'm-126'])
  })

  it('keeps the place they had until a jump on its way has landed', SLOW, async () => {
    const t = await reader()
    const had = loadScrollAnchor(SLOT)
    expect(had?.row).toBeDefined()
    t.hold()
    goToHit(126)
    // Too little to end the jump, and enough to move the place.
    t.scrollBy(20)
    await t.settle()
    expect(loadScrollAnchor(SLOT)).toEqual(had)
    t.answer()
    await t.settle()
    expect(row(t, 126)).toBeDefined()
    expect(loadScrollAnchor(SLOT)?.row?.mid).not.toBe(had?.row?.mid)
  })
})

describe('a chat that was left at old rows', () => {
  const chat = chatOf(651)
  beforeEach(() => saveScrollAnchor(SLOT, { key: 'left-at', top: -30, row: { ts: chat.row(301).ts, mid: 'm-301' } }))

  describe.each([
    ['an old message', 126, ['m-126']],
    ['a loaded message', 588, []],
  ])('opens at %s it is asked for, not at the place', (_which, asked, reads) => {
    it('by a link', SLOW, async () => {
      const t = await openChat(chat.rows, { link: chat.row(asked), hold: () => true })
      await t.answerAsBrowser()
      await t.settle(3000)
      expect(row(t, asked)).toBeDefined()
      expect(arounds(t)).toEqual(reads)
    })

    it('by a hit of Search all chats, once the chat is open', SLOW, async () => {
      const t = await openChat(chat.rows, { hold: () => true })
      goToHit(asked)
      await t.answerAsBrowser()
      await t.settle(3000)
      expect(row(t, asked)).toBeDefined()
    })

    it('by a hit that is taken in another chat', SLOW, async () => {
      const t = await openChat(chat.rows)
      await goTo(t, SHORT)
      goToHit(asked)
      t.server.reads.length = 0
      await goTo(t, SLOT)
      await t.settle(3000)
      expect(row(t, asked)).toBeDefined()
      expect(arounds(t)).toEqual(reads)
    })
  })

  it.each([
    ['a send', 651, (t: Page) => t.press(c => c.onFollowUpSend('row 651')), 0],
    ['Continue', 650, (t: Page) => t.press(c => c.onContinue()), 1500],
    ['the End key', 650, (t: Page) => { fireEvent.keyDown(t.scroller(), { key: 'End' }) }, 1500],
    ['a step to the turn above', 630, () => { act(() => { stepTurn(-1) }) }, 1500],
  ])('%s before the place shows goes first', SLOW, async (_what, stands, move, after) => {
    const t = await openChat(chat.rows, { hold: q => q.has('around') })
    await t.settle(after)
    await move(t)
    await t.settle(3000)
    t.answer()
    await t.settle(3000)
    expect(t.inHistory()).toBe(false)
    expect(row(t, stands)).toBeDefined()
    expect(loadScrollAnchor(SLOT)?.row).toBeUndefined()
  })
})

describe('a chat that went back to an older message, on another device, under the window', () => {
  /** The first row that is gone. Rows from `OTHER` on are in the place of those it had. */
  const CUT = 378
  const OTHER = 1000
  const chat = chatOf(650)

  it('opens the rows again at the row on screen', SLOW, async () => {
    const t = await openChat(chat.rows, { link: chat.row(301) })
    await t.settle()
    t.server.rewindTo(CUT)
    t.server.append(...Array.from({ length: 300 }, (_, n) => savedRow(OTHER + n, { role: shortTurns(n) })))

    await until(() => ids(t).includes(`m-${OTHER}`), 10, () => readOn(t, 300, 600))
    expect(t.inHistory()).toBe(true)
    const first = Number(ids(t)[0].slice(2))
    expect(ids(t)).toEqual(ids(t).map((_, i) => `m-${first + i < CUT ? first + i : OTHER + first + i - CUT}`))
  })
})

describe('the live list takes over while a reply streams', () => {
  /** A reader at the row `from` of a chat whose next row is the reply that streams. `write`
   *  adds text to it; the first piece is the one that names its row. */
  const openWhileItStreams = async (chat: ReturnType<typeof chatOf>, from: number, counted = false) => {
    const reply = chat.rows.length
    const t = await openChat(chat.rows, { link: chat.row(from), running: true })
    t.server.streaming = counted ? `row ${reply}` : null
    const write = () => t.write(t.store.getState().chat.messages.at(-1)?.role === 'streaming' ? ' and on' : `row ${reply}`)
    write()
    await t.settle()
    expect(t.inHistory()).toBe(true)
    return { t, reply, write }
  }
  /** The prompt of the reply and its five tool steps are saved. */
  const shortTurn = chatOf(602)

  it.each([
    ['the server counts the reply', shortTurn, 378, true],
    ['the server does not count the reply yet', shortTurn, 378, false],
    ['its turn began above the live rows', chatOf(703, oneLongTurn(150, 703)), 301, false],
  ])('above the reader nothing moves, and the reply is last, when %s', SLOW, async (_when, chat, from, counted) => {
    const { t, reply, write } = await openWhileItStreams(chat, from, counted)
    let joins = 0
    await until(() => row(t, reply) !== undefined, 40, async () => {
      const inHistory = t.inHistory()
      write()
      await readOn(t, 700, 600, write)
      chat.expectOneRun(t)
      if (!inHistory || t.inHistory()) return
      joins += 1
      expect(ids(t).slice(-2)).toEqual([`m-${reply - 1}`, 'streaming'])
    })
    expect(joins).toBe(1)

    // At the live end the list follows the reply.
    await until(() => t.below() <= 1, 5, async () => { t.scrollBy(700); await t.settle() })
    write()
    await t.settle()
    expect(t.below()).toBeLessThanOrEqual(1)
    expect(t.drawn().at(-1)).toBe(reply)
  })

  it.each([
    ['a turn that is over', shortTurn, 378, 476],
    ['the turn that runs', chatOf(603, oneLongTurn(350, 603)), 217, 350],
  ])('a reader at the foot of the rows, which shows the prompt of %s, stays at the row they read', SLOW, async (_which, chat, from, prompt) => {
    const { t, write } = await openWhileItStreams(chat, from)
    await until(() => ids(t).includes('m-400'), 20, async () => { t.scrollBy(300); await t.settle(300) })
    // The next page reaches the live rows.
    t.hold()
    await until(() => t.below() <= 0, 20, () => t.scrollBy(900))
    await t.settle()
    const onScreen = t.screen()
    expect(onScreen.at(-1)?.row).toBe(prompt)
    write()
    t.answer()
    await t.settle()
    expect(t.inHistory()).toBe(false)
    chat.expectOneRun(t)
    expect(t.screen().slice(0, onScreen.length)).toEqual(onScreen)
    // The reply goes on below, and the reader is not taken along.
    write()
    await t.settle()
    expect(t.screen().slice(0, onScreen.length)).toEqual(onScreen)
  })
})

describe('a window inside one turn that is longer than it', () => {
  const TARGET = 301
  const finished = chatOf(700, oneLongTurn(150, 459))

  it('reads down through the end of the turn and on into the live rows', SLOW, async () => {
    const t = await openChat(finished.rows, { link: finished.row(TARGET) })
    await t.settle()
    expect(row(t, TARGET)).toBeDefined()
    await until(() => !t.inHistory() && t.screen().every(b => b.row > 459), 20, async () => {
      await readOn(t, 900, 600)
      finished.expectOneRun(t)
    })
  })

  it('reads up through the prompt of the turn', SLOW, async () => {
    const t = await openChat(finished.rows, { link: finished.row(TARGET) })
    await t.settle(6000)
    await until(() => t.screen().some(b => b.row < 150), 20, async () => {
      await readOn(t, -900, 1600)
      finished.expectOneRun(t)
    })
    expect(t.inHistory()).toBe(true)
  })

  it('a message stays in view when it is the last reply loaded of its turn', SLOW, async () => {
    // The turn replies at the target, and then only in the page below the window.
    const chat = chatOf(700, i => (i > 150 && i < 421 && i !== TARGET ? 'tool' : finished.row(i).role))
    // The page lands when the link's highlight, which holds the turn open, is over.
    const t = await openChat(chat.rows, { link: chat.row(TARGET), hold: q => q.has('before') })
    await t.settle(6000)
    const read = row(t, TARGET)
    expect(read).toBeDefined()
    t.answer()
    await t.settle()
    expect(ids(t)).toContain('m-459')
    expect(row(t, TARGET)).toEqual(read)
  })
})
