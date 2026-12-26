import type { McpServer } from '../../types'

/**
 * Whether this row's sign-in cannot work on the KAS harness at all. Crew sends a
 * server's own `oauth` block to the engine, except a block that names a client
 * secret or keeps nothing Crew sends (`oauthWithheld`, from
 * `mcp_oauth_projection.oauth_withheld`), so neither the chat guidance nor Sign in
 * could finish for that one. The same holds at the url of a provider whose vendor
 * has not admitted Kiro yet (`vendorPending`), unless the entry brings its own
 * `clientId`: the vendor refuses the engine's client, so no chat sign-in can
 * finish. A Connections provider is left to its card, and a sign-in Crew holds is
 * Crew's, not the harness's.
 * shortcut: an engine older than 0.66.104 drops every block, and this row cannot
 * see the engine version; the chat notice covers that case. Read the version
 * here if the gateway ever reports it per row.
 */
export function kasCannotSignIn(s: McpServer, managedProvider: unknown, onKas: boolean, vendorPending: unknown): boolean {
  return onKas && !managedProvider && (!!s.oauthWithheld || !!vendorPending) && !s.authCrewHeld
}
