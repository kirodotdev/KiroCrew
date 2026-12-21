import { useEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Loader2, Package } from 'lucide-react'

import { api } from '../../api/client'
import { isNotFoundError, isPermissionRefusal } from '../../api/apiError'
import type { StrandsPythonEnvStatus } from '../../api/client/config'
import ErrorNotice from '../../components/ErrorNotice'
import { SettingsInput } from '../../components/settings'
import { Btn } from '../../components/ui'
import { i18nT } from '../../i18n/t'
import { failureNotice } from './VaultEnvField'

export const STRANDS_PYTHON_ENV_QUERY_KEY = ['strandsPythonEnv'] as const
/** How often the card re-reads the job while it runs. */
const POLL_MS = 2000

/** `strands-harness 0.7.0, strands-agents 1.69.0`: each package at *pick*'s release. */
function releases(env: StrandsPythonEnvStatus, pick: 'pinned' | 'installed'): string {
  return env.packages
    .map(p => `${p.name} ${pick === 'pinned' ? p.pinned : p.installed.join('/')}`)
    .join(', ')
}

/** `strands-agents 1.67.0 → 1.69.0`: each package installed at another release than its pin. */
function moves(env: StrandsPythonEnvStatus): string {
  return env.packages
    .filter(p => p.installed.length && !p.installed.includes(p.pinned))
    .map(p => `${p.name} ${p.installed.join('/')} → ${p.pinned}`)
    .join(', ')
}

/** The one step to take after a failed job, by the cause the gateway named. */
function failureStep(code: string): string {
  switch (code) {
    case 'no_release': return i18nT('pages.developer.strandsPythonEnv.error_no_release')
    case 'unreachable': return i18nT('pages.developer.strandsPythonEnv.error_unreachable')
    case 'timeout': return i18nT('pages.developer.strandsPythonEnv.error_timeout')
    default: return i18nT('pages.developer.strandsPythonEnv.error_other')
  }
}

/**
 * Settings > Agent Harness > Strands: the Python environment the Strands CLI runs
 * Kiro Crew's gate in (`<crew home>/pi-gate/strands/.venv`).
 *
 * One button runs the gateway's job (`POST /api/strands-python-env/install`): it
 * creates the environment when there is none, or recreates one whose Python is too
 * old, and pip-installs the packages Kiro Crew pins, from PyPI or from one https
 * package index the user names (a mirror). The same button upgrades the environment
 * once Kiro Crew pins newer releases than it holds. The Strands CLI itself is not
 * installed here: the harness row above prints its `npm i -g` command.
 *
 * Owner-only on the gateway; a reader the gateway refuses sees nothing here.
 */
export function StrandsPythonEnvCard() {
  const qc = useQueryClient()
  const envQ = useQuery({
    queryKey: STRANDS_PYTHON_ENV_QUERY_KEY,
    queryFn: () => api.strandsPythonEnv(),
    retry: false,
    // Always fresh on mount and focus: the environment can be set up in a terminal,
    // outside this card, and a cached "not ready" would offer a setup already done.
    staleTime: 0,
    refetchInterval: q => (q.state.data?.installing ? POLL_MS : false),
  })
  const [indexUrl, setIndexUrl] = useState('')
  const installMut = useMutation({
    mutationFn: () => api.strandsPythonEnvInstall(indexUrl.trim()),
    onSuccess: data => qc.setQueryData(STRANDS_PYTHON_ENV_QUERY_KEY, data),
  })
  const env = envQ.data
  const installing = !!env?.installing || installMut.isPending
  // The harness row reads the install probe, which the job's end refreshes on the
  // gateway; re-read it here once the job stops.
  const wasInstalling = useRef(false)
  useEffect(() => {
    if (wasInstalling.current && env && !env.installing) {
      void qc.invalidateQueries({ queryKey: ['acpBackends'] })
    }
    wasInstalling.current = !!env?.installing
  }, [env, qc])

  const title = i18nT('pages.developer.strandsPythonEnv.title')
  // A refusal that means "not for this reader" (a teammate on a Shared Crew) or "not
  // on this gateway" (an older one) leaves nothing to set up here. Any other failed
  // read is an error, shown whether or not an earlier read's answer is still held:
  // a failed poll must not leave "Setting up" on screen with no way to read again.
  const quiet = envQ.isError && (isPermissionRefusal(envQ.error) || isNotFoundError(envQ.error))
  if (quiet || (!env && !envQ.isError)) return null
  const readFailed = envQ.isError && (
    // No hand-off: the package index field and the Strands card below may hold unsaved drafts.
    <ErrorNotice
      message={i18nT('pages.developer.strandsPythonEnv.read_failed')}
      // Boxed: the inline variant renders no actions, and the retry is the remedy.
      variant="block"
      actions={<Btn onClick={() => void envQ.refetch()}>{i18nT('pages.developer.strandsPythonEnv.retry')}</Btn>}
    />
  )
  if (!env) {
    return (
      <section aria-label={title} className="border-t border-border pt-3" data-testid="strands-python-env-card">
        {readFailed}
      </section>
    )
  }
  const trimmed = indexUrl.trim()
  // The gateway refuses a user name or password in the address; the card names
  // that only when the address carries one.
  const urlHasCredential = /^[a-z]+:\/\/[^\s/]*@/i.test(trimmed)
  const urlBad = trimmed !== '' && (urlHasCredential || !/^https:\/\/[^\s/@]+/i.test(trimmed))
  const ready = !env.issue && !env.behind
  const offer = !ready || !!env.error

  return (
    <section aria-label={title} className="border-t border-border pt-3" data-testid="strands-python-env-card">
      <h3 className="mb-1 flex items-center gap-1.5 text-[13px] font-semibold text-text-strong">
        <Package className="lucide-inline" aria-hidden="true" />
        {title}
      </h3>
      <p className="m-0 text-[12px] leading-relaxed text-muted" role="status" data-testid="strands-python-env-state">
        {installing && <Loader2 className="lucide-inline mr-1 animate-spin" aria-hidden="true" />}
        {installing
          ? i18nT('pages.developer.strandsPythonEnv.installing')
          : env.behind
            ? i18nT('pages.developer.strandsPythonEnv.behind', { packages: moves(env) })
            : env.issue
              ? i18nT('pages.developer.strandsPythonEnv.not_ready', { packages: releases(env, 'pinned') })
              : i18nT('pages.developer.strandsPythonEnv.ready', { packages: releases(env, 'installed') })}
      </p>
      {readFailed}
      {offer && !installing && (
        <>
          <SettingsInput
            label={i18nT('pages.developer.strandsPythonEnv.index_label')}
            hint={i18nT('pages.developer.strandsPythonEnv.index_desc')}
            value={indexUrl}
            onChange={setIndexUrl}
            invalidMessageId={urlBad ? 'strands-python-env-index-problem' : undefined}
            after={urlBad ? (
              <p id="strands-python-env-index-problem" className="m-0 text-[12px] text-warn">
                {urlHasCredential
                  ? i18nT('pages.developer.strandsPythonEnv.index_invalid_credential')
                  : i18nT('pages.developer.strandsPythonEnv.index_invalid')}
              </p>
            ) : undefined}
          />
          <div className="flex flex-wrap items-center gap-2">
            <Btn
              disabled={urlBad}
              onClick={() => installMut.mutate()}
              aria-describedby="strands-python-env-duration"
              data-testid="strands-python-env-install"
            >
              {env.behind
                ? i18nT('pages.developer.strandsPythonEnv.upgrade')
                : i18nT('pages.developer.strandsPythonEnv.install')}
            </Btn>
            <span id="strands-python-env-duration" className="text-[12px] text-muted">
              {i18nT('pages.developer.strandsPythonEnv.duration_hint')}
            </span>
          </div>
        </>
      )}
      {env.error && !installing && (
        <div data-testid="strands-python-env-failure">
          {/* No hand-off: the package index field may hold an unsaved draft. */}
          <ErrorNotice message={failureStep(env.error_code)} variant="inline" />
          <details className="mt-1 text-[12px] text-muted">
            <summary className="cursor-pointer">{i18nT('pages.developer.strandsPythonEnv.details')}</summary>
            <pre className="m-0 mt-1 whitespace-pre-wrap break-words font-mono text-[11px]">{env.error}</pre>
          </details>
        </div>
      )}
      {/* No hand-off: the package index field may hold an unsaved draft. */}
      {installMut.isError && (
        <ErrorNotice
          {...failureNotice(installMut.error, i18nT('pages.developer.strandsPythonEnv.start_failed'))}
          variant="inline"
          onDismiss={() => installMut.reset()}
        />
      )}
    </section>
  )
}
