/**
 * Whether this computer's agent sign-ins are shared with a Kiro Crew Server.
 *
 * A chat placed on one of the server's runner pools runs its agent on the
 * runner, signed in with what the person keeps on that server for the chat's
 * harness. There is nothing to set up here: the sign-ins are the ones in
 * Settings → Agent Harness (an API key, or Claude Code's account sign-in for
 * Kiro Crew Servers). One switch shares them with this server or takes them back,
 * and the list shows which harnesses that covers: each one set up on this
 * computer, or kept on the server, with its kept names and hints (never a
 * value). *Sync* sends them again after one changed or a new one was set up.
 *
 * Shown on each server in Settings → Session Environments and as the connect
 * steps' last step. Routes: `handlers/connected_server_harness_sign_ins.py`.
 */
import { useId } from 'react'
import { useTranslation } from 'react-i18next'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { RefreshCw } from 'lucide-react'
import { api, type ConnectedServerHarnessSignInList } from '../api/client'
import { acpBackendName } from '../api/acpBackend'
import { connectedServerErrorCode, connectedServerRefusalText } from '../hooks/useConnectedServers'
import { AGENT_HARNESS_SETTINGS_TAB } from '../pages/developer/kiroSignInLink'
import ErrorNotice from './ErrorNotice'
import { SettingsLink } from './SettingsLink'
import { Badge, Btn, PanelSectionHeader, Toggle } from './ui'

export const harnessSignInsKey = (serverId: string) => ['connected-servers', serverId, 'harness-sign-ins'] as const

/** Each harness set up on this computer or kept on the server, in the server's order. */
function rowsOf(signIns: ConnectedServerHarnessSignInList): string[] {
  const local = (h: string) => (signIns.onThisComputer[h] ?? []).length > 0
  const rows = Object.keys(signIns.suggested).filter(local)
  for (const h of Object.keys(signIns.onThisComputer)) {
    if (!rows.includes(h) && local(h)) rows.push(h)
  }
  for (const kept of signIns.harnesses) {
    if (!rows.includes(kept.harness)) rows.push(kept.harness)
  }
  return rows
}

export default function ConnectedServerHarnessSignIns({ serverId, serverName }: { serverId: string; serverName: string }) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const switchId = useId()
  const signIns = useQuery({
    queryKey: harnessSignInsKey(serverId),
    queryFn: () => api.connectedServerHarnessSignIns(serverId),
  })
  const refresh = () => void queryClient.invalidateQueries({ queryKey: harnessSignInsKey(serverId) })
  // Share sends every harness this computer has a sign-in for; Stop takes back
  // every one the server keeps. One call per harness, one after another.
  const share = useMutation({
    mutationFn: async (harnesses: string[]) => {
      for (const h of harnesses) await api.connectedServerSetHarnessSignIn(serverId, h, { fromThisComputer: true })
    },
    onSettled: refresh,
  })
  const stop = useMutation({
    mutationFn: async (harnesses: string[]) => {
      for (const h of harnesses) await api.connectedServerRemoveHarnessSignIn(serverId, h)
    },
    onSettled: refresh,
  })
  if (signIns.isLoading) return null
  if (signIns.isError || !signIns.data) {
    // askAgent on: nothing here is a draft.
    return <ErrorNotice variant="inline" impact="partial" message={connectedServerRefusalText(connectedServerErrorCode(signIns.error))} testId="harness-sign-ins-failed" askAgent />
  }
  const data = signIns.data
  const rows = rowsOf(data)
  const localRows = rows.filter(h => (data.onThisComputer[h] ?? []).length > 0)
  const kept = new Map(data.harnesses.map(k => [k.harness, k]))
  const shared = kept.size > 0
  const busy = share.isPending || stop.isPending
  const failed = share.error ?? stop.error
  const label = t('components.connectedServers.share_sign_ins')
  return (
    <section aria-label={t('components.connectedServers.harness_heading', { name: serverName })} data-testid="harness-sign-ins" data-shared={shared}>
      <PanelSectionHeader label={t('components.connectedServers.harness_heading', { name: serverName })} />
      {rows.length === 0 ? (
        <p className="py-2 text-[13px] text-muted" data-testid="harness-sign-ins-none">
          {t('components.connectedServers.harness_none')}{' '}
          <SettingsLink tab={AGENT_HARNESS_SETTINGS_TAB} className="rounded font-medium text-accent hover:underline focus-ring-accent">
            {t('components.connectedServers.harness_set_up')}
          </SettingsLink>
        </p>
      ) : (
        <>
          <div className="flex flex-wrap items-center gap-2 py-2" data-testid="harness-share">
            <label htmlFor={switchId} className="text-[13px] font-medium text-text-strong min-w-0 flex-1 basis-[10rem]">{label}</label>
            {shared && localRows.length > 0 && (
              <Btn onClick={() => share.mutate(localRows)} busy={share.isPending} disabled={busy} data-testid="harness-share-sync">
                <RefreshCw className="lucide-inline" /> {t('components.connectedServers.harness_sync')}
              </Btn>
            )}
            <Toggle
              id={switchId}
              checked={shared}
              busy={busy}
              disabled={!shared && localRows.length === 0}
              label={label}
              onChange={on => (on ? share.mutate(localRows) : stop.mutate([...kept.keys()]))}
            />
          </div>
          <ul className="divide-y divide-border">
            {rows.map(h => {
              const k = kept.get(h)
              return (
                <li key={h} className="flex flex-wrap items-center gap-2 py-2" data-testid="harness-sign-in-row" data-harness={h}>
                  <span className="text-[13px] text-text min-w-0 flex-1 basis-[8rem]">{acpBackendName({ id: h })}</span>
                  {k ? (
                    <Badge variant="ok" className="text-[12px] px-1.5 py-0" data-testid="harness-sign-in-kept">
                      {k.variables.map(v => (v.hint ? t('components.connectedServers.harness_kept_hint', { name: v.name, hint: v.hint }) : v.name)).join(', ')}
                    </Badge>
                  ) : (
                    <Badge variant="muted" className="text-[12px] px-1.5 py-0" data-testid="harness-sign-in-missing">
                      {t('components.connectedServers.harness_not_shared')}
                    </Badge>
                  )}
                </li>
              )
            })}
          </ul>
        </>
      )}
      {/* askAgent on: nothing here is a draft. */}
      {failed && <ErrorNotice variant="inline" message={connectedServerRefusalText(connectedServerErrorCode(failed))} testId="harness-sign-in-error" askAgent />}
    </section>
  )
}
