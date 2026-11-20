/**
 * Surfaces: an artifact a person drives work from, with its conductor, threads,
 * access rules and agent status kept in the surface's own crew-log unit.
 *
 * The person's routes only. Agents write status through their own tools; this
 * client never sends a `status/*` entry, and the gateway refuses one from here.
 */

import type { ChatSlot } from '../../types'
import type { ClientTransport } from './transport'

/** A spot on the surface's target, in its adapter's format. A canvas uses `{ section: <section shape id> }`. */
export type SurfaceAnchor = Record<string, unknown>

export type SurfaceStatusState = 'running' | 'waiting' | 'blocked' | 'done' | 'failed'

export interface SurfaceThread {
  id: string
  conversation: string
  agent: string | null
  anchor: SurfaceAnchor | null
  lost: boolean
  last_text: string | null
  closed: boolean
}

export interface SurfaceStatus {
  anchor: SurfaceAnchor
  /** Open: a state this build does not know still shows its label. */
  state: SurfaceStatusState | string
  label: string | null
  conversation: string | null
}

export interface SurfaceRecord {
  id: string
  target: { adapter: string; artifact: string } | null
  name: string | null
  conductor: { conversation: string; agent: string } | null
  threads: SurfaceThread[]
  access: { default: 'allow' | 'deny'; rules: { anchor: SurfaceAnchor; rule: 'allow' | 'deny' }[] }
  status: SurfaceStatus[]
  last_seq: number
}

/** The tag a conversation is created with: a surface's conductor, or one thread on it. */
export interface SurfaceTag { id: string; thread?: string }

/** The entry types the person writes. */
export type PersonEntry =
  | { type: 'surface/conductor_set'; data: { conversation: string; agent: string } }
  | { type: 'thread/opened'; data: { thread: string; anchor: SurfaceAnchor; conversation: string; agent?: string } }
  | { type: 'thread/closed'; data: { thread: string } }
  | { type: 'access/set'; data: { default: 'allow' | 'deny'; rules?: { anchor: SurfaceAnchor; rule: 'allow' | 'deny' }[] } }

export function createSurfacesEndpoints({ get, post, del, j }: ClientTransport) {
  const surfaces = {
    /** The artifact's live surfaces; ids whose unit is gone are dropped by the read. */
    artifactSurfaces: (slug: string) =>
      get(`/api/artifacts/${encodeURIComponent(slug)}/surfaces`).then(j) as Promise<{ surfaces: SurfaceRecord[] }>,
    createSurface: (artifact: string, name?: string) =>
      post('/api/surfaces', { artifact, ...(name ? { name } : {}) }).then(j) as Promise<{ surface: SurfaceRecord }>,
    appendSurfaceEntry: (surfaceId: string, entry: PersonEntry) =>
      post(`/api/surfaces/${encodeURIComponent(surfaceId)}/entries`, entry).then(j) as Promise<{ surface: SurfaceRecord }>,
    deleteSurface: (surfaceId: string) =>
      del(`/api/surfaces/${encodeURIComponent(surfaceId)}`).then(j) as Promise<{ ok: true }>,
    /** A new conversation tagged for a surface. The tag alone grants nothing: the
     *  surface must also name the conversation (`surface/conductor_set`, `thread/opened`). */
    createSurfaceSlot: (tag: SurfaceTag, title?: string) =>
      post('/api/chat/slots', { surface_tag: tag, ...(title ? { title } : {}) }).then(j) as Promise<ChatSlot>,
  }
  return { surfaces }
}
