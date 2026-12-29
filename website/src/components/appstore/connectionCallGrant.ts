/**
 * The approval state of `permissions.connectionCalls` entries, without the Connection
 * registry: the staged-grants reader runs on the first load, and the registry does not.
 */

/** The Connection slug of a `<slug>/<tool>` entry. */
export function connectionSlugOf(entry: string): string {
  const cut = entry.indexOf('/')
  return cut < 0 ? entry : entry.slice(0, cut)
}

export type ConnectionCallsGrant = {
  approved: string[]
  staged: string[]
  /** The id of the sign-in Crew holds per Connection; `null` when none is held. */
  grants?: Record<string, string | null>
  /** Connections whose held sign-in the vendor refused: Reconnect replaces it. */
  refused?: string[]
  /** Connections whose sign-in could not be read this time. */
  unreadable?: string[]
  /** Kiro Crew holds no sign-in at all (its MCP sign-in preview is off), so Connect cannot give it one. */
  crewSignInOff?: boolean
  /** Connections Connect would not give Crew a sign-in for: `not_owned` (the configured
   *  server keeps its own sign-in) or `harness_sign_in` (the agent harness keeps its own). */
  connectBlocked?: Record<string, 'not_owned' | 'harness_sign_in'>
  /** The id of the harness chats run on, sent with a `harness_sign_in` block so the card can name it. */
  chatHarness?: string
}

/** Whether a held-back entry can be approved now: its Connection's sign-in is held and was read. */
export function connectionCallSelectable(grant: ConnectionCallsGrant | undefined, entry: string): boolean {
  const slug = connectionSlugOf(entry)
  return typeof grant?.grants?.[slug] === 'string' && !(grant.unreadable || []).includes(slug)
}

/** The `{slug: grant id}` the page sends back with an approval of *entries*. */
export function connectionCallGrantsShown(grant: ConnectionCallsGrant | undefined, entries: string[]): Record<string, string> {
  const shown: Record<string, string> = {}
  for (const entry of entries) {
    const id = grant?.grants?.[connectionSlugOf(entry)]
    if (typeof id === 'string') shown[connectionSlugOf(entry)] = id
  }
  return shown
}
