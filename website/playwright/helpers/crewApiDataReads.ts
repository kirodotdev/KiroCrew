import type { Page, Request } from '@playwright/test'

/**
 * The reads the "Load data through the Crew API" preview (`crew_api_data`) moves,
 * each as its old `/api/*` side and its Crew API Owner twin. Path only; the query
 * string is not part of the match.
 */
export const MIGRATED_READS = [
  { name: 'chat list', old: /^\/api\/chat\/slots$/, twin: /^\/v1\/crew\/owner\/chats$/ },
  { name: 'transcript', old: /^\/api\/chat\/slots\/[^/]+$/, twin: /^\/v1\/crew\/owner\/chats\/[^/]+$/ },
] as const

/** Static `/api/chat/slots/<word>` reads that are not a chat's transcript. */
const NOT_A_SLOT = new Set(['unrestored', 'follow-default'])

export interface ReadRecord {
  /** Every GET of a migrated read, in order: which read, which side, the path. */
  reads: { name: string; side: 'old' | 'twin'; path: string }[]
  stop: () => void
}

/** Record every GET the page sends to either side of a migrated read. */
export function recordMigratedReads(page: Page): ReadRecord {
  const reads: ReadRecord['reads'] = []
  const onRequest = (request: Request) => {
    if (request.method() !== 'GET') return
    const path = new URL(request.url()).pathname
    for (const read of MIGRATED_READS) {
      if (read.twin.test(path)) reads.push({ name: read.name, side: 'twin', path })
      else if (read.old.test(path) && !NOT_A_SLOT.has(path.split('/').pop() ?? '')) {
        reads.push({ name: read.name, side: 'old', path })
      }
    }
  }
  page.on('request', onRequest)
  return { reads, stop: () => page.off('request', onRequest) }
}
