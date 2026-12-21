/**
 * What a person types to name a Slack member: an email, a member ID, or a profile
 * link. Its own module so the Bots page's Channels dialog reads it without the
 * Share Slack access panel's chunk.
 */

/** A Slack member id: U or W, then upper-case letters and digits (the server's rule). */
function isSlackUserId(v: string): boolean {
  if (v.length < 2 || v.length > 20 || (v[0] !== 'U' && v[0] !== 'W')) return false
  for (const ch of v.slice(1)) {
    if (!((ch >= 'A' && ch <= 'Z') || (ch >= '0' && ch <= '9'))) return false
  }
  return true
}

/** An email address as the server takes it: one `@`, no spaces, a dotted domain. */
const EMAIL = /^[^@\s]{1,64}@[^@\s.]+(\.[^@\s.]+)+$/

/**
 * What the owner typed, as the add route takes it: an email, a member ID, or the
 * member ID in a Slack profile link (`https://<workspace>.slack.com/team/U0123ABC456`,
 * from Copy link to profile). `null` when it is none of them.
 */
export function parseAddInput(raw: string): { user_id: string } | { email: string } | null {
  const v = raw.trim()
  if (EMAIL.test(v) && v.length <= 254) return { email: v }
  if (isSlackUserId(v)) return { user_id: v }
  let url: URL
  try { url = new URL(v) } catch { return null }
  const host = url.hostname.toLowerCase()
  if (url.protocol !== 'https:' || !(host === 'slack.com' || host.endsWith('.slack.com'))) return null
  const m = /^\/team\/([^/]+)\/?$/.exec(url.pathname)
  return m && isSlackUserId(m[1]) ? { user_id: m[1] } : null
}
