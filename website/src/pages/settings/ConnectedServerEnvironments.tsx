/**
 * Settings → Session Environments → Kiro Crew Server: the Kiro Crew
 * Servers this gateway connected to, and the one place they are managed.
 * Rendered by the Provider choice of `SessionEnvironmentsCard`, so only while
 * the Session Environments preview is on.
 *
 * One card per server you signed in to, shown by its address with who you are
 * signed in as under it, with whether that server may run your own work on
 * this computer (`ConnectedServerDesktopRunner`). There is no profile to build: the card shows whether
 * your own setup (the agent sign-ins in Settings → Agent Harness) is shared with
 * that server, one switch, and which harnesses that covers
 * (`ConnectedServerHarnessSignIns`), then the secrets its chats start with
 * (`ConnectedServerSecrets`). With no server yet the section opens on the
 * sign-in steps, in place, so there is nothing to add first. Sign-in, Connect
 * again and Connect a server all open in the page (`ConnectServerDialog`
 * inline), never over it. Runners are re-read every 15 seconds while a card is
 * open; Refresh re-reads every card at once. Sharing is not here: a folder or a chat is shared from
 * its own right-click Share (`ShareDialog`), and folders others shared show in
 * the sidebar's sessions list (`chat-sidebar/sharedRows`).
 */
import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Plus, RefreshCw, Server, Unplug } from 'lucide-react'
import { api, type ConnectedServer } from '../../api/client'
import {
  CONNECTED_SERVERS_KEY, connectedServerErrorCode, connectedServerRefusalText, useConnectedServers,
} from '../../hooks/useConnectedServers'
import { fmtNumber } from '../../i18n/format'
import ConnectServerDialog, { ServerMark } from '../../components/ConnectServerDialog'
import ConnectedServerHarnessSignIns from '../../components/ConnectedServerHarnessSignIns'
import ConnectedServerDesktopRunner from '../../components/ConnectedServerDesktopRunner'
import ConnectedServerIdle from '../../components/ConnectedServerIdle'
import ConnectedServerSecrets from '../../components/ConnectedServerSecrets'
import { useConfirm } from '../../components/ConfirmDialog'
import ErrorNotice from '../../components/ErrorNotice'
import { Btn, PanelSectionHeader } from '../../components/ui'

/** A server is named by its address (`localhost:8443`), not by what
 *  the server calls itself: two servers may share a product name. */
function serverHost(server: ConnectedServer): string {
  try { return new URL(server.url).host } catch { return server.url }
}

const poolsKey = (serverId: string) => ['connected-servers', serverId, 'pools'] as const

/** How often an open card re-reads its runners: they come and go on the server,
 *  which tells this gateway nothing. As the workspace list in `SessionEnvironmentsCard`. */
const POOLS_POLL_MS = 15_000

/** What the server lends you, read-only: its runners and how many are free. */
function ServerRunners({ server }: { server: ConnectedServer }) {
  const { t } = useTranslation()
  const pools = useQuery({
    queryKey: poolsKey(server.id),
    queryFn: () => api.connectedServerPools(server.id),
    // Also re-read when the card opens again, over the list it last showed.
    staleTime: 0,
    refetchInterval: POOLS_POLL_MS,
  })
  if (pools.isLoading) return null
  if (pools.isError || !pools.data) {
    // askAgent on: nothing here is a draft.
    return <ErrorNotice variant="inline" impact="partial" message={connectedServerRefusalText(connectedServerErrorCode(pools.error))} testId="connected-server-pools-failed" askAgent />
  }
  const list = pools.data.pools
  return (
    <section aria-label={t('sessionEnvironments.connectedServer.pools')} data-testid="connected-server-pools">
      <PanelSectionHeader label={t('sessionEnvironments.connectedServer.pools')} count={list.length} />
      {list.length === 0
        ? <p className="text-[13px] text-muted py-1">{t('sessionEnvironments.connectedServer.noPools', { name: serverHost(server) })}</p>
        : (
          <ul className="divide-y divide-border">
            {list.map(pool => (
              <li key={pool.id} className="flex flex-wrap items-center gap-2 py-2 text-[13px]" data-testid="connected-server-pool">
                <Server size={14} className="shrink-0 opacity-80" aria-hidden />
                <span className="font-medium text-text-strong">{pool.name}</span>
                <span className="text-muted">
                  {[pool.machines, t('sessionEnvironments.connectedServer.free', { free: fmtNumber(pool.free ?? 0) })].filter(Boolean).join(' \u00b7 ')}
                </span>
              </li>
            ))}
          </ul>
        )}
    </section>
  )
}

function ServerCard({ server }: { server: ConnectedServer }) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const { confirm, confirmDialog } = useConfirm()
  const [reconnecting, setReconnecting] = useState(false)
  const disconnect = useMutation({
    mutationFn: () => api.connectedServerDisconnect(server.id),
    onSettled: () => {
      void queryClient.invalidateQueries({ queryKey: CONNECTED_SERVERS_KEY })
    },
  })
  const askDisconnect = async () => {
    const ok = await confirm({
      title: t('components.connectedServers.disconnect_title', { name: server.name }),
      body: t('components.connectedServers.disconnect_body'),
      confirmLabel: t('components.connectedServers.disconnect'),
      danger: true,
    })
    if (ok) disconnect.mutate()
  }
  const host = serverHost(server)
  const who = server.member ? (server.member.name || server.member.email) : ''
  return (
    <div className="space-y-3 rounded-lg border border-border p-3" data-testid="connected-server" data-server={server.id}>
      <div className="flex flex-wrap items-center gap-3">
        <ServerMark name={host} />
        <div className="min-w-0 flex-1 basis-[12rem]">
          <span className="text-sm font-medium text-text-strong break-words" data-testid="connected-server-address">{host}</span>
          {who && <div className="text-[12px] text-muted truncate">{t('components.connectedServers.signed_in_as_who', { who })}</div>}
        </div>
        <div className="flex items-center gap-2 ml-auto">
          {!server.signedIn && !reconnecting && (
            <Btn primary onClick={() => setReconnecting(true)} data-testid="connected-server-reconnect">
              <RefreshCw className="lucide-inline" /> {t('components.connectedServers.connect_again')}
            </Btn>
          )}
          <Btn onClick={() => void askDisconnect()} busy={disconnect.isPending} disabled={disconnect.isPending} data-testid="connected-server-disconnect">
            <Unplug className="lucide-inline" /> {t('components.connectedServers.disconnect')}
          </Btn>
        </div>
      </div>
      {disconnect.isError && (
        <ErrorNotice variant="inline" message={connectedServerRefusalText(connectedServerErrorCode(disconnect.error))} askAgent />
      )}
      {server.signedIn && (
        <>
          <ConnectedServerDesktopRunner serverId={server.id} />
          <ConnectedServerIdle serverId={server.id} />
          <ConnectedServerHarnessSignIns serverId={server.id} serverName={host} />
          <ConnectedServerSecrets serverId={server.id} serverName={host} />
          <ServerRunners server={server} />
        </>
      )}
      {!server.signedIn && !reconnecting && (
        <p className="text-[13px] text-muted" data-testid="connected-server-signed-out">{t('components.connectedServers.signed_out', { name: host })}</p>
      )}
      {!server.signedIn && reconnecting && (
        <ConnectServerDialog inline initialUrl={server.url} onClose={() => setReconnecting(false)} />
      )}
      {confirmDialog}
    </div>
  )
}

export default function ConnectedServerEnvironments() {
  const { t } = useTranslation()
  const { hidden, loading, servers, error } = useConnectedServers(true)
  const [adding, setAdding] = useState(false)
  const queryClient = useQueryClient()
  // Every read of every card sits under this key, so one press re-reads them all.
  const refresh = useMutation({
    mutationFn: () => queryClient.invalidateQueries({ queryKey: CONNECTED_SERVERS_KEY }),
  })
  if (hidden || loading) return null
  const empty = servers.length === 0 && !error
  const actions = !empty && (
    <>
      <Btn type="button" onClick={() => refresh.mutate()} busy={refresh.isPending} aria-label={t('sessionEnvironments.connectedServer.refresh')} data-testid="connected-server-refresh">
        <RefreshCw className="lucide-inline" /> <span className="hidden sm:inline">{t('sessionEnvironments.connectedServer.refresh')}</span>
      </Btn>
      {!adding && (
        <Btn onClick={() => setAdding(true)} data-testid="connected-server-add">
          <Plus className="lucide-inline" /> {t('components.connectedServers.connect_button')}
        </Btn>
      )}
    </>
  )
  return (
    <section aria-label={t('sessionEnvironments.connectedServer.title')} className="space-y-3" data-testid="connected-server-environments">
      <PanelSectionHeader label={t('sessionEnvironments.connectedServer.title')} count={servers.length} trailing={actions || undefined} />
      {error ? <ErrorNotice variant="inline" message={t('components.connectedServers.list_failed')} askAgent /> : null}
      {empty && (
        <div className="space-y-3 rounded-lg border border-border p-3" data-testid="remote-profile-empty">
          <ConnectServerDialog inline hideCancel onClose={() => {}} />
        </div>
      )}
      {servers.map(s => <ServerCard key={s.id} server={s} />)}
      {adding && (
        <div className="space-y-3 rounded-lg border border-border p-3" data-testid="remote-profile-new">
          <ConnectServerDialog inline onClose={() => setAdding(false)} />
        </div>
      )}
    </section>
  )
}
