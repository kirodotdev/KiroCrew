/**
 * The orb's rulings (`orbRuling.ts`): one ring, one slot and one menu
 * bar face for every state the panel can be in: a bell for a card, a
 * microphone while it listens, the ending badges only while the ending is
 * unread, and none for a live run, a voice failure or reading aloud. And the
 * icon's mark, one for each state, no two alike.
 */
import { describe, expect, it } from 'vitest'
import { iconMark, orbRing, orbSlot, trayFace, type IconMark, type OrbRing, type OrbSlot, type OrbState, type TrayFace } from './orbRuling'

/** A state with nothing on it: no run, no listening, no ending. */
const ORB_AT_REST: Readonly<OrbState> = Object.freeze({
  live: false,
  sending: false,
  paused: false,
  waiting: false,
  stopping: false,
  card: false,
  listening: false,
  hearing: false,
  speaking: false,
  ending: null,
  unread: null,
  voiceFailed: false,
  listeningStopped: false,
})
const at = (extra: Partial<OrbState>): OrbState => ({ ...ORB_AT_REST, ...extra })

const CASES: [string, Partial<OrbState>, OrbRing, OrbSlot, TrayFace][] = [
  ['rest', {}, 'none', 'none', 'rest'],
  ['listening', { listening: true }, 'listening', 'none', 'mic'],
  ['hearing', { listening: true, hearing: true }, 'hearing', 'none', 'mic'],
  ['reading aloud', { listening: true, speaking: true, hearing: true }, 'speaking', 'none', 'mic'],
  ['sending', { live: true, sending: true }, 'sending', 'none', 'rest'],
  ['working', { live: true }, 'working', 'none', 'rest'],
  ['working, voice on', { live: true, listening: true, hearing: true }, 'working', 'none', 'mic'],
  ['paused', { live: true, paused: true }, 'paused', 'none', 'rest'],
  ['waiting while the person uses its app', { live: true, waiting: true }, 'waiting', 'none', 'rest'],
  ['paused while it waited', { live: true, paused: true, waiting: true }, 'paused', 'none', 'rest'],
  ['stopping while it waited', { live: true, waiting: true, stopping: true }, 'stopping', 'none', 'rest'],
  ['a card while it waits', { live: true, waiting: true, card: true }, 'attention', 'none', 'needs'],
  ['stopping', { live: true, stopping: true }, 'stopping', 'none', 'rest'],
  ['stopping while paused', { live: true, paused: true, stopping: true }, 'stopping', 'none', 'rest'],
  ['a card during a run', { live: true, card: true }, 'attention', 'none', 'needs'],
  ['a card left with no run', { card: true }, 'attention', 'none', 'needs'],
  ['done, unread', { ending: 'done', unread: 'done' }, 'done', 'done', 'done'],
  ['done, seen', { ending: 'done' }, 'done', 'done', 'rest'],
  ['not done, unread', { ending: 'not-done', unread: 'not-done' }, 'notdone', 'notdone', 'notdone'],
  ['not done, seen', { ending: 'not-done' }, 'notdone', 'notdone', 'rest'],
  ['needs you', { ending: 'needs-you', unread: 'needs-you' }, 'attention', 'needs-you', 'needs'],
  ['needs you, seen', { ending: 'needs-you' }, 'attention', 'needs-you', 'rest'],
  ['stopped', { ending: 'stopped' }, 'stopped', 'stopped', 'rest'],
  ['done, gone unread', { unread: 'done' }, 'none', 'none', 'done'],
  ['not done, gone unread', { unread: 'not-done' }, 'none', 'none', 'notdone'],
  ['voice failed', { voiceFailed: true }, 'error', 'voice-failed', 'rest'],
  ['listening stopped', { listeningStopped: true }, 'none', 'listening-stopped', 'rest'],
  ['an ending while the session listens on', { ending: 'done', unread: 'done', listening: true }, 'done', 'done', 'mic'],
]

describe('the orb rulings', () => {
  it.each(CASES)('%s: one ring, one slot and one menu bar face', (_name, extra, ring, slot, tray) => {
    const s = at(extra)
    expect(orbRing(s)).toBe(ring)
    expect(orbSlot(s)).toBe(slot)
    expect(trayFace(s)).toBe(tray)
  })

  it('shows the done and not done badges only while the ending is unread', () => {
    for (const ending of ['done', 'not-done'] as const) {
      expect(trayFace(at({ ending, unread: ending }))).not.toBe('rest')
      expect(trayFace(at({ ending, unread: null }))).toBe('rest')
    }
    // A stopped ending has no badge, read or not.
    expect(trayFace(at({ ending: 'stopped', unread: 'stopped' }))).toBe('rest')
  })

  it('gives a live run no badge, paused or not, even with an ending still unread', () => {
    for (const extra of [{}, { sending: true }, { paused: true }, { stopping: true }, { unread: 'done' as const }]) {
      expect(trayFace(at({ live: true, ...extra }))).toBe('rest')
    }
  })

  it('gives a voice failure no badge: the triangle is only an unread ending that did not finish', () => {
    expect(trayFace(at({ voiceFailed: true }))).toBe('rest')
    expect(trayFace(at({ voiceFailed: true, ending: 'done' }))).toBe('rest')
    expect(trayFace(at({ voiceFailed: true, unread: 'done' }))).toBe('done')
    expect(trayFace(at({ voiceFailed: true, unread: 'not-done' }))).toBe('notdone')
  })

  it('gives a card its bell first, after the run too, with its ending still unread, a voice failure or the microphone on', () => {
    for (const extra of [{ ending: 'done' as const, unread: 'done' as const }, { ending: 'not-done' as const, unread: 'not-done' as const }, { unread: 'done' as const }, { voiceFailed: true }, { listening: true }]) {
      expect(trayFace(at({ card: true, ...extra }))).toBe('needs')
    }
  })

  it('gives the microphone its badge while it is on, with or without speech, and a reply read with no session none', () => {
    for (const extra of [{ listening: true }, { listening: true, hearing: true }, { listening: true, speaking: true }]) {
      expect(trayFace(at(extra))).toBe('mic')
    }
    expect(trayFace(at({ speaking: true }))).toBe('rest')
  })

  it('gives no glyph to a face that holds a stop there: a live run, a card and a session included', () => {
    for (const extra of [{ live: true }, { live: true, stopping: true }, { live: true, card: true }, { live: true, listeningStopped: true }, { listening: true }, { listening: true, speaking: true }]) {
      expect(orbSlot(at(extra))).toBe('none')
    }
  })
})

describe('the icon\'s mark', () => {
  const NONE = { warning: false, draft: false }
  it.each<[string, Partial<OrbState>, Partial<typeof NONE>, IconMark]>([
    ['nothing', {}, {}, 'none'],
    ['words kept', {}, { draft: true }, 'draft'],
    ['a run at work', { live: true }, { draft: true }, 'none'],
    ['a pause', { live: true, paused: true }, {}, 'paused'],
    ['a run that waits by itself, never as a pause', { live: true, waiting: true }, { warning: true }, 'waiting'],
    ['a pause of a run that waited', { live: true, paused: true, waiting: true }, {}, 'paused'],
    ['a Stop on its way to a run that waited', { live: true, waiting: true, stopping: true }, {}, 'none'],
    ['a card, whatever else there is', { live: true, paused: true, card: true, listening: true, ending: 'done' }, { warning: true, draft: true }, 'needs'],
    ['a microphone that is on, during a run', { live: true, listening: true }, {}, 'mic'],
    ['a microphone that is on, over how a run ended', { listening: true, ending: 'done', unread: 'done' }, { warning: true }, 'mic'],
    ['a reply read aloud', { speaking: true }, {}, 'speaking'],
    ['done', { ending: 'done' }, {}, 'done'],
    ['stopped', { ending: 'stopped' }, {}, 'stopped'],
    ['a step left to the person', { ending: 'needs-you' }, {}, 'needs'],
    ['not done, whose own error is its warning', { ending: 'not-done' }, { warning: true }, 'notdone'],
    ['a send that was refused: its words and its error', {}, { warning: true, draft: true }, 'warning'],
    ['an error during a run', { live: true }, { warning: true }, 'warning'],
  ])('%s', (_what, state, notes, mark) => {
    expect(iconMark(at(state), { ...NONE, ...notes })).toBe(mark)
  })
})
