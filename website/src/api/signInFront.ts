/**
 * Whether the front this dashboard is reached through lets a request with no
 * sign-in through.
 *
 * A relayed crew pane runs in an opaque origin (its sandbox has no
 * `allow-same-origin`), so its scripts, styles and fetches carry no cookie. A
 * front that signs in every request with its own cookie (an SSO-gated tunnel,
 * an authenticating proxy) refuses them, and the relay cannot load a pane
 * behind it.
 *
 * Read from one credential-less `GET /api/health`, which the gateway answers to
 * any caller with a body that carries `"ok": true`:
 * - `open`: a 2xx with that body, so the front let it through;
 * - `signin`: a 401, a 403 or a redirect;
 * - `unknown`: anything else, a sign-in page served with a 200 included.
 */
export type SignInFront = 'open' | 'signin' | 'unknown'

export async function probeSignInFront(): Promise<SignInFront> {
  try {
    const r = await fetch('/api/health', { credentials: 'omit', cache: 'no-store', redirect: 'manual' })
    if (r.type === 'opaqueredirect' || r.status === 401 || r.status === 403) return 'signin'
    if (!r.ok) return 'unknown'
    const body = (await r.json()) as { ok?: unknown } | null
    return body?.ok === true ? 'open' : 'unknown'
  } catch {
    return 'unknown'
  }
}

/** The ONE definition of the ['sign-in-front'] query. The answer is a property of
 *  the address the dashboard was opened at, so one probe serves the page. */
export const signInFrontQuery = {
  queryKey: ['sign-in-front'] as const,
  queryFn: probeSignInFront,
  staleTime: Infinity,
}
