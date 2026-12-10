/**
 * `permissions.connectionCalls`: the Connection tools an app asks the gateway to call
 * for it, with the sign-in Kiro Crew holds for that Connection.
 *
 * The manifest names them as `{ "<slug>": ["<tool>", ...] }`; the gateway stores
 * each approved one as the grant entry `<slug>/<tool>`
 * (`src/kiro_crew/apps/connection_call_grants.py`). This reads a raw manifest value
 * into those entries, keeping only tool names the gateway accepts, so the trust
 * prompt lists exactly what an approval can name.
 */

/** A tool name the gateway accepts: 1 to 128 of `A-Z a-z 0-9 _ - .`. */
const TOOL_NAME = /^[A-Za-z0-9_.-]{1,128}$/

/** The `<slug>/<tool>` entries of a raw `permissions.connectionCalls`, each once, in order. */
export function connectionCallEntries(value: unknown): string[] {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return []
  const out: string[] = []
  for (const [slug, tools] of Object.entries(value as Record<string, unknown>)) {
    if (!Array.isArray(tools)) continue
    for (const tool of tools) {
      if (typeof tool !== 'string' || !TOOL_NAME.test(tool)) continue
      const entry = `${slug}/${tool}`
      if (!out.includes(entry)) out.push(entry)
    }
  }
  return out
}
