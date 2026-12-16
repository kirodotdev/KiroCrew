import { readPersistedString } from '../hooks/usePersistedString'
import { safeRemoveItem, safeSetItem } from './safeStorage'

/**
 * The last company (IAM Identity Center) sign-in this browser used: the access
 * portal URL and its optional region.
 *
 * Two forms ask for the same pair: the Kiro sign-in chooser (Settings -> Agent
 * Harness, and the full-screen gate) and the Remote Crew launch form. Both seed
 * from these keys so a reload or gateway restart does not empty the fields, and
 * one entry fills the other too.
 *
 * The Kiro sign-in writes the pair only once that sign-in succeeded, and marks
 * the URL confirmed. The Remote Crew form writes it on launch, unconfirmed: the
 * crew signs in far away, so this browser never sees the outcome. A remembered
 * URL that no sign-in confirmed never hides the gateway's default (see
 * `initialCompanySignIn`): a typo kept from one failed attempt would otherwise
 * fill the field forever, ahead of the organization's right value.
 *
 * A portal URL and a region name are not secrets (the sign-in already records the
 * URL and `kirocrew kas whoami` prints it). Only what the user actually submitted
 * is kept, never a half-typed value.
 */
export const COMPANY_SIGN_IN_URL_KEY = 'mc-company-sign-in-url'
export const COMPANY_SIGN_IN_REGION_KEY = 'mc-company-sign-in-region'
/** The portal URL a Kiro sign-in last succeeded with on this browser. */
export const COMPANY_SIGN_IN_CONFIRMED_KEY = 'mc-company-sign-in-confirmed-url'

// Remote Crew accepts scheme-less URLs; the sign-in chooser uses type="url".
function normalizeCompanySignInUrl(startUrl: string): string {
  const url = startUrl.trim()
  return !url || /^[a-z][a-z\d+.-]*:\/\//i.test(url) ? url : `https://${url}`
}

export function readCompanySignIn(): { startUrl: string; region: string } {
  return {
    startUrl: normalizeCompanySignInUrl(readPersistedString(COMPANY_SIGN_IN_URL_KEY, '')),
    region: readPersistedString(COMPANY_SIGN_IN_REGION_KEY, ''),
  }
}

/**
 * What the Kiro sign-in form's company fields start with: the pair this browser
 * remembered when a sign-in confirmed it, else the gateway's default
 * (`GET /api/kas-login` `company_sign_in`: the saved setting, else the
 * edition's), else an unconfirmed remembered pair, else empty. The pair is taken
 * whole from one source, so a remembered URL never gets the gateway's region.
 * `fromDefault` is true only when the pair is the gateway's, so the form can say
 * where the URL came from.
 */
export function initialCompanySignIn(fallback?: {
  start_url?: string
  region?: string
}): { startUrl: string; region: string; fromDefault: boolean } {
  const remembered = readCompanySignIn()
  if (remembered.startUrl && isConfirmed(remembered)) return { ...remembered, fromDefault: false }
  const startUrl = (fallback?.start_url ?? '').trim()
  if (startUrl) return { startUrl, region: (fallback?.region ?? '').trim(), fromDefault: true }
  return remembered.startUrl ? { ...remembered, fromDefault: false } : { startUrl: '', region: '', fromDefault: false }
}

/** The pair a Kiro sign-in last succeeded with, stored as `{startUrl, region}` JSON. */
function readConfirmed(): { startUrl: string; region: string } | null {
  try {
    const value = JSON.parse(readPersistedString(COMPANY_SIGN_IN_CONFIRMED_KEY, 'null')) as unknown
    if (!value || typeof value !== 'object') return null
    const { startUrl, region } = value as { startUrl?: unknown; region?: unknown }
    return typeof startUrl === 'string' && typeof region === 'string' ? { startUrl, region } : null
  } catch {
    return null
  }
}

/** Does *pair* match the confirmed one, URL and region both? */
function isConfirmed(pair: { startUrl: string; region: string }): boolean {
  const confirmed = readConfirmed()
  // Exact, not `sameCompanyPortal`: two spellings the portal check calls equal can
  // be different portals to the gateway, and a miss only falls back to the default.
  return (
    !!confirmed &&
    normalizeCompanySignInUrl(pair.startUrl) === confirmed.startUrl &&
    pair.region.trim() === confirmed.region
  )
}

/**
 * Remember a company sign-in. An empty region clears the old one. `confirmed`
 * is true only when a Kiro sign-in with this pair succeeded. The confirmation
 * only ever describes the pair remembered now: an unconfirmed write of another
 * pair drops it, so it can never come back to vouch for a later write.
 */
export function rememberCompanySignIn(startUrl: string, region: string, { confirmed = false } = {}): void {
  const url = normalizeCompanySignInUrl(startUrl)
  if (!url) return
  const pair = { startUrl: url, region: region.trim() }
  if (!confirmed && !isConfirmed(pair)) safeRemoveItem(COMPANY_SIGN_IN_CONFIRMED_KEY)
  safeSetItem(COMPANY_SIGN_IN_URL_KEY, pair.startUrl)
  safeSetItem(COMPANY_SIGN_IN_REGION_KEY, pair.region)
  if (confirmed) safeSetItem(COMPANY_SIGN_IN_CONFIRMED_KEY, JSON.stringify(pair))
}

/**
 * Forget the remembered pair, and its confirmation with it, when it is the one
 * AWS just refused, so the next form opens on the gateway's default instead.
 * With *region*, AWS refused the pair (it could not tell which field was wrong),
 * so only that exact pair goes; without it, AWS refused the URL itself, whatever
 * the region.
 */
export function forgetCompanySignIn(startUrl: string, region?: string): void {
  const remembered = readCompanySignIn()
  if (!sameCompanyPortal(remembered.startUrl, startUrl)) return
  if (region !== undefined && remembered.region !== region.trim()) return
  safeRemoveItem(COMPANY_SIGN_IN_URL_KEY)
  safeRemoveItem(COMPANY_SIGN_IN_REGION_KEY)
  safeRemoveItem(COMPANY_SIGN_IN_CONFIRMED_KEY)
}

/**
 * Do two portal URLs name the same portal? Compares the way a user would write
 * one: case-insensitive, `https://` optional, trailing `/` ignored, and a missing
 * or root path treated as `/start`.
 */
export function sameCompanyPortal(a: string, b: string): boolean {
  const norm = (v: string) => {
    const value = v.trim().split('#')[0].toLowerCase().replace(/^https:\/\//, '').replace(/\/+$/, '')
    return value && !value.includes('/') ? `${value}/start` : value
  }
  return norm(a) !== '' && norm(a) === norm(b)
}
