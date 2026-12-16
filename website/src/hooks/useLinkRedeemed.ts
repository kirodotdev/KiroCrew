import { useMemo } from 'react'
import { useQuery, type Query } from '@tanstack/react-query'
import { api } from '../api/client'

/** How often the dashboard asks at first whether the code on screen has been used. */
export const LINK_STATUS_POLL_MS = 2000

/**
 * The wait before the next read, by how long the code has been on screen.
 *
 * A phone that is going to scan the code usually does so within seconds, so
 * the first half minute asks every 2 s and the dialog closes promptly. A code
 * left up is asked about less and less often: the gateway records every
 * admitted request, and a slow close costs nothing once the user has looked
 * away. About 52 reads over a five-minute window instead of 150.
 */
export function linkStatusPollMs(shownForMs: number): number {
  if (shownForMs < 30_000) return LINK_STATUS_POLL_MS
  if (shownForMs < 120_000) return 5000
  return 10_000
}

/** The `?token=` of a sign-in URL the gateway minted, or undefined. */
function linkToken(url: string | undefined): string | undefined {
  if (!url) return undefined
  try {
    return new URL(url).searchParams.get('token') || undefined
  } catch {
    return undefined
  }
}

/** One answer to "has this code been used?". */
interface LinkStatus {
  redeemed: boolean
}

/**
 * True when a failed read is the gateway's final word, so asking again cannot
 * change it: 404 for a link this session did not lend, 401 or a plain 403 for
 * a caller it will not answer. Anything else (a dropped connection, a 5xx from
 * a restarting gateway or tunnel, a 429, the 403 that starts a session
 * renewal) can pass, and the wait goes on. Read off the rejection's `status`
 * rather than `instanceof ApiError`, as `isNotFound` does, so it holds under a
 * mocked `api/client`.
 */
function isFinalRefusal(error: unknown): boolean {
  const { status, authRequired } = (error ?? {}) as { status?: unknown; authRequired?: unknown }
  if (status === 404 || status === 401) return true
  return status === 403 && authRequired !== true
}

/**
 * True when a failed read is one the surface should show. Two are not: the
 * 404 for a link this session did not lend, which is the gateway's ordinary
 * "not yours" and is not journaled either, and the 403 that starts a session
 * renewal, which the transport already handles.
 */
function isWorthShowing(error: unknown): boolean {
  const { status, authRequired } = (error ?? {}) as { status?: unknown; authRequired?: unknown }
  return status !== 404 && !(status === 403 && authRequired === true)
}

/** True while another read could still turn up a sign-in. */
function stillWaiting(query: Query<LinkStatus>): boolean {
  if (query.state.data?.redeemed) return false
  return !(query.state.status === 'error' && isFinalRefusal(query.state.error))
}

/**
 * True once the phone has opened the sign-in link `url` this dashboard minted,
 * so the surface showing the code can take it off screen.
 *
 * Asks only while there is something to wait for: from the moment the code
 * appears until the link is opened or its click window (`windowSecs`) closes,
 * after which a first sign-in can no longer happen. The reads thin out the
 * longer the code stays up (`linkStatusPollMs`). A read the gateway refuses
 * for good ends the wait, and the code simply stays up until the user closes
 * it, as it did before; a read that failed in passing is asked again at the
 * next interval. React Query skips the reads while the tab is hidden, so
 * coming back to the tab asks once more, the click window notwithstanding:
 * the phone may have signed in meanwhile, and the gateway still answers.
 *
 * The answer is keyed by the token it was read for, so a fresh code (a new
 * `url`) starts unredeemed in the same render instead of inheriting the last
 * code's answer for a frame. The key holds a credential, like the mint answer
 * it comes from, so the entry is dropped as soon as nothing shows the code.
 *
 * `error` is the latest read's failure while the answer is still unknown, for
 * the surface to show: without it a gateway that cannot answer would leave the
 * code up with nothing to say why it never closes. It clears as soon as a
 * later read succeeds.
 */
export function useLinkRedeemed(
  url: string | undefined,
  windowSecs: number,
): { redeemed: boolean; error: Error | null } {
  const token = linkToken(url)
  // When this code came on screen. Held outside the query so a failed first
  // read, or a refetch after the entry was dropped, cannot restart the window.
  // eslint-disable-next-line react-hooks/exhaustive-deps -- a new token is a new code, shown from now
  const shownSince = useMemo(() => Date.now(), [token])
  const { data, error } = useQuery<LinkStatus>({
    queryKey: ['mobile-link-status', token],
    enabled: token !== undefined,
    queryFn: async () => {
      const { redeemed } = await api.mobileLinkStatus(token as string)
      return { redeemed }
    },
    refetchInterval: query => {
      if (!stillWaiting(query)) return false
      const shownFor = Date.now() - shownSince
      return shownFor < windowSecs * 1000 ? linkStatusPollMs(shownFor) : false
    },
    refetchOnWindowFocus: query => (stillWaiting(query) ? 'always' : false),
    retry: false,
    gcTime: 0,
    staleTime: Infinity,
    refetchOnReconnect: false,
  })
  const redeemed = data?.redeemed === true
  return { redeemed, error: !redeemed && error && isWorthShowing(error) ? error : null }
}
