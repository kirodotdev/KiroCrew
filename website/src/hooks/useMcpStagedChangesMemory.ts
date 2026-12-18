import { useEffect, useLayoutEffect, useState } from 'react'
import { safeGetSessionItem, safeSetSessionItem } from '../utils/safeStorage'

/**
 * The MCP Servers changes staged for the next Apply, kept for the browser tab
 * (#25962). Opening a chat unmounts the Customize page, so without this a trip
 * to a chat and back dropped every scope toggle, tool toggle and staged
 * uninstall that had not been applied yet.
 *
 * `sessionStorage`, not `localStorage`: a staged change belongs to the tab that
 * made it, and a second tab must not inherit an uninstall it never chose.
 */
export const MCP_STAGED_CHANGES_KEY = 'kirocrew:mcp-servers-staged-changes'

export type StagedScopeChange = { scopes?: Partial<Record<string, boolean>>; uninstall?: boolean }
export type StagedChanges = {
  pending: Record<string, StagedScopeChange>
  pendingTools: Record<string, Record<string, boolean>>
}

const isRecord = (v: unknown): v is Record<string, unknown> =>
  typeof v === 'object' && v !== null && !Array.isArray(v)

function boolMap(v: unknown): Record<string, boolean> | null {
  if (!isRecord(v)) return null
  const out: Record<string, boolean> = {}
  for (const [k, b] of Object.entries(v)) if (typeof b === 'boolean') out[k] = b
  return Object.keys(out).length > 0 ? out : null
}

/** The saved changes, or null when nothing usable is stored. Malformed entries are dropped. */
export function loadStagedChanges(): StagedChanges | null {
  let saved: unknown
  try {
    saved = JSON.parse(safeGetSessionItem(MCP_STAGED_CHANGES_KEY) || 'null')
  } catch {
    return null
  }
  if (!isRecord(saved)) return null
  const pending: StagedChanges['pending'] = {}
  if (isRecord(saved.pending)) {
    for (const [name, raw] of Object.entries(saved.pending)) {
      if (!isRecord(raw)) continue
      if (raw.uninstall === true) { pending[name] = { uninstall: true }; continue }
      const scopes = boolMap(raw.scopes)
      if (scopes) pending[name] = { scopes }
    }
  }
  const pendingTools: StagedChanges['pendingTools'] = {}
  if (isRecord(saved.pendingTools)) {
    for (const [name, raw] of Object.entries(saved.pendingTools)) {
      const tools = boolMap(raw)
      if (tools) pendingTools[name] = tools
    }
  }
  if (Object.keys(pending).length === 0 && Object.keys(pendingTools).length === 0) return null
  return { pending, pendingTools }
}

/**
 * Empty the stored copy. Apply and Discard call this directly rather than
 * relying on the save effect: an Apply that finishes after the page unmounted
 * clears only the unmounted component's state, and its save effect never runs
 * again, so the applied changes would come back as staged on the next mount.
 *
 * Apply passes the `stagedChangesSnapshot` it submitted, and the stored copy is
 * emptied only while it still holds exactly that draft. A later mount may have
 * saved newer changes on top while the request was in flight; those stay, and
 * the entries the Apply already wrote are pruned once that mount's list reloads.
 * Discard passes nothing: it always empties.
 */
export function clearStagedChanges(onlyIf?: string) {
  if (onlyIf !== undefined && safeGetSessionItem(MCP_STAGED_CHANGES_KEY) !== onlyIf) return
  safeSetSessionItem(MCP_STAGED_CHANGES_KEY, '{}')
}

/** The draft a running Apply submitted, read back from its `stagedChangesSnapshot`. */
export function submittedDraft(snapshot: string | undefined): StagedChanges | null {
  return snapshot === undefined ? null : (JSON.parse(snapshot) as StagedChanges)
}

const unsent = (current: Partial<Record<string, boolean>>, sent: Partial<Record<string, boolean>> | undefined) =>
  Object.fromEntries(Object.entries(current).filter(([k, v]) => sent?.[k] !== v))

/**
 * What is left staged once an Apply succeeds: `pending` without each scope and
 * uninstall that Apply submitted (`submitted`, its `stagedChangesSnapshot`) and
 * nobody changed since. A change staged while it ran stays for the next Apply,
 * the rule `clearStagedChanges` follows for the stored copy.
 */
export function dropSubmittedScopes(pending: StagedChanges['pending'], submitted: string): StagedChanges['pending'] {
  const sent = submittedDraft(submitted)!.pending
  const next: StagedChanges['pending'] = {}
  for (const [name, entry] of Object.entries(pending)) {
    if (entry.uninstall) {
      if (!sent[name]?.uninstall) next[name] = entry
      continue
    }
    const scopes = unsent(entry.scopes ?? {}, sent[name]?.scopes)
    if (Object.keys(scopes).length > 0) next[name] = { scopes }
  }
  return next
}

/**
 * `servers` with what an Apply wrote (`submitted`, its snapshot) folded in: each
 * scope into the row's `presence`, each tool switch into its `disabledTools`. An
 * Apply pressed before the list reloads, and the prune of the draft kept for it,
 * read these, so they must not still hold the values from before the write.
 */
export function withSubmittedDraft<S extends { name: string; presence?: object; disabledTools?: string[] }>(servers: S[], submitted: string): S[] {
  const sent = submittedDraft(submitted)!
  return servers.map(s => {
    const scopes = sent.pending[s.name]?.scopes
    const tools = sent.pendingTools[s.name]
    return {
      ...s,
      ...(scopes && s.presence ? { presence: { ...s.presence, ...scopes } } : {}),
      ...(tools ? { disabledTools: [...(s.disabledTools ?? []).filter(t => !(t in tools)), ...Object.keys(tools).filter(t => !tools[t])] } : {}),
    }
  })
}

/** `dropSubmittedScopes` for the staged tool switches. */
export function dropSubmittedTools(pendingTools: StagedChanges['pendingTools'], submitted: string): StagedChanges['pendingTools'] {
  const sent = submittedDraft(submitted)!.pendingTools
  const next: StagedChanges['pendingTools'] = {}
  for (const [name, tools] of Object.entries(pendingTools)) {
    const kept = unsent(tools, sent[name]) as Record<string, boolean>
    if (Object.keys(kept).length > 0) next[name] = kept
  }
  return next
}

/** The stored form of a draft; what the save effect writes. */
export function stagedChangesSnapshot({ pending, pendingTools }: StagedChanges): string {
  return JSON.stringify({ pending, pendingTools })
}

/**
 * Restore the staged changes once on mount, then keep the stored copy in step.
 *
 * The restore runs in a layout effect so the restored rows are what first
 * paints. Saving waits for that restore to commit: the first render still holds
 * the empty initial state, and writing it would erase what is being restored.
 */
export function useStagedChangesMemory(current: StagedChanges, restore: (saved: StagedChanges) => void) {
  const [restored, setRestored] = useState(false)
  useLayoutEffect(() => {
    const saved = loadStagedChanges()
    if (saved) restore(saved)
    setRestored(true)
    // Mount only: `restore` is a fresh closure every render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])
  const { pending, pendingTools } = current
  useEffect(() => {
    if (!restored) return
    safeSetSessionItem(MCP_STAGED_CHANGES_KEY, stagedChangesSnapshot({ pending, pendingTools }))
  }, [restored, pending, pendingTools])
}
