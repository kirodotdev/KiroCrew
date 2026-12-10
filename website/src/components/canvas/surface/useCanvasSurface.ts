/**
 * A canvas artifact's surface: read it, protect a section, and reach the conductor.
 *
 * There is no separate step to start a surface. The first word to the conductor (or
 * the first protected section) creates it, so a canvas nobody works on through a
 * surface never gets one.
 *
 * The record is read again every few seconds while the page is in view, so the
 * status agents write shows without a reload. Every write answers with the new
 * record, which replaces the cached one at once.
 *
 * The conductor is the artifact's companion chat, adopted: the gateway tags that
 * chat for the surface and names it as the conductor in one person request
 * (`adopt`). A surface that already exists (a section was protected first) adopts
 * through the conductor entry instead. A surface whose conductor is some other
 * chat is pointed at the companion chat, so the board has one chat.
 */

import { useCallback, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../../../api/client'
import type { SurfaceRecord } from '../../../api/client/surfaces'
import { withProtection } from './surfaceModel'

/** How often the record is read again while the page is visible. */
export const SURFACE_POLL_MS = 3000

export const surfaceQueryKey = (slug: string) => ['artifact-surfaces', slug] as const

export function useCanvasSurface(slug: string, enabled: boolean) {
  const qc = useQueryClient()
  const key = surfaceQueryKey(slug)
  const query = useQuery({
    queryKey: key,
    queryFn: () => api.artifactSurfaces(slug),
    enabled,
    refetchInterval: SURFACE_POLL_MS,
    refetchIntervalInBackground: false,
  })
  const surface: SurfaceRecord | null = query.data?.surfaces[0] ?? null
  // The newest record this page holds, read by the writes below between renders.
  const current = useRef(surface)
  current.current = surface
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const keep = useCallback((next: SurfaceRecord) => {
    current.current = next
    qc.setQueryData(key, (old: { surfaces: SurfaceRecord[] } | undefined) => ({
      surfaces: [next, ...(old?.surfaces ?? []).filter(s => s.id !== next.id)],
    }))
  }, [qc, key])

  /** Runs *op*; resolves to its result, or null when it failed. */
  const run = useCallback(async <T,>(op: () => Promise<T>): Promise<T | null> => {
    setBusy(true)
    setError(null)
    try {
      return await op()
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
      return null
    } finally {
      setBusy(false)
    }
  }, [])

  const ensure = useCallback(async (): Promise<SurfaceRecord> => {
    if (current.current) return current.current
    const { surface: created } = await api.createSurface(slug)
    keep(created)
    return created
  }, [slug, keep])

  // One adopt at a time: two quick sends must not adopt twice.
  const adopting = useRef<Promise<string | null> | null>(null)
  /** Makes the companion chat *slotKey* the board's conductor, creating the surface the
   *  first time; resolves to *slotKey*, or null when it failed. */
  const adopt = useCallback((slotKey: string): Promise<string | null> => {
    const s = current.current
    if (s?.conductor?.conversation === slotKey) return Promise.resolve(slotKey)
    if (adopting.current) return adopting.current
    const op = run(async () => {
      const now = current.current
      const next = now
        ? (await api.appendSurfaceEntry(now.id, {
          type: 'surface/conductor_set', data: { conversation: slotKey, agent: 'kirocrew' }, adopt: true,
        })).surface
        : (await api.createSurface(slug, { adopt: slotKey })).surface
      keep(next)
      return slotKey
    }).finally(() => { adopting.current = null })
    adopting.current = op
    return op
  }, [run, slug, keep])

  const setProtected = useCallback((sectionId: string, protect: boolean) => run(async () => {
    const s = await ensure()
    const { surface: next } = await api.appendSurfaceEntry(s.id, {
      type: 'access/set',
      data: withProtection(s, sectionId, protect),
    })
    keep(next)
    return next
  }), [run, ensure, keep])

  return { surface, loading: query.isLoading, busy, error, clearError: () => setError(null), adopt, setProtected }
}
