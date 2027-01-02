import { useEffect, useMemo, useRef } from 'react'
import type { QueryClient } from '@tanstack/react-query'
import type { McpServer } from '../types'

/** The two writers of a page's ['mcp-servers'] list that probe servers: a Probe
 *  MCP servers round (every row) and a Test or Retry server (one row).
 *
 *  A round reads each server early and answers only once its slowest server has,
 *  so a one-server probe the person pressed while it ran is the reading they are
 *  looking at: the round's answer keeps that row instead of painting its older
 *  reading back. A one-server probe that started before the round is still
 *  replaced by it: a local server's probes share one lock, so the round usually
 *  read that server afterwards. The round a probe started in is read right before
 *  its probe call, so Retry server's clear step does not count.
 *
 *  The round also read which servers there are when it started, so a row added since
 *  then stays, one removed since then stays away, and the list is read again after it.
 *
 *  shortcut: the page cannot see when the round read each server (a row's
 *  `probedAt` keeps the last good probe's time on a failure, so it is not a read
 *  time). A one-server probe started during the round therefore wins even when the
 *  round reached that server after it, and for a remote server, which takes no
 *  lock, either side of a probe started just before the round can be the newer
 *  one. Upgrade if the round's rows ever carry a per-row read time. */
export function useMcpProbeRound(queryClient: QueryClient) {
  const round = useRef(0)
  const probedAlone = useRef(new Set<string>())
  const knownAtStart = useRef(new Set<string>())
  // The bookkeeping lives in this mount: an answer that comes after the page was left
  // cannot tell what is newer than itself, so it only has the list read again.
  const mounted = useRef(true)
  useEffect(() => {
    mounted.current = true
    return () => { mounted.current = false }
  }, [])
  return useMemo(() => ({
    /** Probe MCP servers is starting a round. */
    start: () => {
      round.current += 1
      probedAlone.current = new Set()
      knownAtStart.current = new Set(queryClient.getQueryData<McpServer[]>(['mcp-servers'])?.map(row => row.name))
    },
    /** The round running as a one-server probe call starts, for writeOne. */
    current: () => round.current,
    /** The round's answer: every row, except one probed alone or added since the round started. */
    writeRound: (rows: McpServer[]) => {
      if (mounted.current) {
        const newer = probedAlone.current
        const known = knownAtStart.current
        const read = new Set(rows.map(row => row.name))
        queryClient.setQueryData<McpServer[]>(['mcp-servers'], prev => [
          ...rows.flatMap(row => {
            const now = prev?.find(x => x.name === row.name)
            if (prev && !now && known.has(row.name)) return []
            return [(newer.has(row.name) && now) || row]
          }),
          ...(prev ?? []).filter(row => !read.has(row.name) && !known.has(row.name)),
        ])
      }
      void queryClient.invalidateQueries({ queryKey: ['mcp-servers'] })
    },
    /** A one-server probe's answer replaces only its row. The row is fully annotated
     *  server-side, so it replaces the old one: a merge would keep a stale failing
     *  badge or sign-in note the response no longer carries. Returns whether the
     *  round running now keeps it, so the row has its answer already. */
    writeOne: (row: McpServer, startedIn: number | undefined) => {
      const kept = startedIn === round.current
      if (!mounted.current) {
        void queryClient.invalidateQueries({ queryKey: ['mcp-servers'] })
        return kept
      }
      if (kept) probedAlone.current.add(row.name)
      queryClient.setQueryData<McpServer[]>(['mcp-servers'], prev =>
        prev?.map(x => (x.name === row.name ? row : x)))
      return kept
    },
  }), [queryClient])
}
