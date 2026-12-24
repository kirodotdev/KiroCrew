/**
 * Test: remote-instance live sessions become mergeable rows, and the preview flag
 * gates the WIRE rather than the render.
 *
 * The load-bearing properties are about blast radius and units, not shape:
 *  - flag OFF issues NO request at all. This hook runs inside `ChatSidebar`, which
 *    every dashboard user mounts, so a version that fetched and discarded rows
 *    would put every user's instances on the wire for an opt-in preview.
 *  - a DISCONNECTED instance is never queried (the proxy would 503 it).
 *  - one unreachable instance contributes no rows and lands in `failed`, while
 *    every other instance's rows still arrive — one dead tunnel cannot empty the
 *    list, which is the objection that sank an earlier fully-merged design.
 *  - the peer's ISO ladder (`last_turn_ts` / `last_ts` / `created`) is passed
 *    through VERBATIM and NOTHING is derived from it: `slotActivityTs` already
 *    collapses that ladder for ranking, the date header and the row label alike,
 *    so a derived epoch field would be a second definition of the same thing.
 *    Asserted through `lastActivityEpoch` — the function the list ranks on — so
 *    these cases pin the ORDERING the ladder produces rather than an intermediate
 *    field's existence. `last_message` is NOT a timestamp: it is an 80-char
 *    message preview, so synthesizing a sort key from it put a string where a
 *    number belongs and NaN-poisoned the whole merged list's sort.
 *  - the row carries `peer_id` / `peer_name` and NOT `instance_id`, which is what
 *    makes the sidebar's badge and remote-activation path fire. #7104's own spec
 *    asserts the badge's classes, so this one asserts the data that reaches it.
 *    The absence assertion is the load-bearing half: `instance_id` on a live
 *    `Slot` means a LOCAL session that DISPATCHES its turns to a peer, so a row
 *    carrying both would be read by ChatSidebar as remote-executed as well as
 *    peer-owned — and a peer slot that is itself bound to a THIRD machine would
 *    have that binding overwritten with the peer that merely answered.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, renderHook, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'

const { listInstancesMock, instanceChatSlotsMock } = vi.hoisted(() => ({
  listInstancesMock: vi.fn(),
  instanceChatSlotsMock: vi.fn(),
}))

vi.mock('../api/client', () => ({
  api: { listInstances: listInstancesMock, instanceChatSlots: instanceChatSlotsMock },
}))

import { crewBadge, crewGroupsFor, useInstanceSessions } from '../hooks/useInstanceSessions'
import { attachReport, type ErrorReport } from '../utils/errorReport'
import { lastActivityEpoch } from '../pages/chat/sessionOrder'
import type { InstanceView } from '../api/client'

const CONNECTED = { id: 'astro', name: 'astro', status: { state: 'connected' } }
const OFFLINE = { id: 'chick', name: 'chick', status: { state: 'disconnected' } }

/** The caller owns the `['instances']` query, so the hook is handed the list it
 *  already holds. Passing it in is the property under test in
 *  `never opens its own instances query`: a second observer on that key notified
 *  the sidebar twice per cache write, and one such render landing mid-rename
 *  cancelled the edit. */
function renderInstanceSessions(
  enabled: boolean,
  instances: unknown[] = [],
  instancesUnanswered = false,
) {
  return renderHook(
    () => useInstanceSessions(enabled, instances as InstanceView[], instancesUnanswered),
    { wrapper },
  )
}

function wrapper({ children }: { children: ReactNode }) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return <QueryClientProvider client={qc}>{children}</QueryClientProvider>
}

beforeEach(() => vi.clearAllMocks())

/** A poll's rejection with its report pinned, as `apiFailure` throws it. */
function refusal(message: string, id: string, code = 'proxy_peer_not_connected'): Error {
  const report: ErrorReport = {
    id, at: 0, route: '/', source: 'api', message, status: 503, code,
    endpoint: '/api/instances/astro/chat-slots',
  }
  return attachReport(new Error(message), report)
}

describe('useInstanceSessions', () => {
  it('issues NO request while the preview flag is off', async () => {
    const { result } = renderInstanceSessions(false, [CONNECTED])
    await waitFor(() => expect(result.current.rows).toHaveLength(0))
    // The gate is the wire, not the render.
    expect(instanceChatSlotsMock).not.toHaveBeenCalled()
  })

  it('never opens its own instances query', async () => {
    instanceChatSlotsMock.mockResolvedValue([
      { key: 'chat-1', title: 'from the caller’s list', last_turn_ts: '2026-08-31T14:00:00Z' },
    ])
    const { result } = renderInstanceSessions(true, [CONNECTED])

    await waitFor(() => expect(result.current.rows).toHaveLength(1))
    // The caller already holds `['instances']`; a second observer on the same key
    // re-rendered the whole sidebar on every cache write.
    expect(listInstancesMock).not.toHaveBeenCalled()
  })

  it('reports the caller’s unanswered instances list as loading', async () => {
    const { result } = renderInstanceSessions(true, [], true)
    await waitFor(() => expect(result.current.loading).toBe(true))
    expect(result.current.rows).toHaveLength(0)
  })

  it('maps a connected instance’s slots onto rows the sessions list can render', async () => {
    instanceChatSlotsMock.mockResolvedValue([
      { key: 'chat-1', title: 'deploy checklist', agent: 'kirocrew', last_turn_ts: '2026-08-31T14:35:00Z', last_ts: '2026-08-31T14:36:00Z', created: '2026-08-20T09:00:00Z', running: true },
    ])
    const { result } = renderInstanceSessions(true, [CONNECTED])

    await waitFor(() => expect(result.current.rows).toHaveLength(1))
    const row = result.current.rows[0]
    expect(row.key).toBe('chat-1')
    expect(row.title).toBe('deploy checklist')
    expect(row.peer_id).toBe('astro')
    expect(row.peer_name).toBe('astro')
    // NOT `instance_id`: that field means the opposite direction of travel (a
    // local slot whose turns run on a peer), and stamping it here would both
    // collide with ~two dozen ChatSidebar predicates and clobber a peer slot's
    // own third-machine binding.
    expect(row).not.toHaveProperty('instance_id')
    expect(row).not.toHaveProperty('instance_name')
    expect(row.running).toBe(true)
    // The ISO ladder is forwarded RAW, with nothing derived from it: ranking, the
    // date-segment header and the row label all go through `slotActivityTs`, so a
    // derived epoch field would only be a second copy of the same ladder.
    expect(row.last_turn_ts).toBe('2026-08-31T14:35:00Z')
    expect(row.last_ts).toBe('2026-08-31T14:36:00Z')
    expect(row.created).toBe('2026-08-20T09:00:00Z')
    expect(row).not.toHaveProperty('modified')
    // last_turn_ts wins the ladder, not last_ts (which advances on tool calls) —
    // asserted through the function the list actually ranks on.
    expect(lastActivityEpoch(row)).toBe(Date.parse('2026-08-31T14:35:00Z') / 1000)
    expect(result.current.failed).toEqual([])
    // No citation on the wire stays ABSENT, not `parent: undefined` or `null`, so
    // the row reads the way a citation-less local slot does to a presence test.
    expect(row).not.toHaveProperty('parent')
    expect(row).not.toHaveProperty('lineage_pending')
  })

  it('forwards the creator citation so the conductor lane can nest a peer row', async () => {
    // The lane resolves `parent.key` against rows of the same `peer_id`. Without
    // this field every session a peer's conductor opened rendered top-level here
    // as a stray while the peer's own sidebar nested it.
    instanceChatSlotsMock.mockResolvedValue([
      { key: 'lead', title: 'Lead' },
      { key: 'w1', title: 'Worker', parent: { slot: 'lead', key: 'lead' } },
      { key: 'w2', title: 'Provisional', parent: { key: 'lead' }, lineage_pending: true },
    ])
    const { result } = renderInstanceSessions(true, [CONNECTED])

    await waitFor(() => expect(result.current.rows).toHaveLength(3))
    const byKey = new Map(result.current.rows.map(r => [r.key, r]))
    // Both halves cross when present: `key` is what the lane nests on, `slot` is
    // what the orphan glyph and the move baseline read.
    expect(byKey.get('w1')?.parent).toEqual({ slot: 'lead', key: 'lead' })
    expect(byKey.get('w1')).not.toHaveProperty('lineage_pending')
    expect(byKey.get('w2')?.parent).toEqual({ key: 'lead' })
    expect(byKey.get('w2')?.lineage_pending).toBe(true)
    expect(byKey.get('lead')).not.toHaveProperty('parent')
  })

  it('keeps a peer Crew Mode root as one, and only the literal true', async () => {
    instanceChatSlotsMock.mockResolvedValue([
      { key: 'crew', title: 'Crew chat', crew_mode_root: true },
      { key: 'member', title: 'A crew member', crew_root: 'crew' },
      { key: 'plain', title: 'Plain' },
      { key: 'loose', title: 'Loose', crew_mode_root: 'yes', crew_root: 7 },
    ])
    const { result } = renderInstanceSessions(true, [CONNECTED])
    await waitFor(() => expect(result.current.rows).toHaveLength(4))
    const byKey = new Map(result.current.rows.map(r => [r.key, r]))
    expect(byKey.get('crew')?.crew_mode_root).toBe(true)
    // A crew member's root key crosses as a string only, so the person's lists can
    // leave a peer's crew members out the way they leave local ones out.
    expect(byKey.get('member')?.crew_root).toBe('crew')
    expect(byKey.get('plain')).not.toHaveProperty('crew_mode_root')
    expect(byKey.get('plain')).not.toHaveProperty('crew_root')
    expect(byKey.get('loose')).not.toHaveProperty('crew_mode_root')
    expect(byKey.get('loose')).not.toHaveProperty('crew_root')
  })

  it('drops a citation with no string half instead of letting the lane dereference it', async () => {
    instanceChatSlotsMock.mockResolvedValue([
      { key: 'a', parent: 'lead' },
      { key: 'b', parent: { key: { nested: 1 } } },
      { key: 'c', parent: { slot: 7, key: null } },
      { key: 'd', parent: null },
      { key: 'e', lineage_pending: 'yes' },
    ])
    const { result } = renderInstanceSessions(true, [CONNECTED])

    await waitFor(() => expect(result.current.rows).toHaveLength(5))
    for (const r of result.current.rows) {
      expect(r).not.toHaveProperty('parent')
      expect(r).not.toHaveProperty('lineage_pending')
    }
  })

  it('keeps the orphan citation (slot without key) so the lane can draw who opened the row', async () => {
    instanceChatSlotsMock.mockResolvedValue([{ key: 'w', parent: { slot: 'gone' } }])
    const { result } = renderInstanceSessions(true, [CONNECTED])

    await waitFor(() => expect(result.current.rows).toHaveLength(1))
    expect(result.current.rows[0].parent).toEqual({ slot: 'gone' })
  })

  it('forwards ancestor, which is what tells the pair apart on a re-parented peer row', async () => {
    // Without it the lane gets a key and a slot that disagree and no reason they do,
    // so it reads the nesting as ordinary and drops the closed-creator glyph: a
    // peer's crew looks like sessions the lead opened itself, and the cross-gateway
    // lane answers differently from the local one about the same fact.
    instanceChatSlotsMock.mockResolvedValue([
      { key: 'lead', title: 'Lead' },
      { key: 'w1', title: 'Worker', parent: { slot: 'mid', key: 'lead', ancestor: true } },
      // Not a literal `true`, so it does not survive the boundary.
      { key: 'w2', title: 'Other', parent: { slot: 'mid', key: 'lead', ancestor: 'yes' } },
    ])
    const { result } = renderInstanceSessions(true, [CONNECTED])

    await waitFor(() => expect(result.current.rows).toHaveLength(3))
    const byKey = new Map(result.current.rows.map(r => [r.key, r]))
    expect(byKey.get('w1')?.parent).toEqual({ slot: 'mid', key: 'lead', ancestor: true })
    expect(byKey.get('w2')?.parent).toEqual({ slot: 'mid', key: 'lead' })
  })

  it('forwards a peer nest edge as via nest, and nothing else under that name', async () => {
    instanceChatSlotsMock.mockResolvedValue([
      { key: 'lead', title: 'Lead' },
      { key: 'h1', title: 'Helper', parent: { slot: 'lead', key: 'lead', via: 'nest' } },
      { key: 'h2', title: 'Other', parent: { slot: 'lead', key: 'lead', via: 'creator' } },
    ])
    const { result } = renderInstanceSessions(true, [CONNECTED])

    await waitFor(() => expect(result.current.rows).toHaveLength(3))
    const byKey = new Map(result.current.rows.map(r => [r.key, r]))
    expect(byKey.get('h1')?.parent).toEqual({ slot: 'lead', key: 'lead', via: 'nest' })
    expect(byKey.get('h2')?.parent).toEqual({ slot: 'lead', key: 'lead' })
  })

  it('preserves row identity across unrelated rerenders after query data settles', async () => {
    instanceChatSlotsMock.mockResolvedValue([
      { key: 'chat-1', title: 'stable row', last_turn_ts: '2026-08-31T14:00:00Z' },
    ])
    // One frozen array identity, exactly as the sidebar's memoized `instancesList`
    // supplies it — a fresh array each render would legitimately rebuild `rows`.
    const instances = [CONNECTED] as InstanceView[]
    const { result, rerender } = renderHook(
      ({ tick }: { tick: number }) => {
        void tick
        return useInstanceSessions(true, instances)
      },
      { wrapper, initialProps: { tick: 0 } },
    )

    await waitFor(() => expect(result.current.rows).toHaveLength(1))
    const firstRows = result.current.rows
    rerender({ tick: 1 })
    expect(result.current.rows).toBe(firstRows)
  })

  it('never queries a disconnected instance', async () => {
    const { result } = renderInstanceSessions(true, [OFFLINE])

    await waitFor(() => expect(result.current.loading).toBe(false))
    expect(instanceChatSlotsMock).not.toHaveBeenCalled()
    expect(result.current.rows).toHaveLength(0)
  })

  it('contains one unreachable instance without losing the others', async () => {
    instanceChatSlotsMock.mockImplementation((id: string) =>
      id === 'baymax'
        ? Promise.reject(new Error('proxy_peer_not_connected'))
        : Promise.resolve([{ key: 'chat-1', title: 'still here', last_turn_ts: '2026-08-31T14:00:00Z' }]),
    )
    const { result } = renderInstanceSessions(true, [
      CONNECTED, { id: 'baymax', name: 'baymax', status: { state: 'connected' } },
    ])

    await waitFor(() => expect(result.current.failed).toEqual(['baymax']))
    // The healthy instance's row survives the other's failure.
    expect(result.current.rows.map(r => r.title)).toEqual(['still here'])
    // The failing read's OWN text rides along with the name. `failed` says WHICH
    // crew went quiet; `failure` says why, and the banner shows it. The endpoint,
    // HTTP status and backend `code` ride beside it as `failureReport`. Dropping
    // the text flattens a fixable `proxy_peer_not_connected` into an unactionable
    // "unavailable".
    expect(result.current.failure).toBe('proxy_peer_not_connected')
  })

  it('keeps the FIRST failure message, matching failed[0]', async () => {
    // Every peer read goes through the same hub route, so a second failure is
    // nearly always a restatement of the first — and a banner that grows a line
    // per crew buries the one line that matters. `failure` therefore pairs with
    // `failed[0]` rather than concatenating, and the pairing has to hold under
    // out-of-order settlement: the SLOWER crew here is the one listed first.
    // Each error carries its own report, and the report goes with the message:
    // the other crew's report would hand the agent the wrong request.
    instanceChatSlotsMock.mockImplementation((id: string) =>
      id === 'astro'
        ? new Promise((_, reject) =>
            setTimeout(() => reject(refusal('astro said no', 'astro-report')), 20))
        : Promise.reject(refusal('baymax said no', 'baymax-report')),
    )
    const { result } = renderInstanceSessions(true, [
      CONNECTED, { id: 'baymax', name: 'baymax', status: { state: 'connected' } },
    ])

    await waitFor(() => expect(result.current.failed).toEqual(['astro', 'baymax']))
    expect(result.current.failure).toBe('astro said no')
    expect(result.current.failureReport?.id).toBe('astro-report')
  })

  it('keeps one report object while the same failure repeats', async () => {
    // Every failed poll pins a new report (new `id` and `at`). Passed through as
    // is, it would make `combine`'s result unequal on every poll, and the sidebar
    // would re-render each time while the crew stays down.
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const own = ({ children }: { children: ReactNode }) =>
      <QueryClientProvider client={qc}>{children}</QueryClientProvider>
    let code = 'proxy_peer_not_connected'
    let n = 0
    instanceChatSlotsMock.mockImplementation(() => {
      n += 1
      return Promise.reject(refusal('instance is not connected', `poll-${n}`, code))
    })
    const instances = [CONNECTED] as InstanceView[]
    const { result, rerender } = renderHook(
      () => useInstanceSessions(true, instances, false), { wrapper: own },
    )
    await waitFor(() => expect(result.current.failureReport?.id).toBe('poll-1'))
    const first = result.current.failureReport

    // The refetch has settled, so a render now reads the second poll's result.
    await act(async () => { await qc.refetchQueries({ queryKey: ['instance-slots', 'astro'] }) })
    expect(instanceChatSlotsMock).toHaveBeenCalledTimes(2)
    rerender()
    expect(result.current.failureReport).toBe(first)

    // A different failure is a different report.
    code = 'proxy_peer_restarting'
    await act(async () => { await qc.refetchQueries({ queryKey: ['instance-slots', 'astro'] }) })
    await waitFor(() => expect(result.current.failureReport?.id).toBe('poll-3'))
    expect(result.current.failureReport?.code).toBe('proxy_peer_restarting')
  })

  it('names the crew but no message when a rejection carries no Error', async () => {
    // A rejection can carry any value. A non-`Error` reaching the banner as
    // `[object Object]` is worse than saying only which crew went quiet, so the
    // message is dropped and the name is kept.
    instanceChatSlotsMock.mockImplementation(() => Promise.reject({ nope: true }))
    const { result } = renderInstanceSessions(true, [CONNECTED])

    await waitFor(() => expect(result.current.failed).toEqual(['astro']))
    expect(result.current.failure).toBeUndefined()
  })

  it('drops malformed slots rather than emitting keyless rows', async () => {
    instanceChatSlotsMock.mockResolvedValue([
      { key: 'chat-1', title: 'ok' },
      { title: 'no key at all' },
      null,
    ])
    const { result } = renderInstanceSessions(true, [CONNECTED])

    await waitFor(() => expect(result.current.rows).toHaveLength(1))
    expect(result.current.rows[0].key).toBe('chat-1')
  })

  it('drops non-string peer fields instead of letting React render an object', async () => {
    // A peer is a different machine on a possibly different version, so
    // `PeerSlot`'s types are unverified at runtime. An object reaching `title`
    // renders as a React child and throws, taking the sidebar down — so a
    // malformed field must arrive as absent, not as an object.
    instanceChatSlotsMock.mockResolvedValue([
      {
        key: 'chat-1',
        title: {} as unknown as string,
        agent: 42 as unknown as string,
        created: ['nope'] as unknown as string,
        pending_approval: {} as unknown as boolean,
        needs_input: 'yes' as unknown as boolean,
        last_turn_ts: '2026-08-31T14:00:00Z',
      },
    ])
    const { result } = renderInstanceSessions(true, [CONNECTED])

    await waitFor(() => expect(result.current.rows).toHaveLength(1))
    const row = result.current.rows[0]
    expect(row.title).toBeUndefined()
    expect(row.agent).toBeUndefined()
    expect(row.created).toBeUndefined()
    // A truthy non-boolean must not raise a badge or a question the peer never claimed.
    expect(row.pending_approval).toBe(false)
    expect(row.needs_input).toBe(false)
    // The one well-formed field still lands.
    expect(row.last_turn_ts).toBe('2026-08-31T14:00:00Z')
  })

  it('falls through a malformed ladder rung to the next valid one', async () => {
    // `slotActivityTs` picks a rung with `||`, so a truthy non-string would WIN
    // that chain and then parse to NaN, discarding the good `last_ts` behind it —
    // and a NaN reaching the comparator makes every comparison false, leaving the
    // whole merged list arbitrarily ordered rather than misplacing one row. The
    // per-rung `str()` guard is what prevents that, so this asserts through
    // `lastActivityEpoch`, the function the list ranks on, rather than through an
    // intermediate field.
    instanceChatSlotsMock.mockResolvedValue([
      {
        key: 'chat-1',
        last_turn_ts: {} as unknown as string,
        last_ts: '2026-08-31T14:36:00Z',
      },
    ])
    const { result } = renderInstanceSessions(true, [CONNECTED])

    await waitFor(() => expect(result.current.rows).toHaveLength(1))
    const row = result.current.rows[0]
    expect(row.last_turn_ts).toBeUndefined()
    expect(lastActivityEpoch(row)).toBe(new Date('2026-08-31T14:36:00Z').getTime() / 1000)
  })

  it('keeps a crew\'s last rows after it disconnects, and stops asking it', async () => {
    instanceChatSlotsMock.mockResolvedValue([{ key: 'chat-1', title: 'cached row', running: true, pending_approval: true, needs_input: true }])
    const { result, rerender } = renderHook(
      ({ list }: { list: unknown[] }) => useInstanceSessions(true, list as InstanceView[]),
      { wrapper, initialProps: { list: [CONNECTED] } },
    )
    await waitFor(() => expect(result.current.rows).toHaveLength(1))
    const calls = instanceChatSlotsMock.mock.calls.length

    expect(result.current.rows[0].running).toBe(true)
    expect(result.current.rows[0].needs_input).toBe(true)

    rerender({ list: [{ ...CONNECTED, status: { state: 'disconnected' } }] })
    expect(result.current.rows.map(r => r.title)).toEqual(['cached row'])
    // A cached answer carries no live state.
    expect(result.current.rows[0].running).toBe(false)
    expect(result.current.rows[0].pending_approval).toBe(false)
    expect(result.current.rows[0].needs_input).toBe(false)
    expect(result.current.failed).toEqual([])
    expect(instanceChatSlotsMock.mock.calls.length).toBe(calls)
  })
})

describe('crew groups', () => {
  it('badges the tunnel states it can name, with disconnected and stopped as offline', () => {
    expect(crewBadge('connected')).toBe('online')
    expect(crewBadge('connecting')).toBe('reconnecting')
    expect(crewBadge('error')).toBe('error')
    expect(crewBadge('disconnected')).toBe('offline')
    expect(crewBadge('stopped')).toBe('offline')
    expect(crewBadge(undefined)).toBeNull()
  })

  it('groups a listable crew, and an offline one only while a row belongs to it', () => {
    const list = [CONNECTED, OFFLINE] as unknown as InstanceView[]
    expect(crewGroupsFor(list, []).map(g => g.id)).toEqual(['astro'])
    const relay = { executor: 'remote', instance_id: 'chick' }
    expect(crewGroupsFor(list, [relay])).toEqual([
      { id: 'astro', name: 'astro', badge: 'online', offline: false, disabled: false },
      { id: 'chick', name: 'chick', badge: 'offline', offline: true, disabled: false },
    ])
    expect(crewGroupsFor([], [relay, { peer_id: 'astro' }])).toEqual([])
  })

  it('keeps a group for a disabled crew with no rows, badged disabled', () => {
    const list = [{ ...OFFLINE, disabled: true }] as unknown as InstanceView[]
    expect(crewGroupsFor(list, [])).toEqual([
      { id: 'chick', name: 'chick', badge: 'disabled', offline: true, disabled: true },
    ])
  })
  it('groups a runner chat only while it has threads, and calls a sleeping runner asleep', () => {
    const chat = { id: 'runner-1', name: 'Plan', connection_method: 'runner' }
    const up = { ...chat, status: { state: 'connected' } }
    const thread = { peer_id: 'runner-1' }
    expect(crewGroupsFor([up] as unknown as InstanceView[], [])).toEqual([])
    expect(crewGroupsFor([up] as unknown as InstanceView[], [thread])).toEqual([
      { id: 'runner-1', name: 'Plan', badge: 'online', offline: false, disabled: false },
    ])
    const asleep = { ...chat, status: { state: 'error', error: 'the runner is asleep', error_code: 'runner_asleep' } }
    expect(crewGroupsFor([asleep] as unknown as InstanceView[], [thread])).toEqual([
      { id: 'runner-1', name: 'Plan', badge: 'asleep', offline: true, disabled: false },
    ])
  })
})
