/** Adds a secret, or changes a saved one: its kind's fields and its name. */
import { useId, useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { useMutation } from '@tanstack/react-query'
import ErrorNotice from '../ErrorNotice'
import Modal from '../Modal'
import SegmentedControl from '../SegmentedControl'
import { SettingsField } from '../settings'
import { Btn, Input, Textarea } from '../ui'
import {
  SECRET_FIELDS, SECRET_KINDS, complete, defaultName, fieldsToSend,
  type FieldSpec, type SecretKind, type ServerSecret, type ServerSecretsApi,
} from './model'

export const FIELD_KEYS: Record<string, string> = {
  token: 'components.serverSecrets.field_token',
  host: 'components.serverSecrets.field_host',
  git_name: 'components.serverSecrets.field_git_name',
  git_email: 'components.serverSecrets.field_git_email',
  profile: 'components.serverSecrets.field_profile',
  access_key_id: 'components.serverSecrets.field_access_key_id',
  secret_access_key: 'components.serverSecrets.field_secret_access_key',
  session_token: 'components.serverSecrets.field_session_token',
  region: 'components.serverSecrets.field_region',
  variable: 'components.serverSecrets.field_variable',
  value: 'components.serverSecrets.field_value',
  path: 'components.serverSecrets.field_path',
  content: 'components.serverSecrets.field_content',
}
export const KIND_KEYS: Record<SecretKind, string> = {
  github: 'components.serverSecrets.kind_github',
  aws: 'components.serverSecrets.kind_aws',
  env: 'components.serverSecrets.kind_env',
  file: 'components.serverSecrets.kind_file',
}

export function SecretDialog({ api, saved, refusal, onSaved, onClose }: {
  api: ServerSecretsApi
  /** The secret being changed; none adds one. */
  saved?: ServerSecret
  refusal: (err: unknown) => string
  onSaved: () => void
  onClose: () => void
}) {
  const { t } = useTranslation()
  const formId = useId()
  const [kind, setKind] = useState<SecretKind>(saved?.kind ?? 'github')
  const [name, setName] = useState(saved?.name ?? '')
  const [values, setValues] = useState<Record<string, string>>(saved ? { ...saved.fields } : {})
  const fallback = saved?.name ?? defaultName(kind, values)
  const fields = fieldsToSend(kind, values, saved)
  const save = useMutation({
    mutationFn: () => {
      const chosen = name.trim() || fallback
      if (!saved) return api.create({ name: chosen, kind, fields })
      return api.update(saved.id, {
        ...(chosen !== saved.name ? { name: chosen } : {}),
        ...(Object.keys(fields).length > 0 ? { fields } : {}),
      })
    },
    onSuccess: () => { onSaved(); onClose() },
  })
  const ready = complete(kind, values, saved) && !save.isPending
  const submit = (e: FormEvent) => { e.preventDefault(); if (ready) save.mutate() }
  const change = (field: string, value: string) => setValues(v => ({ ...v, [field]: value }))
  const placeholder = (f: FieldSpec) => {
    if (!f.secret || !saved || !(f.name in saved.hints)) return f.placeholder
    const hint = saved.hints[f.name]
    return hint ? t('components.serverSecrets.saved_hint', { hint }) : t('components.serverSecrets.saved')
  }
  const control = (f: FieldSpec, first: boolean) => {
    const id = `server-secret-${f.name}`
    const shared = {
      id,
      value: values[f.name] ?? '',
      placeholder: placeholder(f),
      maxLength: f.maxLength ?? 4096,
      autoComplete: 'off',
      spellCheck: false,
      autoFocus: first && !saved,
      'aria-required': f.required,
    }
    if (f.multiline) return <Textarea {...shared} rows={6} className="font-mono" onChange={e => change(f.name, e.target.value)} />
    return <Input {...shared} type={f.secret ? 'password' : 'text'} autoComplete={f.secret ? 'new-password' : 'off'} onChange={e => change(f.name, e.target.value)} />
  }

  return (
    <Modal
      deferInitialFocus
      open
      onClose={onClose}
      title={saved ? t('components.serverSecrets.edit_title', { name: saved.name }) : t('components.serverSecrets.add')}
      maxWidth={520}
      guardAccidentalDismiss={Object.keys(fields).length > 0}
      footer={(
        <>
          <Btn onClick={onClose}>{t('components.serverSecrets.cancel')}</Btn>
          <Btn primary type="submit" form={formId} busy={save.isPending} disabled={!ready} data-testid="server-secret-save">{t('components.serverSecrets.save')}</Btn>
        </>
      )}
    >
      <form id={formId} className="flex flex-col gap-1" onSubmit={submit} data-testid="server-secret-form">
        {/* No hand-off: the form holds a secret being typed. */}
        <ErrorNotice message={save.isError ? refusal(save.error) : null} noHandoffReason="unsaved secret" />
        {!saved && (
          <SegmentedControl
            segments={SECRET_KINDS.map(k => ({ key: k, label: t(KIND_KEYS[k]) }))}
            value={kind}
            onChange={k => { setKind(k); setValues({}); save.reset() }}
            ariaLabel={t('components.serverSecrets.kind')}
            layoutId="server-secret-kind"
            collapse={false}
            wrap="hug"
          />
        )}
        {SECRET_FIELDS[kind].map((f, i) => {
          const label = t(FIELD_KEYS[f.name])
          return (
            <SettingsField /* no-config-key: a secret on a Kiro Crew Server, not a gateway config path */
              key={`${kind}-${f.name}`}
              label={f.required ? label : t('components.serverSecrets.optional', { label })}
              controlId={`server-secret-${f.name}`}
            >
              {control(f, i === 0)}
            </SettingsField>
          )
        })}
        <SettingsField /* no-config-key: a secret on a Kiro Crew Server, not a gateway config path */ label={t('components.serverSecrets.name')} controlId="server-secret-name">
          <Input id="server-secret-name" value={name} placeholder={fallback} maxLength={64} autoComplete="off" onChange={e => setName(e.target.value)} />
        </SettingsField>
      </form>
    </Modal>
  )
}
