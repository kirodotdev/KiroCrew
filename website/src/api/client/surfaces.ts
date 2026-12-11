/**
 * Surfaces: an artifact a person drives work from, with its conductor, access rules
 * and agent status kept in the surface's own crew-log unit.
 *
 * The person's routes only. Agents write status through their own tools; this
 * client never sends a `status/*` entry, and the gateway refuses one from here.
 */

import type { ClientTransport } from './transport'

/** A spot on the surface's target, in its adapter's format. A canvas uses `{ section: <section shape id> }`. */
export type SurfaceAnchor = Record<string, unknown>

export type SurfaceStatusState = 'running' | 'waiting' | 'blocked' | 'done' | 'failed'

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
  access: { default: 'allow' | 'deny'; rules: { anchor: SurfaceAnchor; rule: 'allow' | 'deny' }[] }
  status: SurfaceStatus[]
  last_seq: number
}

/** The tag a surface's conductor conversation is created with. */
export interface SurfaceTag { id: string }

/** The entry types the person writes. */
export type PersonEntry =
  | { type: 'surface/conductor_set'; data: { conversation: string; agent: string }; adopt?: boolean }
  | { type: 'access/set'; data: { default: 'allow' | 'deny'; rules?: { anchor: SurfaceAnchor; rule: 'allow' | 'deny' }[] } }

/** A page's measure of one version of a diagram board (diagramGlitches.ts). */
export interface SurfaceTidyReport {
  token: string
  fixes: ({ id: string; h: number } | { id: string; clear: string })[]
  glitches: { kind: string; id: string; text: string }[]
}

export function createSurfacesEndpoints({ get, post, del, j }: ClientTransport) {
  const surfaces = {
    /** The artifact's live surfaces; ids whose unit is gone are dropped by the read. */
    artifactSurfaces: (slug: string) =>
      get(`/api/artifacts/${encodeURIComponent(slug)}/surfaces`).then(j) as Promise<{ surfaces: SurfaceRecord[] }>,
    /** A new surface over *artifact*. `adopt` names the artifact's companion chat: on a
     *  canvas it becomes the surface's conductor in the same request. */
    createSurface: (artifact: string, opts: { name?: string; adopt?: string } = {}) =>
      post('/api/surfaces', {
        artifact, ...(opts.name ? { name: opts.name } : {}), ...(opts.adopt ? { adopt: opts.adopt } : {}),
      }).then(j) as Promise<{ surface: SurfaceRecord }>,
    appendSurfaceEntry: (surfaceId: string, entry: PersonEntry) =>
      post(`/api/surfaces/${encodeURIComponent(surfaceId)}/entries`, entry).then(j) as Promise<{ surface: SurfaceRecord }>,
    deleteSurface: (surfaceId: string) =>
      del(`/api/surfaces/${encodeURIComponent(surfaceId)}`).then(j) as Promise<{ ok: true }>,
    /** What the page measured on a diagram board's version *token*: fixes the gateway
     *  applies as a step of the board's agent, and findings it tells the agent about. */
    tidySurface: (surfaceId: string, report: SurfaceTidyReport) =>
      post(`/api/surfaces/${encodeURIComponent(surfaceId)}/tidy`, report).then(j) as Promise<{ ok: true; version: number; fixed: string[] }>,
  }
  return { surfaces }
}
