/**
 * The orb's rulings (`orbRuling.ts`): one ring, one slot and one menu
 * bar face for every state the panel can be in, the ending badges only while
 * the ending is unread, and no badge for a live run, a card, a voice failure,
 * listening or reading aloud.
 */
import { describe, expect, it } from 'vitest'
import { orbRing, orbSlot, trayFace, type OrbRing, type OrbSlot, type OrbState, type TrayFace } from './orbRuling'

/** A state with nothing on it: no run, no listening, no ending. */
const ORB_AT_REST: Readonly<OrbState> = Object.freeze({
  live: false,
  sending: false,
  paused: false,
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
  ['listening', { listening: true }, 'listening', 'none', 'rest'],
  ['hearing', { listening: true, hearing: true }, 'hearing', 'none', 'rest'],
  ['reading aloud', { listening: true, speaking: true, hearing: true }, 'speaking', 'none', 'rest'],
  ['sending', { live: true, sending: true }, 'sending', 'none', 'rest'],
  ['working', { live: true }, 'working', 'none', 'rest'],
  ['working, voice on', { live: true, listening: true, hearing: true }, 'working', 'none', 'rest'],
  ['paused', { live: true, paused: true }, 'paused', 'none', 'rest'],
  ['stopping', { live: true, stopping: true }, 'stopping', 'none', 'rest'],
  ['stopping while paused', { live: true, paused: true, stopping: true }, 'stopping', 'none', 'rest'],
  ['a card during a run', { live: true, card: true }, 'attention', 'none', 'rest'],
  ['a card left with no run', { card: true }, 'attention', 'none', 'rest'],
  ['done, unread', { ending: 'done', unread: 'done' }, 'done', 'done', 'done'],
  ['done, seen', { ending: 'done' }, 'done', 'done', 'rest'],
  ['not done, unread', { ending: 'not-done', unread: 'not-done' }, 'notdone', 'notdone', 'notdone'],
  ['not done, seen', { ending: 'not-done' }, 'notdone', 'notdone', 'rest'],
  // The menu bar has no art for it here: its face stays on screen.
  ['needs you', { ending: 'needs-you', unread: 'needs-you' }, 'attention', 'needs-you', 'rest'],
  ['stopped', { ending: 'stopped' }, 'stopped', 'stopped', 'rest'],
  ['done, gone unread', { unread: 'done' }, 'none', 'none', 'done'],
  ['not done, gone unread', { unread: 'not-done' }, 'none', 'none', 'notdone'],
  ['voice failed', { voiceFailed: true }, 'error', 'voice-failed', 'rest'],
  ['listening stopped', { listeningStopped: true }, 'none', 'listening-stopped', 'rest'],
  ['an ending while the session listens on', { ending: 'done', unread: 'done', listening: true }, 'done', 'done', 'done'],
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

  it('gives a live run no badge, paused or with a card, even with an ending still unread', () => {
    for (const extra of [{}, { sending: true }, { paused: true }, { card: true }, { stopping: true }, { unread: 'done' as const }]) {
      expect(trayFace(at({ live: true, ...extra }))).toBe('rest')
    }
  })

  it('gives a voice failure no badge: the triangle is only an unread ending that did not finish', () => {
    expect(trayFace(at({ voiceFailed: true }))).toBe('rest')
    expect(trayFace(at({ voiceFailed: true, ending: 'done' }))).toBe('rest')
    expect(trayFace(at({ voiceFailed: true, unread: 'done' }))).toBe('done')
    expect(trayFace(at({ voiceFailed: true, unread: 'not-done' }))).toBe('notdone')
  })

  it('gives a card no badge after the run either, with its ending still unread or a voice failure', () => {
    for (const extra of [{ ending: 'done' as const, unread: 'done' as const }, { ending: 'not-done' as const, unread: 'not-done' as const }, { unread: 'done' as const }, { voiceFailed: true }]) {
      expect(trayFace(at({ card: true, ...extra }))).toBe('rest')
    }
  })

  it('gives listening and reading aloud no badge, with or without speech', () => {
    for (const extra of [{ listening: true }, { listening: true, hearing: true }, { listening: true, speaking: true }]) {
      expect(trayFace(at(extra))).toBe('rest')
    }
  })

  it('gives no glyph to a face that holds a stop there: a live run, a card and a session included', () => {
    for (const extra of [{ live: true }, { live: true, stopping: true }, { live: true, card: true }, { live: true, listeningStopped: true }, { listening: true }, { listening: true, speaking: true }]) {
      expect(orbSlot(at(extra))).toBe('none')
    }
  })
})
