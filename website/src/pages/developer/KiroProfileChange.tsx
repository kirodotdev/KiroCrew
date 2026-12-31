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
 * Settings > Kiro account, and with *auto* a chat whose profile was deleted:
 * change the Kiro profile of the stored company sign-in without signing in
 * again. The button asks the gateway to list the
 * sign-in's profiles; the dialog then shows the sign-in's own profile step
 * (`KasProfileChoice`), and the pick is stored by the same poll a sign-in uses.
 * Closing the dialog, or leaving the page, drops the choice the gateway holds.
 * *auto* shows no button: the dialog opens by itself, once.
 */
export function KiroProfileChange({ disabled = false, auto = false }: { disabled?: boolean; auto?: boolean }) {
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
  const { mutate: beginNow } = begin
  const asked = useRef(false)
  useEffect(() => {
    if (!auto || asked.current) return
    asked.current = true
    beginNow()
  }, [auto, beginNow])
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
  // The gateway's sentence for this code is English; the card's is translated.
  const beginCode = apiErrorCode(begin.error)
  // Observed only: the sign-in's own status read. Kiro Crew may itself take only codes
  // (a container, started over SSH), and then opening it on its own computer does not help.
  const { data: signIn } = useQuery({ queryKey: KAS_LOGIN_STATUS_KEY, queryFn: api.kasLoginStatus, enabled: false })
  const noProfile = beginCode === 'no_kiro_profile'
  const blocked = beginCode === 'organization_blocked'
  const failureText = noProfile
    ? i18nT('components.kasLogin.no_kiro_profile_body')
    : blocked
      ? i18nT('pages.chat.gatewayNotice.organization_blocked')
      : beginCode === 'device_code_sign_in_off'
      ? i18nT(signIn?.transport === 'loopback'
        ? 'pages.developer.kiroSignInCard.change_profile_code_sign_in_off'
        : 'pages.developer.kiroSignInCard.change_profile_code_sign_in_off_code_only')
      : failure ? signInErrorText(failure) : ''
  const deletedWithCodesOff = auto && beginCode === 'device_code_sign_in_off'
  const cannotChatOnKas = noProfile || blocked || beginCode === 'sign_in_expired' || deletedWithCodesOff
  // Same config read (and key) as the card: on KAS every agent runs as this sign-in.
  const cfgQuery = useQuery<AcpBackendConfig>({ queryKey: ['kirocrewConfig'], queryFn: () => api.kirocrewConfig() })
  const mainOnKas = cfgQuery.data !== undefined && configuredAcpBackend(cfgQuery.data) === ACP_BACKEND_KAS
  let body = null
  if ((failure || notStored) && !(cannotChatOnKas && cfgQuery.isPending)) {
    // Wait for the backend before offering a hand-off that might not work.
    const shown = {
      message: failure ? failureText : notStoredText,
      report: failure ? reportForError(failure) : undefined,
      testId: 'kiro-profile-change-error',
    }
    body = cannotChatOnKas && mainOnKas ? (
      <ErrorNotice
        {...shown}
        noHandoffReason={noProfile
          ? 'on KAS every agent runs as this stored sign-in, which has no Kiro profile, so the chat the hand-off would open cannot run'
          : blocked
            ? "on KAS every agent runs as this stored sign-in, which the organization's own rule blocks, so the chat the hand-off would open cannot run"
            : deletedWithCodesOff
              ? 'on KAS every agent runs as this stored sign-in, whose profile was deleted, so the chat the hand-off would open cannot run'
              : 'on KAS every agent runs as this stored sign-in, which has expired, so the chat the hand-off would open fails on the same credential'}
      />
    ) : (
      // askAgent on: the dialog holds no draft, and the hand-off closes it.
      <ErrorNotice {...shown} askAgent onHandoff={close} />
    )
  } else if (choice) {
    // Only the profile in use is listed: nothing to pick, so no switch cost and no Change profile.
    const onlyCurrent = choice.profiles.length === 1 && choice.profiles[0].arn === choice.current
    // Opened by itself: say why, unless the profile turns out to be there.
    const deleted = auto && !choice.profiles.some(profile => profile.arn === choice.current)
    // With others hidden, "one Kiro profile" would be false: the hidden line says it instead.
    const hidden = choice.hidden_profiles ?? 0
    const onlyOne = hidden > 0
      ? i18nT('components.kasLogin.choose_profile_hidden', { hidden })
      : i18nT('pages.developer.kiroSignInCard.change_profile_only_one')
    const effect = deleted ? 'pages.developer.kiroSignInCard.change_profile_effect_gone' : 'pages.developer.kiroSignInCard.change_profile_effect'
    body = (
      <KasProfileChoice
        profiles={choice.profiles}
        selected={choice.selected}
        current={choice.current}
        busy={pick.isPending}
        notice=""
        askAgent={false}
        cancelLabel={i18nT(onlyCurrent ? 'app.close' : 'components.confirmDialog.cancel')}
        continueLabel={i18nT('pages.developer.kiroSignInCard.change_profile_continue')}
        intro={onlyCurrent ? onlyOne : i18nT(effect)}
        hidden={onlyCurrent ? 0 : hidden}
        canContinue={!onlyCurrent}
        onContinue={arn => pick.mutate({ loginId: choice.login_id, arn })}
        onCancel={close}
      />
    )
  }
  return (
    <>
      {!auto && (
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
      )}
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
