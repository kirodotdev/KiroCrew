import { useEffect, useRef } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowLeftRight, Loader2 } from 'lucide-react'

import { ACP_BACKEND_KAS, configuredAcpBackend, type AcpBackendConfig } from '../../api/acpBackend'
import { api } from '../../api/client'
import { apiErrorCode } from '../../api/apiError'
import ErrorNotice from '../../components/ErrorNotice'
import { SIGN_IN_TEXT_BUTTON } from '../../components/KasLoginGate'
import KasProfileChoice from '../../components/KasProfileChoice'
import { Btn } from '../../components/ui'
import { Dialog, DialogBody, DialogContent, DialogHeader, DialogTitle } from '../../components/ui/dialog'
import { KAS_LOGIN_STATUS_KEY, signInErrorText, useSignInCacheReset } from '../../hooks/useKasLogin'
import { closeRelayCrews } from '../../hooks/useRelayViewerCrews'
import { i18nT } from '../../i18n/t'
import { reportForError } from '../../utils/errorReport'

/** Tell the gateway to forget the choice it holds, if it holds one. */
function drop(held: { current: string | null }) {
  const loginId = held.current
  held.current = null
  if (loginId) void api.kasLoginCancel(loginId).catch(() => {})
}

/**
 * Settings > Kiro account: change the Kiro profile of the stored company
 * sign-in without signing in again. The button asks the gateway to list the
 * sign-in's profiles; the dialog then shows the sign-in's own profile step
 * (`KasProfileChoice`), and the pick is stored by the same poll a sign-in uses.
 * Closing the dialog, or leaving the page, drops the choice the gateway holds.
 */
export function KiroProfileChange({ disabled }: { disabled: boolean }) {
  const queryClient = useQueryClient()
  const resetSignInCaches = useSignInCacheReset()
  // The choice the gateway is holding for this card, until it is stored or dropped.
  const held = useRef<string | null>(null)
  const gone = useRef(false)
  useEffect(() => {
    gone.current = false
    return () => {
      gone.current = true
      drop(held)
    }
  }, [])
  const begin = useMutation({
    mutationFn: api.kasLoginBeginProfileChoice,
    onSuccess: choice => {
      held.current = choice.login_id
      // Listed after the card went away: nobody is left to pick.
      if (gone.current) drop(held)
    },
  })
  const pick = useMutation({
    mutationFn: ({ loginId, arn }: { loginId: string; arn: string }) => api.kasLoginPoll(loginId, arn),
    onSuccess: (result, { loginId }) => {
      if (result.status !== 'authorized') return
      // Open relay Crew windows ran on the old profile.
      void closeRelayCrews()
      void queryClient.invalidateQueries({ queryKey: KAS_LOGIN_STATUS_KEY })
      void queryClient.invalidateQueries({ queryKey: ['kas-bundle'] })
      resetSignInCaches()
      if (loginId === held.current) {
        held.current = null
        begin.reset()
      }
    },
  })
  const close = () => {
    drop(held)
    begin.reset()
    pick.reset()
  }
  const choice = begin.data
  // A pick the gateway answered without storing it, and the sentence that says why.
  const notStored = pick.data && pick.data.status !== 'authorized'
  const notStoredText = pick.data?.status === 'expired'
    ? i18nT('pages.developer.kiroSignInCard.change_profile_timed_out')
    : pick.data?.code === 'sign_in_changed'
      ? i18nT('pages.developer.kiroSignInCard.change_profile_sign_in_changed')
      : i18nT('pages.developer.kiroSignInCard.change_profile_not_changed')
  const failure = begin.error ?? pick.error
  const expired = apiErrorCode(begin.error) === 'sign_in_expired'
  // Same config read (and key) as the card: on KAS every agent runs as this sign-in.
  const cfgQuery = useQuery<AcpBackendConfig>({ queryKey: ['kirocrewConfig'], queryFn: () => api.kirocrewConfig() })
  const mainOnKas = cfgQuery.data !== undefined && configuredAcpBackend(cfgQuery.data) === ACP_BACKEND_KAS
  let body = null
  if (apiErrorCode(begin.error) === 'no_other_profile') {
    body = (
      <p className="m-0 text-[13px] leading-relaxed text-muted" data-testid="kiro-profile-change-one">
        {i18nT('pages.developer.kiroSignInCard.change_profile_one')}
      </p>
    )
  } else if ((failure || notStored) && !(expired && cfgQuery.isPending)) {
    // An expiry waits for the config, as the app-level notice does, so the hand-off is not shown and then taken away.
    const shown = {
      message: failure ? signInErrorText(failure) : notStoredText,
      report: failure ? reportForError(failure) : undefined,
      testId: 'kiro-profile-change-error',
    }
    body = expired && mainOnKas ? (
      <ErrorNotice
        {...shown}
        noHandoffReason="on KAS every agent runs as this stored sign-in, which has expired, so the chat the hand-off would open fails on the same credential"
      />
    ) : (
      // askAgent on: the dialog holds no draft, and the hand-off closes it.
      <ErrorNotice {...shown} askAgent onHandoff={close} />
    )
  } else if (choice) {
    body = (
      <KasProfileChoice
        profiles={choice.profiles}
        selected={choice.selected}
        current={choice.current}
        busy={pick.isPending}
        notice=""
        askAgent={false}
        cancelLabel={i18nT('components.confirmDialog.cancel')}
        continueLabel={i18nT('pages.developer.kiroSignInCard.change_profile_continue')}
        intro={i18nT('pages.developer.kiroSignInCard.change_profile_effect')}
        onContinue={arn => pick.mutate({ loginId: choice.login_id, arn })}
        onCancel={close}
      />
    )
  }
  return (
    <>
      <Btn
        type="button"
        disabled={disabled || begin.isPending}
        onClick={() => begin.mutate()}
        className={`mt-1 ${SIGN_IN_TEXT_BUTTON}`}
        data-testid="kiro-profile-change"
      >
        {begin.isPending ? (
          <Loader2 className="lucide-inline animate-spin" aria-hidden="true" />
        ) : (
          <ArrowLeftRight className="lucide-inline" aria-hidden="true" />
        )}
        {i18nT('pages.developer.kiroSignInCard.change_profile')}
      </Btn>
      <Dialog open={body !== null} onOpenChange={open => { if (!open) close() }}>
        <DialogContent maxWidth={440} data-testid="kiro-profile-change-dialog">
          <DialogHeader>
            <DialogTitle>{i18nT('pages.developer.kiroSignInCard.change_profile')}</DialogTitle>
          </DialogHeader>
          <DialogBody>{body}</DialogBody>
        </DialogContent>
      </Dialog>
    </>
  )
}
