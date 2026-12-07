import { useCallback, useLayoutEffect, useMemo, useRef, useState } from 'react'
import type { ChatMessage, ChatSlot } from '../../types'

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
  serverTurnKey: string | null
  serverGeneration: string | null
  serverTurn: number | null
  serverAuthoritative: boolean
  pendingGeneration: string | null
  pendingTurn: number | null
  pendingCanOpen: boolean
}

const bySlot = new Map<string, SlotArbitration>()
let scopeSequence = 0
const PENDING_SERVER_TURN_KEY = 'tip-server-turn-pending'
const ORDERED_PENDING_SERVER_TURN = 'tip-server-turn-pending-ordered'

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

/**
 * Ordered server identity for one user-visible turn.
 *
 * `turnGen` changes when the gateway restarts, `incarnation` changes when the
 * same slot key is recreated, and `turn` is the lineage-stable counter the
 * server exposes for UI turn boundaries.
 */
export function tipServerTurnIdentityKey(
  turnGen: unknown,
  turn: unknown,
  incarnation?: unknown,
): string | null {
  if (typeof turnGen !== 'string' || !turnGen
    || !Number.isSafeInteger(turn) || (turn as number) < 0) return null
  const safeIncarnation = typeof incarnation === 'string' && incarnation
    ? incarnation
    : null
  return JSON.stringify([safeIncarnation, turnGen, turn])
}

/** The slots-list row is authoritative only when the gateway exposes the
 * lineage-stable counter. Older gateways stay on the conservative opener-only
 * path instead of mistaking an automatic retry's raw `turn` bump for a new
 * visible turn. */
export function tipServerTurnKeyForSlot(
  row: Pick<
    ChatSlot,
    | 'turn_gen'
    | 'turn_lineage'
    | 'turn_lineage_pending'
    | 'turn_lineage_pending_gen'
    | 'turn_lineage_pending_turn'
    | 'incarnation'
  > | undefined,
): string | null {
  const identity = tipServerTurnIdentityKey(row?.turn_gen, row?.turn_lineage, row?.incarnation)
  if (identity) return identity
  if (row?.turn_lineage_pending !== true) return null
  const pending = tipServerTurnIdentityKey(
    row.turn_lineage_pending_gen,
    row.turn_lineage_pending_turn,
    row.incarnation,
  )
  if (!pending) return PENDING_SERVER_TURN_KEY
  const parsed = JSON.parse(pending) as [string | null, string, number]
  return JSON.stringify([ORDERED_PENDING_SERVER_TURN, ...parsed])
}

interface ServerTurnIdentity {
  key: string
  generation: string
  turn: number
}

type ServerTurnRelation =
  | 'absent'
  | 'same'
  | 'stale'
  | 'initial'
  | 'advance'
  | 'pending'
  | 'foreign-generation'

function parseServerTurnKey(key: string | null): ServerTurnIdentity | null {
  if (!key) return null
  try {
    const parsed = JSON.parse(key)
    if (!Array.isArray(parsed) || parsed.length !== 3) return null
    const [incarnation, turnGen, turn] = parsed
    if (incarnation !== null && (typeof incarnation !== 'string' || !incarnation)) return null
    if (typeof turnGen !== 'string' || !turnGen
      || !Number.isSafeInteger(turn) || turn < 0) return null
    return {
      key,
      generation: JSON.stringify([incarnation, turnGen]),
      turn,
    }
  } catch {
    return null
  }
}

function parsePendingServerTurnKey(key: string | null): ServerTurnIdentity | null {
  if (!key || key === PENDING_SERVER_TURN_KEY) return null
  try {
    const parsed = JSON.parse(key)
    if (!Array.isArray(parsed) || parsed.length !== 4
      || parsed[0] !== ORDERED_PENDING_SERVER_TURN) return null
    const [, incarnation, turnGen, turn] = parsed
    if (incarnation !== null && (typeof incarnation !== 'string' || !incarnation)) return null
    if (typeof turnGen !== 'string' || !turnGen
      || !Number.isSafeInteger(turn) || turn < 0) return null
    return {
      key,
      generation: JSON.stringify([incarnation, turnGen]),
      turn,
    }
  } catch {
    return null
  }
}

function serverTurnRelation(
  record: SlotArbitration,
  candidateKey: string | null,
): { relation: ServerTurnRelation; identity: ServerTurnIdentity | null } {
  if (candidateKey === PENDING_SERVER_TURN_KEY) {
    return { relation: 'pending', identity: null }
  }
  const pending = parsePendingServerTurnKey(candidateKey)
  if (pending) return { relation: 'pending', identity: pending }
  const identity = parseServerTurnKey(candidateKey)
  if (!identity) return { relation: 'absent', identity: null }
  if (record.serverGeneration === null || record.serverTurn === null) {
    return { relation: 'initial', identity }
  }
  if (identity.generation === record.serverGeneration) {
    const delta = identity.turn - record.serverTurn
    if (delta === 0) return { relation: 'same', identity }
    if (delta < 0) return { relation: 'stale', identity }
    return { relation: 'advance', identity }
  }
  return { relation: 'foreign-generation', identity }
}

function acceptServerTurn(record: SlotArbitration, identity: ServerTurnIdentity): void {
  record.serverTurnKey = identity.key
  record.serverGeneration = identity.generation
  record.serverTurn = identity.turn
}

type PendingObservation = 'active' | 'stale' | 'foreign-generation'
type PendingAdmission = 'absent' | 'match' | 'stale' | 'foreign-generation'

function observePendingTurn(
  record: SlotArbitration,
  identity: ServerTurnIdentity,
  canOpen: boolean,
): PendingObservation {
  if (record.serverGeneration !== null && identity.generation !== record.serverGeneration) {
    return 'foreign-generation'
  }
  if (record.serverTurn !== null && identity.turn <= record.serverTurn) return 'stale'
  const hadPending = record.pendingGeneration !== null
  if (record.pendingGeneration !== null) {
    if (identity.generation !== record.pendingGeneration) return 'foreign-generation'
    if (identity.turn < (record.pendingTurn ?? 0)) return 'stale'
    if (identity.turn === record.pendingTurn) {
      record.pendingCanOpen = record.pendingCanOpen && canOpen
      return 'active'
    }
  }
  record.pendingGeneration = identity.generation
  record.pendingTurn = identity.turn
  // Once a consumed legacy scope made this boundary unsafe to reopen, a later
  // coalesced pending row cannot make it safe. New boundaries inherit their
  // own admission verdict.
  record.pendingCanOpen = hadPending ? record.pendingCanOpen && canOpen : canOpen
  return 'active'
}

function pendingAdmission(
  record: SlotArbitration,
  identity: ServerTurnIdentity,
): PendingAdmission {
  if (record.pendingGeneration === null || record.pendingTurn === null) return 'absent'
  if (identity.generation !== record.pendingGeneration) return 'foreign-generation'
  return identity.turn >= record.pendingTurn ? 'match' : 'stale'
}

function clearPendingTurn(record: SlotArbitration): void {
  record.pendingGeneration = null
  record.pendingTurn = null
  record.pendingCanOpen = false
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

function beginScope(
  record: SlotArbitration,
  slotKey: string,
  turnKey: string,
): void {
  record.scopeKey = nextScope(slotKey)
  record.owner = null
  record.claimant = null
  record.consumed = false
  record.running = true
  record.turnKey = turnKey
}

/** An ambiguous boundary must not let a delayed timer display a prior turn's
 * unconsumed candidate. A consumed winner remains latched until the next
 * authoritative lineage advance, so the losing placement cannot reappear. */
function invalidateUnconsumedScope(record: SlotArbitration): void {
  if (record.consumed) return
  record.scopeKey = null
  record.owner = null
  record.claimant = null
}

/**
 * Reconcile the transcript opener with the server's authoritative turn
 * generation.
 *
 * A lineage-stable server counter is the authoritative boundary when present.
 * Opener changes then guard against a delayed prior scope but never create a
 * second boundary. Older gateways that expose no lineage retain opener-only
 * arbitration.
 *
 * Some real turns deliberately reuse their opener. Responsive queued sends
 * keep the row stamped with `queuedEntryId`, and Regenerate reruns the existing
 * request row. Their changed server generation is therefore the only boundary.
 * Client run counters are not used: one turn can increment them more than once
 * as its optimistic send, echo and first live frame arrive.
 *
 * Gateway/incarnation ids are opaque. A foreign generation observed while a
 * turn is running therefore cannot be ordered against the current one: it is
 * ignored until idle, and any unconsumed prior scope is invalidated. Likewise,
 * a cold mount into an already-running authoritative turn establishes only a
 * baseline. Under-showing an optional tip is safer than showing two.
 */
function reconcile(
  slotKey: string,
  running: boolean,
  turnKey: string | null,
  serverTurnKey: string | null,
  freshActivation: boolean,
): string | null {
  let record = bySlot.get(slotKey)
  if (!record) {
    const initialServer = parseServerTurnKey(serverTurnKey)
    const initialPending = parsePendingServerTurnKey(serverTurnKey)
    const serverAuthoritative = serverTurnKey !== null
    record = {
      scopeKey: null,
      owner: null,
      claimant: null,
      consumed: false,
      running: false,
      // An already-running cold mount may adopt the opener below. An idle
      // mount instead records the completed turn's opener as its baseline.
      turnKey: running ? null : turnKey,
      serverTurnKey: null,
      serverGeneration: null,
      serverTurn: null,
      serverAuthoritative,
      pendingGeneration: null,
      pendingTurn: null,
      pendingCanOpen: false,
    }
    if (initialServer) acceptServerTurn(record, initialServer)
    if (initialPending) observePendingTurn(record, initialPending, true)
    if (running && serverAuthoritative) {
      // A running cold mount cannot prove whether this identity is the first
      // observation of the current turn, a pre-dispatch reservation, or a
      // delayed predecessor. Baseline it without making optional UI eligible.
      record.running = true
      record.turnKey = turnKey
      save(slotKey, record)
      return null
    }
  }

  if (!running) {
    const wasRunning = record.running
    record.scopeKey = null
    record.owner = null
    record.claimant = null
    record.consumed = false
    record.running = false
    clearPendingTurn(record)
    // Keep the settled idle baseline across later idle renders. A remote
    // opener or server generation can arrive one render before its running
    // flag; overwriting either baseline here would make that real boundary look
    // stale when running lands.
    if (freshActivation) {
      record.turnKey = turnKey
    } else if (wasRunning) {
      if (turnKey) record.turnKey = turnKey
    }
    if (serverTurnKey !== null) record.serverAuthoritative = true
    const observed = serverTurnRelation(record, serverTurnKey)
    const canRefreshBaseline = freshActivation
      || wasRunning
      || record.serverGeneration === null
    if (observed.identity
      && ((canRefreshBaseline
        && observed.relation !== 'absent'
        && observed.relation !== 'stale'
        && observed.relation !== 'pending')
        // A gateway can restart while this mounted slot is already idle.
        // Adopt that opaque generation here, where it cannot be mistaken for
        // a running-turn advance, so its first successor is orderable.
        || (!canRefreshBaseline && observed.relation === 'foreign-generation'))) {
      acceptServerTurn(record, observed.identity)
    }
    save(slotKey, record)
    return null
  }

  if (!turnKey) {
    record.scopeKey = null
    record.owner = null
    record.claimant = null
    record.consumed = false
    record.running = true
    const observed = serverTurnRelation(record, serverTurnKey)
    if (serverTurnKey !== null) record.serverAuthoritative = true
    if (observed.relation === 'pending') {
      if (observed.identity) observePendingTurn(record, observed.identity, true)
    } else if (observed.identity && pendingAdmission(record, observed.identity) === 'match') {
      acceptServerTurn(record, observed.identity)
      if (!record.pendingCanOpen) clearPendingTurn(record)
    } else if (observed.identity
      && pendingAdmission(record, observed.identity) !== 'absent') {
      // Keep the ordered boundary for a later matching admission.
    } else if (record.serverGeneration === null && observed.identity) {
      acceptServerTurn(record, observed.identity)
    } else if (observed.relation === 'advance' && observed.identity) {
      // No concrete opener means there is still no eligible scope, but keep
      // the authoritative baseline current so a later row cannot replay it.
      acceptServerTurn(record, observed.identity)
    } else if (observed.relation === 'foreign-generation') {
      invalidateUnconsumedScope(record)
    }
    save(slotKey, record)
    return null
  }

  const hadServerAuthority = record.serverAuthoritative
  const openerChanged = record.turnKey !== turnKey
  const observedServer = serverTurnRelation(record, serverTurnKey)

  if (observedServer.relation === 'pending') {
    const wasRunning = record.running
    record.running = true
    record.serverAuthoritative = true
    if (!observedServer.identity) {
      record.turnKey = turnKey
      invalidateUnconsumedScope(record)
    } else {
      const preserveConsumedLegacy = wasRunning
        && record.consumed
        && (!hadServerAuthority
          || (record.serverGeneration === null && record.pendingGeneration === null))
      const pending = observePendingTurn(
        record,
        observedServer.identity,
        !preserveConsumedLegacy,
      )
      if (pending === 'active') {
        record.turnKey = turnKey
        invalidateUnconsumedScope(record)
      } else if (!wasRunning || pending === 'foreign-generation') {
        record.turnKey = turnKey
        invalidateUnconsumedScope(record)
      }
    }
    save(slotKey, record)
    return record.scopeKey
  }

  if (observedServer.identity) {
    const admission = pendingAdmission(record, observedServer.identity)
    if (admission === 'match') {
      const canOpen = record.pendingCanOpen
      acceptServerTurn(record, observedServer.identity)
      clearPendingTurn(record)
      record.serverAuthoritative = true
      record.running = true
      if (canOpen) {
        beginScope(record, slotKey, turnKey)
      } else {
        record.turnKey = turnKey
        invalidateUnconsumedScope(record)
      }
      save(slotKey, record)
      return record.scopeKey
    }
    if (admission === 'stale' || admission === 'foreign-generation') {
      record.running = true
      if (openerChanged) {
        record.turnKey = turnKey
        invalidateUnconsumedScope(record)
      }
      save(slotKey, record)
      return record.scopeKey
    }
  }

  if (!record.running) {
    record.running = true
    if (hadServerAuthority) {
      if (observedServer.relation === 'advance' && observedServer.identity) {
        acceptServerTurn(record, observedServer.identity)
        beginScope(record, slotKey, turnKey)
      } else {
        // In authoritative mode an opener alone is not enough to order a turn,
        // and a foreign opaque generation is deliberately not adopted while
        // running.
        if (observedServer.relation === 'initial' && observedServer.identity) {
          acceptServerTurn(record, observedServer.identity)
        }
        record.turnKey = turnKey
        invalidateUnconsumedScope(record)
      }
    } else if (observedServer.relation === 'initial' && observedServer.identity) {
      // First authoritative observation during activation is a baseline, not
      // proof of a new turn.
      record.serverAuthoritative = true
      acceptServerTurn(record, observedServer.identity)
      record.turnKey = turnKey
      invalidateUnconsumedScope(record)
    } else if (openerChanged) {
      beginScope(record, slotKey, turnKey)
    } else {
      record.turnKey = turnKey
    }
  } else if (!hadServerAuthority) {
    // Legacy opener-only arbitration. If a new gateway starts exposing the
    // lineage while this scope is live, adopt it without resetting the winner.
    if (openerChanged) beginScope(record, slotKey, turnKey)
    if (observedServer.relation === 'initial' && observedServer.identity) {
      record.serverAuthoritative = true
      acceptServerTurn(record, observedServer.identity)
    }
  } else if (observedServer.relation === 'initial' && observedServer.identity) {
    // A pending sentinel established authoritative mode without an ordered
    // baseline. The first identity could still be a stale HTTP predecessor, so
    // adopt it without opening; only a later same-generation advance is safe.
    acceptServerTurn(record, observedServer.identity)
    if (openerChanged) record.turnKey = turnKey
    invalidateUnconsumedScope(record)
  } else if (observedServer.relation === 'advance' && observedServer.identity) {
    acceptServerTurn(record, observedServer.identity)
    beginScope(record, slotKey, turnKey)
  } else {
    if (openerChanged) {
      record.turnKey = turnKey
      invalidateUnconsumedScope(record)
    }
    if (observedServer.relation === 'foreign-generation') {
      invalidateUnconsumedScope(record)
    }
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
  serverTurnKey: string | null = null,
): TipSurfaceArbitration {
  const activation = useRef<{ slotKey: string | null; ready: boolean }>({
    slotKey: null,
    ready: false,
  })
  const [scopeKey, setScopeKey] = useState<string | null>(() => {
    if (!running || !slotKey || !turnKey || !identityReady) return null
    const existing = bySlot.get(slotKey)
    if (!existing?.running || existing.turnKey !== turnKey) return null
    const observedServer = serverTurnRelation(existing, serverTurnKey)
    if (observedServer.relation === 'advance') return null
    if ((observedServer.relation === 'pending'
      || observedServer.relation === 'foreign-generation'
      || (observedServer.relation === 'initial' && existing.serverAuthoritative))
      && !existing.consumed) return null
    return existing.scopeKey
  })

  useLayoutEffect(() => {
    const freshActivation = identityReady
      && (activation.current.slotKey !== slotKey || !activation.current.ready)
    activation.current = { slotKey, ready: identityReady }
    // A switch first renders cached/provisional rows from another slot. Hide
    // both optional placements until the selected transcript is authoritative.
    const next = slotKey && identityReady
      ? reconcile(slotKey, running, turnKey, serverTurnKey, freshActivation)
      : null
    setScopeKey(current => (current === next ? current : next))
  }, [running, slotKey, turnKey, identityReady, serverTurnKey])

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
