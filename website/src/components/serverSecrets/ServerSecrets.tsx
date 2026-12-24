/**
 * The person's secrets on a Kiro Crew Server: a row per secret with
 * where a chat finds it and whether chats get it, and the dialog that adds or
 * changes one. The server's own portal (`kiroCrewServer/pages/SecretsPage`) and the
 * app's server card (Settings → Session Environments) both show it, each with
 * its own calls (`ServerSecretsApi`).
 */
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Cloud, FileKey, GitBranch, Pencil, Plus, Trash2, Variable, type LucideIcon } from 'lucide-react'
import { useConfirm } from '../ConfirmDialog'
import ErrorNotice from '../ErrorNotice'
import { Btn, ContentSkeleton, IconButton, PanelSectionHeader, Toggle } from '../ui'
import { KIND_KEYS, SecretDialog } from './SecretDialog'
import type { SecretKind, ServerSecret, ServerSecretsApi } from './model'

const ICONS: Record<SecretKind, LucideIcon> = { github: GitBranch, aws: Cloud, env: Variable, file: FileKey }

/** What the server's refusal says, in the reader's language where this build knows it. */
const REFUSAL_KEYS: Record<string, string> = {
  name_taken: 'components.serverSecrets.refusal_name_taken',
  secret_conflict: 'components.serverSecrets.refusal_conflict',
  too_many_secrets: 'components.serverSecrets.refusal_too_many',
}

function SecretRow({ secret, busy, onMount, onEdit, onRemove }: {
  secret: ServerSecret
  busy: boolean
  onMount: (on: boolean) => void
  onEdit: () => void
  onRemove: () => void
}) {
  const { t } = useTranslation()
  const Icon = ICONS[secret.kind] ?? FileKey
  const places = secret.available_as.join(' \u00b7 ')
  return (
    <li className="flex items-center gap-3 px-4 py-3" data-testid="server-secret-row" data-kind={secret.kind}>
      <span className="inline-flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-bg-elevated text-muted" role="img" aria-label={t(KIND_KEYS[secret.kind])}><Icon size={15} aria-hidden="true" /></span>
      <div className="min-w-0 flex-1">
        <div className="truncate text-[13px] font-semibold text-text-strong">{secret.name}</div>
        <div className="truncate text-[12px] text-muted" title={places}>{places}</div>
      </div>
      <Toggle checked={secret.mount} busy={busy} onChange={onMount} label={t('components.serverSecrets.mount_named', { name: secret.name })} />
      <IconButton aria-label={t('components.serverSecrets.edit_named', { name: secret.name })} onClick={onEdit} className="mc-touch-hit"><Pencil size={14} /></IconButton>
      <IconButton aria-label={t('components.serverSecrets.remove_named', { name: secret.name })} onClick={onRemove} className="mc-touch-hit"><Trash2 size={14} /></IconButton>
    </li>
  )
}

export function ServerSecrets({ api, queryKey, heading, errorOf }: {
  api: ServerSecretsApi
  queryKey: readonly unknown[]
  heading: string
  /** A failed call's code and the text to show when this build has none for it. */
  errorOf: (err: unknown) => { code: string; text: string }
}) {
  const { t } = useTranslation()
  const client = useQueryClient()
  const { confirm, confirmDialog } = useConfirm()
  // `undefined`: closed; `null`: a new secret; a secret: changing it.
  const [open, setOpen] = useState<ServerSecret | null | undefined>(undefined)
  const secrets = useQuery({ queryKey, queryFn: api.list })
  const refresh = () => client.invalidateQueries({ queryKey })
  const mount = useMutation({
    mutationFn: ({ id, on }: { id: string; on: boolean }) => api.update(id, { mount: on }),
    onSettled: refresh,
  })
  const remove = useMutation({ mutationFn: (id: string) => api.remove(id), onSettled: refresh })
  const refusal = (err: unknown) => {
    const { code, text } = errorOf(err)
    const key = REFUSAL_KEYS[code.toLowerCase()]
    return key ? t(key) : text
  }
  const askRemove = async (secret: ServerSecret) => {
    const ok = await confirm({
      title: t('components.serverSecrets.remove_title', { name: secret.name }),
      body: t('components.serverSecrets.remove_body'),
      confirmLabel: t('components.serverSecrets.remove'),
      danger: true,
    })
    if (ok) remove.mutate(secret.id)
  }
  const list = secrets.data ?? []
  const failed = secrets.error ?? mount.error ?? remove.error

  return (
    <section aria-label={heading} data-testid="server-secrets">
      <PanelSectionHeader
        label={heading}
        count={secrets.isSuccess ? list.length : undefined}
        trailing={secrets.isSuccess && (
          <Btn onClick={() => setOpen(null)} data-testid="server-secret-add"><Plus className="lucide-inline" aria-hidden="true" /> {t('components.serverSecrets.add')}</Btn>
        )}
      />
      {/* No hand-off: the portal runs no agent, and the notice reads the same in both places. */}
      <ErrorNotice variant="inline" message={failed ? refusal(failed) : null} testId="server-secrets-failed" noHandoffReason="shared with the portal, which runs no agent" />
      {secrets.isPending && <ContentSkeleton rows={2} />}
      {secrets.isSuccess && list.length === 0 && <p className="py-2 text-[13px] text-muted" data-testid="server-secrets-none">{t('components.serverSecrets.none')}</p>}
      {list.length > 0 && (
        <ul className="mt-2 divide-y divide-border overflow-hidden rounded-xl border border-border bg-card">
          {list.map(s => (
            <SecretRow
              key={s.id}
              secret={s}
              busy={(mount.isPending && mount.variables.id === s.id) || (remove.isPending && remove.variables === s.id)}
              onMount={on => mount.mutate({ id: s.id, on })}
              onEdit={() => setOpen(s)}
              onRemove={() => { void askRemove(s) }}
            />
          ))}
        </ul>
      )}
      {open !== undefined && (
        <SecretDialog key={open?.id ?? 'new'} api={api} saved={open ?? undefined} refusal={refusal} onSaved={() => { void refresh() }} onClose={() => setOpen(undefined)} />
      )}
      {confirmDialog}
    </section>
  )
}
