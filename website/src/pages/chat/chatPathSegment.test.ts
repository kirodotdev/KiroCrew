import { describe, expect, it } from 'vitest'
import type { ChatSlot } from '../../types'
import { addressedFirstPick, chatPathSegment, sessionAddressSlug } from './chatPathSegment'

const params = (q = '') => new URLSearchParams(q)
const row = (key: string, title: string, creator?: string): ChatSlot => ({
  key, title, messages: 0, running: false, mode: '', created: '', last_ts: '',
  ...(creator ? { attribution: { schema_version: 1, availability: 'recorded', creator: { id: creator, kind: 'human', display: { name: creator, login: '', captured_at: null } }, created_at: 1 } } : {}),
}) as ChatSlot
const ME = new Set(['p_me'])

describe('chatPathSegment', () => {
  it('reads a minted key or a short name as the ?sid= it stands for', () => {
    expect(chatPathSegment('/chat/chat-12-1789049480', params())).toEqual({ sid: 'chat-12-1789049480', segment: null })
    expect(chatPathSegment('/chat/dashboard:chat-12-1789049480', params())).toEqual({ sid: 'chat-12-1789049480', segment: null })
    expect(chatPathSegment('/chat/chat-7', params())).toEqual({ sid: 'chat-7', segment: null })
  })

  it('keeps any other segment for the first pick, decoded', () => {
    expect(chatPathSegment('/chat/alpha-plan', params())).toEqual({ sid: null, segment: 'alpha-plan' })
    expect(chatPathSegment('/chat/Alpha%20Plan', params())).toEqual({ sid: null, segment: 'Alpha Plan' })
  })

  it('reads nothing off bare /chat, another route, or an address that says what to open', () => {
    const none = { sid: null, segment: null }
    expect(chatPathSegment('/chat', params())).toEqual(none)
    expect(chatPathSegment('/embed/chat/chat-1-1', params())).toEqual(none)
    expect(chatPathSegment('/popout/chat/alpha', params())).toEqual(none)
    for (const q of ['sid=chat-1-1', 'slot=chat-1-1', 'new=1', 'crew=x', 'crewSid=y', 'crewError=1']) {
      expect(chatPathSegment('/chat/alpha-plan', params(q))).toEqual(none)
    }
  })

  it('still reads the segment beside a sign-in token', () => {
    expect(chatPathSegment('/chat/chat-7', params('token=t'))).toEqual({ sid: 'chat-7', segment: null })
  })
})

describe('sessionAddressSlug', () => {
  it('is the title slug, empty for an untitled session', () => {
    expect(sessionAddressSlug({ key: 'chat-1-1', title: 'Alpha plan' })).toBe('alpha-plan')
    expect(sessionAddressSlug({ key: 'chat-1-1', title: '' })).toBe('')
    expect(sessionAddressSlug({ key: 'chat-1-1', title: 'chat-1-1' })).toBe('')
  })
})

describe('addressedFirstPick', () => {
  it('opens a listed key exactly, whoever started it, before any title', () => {
    const rows = [row('cron-9', 'Nightly', 'p_other'), row('chat-2-2', 'cron-9')]
    expect(addressedFirstPick('cron-9', rows, rows, ME, true)).toEqual({ kind: 'open', key: 'cron-9' })
  })

  it('opens the first eligible row with the slug, then the other rows', () => {
    const a = row('chat-1-1', 'Alpha plan')
    const hidden = row('chat-2-2', 'Alpha plan')
    expect(addressedFirstPick('ALPHA plan', [hidden, a], [a], null, false)).toEqual({ kind: 'open', key: 'chat-1-1' })
    expect(addressedFirstPick('alpha-plan', [hidden], [], null, false)).toEqual({ kind: 'open', key: 'chat-2-2' })
  })

  it('waits for the Shared Crew reads only when a row has the slug', () => {
    const rows = [row('chat-1-1', 'Alpha plan')]
    expect(addressedFirstPick('alpha-plan', rows, rows, null, true)).toEqual({ kind: 'wait' })
    expect(addressedFirstPick('beta', rows, rows, null, true)).toEqual({ kind: 'not_found' })
  })

  it('skips another person\'s session tier by tier and names the first dropped one', () => {
    const theirs = row('chat-1-1', 'Alpha plan', 'p_other')
    const theirsHidden = row('chat-2-2', 'Alpha plan', 'p_third')
    expect(addressedFirstPick('alpha-plan', [theirs, theirsHidden], [theirs], ME, false))
      .toEqual({ kind: 'started_by_other', title: 'Alpha plan' })
    const mineHidden = row('chat-3-3', 'Alpha plan', 'p_me')
    expect(addressedFirstPick('alpha-plan', [theirs, mineHidden], [theirs], ME, false)).toEqual({ kind: 'open', key: 'chat-3-3' })
  })

  it('never matches an empty-slug segment or an empty-slug title', () => {
    const rows = [row('chat-1-1', '日本語'), row('chat-2-2', '')]
    expect(addressedFirstPick('日本語', rows, rows, null, false)).toEqual({ kind: 'not_found' })
    expect(addressedFirstPick('!!!', rows, rows, null, false)).toEqual({ kind: 'not_found' })
  })
})

describe('chatPathSegment decoding', () => {
  it('keeps a malformed escape as it stands', () => {
    expect(chatPathSegment('/chat/alpha%E0', params())).toEqual({ sid: null, segment: 'alpha%E0' })
  })
})
