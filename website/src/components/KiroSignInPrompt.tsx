import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'

import { api, type KasBundleStatus } from '../api/client'
import { ACP_BACKEND_KAS, type AcpBackendConfig } from '../api/acpBackend'
import { useKasLoginStatus } from '../hooks/useKasLogin'
import { i18nT } from '../i18n/t'
import { ApiKeyIgnoredText } from '../pages/developer/KiroSignInSources'
import { KiroSignInStrip } from './KiroSignInDialog'
import ErrorNotice from './ErrorNotice'
import UseKiroCliSignIn from './UseKiroCliSignIn'

/**
 * The Kiro sign-in, offered above the chat composer BEFORE a message fails.
 *
 * Shown only when the gateway says a new chat would fail for lack of Kiro
 * Crew's own sign-in (`chat_needs_sign_in` on `GET /api/kas-bundle`: KAS is the
 * main harness, its next spawn takes the bundle route, no usable sign-in is
 * stored, and the caller passes the owner gate; a Shared Crew teammate reads that
 * the Crew is not signed in, with the Crew's-owner notice in place of Sign in).
 * The dashboard never guesses the route itself, so the kiro-cli relay, where
 * kiro-cli's own login starts the chat, never sees it. That holds when a sign-in
 * would move new chats to the built-in engine (`sign_in_moves_to_engine`) too:
 * the chat works, so the offer stays in Settings.
 *
 * One line and a Sign in button that opens the shared sign-in dialog
 * (`KiroSignInDialog`). It goes away the moment the stored sign-in reads as
 * authenticated. When a `KIRO_API_KEY` is set and the engine is started without
 * it (`api_key_ignored`), the strip also names the setting that makes the key the
 * sign-in, the line Settings shows: the dialog has no way to enter a key.
 */
export default function KiroSignInPrompt() {
  // The same entries the app-level engine notice reads (`KasEngineNotice`), so
  // this adds no request of its own while that notice is mounted.
  const cfgQuery = useQuery<AcpBackendConfig>({
    queryKey: ['kirocrewConfig'],
    queryFn: () => api.kirocrewConfig(),
  })
  const kas = cfgQuery.data?.agent?.acp_backend === ACP_BACKEND_KAS
  const bundleQuery = useQuery<KasBundleStatus>({
    queryKey: ['kas-bundle'],
    queryFn: () => api.kasBundleStatus(),
    enabled: kas,
    retry: false,
  })
  const needed = kas && bundleQuery.data?.chat_needs_sign_in === true
  // A sign-in that lands in the dialog re-reads this entry; a terminal one is
  // seen within a minute.
  const status = useKasLoginStatus({ enabled: needed, poll: 60_000 })
  // Held here, not in the button: a refused copy re-reads the offer, and the line
  // stays when the offer it came from goes away.
  const [kiroCliFailed, setKiroCliFailed] = useState(false)
  if (!needed || status.data?.authenticated === true) return null
  const keyIgnored = bundleQuery.data?.api_key_ignored === true ? (
    <p className="m-0 text-[13px] leading-relaxed text-muted" data-testid="kiro-sign-in-prompt-api-key-ignored">
      <ApiKeyIgnoredText signedIn={false} />
    </p>
  ) : undefined
  // Machine owner only, and only while kiro-cli keeps a sign-in the gateway can
  // copy: the way in from a phone whose browser cannot open the sign-in page.
  const kiroCli = bundleQuery.data?.kiro_cli_sign_in_offered === true
    ? <UseKiroCliSignIn
        company={bundleQuery.data.kiro_cli_sign_in_company ?? ''}
        offer={bundleQuery.data.kiro_cli_sign_in_offer ?? ''}
        onFailed={setKiroCliFailed} />
    : undefined
  const kiroCliRefused = kiroCliFailed ? (
    <ErrorNotice
      variant="inline"
      message={i18nT('components.kiroSignInPrompt.use_kiro_cli_failed')}
      onDismiss={() => setKiroCliFailed(false)}
      noHandoffReason="the chat this would hand off to cannot start until the Crew is signed in"
      testId="kiro-cli-sign-in-failed"
    />
  ) : undefined
  const action = keyIgnored || kiroCli || kiroCliRefused ? <>{keyIgnored}{kiroCli}{kiroCliRefused}</> : undefined
  return (
    // Its own layer, the same as the status stack's bars beside it
    // (ChatPage.statusStackLayering.test.tsx pins this wrapper's shape).
    <div className="px-4 mx-auto w-full relative z-[2]" style={{ maxWidth: 'var(--mc-content-width, 900px)' }}>
      <div className="mb-1.5" data-testid="kiro-sign-in-prompt">
        <KiroSignInStrip
          title={i18nT('components.kiroSignInPrompt.title_engine')}
          teammateTitle={i18nT('components.kasLogin.crew_signed_out')}
          action={action}
        />
      </div>
    </div>
  )
}
