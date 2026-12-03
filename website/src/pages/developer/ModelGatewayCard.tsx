import { useEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Network } from 'lucide-react'

import { api } from '../../api/client'
import { apiErrorCode } from '../../api/apiError'
import { GATEWAY_KEY_QUERY_KEY, type GatewayKeyStatus } from '../../api/client/gatewayKey'
import ErrorNotice from '../../components/ErrorNotice'
import { SecretField } from '../../components/SecretField'
import { Btn, Card, CardTitle } from '../../components/ui'
import { fmtDate, fmtDateTime } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { MODEL_GATEWAY_ANCHOR } from './kiroSignInLink'

const SECRET_PREVIEW = '••••••••'

/** The message for a refused write, by the route's `code` (`handlers/gateway_key.py`). */
function writeFailure(error: unknown, removing: boolean): string {
  switch (apiErrorCode(error)) {
    case 'url_changed':
      return i18nT('pages.developer.modelGateway.error_url_changed')
    case 'insecure_url':
      return i18nT('pages.developer.modelGateway.error_insecure_url')
    case 'no_agent':
      return i18nT('pages.developer.modelGateway.error_no_agent')
    case 'key_file_unreadable':
      return i18nT('pages.developer.modelGateway.error_key_file_unreadable')
    case 'key_file_unwritable':
      return i18nT('pages.developer.modelGateway.error_key_file_unwritable')
    case 'enter_key_on_this_computer':
      return i18nT('pages.developer.modelGateway.error_relayed')
    default:
      return removing
        ? i18nT('pages.developer.modelGateway.remove_failed')
        : i18nT('pages.developer.modelGateway.save_failed')
  }
}

/** Who saved the key and when, for the field's description. */
function keyDescription(key: GatewayKeyStatus['key']): string {
  if (!key?.stored) return i18nT('pages.developer.modelGateway.key_not_saved')
  const time = key.updatedAt ? fmtDateTime(key.updatedAt) : ''
  if (key.updatedBy === 'user') {
    return time
      ? i18nT('pages.developer.modelGateway.key_saved_by_you_at', { time })
      : i18nT('pages.developer.modelGateway.key_saved_by_you')
  }
  return time
    ? i18nT('pages.developer.modelGateway.key_saved_by_admin_at', { time })
    : i18nT('pages.developer.modelGateway.key_saved_by_admin')
}

/**
 * Settings > Kiro account > Model gateway: the gateway KAS reported, and the key
 * the organization's gateway authenticates the user with. Shown only while KAS
 * sends model requests through a gateway. The key goes to KAS, which stores it in
 * its own key file; this card never reads it back, so a saved key shows as saved
 * with Replace and Remove.
 */
export function ModelGatewayCard() {
  const qc = useQueryClient()
  const statusQ = useQuery({ queryKey: GATEWAY_KEY_QUERY_KEY, queryFn: () => api.gatewayKeyStatus() })
  const [draft, setDraft] = useState('')
  const [editing, setEditing] = useState(false)
  const [confirmRemove, setConfirmRemove] = useState(false)
  const removeButtonRef = useRef<HTMLButtonElement>(null)
  const cancelRemoveRef = useRef<HTMLButtonElement>(null)
  useEffect(() => {
    if (confirmRemove) cancelRemoveRef.current?.focus()
  }, [confirmRemove])

  const settle = (status: GatewayKeyStatus) => qc.setQueryData(GATEWAY_KEY_QUERY_KEY, status)
  const refresh = () => qc.invalidateQueries({ queryKey: GATEWAY_KEY_QUERY_KEY })
  const saveMut = useMutation({
    mutationFn: ({ url, key }: { url: string; key: string }) => api.gatewayKeySave(url, key),
    onSuccess: status => {
      settle(status)
      setDraft('')
      setEditing(false)
    },
    // A changed gateway refuses the key; the read shows the one KAS reports now.
    onError: refresh,
  })
  const removeMut = useMutation({
    mutationFn: (url: string) => api.gatewayKeyRemove(url),
    onSuccess: status => {
      settle(status)
      setConfirmRemove(false)
    },
    onError: refresh,
  })

  const status = statusQ.data
  if (!status || !status.url || (status.state !== 'grace' && status.state !== 'enforced')) return null
  const url = status.url
  const isSet = status.key?.stored === true
  const writing = saveMut.isPending || removeMut.isPending
  const canWrite = status.canEnterKey && !writing
  const title = i18nT('pages.developer.modelGateway.title')
  const cancelRemove = () => {
    setConfirmRemove(false)
    requestAnimationFrame(() => removeButtonRef.current?.focus())
  }

  return (
    <Card aria-label={title} data-setting-key={MODEL_GATEWAY_ANCHOR} data-testid="model-gateway-card">
      <CardTitle>
        <Network className="lucide-inline" aria-hidden="true" />
        {title}
      </CardTitle>
      <div className="flex flex-col gap-3">
        <p className="text-[12px] leading-relaxed text-muted">
          {status.state === 'grace' && status.enforcedDate
            ? i18nT('pages.developer.modelGateway.intro_grace', { date: fmtDate(status.enforcedDate) })
            : status.state === 'grace'
              ? i18nT('pages.developer.modelGateway.intro_grace_no_date')
              : i18nT('pages.developer.modelGateway.intro_enforced')}
        </p>
        <div className="text-[13px] min-w-0" style={{ overflowWrap: 'anywhere' }} data-testid="model-gateway-url">
          {i18nT('pages.developer.modelGateway.url_line', { url })}
        </div>
        {!status.canEnterKey ? (
          <div className="flex flex-col gap-1" data-testid="model-gateway-no-entry">
            <span className="text-[13px] font-semibold text-text">{i18nT('pages.developer.modelGateway.key_label')}</span>
            <span className="text-[12px] text-muted">{keyDescription(status.key)}</span>
            <span className="text-[12px] text-muted">
              {status.relayed
                ? i18nT('pages.developer.modelGateway.error_relayed')
                : status.insecureUrl
                  ? i18nT('pages.developer.modelGateway.error_insecure_url')
                  : i18nT('pages.developer.modelGateway.error_no_agent')}
            </span>
          </div>
        ) : (
        <SecretField
          label={i18nT('pages.developer.modelGateway.key_label')}
          description={keyDescription(status.key)}
          isSet={isSet}
          preview={SECRET_PREVIEW}
          replaceLabel={i18nT('pages.developer.strandsSetup.replace')}
          value={draft}
          onChange={setDraft}
          editing={editing && !removeMut.isPending && !confirmRemove}
          onEditingChange={setEditing}
          cleared={false}
          onClearedChange={next => {
            if (next && canWrite) setConfirmRemove(true)
          }}
          permanentRemoval={{
            label: i18nT('pages.developer.strandsSetup.remove'),
            text: i18nT('pages.developer.strandsSetup.remove'),
            buttonRef: removeButtonRef,
            confirmation: confirmRemove ? (
              <>
                <span className="text-[13px] text-warn">
                  {i18nT('pages.developer.modelGateway.remove_confirm')}
                </span>
                {/* `aria-disabled` plus the guard, NOT `disabled`, so the pressed
                    Remove keeps focus while the remove runs. */}
                <Btn
                  danger
                  aria-disabled={writing || undefined}
                  className="aria-disabled:opacity-30 aria-disabled:cursor-default"
                  onClick={() => {
                    if (writing) return
                    saveMut.reset()
                    removeMut.mutate(url)
                  }}
                  data-testid="model-gateway-remove-confirm"
                >
                  {i18nT('pages.developer.strandsSetup.remove_delete')}
                </Btn>
                <Btn ref={cancelRemoveRef} disabled={removeMut.isPending} onClick={cancelRemove}>
                  {i18nT('pages.developer.strandsSetup.cancel')}
                </Btn>
              </>
            ) : undefined,
          }}
        />
        )}
        {status.canEnterKey && !removeMut.isPending && !confirmRemove && (!isSet || editing) && (
          <div>
            <Btn
              disabled={!draft.trim() && !writing}
              aria-disabled={writing || undefined}
              className="aria-disabled:opacity-30 aria-disabled:cursor-default"
              onClick={() => {
                if (writing) return
                removeMut.reset()
                saveMut.mutate({ url, key: draft.trim() })
              }}
              data-testid="model-gateway-save"
            >
              {i18nT('pages.developer.strandsSetup.save')}
            </Btn>
          </div>
        )}
        {/* No hand-off: the field may hold a typed key, and opening the agent
            would leave it in an unsent draft. */}
        {(saveMut.isError || removeMut.isError) && (
          <ErrorNotice
            message={writeFailure(saveMut.isError ? saveMut.error : removeMut.error, removeMut.isError)}
            variant="inline"
            onDismiss={() => {
              saveMut.reset()
              removeMut.reset()
            }}
          />
        )}
      </div>
    </Card>
  )
}
