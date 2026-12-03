import { i18nT } from '../i18n/t'
import { signInSentence } from './signInCommand'

/** A gateway id as `gateway_identity` mints it: uuid4 hex, 32 lowercase characters. */
const GATEWAY_ID = /^[0-9a-f]{32}$/

/**
 * The first 8 characters of the id of the Kiro Crew serving this page, or `''`.
 *
 * Read from the public `GET /api/health`, which carries `gateway_id` only to a
 * caller the gateway sees as direct-local, so a page reached any other way gets
 * `''`. A non-JSON reply, a missing or malformed id, or a failed request is `''`
 * too: the id is a hint, never a reason to change the refusal.
 */
async function servingGatewayIdPrefix(): Promise<string> {
  try {
    const r = await fetch('/api/health', { credentials: 'omit' })
    if (!r.ok) return ''
    const body = (await r.json()) as { gateway_id?: unknown } | null
    const id = body?.gateway_id
    return typeof id === 'string' && GATEWAY_ID.test(id) ? id.slice(0, 8) : ''
  } catch {
    return ''
  }
}

/**
 * Show, in *el*, the refusal for a pasted sign-in URL this gateway cannot verify.
 *
 * The `sign_in_url_not_verified_here` sentence goes on screen at once. When the
 * serving gateway then names its id, one more sentence naming it follows, so
 * the reader can compare it with the id `kirocrew token` printed beside their
 * URL. Nothing waits on the id read: it is a hint, so it must neither delay the
 * refusal nor hold the sign-in exchange the next attempt needs. Each sentence
 * carries the command and goes through `signInSentence` on its own, so a
 * container gateway's command replaces the catalog's in both.
 */
export function showNotVerifiedHere(el: HTMLElement): void {
  const lead = signInSentence(i18nT('api.client.sign_in_url_not_verified_here'))
  const shown = document.createTextNode(lead)
  el.textContent = ''
  el.append(shown)
  void servingGatewayIdPrefix().then((id) => {
    // Every later attempt empties *el* first, which detaches this node, so a
    // late id lands only in text no longer on screen.
    if (id) shown.data = `${lead} ${signInSentence(i18nT('api.client.sign_in_page_gateway_id', { id }))}`
  })
}
