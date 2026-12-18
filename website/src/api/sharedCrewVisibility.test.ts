import { describe, it, expect } from 'vitest'
import { relayTeamCrew, showsTeamAttribution, type CrewModeResponse } from './sharedCrewMode'
import { someoneJoined, type PeopleRow } from './sharedCrewUi'

const row = (over: Partial<PeopleRow> & { id?: string }): PeopleRow => ({
  principal: { id: over.id ?? 'p_tm', kind: 'human', display: { name: 'Tam', login: '', captured_at: null } },
  sources: ['observed'],
  is_viewer: false,
  ...over,
})

describe('someoneJoined', () => {
  it('counts a non-owner this Crew saw on a request, the viewing teammate included', () => {
    expect(someoneJoined([row({})])).toBe(true)
    expect(someoneJoined([row({ is_owner: true, id: 'p_me' }), row({ is_viewer: true })])).toBe(true)
  })

  it.each([
    ['nothing', undefined],
    ['no rows', []],
    ['only the owner', [row({ is_owner: true })]],
    ['a session creator who never connected (a Slack sender)', [row({ sources: ['session_creator'] })]],
    ['an invite not used yet', [row({ sources: ['tailscale_share'] })]],
    ['a directory entry', [row({ sources: ['directory'] })]],
    ['the Unknown principal', [row({ id: 'p_unknown', principal: { id: 'p_unknown', kind: 'unknown', display: { name: '', login: '', captured_at: null } } })]],
  ] as const)('does not count %s', (_what, rows) => {
    expect(someoneJoined(rows as readonly PeopleRow[] | undefined)).toBe(false)
  })
})

describe('showsTeamAttribution', () => {
  const on = { previewOn: true, relayTeam: false, attributes: true, mode: 'network' as const, joined: true }

  it('shows with the preview on, attribution, a team mode and someone joined', () => {
    expect(showsTeamAttribution(on)).toBe(true)
    expect(showsTeamAttribution({ ...on, mode: 'console' })).toBe(true)
  })

  it('shows on a relay team Crew with the preview off', () => {
    expect(showsTeamAttribution({ ...on, previewOn: false, relayTeam: true })).toBe(true)
  })

  it.each([
    ['the Crew cannot attribute', { attributes: false }],
    ['nobody besides the owner joined', { joined: false }],
    ['the mode is not read yet', { mode: null }],
    ['the Crew is personal', { mode: 'personal' as const }],
  ])('hides on a relay team Crew with the preview off when %s', (_why, over) => {
    expect(showsTeamAttribution({ ...on, previewOn: false, relayTeam: true, ...over })).toBe(false)
  })

  it.each([
    ['the preview is off', { previewOn: false }],
    ['the Crew cannot attribute', { attributes: false }],
    ['the mode is not read yet', { mode: null }],
    ['the Crew is personal', { mode: 'personal' as const }],
    ['nobody besides the owner joined', { joined: false }],
  ])('hides when %s', (_why, over) => {
    expect(showsTeamAttribution({ ...on, ...over })).toBe(false)
  })
})

describe('relayTeamCrew', () => {
  const body = (state: 'available' | 'degraded' | 'unavailable'): CrewModeResponse => ({
    schema_version: 1, mode: 'network', crew_id: 'c', adapters: {}, workload_identity_ref: 'unavailable',
    team_config: { state: 'not_configured', reason: '', capability: '', cause: '' },
    console: { state: 'not_offered', url: '' },
    sources: [{ id: 'kiro_login', state, reason: '', people: 1 }],
  })

  it('is true while the kiro_login source is on', () => {
    expect(relayTeamCrew(body('available'))).toBe(true)
    expect(relayTeamCrew(body('degraded'))).toBe(true)
  })

  it('is false without the source, or with no mode read', () => {
    expect(relayTeamCrew(body('unavailable'))).toBe(false)
    expect(relayTeamCrew({ ...body('available'), sources: undefined })).toBe(false)
    expect(relayTeamCrew(undefined)).toBe(false)
  })
})
