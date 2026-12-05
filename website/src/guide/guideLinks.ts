/**
 * Guide links (`/go/setting/<id>`, `/go/place/<id>`): what a press may open,
 * decided in the tab before anything is asked of the gateway.
 *
 * Phase 1 of `docs/request-for-change/rfc-guide-links.md`. The link carries a
 * registry id, never a path. The tab's half of rules B1-B4 lives here; the
 * gateway holds the same rules again (`src/kiro_crew/guide_link_policy.py`).
 *
 * - B1: a link opens `settings.show` or `ui.show` and nothing else, and a
 *   `ui.show` only of a curated location (never an `auto:` id).
 * - B2: `ui.show` takes `location_id` only.
 * - B3: no setting the gateway's rule leaves out (the registry's `guidable`
 *   flag, plus `isSensitiveSetting`), no trust-root location, no plan whose
 *   gate step names such a setting.
 * - B4: no removal: a caution location, or a plan with a caution step.
 */
import { SETTINGS_REGISTRY } from '../components/commandPalette/settingsRegistry.gen'
import { settingsRoute } from '../components/commandPalette/settingsRoute'
import type { SettingEntry } from '../components/commandPalette/settingsTypes'
import type { GuideAction } from '../api/guide'
import { GUIDE_BUILD_DIGEST, GUIDE_CAUTION_LOCATIONS, GUIDE_PLANS } from '../uiLocations/guidePlans.gen'
import type { UiGuidePlan } from '../uiLocations/types'
import { isSensitiveSetting, isTrustRootLocationId, isTrustRootPath } from './findTargetPolicy'
import { guideClaimPlacements, resolveGuideAction } from './guideActions'

export const GO_PREFIX = '/go/'

export type GuideLinkKind = 'setting' | 'place'

/** Why a link opens nothing: the id is not in this build, or a link may not open it. */
export type GuideLinkRefusal = 'unknown' | 'refused'

export type GuideLinkResolution =
  | { ok: true; kind: GuideLinkKind; id: string; action: GuideAction; fallbackRoute: string }
  | { ok: false; reason: GuideLinkRefusal }

const ID_RE = /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,159}$/

/** The `/go/<kind>/<id>` path for a link, for authors (`GoLink`). */
export function guideLinkPath(kind: GuideLinkKind, id: string): string {
  return `${GO_PREFIX}${kind}/${encodeURIComponent(id)}`
}

/** `{kind, id}` of a `/go/...` href, or null for any other href. */
export function parseGuideLink(href: string | undefined | null): { kind: string; id: string } | null {
  if (!href || !href.startsWith(GO_PREFIX)) return null
  const rest = href.slice(GO_PREFIX.length).replace(/[?#].*$/, '')
  const parts = rest.split('/')
  if (parts.length !== 2 || !parts[0] || !parts[1]) return null
  let id: string
  try {
    id = decodeURIComponent(parts[1])
  } catch {
    return null
  }
  return { kind: parts[0], id }
}

/** Whether *href* is a guide link (whatever it names). */
export function isGuideLinkHref(href: string | undefined | null): boolean {
  return parseGuideLink(href) !== null
}

function settingEntry(id: string): SettingEntry | undefined {
  return SETTINGS_REGISTRY.find(e => e.id === id)
}

function resolveSetting(id: string): GuideLinkResolution {
  const entry = settingEntry(id)
  if (!entry) return { ok: false, reason: 'unknown' }
  if (entry.guidable !== true || isSensitiveSetting(entry)) return { ok: false, reason: 'refused' }
  return {
    ok: true,
    kind: 'setting',
    id,
    action: { id: 'settings.show', params: { setting_id: id } },
    fallbackRoute: settingsRoute(entry),
  }
}

/** Whether a link may open the curated place *id* with *plan* (B3, B4). */
function placeIsLinkable(id: string, plan: UiGuidePlan): boolean {
  if (isTrustRootLocationId(id) || GUIDE_CAUTION_LOCATIONS.includes(id)) return false
  for (const placement of plan.placements) {
    if (placement.route && isTrustRootPath(new URL(placement.route, 'http://guide.invalid').pathname)) return false
    for (const step of placement.steps) {
      if (step.caution === true) return false
      if (step.location && (isTrustRootLocationId(step.location) || GUIDE_CAUTION_LOCATIONS.includes(step.location))) return false
      if (step.kind === 'gate' && step.setting_id) {
        const gate = settingEntry(step.setting_id)
        if (!gate || gate.guidable !== true || isSensitiveSetting(gate)) return false
      }
    }
  }
  return true
}

function resolvePlace(id: string): GuideLinkResolution {
  if (id.startsWith('auto:')) return { ok: false, reason: 'refused' }
  const plan = Object.prototype.hasOwnProperty.call(GUIDE_PLANS, id) ? GUIDE_PLANS[id] : undefined
  if (!plan) return { ok: false, reason: 'unknown' }
  if (!placeIsLinkable(id, plan)) return { ok: false, reason: 'refused' }
  const route = plan.placements.find(p => p.route && p.route.startsWith('/') && !p.route.startsWith('//'))?.route
  return {
    ok: true,
    kind: 'place',
    id,
    action: { id: 'ui.show', params: { location_id: id } },
    fallbackRoute: route ?? '/',
  }
}

/** What a press on the guide link *href* opens, or why it opens nothing. */
export function resolveGuideLink(href: string | undefined | null): GuideLinkResolution {
  const parsed = parseGuideLink(href)
  if (!parsed || !ID_RE.test(parsed.id)) return { ok: false, reason: 'unknown' }
  if (parsed.kind === 'setting') return resolveSetting(parsed.id)
  if (parsed.kind === 'place') return resolvePlace(parsed.id)
  return { ok: false, reason: 'unknown' }
}

/**
 * Whether this tab can walk the link's guide here, and the placements to claim
 * it with. False when the place has no placement for this screen (a desktop
 * control on a phone, `location_not_on_this_screen`): the press then opens the
 * fallback route with no guide.
 */
export function linkWalkableHere(res: Extract<GuideLinkResolution, { ok: true }>): { ok: true; placements: (string | null)[] } | { ok: false } {
  // The digest the gateway stamps on a `ui.show` record is this bundle's own
  // (the same packaged index), so the local check carries it too.
  const local: GuideAction = res.action.id === 'ui.show' ? { ...res.action, build_digest: GUIDE_BUILD_DIGEST } : res.action
  if (!resolveGuideAction(local).ok) return { ok: false }
  return { ok: true, placements: guideClaimPlacements([local]) }
}
