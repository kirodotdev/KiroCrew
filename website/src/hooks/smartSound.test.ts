/**
 * Smart sound's turn rule when `chat_done` lands before the slot row says the
 * turn stopped: the row decides when it arrives, and a row that never settles
 * within SMART_SOUND_TURN_SETTLE_MS leaves the turn silent and stops listening.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { store } from '../store'
import { sseSlots } from '../store/dashboardSlice'
import { MC_NOTIFICATION_EVENT } from './notificationEvent'
import { ringNote, ringTurnDone, SMART_SOUND_TURN_SETTLE_MS } from './smartSound'
import { loadSoundSettings, saveSoundSettings } from './useNotificationSound'
import type { Notification } from '../types'
import { SMART_NOTIFICATION_CACHE_KEY } from '../utils/smartNotification'

const SLOT = 'turn-slot'
let heard: string[]
const onSound = (e: Event) => heard.push((e as CustomEvent<{ kind: string }>).detail.kind)

beforeEach(() => {
  vi.useFakeTimers()
  heard = []
  localStorage.setItem(SMART_NOTIFICATION_CACHE_KEY, '1')
  window.addEventListener(MC_NOTIFICATION_EVENT, onSound)
  store.dispatch(sseSlots([{ key: SLOT, messages: 1, running: true }]))
})
afterEach(() => {
  window.removeEventListener(MC_NOTIFICATION_EVENT, onSound)
  localStorage.removeItem(SMART_NOTIFICATION_CACHE_KEY)
  localStorage.removeItem('mc-notification-sound')
  store.dispatch(sseSlots([{ key: 'other', messages: 0, running: false }]))
  vi.useRealTimers()
})

describe('ringTurnDone', () => {
  it('rings when the row that arrives after chat_done ends on [OPTIONS:]', () => {
    ringTurnDone('turn', { slot: SLOT, waiting: false, done: {} })
    expect(heard).toEqual([])
    store.dispatch(sseSlots([{ key: SLOT, messages: 2, running: false, has_options: true, options: ['A', 'B'] }]))
    expect(heard).toEqual(['turn'])
  })

  it('stays silent when the row never settles, and stops listening', () => {
    ringTurnDone('turn', { slot: SLOT, waiting: false, done: {} })
    vi.advanceTimersByTime(SMART_SOUND_TURN_SETTLE_MS)
    store.dispatch(sseSlots([{ key: SLOT, messages: 2, running: false, has_options: true, options: ['A'] }]))
    expect(heard).toEqual([])
  })

  it('a row still describing the turn before does not decide this one', () => {
    const [before, ended] = [{ turn_gen: 'g', turn: 1 }, { turn_gen: 'g', turn: 2 }]
    // The turn before stopped on a choice, and its row is still the one here when this turn ends.
    store.dispatch(sseSlots([{ key: SLOT, messages: 2, running: false, has_options: true, options: ['A', 'B'], ...before }]))
    ringTurnDone('turn', { slot: SLOT, waiting: false, done: ended })
    expect(heard).toEqual([])
    // This turn's own row: it simply finished.
    store.dispatch(sseSlots([{ key: SLOT, messages: 4, running: false, ...ended }]))
    vi.advanceTimersByTime(SMART_SOUND_TURN_SETTLE_MS)
    expect(heard).toEqual([])
    // And one that did stop on a choice rings once its row lands.
    ringTurnDone('turn', { slot: SLOT, waiting: false, done: { turn_gen: 'g', turn: 3 } })
    expect(heard).toEqual([])
    store.dispatch(sseSlots([{ key: SLOT, messages: 6, running: false, has_options: true, options: ['A'], turn_gen: 'g', turn: 3 }]))
    expect(heard).toEqual(['turn'])
  })

  it('plays the site sound unchanged with Smart notification off', () => {
    localStorage.removeItem(SMART_NOTIFICATION_CACHE_KEY)
    ringTurnDone('turn', { slot: SLOT, waiting: false, done: {} })
    expect(heard).toEqual(['turn'])
  })
})

describe("a Bot's choice arrives as its note and as the end of its turn", () => {
  const TS = '2026-12-24T10:00:00+00:00'
  const note: Notification = { kind: 'agent', title: 'Notif Bot', body: 'Rerun?', ts: '1.0', slot: SLOT, reply_ts: TS, inbox: 'waiting' }
  const turnEnds = (replyTs: string) => {
    ringTurnDone('turn', { slot: SLOT, waiting: false, done: {} })
    store.dispatch(sseSlots([{ key: SLOT, messages: 2, running: false, has_options: true, options: ['A', 'B'], options_ts: replyTs }]))
  }

  it.each([
    ['the note first', () => { ringNote(note); turnEnds(TS) }, ['agent']],
    ['the turn end first', () => { turnEnds(TS); ringNote(note) }, ['turn']],
  ])('rings once, %s', (_order, arrive, once) => {
    arrive()
    expect(heard).toEqual(once)
    // The next choice in the same chat is another wait.
    store.dispatch(sseSlots([{ key: SLOT, messages: 3, running: true }]))
    turnEnds('2026-12-24T10:05:00+00:00')
    expect(heard).toEqual([...once, 'turn'])
  })

  it('remembers only the newest chats', () => {
    const chat = (n: number): Notification => ({ ...note, slot: `bot-${n}` })
    for (let n = 0; n <= 100; n++) ringNote(chat(n))
    heard = []
    ringNote(chat(100))
    expect(heard).toEqual([])
    ringNote(chat(0))
    expect(heard).toEqual(['agent'])
  })

  it('still rings by its other arrival when the first kind is silenced', () => {
    saveSoundSettings({ ...loadSoundSettings(), enabled: true, perCategory: { all: 'chime', agent: 'none' } })
    ringNote(note)
    turnEnds(TS)
    expect(heard).toEqual(['agent', 'turn'])
  })
})
