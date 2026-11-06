/**
 * A `refresh` frame refetches the caches its kinds name.
 *
 * The frame names what moved (`history`, `crons`, `agents`, ...). A cron
 * kind refetches only its own caches, plus any listed cache whose last read
 * failed; a rare, unknown or missing kind refetches every listed cache.
 */
import { describe, it, expect, afterEach, beforeEach, vi } from 'vitest'
import { QueryClient, QueryObserver, focusManager } from '@tanstack/react-query'
import { invalidateRefreshQueries, refreshServerStateAfterReconnect, refreshMayChangeRegistry, TURN_END_CRON_REFRESH_MS, __resetTurnEndCronRefreshForTests } from './serverState'
import { crewWebhooksQueryKey } from '../../components/crew/wakesCrew'

const KEYS = [
  ['cron-jobs'], ['crons', 'crew-wake', 'ada'], ['cron-history-all'],
  ['agents-installed'], ['kirocrew-agents'], ['kirocrew-agents', 'members-roster'],
  ['default-agent'], ['agent-templates'], ['workspaces'], ['kirocrewConfig'], ['desktop-agent-state'], ['desktop-agent-config'], ['cloud', 'provisioners'],
  ['resolved-model'], ['agent-resolved-model'], ['artifacts', 'all-tags'], ['artifact-folders'],
]

let qc: QueryClient
let unsubscribe: Array<() => void> = []

afterEach(() => {
  __resetTurnEndCronRefreshForTests()
  vi.useRealTimers()
  for (const u of unsubscribe) u()
  unsubscribe = []
  qc.clear()
})

/** Observe every key with a counting fetcher; `failing` keys reject. */
async function observeAll(failing: string[] = []) {
  qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
  const fetches: Record<string, number> = {}
  for (const key of KEYS) {
    const id = key.join('/')
    fetches[id] = 0
    const observer = new QueryObserver(qc, {
      queryKey: key,
      queryFn: async () => {
        fetches[id] += 1
        if (failing.includes(id)) throw new Error('offline')
        return { id }
      },
    })
    unsubscribe.push(observer.subscribe(() => {}))
  }
  await settle()
  for (const id of Object.keys(fetches)) fetches[id] = 0
  return fetches
}

const settle = () => new Promise(resolve => setTimeout(resolve, 0))
const refetched = (fetches: Record<string, number>) => Object.keys(fetches).filter(id => fetches[id] > 0).sort()

describe('invalidateRefreshQueries', () => {
  it('refetches the cron caches and the template roster for a cron frame', async () => {
    const fetches = await observeAll()
    invalidateRefreshQueries(qc, ['crons'])
    await settle()
    // The roster's `used_by` names the schedules that reference each template.
    expect(refetched(fetches)).toEqual(['agent-templates', 'cron-history-all', 'cron-jobs', 'crons/crew-wake/ada'])
  })

  it('refetches the launches and the crew list for a cloud_launches frame', async () => {
    const fetches = await observeAll()
    const reads: string[] = []
    for (const queryKey of [['cloud', 'launches'], ['cloud', 'launch', 'j1'], ['instances']]) {
      unsubscribe.push(new QueryObserver(qc, {
        queryKey, queryFn: async () => { reads.push(queryKey.join('/')); return 1 },
      }).subscribe(() => {}))
    }
    await settle()
    reads.length = 0
    invalidateRefreshQueries(qc, ['cloud_launches'])
    await settle()
    expect(reads.sort()).toEqual(['cloud/launch/j1', 'cloud/launches', 'instances'])
    expect(refetched(fetches)).toEqual([])
  })

  it('refetches only the voice config for a voice frame', async () => {
    const fetches = await observeAll()
    let voiceReads = 0
    unsubscribe.push(new QueryObserver(qc, {
      queryKey: ['voiceConfig'], queryFn: async () => ({ autoSpeak: ++voiceReads > 0 }),
    }).subscribe(() => {}))
    await settle()
    voiceReads = 0
    invalidateRefreshQueries(qc, ['voice'])
    await settle()
    expect(voiceReads).toBe(1)
    expect(refetched(fetches)).toEqual([])
  })

  it.each([
    ['alone', ['decisions'], ['kirocrewConfig']],
    ['beside a wide kind', ['decisions', 'agents'], KEYS.map(k => k.join('/')).sort()],
  ])('re-reads the three answers behind the Decisions card for a decisions frame %s', async (_label, kinds, others) => {
    const fetches = await observeAll()
    const reads = { decisionsConsent: 0, decisionsProvider: 0 }
    for (const key of ['decisionsConsent', 'decisionsProvider'] as const) {
      unsubscribe.push(new QueryObserver(qc, { queryKey: [key], queryFn: async () => ({ n: ++reads[key] }) }).subscribe(() => {}))
    }
    await settle()
    Object.assign(reads, { decisionsConsent: 0, decisionsProvider: 0 })
    invalidateRefreshQueries(qc, kinds)
    await settle()
    expect(reads).toEqual({ decisionsConsent: 1, decisionsProvider: 1 })
    expect(refetched(fetches)).toEqual(others)
    // Each records an audit row per read, so the end of a turn leaves them alone.
    invalidateRefreshQueries(qc, ['turn_end'])
    await settle()
    expect(reads).toEqual({ decisionsConsent: 1, decisionsProvider: 1 })
  })

  it('re-reads only the points for a decision model that starts or stops failing', async () => {
    const fetches = await observeAll()
    const reads = { decisionsConsent: 0, decisionsProvider: 0 }
    for (const key of ['decisionsConsent', 'decisionsProvider'] as const) {
      unsubscribe.push(new QueryObserver(qc, { queryKey: [key], queryFn: async () => ({ n: ++reads[key] }) }).subscribe(() => {}))
    }
    await settle()
    Object.assign(reads, { decisionsConsent: 0, decisionsProvider: 0 })
    invalidateRefreshQueries(qc, ['decisions_failure'])
    await settle()
    expect(reads).toEqual({ decisionsConsent: 1, decisionsProvider: 0 })
    expect(refetched(fetches)).toEqual([])
  })

  it.each(['decisionsConsent', 'kirocrewConfig'])('re-reads the first %s answer when a decisions frame overtook it', async key => {
    qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    let release = (_value: { enabled: boolean }) => {}
    const read = vi.fn()
      .mockReturnValueOnce(new Promise(resolve => { release = resolve }))
      .mockResolvedValue({ enabled: false })
    unsubscribe.push(new QueryObserver(qc, { queryKey: [key], queryFn: read }).subscribe(() => {}))
    // The first read left before the other client's change, and lands after the frame.
    invalidateRefreshQueries(qc, ['decisions'])
    release({ enabled: true })
    await vi.waitFor(() => expect(qc.getQueryData([key])).toEqual({ enabled: false }))
    expect(read).toHaveBeenCalledTimes(2)
  })

  it('a window holding an off answer re-reads the Terminal list and the config the Settings switch reads for a terminal frame, the switch turned on in another window', async () => {
    const fetches = await observeAll()
    let listReads = 0
    unsubscribe.push(new QueryObserver(qc, {
      queryKey: ['terminal-enabled'], queryFn: async () => ({ enabled: ++listReads > 1, sessions: [] }), staleTime: 60_000,
    }).subscribe(() => {}))
    await settle()
    expect(qc.getQueryData(['terminal-enabled'])).toEqual({ enabled: false, sessions: [] })
    invalidateRefreshQueries(qc, ['terminal'])
    await settle()
    expect(listReads).toBe(2)
    expect(qc.getQueryData(['terminal-enabled'])).toEqual({ enabled: true, sessions: [] })
    expect(refetched(fetches)).toEqual(['kirocrewConfig'])
  })

  /** An observed query whose first read answers only when the test lets it: `answers` in order. */
  async function heldFirstRead(queryKey: readonly string[], answers: unknown[]) {
    qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 60_000 } } })
    let reads = 0
    let release: () => void = () => {}
    const held = new Promise<void>(resolve => { release = resolve })
    unsubscribe.push(new QueryObserver(qc, {
      queryKey,
      queryFn: async () => {
        const answer = answers[Math.min(reads, answers.length - 1)]
        reads += 1
        if (reads === 1) await held
        return answer
      },
    }).subscribe(() => {}))
    await settle()
    return { release, reads: () => reads }
  }

  it('T68: a terminal frame during a list read still out owes one more read, so the answer from after the change wins', async () => {
    const OFF = { enabled: false, sessions: [] }
    const ON = { enabled: true, sessions: [] }
    const first = await heldFirstRead(['terminal-enabled'], [OFF, ON])
    expect(first.reads()).toBe(1)
    invalidateRefreshQueries(qc, ['terminal'])
    first.release()
    await settle()
    await settle()
    expect(first.reads()).toBe(2)
    expect(qc.getQueryData(['terminal-enabled'])).toEqual(ON)
  })

  it('T69: a reconnect during a list read still out owes one more read too', async () => {
    const OFF = { enabled: false, sessions: [] }
    const ON = { enabled: true, sessions: [] }
    const first = await heldFirstRead(['terminal-enabled'], [OFF, ON])
    refreshServerStateAfterReconnect(qc)
    first.release()
    await settle()
    await settle()
    expect(first.reads()).toBe(2)
    expect(qc.getQueryData(['terminal-enabled'])).toEqual(ON)
  })

  it('T70: a terminal frame during a config read still out leaves the config from after the change', async () => {
    const OLD = { dashboard: { terminal: { enabled: false } } }
    const NEW = { dashboard: { terminal: { enabled: true } } }
    const first = await heldFirstRead(['kirocrewConfig'], [OLD, NEW])
    invalidateRefreshQueries(qc, ['terminal'])
    first.release()
    await settle()
    await settle()
    expect(qc.getQueryData(['kirocrewConfig'])).toEqual(NEW)
  })

  it('T71: a reconnect during a config read still out leaves the config from after the change', async () => {
    const OLD = { dashboard: { terminal: { enabled: false } } }
    const NEW = { dashboard: { terminal: { enabled: true } } }
    const first = await heldFirstRead(['kirocrewConfig'], [OLD, NEW])
    refreshServerStateAfterReconnect(qc)
    first.release()
    await settle()
    await settle()
    expect(qc.getQueryData(['kirocrewConfig'])).toEqual(NEW)
  })

  it('T72: a terminal frame re-reads an errored config once, not once per path', async () => {
    qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 60_000 } } })
    let reads = 0
    unsubscribe.push(new QueryObserver(qc, {
      queryKey: ['kirocrewConfig'],
      queryFn: async () => { reads += 1; if (reads === 1) throw new Error('offline'); return { dashboard: {} } },
    }).subscribe(() => {}))
    await settle()
    expect(qc.getQueryState(['kirocrewConfig'])?.status).toBe('error')
    invalidateRefreshQueries(qc, ['terminal'])
    await settle()
    await settle()
    await settle()
    expect(reads).toBe(2)
  })

  it('marks the Terminal list stale after a reconnect, which missed any terminal frame', () => {
    qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    qc.setQueryData(['terminal-enabled'], { enabled: false, sessions: [] })
    refreshServerStateAfterReconnect(qc)
    expect(qc.getQueryState(['terminal-enabled'])?.isInvalidated).toBe(true)
  })

  it('a terminal frame leaves the crew registry alone', () => {
    expect(refreshMayChangeRegistry(['terminal'])).toBe(false)
  })

  it('marks the voice config stale after a reconnect, which missed any voice frame', () => {
    qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    qc.setQueryData(['voiceConfig'], { autoSpeak: true })
    refreshServerStateAfterReconnect(qc)
    expect(qc.getQueryState(['voiceConfig'])?.isInvalidated).toBe(true)
  })

  it('refetches only the library and its folder list for a folder frame', async () => {
    const fetches = await observeAll()
    const stale = vi.fn()
    invalidateRefreshQueries(qc, ['artifact_folders'], stale)
    await settle()
    expect(refetched(fetches)).toEqual(['artifact-folders', 'artifacts/all-tags'])
    expect(stale).not.toHaveBeenCalled()
  })

  it('still refetches a listed cache whose last read failed', async () => {
    const fetches = await observeAll(['artifacts/all-tags', 'kirocrewConfig'])
    invalidateRefreshQueries(qc, ['cron_history'])
    await settle()
    expect(refetched(fetches)).toEqual([
      'artifacts/all-tags', 'cron-history-all', 'cron-jobs', 'crons/crew-wake/ada', 'kirocrewConfig',
    ])
  })

  it('refetches an open job\'s Logs tab for the history frame a run\'s end pushes', async () => {
    await observeAll()
    let logReads = 0
    const logs = new QueryObserver(qc, {
      queryKey: ['cron-history', 'job-1', 0, false],
      queryFn: async () => { logReads += 1; return { entries: [] } },
    })
    unsubscribe.push(logs.subscribe(() => {}))
    await settle()
    logReads = 0
    invalidateRefreshQueries(qc, ['cron_history'])
    await settle()
    expect(logReads).toBe(1)
  })

  it.each([['at rest', false, false], ['still out', true, false], ['at rest and the frame was missed', false, true]])(
    'reads the open detail of a run again when its first read is %s', async (_name, out, missed) => {
      await observeAll()
      let answer: () => void = () => {}
      let filed = 'Failed'
      const detail = new QueryObserver(qc, {
        queryKey: ['cron-trace', 'job-1', 'run-1'],
        queryFn: async () => {
          const read = filed
          if (out && read === 'Failed') await new Promise<void>(resolve => { answer = resolve })
          return read
        },
      })
      unsubscribe.push(detail.subscribe(() => {}))
      await settle()
      filed = 'Success'
      if (missed) refreshServerStateAfterReconnect(qc)
      else invalidateRefreshQueries(qc, ['cron_history'])
      answer()
      await settle()
      expect(detail.getCurrentResult().data).toBe('Success')
    })

  it.each([
    ['a rare kind', ['agents']],
    ['an unknown kind', ['something-new']],
    ['a narrow kind beside a rare one', ['crons', 'config']],
    ['a cron frame beside a history frame', ['crons', 'history']],
    ['no kinds', []],
    ['an older caller passing nothing', undefined],
  ])('refetches every listed cache for %s', async (_label, kinds) => {
    const fetches = await observeAll()
    invalidateRefreshQueries(qc, kinds)
    await settle()
    expect(refetched(fetches)).toEqual(KEYS.map(k => k.join('/')).sort())
  })

  it.each([
    ['a cron frame', ['crons']],
    ['a rare kind', ['agents']],
    ['no kinds', undefined],
  ])('tells the caller the cron caches moved at once for %s', async (_label, kinds) => {
    await observeAll()
    const stale = vi.fn()
    invalidateRefreshQueries(qc, kinds, stale)
    expect(stale).toHaveBeenCalledTimes(1)
  })
})

describe('a turn-end history frame', () => {
  const CRON_IDS = ['cron-history-all', 'cron-jobs', 'crons/crew-wake/ada']

  it.each([['turn_end'], ['history']])('refetches everything but the cron caches at once for %s', async kind => {
    const fetches = await observeAll()
    const stale = vi.fn()
    invalidateRefreshQueries(qc, [kind], stale)
    await settle()
    expect(refetched(fetches)).toEqual(KEYS.map(k => k.join('/')).filter(id => !CRON_IDS.includes(id)).sort())
    expect(stale).not.toHaveBeenCalled()
  })

  it('re-reads the cron caches once per window however many turns end in it', async () => {
    const fetches = await observeAll()
    vi.useFakeTimers()
    const stale = vi.fn()
    for (let i = 0; i < 5; i++) {
      invalidateRefreshQueries(qc, ['history'], stale)
      vi.advanceTimersByTime(TURN_END_CRON_REFRESH_MS / 10)
    }
    expect(fetches['cron-jobs']).toBe(0)
    vi.advanceTimersByTime(TURN_END_CRON_REFRESH_MS)
    vi.useRealTimers()
    await settle()
    for (const id of CRON_IDS) expect(fetches[id]).toBe(1)
    expect(stale).toHaveBeenCalledTimes(1)
  })

  it('cannot be held off by a steady stream of turns', async () => {
    const fetches = await observeAll()
    vi.useFakeTimers()
    for (let t = 0; t < TURN_END_CRON_REFRESH_MS * 3; t += 1_000) {
      invalidateRefreshQueries(qc, ['history'])
      vi.advanceTimersByTime(1_000)
    }
    vi.useRealTimers()
    await settle()
    expect(fetches['cron-jobs']).toBe(3)
  })

  it('re-reads the Bot editor\'s webhook contexts, which a turn can register a hook into', async () => {
    qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    let reads = 0
    const observer = new QueryObserver(qc, {
      queryKey: crewWebhooksQueryKey,
      queryFn: async () => { reads += 1; return { contexts: [] } },
    })
    unsubscribe.push(observer.subscribe(() => {}))
    await settle()
    reads = 0
    invalidateRefreshQueries(qc, ['turn_end'])
    await settle()
    expect(reads).toBe(1)
  })

  it('still refetches a cron cache whose last read failed at once', async () => {
    const fetches = await observeAll(['cron-jobs'])
    invalidateRefreshQueries(qc, ['history'])
    await settle()
    expect(fetches['cron-jobs']).toBe(1)
    expect(fetches['cron-history-all']).toBe(0)
  })

  it('does not delay a cron frame that arrives inside the window', async () => {
    const fetches = await observeAll()
    vi.useFakeTimers()
    invalidateRefreshQueries(qc, ['history'])
    invalidateRefreshQueries(qc, ['crons'])
    vi.useRealTimers()
    await settle()
    expect(fetches['cron-jobs']).toBe(1)
  })

  it('re-reads the other caches once per window of steady turns, not once per frame', async () => {
    const fetches = await observeAll()
    vi.useFakeTimers()
    const others = vi.fn()
    // The gateway sends at most one turn-end frame per 1.5 s; two windows of them.
    for (let t = 0; t < TURN_END_CRON_REFRESH_MS * 2; t += 1_500) {
      invalidateRefreshQueries(qc, ['turn_end'], undefined, others)
      await vi.advanceTimersByTimeAsync(1_500)
    }
    vi.useRealTimers()
    await settle()
    // The first frame at once, then one re-read as each window ends.
    for (const id of ['kirocrew-agents/members-roster', 'kirocrewConfig', 'agents-installed']) expect(fetches[id]).toBe(3)
    expect(others).toHaveBeenCalledTimes(3)
  })

  it('starts no second roster read while one is out, and reads once more after it lands', async () => {
    qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
    let reads = 0
    let land = () => {}
    const observer = new QueryObserver(qc, {
      queryKey: ['kirocrew-agents', 'members-roster'],
      queryFn: () => new Promise(resolve => { reads += 1; land = () => resolve({ reads }) }),
    })
    unsubscribe.push(observer.subscribe(() => {}))
    land()
    await settle()
    reads = 0
    invalidateRefreshQueries(qc, ['agents'])
    invalidateRefreshQueries(qc, ['agents'])
    expect(reads).toBe(1)
    land()
    await settle()
    await settle()
    expect(reads).toBe(2)
    land()
    await settle()
  })

  it('does not hold a frame that names what changed, and that frame pays the owed re-read', async () => {
    const fetches = await observeAll()
    vi.useFakeTimers()
    const others = vi.fn()
    invalidateRefreshQueries(qc, ['turn_end'], undefined, others)
    invalidateRefreshQueries(qc, ['turn_end'], undefined, others)
    invalidateRefreshQueries(qc, ['agents'], undefined, others)
    vi.advanceTimersByTime(TURN_END_CRON_REFRESH_MS)
    vi.useRealTimers()
    await settle()
    expect(fetches['kirocrew-agents/members-roster']).toBe(2)
    expect(others).toHaveBeenCalledTimes(2)
  })

  it('still re-reads a held cache whose last read failed at once', async () => {
    const fetches = await observeAll(['kirocrewConfig'])
    invalidateRefreshQueries(qc, ['turn_end'])
    await settle()
    for (const id of Object.keys(fetches)) fetches[id] = 0
    invalidateRefreshQueries(qc, ['turn_end'])
    await settle()
    expect(refetched(fetches)).toEqual(['kirocrewConfig'])
  })
})

describe('a frame that cannot change an agent or a crewmate', () => {
  const REGISTRY_IDS = ['kirocrew-agents', 'kirocrew-agents/members-roster']

  it.each([['lessons'], ['taskrunner'], ['update_available'], ['update_failed'], ['updating']])(
    'leaves the crew registry and the roster alone for %s',
    async kind => {
      const fetches = await observeAll()
      const others = vi.fn()
      invalidateRefreshQueries(qc, [kind], undefined, others)
      await settle()
      for (const id of REGISTRY_IDS) expect(fetches[id]).toBe(0)
      // Everything else a frame re-reads still is, and the store's counter still moves.
      expect(fetches.kirocrewConfig).toBe(1)
      expect(others).toHaveBeenCalledTimes(1)
    },
  )

  it('still re-reads a registry cache whose last read failed', async () => {
    const fetches = await observeAll(['kirocrew-agents/members-roster'])
    invalidateRefreshQueries(qc, ['lessons'])
    await settle()
    expect(fetches['kirocrew-agents/members-roster']).toBe(1)
    expect(fetches['kirocrew-agents']).toBe(0)
  })

  it.each([
    ['an agent write', ['agents']],
    ['a config write', ['config']],
    ['a lesson beside an agent write', ['lessons', 'agents']],
    ['a kind this client does not know', ['something-new']],
    ['no kinds', []],
    ['a turn end', ['turn_end']],
  ])('re-reads the crew registry and the roster for %s', async (_label, kinds) => {
    const fetches = await observeAll()
    invalidateRefreshQueries(qc, kinds)
    await settle()
    for (const id of REGISTRY_IDS) expect(fetches[id]).toBe(1)
  })

  it('keeps the re-read a held turn end owes the registry when such a frame arrives meanwhile', async () => {
    const fetches = await observeAll()
    vi.useFakeTimers()
    const others = vi.fn()
    invalidateRefreshQueries(qc, ['turn_end'], undefined, others)
    invalidateRefreshQueries(qc, ['turn_end'], undefined, others)
    invalidateRefreshQueries(qc, ['lessons'], undefined, vi.fn())
    vi.advanceTimersByTime(TURN_END_CRON_REFRESH_MS)
    vi.useRealTimers()
    await settle()
    // The first turn end read at once; the held one is paid when the window ends.
    expect(fetches['kirocrew-agents/members-roster']).toBe(2)
    expect(others).toHaveBeenCalledTimes(2)
  })

  it('tells refreshMayChangeRegistry apart the same way', () => {
    expect(refreshMayChangeRegistry(['lessons', 'crons'])).toBe(false)
    expect(refreshMayChangeRegistry(['lessons', 'agents'])).toBe(true)
    expect(refreshMayChangeRegistry(['turn_end'])).toBe(true)
    expect(refreshMayChangeRegistry([])).toBe(true)
    expect(refreshMayChangeRegistry(undefined)).toBe(true)
  })
})

describe('a frame that arrives while the tab is hidden', () => {
  let hidden = false
  beforeEach(() => {
    hidden = true
    Object.defineProperty(document, 'hidden', { configurable: true, get: () => hidden })
  })
  afterEach(() => {
    delete (document as unknown as Record<string, unknown>).hidden
  })

  it('marks the crew registry and the roster stale without reading them', async () => {
    const fetches = await observeAll()
    invalidateRefreshQueries(qc, ['agents'])
    await settle()
    expect(fetches['kirocrew-agents']).toBe(0)
    expect(fetches['kirocrew-agents/members-roster']).toBe(0)
    expect(qc.getQueryState(['kirocrew-agents', 'members-roster'])?.isInvalidated).toBe(true)
    // Every other cache still re-reads at once.
    expect(fetches.kirocrewConfig).toBe(1)
  })

  it('reads the roster when the tab is shown, because it is marked stale', async () => {
    const fetches = await observeAll()
    // The focus manager is what the app's client listens to; a bare test client does not.
    qc.mount()
    try {
      invalidateRefreshQueries(qc, ['agents'])
      await settle()
      hidden = false
      focusManager.setFocused(false)
      focusManager.setFocused(true)
      await settle()
      expect(fetches['kirocrew-agents/members-roster']).toBe(1)
    } finally {
      qc.unmount()
      focusManager.setFocused(undefined)
    }
  })
})
