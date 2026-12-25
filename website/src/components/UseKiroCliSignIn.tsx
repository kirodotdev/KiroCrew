import { useMutation, useQueryClient } from '@tanstack/react-query'

import { apiErrorCode } from '../api/apiError'
import { api } from '../api/client'
import { KAS_LOGIN_STATUS_KEY, useSignInCacheReset } from '../hooks/useKasLogin'
import { i18nT } from '../i18n/t'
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
 * (`kiro_cli_sign_in_company`), or an AWS Builder ID when that is empty. The
 * press sends back `kiro_cli_sign_in_offer`, so only that very sign-in is copied.
 * The strip goes away once the sign-in status reads authenticated.
 */
export default function UseKiroCliSignIn({
  company,
  offer,
  onFailed,
}: {
  company: string
  offer: string
  /** The strip keeps the refusal line, so it stays when the offer it came from goes. */
  onFailed: (failed: boolean) => void
}) {
  const queryClient = useQueryClient()
  const resetSignInCache = useSignInCacheReset()
  const adopt = useMutation({
    mutationFn: () => api.kasLoginKiroCli(offer),
    onMutate: () => onFailed(false),
    onSuccess: () => {
      resetSignInCache()
      void queryClient.invalidateQueries({ queryKey: KAS_LOGIN_STATUS_KEY })
      void queryClient.invalidateQueries({ queryKey: ['kas-bundle'] })
    },
    // A refusal can mean another sign-in landed first: read the state again.
    // Another sign-in landed first: the strip leaves with it, so no failure is shown.
    onError: (err) => {
      if (apiErrorCode(err) === 'already_signed_in') {
        resetSignInCache()
        void queryClient.invalidateQueries({ queryKey: KAS_LOGIN_STATUS_KEY })
      } else {
        onFailed(true)
      }
      void queryClient.invalidateQueries({ queryKey: ['kas-bundle'] })
    },
  })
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
    </div>
  )
}
