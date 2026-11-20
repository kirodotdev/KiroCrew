/**
 * A canvas artifact's surface: read it, start a thread on a spot, protect a
 * section, and reach the conductor.
 *
 * There is no separate step to start a surface. The first thread or the first
 * word to the conductor creates it, so a canvas nobody works on through a surface
 * never gets one.
 *
 * The record is read again every few seconds while the page is in view, so the
 * status agents write shows without a reload. Every write answers with the new
 * record, which replaces the cached one at once.
 *
 * A thread or the conductor is two writes: a conversation created with the
 * surface's tag, then the entry that names it on the surface. Neither half grants
 * anything alone, so a failure between them leaves a plain conversation behind
 * and nothing on the surface.
 */

import { useCallback, useRef, useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../../../api/client'
import type { SurfaceAnchor, SurfaceRecord } from '../../../api/client/surfaces'
import { newThreadId, withProtection } from './surfaceModel'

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

  const startThread = useCallback((anchor: SurfaceAnchor, title: string) => run(async () => {
    const s = await ensure()
    const thread = newThreadId(s)
    const slot = await api.createSurfaceSlot({ id: s.id, thread }, title)
    const { surface: next } = await api.appendSurfaceEntry(s.id, {
      type: 'thread/opened',
      data: { thread, anchor, conversation: slot.key },
    })
    keep(next)
    return { thread, conversation: slot.key }
  }), [run, ensure, keep])

  /** The conductor's conversation, created with the surface the first time. */
  const conductor = useCallback((title: string) => run(async () => {
    const s = await ensure()
    if (s.conductor) return s.conductor.conversation
    const slot = await api.createSurfaceSlot({ id: s.id }, title)
    const { surface: next } = await api.appendSurfaceEntry(s.id, {
      type: 'surface/conductor_set',
      data: { conversation: slot.key, agent: slot.agent || 'kirocrew' },
    })
    keep(next)
    return slot.key
  }), [run, ensure, keep])

  const setProtected = useCallback((sectionId: string, protect: boolean) => run(async () => {
    const s = await ensure()
    const { surface: next } = await api.appendSurfaceEntry(s.id, {
      type: 'access/set',
      data: withProtection(s, sectionId, protect),
    })
    keep(next)
    return next
  }), [run, ensure, keep])

  return { surface, loading: query.isLoading, busy, error, clearError: () => setError(null), startThread, conductor, setProtected }
}
