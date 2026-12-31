import { describe, expect, it } from 'vitest'
import type { CrewModeResponse } from '../../api/sharedCrewMode'
import type { ChatSlot } from '../../types'
import { firstChatFallback, landingViewerIds } from './sharedCrewLanding'

const ME = 'p_me'
const OWNER_ALT = 'p_me_desktop'
const OTHER = 'p_other'

const person = (id: string) => ({ id, kind: 'human' as const, display: { name: id, login: '', captured_at: null } })
const unknown = { id: 'p_unknown', kind: 'unknown' as const, display: { name: '', login: '', captured_at: null } }
const row = (key: string, creator?: ReturnType<typeof person> | typeof unknown): Pick<ChatSlot, 'key' | 'attribution'> => ({
  key,
  attribution: creator ? { schema_version: 1, availability: 'recorded', creator, created_at: 1 } as ChatSlot['attribution'] : undefined,
})
const mode = (over: Partial<CrewModeResponse> = {}) => ({ mode: 'network', viewer: person(ME), viewer_ids: [ME, OWNER_ALT], ...over }) as CrewModeResponse

describe('landingViewerIds', () => {
  it('is on for a network Crew whose mode names an identified viewer', () => {
    expect([...landingViewerIds(mode(), true) ?? []]).toEqual([ME, OWNER_ALT])
    expect([...landingViewerIds(mode({ viewer_ids: [] }), true) ?? []]).toEqual([ME])
  })

  it('is off for a personal Crew, an unknown viewer, unusable attribution or no mode', () => {
    expect(landingViewerIds(mode({ mode: 'personal' }), true)).toBeNull()
    expect(landingViewerIds(mode({ viewer: unknown, viewer_ids: [] }), true)).toBeNull()
    expect(landingViewerIds(mode(), false)).toBeNull()
    expect(landingViewerIds(undefined, true)).toBeNull()
  })
})

describe('firstChatFallback', () => {
  const others = row('x', person(OTHER))
  const mine = row('y', person(ME))

  it('keeps today\'s first row with the gate off', () => {
    expect(firstChatFallback([others, mine], null)?.key).toBe('x')
  })

  it('skips the newest row another person started for an older one of mine', () => {
    expect(firstChatFallback([others, mine], new Set([ME]))?.key).toBe('y')
  })

  it('opens an older Unattributed row', () => {
    expect(firstChatFallback([others, row('u', unknown)], new Set([ME]))?.key).toBe('u')
  })

  it('opens a row with no attribution', () => {
    expect(firstChatFallback([others, row('n')], new Set([ME]))?.key).toBe('n')
  })

  it('reads the owner\'s row under a second id in viewer_ids as mine', () => {
    expect(firstChatFallback([others, row('d', person(OWNER_ALT))], new Set([ME, OWNER_ALT]))?.key).toBe('d')
  })

  it('opens the newest chat while the gateway still brings chats back, whatever came first', () => {
    const at = (key: string, last_turn_ts: string, more: Partial<ChatSlot> = {}) => ({ ...row(key), last_turn_ts, ...more })
    const older = at('older', '2026-01-02T00:00:00Z')
    const newer = at('newer', '2026-01-03T00:00:00Z')
    expect(firstChatFallback([older, newer], null)?.key).toBe('older')
    expect(firstChatFallback([older, { ...newer, restoring: true }], null)?.key).toBe('newer')
    expect(firstChatFallback([{ ...older, restoring: true }, newer], null)?.key).toBe('newer')
    expect(firstChatFallback([older, { ...newer, ...row('newer', person(OTHER)), restoring: true }], new Set([ME]))?.key).toBe('older')
  })

  it('names no row when only other people\'s rows are left', () => {
    expect(firstChatFallback([others, row('x2', person('p_third'))], new Set([ME]))).toBeUndefined()
    expect(firstChatFallback([], new Set([ME]))).toBeUndefined()
  })
})
