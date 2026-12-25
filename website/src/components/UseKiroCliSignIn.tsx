import { useMutation, useQueryClient } from '@tanstack/react-query'

import { apiErrorCode } from '../api/apiError'
import { api } from '../api/client'
import { KAS_LOGIN_STATUS_KEY, useSignInCacheReset } from '../hooks/useKasLogin'
import { i18nT } from '../i18n/t'
import ErrorNotice from './ErrorNotice'
import { Btn } from './ui'

/**
 * **Use my Kiro CLI sign-in**, under the chat's "Sign in to Kiro Crew once" strip.
 *
 * Shown only while the gateway says kiro-cli keeps an AWS sign-in it can copy
 * (`kiro_cli_sign_in_offered` on `GET /api/kas-bundle`: the machine owner, Kiro
 * Crew holds no sign-in at all, kiro-cli's can renew). One press copies it into
 * Kiro Crew's own sign-in (`POST /api/kas-login/kiro-cli`), with no browser, so a
 * phone whose browser cannot open the sign-in page can still sign the Crew in.
 * The line names which sign-in is copied: the company sign-in's host
 * (`kiro_cli_sign_in_company`), or an AWS Builder ID when that is empty.
 * The strip goes away once the sign-in status reads authenticated.
 */
export default function UseKiroCliSignIn({ company }: { company: string }) {
  const queryClient = useQueryClient()
  const resetSignInCache = useSignInCacheReset()
  const adopt = useMutation({
    mutationFn: () => api.kasLoginKiroCli(),
    onSuccess: () => {
      resetSignInCache()
      void queryClient.invalidateQueries({ queryKey: KAS_LOGIN_STATUS_KEY })
      void queryClient.invalidateQueries({ queryKey: ['kas-bundle'] })
    },
    // A refusal can mean another sign-in landed first: read the state again.
    onError: (err) => {
      if (apiErrorCode(err) === 'already_signed_in') {
        resetSignInCache()
        void queryClient.invalidateQueries({ queryKey: KAS_LOGIN_STATUS_KEY })
      }
      void queryClient.invalidateQueries({ queryKey: ['kas-bundle'] })
    },
  })
  // Another sign-in landed first: the strip leaves with it, so no failure is shown.
  const failed = adopt.isError && apiErrorCode(adopt.error) !== 'already_signed_in'
  return (
    <div className="flex w-full flex-col gap-1.5" data-testid="kiro-cli-sign-in">
      <div className="flex flex-wrap items-center gap-2">
        <Btn
          busy={adopt.isPending}
          disabled={adopt.isPending}
          onClick={() => adopt.mutate()}
          data-testid="kiro-cli-sign-in-use"
        >
          {i18nT('components.kiroSignInPrompt.use_kiro_cli')}
        </Btn>
      </div>
      <p className="m-0 text-[13px] leading-relaxed text-muted">
        {company
          ? i18nT('components.kiroSignInPrompt.use_kiro_cli_hint_company', { host: company })
          : i18nT('components.kiroSignInPrompt.use_kiro_cli_hint_builder_id')}
      </p>
      {failed ? (
        <ErrorNotice
          variant="inline"
          message={i18nT('components.kiroSignInPrompt.use_kiro_cli_failed')}
          onDismiss={() => adopt.reset()}
          noHandoffReason="the chat this would hand off to cannot start until the Crew is signed in"
          testId="kiro-cli-sign-in-failed"
        />
      ) : null}
    </div>
  )
}
