/**
 * The dashboard's `?token=` sign-in credential, taken off the address bar
 * before the first render.
 *
 * The gateway sets the session cookie on the response to the page load that
 * carried the token, so nothing after boot needs it in the URL. Any screen
 * drawn before the chat page would otherwise keep it in the address bar and in
 * history, and the first-run setup gate holds the app back for as long as
 * setup takes. The chat page still reads the value once, for the prompt a
 * signed chat link carries.
 *
 * The page cannot check a token's signature, and the page load alone does not
 * say the token was good: when it fails, the gateway still serves the page on
 * the session cookie, or serves the signed-out shell. So the chat page gets the
 * token only once the gateway has said THIS token authenticates
 * (`/api/auth/me?token=` answers `token_accepted`). The question is asked at
 * capture, while the link is still inside its short window, and only for a
 * token that carries something the chat page acts on: a plain sign-in link or
 * an embedded pane's token costs no second request.
 */
import { exchangePastedToken } from '../api/client'
import { registerModuleStateReset } from './moduleStateReset'

type TokenPrompt = typeof import('../utils/tokenPrompt')

/** Whether the gateway accepts *token* as the credential of a request. */
export type ConfirmToken = (token: string) => Promise<boolean>

const gatewayAccepts: ConfirmToken = async token => (await exchangePastedToken(token)).tokenAccepted

let urlToken: Promise<string | null> | null = null

/** Whether the chat page would act on *token*'s claims (useSignedLinkAnchor). */
function carriesClaims({ extractPromptFromToken, extractSlackContextFromToken }: TokenPrompt, token: string): boolean {
  const { sessionKey, channel, threadTs } = extractSlackContextFromToken(token)
  return extractPromptFromToken(token) !== null || sessionKey !== null || (channel !== null && threadTs !== null)
}

/** Read `?token=` and strip only that param from the address. Call once, before render. */
export function captureUrlToken(
  win: Pick<Window, 'location' | 'history'> = window,
  confirm: ConfirmToken = gatewayAccepts,
): void {
  const url = new URL(win.location.href)
  const token = url.searchParams.get('token') || null
  // A refusal, an unreachable gateway or an unreadable answer all drop the token.
  // The decoder is loaded on demand so this boot-time module stays small.
  urlToken = token
    ? import('../utils/tokenPrompt')
      .then(m => carriesClaims(m, token) && confirm(token))
      .then(ok => (ok ? token : null), () => null)
    : null
  if (!url.searchParams.has('token')) return
  url.searchParams.delete('token')
  win.history.replaceState(win.history.state, '', url.pathname + url.search + url.hash)
}

/** True while a captured token has not been taken yet, confirmed or not. */
export function hasUrlToken(): boolean {
  return urlToken !== null
}

/** The captured token, once, and only if the gateway accepted it: otherwise null. */
export function takeUrlToken(): Promise<string | null> {
  const token = urlToken ?? Promise.resolve(null)
  urlToken = null
  return token
}

/** Test seam: no token captured, as at load. */
export function __resetUrlTokenForTests(): void {
  urlToken = null
}
registerModuleStateReset(__resetUrlTokenForTests)
