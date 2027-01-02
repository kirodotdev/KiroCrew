import { useEffect, useState } from 'react'
import { useMutation, useQuery } from '@tanstack/react-query'
import { useNavigate } from 'react-router-dom'
import { useTranslation } from 'react-i18next'
import { Copy, Check, Circle, ArrowRight } from 'lucide-react'
import { api } from '../api/client'
import { Btn } from './ui'
import { settingsPath } from './settingsPath'
import { useAppSelector } from '../store'
import { copyToClipboard } from '../utils/clipboard'
import { findReport, parseErrorCode, reportForError } from '../utils/errorReport'
import ErrorBoundary from './ErrorBoundary'
import ErrorNotice from './ErrorNotice'
import { MobileConnectFrame } from './mobileConnect'
import { getMobileConnectRenderers } from './mobileConnectRenderers'
import { TailnetDirectLink, tailnetDirectActive } from './TailnetDirectLink'
import { useSharedCrewCapabilities } from '../hooks/sharedCrew/useSharedCrew'
import { useLinkRedeemed } from '../hooks/useLinkRedeemed'
import { sharedCrewPreviewOn } from '../api/sharedCrewUi'

/** Machine-readable code from a mint error's JSON body (same shape as the
 *  Settings card's helper): lets the UI blame configuration only when the
 *  server actually said `external_origin_unavailable`. */
const linkErrorCode = (error: unknown): string | undefined =>
  typeof error === 'object' && error !== null && 'body' in error
    ? parseErrorCode(typeof error.body === 'string' ? error.body : undefined)
    : undefined

/**
 * Handler error code → catalog key, for the one consumer of
 * `api.mobileLoginLink`. A code that retrying cannot clear names its action.
 *
 * The two 403s reuse the `mobileLoginCard` catalog keys rather than duplicating the
 * sentences into this namespace: the copy is identical, the strings are already
 * translated in all thirteen catalogs, and a component reading a `pages.*` core
 * key is the established shape here (`ApprovalModePicker`, `AddJobSplitButton`).
 * The other two entries stay on this dialog's own keys, whose wording is
 * dialog-specific.
 *
 * Every key is a plain string literal in an `as const` map, not a key assembled
 * at the call site, so the static key scan can see them — see
 * `src/i18n/dynamicKeys.test.ts`.
 */
const LINK_ERROR_KEYS = {
  external_origin_unavailable: 'components.mobileConnect.could_not_create_a_link_check_that_an_external_add',
  governance_denied: 'components.mobileConnect.phone_connection_is_disabled_by_policy_on_this_dep',
  restricted_session: 'pages.settings.mobileLoginCard.restricted_sessions_cannot_create_a_sign_in_link',
  caller_session_expired: 'pages.settings.mobileLoginCard.session_expired_sign_in_again_to_create_a_link',
} as const

/** Handler error code → catalog key for the phone-access QR mint. A code
 *  missing here gets the generic "try again" line, so only codes a retry can
 *  never clear are listed. */
const QR_ERROR_KEYS = {
  governance_denied: 'components.mobileConnect.phone_connection_is_disabled_by_policy_on_this_dep',
  caller_device_bound: 'components.mobileConnect.this_session_is_tied_to_this_device_so_a_code_made',
} as const

/**
 * "Connect your phone" — the sidebar entry's centered dialog (mockup A1).
 *
 * Renders one section per governed method the `/api/mobile-connect/methods`
 * endpoint returned (the CPP `mobile_connect` seam). The core draws two kinds
 * itself: `tailnet_qr` (server-rendered QR carrying a live session token,
 * minted ONLY on explicit click) and `login_link` (a sign-in URL, reusable inside its link window). A
 * downstream edition's kinds are drawn by the renderer seam in
 * `mobileConnectRenderers.tsx`, and those sections come first: a deployment
 * that contributes a method offers it as the primary way in, so the built-in
 * link sits below as the fallback. A kind with neither a built-in section nor a
 * registered renderer renders nothing, so an unknown method is absent rather
 * than a broken panel.
 *
 * Credentials are minted on demand and never on mount: the QR/link responses
 * carry live tokens, so nothing here fetches one until the user asks.
 *
 * The whole dialog: `MobileConnectFrame` (`mobileConnect.tsx`) around
 * `MobileConnectBody`. The shell draws the frame from its own bundle and loads
 * only the body from this chunk, so a body that fails to load leaves the frame
 * on screen with the failure inside it.
 */
export default function MobileConnectModal({ kinds, onClose }: { kinds: string[]; onClose: () => void }) {
  return (
    <MobileConnectFrame onClose={onClose}>
      <MobileConnectBody kinds={kinds} onClose={onClose} />
    </MobileConnectFrame>
  )
}

/** The dialog's sections, under the frame's title. */
export function MobileConnectBody({ kinds, onClose }: { kinds: string[]; onClose: () => void }) {
  const { t } = useTranslation()
  const hasQr = kinds.includes('tailnet_qr')
  // Only renderers whose kind this deployment actually offers: the endpoint has
  // already filtered every id through `capabilities.mobile_connect`, so a
  // registered renderer for a denied or absent method draws nothing.
  const editionSections = getMobileConnectRenderers().filter(r => kinds.includes(r.kind))
  // A plain tailnet link needs no token, so when the gateway serves one it
  // leads, and the token-carrying methods move under an Advanced fold for
  // devices that are not on the tailnet.
  const caps = useSharedCrewCapabilities()
  const direct = caps.capabilities.tailnet_direct
  // The direct link is a sharing surface: it shows only under the Shared Crew preview.
  const directActive = sharedCrewPreviewOn(caps.capabilities) && tailnetDirectActive(direct)

  const tokenSections = (
    <>
      {hasQr && (
        <p className="text-[12.5px] text-muted leading-relaxed mb-4">
          {t('components.mobileConnect.scan_with_your_phone_camera_to_continue_with_the_s')}
        </p>
      )}
      {/* Edition sections, each in its own ErrorBoundary so a throwing
          renderer disables only itself. Deliberately WITHOUT `fallback={null}`,
          unlike the Overview stat-card slot: a card that vanishes leaves a grid
          of siblings, but a registered section here can be the dialog's ONLY
          content, and silently emptying it would strand a user who reached it
          from a nav row that promised a way in. The default boundary keeps the
          section occupied, which is also what makes counting these sections a
          sound input to `standalone` below. */}
      {editionSections.map(r => (
        <ErrorBoundary key={r.kind} scope={`mobile-connect:${r.kind}`}>
          <r.component onClose={onClose} />
        </ErrorBoundary>
      ))}
      {hasQr && <TailnetQrSection onClose={onClose} />}
      {kinds.includes('login_link') && (
        <LoginLinkSection standalone={!hasQr && editionSections.length === 0} onClose={onClose} />
      )}
    </>
  )

  return (
    <>
    {caps.isError && (
      <div className="mb-4">
        <ErrorNotice
          message={caps.error instanceof Error ? caps.error.message : t('sharedCrew.session_state_failed')}
          report={reportForError(caps.error)}
          askAgent
          onHandoff={onClose}
          testId="mobile-connect-capabilities-error"
        />
        <Btn onClick={() => { void caps.refetch() }}>{t('components.mobileConnect.try_again')}</Btn>
      </div>
    )}
    {directActive && (
      <div className="mb-4">
        <TailnetDirectLink direct={direct} />
      </div>
    )}
    {directActive ? (
      <details className="border-t border-border pt-3" data-testid="mobile-connect-advanced">
        <summary className="cursor-pointer text-[12.5px] text-muted mb-2">{t('sharedCrew.direct_link_advanced')}</summary>
        {tokenSections}
      </details>
    ) : tokenSections}
    </>
  )
}

/** Copy button with a transient confirmation tick; failure is reported by the
 *  caller via `onResult` (a silent no-tick reads as success). */
function CopyBtn({ value, label, onResult }: { value: string; label: string; onResult?: (ok: boolean) => void }) {
  const [copied, setCopied] = useState(false)
  const copy = async () => {
    let ok = false
    try {
      ok = await copyToClipboard(value)
    } catch {
      ok = false
    }
    setCopied(ok)
    onResult?.(ok)
    if (ok) setTimeout(() => setCopied(false), 2000)
  }
  return (
    <Btn onClick={copy} className="whitespace-nowrap">
      {copied ? <Check size={14} /> : <Copy size={14} />} {label}
    </Btn>
  )
}

/** Closes the dialog once the phone has opened the code on screen: the code
 *  has done its job, and closing is what tells the user the scan worked.
 *  Returns the read's failure, if any, for the section to show. */
function useCloseOnceRedeemed(url: string | undefined, windowSecs: number, onClose: () => void) {
  const { redeemed, error } = useLinkRedeemed(url, windowSecs)
  useEffect(() => {
    if (redeemed) onClose()
  }, [redeemed, onClose])
  return error
}

/** Says the dialog could not find out whether the code was used, so a dialog
 *  that stays open after the phone signed in is explained. */
function LinkStatusError({ error, onClose, testId }: { error: Error | null; onClose: () => void; testId: string }) {
  const { t } = useTranslation()
  if (!error) return null
  return (
    <ErrorNotice
      variant="inline"
      className="text-[11.5px] mt-2"
      message={t('components.tailnetMobile.sign_in_check_failed')}
      askAgent
      report={reportForError(error)}
      onHandoff={onClose}
      testId={testId}
    />
  )
}

/** Tailnet QR: mint on explicit click when the machine state is `ready`;
 *  otherwise a one-line state + a path to the real setup card (Settings →
 *  Overview), never a rebuilt wizard. */
function TailnetQrSection({ onClose }: { onClose: () => void }) {
  const { t } = useTranslation()
  const navigate = useNavigate()
  // The active slot's key rides the mint so the server's restricted-session
  // guard sees the REAL session, not the shared `dashboard:ui` default.
  const activeSlot = useAppSelector(s => s.chat.activeSlot)
  const sessionKey = activeSlot ? `dashboard:${activeSlot}` : undefined
  // Single probe on open (the card's gentle-poll contract): the modal is
  // short-lived, and minting re-validates server-side anyway.
  const { data: status, isPending: probing, isError: probeFailed, error: probeError, refetch } = useQuery({
    queryKey: ['mobile-connect-tailnet-probe'],
    queryFn: () => api.tailnetMobile(),
    staleTime: 30_000,
    retry: false,
  })
  const mintQr = useMutation({ mutationFn: () => api.tailnetMobileQr(sessionKey) })
  const qrStatusError = useCloseOnceRedeemed(mintQr.data?.url, mintQr.data?.link_window_secs ?? 300, onClose)
  const [qrCopyFailed, setQrCopyFailed] = useState(false)

  const ready = status?.step === 'ready'
  // Settings cannot lift a policy block, so the card must not route there.
  const blockedByPolicy = status?.step === 'pinned' || status?.step === 'policy_off'
  return (
    <div className="mb-4">
      {probing && (
        <p className="text-[11.5px] text-muted mb-2">{t('components.mobileConnect.checking_remote_access')}</p>
      )}
      {/* askAgent on everywhere in this modal: it holds no draft (the link
          input is read-only), and a remote-access probe, a QR mint or a
          link mint that failed is gateway-side — what the agent can diagnose.
          Every notice passes onHandoff={onClose}: this modal is a fixed
          full-screen overlay, so without closing it the hand-off would land
          on a chat the user cannot see. */}
      {probeFailed && (
        <div className="flex items-center justify-between gap-2 mb-2">
          <ErrorNotice
            variant="inline"
            className="text-[11.5px]"
            message={t('components.mobileConnect.could_not_check_remote_access')}
            askAgent
            report={findReport(probeError?.message)}
            onHandoff={onClose}
            testId="mobile-connect-probe-error"
          />
          <Btn onClick={() => refetch()}>{t('components.mobileConnect.try_again')}</Btn>
        </div>
      )}
      {ready && !mintQr.data && (
        <div className="flex justify-center py-6">
          <Btn onClick={() => mintQr.mutate()} disabled={mintQr.isPending}>
            {mintQr.isPending
              ? t('components.mobileConnect.generating')
              : t('components.mobileConnect.show_qr_code')}
          </Btn>
        </div>
      )}
      {mintQr.data && (
        <div className="flex flex-col items-center gap-3 mb-2">
          <div className="bg-white p-2.5 rounded-lg leading-none">
            {/* Server-rendered PNG carrying a live session token — shown, never logged.
                Shown at its natural size, never a fixed box: the server draws each
                module as a whole number of pixels, and squeezing the code into a
                smaller box leaves its modules too small and soft for a phone camera.
                pixelated keeps a high-density screen's upscale sharp; max-w-full
                only shrinks a code wider than the dialog. */}
            <img
              src={mintQr.data.image}
              alt={t('components.mobileConnect.qr_code_for_mobile_access')}
              className="block max-w-full h-auto [image-rendering:pixelated]"
            />
          </div>
          <div className="flex items-center gap-2 w-full">
            <input
              readOnly
              value={mintQr.data.url}
              onFocus={e => e.currentTarget.select()}
              aria-label={t('components.mobileConnect.mobile_access_link')}
              className="flex-1 min-w-0 bg-bg border border-border rounded-md text-muted text-[11.5px] px-2.5 py-2 font-mono overflow-hidden text-ellipsis"
            />
            <CopyBtn value={mintQr.data.url} label={t('components.mobileConnect.copy_link')} onResult={ok => setQrCopyFailed(!ok)} />
          </div>
          {qrCopyFailed && (
            <ErrorNotice
              variant="inline"
              className="text-[11.5px] w-full"
              message={t('components.mobileConnect.copy_failed_select_the_link_and_copy_it_manually')}
              askAgent
              onHandoff={onClose}
              testId="mobile-connect-qr-copy-error"
            />
          )}
          <LinkStatusError error={qrStatusError} onClose={onClose} testId="mobile-connect-qr-status-error" />
        </div>
      )}
      {mintQr.isError && (
        <ErrorNotice
          variant="inline"
          className="text-[11.5px] mb-2"
          message={t(
            QR_ERROR_KEYS[linkErrorCode(mintQr.error) as keyof typeof QR_ERROR_KEYS] ||
              'components.mobileConnect.could_not_generate_a_code_try_again',
          )}
          askAgent
          report={findReport(mintQr.error?.message)}
          onHandoff={onClose}
          testId="mobile-connect-qr-error"
        />
      )}
      {status && blockedByPolicy && (
        <p className="w-full bg-bg-elevated border border-border rounded-lg px-3 py-2.5 mb-2 text-[12px] text-muted">
          {status.step === 'pinned'
            ? t('components.tailnetMobile.pinned_body')
            : t('components.tailnetMobile.policy_off_body')}
        </p>
      )}
      {status && !ready && !blockedByPolicy && (
        <button
          onClick={() => { onClose(); navigate(settingsPath({ tab: 'instances' })) }}
          className="w-full flex items-center justify-between gap-2 bg-bg-elevated border border-border rounded-lg px-3 py-2.5 mb-2 text-left cursor-pointer hover:bg-bg-hover transition-colors"
        >
          <span className="text-[12px] text-muted">
            {t('components.mobileConnect.remote_access_is_not_set_up_yet_finish_setup_to_ge')}
          </span>
          <ArrowRight size={14} className="shrink-0 text-muted" />
        </button>
      )}
      {ready && mintQr.data && (
        <div className="flex items-center justify-between gap-2">
          <p className="text-[11.5px] text-muted">
            <Circle className="lucide-inline text-accent scale-75" fill="currentColor" strokeWidth={0} />{' '}
            {t('components.mobileConnect.the_code_signs_you_in_automatically_and_expires_in', {
              // The SCAN window (link_window_secs), not the session TTL: the
              // QR stops being redeemable long before the session it opens
              // would expire — the exact confusion the server field exists for.
              minutes: Math.max(1, Math.round((mintQr.data.link_window_secs ?? 300) / 60)),
            })}
          </p>
          <Btn onClick={() => mintQr.mutate()} disabled={mintQr.isPending}>
            {t('components.mobileConnect.new_code')}
          </Btn>
        </div>
      )}
    </div>
  )
}

/** Sign-in link for the configured external origin. `standalone` means
 *  the QR section is absent (link-only editions / governance): no divider, and
 *  an intro that does not presuppose a camera alternative. */
function LoginLinkSection({ standalone, onClose }: { standalone: boolean; onClose: () => void }) {
  const { t } = useTranslation()
  // The active slot's key rides the request so the server's restricted-session
  // guard sees the REAL session, not the shared `dashboard:ui` default.
  const activeSlot = useAppSelector(s => s.chat.activeSlot)
  const sessionKey = activeSlot ? `dashboard:${activeSlot}` : undefined
  const createLink = useMutation({ mutationFn: () => api.mobileLoginLink(sessionKey) })
  const linkStatusError = useCloseOnceRedeemed(createLink.data?.url, createLink.data?.expires_in ?? 900, onClose)
  const [linkCopyFailed, setLinkCopyFailed] = useState(false)
  const showLinkQr = Boolean(createLink.data?.image)

  return (
    <div className={standalone ? '' : 'border-t border-border pt-3'}>
      <div className="text-[12px] text-muted mb-2">
        {standalone
          ? t('components.mobileConnect.create_a_one_time_sign_in_link_to_send_to_yourself')
          : t('components.mobileConnect.or_create_a_one_time_sign_in_link_to_send_to_yours')}
      </div>
      {!createLink.data && (
        <Btn onClick={() => createLink.mutate()} disabled={createLink.isPending}>
          {createLink.isPending
            ? t('components.mobileConnect.creating')
            : t('components.mobileConnect.create_sign_in_link')}
        </Btn>
      )}
      {showLinkQr && (
        <div className="flex justify-center mb-3">
          <div className="bg-white p-2.5 rounded-lg leading-none">
            {/* Same natural-size, pixelated rendering as TailnetQrSection's code:
                a phone camera needs whole-pixel modules. Carries a live token. */}
            <img
              src={createLink.data?.image}
              alt={t('components.mobileConnect.qr_code_for_the_sign_in_link')}
              className="block max-w-full h-auto [image-rendering:pixelated]"
            />
          </div>
        </div>
      )}
      {createLink.data && (
        <div className="flex items-center gap-2">
          <input
            readOnly
            value={createLink.data.url}
            onFocus={e => e.currentTarget.select()}
            aria-label={t('components.mobileConnect.one_time_sign_in_link')}
            className="flex-1 min-w-0 bg-bg border border-border rounded-md text-muted text-[11.5px] px-2.5 py-2 font-mono overflow-hidden text-ellipsis"
          />
          <CopyBtn value={createLink.data.url} label={t('components.mobileConnect.copy_link')} onResult={ok => setLinkCopyFailed(!ok)} />
        </div>
      )}
      {linkCopyFailed && (
        <ErrorNotice
          variant="inline"
          className="text-[11.5px] mt-2"
          message={t('components.mobileConnect.copy_failed_select_the_link_and_copy_it_manually')}
          askAgent
          onHandoff={onClose}
          testId="mobile-connect-link-copy-error"
        />
      )}
      <LinkStatusError error={linkStatusError} onClose={onClose} testId="mobile-connect-link-status-error" />
      {createLink.isError && (
        /* Blame configuration ONLY when the server said so; a policy denial
           and both dead-end 403s are terminal (retrying cannot succeed);
           anything else gets a plain retry line so the user does not hunt a
           config that is fine.
           Hand-off is on: the mint takes no user input, so the only thing this
           dialog holds is a read-only generated link that re-minting replaces.
           `report` is resolved from the RAW error message, not the copy below:
           the journal keys on what `apiFailure` threw, so a lookup by the
           translated sentence would miss and the hand-off would carry no
           endpoint, status or backend `code`. */
        <ErrorNotice
          variant="inline"
          askAgent
          className="text-[11.5px] mt-2"
          onHandoff={onClose}
          testId="mobile-connect-link-error"
          report={findReport(createLink.error?.message)}
          message={t(
            LINK_ERROR_KEYS[linkErrorCode(createLink.error) as keyof typeof LINK_ERROR_KEYS] ||
              'components.mobileConnect.could_not_create_a_link_try_again',
          )}
        />
      )}
      {createLink.data && (
        <p className="text-[11.5px] text-muted mt-2">
          {t(
            showLinkQr
              ? 'components.mobileConnect.the_code_and_link_expire_in_about_minutes_minute'
              : 'components.mobileConnect.the_link_works_once_and_expires_in_about_minutes',
            { minutes: Math.max(1, Math.round((createLink.data.expires_in ?? 900) / 60)) },
          )}
        </p>
      )}
    </div>
  )
}
