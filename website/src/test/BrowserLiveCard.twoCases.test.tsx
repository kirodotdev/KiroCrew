import { it, expect, beforeEach, afterEach, describe, vi } from 'vitest'
import { act, cleanup, render, screen, within } from '@testing-library/react'
import i18next from 'i18next'
import '../i18n/all'
import ChatMessageList from '../app-sdk/ChatMessageList'
import { CREWMATE_BROWSER_ROLE, crewmateLiveCardRenderers, filterCrewmateChatWithLiveCards } from '../components/chat/crewmateLiveCards'
import TurnBlock from '../pages/chat/TurnBlock'
import type { TurnItem } from '../pages/chat/types'
import { browserLiveStore } from '../hooks/useBrowserLive'
import type { ChatMessage } from '../types'

// The app loads the live cards on first use (lazyLiveCards.tsx); these specs read the loaded card.
vi.mock('../pages/chat/lazyLiveCards', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../pages/chat/lazyLiveCards')>()),
  BrowserLiveCard: (await import('../pages/chat/BrowserLiveCard')).default,
  ComputerUseLiveCard: (await import('../pages/chat/ComputerUseLiveCard')).default,
}))

/** The two ways a card was tied to the wrong browsing: a turn that was cut and goes on,
 *  and a new turn that took the record of the turn before it. */

const S = 'slot:abc'
const NOW = Date.parse('2026-12-31T12:00:00Z')
const CUT_AT = NOW - 60_000
const ev = (turn_id: string, over = {}) => ({ session_key: S, turn_id, state: 'live', url: 'https://example.com/', steps: [], ...over })
const over = (from: number, to: number) => ({ state: 'done', turn_over: true, started_at_ms: from, ended_at_ms: to })
const msg = (role: string, at: number, meta: object): ChatMessage =>
  ({ role, content: role === 'tool' ? 'browser' : 'go on', cls: '', ts: String(at / 1000), meta: { ...meta } })
const call = (id: string, at: number) => msg('tool', at, { tool_call_id: id, tool_name: 'browser' })

const before = call('a', CUT_AT - 30_000)
const after = call('b', CUT_AT + 20_000)
const RECORD_1 = ev('before-the-cut', over(CUT_AT - 29_000, CUT_AT))
const RECORD_2 = ev('after-the-cut', { state: 'login_needed', url: 'https://example.com/sign-in', started_at_ms: CUT_AT + 21_000 })
const RECORD_2_OVER = { ...RECORD_2, ...over(CUT_AT + 21_000, NOW) }

const chat = (rows: ChatMessage[], running: boolean) => {
  const items: TurnItem[] = rows.map((m, idx) => ({ kind: 'single', idx, msg: m }))
  return <TurnBlock turn={{ kind: 'turn', items, complete: !running }} renderItem={() => null} browserLiveSessionKey={S} />
}
const botChat = (rows: ChatMessage[], running: boolean) =>
  <ChatMessageList messages={filterCrewmateChatWithLiveCards([{ role: 'user', content: 'Sign in', cls: '' }, ...rows])} running={running} renderers={crewmateLiveCardRenderers(S)} />

const newestCard = () => screen.getAllByTestId('browser-live-card').at(-1)!
const boundTo = (id: string) => browserLiveStore.resolveTurn(S, `call:${id}`, false, null)?.turnId

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(NOW)
  browserLiveStore.__resetForTests()
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(null)
})
afterEach(() => {
  cleanup()
  vi.useRealTimers()
  vi.restoreAllMocks()
})

describe.each([['an ordinary chat', chat], ['a Bot\'s chat', botChat]])('a turn that was cut and goes on, in %s', (_name, view) => {
  it.each(['recovery', 'user_replay'])('a %s row gives the card the record of the browser now', (injectKind) => {
    const rows = [before, msg('inject', CUT_AT + 5_000, { injectKind }), after]
    const { rerender } = render(view(rows.slice(0, 1), true))
    act(() => browserLiveStore.applyEvent({ ...RECORD_1, state: 'live', turn_over: false, ended_at_ms: 0 }))
    act(() => browserLiveStore.applyEvent(RECORD_1))
    // Before the next call the card stays on what it showed.
    rerender(view(rows.slice(0, 2), true))
    expect(newestCard()).toHaveAttribute('data-state', 'done')
    rerender(view(rows, true))
    act(() => browserLiveStore.applyEvent(RECORD_2))
    expect(newestCard()).toHaveAttribute('data-state', 'login_needed')
    expect(within(newestCard()).getByText(i18next.t('pages.chat.browserLiveCard.take_over_to_sign_in'))).toBeInTheDocument()
    expect(within(newestCard()).getAllByRole('button', { name: i18next.t('pages.chat.browserLiveCard.take_over') }).length).toBeGreaterThan(0)
    act(() => browserLiveStore.applyEvent(RECORD_2_OVER))
    rerender(view(rows, false))
    expect(newestCard()).toHaveAttribute('data-state', 'done')
    expect(boundTo('b')).toBe('after-the-cut')
  })

  it.each([['runs', RECORD_2, true, 'login_needed'], ['is over', RECORD_2_OVER, false, 'done']] as const)('shows it after a reload while the turn %s', (_when, record, running, state) => {
    browserLiveStore.applyEvent(record)
    render(view([before, msg('inject', CUT_AT + 5_000, { injectKind: 'recovery' }), after], running))
    expect(newestCard()).toHaveAttribute('data-state', state)
    expect(boundTo('b')).toBe('after-the-cut')
  })

  it('a turn that starts by itself, with no row above its first, has the record of its own browser', () => {
    const last = { ...before, meta: { ...before.meta, turn_end: true } }
    const { rerender } = render(view([last], true))
    act(() => browserLiveStore.applyEvent({ ...RECORD_1, state: 'live', turn_over: false, ended_at_ms: 0 }))
    act(() => browserLiveStore.applyEvent(RECORD_1))
    rerender(view([last, after], true))
    act(() => browserLiveStore.applyEvent(RECORD_2))
    expect(newestCard()).toHaveAttribute('data-state', 'login_needed')
    expect(boundTo('b')).toBe('after-the-cut')
  })

  it('shows it after a reload when the two calls are 6 seconds apart', () => {
    const quick = call('a', CUT_AT + 14_000)
    browserLiveStore.applyEvent(RECORD_2_OVER)
    render(view([quick, msg('inject', CUT_AT + 17_000, { injectKind: 'recovery' }), after], false))
    expect(screen.getAllByTestId('browser-live-card')).toHaveLength(1)
    expect(boundTo('b')).toBe('after-the-cut')
  })
})

it('a Bot\'s cut card leaves the newest record to the card below, also when the cut left part of a reply', () => {
  const partial: ChatMessage = { ...msg('assistant', CUT_AT + 16_000, { turn_stats: { tools: 1 } }), content: 'I opened the page and' }
  browserLiveStore.applyEvent(RECORD_2_OVER)
  render(botChat([call('a', CUT_AT + 14_000), partial, msg('inject', CUT_AT + 17_000, { injectKind: 'recovery' }), after], false))
  expect(boundTo('a')).toBeUndefined()
  expect(boundTo('b')).toBe('after-the-cut')
})

it('the gateway\'s end takes the place of this page\'s own, so the next turn does not take the record', () => {
  browserLiveStore.applyEvent(ev('refused-start', { state: 'error', started_at_ms: NOW - 60_000, ended_at_ms: 0 }))
  browserLiveStore.applyEvent(ev('refused-start', over(NOW - 60_000, NOW - 30_000)))
  expect(browserLiveStore.current(S)?.endedAt).toBe(NOW - 30_000)
  expect(browserLiveStore.resolveTurn(S, 'call:new', true, NOW)).toBeNull()
  // A view opened again and closed keeps the turn's first end from the gateway.
  browserLiveStore.applyEvent(ev('refused-start', over(NOW - 60_000, NOW)))
  expect(browserLiveStore.current(S)?.endedAt).toBe(NOW - 30_000)
})

it('a Bot\'s cut card with no call below it still takes its own record after a reload', () => {
  browserLiveStore.applyEvent(RECORD_1)
  render(botChat([before, msg('inject', CUT_AT + 5_000, { injectKind: 'recovery' })], false))
  expect(boundTo('a')).toBe('before-the-cut')
})

it('a turn that ended while the person holds the browser keeps its card on a page whose clock is behind', () => {
  // The gateway sends no end then, so the record's end is this page's own clock.
  browserLiveStore.applyEvent(ev('held', { state: 'in_control', turn_over: true, started_at_ms: NOW + 50_000, ended_at_ms: 0 }))
  expect(browserLiveStore.resolveTurn(S, 'call:own', false, NOW + 49_000)?.turnId).toBe('held')
})

it('a Bot\'s cut card is over, and the next call has a card of its own', () => {
  const rows = filterCrewmateChatWithLiveCards([before, msg('inject', CUT_AT, { injectKind: 'recovery' }), after])
  expect(rows.map(r => [r.role, r.meta?.tool_call_id, r.meta?.cardTurnOver])).toEqual([[CREWMATE_BROWSER_ROLE, 'a', true], [CREWMATE_BROWSER_ROLE, 'b', undefined]])
})

it('a running card takes nothing from a record that ended 30 seconds before its call', () => {
  browserLiveStore.applyEvent(ev('turn-before', over(NOW - 60_000, NOW - 30_000)))
  expect(browserLiveStore.resolveTurn(S, 'call:new', true, NOW)).toBeNull()
  browserLiveStore.applyEvent(ev('own-turn', { started_at_ms: NOW }))
  expect(browserLiveStore.resolveTurn(S, 'call:new', true, NOW)?.turnId).toBe('own-turn')
})

it('a record without the gateway\'s times keeps the slack after its end', () => {
  browserLiveStore.applyEvent(ev('older-gateway', { state: 'done' }))
  expect(browserLiveStore.resolveTurn(S, 'call:late', false, NOW + 30_000)?.turnId).toBe('older-gateway')
})
