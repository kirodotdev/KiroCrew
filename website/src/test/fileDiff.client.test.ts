/**
 * `api/fileDiff.ts`, the client of `/api/file-diff/*`, through the installed
 * transport: each URL carries exactly the parameters the routes read, the
 * summary is asked again while the gateway answers `computing` (with an
 * injected pause, so no clock), an abort ends the poll, and the whole-patch
 * reader pages hunks up to the total.
 */
import { afterEach, describe, expect, it } from 'vitest'

import '../api/client'
import { apiTransport, installApiTransport } from '../api/apiTransport'
import {
  fetchWholePatch, fileDiffBlobUrl, fileDiffHunksUrl, fileDiffLinesUrl, fileDiffSummaryUrl, pollFileDiffSummary,
  FILE_DIFF_HUNKS_PAGE_MAX, FILE_DIFF_LINES_PAGE_MAX,
} from '../api/fileDiff'
import type { FileDiffHunk, FileDiffSummary } from '../api/fileDiffTypes'

const real = { ...apiTransport }
afterEach(() => { installApiTransport(real) })

function summary(status: FileDiffSummary['status']): FileDiffSummary {
  return {
    diff_id: 'd1', status, kind: 'text', view: 'text', views: ['text'], redacted: false,
    old: { exists: true, size: 1, lines: 1 }, new: { exists: true, size: 1, lines: 1 },
    stats: { additions: 1, deletions: 1, hunks: 1 },
  }
}

/** A transport whose GETs answer from `answers` in order and record each URL. */
function scripted(answers: unknown[]) {
  const urls: string[] = []
  const bodies = new Map<Response, unknown>()
  const respond = (url: string) => {
    urls.push(url)
    const r = { status: 200 } as Response
    bodies.set(r, answers.shift())
    return Promise.resolve(r)
  }
  installApiTransport({ ...real, get: respond, getWithSignal: url => respond(url), j: r => Promise.resolve(bodies.get(r)) })
  return urls
}

describe('file diff URLs', () => {
  it('summary carries path, base, slot and view, encoded', () => {
    const url = fileDiffSummaryUrl({ path: '/p/a b&c.csv', base: 'snapshot', slot: 'chat:1', view: 'cells' })
    const q = new URL(url, 'http://x').searchParams
    expect(url.startsWith('/api/file-diff/summary?')).toBe(true)
    expect(q.get('path')).toBe('/p/a b&c.csv')
    expect(q.get('base')).toBe('snapshot')
    expect(q.get('slot')).toBe('chat:1')
    expect(q.get('view')).toBe('cells')
  })

  it('summary defaults the base to head and omits an absent slot and view', () => {
    const q = new URL(fileDiffSummaryUrl({ path: '/p/a' }), 'http://x').searchParams
    expect(q.get('base')).toBe('head')
    expect(q.has('slot')).toBe(false)
    expect(q.has('view')).toBe(false)
  })

  it('a snapshot summary sends the recorded change it shows, so a later edit never replaces it', () => {
    const snap = new URL(fileDiffSummaryUrl({ path: '/p/a', base: 'snapshot', slot: 's', view: 'text', change: 't1|b0|b1' }), 'http://x').searchParams
    expect(snap.get('change')).toBe('t1|b0|b1')
    const head = new URL(fileDiffSummaryUrl({ path: '/p/a', base: 'head', change: 't1|b0|b1' }), 'http://x').searchParams
    expect(head.has('change')).toBe(false)
  })

  it('page requests never ask past the route ceilings', () => {
    expect(new URL(fileDiffHunksUrl('d', 0, 10_000), 'http://x').searchParams.get('count')).toBe(String(FILE_DIFF_HUNKS_PAGE_MAX))
    const lines = new URL(fileDiffLinesUrl('d', 'new', 5, 99_999), 'http://x').searchParams
    expect(lines.get('count')).toBe(String(FILE_DIFF_LINES_PAGE_MAX))
    expect(lines.get('side')).toBe('new')
    expect(lines.get('start')).toBe('5')
    expect(fileDiffBlobUrl('d 1', 'old')).toBe('/api/file-diff/blob?diff_id=d+1&side=old')
  })
})

describe('pollFileDiffSummary', () => {
  it('asks the same URL again while the gateway is computing, then returns the settled answer', async () => {
    const urls = scripted([summary('computing'), summary('computing'), summary('modified')])
    const waits: number[] = []
    const seen: string[] = []
    const out = await pollFileDiffSummary({ path: '/p/a' }, {
      wait: ms => { waits.push(ms); return Promise.resolve() },
      onComputing: s => seen.push(s.status),
    })
    expect(out.status).toBe('modified')
    expect(urls).toHaveLength(3)
    expect(new Set(urls).size).toBe(1)
    expect(waits).toHaveLength(2)
    expect(seen).toEqual(['computing', 'computing'])
  })

  it('asks nothing while the view is hidden, so a hidden tab gives way to the visible one', async () => {
    const urls = scripted([summary('modified')])
    let shown = false
    const waits: number[] = []
    const out = await pollFileDiffSummary({ path: '/p/a' }, {
      visible: () => shown,
      // The tab comes back on screen after two pauses.
      wait: ms => { waits.push(ms); if (waits.length === 2) shown = true; return Promise.resolve() },
    })
    expect(out.status).toBe('modified')
    expect(waits).toHaveLength(2)
    expect(urls).toHaveLength(1)
  })

  it('stops polling when the signal aborts', async () => {
    scripted([summary('computing'), summary('computing')])
    const controller = new AbortController()
    const run = pollFileDiffSummary({ path: '/p/a' }, { signal: controller.signal })
    controller.abort()
    await expect(run).rejects.toMatchObject({ name: 'AbortError' })
  })
})

describe('fetchWholePatch', () => {
  it('pages every hunk into one unified patch', async () => {
    const hunk = (i: number): FileDiffHunk => ({ index: i, old_start: i + 1, old_lines: 1, new_start: i + 1, new_lines: 1, header: `@@ -${i + 1} +${i + 1} @@`, patch: `@@ -${i + 1} +${i + 1} @@\n-a${i}\n+b${i}\n` })
    const first = Array.from({ length: FILE_DIFF_HUNKS_PAGE_MAX }, (_, i) => hunk(i))
    const urls = scripted([{ hunks: first, total: FILE_DIFF_HUNKS_PAGE_MAX + 1 }, { hunks: [hunk(FILE_DIFF_HUNKS_PAGE_MAX)], total: FILE_DIFF_HUNKS_PAGE_MAX + 1 }])
    const patch = await fetchWholePatch('d1', 'a.ts')
    expect(urls).toHaveLength(2)
    expect(new URL(urls[1], 'http://x').searchParams.get('start')).toBe(String(FILE_DIFF_HUNKS_PAGE_MAX))
    expect(patch.startsWith('diff --git a/a.ts b/a.ts\n--- a/a.ts\n+++ b/a.ts\n@@ -1 +1 @@\n-a0\n+b0\n')).toBe(true)
    expect(patch).toContain(`+b${FILE_DIFF_HUNKS_PAGE_MAX}\n`)
  })

  it('pages by the segments each page returned, up to the page total', async () => {
    // A page the gateway cut short by its byte cap, over more segments than the
    // summary has hunks: the next request starts where this one ended.
    const seg = (i: number): FileDiffHunk => ({ index: i, old_start: i + 1, old_lines: 1, new_start: i + 1, new_lines: 1, header: `@@ -${i + 1} +${i + 1} @@`, patch: `@@ -${i + 1} +${i + 1} @@\n-a${i}\n+b${i}\n` })
    const urls = scripted([
      { hunks: [seg(0), seg(1)], total: 5 },
      { hunks: [seg(2)], total: 5 },
      { hunks: [seg(3), seg(4)], total: 5 },
    ])
    const patch = await fetchWholePatch('d1', 'a.ts')
    expect(urls.map(u => new URL(u, 'http://x').searchParams.get('start'))).toEqual(['0', '2', '3'])
    for (let i = 0; i < 5; i++) expect(patch).toContain(`+b${i}\n`)
  })
})
