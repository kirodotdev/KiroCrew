/**
 * The guide link form (`/go/setting/<id>`, `/go/place/<id>`), parsed with no
 * registry: chat markdown asks "is this a guide link?" on every anchor, so this
 * stays a leaf the first-load bundle can carry. What a link may open is
 * `guideLinks.ts`, loaded on the press.
 */
export const GO_PREFIX = '/go/'

export type GuideLinkKind = 'setting' | 'place'

/**
 * The slot a link guide runs in (`guide-link:<tab>`), as the gateway's
 * `guide_runs.LINK_SLOT_PREFIX` names it. No chat lives there.
 */
export const GUIDE_LINK_SLOT_PREFIX = 'guide-link:'

/** Whether *slotKey* is a link guide's slot rather than a chat's. */
export function isGuideLinkSlot(slotKey: string): boolean {
  return slotKey.startsWith(GUIDE_LINK_SLOT_PREFIX)
}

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
