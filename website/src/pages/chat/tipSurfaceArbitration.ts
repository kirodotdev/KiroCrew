import { useCallback, useLayoutEffect, useMemo, useRef, useState } from 'react'
import type { ChatMessage } from '../../types'

export type TipSurfaceOwner = 'exploratory' | 'curated'
export type TipSurfaceClaimant = object

/**
 * One claim shared by the thinking-row and composer tip placements.
 *
 * A winner owns the whole turn. Hiding or dismissing its tip does not release
 * the claim; only a real turn boundary does.
 */
export interface TipSurfaceArbitration {
  scopeKey: string | null
  claim: (
    expectedScope: string,
    owner: TipSurfaceOwner,
    claimant: TipSurfaceClaimant,
  ) => boolean
  consume: (
    expectedScope: string,
    owner: TipSurfaceOwner,
    claimant: TipSurfaceClaimant,
  ) => boolean
}

interface SlotArbitration {
  scopeKey: string | null
  owner: TipSurfaceOwner | null
  claimant: TipSurfaceClaimant | null
  consumed: boolean
  running: boolean
  turnKey: string | null
}

const bySlot = new Map<string, SlotArbitration>()
let scopeSequence = 0

/**
 * Stable identity for the transcript row that opened a run turn.
 *
 * This is deliberately independent of the row's render key. Hydration can
 * replace an optimistic or queue timestamp with the server timestamp while
 * retaining the send id or drained queue id; that is still the same turn and
 * must not reopen a consumed tip scope.
 */
export function tipTurnOpenerKey(message: ChatMessage, index: number): string {
  const meta = message.meta
  const drainedQueueId = meta?.drainedQueueId
  if (typeof drainedQueueId === 'string' && drainedQueueId) {
    return JSON.stringify([message.role, 'drainedQueueId', drainedQueueId])
  }
  const sendId = meta?.sendId
  if (typeof sendId === 'string' && sendId) {
    return JSON.stringify([message.role, 'sendId', sendId])
  }
  const clientTs = meta?.clientTs
  if (typeof clientTs === 'string' && clientTs) {
    return JSON.stringify([message.role, 'clientTs', clientTs])
  }
  const mid = meta?.mid
  if (typeof mid === 'string' && mid) {
    return JSON.stringify([message.role, 'mid', mid])
  }
  if (message.ts) return JSON.stringify([message.role, 'ts', message.ts])
  return JSON.stringify([message.role, 'index', index])
}

function nextScope(slotKey: string): string {
  scopeSequence += 1
  return `${slotKey}#${scopeSequence}`
}

function save(slotKey: string, record: SlotArbitration): void {
  // One tiny record per chat is intentionally retained for this module's
  // lifetime. An inactive slot may still be running, so evicting by age or
  // count could forget a live winner and let the other surface into its turn.
  // An observed idle transition clears the owner; a full reload clears all.
  bySlot.set(slotKey, record)
}

function beginScope(record: SlotArbitration, slotKey: string, turnKey: string): void {
  record.scopeKey = nextScope(slotKey)
  record.owner = null
  record.claimant = null
  record.consumed = false
  record.running = true
  record.turnKey = turnKey
}

/**
 * Reconcile one concrete identity: the latest transcript row that actually
 * opens a run turn.
 *
 * Roster identities and client run counters are deliberately not mixed in:
 * they arrive independently, can be skipped while a slot is unmounted, and
 * can otherwise reset or retain a winner at the wrong turn. Every dispatched
 * run has an opener row (user, nudge, subagent, or turn-opening inject). If a
 * bounded/provisional transcript does not contain one, tips stay hidden until
 * a concrete opener is observable. Under-showing an optional tip is safer than
 * allowing two placements to consume one ambiguous turn.
 */
function reconcile(
  slotKey: string,
  running: boolean,
  turnKey: string | null,
  freshActivation: boolean,
): string | null {
  let record = bySlot.get(slotKey)
  if (!record) {
    record = {
      scopeKey: null,
      owner: null,
      claimant: null,
      consumed: false,
      running: false,
      // An already-running cold mount may adopt the opener below. An idle
      // mount instead records the completed turn's opener as its baseline.
      turnKey: running ? null : turnKey,
    }
  }

  if (!running) {
    const wasRunning = record.running
    record.scopeKey = null
    record.owner = null
    record.claimant = null
    record.consumed = false
    record.running = false
    // Keep the settled idle baseline across later idle renders. A remote
    // opener can arrive one render before its running flag; overwriting the
    // baseline here would make that real opener look stale when running lands.
    if (freshActivation) record.turnKey = turnKey
    else if (wasRunning && turnKey) record.turnKey = turnKey
    save(slotKey, record)
    return null
  }

  if (!turnKey) {
    record.scopeKey = null
    record.owner = null
    record.claimant = null
    record.consumed = false
    record.running = true
    save(slotKey, record)
    return null
  }

  if (!record.running) {
    record.running = true
    // Running can arrive before the new opener row. The completed turn's
    // opener is not a concrete identity for this run, so remain suppressed
    // until a different opener appears.
    if (record.turnKey === turnKey) {
      save(slotKey, record)
      return null
    }
    beginScope(record, slotKey, turnKey)
  } else if (record.turnKey !== turnKey) {
    beginScope(record, slotKey, turnKey)
  }
  save(slotKey, record)
  return record.scopeKey
}

/**
 * Tracks the active chat's real turn boundary and arbitrates its two tip
 * placements. Registry state lives at module scope so navigating away and
 * back during the same running turn cannot forget the winner.
 */
export function useTipSurfaceArbitration(
  running: boolean,
  slotKey: string | null,
  turnKey: string | null,
  identityReady = true,
): TipSurfaceArbitration {
  const activation = useRef<{ slotKey: string | null; ready: boolean }>({
    slotKey: null,
    ready: false,
  })
  const [scopeKey, setScopeKey] = useState<string | null>(() => {
    if (!running || !slotKey || !turnKey || !identityReady) return null
    const existing = bySlot.get(slotKey)
    return existing?.running && existing.turnKey === turnKey ? existing.scopeKey : null
  })

  useLayoutEffect(() => {
    const freshActivation = identityReady
      && (activation.current.slotKey !== slotKey || !activation.current.ready)
    activation.current = { slotKey, ready: identityReady }
    // A switch first renders cached/provisional rows from another slot. Hide
    // both optional placements until the selected transcript is authoritative.
    const next = slotKey && identityReady
      ? reconcile(slotKey, running, turnKey, freshActivation)
      : null
    setScopeKey(current => (current === next ? current : next))
  }, [running, slotKey, turnKey, identityReady])

  const claim = useCallback((
    expectedScope: string,
    candidate: TipSurfaceOwner,
    claimant: TipSurfaceClaimant,
  ): boolean => {
    if (!slotKey) return false
    const record = bySlot.get(slotKey)
    if (!record?.running || record.scopeKey !== expectedScope) return false
    if (record.owner === null) {
      record.owner = candidate
      record.claimant = claimant
    }
    save(slotKey, record)
    return record.owner === candidate
      && record.claimant === claimant
      && !record.consumed
  }, [slotKey])

  const consume = useCallback((
    expectedScope: string,
    candidate: TipSurfaceOwner,
    claimant: TipSurfaceClaimant,
  ): boolean => {
    if (!slotKey) return false
    const record = bySlot.get(slotKey)
    if (!record?.running
      || record.scopeKey !== expectedScope
      || record.owner !== candidate
      || record.claimant !== claimant
      || record.consumed) return false
    record.consumed = true
    save(slotKey, record)
    return true
  }, [slotKey])

  return useMemo(() => ({ scopeKey, claim, consume }), [scopeKey, claim, consume])
}

/** Test seam: module-scope ownership intentionally survives component unmounts. */
export function __resetTipSurfaceArbitrationForTest(): void {
  bySlot.clear()
  scopeSequence = 0
}
