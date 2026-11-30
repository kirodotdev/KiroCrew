import { describe, it, expect, afterEach } from 'vitest'
import { queryClient } from './queryClient'
import type { AcceptedWork, SharedDecision } from './sharedCrew'
import {
  isAcceptedWork,
  isUnknownPrincipal,
  limitScope,
  membershipPointer,
  mergeDecision,
  mergeWork,
  messageAuthor,
  bylineFor,
  bylineSelfId,
  queueEntryAuthor,
  continuesAuthorRun,
  setupPathStates,
  sharedAccessConfigured,
  ALL_UNAVAILABLE,
  principalInitials,
  principalName,
  SHARED_CREW_MODE_KEY,
  heldLinks,
  distinctPeopleCount,
  personSource,
  soleSource,
  waitingInvites,
  type PeopleRow,
} from './sharedCrewUi'
import type { TailscaleInvite } from './sharedCrewInvites'
import { connectionSources, consoleUrl, type CrewModeResponse } from './sharedCrewMode'

const work = (over: Partial<AcceptedWork> = {}): AcceptedWork => ({
  work_id: 'w1', session_key: 's1', operation: 'chat_turn', state: 'queued', revision: 1,
  accepted_at: 100, expires_at: 200, deadline_at: null, reason: null, ...over,
})

const person = (name: string, login = '') => ({ id: 'p_' + 'a'.repeat(32), kind: 'human' as const, display: { name, login, captured_at: null } })

describe('mergeWork', () => {
  it('keeps one row per work id and never moves backwards', () => {
    let list = mergeWork([], work({ revision: 1 }))
    list = mergeWork(list, work({ revision: 3, state: 'running' }))
    // A replayed older frame after a reconnect changes nothing.
    list = mergeWork(list, work({ revision: 2, state: 'queued' }))
    list = mergeWork(list, work({ revision: 3, state: 'running' }))
    expect(list).toHaveLength(1)
    expect(list[0].state).toBe('running')
    expect(list[0].revision).toBe(3)
  })

  it('appends a different work id', () => {
    const list = mergeWork([work()], work({ work_id: 'w2' }))
    expect(list.map(w => w.work_id)).toEqual(['w1', 'w2'])
  })
})

describe('mergeDecision', () => {
  const d = (revision: number, state: SharedDecision['state']): SharedDecision => ({
    decision_id: 'd1', kind: 'approval', session_key: 's1', state, revision,
    initiator: person('Alice'), responder: state === 'resolved' ? person('Bob') : null,
    outcome: state === 'resolved' ? 'approved' : '', resolved_at: null,
  })
  it('lets a resolved decision replace pending, not the reverse', () => {
    let list = mergeDecision([], d(1, 'pending'))
    list = mergeDecision(list, d(2, 'resolved'))
    list = mergeDecision(list, d(1, 'pending'))
    expect(list).toHaveLength(1)
    expect(list[0].state).toBe('resolved')
  })
})

describe('principals', () => {
  it('reads Unknown for the unknown principal and missing data', () => {
    expect(isUnknownPrincipal(null)).toBe(true)
    expect(isUnknownPrincipal({ id: 'p_unknown', kind: 'unknown', display: { name: '', login: '', captured_at: null } })).toBe(true)
    expect(principalName({ id: 'p_unknown', kind: 'unknown', display: { name: 'Mallory', login: '', captured_at: null } })).toBe('')
  })

  describe('an owner known only by this machine name', () => {
    afterEach(() => { queryClient.removeQueries({ queryKey: SHARED_CREW_MODE_KEY }) })
    const seed = (owner_label: string, owner_label_is_machine: boolean) =>
      queryClient.setQueryData(SHARED_CREW_MODE_KEY, { owner_label, owner_label_is_machine } as Partial<CrewModeResponse>)

    it('reads Crew owner on every surface, initials included', () => {
      seed('ip-10-0-0-1.ec2.internal', true)
      expect(principalName(person('ip-10-0-0-1.ec2.internal'))).toBe('Crew owner')
      expect(principalInitials(person('ip-10-0-0-1.ec2.internal'))).toBe('CO')
      // A teammate with a login keeps their name even if it matches.
      expect(principalName(person('ip-10-0-0-1.ec2.internal', 'ann@example.test'))).toBe('ip-10-0-0-1.ec2.internal')
    })

    it('keeps the name while it is a person name or no mode is known', () => {
      expect(principalName(person('Studio Mac'))).toBe('Studio Mac')
      seed('bo@kiro.example', false)
      expect(principalName(person('bo@kiro.example'))).toBe('bo@kiro.example')
    })
  })

  it('falls back to the login and builds initials without fetching anything', () => {
    expect(principalName(person('', 'alice@example.test'))).toBe('alice@example.test')
    expect(principalInitials(person('Ada Lovelace'))).toBe('AL')
    expect(principalInitials(person('', 'bob@example.test'))).toBe('BO')
    expect(principalInitials(null)).toBe('?')
  })

  it('builds initials from the part of an email before the @, or from a handle', () => {
    // A Tailscale login with no display name is shown as the email itself.
    expect(principalInitials(person('', 'priyashah@example.com'))).toBe('PR')
    expect(principalInitials(person('jordan.lee@example.com'))).toBe('JL')
    expect(principalInitials(person('', 'sam_okafor@example.com'))).toBe('SO')
    // A bare handle, with and without a separator.
    expect(principalInitials(person('priyashah'))).toBe('PR')
    expect(principalInitials(person('samokafor'))).toBe('SA')
    expect(principalInitials(person('jordan-lee'))).toBe('JL')
    // A relay label: a display name, an email, or the id fallback with spaces.
    expect(principalInitials(person('Ada Lovelace'))).toBe('AL')
    expect(principalInitials(person('ada.lovelace@example.com'))).toBe('AL')
    expect(principalInitials(person('Kiro user ...a1b2c3'))).toBe('KU')
  })

  it('never crashes on a one-letter, separator-only or empty label', () => {
    expect(principalInitials(person('x'))).toBe('X')
    expect(principalInitials(person('', 'x@example.com'))).toBe('X')
    expect(principalInitials(person('@'))).toBe('?')
    expect(principalInitials(person('._-'))).toBe('?')
    expect(principalInitials(person('', ''))).toBe('?')
  })

  it('reads a server-stamped message author and ignores garbage', () => {
    expect(messageAuthor({ author: { id: 'p_x', kind: 'human', display: { name: 'Ann' } } })?.display.name).toBe('Ann')
    expect(messageAuthor({ author: 'Ann' })).toBeNull()
    expect(messageAuthor({ author: { kind: 'human' } })).toBeNull()
    expect(messageAuthor(undefined)).toBeNull()
    expect(messageAuthor({ author: { id: 'p_x', kind: 'admin', display: {} } })?.kind).toBe('unknown')
  })
})

describe('limits', () => {
  it('names whose limit holds a refusal', () => {
    expect(limitScope('principal_active_limit')).toBe('principal')
    expect(limitScope('crew_queue_full')).toBe('crew')
    expect(limitScope(null)).toBeNull()
  })

  it('prefers the capacity answer over the reason', () => {
    const cap = { limiting_scope: 'crew' } as Parameters<typeof limitScope>[1]
    expect(limitScope('principal_active_limit', cap)).toBe('crew')
  })

  it('recognises an accepted work body', () => {
    expect(isAcceptedWork(work())).toBe(true)
    expect(isAcceptedWork({ work_id: 'w' })).toBe(false)
    expect(isAcceptedWork(null)).toBe(false)
  })

  it('never turns a membership link into anything but a closed id', () => {
    expect(membershipPointer('tailscale_admin')).toBe('tailscale_admin')
    expect(membershipPointer('console')).toBe('console')
    expect(membershipPointer('')).toBeNull()
    expect(membershipPointer('https://evil.example/' as never)).toBeNull()
  })
})

describe('message bylines', () => {
  const person = (id: string, kind: 'human' | 'unknown' = 'human') => ({ id, kind, display: { name: id, login: '', captured_at: null } })

  it('leaves only the viewer\'s own messages unlabelled', () => {
    const self = bylineSelfId(person('p_viewer'))
    expect(self).toBe('p_viewer')
    expect(bylineFor(person('p_viewer'), self)).toBeNull()
  })

  it('names the session creator to a viewer who did not create it', () => {
    const self = bylineSelfId(person('p_viewer'))
    expect(bylineFor(person('p_creator'), self)?.id).toBe('p_creator')
    expect(bylineFor(person('p_bob'), self)?.id).toBe('p_bob')
  })

  it('nobody stands in for a viewer who is not known yet', () => {
    expect(bylineSelfId(undefined)).toBe('')
    expect(bylineSelfId(null)).toBe('')
    expect(bylineSelfId(person('unknown', 'unknown'))).toBe('')
  })

  it('names every stamped message while the viewer is not known', () => {
    // Never the reader's own by default: a teammate reading the creator's
    // session must not see the creator's messages drawn as theirs.
    expect(bylineFor(person('p_creator'), '')?.id).toBe('p_creator')
    expect(bylineFor(person('p_bob'), '')?.id).toBe('p_bob')
  })

  it('an Unknown author stays Unknown and is labelled', () => {
    expect(bylineFor(person('unknown', 'unknown'), 'p_viewer')?.kind).toBe('unknown')
    expect(bylineFor(person('unknown', 'unknown'), '')?.kind).toBe('unknown')
  })

  it('labels nothing without an author stamp', () => {
    expect(bylineFor(null, 'p_viewer')).toBeNull()
    expect(bylineFor(null, '')).toBeNull()
  })

  it('reads a queue entry\'s author the way a sent row\'s is read', () => {
    expect(queueEntryAuthor({ author: { id: 'p_bob', kind: 'human', display: { name: 'Bob' } } }).author?.id).toBe('p_bob')
    expect(queueEntryAuthor({ author: { id: '' } })).toEqual({})
    expect(queueEntryAuthor({ sendId: 's1' })).toEqual({})
    expect(queueEntryAuthor(undefined)).toEqual({})
    expect(queueEntryAuthor('author')).toEqual({})
  })

  describe('continuesAuthorRun', () => {
    const user = (id: string | null, kind: 'human' | 'unknown' = 'human') => ({ role: 'user', meta: id ? { author: person(id, kind) } : {} })
    const row = (role: string, extra: Record<string, unknown> = {}) => ({ role, ...extra })
    const at = (rows: Array<{ role: string; meta?: Record<string, unknown> }>) => rows.map((_, i) => continuesAuthorRun(rows, i))

    it('continues on the same author and breaks on a new one', () => {
      expect(at([user('p_a'), user('p_a'), user('p_b'), user('p_a'), user('p_a')])).toEqual([false, true, false, false, true])
    })

    it('breaks on any drawn row between: an agent reply, a tool line, a notice, a system card', () => {
      for (const between of [row('assistant'), row('tool'), row('notice'), row('system', { kind: 'stop_event' }), row('system', { meta: { kind: 'skill_load' } })]) {
        expect(at([user('p_a'), between, user('p_a')])[2]).toBe(false)
      }
    })

    it('reads past state rows no surface draws', () => {
      expect(at([user('p_a'), row('done'), row('queued'), user('p_a')])[3]).toBe(true)
    })

    it('never continues an unstamped or an Unknown author', () => {
      expect(at([user(null), user(null)])).toEqual([false, false])
      expect(at([user('unknown', 'unknown'), user('unknown', 'unknown')])).toEqual([false, false])
      expect(at([user(null), user('p_a')])).toEqual([false, false])
    })

    it('a steer above, retracted or confirmed, draws no byline, so the next message names its sender', () => {
      const steer = (steerState: string) => ({ role: 'user', meta: { author: person('p_a'), steer: true, steerState } })
      for (const state of ['retracted', 'settled', 'written']) {
        expect(at([steer(state), user('p_a')])[1]).toBe(false)
      }
    })

    it('an app\'s send above is labelled with the app, so the next message names its sender', () => {
      const appSend = { role: 'user', meta: { author: person('p_a'), turnActor: 'app', appLabel: 'notes/1' } }
      expect(at([appSend, user('p_a')])[1]).toBe(false)
    })
  })
})

describe('shared-access setup paths', () => {
  it('an older gateway reads as no path configured', () => {
    expect(sharedAccessConfigured(ALL_UNAVAILABLE)).toBe(false)
    expect(setupPathStates(ALL_UNAVAILABLE).kiro_login.reason).toBe('not_in_this_build')
  })

  it('any available path counts as configured; degraded does not', () => {
    const paths = (tailscale: 'available' | 'degraded') => ({
      ...ALL_UNAVAILABLE,
      setup_paths: {
        tailscale: { state: tailscale, reason: '' as const },
        kiro_login: { state: 'unavailable' as const, reason: 'not_in_this_build' as const },
      },
    })
    expect(sharedAccessConfigured(paths('available'))).toBe(true)
    expect(sharedAccessConfigured(paths('degraded'))).toBe(false)
  })
})

describe('waitingInvites: each person is one row', () => {
  const seen = (login: string): PeopleRow => ({ principal: person('Kyle', login), sources: ['observed'] })
  const member = (login: string): PeopleRow => ({
    ...seen(login),
    member: { alias: '', avatar_id: '', profile_pic_url: '', invite_id: 'i0' },
  })
  const invite = (over: Partial<TailscaleInvite> = {}): TailscaleInvite => ({
    id: 'i1', transport: 'tailscale', kind: 'email', email: 'kyle@example.test', multi_use: false, alias: '', avatar_id: '',
    created_at: 1, status: 'pending', accepted_login: '', ...over,
  })

  it('keeps a pending invite for someone who is not in the list', () => {
    expect(waitingInvites([member('other@example.test')], [invite()]).map(i => i.id)).toEqual(['i1'])
  })

  it('lists every pending email invite the server returns, even for a current member', () => {
    expect(waitingInvites([member('Kyle@Example.test')], [invite({ email: ' kyle@example.test ' })]).map(i => i.id)).toEqual(['i1'])
  })

  it('keeps the invite of a row that is only seen or named, which is not a member', () => {
    expect(waitingInvites([seen('kyle@example.test')], [invite()]).map(i => i.id)).toEqual(['i1'])
    expect(waitingInvites([{ ...seen('kyle@example.test'), sources: ['tailscale_share'] }], [invite()]).map(i => i.id)).toEqual(['i1'])
  })

  it('lists an accepted invite until its accepting login is a current member, so a share outliving a removal stays removable', () => {
    const accepted = invite({ status: 'accepted', accepted_login: 'Kyle@Example.test' })
    expect(waitingInvites([], [accepted]).map(i => i.id)).toEqual(['i1'])
    expect(waitingInvites([seen('other@example.test')], [accepted]).map(i => i.id)).toEqual(['i1'])
    // A person removed through another invite is seen but no member: this share is still live.
    expect(waitingInvites([seen('kyle@example.test')], [accepted]).map(i => i.id)).toEqual(['i1'])
    expect(waitingInvites([member('kyle@example.test')], [accepted])).toEqual([])
  })

  it('leaves a link invite to the invite dialog, since it names nobody', () => {
    expect(waitingInvites([member('kyle@example.test')], [invite({ id: 'l1', kind: 'link', email: '' })])).toEqual([])
  })

  it('takes invites from any sharing path', () => {
    const other = { ...invite({ id: 's1' }), transport: 'ssm' } as unknown as TailscaleInvite
    expect(waitingInvites([], [invite(), other]).map(i => i.id)).toEqual(['i1', 's1'])
  })

  it('a member row with no login matches no invite', () => {
    expect(waitingInvites([member('')], [invite()]).map(i => i.id)).toEqual(['i1'])
  })
})

describe('heldLinks: a link stays removable until its person is a member', () => {
  const member = (login: string): PeopleRow => ({
    principal: person('Kyle', login), sources: ['observed'], member: { alias: '', avatar_id: '', profile_pic_url: '', invite_id: 'l1' },
  })
  const link = (over: Partial<TailscaleInvite> = {}): TailscaleInvite => ({
    id: 'l1', transport: 'tailscale', kind: 'link', email: '', multi_use: false, alias: '', avatar_id: '', created_at: 1,
    status: 'pending', accepted_login: '', ...over,
  })

  it('keeps a reusable link and a single-use link nobody used', () => {
    expect(heldLinks([], [link({ multi_use: true, status: 'accepted' }), link({ id: 'l2' })]).map(i => i.id)).toEqual(['l1', 'l2'])
  })

  it('keeps an accepted single-use link until its accepting login is a member', () => {
    const accepted = link({ status: 'accepted', accepted_login: 'Kyle@Example.test' })
    expect(heldLinks([], [accepted]).map(i => i.id)).toEqual(['l1'])
    expect(heldLinks([member('kyle@example.test')], [accepted])).toEqual([])
  })

  it('never lists an email invite', () => {
    expect(heldLinks([], [link({ kind: 'email', email: 'a@example.test' })])).toEqual([])
  })
})

describe('connection sources and their people', () => {
  const rowOf = (id: string, login: string, over: Partial<PeopleRow> = {}): PeopleRow => ({
    principal: { id, kind: 'human', display: { name: login, login, captured_at: null } }, sources: ['observed'], ...over,
  })

  it('names the source each row came in through, from its provenance', () => {
    expect(personSource(rowOf('a', 'a', { provenance: 'tailscale_serve' }))).toBe('tailscale')
    expect(personSource(rowOf('a', 'a', { provenance: 'tailscale_listener' }))).toBe('tailscale')
    expect(personSource(rowOf('a', 'a', { sources: ['tailscale_share'] }))).toBe('tailscale')
    expect(personSource(rowOf('a', 'a', { provenance: 'ssm_invite' }))).toBe('ssm')
    expect(personSource(rowOf('a', 'a', { provenance: 'kiro_relay' }))).toBe('kiro_login')
    expect(personSource(rowOf('a', 'a', { sources: ['directory'] }))).toBe('organization')
    // At this machine: no source, whatever else is on.
    expect(personSource(rowOf('a', 'a', { provenance: 'local_operator' }))).toBeNull()
    expect(personSource(rowOf('a', 'a', { provenance: 'local_operator' }), 'kiro_login')).toBeNull()
    // A creator read back with no provenance takes the one source that is on, else none.
    expect(personSource(rowOf('a', 'a', { sources: ['session_creator'], provenance: 'none' }))).toBeNull()
    expect(personSource(rowOf('a', 'a', { sources: ['session_creator'], provenance: 'none' }), 'kiro_login')).toBe('kiro_login')
    expect(soleSource(['kiro_login'])).toBe('kiro_login')
    expect(soleSource(['kiro_login', 'tailscale'])).toBeNull()
    expect(soleSource([])).toBeNull()
  })

  it('counts one person once across sources, by login, case-insensitively', () => {
    expect(distinctPeopleCount([
      rowOf('t', 'Priya@example.test', { provenance: 'tailscale_serve' }),
      rowOf('r', 'priya@example.test', { provenance: 'kiro_relay' }),
      rowOf('x', ''),
      rowOf('y', ''),
    ])).toBe(3)
  })

  it('counts the owner at this machine and over the relay once, by the e-mail label, when no login is sent', () => {
    const labelled = (id: string, name: string, over: Partial<PeopleRow>): PeopleRow => ({
      principal: { id, kind: 'human', display: { name, login: '', captured_at: null } }, sources: ['observed'], ...over,
    })
    expect(distinctPeopleCount([
      labelled('p_local', 'owner@example.test', { provenance: 'local_operator', is_owner: true }),
      labelled('p_relay', 'Owner@example.test', { provenance: 'kiro_relay' }),
      labelled('p_mate', 'mate@example.test', { provenance: 'none', sources: ['session_creator'] }),
    ])).toBe(2)
  })

  it('counts an e-mail once whether it is the login or the label', () => {
    const local: PeopleRow = { principal: { id: 'p_local', kind: 'human', display: { name: 'owner@example.test', login: '', captured_at: null } }, sources: ['observed'], provenance: 'local_operator', is_owner: true }
    const tailnet: PeopleRow = { principal: { id: 'p_ts', kind: 'human', display: { name: 'Owner', login: 'Owner@example.test', captured_at: null } }, sources: ['observed'], provenance: 'tailscale_serve' }
    expect(distinctPeopleCount([local, tailnet])).toBe(1)
  })

  it('never merges two people who only share a display name', () => {
    const named = (id: string): PeopleRow => ({
      principal: { id, kind: 'human', display: { name: 'Alex', login: '', captured_at: null } }, sources: ['observed'], provenance: 'kiro_relay',
    })
    expect(distinctPeopleCount([named('p_a'), named('p_b')])).toBe(2)
  })

  it('counts each card from the list rows under its chip once the rows are read', () => {
    const mode = { mode: 'network', sources: [
      { id: 'tailscale', state: 'unavailable', reason: 'not_configured', people: 0 },
      { id: 'kiro_login', state: 'available', reason: '', people: 1 },
    ] } as unknown as CrewModeResponse
    const rows: PeopleRow[] = [
      rowOf('p_local', 'owner', { provenance: 'local_operator', is_owner: true }),
      rowOf('p_relay', 'owner', { provenance: 'kiro_relay' }),
      rowOf('p_mate', 'mate', { provenance: 'none', sources: ['session_creator'] }),
    ]
    expect(connectionSources(mode, ALL_UNAVAILABLE, rows).find(s => s.id === 'kiro_login')?.people).toBe(2)
    // Not read: the gateway's own count.
    expect(connectionSources(mode, ALL_UNAVAILABLE, null).find(s => s.id === 'kiro_login')?.people).toBe(1)
  })

  it('reads the sources the gateway sends, and derives them on an older gateway', () => {
    const mode = { mode: 'network', adapters: { tailscale: { state: 'available', reason: '' } } } as unknown as CrewModeResponse
    const derived = connectionSources(mode, ALL_UNAVAILABLE, [rowOf('t', 't', { provenance: 'tailscale_serve' })])
    expect(derived.map(s => [s.id, s.state, s.people])).toEqual([
      ['tailscale', 'available', 1], ['ssm', 'unavailable', 0], ['organization', 'unavailable', 0], ['kiro_login', 'unavailable', 0],
    ])
    const sent = connectionSources({ ...mode, sources: [{ id: 'kiro_login', state: 'available', reason: '', people: 4 }] }, ALL_UNAVAILABLE, null)
    expect(sent.find(s => s.id === 'kiro_login')).toEqual({ id: 'kiro_login', state: 'available', reason: '', people: 4 })
  })

  it('links a validated Console in any mode, and never an unsafe one', () => {
    const body = (url: string) => ({ mode: 'network', console: { state: 'available', url } }) as unknown as CrewModeResponse
    expect(consoleUrl(body('https://console.example.test/c'))).toBe('https://console.example.test/c')
    expect(consoleUrl(body('javascript:alert(1)'))).toBe('')
    expect(consoleUrl({ ...body('https://console.example.test/c'), console: { state: 'not_offered', url: 'https://console.example.test/c' } })).toBe('')
  })
})
