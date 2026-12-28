import { useId, useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'

import { api, type WebhookTokenCreated, type WebhookTokenEntry } from '../../api/client'
import ErrorNotice from '../../components/ErrorNotice'
import Modal from '../../components/Modal'
import SegmentedControl from '../../components/SegmentedControl'
import { Btn, Input, Textarea } from '../../components/ui'
import { i18nT } from '../../i18n/t'
import { connectionErrorText } from './connectionText'
import { CodeBlock, CopyButton, CopyField } from './copyBlocks'
import { Field, StillNeeded, TargetPicker, useTargetPick } from './TargetPicker'
import { SENDER_EXAMPLES, senderExample, USERSCRIPT_TOKEN_COMMAND, type SenderExample } from './requestExamples'

/** How long a rotated-out token may go on working (`webhooks.ROTATE_OVERLAP_MAX_SECONDS`). */
const KEEP_OLD_TOKEN_SECONDS = 3600
/** `webhooks.LABEL_MAX_LEN`. */
const NAME_MAX = 64
/** `webhook_connections.INSTRUCTION_MAX_LEN`. */
const INSTRUCTION_MAX = 2000

/** The one time a token is shown, with ready programs. */
function TokenStep({ created }: { created: WebhookTokenCreated }) {
  const [example, setExample] = useState<SenderExample>('curl')
  const url = created.url ?? ''
  const code = senderExample(example, url, created.token)
  return (
    <div className="flex flex-col gap-4" data-testid="webhook-new-token">
      <p className="m-0 text-[13px] text-text">{i18nT('pages.settings.webhooksPanel.copy_token_now')}</p>
      <Field label={i18nT('pages.webhooksPage.token')}>
        <CopyField value={created.token} label={i18nT('pages.webhooksPage.copy_token')} />
      </Field>
      {created.signing_secret && (
        <Field label={i18nT('pages.settings.webhooksPanel.signing_secret')}>
          <CopyField value={created.signing_secret} label={i18nT('pages.webhooksPage.copy_signing_secret')} />
        </Field>
      )}
      <Field label={i18nT('pages.settings.webhooksPanel.address')}>
        <CopyField value={url} label={i18nT('pages.settings.webhooksPanel.copy_address')} />
      </Field>
      {/* A signed token's caller must sign each body, which these examples do not do. */}
      {!created.signing_secret && (
        <div className="flex flex-col gap-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <SegmentedControl
              segments={[...SENDER_EXAMPLES]}
              value={example}
              onChange={setExample}
              ariaLabel={i18nT('pages.settings.webhooksPanel.example')}
              layoutId="webhook-example"
              wrap="hug"
              collapse={false}
            />
            <CopyButton key={example} code value={code} label={i18nT('pages.settings.webhooksPanel.copy_example')} />
          </div>
          <CodeBlock code={code} label={i18nT('pages.settings.webhooksPanel.example')} />
          {example === 'tampermonkey' && (
            <p className="m-0 text-[12px] text-muted">
              {i18nT('pages.settings.webhooksPanel.userscript_token', { command: USERSCRIPT_TOKEN_COMMAND })}
            </p>
          )}
        </div>
      )}
    </div>
  )
}

/** Name, place and optional instruction, then the token. Starts as *from*, the expired
 *  connection it replaces, when there is one. */
export function NewConnectionDialog({ from = {}, onClose }: { from?: Partial<WebhookTokenEntry>; onClose: () => void }) {
  const id = useId()
  const queryClient = useQueryClient()
  const [name, setName] = useState(from.label ?? '')
  const place = useTargetPick(from.target)
  const [instruction, setInstruction] = useState(from.instruction ?? '')

  const create = useMutation({
    mutationFn: () => api.createWebhookConnection({
      label: name.trim(),
      target: place.target,
      instruction: instruction.trim(),
      // A replacement asks its callers for a signature when the expired one did.
      ...(from.require_signature && { require_signature: true }),
    }),
    onSuccess: () => { void queryClient.invalidateQueries({ queryKey: ['webhooks'] }) },
  })
  const created = create.data
  const named = name.trim() !== ''

  return (
    <Modal
      open
      onClose={onClose}
      title={created
        ? i18nT('pages.settings.webhooksPanel.connection_ready')
        : i18nT('pages.settings.webhooksPanel.new_connection')}
      maxWidth={560}
      guardAccidentalDismiss={!!created || name.trim() !== '' || instruction.trim() !== ''}
      dismissDisabled={create.isPending}
      footer={created
        ? (
          <div className="flex justify-end">
            <Btn primary onClick={onClose}>{i18nT('pages.settings.webhooksPanel.done')}</Btn>
          </div>
        )
        : (
          <div className="flex justify-end gap-2">
            <StillNeeded field={named ? undefined : i18nT('pages.settings.webhooksPanel.name')} pick={place} />
            <Btn onClick={onClose} disabled={create.isPending}>{i18nT('pages.settings.webhooksPanel.cancel')}</Btn>
            <Btn primary disabled={!named || !place.ready} busy={create.isPending} onClick={() => create.mutate()}>
              {i18nT('pages.settings.webhooksPanel.create')}
            </Btn>
          </div>
        )}
    >
      {created ? <TokenStep created={created} /> : (
        <div className="flex flex-col gap-4">
          <Field label={i18nT('pages.settings.webhooksPanel.name')} htmlFor={`${id}-name`}>
            <Input
              id={`${id}-name`}
              className="w-full"
              maxLength={NAME_MAX}
              value={name}
              placeholder={i18nT('pages.settings.webhooksPanel.name_example')}
              onChange={e => setName(e.target.value)}
            />
          </Field>
          {/* No hand-off: the name and instruction typed here would be lost. */}
          <TargetPicker pick={place} label={i18nT('pages.settings.webhooksPanel.send_to')} />
          <Field label={i18nT('pages.settings.webhooksPanel.instruction')} htmlFor={`${id}-instruction`}>
            <Textarea
              id={`${id}-instruction`}
              className="w-full"
              rows={3}
              maxLength={INSTRUCTION_MAX}
              value={instruction}
              placeholder={i18nT('pages.settings.webhooksPanel.instruction_example')}
              onChange={e => setInstruction(e.target.value)}
            />
          </Field>
          {/* No hand-off: the name and instruction typed here would be lost. */}
          <ErrorNotice
            title={i18nT('pages.settings.webhooksPanel.could_not_create')}
            message={connectionErrorText(create.error)}
            testId="webhook-create-error"
          />
        </div>
      )}
    </Modal>
  )
}

/** A new token for the same connection, then the token. */
export function RotateTokenDialog({ connection, onClose }: { connection: WebhookTokenEntry; onClose: () => void }) {
  const queryClient = useQueryClient()
  const [keepOld, setKeepOld] = useState<'stop' | 'keep'>('stop')
  const rotate = useMutation({
    mutationFn: () => api.rotateWebhookToken(connection.id, keepOld === 'keep' ? KEEP_OLD_TOKEN_SECONDS : 0),
    onSuccess: () => { void queryClient.invalidateQueries({ queryKey: ['webhooks'] }) },
  })
  const created = rotate.data
  return (
    <Modal
      open
      onClose={onClose}
      title={created
        ? i18nT('pages.settings.webhooksPanel.new_token_for', { name: connection.label })
        : i18nT('pages.settings.webhooksPanel.rotate_token_of', { name: connection.label })}
      maxWidth={560}
      guardAccidentalDismiss={!!created}
      dismissDisabled={rotate.isPending}
      footer={created
        ? (
          <div className="flex justify-end">
            <Btn primary onClick={onClose}>{i18nT('pages.settings.webhooksPanel.done')}</Btn>
          </div>
        )
        : (
          <div className="flex justify-end gap-2">
            <Btn onClick={onClose} disabled={rotate.isPending}>{i18nT('pages.settings.webhooksPanel.cancel')}</Btn>
            <Btn primary busy={rotate.isPending} onClick={() => rotate.mutate()}>
              {i18nT('pages.settings.webhooksPanel.rotate_token')}
            </Btn>
          </div>
        )}
    >
      {created ? <TokenStep created={created} /> : (
        <div className="flex flex-col gap-4">
          <SegmentedControl<'stop' | 'keep'>
            segments={[
              { key: 'stop', label: i18nT('pages.settings.webhooksPanel.stop_old_token') },
              { key: 'keep', label: i18nT('pages.settings.webhooksPanel.keep_old_token') },
            ]}
            value={keepOld}
            onChange={setKeepOld}
            ariaLabel={i18nT('pages.settings.webhooksPanel.old_token')}
            layoutId="webhook-old-token"
            wrap
            collapse={false}
          />
          {keepOld === 'stop' && (
            <div className="text-[13px] text-muted">{i18nT('pages.settings.webhooksPanel.waiting_dropped')}</div>
          )}
          <ErrorNotice
            askAgent
            title={i18nT('pages.webhooksPage.that_action_did_not_go_through')}
            message={connectionErrorText(rotate.error)}
          />
        </div>
      )}
    </Modal>
  )
}
