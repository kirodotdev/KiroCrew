import { useContext, useEffect, useMemo, useState, type ReactNode } from 'react'
import { offlineProps } from '../utils/offline'
import { usePaneOnline } from '../lib/offlineReading'
import { OfflineInert } from './OfflineInert'
import { QueryClientContext } from '@tanstack/react-query'
import { ArrowLeft, Copy, KeyRound } from 'lucide-react'

import type { KasLoginStatus } from '../api/client'
import { i18nT } from '../i18n/t'
import { copyCode } from '../utils/clipboard'
import { KasLoginEmbedded, SignInBackContext, SignInOwnerOnly, type SignInBack, type SignInBackSlot } from './KasLoginGate'
import { useViewerIsNotOwner } from '../hooks/sharedCrew/useSharedCrew'
import { Dialog, DialogBody, DialogContent, DialogHeader, DialogTitle } from './ui/dialog'
import ErrorNotice from './ErrorNotice'
import { providerLabelFromWire } from './kasProviderLabel'
import { Btn, Card, IconButton } from './ui'

/** Closes the dialog once the flow reports a working sign-in. */
function CloseWhenSignedIn({ onDone }: { onDone: () => void }) {
  useEffect(() => { onDone() }, [onDone])
  return null
}

/**
 * The shared Kiro sign-in content (`KasLoginEmbedded`, driven by
 * `hooks/useKasLogin`): the sign-in choices, the browser wait or the device code,
 * cancel. The dialog below wraps it.
 * Settings > Kiro account renders it in its card for both states, passing
 * *renderSignedIn* for the signed-in summary, so the flow stays mounted when a
 * sign-in lands and its landed result settles; there the card draws the device
 * screen's heading and back control itself (`SignInBackContext`, `ownsHeading`).
 * *onSignedIn* runs once a sign-in lands, except a switch whose old account could
 * not be removed, or a sign-in that hid profiles: those stay open to be read.
 * Unmounting it mid-sign-in cancels the pending login (`useKasLoginFlow`).
 */
export function KiroSignInFlow({
  reauth = false,
  onSignedIn,
  renderSignedIn,
}: {
  reauth?: boolean
  onSignedIn?: () => void
  renderSignedIn?: (status: KasLoginStatus) => ReactNode
}) {
  return (
    <KasLoginEmbedded
      bare
      startInReauth={reauth}
      renderPending={() => null}
      renderAuthenticated={(status, { replaceWarning, hiddenProfiles }) =>
        renderSignedIn
          ? renderSignedIn(status)
          : replaceWarning || !onSignedIn
            ? null
            : hiddenProfiles > 0
              // The hidden line follows this one, so it reads as a sign-in that worked.
              ? <p className="text-center text-sm font-semibold text-text-strong">{i18nT('app.signed_in_with', { provider: providerLabelFromWire(status.provider) })}</p>
              : <CloseWhenSignedIn onDone={onSignedIn} />
      }
    />
  )
}

/**
 * The one Kiro sign-in dialog: Kiro Crew's own sign-in (the bundled engine's),
 * opened by every chat surface that offers it and by Settings' switch account and
 * sign in again. Its body is `KiroSignInFlow`. It closes itself once a sign-in lands.
 * *reauth* opens the choices over a stored sign-in: a switch, or one Kiro refused.
 * Closing it mid-sign-in cancels the pending login (`useKasLoginFlow`).
 */
export function KiroSignInDialog({
  open,
  onOpenChange,
  reauth = false,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
  reauth?: boolean
}) {
  const close = () => onOpenChange(false)
  // An embedded pane that goes offline keeps the dialog open, so a device-code
  // login under way survives a short drop. Its controls are held instead: a
  // provider picked offline, or a step back that cancels the login, could only
  // fail. A top-level page always reads online here.
  const paneOnline = usePaneOnline()
  // The device-code screen hands its back control to this header (next to the
  // title), so the way back to the choices sits where a dialog's back sits. The
  // screen keeps its own heading and hint under this header's "Sign in to Kiro".
  const [back, setBack] = useState<SignInBack | null>(null)
  const backSlot = useMemo<SignInBackSlot>(() => ({ set: setBack }), [])
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent maxWidth={440} data-testid="kiro-sign-in-dialog">
        <DialogHeader>
          {back ? (
            <IconButton
              aria-label={i18nT('components.kasLogin.use_different_sign_in')}
              disabled={back.disabled || !paneOnline}
              onClick={back.onBack}
              className="-ml-1"
              data-testid="kiro-sign-in-back"
            >
              <ArrowLeft size={16} aria-hidden="true" />
            </IconButton>
          ) : null}
          <DialogTitle>{i18nT('components.kasLogin.sign_in_to_kiro')}</DialogTitle>
        </DialogHeader>
        <DialogBody>
          <SignInBackContext.Provider value={backSlot}>
          <OfflineInert><KiroSignInFlow reauth={reauth} onSignedIn={close} /></OfflineInert>
          </SignInBackContext.Provider>
        </DialogBody>
      </DialogContent>
    </Dialog>
  )
}

/** Hands *children* whether this tab is known not to be the owner's. Every real
 *  mount sits under the app's QueryClient; a card rendered alone (an error row in
 *  isolation) has none, and there the owner's view is drawn. */
function WithViewerNotOwner({ children }: { children: (notOwner: boolean) => ReactNode }) {
  return useContext(QueryClientContext) != null
    ? <ViewerNotOwnerRead>{children}</ViewerNotOwnerRead>
    : <>{children(false)}</>
}

function ViewerNotOwnerRead({ children }: { children: (notOwner: boolean) => ReactNode }) {
  const { notOwner } = useViewerIsNotOwner()
  return <>{children(notOwner)}</>
}

/**
 * The signed-out line with its Sign in button, the one shape every chat surface
 * shows for Kiro Crew's own sign-in: before a first chat and under a failed one.
 * A failed turn's request id sits behind a copy control. A Shared Crew teammate
 * reads the Crew's-owner notice in place of the button, and *teammateTitle* in
 * place of *title*: signing the Crew in is the owner's.
 */
export function KiroSignInStrip({
  title,
  teammateTitle,
  reauth = false,
  requestId,
  testId,
  action,
}: {
  title: string
  /** The state a teammate reads where *title* asks for a sign-in only the owner may make. */
  teammateTitle?: string
  reauth?: boolean
  requestId?: string
  testId?: string
  /** Its own row under the line: a failed turn's Resume once the sign-in works, or the chat prompt's key line. */
  action?: ReactNode
}) {
  const paneOnline = usePaneOnline()
  const [open, setOpen] = useState(false)
  // copyCode resolves false when both clipboard paths fail; then the id is shown
  // as selectable text with the failure, so it can still be copied by hand.
  const [copyFailed, setCopyFailed] = useState(false)
  const copyRequestId = async (id: string) => {
    setCopyFailed((await copyCode(id)) === false)
  }
  return (
    <WithViewerNotOwner>{notOwner => (
      <Card className="mb-0 p-3 md:p-3 w-full min-w-0" data-testid={testId}>
        <div className="flex flex-wrap items-center gap-3">
          <p className="m-0 flex min-w-0 flex-1 items-center gap-2 text-[14px] font-semibold text-text-strong">
            <KeyRound className="lucide-inline text-accent" aria-hidden="true" />
            {notOwner ? (teammateTitle ?? title) : title}
          </p>
          {requestId ? (
            <IconButton
              aria-label={i18nT('components.kiroSignInPrompt.copy_request_id')}
              onClick={() => void copyRequestId(requestId)}
              data-testid="kiro-sign-in-copy-request-id"
            >
              <Copy size={14} aria-hidden="true" />
            </IconButton>
          ) : null}
          {notOwner ? null : (
            <Btn primary onClick={() => setOpen(true)} data-testid="kiro-sign-in-open" {...(paneOnline ? {} : offlineProps(false, i18nT('utils.offline.sign_in')))}>
              {i18nT('components.kiroSignInPrompt.sign_in')}
            </Btn>
          )}
        </div>
        {notOwner ? <SignInOwnerOnly className="mt-2" text={i18nT('components.kasLogin.crew_owner_only')} /> : null}
        {action ? <div className="mt-2 flex flex-wrap items-center gap-2">{action}</div> : null}
        {requestId && copyFailed ? (
          <ErrorNotice
            className="mt-2"
            variant="inline"
            message={i18nT('components.kiroSignInPrompt.copy_request_id_failed', { id: requestId })}
            onDismiss={() => setCopyFailed(false)}
            noHandoffReason="the agent runs as the Kiro sign-in this strip reports as not working, so a chat it opens fails the same way; the id is shown to select by hand"
            testId="kiro-sign-in-copy-request-id-failed"
          />
        ) : null}
        {notOwner ? null : <KiroSignInDialog open={open} onOpenChange={setOpen} reauth={reauth} />}
      </Card>
    )}</WithViewerNotOwner>
  )
}

/** The request id a failed row's text carries, for the copy control. */
export function requestIdOf(text: string): string | undefined {
  return /request[_ ]id:\s*([0-9a-f-]{8,})/i.exec(text)?.[1]
}
