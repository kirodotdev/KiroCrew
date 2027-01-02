/**
 * An Update that waits for a yes, because the new version gains something the moment
 * it is installed (`apps/update_ask.py`). The gateway answers with what is new and a
 * digest of exactly that list; the same call with the digest goes through. A version
 * that changed in between answers again with its own list.
 */

/** Machine-readable code of an update that waits for the person's yes. */
const APP_UPDATE_ADDS_PERMISSIONS = 'app_update_adds_permissions'

/** What a new version gains at once, as manifest fragments. */
export interface AddedPermissionSet {
  permissions?: Record<string, unknown>
  desktop?: { windows?: unknown[]; shortcuts?: unknown[] }
}

export interface UpdateAsk {
  version: string
  added: AddedPermissionSet
  /** Sent back as `permissionsConsent`: the yes to exactly this list. */
  consent: string
}

/** The answer's fields, off a resolved stream result or the JSON body of a rejected call. */
function answerFields(e: unknown): Record<string, unknown> {
  if (!e || typeof e !== 'object') return {}
  const body = (e as { body?: unknown }).body
  if (typeof body !== 'string') return e as Record<string, unknown>
  try {
    const parsed: unknown = JSON.parse(body)
    return parsed && typeof parsed === 'object' ? parsed as Record<string, unknown> : {}
  } catch {
    return {}
  }
}

/** What an answer says is new, whatever refused the update; a trust refusal carries it too. */
export function addedBy(e: unknown): UpdateAsk | null {
  const { version, added, consent } = answerFields(e)
  if (typeof consent !== 'string' || !added || typeof added !== 'object') return null
  return { version: typeof version === 'string' ? version : '', added: added as AddedPermissionSet, consent }
}

/** The list an update waits for a yes to, or null when it was refused for something else. */
export function updateAskOf(e: unknown): UpdateAsk | null {
  return answerFields(e).code === APP_UPDATE_ADDS_PERMISSIONS ? addedBy(e) : null
}

/**
 * Run *call*, asking for each list it comes back with. `declined` when the person said
 * no; any other failure rejects as *call* did.
 */
export async function withUpdateAsk<T>(
  call: (consent?: string) => Promise<T>,
  ask: (asks: UpdateAsk) => Promise<boolean>,
  consent?: string,
): Promise<{ declined: true } | { declined: false; result: T }> {
  let asks: UpdateAsk | null
  try {
    const result = await call(consent)
    asks = updateAskOf(result)
    if (!asks) return { declined: false, result }
  } catch (e) {
    asks = updateAskOf(e)
    if (!asks) throw e
  }
  if (!await ask(asks)) return { declined: true }
  return withUpdateAsk(call, ask, asks.consent)
}
