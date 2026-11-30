import { describe, it, expect } from 'vitest'
import type { PublicPrincipal, SessionAttribution } from './sharedCrew'
import { creatorDisplay, creatorTitle, displayLogin, displayName, NO_OWNER_NAMING, ownerKnownOnlyByMachine, ownerNaming, type CrewModeResponse } from './sharedCrewMode'

const person = (id: string, name: string, login = '', kind: PublicPrincipal['kind'] = 'human'): PublicPrincipal =>
  ({ id, kind, display: { name, login, captured_at: null } })

const HOST = 'ip-172-31-4-9.ec2.internal'
/** The owner's two local ids, stamped with the host name (a team Crew key, no sign-in, no Tailscale). */
const OWNER_APP = person('p_owner_app', HOST)
const OWNER_STARTUP = person('p_owner_startup', HOST)
const TEAMMATE = person('p_ann', 'Ann Lee', 'ann@example.test')
const UNKNOWN = person('p_unknown', '', '', 'unknown')

const MODE = {
  schema_version: 1, mode: 'network', crew_id: 'crew-a',
  team_config: { state: 'not_configured', reason: '', capability: '', cause: '' },
  console: { state: 'not_offered', url: '' }, adapters: {}, workload_identity_ref: 'unavailable',
  owner_label: HOST, owner_ids: ['p_owner_app', 'p_owner_startup'], owner_named_by_machine: true,
} satisfies CrewModeResponse

const BY_MACHINE = ownerNaming(MODE)

describe('ownerNaming', () => {
  it('reads the owner ids and the machine flag from the mode body', () => {
    expect(BY_MACHINE.byMachine).toBe(true)
    expect([...BY_MACHINE.ids]).toEqual(['p_owner_app', 'p_owner_startup'])
  })

  it('names nobody without a mode body, or from an older gateway that sends no owner ids', () => {
    expect(ownerNaming(undefined)).toBe(NO_OWNER_NAMING)
    expect(ownerNaming(null)).toBe(NO_OWNER_NAMING)
    const older = { ...MODE } as Partial<CrewModeResponse>
    delete older.owner_ids
    delete older.owner_named_by_machine
    expect(ownerNaming(older as CrewModeResponse)).toBe(NO_OWNER_NAMING)
  })

  it('a flag that is absent or not true reads as a person-given name', () => {
    expect(ownerNaming({ ...MODE, owner_named_by_machine: undefined }).byMachine).toBe(false)
  })
})

describe('displayName with the owner rule', () => {
  it('reads an owner known only by this machine as Crew owner, under each of their ids', () => {
    expect(displayName(OWNER_APP, BY_MACHINE)).toBe('Crew owner')
    expect(displayName(OWNER_STARTUP, BY_MACHINE)).toBe('Crew owner')
  })

  it('keeps the machine name as the detail, as People does', () => {
    expect(displayLogin(OWNER_APP, BY_MACHINE)).toBe(HOST)
    expect(ownerKnownOnlyByMachine(OWNER_APP, BY_MACHINE)).toBe(true)
  })

  it('keys on the id, so a row stamped with any earlier label of the owner reads the same', () => {
    expect(displayName(person('p_owner_app', 'old-hostname'), BY_MACHINE)).toBe('Crew owner')
  })

  it('an owner with a login e-mail or a Tailscale name reads as stamped', () => {
    const named = ownerNaming({ ...MODE, owner_label: 'bo@kiro.example', owner_named_by_machine: false })
    expect(displayName(person('p_owner_app', 'bo@kiro.example'), named)).toBe('bo@kiro.example')
    expect(displayLogin(person('p_owner_app', 'bo@kiro.example'), named)).toBe('')
    // The owner over Tailscale is a tailnet principal with a login; never machine-named.
    expect(displayName(person('p_owner_ts', 'Bo Boss', 'bo@example.test'), BY_MACHINE)).toBe('Bo Boss')
  })

  it('a teammate and an unknown principal never match, whatever the owner flag says', () => {
    expect(displayName(TEAMMATE, BY_MACHINE)).toBe('Ann Lee')
    expect(displayLogin(TEAMMATE, BY_MACHINE)).toBe('ann@example.test')
    expect(displayName(UNKNOWN, BY_MACHINE)).toBe('')
    expect(ownerKnownOnlyByMachine(person('p_owner_app', '', '', 'unknown'), BY_MACHINE)).toBe(false)
  })

  it('without the mode read (an embedded pane, an older gateway) the owner reads as stamped, as before', () => {
    expect(displayName(OWNER_APP)).toBe(HOST)
    expect(displayName(OWNER_APP, NO_OWNER_NAMING)).toBe(HOST)
    expect(displayLogin(OWNER_APP)).toBe('')
  })

  it('an owner whose stamp carries a login is named by it, never by the machine rule', () => {
    expect(displayName(person('p_owner_app', HOST, 'bo@example.test'), BY_MACHINE)).toBe(HOST)
  })
})

describe('creatorDisplay and creatorTitle with the owner rule', () => {
  const made = (creator: PublicPrincipal): SessionAttribution =>
    ({ creator, trigger: null, availability: 'recorded', created_at: 1 }) as unknown as SessionAttribution

  it('a teammate on the relay reads the owner as Crew owner, with the machine name on hover', () => {
    expect(creatorDisplay(made(OWNER_APP), 'p_ann', BY_MACHINE)).toBe('Crew owner')
    expect(creatorTitle(made(OWNER_APP), 'p_ann', BY_MACHINE)).toBe(`Created by Crew owner (${HOST})`)
  })

  it('the owner reading their own session still reads You', () => {
    expect(creatorDisplay(made(OWNER_APP), 'p_owner_app', BY_MACHINE)).toBe('You')
  })

  it('a teammate creator reads as before', () => {
    expect(creatorDisplay(made(TEAMMATE), 'p_owner_app', BY_MACHINE)).toBe('Ann Lee')
    expect(creatorTitle(made(TEAMMATE), 'p_owner_app', BY_MACHINE)).toBe('Created by Ann Lee (ann@example.test)')
  })
})
