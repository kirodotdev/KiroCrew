/**
 * Where the chat's "needs a client secret" notice links to: the server's MCP
 * Servers row, which opens its client secret field. Kept apart from the row
 * component so the chat bundle does not load it.
 */

/** The `?server=` the notice links with: that row opens its field. */
export const CLIENT_SECRET_SERVER_PARAM = 'server'

/** Where the chat notice sends a person to enter the client secret of *server*. */
export function clientSecretHref(server: string): string {
  return `/capabilities?tab=mcp-servers&${CLIENT_SECRET_SERVER_PARAM}=${encodeURIComponent(server)}`
}
