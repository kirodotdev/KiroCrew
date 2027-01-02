import { registerModuleStateReset } from '../lib/moduleStateReset'

/**
 * Whether this browser holds no dashboard session at all, as opposed to one
 * that lapsed.
 *
 * The gateway's refresh endpoint answers `no_refresh_cookie` when the request
 * carried no refresh cookie: a browser opening the dashboard for the first
 * time, or one whose cookies are gone. Nothing expired there, so the banner and
 * the status capsule, which show only after that answer, say "not signed in"
 * rather than "session expired". `refreshOnce` records each terminal answer, so
 * `refresh_chain_revoked` or `invalid_refresh` keeps the expiry wording on that
 * page, and a rotation or any 2xx (`removeAuthBanner`) clears it.
 *
 * Its own module, importing nothing from `./client`, as `signInCommand.ts` is:
 * suites that mock that module wholesale still read it.
 */
let notSignedIn = false

export function noteNotSignedIn(value: boolean): void {
  notSignedIn = value
}

export function isNotSignedIn(): boolean {
  return notSignedIn
}

registerModuleStateReset(() => { notSignedIn = false })
