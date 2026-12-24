/**
 * Share a sidebar folder or a chat on a Kiro Crew Server: the one
 * dialog the right-click Share of a folder (`folderBlocks`) or a chat
 * (`SessionActionsMenu`) opens.
 *
 * It asks for as little as it can: who to share with, and the server only when
 * more than one is signed in and the thing is not shared yet. Nothing moves:
 * the chats keep running where they run, and each turn is posted to the server
 * for the people named (`connected_servers/sharing.py`, `mirror.py`). Shared
 * already, the dialog shows who with, lets the person add or remove people, and
 * stop sharing it.
 *
 * Menus close on select and unmount their items, so a menu does not host the
 * dialog: it calls `openShareDialog`, and the one `ShareDialogHost` the app
 * mounts draws it.
 */
import { useId, useMemo, useState, useSyncExternalStore } from 'react'
import { useTranslation } from 'react-i18next'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Users, X } from 'lucide-react'
import { api, type ConnectedServerFolderShare, type ShareKind, type SharedOnServer } from '../api/client'
import type { JoinedSession } from '../api/client/instances'
import { connectedServerErrorCode, connectedServerRefusalText, useConnectedServers } from '../hooks/useConnectedServers'
import Modal from './Modal'
import { useConfirm } from './ConfirmDialog'
import { i18nT } from '../i18n/t'
import ErrorNotice from './ErrorNotice'
import { Btn } from './ui'
import { SharePeoplePicker, emailsIn, groupLabel, isChosen, type Person } from './SharePeoplePicker'
import { NativeSelect } from './ui/native-select'

export interface ShareTarget { kind: ShareKind; id: string; name: string }

export const SHARES_KEY = ['connected-servers', 'shares'] as const
const shareKey = (t: ShareTarget) => ['connected-servers', 'shares', t.kind, t.id] as const

// -- the one open dialog, set from any menu ------------------------------------------------

let current: ShareTarget | null = null
const listeners = new Set<() => void>()
const subscribe = (fn: () => void) => { listeners.add(fn); return () => { listeners.delete(fn) } }
const snapshot = () => current

/** Open the Share dialog for a folder or a chat. */
export function openShareDialog(target: ShareTarget): void {
  current = target
  for (const fn of [...listeners]) fn()
}

function closeShareDialog(): void {
  current = null
  for (const fn of [...listeners]) fn()
}

/**
 * Whether Share belongs in a menu: a server is signed in here and the gateway
 * shares (runner pools on), as the gateway answers. Also says which folders and
 * chats are shared, and the server session each chat here talks in (`joined`).
 * Any refusal (not the owner, the feature off) is "no". `refreshMs` asks again
 * that often while sharing works here.
 */
export function useSharing(refreshMs?: number): {
  available: boolean; folders: ReadonlySet<string>; sessions: ReadonlySet<string>; joined: Readonly<Record<string, JoinedSession>>
} {
  const q = useQuery({
    queryKey: SHARES_KEY,
    queryFn: () => api.connectedServerShares(),
    retry: false,
    staleTime: 30_000,
    refetchInterval: refreshMs ? query => (query.state.data?.enabled ? refreshMs : false) : undefined,
  })
  return useMemo(() => ({
    available: q.data?.enabled === true,
    folders: new Set(q.data?.folders ?? []),
    sessions: new Set(q.data?.sessions ?? []),
    joined: q.data?.joined ?? {},
  }), [q.data])
}

function refusalText(err: unknown): string {
  const code = connectedServerErrorCode(err)
  if (code === 'NO_RUNNERS' || code === 'UNSATISFIABLE') return i18nT('components.share.no_runners')
  return connectedServerRefusalText(code)
}

function peopleOf(share: SharedOnServer | null | undefined): Person[] {
  return (share?.people ?? []).map(p => ({
    type: p.type,
    id: p.id,
    label: p.type === 'group' ? groupLabel(p.id) : p.name || p.email || p.id,
    detail: p.email || undefined,
  }))
}

function ShareDialog({ target }: { target: ShareTarget }) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const serverFieldId = useId()
  const { servers } = useConnectedServers()
  const signedIn = servers.filter(s => s.signedIn)
  const existing = useQuery({ queryKey: shareKey(target), queryFn: () => api.connectedServerShare(target.kind, target.id), retry: false })
  const shared = existing.data?.share ?? null
  const [serverId, setServerId] = useState('')
  const [people, setPeople] = useState<Person[] | null>(null)
  const [typed, setTyped] = useState('')
  // One signed-in server needs no choice: it is the one.
  const chosenServer = serverId || signedIn[0]?.id || ''
  const shown = people ?? peopleOf(shared)
  const pendingEmails = emailsIn(typed)
  const refresh = () => {
    void queryClient.invalidateQueries({ queryKey: SHARES_KEY })
  }
  const save = useMutation({
    mutationFn: () => {
      const added = pendingEmails
        .map(id => ({ type: 'email' as const, id, label: id }))
        .filter(p => !isChosen(shown, p))
      const list: ConnectedServerFolderShare[] = [...shown, ...added].map(p => ({ type: p.type, id: p.id }))
      return api.connectedServerSetShare({ kind: target.kind, id: target.id, serverId: shared?.serverId ?? chosenServer, people: list })
    },
    onSuccess: () => { refresh(); closeShareDialog() },
  })
  const { confirm, confirmDialog, confirmOpen } = useConfirm()
  const askStop = async () => {
    const ok = await confirm({
      title: t('components.share.stop_title', { name: target.name || t('components.share.untitled') }),
      body: target.kind === 'session' ? t('components.share.stop_body_session') : t('components.share.stop_body'),
      confirmLabel: t('components.share.stop'),
      danger: true,
    })
    if (ok) stop.mutate()
  }
  const stop = useMutation({
    mutationFn: () => api.connectedServerStopShare(target.kind, target.id),
    onSuccess: () => { refresh(); closeShareDialog() },
  })
  const busy = save.isPending || stop.isPending
  const changed = people !== null || pendingEmails.length > 0
  const canSave = !busy && !existing.isLoading && (shared ? changed : (shown.length > 0 || pendingEmails.length > 0) && !!chosenServer)
  const title = t('components.share.title', { name: target.name || t('components.share.untitled') })
  const failed = save.error ?? stop.error ?? (existing.isError ? existing.error : null)
  return (
    <Modal
      deferInitialFocus
      open
      onClose={closeShareDialog}
      title={title}
      maxWidth={460}
      guardAccidentalDismiss={changed}
      dismissDisabled={busy || confirmOpen}
      footer={
        <>
          {shared && (
            <Btn danger className="mr-auto" onClick={() => void askStop()} busy={stop.isPending} disabled={busy} data-testid="share-stop">
              {t('components.share.stop')}
            </Btn>
          )}
          <Btn onClick={closeShareDialog} disabled={busy}>{t('components.share.cancel')}</Btn>
          <Btn primary onClick={() => save.mutate()} busy={save.isPending} disabled={!canSave} data-testid="share-save">
            {shared ? t('components.share.save') : t('components.share.share')}
          </Btn>
        </>
      }
    >
      <div className="space-y-3" data-testid="share-dialog">
        {!shared && signedIn.length > 1 && (
          <label htmlFor={serverFieldId} className="block text-[12px] text-muted">
            {t('components.share.server')}
            <NativeSelect id={serverFieldId} value={chosenServer} onChange={e => setServerId(e.target.value)} wrapperStyle={{ marginTop: 4 }} data-testid="share-server">
              {signedIn.map(s => <option key={s.id} value={s.id}>{hostOf(s.url)}</option>)}
            </NativeSelect>
          </label>
        )}
        <SharePeoplePicker
          serverId={shared?.serverId ?? chosenServer}
          chosen={shown}
          typed={typed}
          onType={setTyped}
          onAdd={added => setPeople([...shown, ...added])}
          disabled={busy}
        />
        {shown.length > 0 && (
          <ul className="flex flex-wrap gap-1.5" aria-label={t('components.share.shared_with')} data-testid="share-people-list">
            {shown.map(p => (
              <li key={`${p.type}:${p.id}`} className="inline-flex items-center gap-1 rounded-full border border-border px-2 py-0.5 text-[13px] text-text-strong">
                {p.type === 'group' && <Users size={12} className="shrink-0 text-muted" aria-hidden />}
                <span className="truncate max-w-[16rem]" title={p.detail}>{p.label}</span>
                <Btn
                  className="!p-0.5 !min-h-0 border-0 bg-transparent text-muted"
                  aria-label={t('components.share.remove', { name: p.label })}
                  onClick={() => setPeople(shown.filter(x => x !== p))}
                  disabled={busy}
                  data-testid="share-person-remove"
                >
                  <X size={12} aria-hidden />
                </Btn>
              </li>
            ))}
          </ul>
        )}
        {shared && signedIn.length > 1 && (
          <p className="text-[12px] text-muted" data-testid="share-on-server">{t('components.share.on_server', { server: shared.serverName })}</p>
        )}
        {/* No hand-off: the people typed above are an unsaved draft. */}
        {failed && <ErrorNotice variant="inline" message={refusalText(failed)} testId="share-error" />}
      </div>
      {confirmDialog}
    </Modal>
  )
}

function hostOf(url: string): string {
  try { return new URL(url).host } catch { return url }
}

/** Draws the Share dialog a menu opened; mounted once by the app. */
export function ShareDialogHost() {
  const target = useSyncExternalStore(subscribe, snapshot, snapshot)
  return target ? <ShareDialog key={`${target.kind}:${target.id}`} target={target} /> : null
}
