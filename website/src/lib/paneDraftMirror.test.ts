import { afterEach, describe, it, expect, vi } from 'vitest'

import {
  DRAFTS_MESSAGE,
  DRAFTS_REQUEST,
  DRAFTS_SEED,
  HOST_COPY_PREFIX,
  MIRROR_MAX_CHARS,
  forgetClosedPaneDrafts,
  handlePaneDraftMessage,
  isDraftKey,
  mirrorPaneDrafts,
  seedPaneDrafts,
} from './paneDraftMirror'
import { MemoryStorage } from './opaqueOriginShim'
import { DRAFTS_KEY } from '../utils/chatDrafts'
import { PASTE_DRAFTS_KEY } from '../utils/chatPasteDrafts'
import { FILE_DRAFTS_KEY } from '../utils/chatFileDrafts'
import { PANE_DRAFTS_KEY } from '../utils/chatPaneDrafts'
import { SESSION_REF_DRAFTS_KEY } from '../utils/chatSessionRefDrafts'
import { FILE_TOKEN_DRAFTS_KEY } from '../utils/chatFileTokenDrafts'
import { promptStashKey } from '../utils/promptStash'

/** A pane window whose parent is *parent*, at a hub URL. */
function paneWindow(parent: { postMessage: (m: unknown, o: string) => void }) {
  const target = new EventTarget() as EventTarget & Record<string, unknown>
  target.parent = parent
  target.location = { href: 'https://hub.example/instance-pane/CAP/chat' }
  return target as unknown as Window
}

const stores = () => ({ local: new MemoryStorage(), session: new MemoryStorage() })

describe('paneDraftMirror', () => {
  afterEach(() => { vi.useRealTimers() })

  it('knows every draft store by the area it writes, as each store registers itself', () => {
    expect(isDraftKey('local', DRAFTS_KEY)).toBe(true)
    expect(isDraftKey('local', `${PASTE_DRAFTS_KEY}-ts`)).toBe(true)
    // Attachments, parked pane drafts, session refs and file tokens live in session storage.
    for (const key of [FILE_DRAFTS_KEY, PANE_DRAFTS_KEY, SESSION_REF_DRAFTS_KEY, FILE_TOKEN_DRAFTS_KEY]) {
      expect(isDraftKey('session', key)).toBe(true)
      expect(isDraftKey('local', key)).toBe(false)
    }
    // A parked prompt (one key per entry) is a draft too.
    expect(isDraftKey('local', `${promptStashKey('s1')}e1`)).toBe(true)
    expect(isDraftKey('local', 'mc-ui-theme')).toBe(false)
  })

  it('sends both areas, and only their draft keys, after a change', () => {
    vi.useFakeTimers()
    const posted: Array<[unknown, string]> = []
    const win = paneWindow({ postMessage: (m, o) => posted.push([m, o]) })
    const s = stores()
    mirrorPaneDrafts(win, s)
    s.local.setItem(DRAFTS_KEY, '{"s1":"half a thought"}')
    s.session.setItem(FILE_DRAFTS_KEY, '{"s1":["/tmp/a.png"]}')
    s.local.setItem('mc-ui-theme', 'dark')
    vi.advanceTimersByTime(200)
    expect(posted).toHaveLength(1)
    expect(posted[0]).toEqual([
      {
        type: DRAFTS_MESSAGE,
        v: 1,
        drafts: { local: { [DRAFTS_KEY]: '{"s1":"half a thought"}' }, session: { [FILE_DRAFTS_KEY]: '{"s1":["/tmp/a.png"]}' } },
      },
      'https://hub.example',
    ])
  })

  it('sends a pending change at once when the pane document goes away', () => {
    vi.useFakeTimers()
    const posted: unknown[] = []
    const win = paneWindow({ postMessage: m => posted.push(m) })
    const s = stores()
    mirrorPaneDrafts(win, s)
    s.local.setItem(DRAFTS_KEY, '{"s1":"typed just now"}')
    expect(posted).toHaveLength(0)
    // The host removes the frame: pagehide, and no timer ever runs after it.
    win.dispatchEvent(new Event('pagehide'))
    expect(posted).toEqual([{ type: DRAFTS_MESSAGE, v: 1, drafts: { local: { [DRAFTS_KEY]: '{"s1":"typed just now"}' }, session: {} } }])
  })

  it('sends a draft saved by an unload handler in the same unload, not on a timer', () => {
    vi.useFakeTimers()
    const posted: unknown[] = []
    const win = paneWindow({ postMessage: m => posted.push(m) })
    const s = stores()
    mirrorPaneDrafts(win, s)
    // The composer's own final save, registered after the mirror, as in the app.
    win.addEventListener('beforeunload', () => s.local.setItem(DRAFTS_KEY, '{"s1":"last words"}'))
    win.dispatchEvent(new Event('beforeunload'))
    expect(posted).toEqual([{ type: DRAFTS_MESSAGE, v: 1, drafts: { local: { [DRAFTS_KEY]: '{"s1":"last words"}' }, session: {} } }])
    // A document that stays (the unload was cancelled) goes back to coalescing.
    vi.advanceTimersByTime(0)
    s.local.setItem(DRAFTS_KEY, '{"s1":"still here"}')
    expect(posted).toHaveLength(1)
    vi.advanceTimersByTime(200)
    expect(posted).toHaveLength(2)
  })

  it('sends nothing past the bound, and the host then drops its older copy', () => {
    vi.useFakeTimers()
    const posted: unknown[] = []
    const win = paneWindow({ postMessage: m => posted.push(m) })
    const s = stores()
    mirrorPaneDrafts(win, s)
    s.local.setItem(DRAFTS_KEY, 'x'.repeat(MIRROR_MAX_CHARS + 1))
    vi.advanceTimersByTime(200)
    expect(posted).toEqual([{ type: DRAFTS_MESSAGE, v: 1, drafts: null }])

    handlePaneDraftMessage('crew-o', { type: DRAFTS_MESSAGE, drafts: { local: { [DRAFTS_KEY]: 'short' } } }, vi.fn())
    handlePaneDraftMessage('crew-o', posted[0] as { type: string; drafts: unknown }, vi.fn())
    const reply = vi.fn()
    handlePaneDraftMessage('crew-o', { type: DRAFTS_REQUEST }, reply)
    expect(reply).toHaveBeenCalledWith({ type: DRAFTS_SEED, v: 1, drafts: { local: {}, session: {} } })
  })

  it('gives a new document of the same pane its drafts back, and no other pane', () => {
    const set = { local: { [DRAFTS_KEY]: '{"s1":"x"}' }, session: { [PANE_DRAFTS_KEY]: '{"p":1}' } }
    handlePaneDraftMessage('crew-a', { type: DRAFTS_MESSAGE, drafts: set }, vi.fn())
    const replyA = vi.fn()
    handlePaneDraftMessage('crew-a', { type: DRAFTS_REQUEST }, replyA)
    expect(replyA).toHaveBeenCalledWith({ type: DRAFTS_SEED, v: 1, drafts: set })
    const replyB = vi.fn()
    handlePaneDraftMessage('crew-b', { type: DRAFTS_REQUEST }, replyB)
    expect(replyB).toHaveBeenCalledWith({ type: DRAFTS_SEED, v: 1, drafts: { local: {}, session: {} } })
  })

  it('seeds each area from the parent before the app boots', async () => {
    const parent = { postMessage: vi.fn() }
    const win = paneWindow(parent)
    const s = stores()
    const seeded = seedPaneDrafts(win, s)
    expect(parent.postMessage).toHaveBeenCalledWith({ type: DRAFTS_REQUEST, v: 1 }, 'https://hub.example')
    // A message from any window but the parent is ignored.
    win.dispatchEvent(new MessageEvent('message', { data: { type: DRAFTS_SEED, drafts: { local: { [DRAFTS_KEY]: 'forged' } } } }))
    const real = new MessageEvent('message', {
      data: { type: DRAFTS_SEED, drafts: { local: { [DRAFTS_KEY]: '{"s1":"kept"}' }, session: { [FILE_DRAFTS_KEY]: '{"s1":["a"]}' } } },
    })
    Object.defineProperty(real, 'source', { value: parent })
    win.dispatchEvent(real)
    await seeded
    expect(s.local.getItem(DRAFTS_KEY)).toBe('{"s1":"kept"}')
    expect(s.session.getItem(FILE_DRAFTS_KEY)).toBe('{"s1":["a"]}')
    expect(s.local.getItem(FILE_DRAFTS_KEY)).toBeNull()
  })

  it('a loopback pane asks the hub it names, and keeps its own copy of a key over the seed', async () => {
    const parent = { postMessage: vi.fn() }
    const win = paneWindow(parent)
    const s = stores()
    s.local.setItem(DRAFTS_KEY, '{"s1":"newer, typed here"}')
    const seeded = seedPaneDrafts(win, s, { host: 'http://127.0.0.1:6790', onlyMissing: true })
    expect(parent.postMessage).toHaveBeenCalledWith({ type: DRAFTS_REQUEST, v: 1 }, 'http://127.0.0.1:6790')
    const seed = new MessageEvent('message', {
      data: { type: DRAFTS_SEED, drafts: { local: { [DRAFTS_KEY]: '{"s1":"older"}' }, session: { [FILE_DRAFTS_KEY]: '{"s1":["a"]}' } } },
    })
    Object.defineProperty(seed, 'source', { value: parent })
    win.dispatchEvent(seed)
    await seeded
    expect(s.local.getItem(DRAFTS_KEY)).toBe('{"s1":"newer, typed here"}')
    expect(s.session.getItem(FILE_DRAFTS_KEY)).toBe('{"s1":["a"]}')

    vi.useFakeTimers()
    mirrorPaneDrafts(win, s, { host: 'http://127.0.0.1:6790' })
    s.local.setItem(DRAFTS_KEY, '{"s1":"more"}')
    vi.advanceTimersByTime(200)
    expect(parent.postMessage).toHaveBeenLastCalledWith(expect.objectContaining({ type: DRAFTS_MESSAGE }), 'http://127.0.0.1:6790')
  })

  it('mirrors writes to native Web Storage, as a loopback pane has', () => {
    vi.useFakeTimers()
    const posted: unknown[] = []
    const win = paneWindow({ postMessage: m => posted.push(m) })
    localStorage.removeItem(DRAFTS_KEY)
    mirrorPaneDrafts(win, { local: window.localStorage, session: window.sessionStorage }, { host: 'http://127.0.0.1:6790' })
    window.localStorage.setItem(DRAFTS_KEY, '{"s1":"typed in a loopback pane"}')
    vi.advanceTimersByTime(200)
    // A browser turns an instance assignment into an item; jsdom does not, so
    // check the store kept its native method.
    expect(Object.prototype.hasOwnProperty.call(window.localStorage, 'setItem')).toBe(false)
    expect(posted).toEqual([expect.objectContaining({ type: DRAFTS_MESSAGE, drafts: expect.objectContaining({ local: { [DRAFTS_KEY]: '{"s1":"typed in a loopback pane"}' } }) })])
    localStorage.removeItem(DRAFTS_KEY)
  })

  it('keeps a restored draft in later snapshots before its store is created again', async () => {
    const parent = { postMessage: vi.fn() }
    const win = paneWindow(parent)
    const s = stores()
    const seeded = seedPaneDrafts(win, s)
    const seed = new MessageEvent('message', {
      data: { type: DRAFTS_SEED, drafts: { session: { 'mc-comment-composer:notes.md': '{"c":"unsent"}' } } },
    })
    Object.defineProperty(seed, 'source', { value: parent })
    win.dispatchEvent(seed)
    await seeded
    vi.useFakeTimers()
    mirrorPaneDrafts(win, s)
    s.local.setItem(DRAFTS_KEY, '{"s1":"typing elsewhere"}')
    vi.advanceTimersByTime(200)
    const sent = parent.postMessage.mock.calls.map(c => c[0]).filter(m => m.type === DRAFTS_MESSAGE)
    expect(sent.at(-1).drafts.session).toEqual({ 'mc-comment-composer:notes.md': '{"c":"unsent"}' })
  })

  it('keeps the host copy in the hub tab storage, so a reload of the hub page still restores it', () => {
    const hubSession = new MemoryStorage()
    const set = { local: { [DRAFTS_KEY]: '{"s1":"before the reload"}' }, session: {} }
    handlePaneDraftMessage('crew-r', { type: DRAFTS_MESSAGE, drafts: set }, vi.fn(), hubSession)
    expect(hubSession.getItem(`${HOST_COPY_PREFIX}crew-r`)).not.toBeNull()
    // Nothing else survives a reload; the next document of the pane asks again.
    const reply = vi.fn()
    handlePaneDraftMessage('crew-r', { type: DRAFTS_REQUEST }, reply, hubSession)
    expect(reply).toHaveBeenCalledWith({ type: DRAFTS_SEED, v: 1, drafts: set })
  })

  it('drops the copy of a closed pane and keeps an evicted one', () => {
    const hubSession = new MemoryStorage()
    const set = { local: { [DRAFTS_KEY]: '{"s1":"x"}' }, session: {} }
    handlePaneDraftMessage('crew-evicted', { type: DRAFTS_MESSAGE, drafts: set }, vi.fn(), hubSession)
    handlePaneDraftMessage('crew-closed', { type: DRAFTS_MESSAGE, drafts: set }, vi.fn(), hubSession)
    hubSession.setItem('mc-other', 'kept')
    forgetClosedPaneDrafts(id => id === 'crew-evicted', hubSession)
    expect(hubSession.getItem(`${HOST_COPY_PREFIX}crew-evicted`)).not.toBeNull()
    expect(hubSession.getItem(`${HOST_COPY_PREFIX}crew-closed`)).toBeNull()
    expect(hubSession.getItem('mc-other')).toBe('kept')
  })

  it('boots anyway when the host never answers', async () => {
    vi.useFakeTimers()
    const win = paneWindow({ postMessage: vi.fn() })
    const seeded = seedPaneDrafts(win, stores())
    await vi.advanceTimersByTimeAsync(500)
    await expect(seeded).resolves.toBeUndefined()
  })
})
