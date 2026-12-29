import { useLayoutEffect } from 'react'
import { registerModuleStateReset } from '../../lib/moduleStateReset'

export interface TipSurfaceObservation {
  slotKey: string | null
  slotIncarnation?: string | null
  rawTurnId: string | null
  running: boolean
  dashboardRunning: boolean | undefined
  provisional: boolean
}

interface ActiveRun {
  fallbackScope: string | null
  currentScope: string | null
  rawScopes: Map<string, string>
  scopes: Set<string>
}

const activeRuns = new Map<string, ActiveRun>()
const consumedScopes = new Set<string>()
const fallbackEpochs = new Map<string, number>()

function slotInstanceScope(slotKey: string, slotIncarnation: string | null): string {
  return JSON.stringify([slotKey, slotIncarnation])
}

function concreteScope(
  slotKey: string,
  slotIncarnation: string | null,
  rawTurnId: string,
): string {
  return JSON.stringify([slotKey, slotIncarnation, rawTurnId])
}

function fallbackScope(
  slotKey: string,
  slotIncarnation: string | null,
  epoch: number,
): string {
  return JSON.stringify([slotKey, slotIncarnation, null, epoch])
}

function clearActiveRun(instance: string): boolean {
  const active = activeRuns.get(instance)
  if (!active) return false
  for (const scope of active.scopes) consumedScopes.delete(scope)
  activeRuns.delete(instance)
  return true
}

function activeRunFor(instance: string): ActiveRun {
  let active = activeRuns.get(instance)
  if (!active) {
    active = {
      fallbackScope: null,
      currentScope: null,
      rawScopes: new Map(),
      scopes: new Set(),
    }
    activeRuns.set(instance, active)
  }
  return active
}

/**
 * The shared identity for the two tip placements in one active slot turn.
 * Only matching, non-provisional chat and dashboard running state may open it.
 */
export function useTipSurfaceScope({
  slotKey,
  slotIncarnation = null,
  rawTurnId,
  running,
  dashboardRunning,
  provisional,
}: TipSurfaceObservation): string | null {
  const instance = slotKey ? slotInstanceScope(slotKey, slotIncarnation) : null
  const authoritativeIdle = !!instance && !provisional && !running && dashboardRunning === false
  let scope: string | null = null

  if (slotKey && instance && !provisional && running && dashboardRunning === true) {
    const active = activeRuns.get(instance)
    if (rawTurnId) {
      scope = active?.rawScopes.get(rawTurnId) ?? (
        active?.rawScopes.size === 0 && active.fallbackScope
          ? active.fallbackScope
          : concreteScope(slotKey, slotIncarnation, rawTurnId)
      )
    } else {
      scope = active?.currentScope ?? fallbackScope(
        slotKey,
        slotIncarnation,
        fallbackEpochs.get(instance) ?? 0,
      )
    }
  }

  useLayoutEffect(() => {
    // A discarded concurrent render must not release an already-consumed turn.
    if (authoritativeIdle && instance) {
      if (clearActiveRun(instance)) {
        fallbackEpochs.set(instance, (fallbackEpochs.get(instance) ?? 0) + 1)
      }
      return
    }
    if (!instance || !scope) return

    const active = activeRunFor(instance)
    if (rawTurnId) active.rawScopes.set(rawTurnId, scope)
    else if (!active.currentScope) active.fallbackScope = scope
    active.currentScope = scope
    active.scopes.add(scope)
  }, [authoritativeIdle, instance, rawTurnId, scope])

  return scope
}

/** True until one placement consumes this turn scope. */
export function tipSurfaceAvailable(scope: string | null): boolean {
  return !!scope && !consumedScopes.has(scope)
}

/** Atomically consume this turn scope for the first renderable placement. */
export function claimTipSurface(scope: string | null): boolean {
  if (!scope || consumedScopes.has(scope)) return false
  consumedScopes.add(scope)
  return true
}

export function __resetTipSurfaceArbitrationForTests(): void {
  activeRuns.clear()
  consumedScopes.clear()
  fallbackEpochs.clear()
}

registerModuleStateReset(__resetTipSurfaceArbitrationForTests)
