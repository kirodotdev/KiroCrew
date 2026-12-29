// The gateway's `_PORTAL_HOST_RE` and `_REGION_RE` (src/kiro_crew/auth/service.py). It
// picks the Region of a sign-in sent without one, and this only shows that pick, so
// the two must agree: test/fixtures/sso_portal_regions.json is run against both.
const PORTAL_URL_RE =
  /^(?:https:\/\/)?(?:ssoins-[0-9a-z]+\.(?:([a-z0-9-]+)\.portal\.amazonaws\.com|portal\.([a-z0-9-]+)\.app\.aws)|start\.(?:(us-gov-[a-z0-9-]+)\.)?us-gov-home\.awsapps\.com)(?:\/.*)?$/
const REGION_RE = /^[a-z]{2}(-[a-z]+)+-\d{1,2}$/

/**
 * The Region the gateway uses for a company sign-in URL when none is chosen, or
 * null when the URL shows none. `guessed` is true for the GovCloud portal whose
 * URL names no Region.
 */
export function portalRegion(startUrl: string): { region: string; guessed: boolean } | null {
  const match = PORTAL_URL_RE.exec(startUrl.trim().split('#')[0].toLowerCase())
  if (!match) return null
  const named = match[1] ?? match[2] ?? match[3]
  if (!named) return { region: 'us-gov-west-1', guessed: true }
  return REGION_RE.test(named) ? { region: named, guessed: false } : null
}
