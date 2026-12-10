import { useEffect, useState } from 'react'

/**
 * Whether this browser holds no dashboard session at all, as opposed to one
 * that lapsed.
 *
 * The gateway's refresh endpoint answers `no_refresh_cookie` when the request
 * carried no refresh cookie: a browser opening the dashboard for the first
 * time, or one whose cookies are gone. Nothing expired there, so the sign-in
 * surfaces say "not signed in" rather than "session expired". `refreshOnce`
 * records each answer; a revoked chain or an invalid refresh token keeps the
 * expiry wording.
 *
 * Its own module, importing nothing from `./client`: suites that mock that
 * module wholesale still render the gate's sentences through this one.
 */
let notSignedIn = false

export function noteNotSignedIn(value: boolean): void {
  notSignedIn = value
}

export function isNotSignedIn(): boolean {
  return notSignedIn
}

/**
 * `isNotSignedIn()` for a component. Re-read on each auth-banner event: the
 * client records the refresh answer before it raises the banner, and clears it
 * once auth works again.
 */
export function useNotSignedIn(): boolean {
  const [value, setValue] = useState<boolean>(isNotSignedIn)
  useEffect(() => {
    const sync = () => setValue(isNotSignedIn())
    const kinds = ['mc-auth-required', 'mc-auth-cleared', 'mc-auth-recovered'] as const
    for (const kind of kinds) window.addEventListener(kind, sync)
    sync()
    return () => {
      for (const kind of kinds) window.removeEventListener(kind, sync)
    }
  }, [])
  return value
}
