/**
 * Renderer seam for CONNECT PAGES: `/connect/<provider>?n=<nonce>`.
 *
 * Another product (a web app the person is signed in to) can ask to be
 * connected to this crew by opening `kirocrew://connect/<provider>?n=<nonce>`
 * (the desktop resolver, `website/electron/deep-link.js`) or the same dashboard
 * route in a browser. The core owns the route and the link grammar; what the
 * page shows, and what pressing its button does, belongs to whoever ships that
 * provider's connector, so a downstream edition registers it here.
 *
 * Three properties are deliberate.
 *
 * **The link only opens a page.** The nonce is a one-time id the provider
 * issued for one attempt, never a credential. The component decides what to
 * show and must do nothing that changes state until the person presses its own
 * button; its own backend route decides what the nonce may redeem and with
 * which sign-in.
 *
 * **The kind is the link's provider grammar.** Kebab case, at most 64
 * characters, the same rule the desktop resolver applies, so a registered kind
 * is always reachable by a link and a padded or encoded one is refused here
 * instead of never matching.
 *
 * **The core registers nothing.** In the stock build every connect link shows
 * the page's "nothing handles this link" notice.
 */
import type { ComponentType } from 'react'
import { reportSeamCollision } from '../apps/seamCollision'
import { registerModuleStateReset } from '../lib/moduleStateReset'

/** Same rule as `resolveConnect` in website/electron/deep-link.js. */
const CONNECT_PROVIDER_RE = /^[a-z0-9]+(?:-[a-z0-9]+)*$/
const CONNECT_PROVIDER_MAX_LENGTH = 64
/** Same rule as `CONNECT_NONCE_RE` in website/electron/deep-link.js. */
const CONNECT_NONCE_RE = /^[A-Za-z0-9_-]{16,128}$/

export function isConnectProvider(value: unknown): value is string {
  return (
    typeof value === 'string' &&
    value.length <= CONNECT_PROVIDER_MAX_LENGTH &&
    CONNECT_PROVIDER_RE.test(value)
  )
}

export function isConnectNonce(value: unknown): value is string {
  return typeof value === 'string' && CONNECT_NONCE_RE.test(value)
}

export interface ConnectRenderer {
  /** The `<provider>` segment of the link this page draws. */
  kind: string
  /** The page body. Gets the link's nonce, already checked against the grammar. */
  component: ComponentType<{ nonce: string }>
}

const RENDERERS = new Map<string, ConnectRenderer>()

let loadedRenderers: Map<string, ConnectRenderer> | null = null
/** Test seam: back to the renderers registered at load, dropping any a test added. */
function __resetConnectRenderersForTests(): void {
  loadedRenderers ??= new Map(RENDERERS)
  RENDERERS.clear()
  for (const [kind, renderer] of loadedRenderers) RENDERERS.set(kind, renderer)
}
registerModuleStateReset(__resetConnectRenderersForTests)

/**
 * Register the page that draws one connect provider.
 *
 * Rejected through `reportSeamCollision` (throws in dev/test, warns and ignores
 * in production) when the kind is not a provider the link grammar admits or is
 * already registered: first registration wins, as in every additive seam.
 */
export function registerConnectRenderer(renderer: ConnectRenderer): void {
  const kind = renderer.kind
  if (!isConnectProvider(kind)) {
    reportSeamCollision(
      'connectRenderers',
      'a connect renderer needs a kebab-case provider of at most 64 characters',
    )
    return
  }
  if (RENDERERS.has(kind)) {
    reportSeamCollision('connectRenderers', `provider ${kind} already has a renderer; ignoring the duplicate`)
    return
  }
  RENDERERS.set(kind, { kind, component: renderer.component })
}

/** The renderer for `kind`, or `undefined` when nothing in this build draws it. */
export function getConnectRenderer(kind: string): ConnectRenderer | undefined {
  return RENDERERS.get(kind)
}
