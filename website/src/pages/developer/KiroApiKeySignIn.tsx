/**
 * Settings > Kiro account's "Use a Kiro API key": the choice under the sign-in
 * buttons, the form that saves the key, and the key's own controls once the
 * built-in engine signs in with it.
 *
 * The gateway owns every step (`handlers/kas_api_key.py`): it writes the key to
 * the data home's `.env`, turns on `agent.kas_api_key_sign_in` (and
 * `agent.kas_api_key_first` when "Use this key instead of my sign-in" is
 * ticked), and restarts the agents when the effective sign-in changes. The key is
 * sent once and never read back; `api_key_source` selects the controls for its
 * source.
 */
import { useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { CircleSlash, ExternalLink, KeyRound, Loader2, RefreshCw, Trash2 } from 'lucide-react'
import { api, type KasBundleStatus } from '../../api/client'
import { clearCachedModels } from '../../providers/adapters/acp'
import ErrorNotice from '../../components/ErrorNotice'
import { useConfirm } from '../../components/ConfirmDialog'
import { Btn } from '../../components/ui'
import { i18nT } from '../../i18n/t'

const STATUS_QUERY_KEY = ['kas-login'] as const
const SOURCES_QUERY_KEY = ['kas-login-sources'] as const
const ENGINE_QUERY_KEY = ['kas-bundle'] as const

/** Where a Kiro user creates an API key. */
export const KIRO_API_KEYS_URL = 'https://app.kiro.dev/settings/api-keys'

/** Re-read everything a change of sign-in changes: the sign-in, the engine's
 *  status, the model list and the credits. */
function useRefreshAfterKeyChange() {
  const queryClient = useQueryClient()
  return () => {
    clearCachedModels()
    void queryClient.invalidateQueries({ queryKey: ENGINE_QUERY_KEY })
    void queryClient.invalidateQueries({ queryKey: STATUS_QUERY_KEY })
    void queryClient.invalidateQueries({ queryKey: SOURCES_QUERY_KEY })
    void queryClient.resetQueries({ queryKey: ['available-models'] })
    void queryClient.resetQueries({ queryKey: ['kiro-usage'] })
  }
}

/** Save a key (or, with none, use the one set and change only `first`). */
export function useSaveApiKey(onSaved?: () => void) {
  const refresh = useRefreshAfterKeyChange()
  return useMutation({
    mutationFn: (body: { key?: string; first?: boolean }) => api.kasApiKeySave(body),
    onSuccess: () => {
      refresh()
      onSaved?.()
    },
  })
}

/** The last choice under the sign-in buttons. Same shape as those buttons. */
export function ApiKeyChoiceButton({ onClick, disabled }: { onClick: () => void; disabled?: boolean }) {
  return (
    <Btn
      type="button"
      disabled={disabled}
      onClick={onClick}
      data-testid="kiro-api-key-choice"
      className="min-h-9 w-full justify-center gap-2 rounded-lg text-[13px] font-medium"
    >
      <KeyRound className="lucide-inline" aria-hidden="true" />
      {i18nT('pages.developer.kiroApiKey.use_api_key')}
    </Btn>
  )
}

/**
 * The form: the key, "Use this key instead of my sign-in", and Save. A saved
 * key may be left empty to keep it; a launch key has no field and saves only
 * settings. *canTakePriority*: a sign-in is stored and the key may come before
 * it; otherwise the checkbox is hidden and the save omits `first`.
 */
export function ApiKeyForm({ keySource, canTakePriority, onDone }: { keySource: KasBundleStatus['api_key_source']; canTakePriority: boolean; onDone: () => void }) {
  const [key, setKey] = useState('')
  const [first, setFirst] = useState(true)
  const save = useSaveApiKey(onDone)
  const launchKey = keySource === 'launch'
  const keySet = Boolean(keySource)
  const typed = launchKey ? '' : key.trim()
  const ready = typed.length > 0 || keySet
  return (
    <form
      className="mx-auto flex w-full max-w-[320px] flex-col text-left"
      data-testid="kiro-api-key-form"
      onSubmit={event => {
        event.preventDefault()
        if (!ready || save.isPending) return
        save.mutate({ ...(typed ? { key: typed } : {}), ...(canTakePriority ? { first } : {}) })
      }}
    >
      {!launchKey ? (
        <>
          <a
            href={KIRO_API_KEYS_URL}
            target="_blank"
            rel="noopener noreferrer"
            className="mb-4 inline-flex w-fit items-center gap-1 self-center text-[12px] text-accent hover:underline"
            data-testid="kiro-api-key-get"
          >
            {i18nT('pages.developer.kiroApiKey.get_api_key')}
            <ExternalLink size={12} aria-hidden="true" />
          </a>
          <label htmlFor="kiro-api-key-input" className="text-[12px] font-medium text-text">
            {i18nT('pages.developer.kiroApiKey.key_label')}
          </label>
          <input
            id="kiro-api-key-input"
            type="password"
            aria-label={i18nT('pages.developer.kiroApiKey.key_label')}
            autoComplete="off"
            autoCapitalize="none"
            autoCorrect="off"
            spellCheck={false}
            value={key}
            onChange={event => setKey(event.target.value)}
            placeholder={keySet ? i18nT('pages.developer.kiroApiKey.key_placeholder_set') : undefined}
            className="focus-ring mt-1 w-full rounded-lg border border-border bg-bg px-3 py-2 font-mono text-[13px] text-text-strong placeholder:font-sans placeholder:text-muted"
            data-testid="kiro-api-key-input"
          />
          <p className="mt-1.5 text-[12px] leading-relaxed text-muted">
            {i18nT('pages.developer.kiroApiKey.saved_hint')}
          </p>
        </>
      ) : null}
      {canTakePriority ? (
        <div className="mt-4 flex items-center gap-1.5">
          <label className="flex cursor-pointer items-center gap-2 text-[13px] text-text">
            <input
              type="checkbox"
              aria-label={i18nT('pages.developer.kiroApiKey.first_label')}
              checked={first}
              onChange={event => setFirst(event.target.checked)}
              className="accent-[var(--accent)]"
              data-testid="kiro-api-key-first"
            />
            {i18nT('pages.developer.kiroApiKey.first_label')}
          </label>
        </div>
      ) : null}
      <Btn type="submit" primary disabled={!ready || save.isPending} className="mt-5 w-full justify-center" data-testid="kiro-api-key-save">
        {save.isPending ? <Loader2 className="lucide-inline animate-spin" aria-hidden="true" /> : null}
        {i18nT(launchKey ? 'pages.developer.kiroApiKey.use_this_key' : 'pages.developer.kiroApiKey.save')}
      </Btn>
      <p className="mt-2 text-center text-[12px] text-muted">
        {i18nT('pages.developer.kiroApiKey.running_note')}
      </p>
      {/* No hand-off: this form holds an unsaved API key. */}
      <ErrorNotice
        className="mt-3 w-full"
        title={i18nT('pages.developer.kiroApiKey.could_not_save')}
        message={save.error?.message || null}
        testId="kiro-api-key-save-error"
      />
    </form>
  )
}

/**
 * A saved key offers Replace key and Remove key, even while unused; unused, it
 * also offers Use this key, which turns it on and puts it first. A key set in
 * the gateway's own environment has Stop using key only while the built-in engine uses it:
 * the card can neither take it out nor replace it (the save route answers `key_from_environment`). With a sign-in
 * stored here and the key first, a line says the sign-in is kept, and a button
 * puts it first again. Signed out, a saved key that is not in use gets a line
 * above its buttons, since the header says only "Sign in to Kiro"; the line
 * never shows any part of the key.
 */
export function ApiKeyInUse({
  engine,
  canUseSignIn,
  signedOut,
  onReplace,
}: {
  engine: KasBundleStatus
  canUseSignIn: boolean
  signedOut: boolean
  onReplace: () => void
}) {
  const refresh = useRefreshAfterKeyChange()
  const { confirm, confirmDialog } = useConfirm()
  const remove = useMutation({ mutationFn: () => api.kasApiKeyRemove(), onSuccess: refresh })
  const keyOrder = useSaveApiKey()
  const saved = engine.api_key_source === 'env_file'
  const unused = saved && engine.api_key_in_use !== true
  const busy = remove.isPending || keyOrder.isPending
  const onRemove = async () => {
    const yes = await confirm({
      title: i18nT(saved ? 'pages.developer.kiroApiKey.remove_confirm_title' : 'pages.developer.kiroApiKey.stop_confirm_title'),
      body: i18nT(saved ? 'pages.developer.kiroApiKey.remove_confirm_body' : 'pages.developer.kiroApiKey.stop_confirm_body'),
      confirmLabel: i18nT(saved ? 'pages.developer.kiroApiKey.remove' : 'pages.developer.kiroApiKey.stop_using'),
    })
    if (yes) remove.mutate()
  }
  return (
    <div className="flex flex-col items-center" data-testid="kiro-api-key-in-use">
      {unused && signedOut ? (
        <p className="mt-4 max-w-sm text-center text-[13px] leading-relaxed text-muted" role="status" data-testid="kiro-api-key-saved-unused">
          {i18nT('pages.developer.kiroApiKey.saved_not_used')}
        </p>
      ) : null}
      {unused && engine.api_key_can_take_priority !== false ? (
        <Btn type="button" primary className="mt-4" onClick={() => keyOrder.mutate({ first: true })} disabled={busy} data-testid="kiro-api-key-use">
          {keyOrder.isPending ? <Loader2 className="lucide-inline animate-spin" aria-hidden="true" /> : <KeyRound className="lucide-inline" aria-hidden="true" />}
          {i18nT('pages.developer.kiroApiKey.use_this_key')}
        </Btn>
      ) : null}
      <div className="mt-4 flex flex-wrap items-center justify-center gap-2">
        {saved ? (
          <Btn type="button" onClick={onReplace} disabled={busy} data-testid="kiro-api-key-replace">
            <RefreshCw className="lucide-inline" aria-hidden="true" />
            {i18nT('pages.developer.kiroApiKey.replace')}
          </Btn>
        ) : null}
        {saved || engine.api_key_in_use === true ? (
          <Btn type="button" danger onClick={() => void onRemove()} disabled={busy} data-testid="kiro-api-key-remove">
            {remove.isPending ? <Loader2 className="lucide-inline animate-spin" aria-hidden="true" /> : saved ? <Trash2 className="lucide-inline" aria-hidden="true" /> : <CircleSlash className="lucide-inline" aria-hidden="true" />}
            {i18nT(saved ? 'pages.developer.kiroApiKey.remove' : 'pages.developer.kiroApiKey.stop_using')}
          </Btn>
        ) : null}
      </div>
      {canUseSignIn && engine.api_key_in_use === true && engine.api_key_first === true ? (
        <div className="mt-5 w-full max-w-sm rounded-lg border border-border px-3 py-2.5 text-center text-[13px] text-muted" data-testid="kiro-api-key-sign-in-kept">
          <p>{i18nT('pages.developer.kiroApiKey.sign_in_kept')}</p>
          <Btn type="button" className="mt-2" onClick={() => keyOrder.mutate({ first: false })} disabled={busy} data-testid="kiro-api-key-use-sign-in">
            {i18nT('pages.developer.kiroApiKey.use_sign_in_instead')}
          </Btn>
        </div>
      ) : null}
      <ErrorNotice
        className="mt-3 w-full"
        askAgent
        title={i18nT('pages.developer.kiroApiKey.could_not_change')}
        message={(remove.error ?? keyOrder.error)?.message || null}
        testId="kiro-api-key-change-error"
      />
      {confirmDialog}
    </div>
  )
}
