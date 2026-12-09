/**
 * The "Load data through the Crew API" preview (`crew_api_data`): which side the
 * chat list and the transcript reads go to.
 *
 * Off is main: `/api/chat/slots` with the same call shape. On, the reads go to the
 * Owner twins, and a caller the Owner tier refuses `owner_only` reads `/api/*`
 * instead, as `api.members` does, and keeps doing so on this page.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { api, __resetAuthRecoveryStateForTests } from '../api/client'
import { chatReadsUseCrewApi, chatSlotDetailPath, chatSlotListPath, resetChatOwnerTwinRefusal } from '../api/chatSlotPaths'
import { PREVIEW_CREW_API_DATA } from '../utils/previewFlags'
import { recentErrors, __resetErrorJournalForTests } from '../utils/errorReport'

const fetchMock = vi.fn()

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } })

const ownerOnly = () => json({
  error: { type: 'permission_error', code: 'owner_only', message: 'refused', param: null, request_id: 'req_1' },
}, 403)

const page = (key: string) => ({ key, messages: [], total: 0 })

const urls = () => fetchMock.mock.calls.map(([url]) => String(url))

beforeEach(() => {
  __resetAuthRecoveryStateForTests()
  __resetErrorJournalForTests()
  resetChatOwnerTwinRefusal()
  fetchMock.mockReset()
  vi.stubGlobal('fetch', fetchMock)
})

afterEach(() => {
  localStorage.removeItem(PREVIEW_CREW_API_DATA)
  resetChatOwnerTwinRefusal()
})

describe('with the preview off', () => {
  it('reads the chat list as main does, with the same one-argument call', async () => {
    fetchMock.mockResolvedValue(json([]))
    await api.chatSlots()
    expect(fetchMock.mock.calls).toEqual([['/api/chat/slots?crew=all']])
  })

  it('reads a transcript page from /api/chat/slots/{slot}', async () => {
    fetchMock.mockResolvedValue(json(page('off-page')))
    await api.chatSlotDetail('off-page', 50, 10)
    expect(urls()).toEqual(['/api/chat/slots/off-page?limit=50&before=10&prompt_above=1'])
    expect(chatSlotDetailPath('a b')).toBe('/api/chat/slots/a%20b')
    expect(chatSlotListPath()).toBe('/api/chat/slots')
  })
})

describe('with the preview on', () => {
  beforeEach(() => localStorage.setItem(PREVIEW_CREW_API_DATA, '1'))

  it('reads the chat list from the Owner twin', async () => {
    fetchMock.mockResolvedValue(json([{ key: 'k' }]))
    await expect(api.chatSlots()).resolves.toEqual([{ key: 'k' }])
    expect(fetchMock.mock.calls).toEqual([['/v1/crew/owner/chats?crew=all']])
  })

  it('reads every transcript page shape from the Owner twin', async () => {
    fetchMock.mockImplementation(async () => json(page('on-page')))
    await api.chatSlotDetail('on-page')
    await api.chatSlotDetail('on-page', 50, 10)
    await api.chatSlotDetail('on-page', 50)
    expect(urls().every(url => url.startsWith('/v1/crew/owner/chats/on-page?'))).toBe(true)
    expect(urls()).toHaveLength(3)
    expect(chatSlotDetailPath('a b')).toBe('/v1/crew/owner/chats/a%20b')
  })

  it('sends the held ETag to the twin and keeps the held page on a 304', async () => {
    const held = { ...page('etag-page'), cursor: { from: 0, since: 0, digest: '0'.repeat(32) } }
    fetchMock
      .mockResolvedValueOnce(new Response(JSON.stringify(held), { status: 200, headers: { 'content-type': 'application/json', etag: 'W/"1"' } }))
      .mockResolvedValueOnce(new Response(null, { status: 304, headers: { etag: 'W/"1"' } }))
    await api.chatSlotDetail('etag-page', 50)
    await api.chatSlotDetail('etag-page', 50)
    const [, second] = fetchMock.mock.calls
    expect(String(second[0])).toMatch(/^\/v1\/crew\/owner\/chats\/etag-page\?/)
    expect((second[1] as RequestInit).headers).toEqual({ 'If-None-Match': 'W/"1"' })
  })

  it('falls back to /api/* on owner_only, then stays there without asking the twin again', async () => {
    fetchMock.mockImplementation(async (url: string) => (url.startsWith('/v1/') ? ownerOnly() : json([])))
    await api.chatSlots()
    expect(urls()).toEqual(['/v1/crew/owner/chats?crew=all', '/api/chat/slots?crew=all'])
    expect(chatReadsUseCrewApi()).toBe(false)
    fetchMock.mockClear()
    fetchMock.mockImplementation(async () => json(page('refused-page')))
    await api.chatSlotDetail('refused-page', 50, 10)
    expect(urls()).toEqual(['/api/chat/slots/refused-page?limit=50&before=10&prompt_above=1'])
    expect(recentErrors()).toHaveLength(0)
  })

  it('does not fall back on another refusal', async () => {
    fetchMock.mockResolvedValue(json({ error: 'forbidden', code: 'forbidden' }, 403))
    await expect(api.chatSlots()).rejects.toThrow()
    expect(urls()).toEqual(['/v1/crew/owner/chats?crew=all'])
    expect(chatReadsUseCrewApi()).toBe(true)
  })
})
