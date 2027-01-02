import { readFileSync } from 'node:fs'
import path from 'node:path'
import { QueryClient, QueryObserver } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { api } from '../api/client'
import { rememberBotChat } from '../api/earlyBots'
import type { EarlyChat } from '../api/earlyChat'
import { membersRosterQuery, rosterIsLast } from '../api/membersQuery'
import { asBackgroundRead } from '../api/readGate'
import { teamsQuery } from '../api/teamsQuery'
import { captureSafeReload } from '../lib/safeReload'
import { beginFirstScreen, FIRST_CHAT_WAIT_MS, firstScreenOver, noteFirstChatSettled, noteFirstScreenPath } from '../lib/firstScreen'
import { PANE_HYDRATE_LIMIT } from '../store/chatSlice'
import { __setFeaturePreviewLockKnownForTests } from '../utils/editionLocks'
import { SETUP_COMPLETE_KEY } from '../utils/setupComplete'

// The head script in index.html that asks for the Bots and the last Bot's chat before the
// bundle loads, and the roster query that takes the first of the two.
const html = readFileSync(path.resolve(__dirname, '..', '..', 'index.html'), 'utf8')
const shell = new DOMParser().parseFromString(html, 'text/html')
const raw = Array.from(shell.scripts).find(s => s.textContent?.includes('__mcEarlyBots'))?.textContent ?? ''

type W = Window & { __mcFirstChat?: EarlyChat; __mcEarlyBots?: Promise<Response> }
const page = window as W
const fetchMock = vi.fn<(url: string, init?: RequestInit) => Promise<Response>>()
const run = (base = '/') => new Function(raw.replaceAll('%BASE_URL%', base))()
const asked = () => fetchMock.mock.calls.map(call => call[0])
const answer = (body: object, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } })
const bots = (...names: string[]) => ({ members: names.map(name => ({ name, slug: name })) })
const LIST = '/api/members?last=1'
/** The same rows from the route every later read takes: one handler serves both. */
const NEW_LIST = '/v1/crew/owner/bots'
const CHAT = `/api/chat/slots/member-oncall?limit=${PANE_HYDRATE_LIMIT}&cursor=1&page_bytes=1&prompt_above=1`

beforeEach(() => {
  localStorage.clear()
  fetchMock.mockReset().mockImplementation(async () => answer({}))
  vi.stubGlobal('fetch', fetchMock)
  window.history.replaceState(null, '', '/members')
})
afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
  delete page.__mcFirstChat
  delete page.__mcEarlyBots
  window.history.replaceState(null, '', '/')
})

describe('index.html on the Bots page', () => {
  it.each([
    ['the Bot in the address', '/members?member=oncall', undefined],
    ['the Bot shown last', '/members', 'oncall'],
    ['the Bot in an address that ends in a slash', '/members/?member=oncall', undefined],
  ])('asks for the last list and the chat of %s', (_which, address, shownLast) => {
    rememberBotChat('oncall', 'member-oncall')
    if (shownLast) localStorage.setItem('mc-members-last-member', shownLast)
    window.history.replaceState(null, '', address)
    run()
    expect(asked()).toEqual([LIST, CHAT])
    expect(page.__mcFirstChat?.key).toBe('member-oncall')
  })

  it('lets the read that takes the chat stop its request', () => {
    rememberBotChat('oncall', 'member-oncall')
    window.history.replaceState(null, '', '/members?member=oncall')
    run()
    const signal = fetchMock.mock.calls.find(call => call[0] === CHAT)?.[1]?.signal
    expect(signal?.aborted).toBe(false)
    page.__mcFirstChat?.stop?.()
    expect(signal?.aborted).toBe(true)
  })

  it.each([
    ['another Bot is asked for', '/members?member=reviewer', null],
    ['no Bot is known', '/members', null],
    ['a team is open', '/members?team=t1&member=oncall', null],
    ['the page opens in safe mode', '/members?safe=1&member=oncall', null],
    ['what it remembers is broken', '/members?member=oncall', '{'],
  ])('asks for the list alone when %s', (_why, address, stored) => {
    rememberBotChat('oncall', 'member-oncall')
    if (stored) localStorage.setItem('mc-members-last-thread', stored)
    window.history.replaceState(null, '', address)
    run()
    expect(asked()).toEqual([LIST])
    expect(page.__mcFirstChat).toBeUndefined()
  })

  it.each(['/', '/chat', '/settings', '/popout/chat'])('asks for nothing at %s', (address) => {
    rememberBotChat('oncall', 'member-oncall')
    window.history.replaceState(null, '', address)
    run()
    expect(asked()).toEqual([])
  })

  it('asks under the mount path', () => {
    window.history.replaceState(null, '', '/proxy/kc/members')
    run('/proxy/kc/')
    expect(asked()).toEqual([`/proxy/kc${LIST}`])
  })

  it('asks the question the chat pane asks, so its answer is used', async () => {
    rememberBotChat('oncall', 'member-oncall')
    window.history.replaceState(null, '', '/members?member=oncall')
    run()
    fetchMock.mockClear()
    await api.chatSlotDetail('member-oncall', PANE_HYDRATE_LIMIT)
    expect(fetchMock).not.toHaveBeenCalled()
  })
})

describe('the roster query taking the early list', () => {
  const client = () => new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const read = (on: QueryClient) => on.fetchQuery({ ...membersRosterQuery, staleTime: 0, retry: false })
  const names = (on: QueryClient) =>
    on.getQueryData<{ name: string }[]>(membersRosterQuery.queryKey)?.map(row => row.name)

  it('shows the last list, and asks for the new one only after the first screen', async () => {
    page.__mcEarlyBots = Promise.resolve(answer({ ...bots('oncall'), last: true }))
    page.__mcFirstChat = { key: 'member-oncall', query: '', answer: new Promise(() => undefined) }
    localStorage.setItem(SETUP_COMPLETE_KEY, '1')
    __setFeaturePreviewLockKnownForTests(true)
    vi.useFakeTimers()
    beginFirstScreen()
    const on = client()
    await read(on)
    expect([names(on), rosterIsLast(on)]).toEqual([['oncall'], true])
    const invalidate = vi.spyOn(on, 'invalidateQueries')
    await vi.advanceTimersByTimeAsync(FIRST_CHAT_WAIT_MS - 1)
    expect(firstScreenOver()).toBe(false)
    expect(invalidate).not.toHaveBeenCalled()
    // One more for the task of its own that the read waits for.
    await vi.advanceTimersByTimeAsync(2)
    expect(invalidate.mock.calls).toEqual([[{ queryKey: membersRosterQuery.queryKey }]])
    expect(fetchMock).not.toHaveBeenCalled()

    fetchMock.mockImplementation(async () => answer(bots('oncall', 'added')))
    await read(on)
    expect(asked()).toEqual([NEW_LIST])
    expect([names(on), rosterIsLast(on)]).toEqual([['oncall', 'added'], false])
  })

  it('still counts as the last list while the new one cannot be read', async () => {
    page.__mcEarlyBots = Promise.resolve(answer({ ...bots('oncall'), last: true }))
    const on = client()
    await read(on)
    fetchMock.mockImplementation(async () => answer({ error: 'down' }, 500))
    await expect(read(on)).rejects.toThrow()
    expect([names(on), rosterIsLast(on)]).toEqual([['oncall'], true])
  })

  it('takes a list built for this page as current', async () => {
    page.__mcEarlyBots = Promise.resolve(answer(bots('oncall')))
    const on = client()
    const invalidate = vi.spyOn(on, 'invalidateQueries')
    await read(on)
    expect([names(on), rosterIsLast(on)]).toEqual([['oncall'], false])
    expect(fetchMock).not.toHaveBeenCalled()
    fetchMock.mockImplementation(async () => answer(bots('oncall')))
    await read(on)
    expect(asked()).toEqual([NEW_LIST])
    expect(invalidate).not.toHaveBeenCalled()
  })

  it.each([
    ['refused', () => Promise.resolve(answer({ error: 'no' }, 403))],
    ['cut off', () => Promise.reject(new TypeError('Failed to fetch'))],
    ['not a list', () => Promise.resolve(answer({}))],
  ])('asks for itself when the early request was %s', async (_how, reply) => {
    page.__mcEarlyBots = reply()
    page.__mcEarlyBots.catch(() => undefined)
    fetchMock.mockImplementation(async () => answer(bots('asked')))
    const on = client()
    await read(on)
    expect([names(on), rosterIsLast(on), asked()]).toEqual([['asked'], false, [NEW_LIST]])
  })
})

describe('the first screen of the Bots page', () => {
  const begin = (list: Promise<Response> = new Promise(() => undefined), knowsChat = true) => {
    page.__mcEarlyBots = list
    if (knowsChat) page.__mcFirstChat = { key: 'member-oncall', query: '', answer: new Promise(() => undefined) }
    localStorage.setItem(SETUP_COMPLETE_KEY, '1')
    __setFeaturePreviewLockKnownForTests(true)
    vi.useFakeTimers()
    beginFirstScreen()
  }
  const settle = () => vi.advanceTimersByTimeAsync(0)

  it('lets the Bots and their teams out, and every other read once it is over', async () => {
    begin()
    void api.crons()
    void teamsQuery.queryFn()
    await settle()
    expect(asked()).toEqual(['/api/teams'])
    await vi.advanceTimersByTimeAsync(FIRST_CHAT_WAIT_MS)
    expect(asked()).toEqual(['/api/teams', '/api/crons'])
  })

  it('keeps a re-read of the Bots back, and asks for the new list once in all', async () => {
    begin(Promise.resolve(answer({ ...bots('oncall'), last: true })))
    fetchMock.mockImplementation(async () => answer(bots('oncall', 'added')))
    const on = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const watch = new QueryObserver(on, { ...membersRosterQuery, retry: false, refetchInterval: false })
    const stop = watch.subscribe(() => undefined)
    await settle()
    expect(watch.getCurrentResult().data?.map(row => row.name)).toEqual(['oncall'])
    // A `refresh` frame.
    void on.invalidateQueries({ queryKey: ['kirocrew-agents'] })
    await settle()
    expect(asked()).toEqual([])
    await vi.advanceTimersByTimeAsync(FIRST_CHAT_WAIT_MS + 1)
    expect(asked()).toEqual([NEW_LIST])
    expect(watch.getCurrentResult().data?.map(row => row.name)).toEqual(['oncall', 'added'])
    stop()
  })

  it('keeps the read of a chat that moved back, and the early page for the chat that opens', async () => {
    begin()
    page.__mcFirstChat = { key: 'member-oncall', query: CHAT.split('?')[1], answer: Promise.resolve(answer({ messages: [], total: 0 })) }
    void asBackgroundRead(() => api.chatSlotDetail('chat-2', PANE_HYDRATE_LIMIT))
    await settle()
    expect(asked()).toEqual([])
    await api.chatSlotDetail('member-oncall', PANE_HYDRATE_LIMIT)
    expect(asked()).toEqual([])
    await vi.advanceTimersByTimeAsync(FIRST_CHAT_WAIT_MS)
    expect(asked().map(url => url.split('?')[0])).toEqual(['/api/chat/slots/chat-2'])
  })

  it('opens another chat than the one asked for early at once', async () => {
    begin()
    void api.chatSlotDetail('member-reviewer', PANE_HYDRATE_LIMIT)
    await settle()
    expect(asked().map(url => url.split('?')[0])).toEqual(['/api/chat/slots/member-reviewer'])
  })

  it.each(['/members?member=reviewer', '/members/?member=reviewer', '/members'])(
    'keeps the other reads back at %s, for the chat this browser does not know yet', async (address) => {
      window.history.replaceState(null, '', address)
      begin(Promise.resolve(answer(bots('reviewer'))), false)
      void api.crons()
      await settle()
      expect(asked()).toEqual([])
      void api.chatSlotDetail('member-reviewer', PANE_HYDRATE_LIMIT)
      await settle()
      expect(asked().map(url => url.split('?')[0])).toEqual(['/api/chat/slots/member-reviewer'])
      noteFirstChatSettled()
      await settle()
      expect(asked().slice(1)).toEqual(['/api/crons'])
    })

  it('waits for the list alone at a team, which opens no chat', async () => {
    window.history.replaceState(null, '', '/members?team=t1')
    begin(Promise.resolve(answer(bots('oncall'))), false)
    expect(firstScreenOver()).toBe(false)
    await settle()
    expect(firstScreenOver()).toBe(true)
  })

  it('waits for the list alone after a crash, when the address no longer says so', async () => {
    window.history.replaceState(null, '', '/members?safe=1&member=oncall')
    captureSafeReload()
    expect(window.location.search).toBe('?member=oncall')
    begin(Promise.resolve(answer(bots('oncall'))), false)
    await settle()
    expect(firstScreenOver()).toBe(true)
  })

  it('is over when the page goes elsewhere, and not when it stays', () => {
    begin()
    noteFirstScreenPath('/members')
    expect(firstScreenOver()).toBe(false)
    noteFirstScreenPath('/settings')
    expect(firstScreenOver()).toBe(true)
  })

  it('is over at once when the person has to sign in', async () => {
    begin(Promise.resolve(answer({}, 401)))
    await settle()
    expect(firstScreenOver()).toBe(true)
  })
})
