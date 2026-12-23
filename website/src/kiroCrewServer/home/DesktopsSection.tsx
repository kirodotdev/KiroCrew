/**
 * Your desktops: the Kiro Crew clients that connected to this server as the
 * person (their API tokens whose `source` is `connect`), each with its
 * operating system, when it was last used, and *Disconnect*, which revokes its
 * token. The Keys page lists the tokens the person made by hand.
 */
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Monitor, Plus, Unplug } from 'lucide-react'
import ErrorNotice from '../../components/ErrorNotice'
import { useConfirm } from '../../components/ConfirmDialog'
import { Btn } from '../../components/ui'
import { i18nT } from '../../i18n/t'
import { portalApi } from '../api'
import { notify } from '../notify'
import { QK, errorText } from '../queries'
import { ago, when } from '../time'
import type { ApiToken } from '../types'
import { RowCard, RowIcon, SectionTitle, TAP } from './parts'

/** Used within this long is drawn as live. */
const RECENT_SECONDS = 15 * 60

export function isDesktop(token: ApiToken): boolean {
  return token.source === 'connect'
}

function platformLabel(platform: ApiToken['platform']): string {
  if (platform === 'windows') return i18nT('kiroCrewServer.home.platform_windows')
  if (platform === 'macos') return i18nT('kiroCrewServer.home.platform_macos')
  if (platform === 'linux') return i18nT('kiroCrewServer.home.platform_linux')
  return ''
}

function DesktopRow({ token, now, busy, onDisconnect }: { token: ApiToken; now: number; busy: boolean; onDisconnect: () => void }) {
  const used = token.last_used_at
    ? i18nT('kiroCrewServer.home.desktop_used', { when: ago(token.last_used_at) })
    : i18nT('kiroCrewServer.home.desktop_connected', { when: ago(token.created_at) })
  const line = [used, platformLabel(token.platform)].filter(Boolean).join(' · ')
  const recent = token.last_used_at !== null && now - token.last_used_at < RECENT_SECONDS
  return (
    <div className="flex flex-wrap items-center gap-3" data-testid="desktop-row">
      <RowIcon live={recent}><Monitor size={16} aria-hidden="true" /></RowIcon>
      <div className="min-w-0 flex-1 basis-[12rem]">
        <div className="truncate text-[13px] font-semibold text-text-strong" title={token.name}>{token.name}</div>
        <div className="truncate text-[12px] text-muted" title={when(token.created_at)}>{line}</div>
      </div>
      <Btn onClick={onDisconnect} busy={busy} disabled={busy} className={`${TAP} ml-12 whitespace-nowrap sm:ml-auto`}
        aria-label={i18nT('kiroCrewServer.home.disconnect_named', { name: token.name })} data-testid="desktop-disconnect">
        <Unplug className="lucide-inline" aria-hidden="true" />{i18nT('kiroCrewServer.home.disconnect')}
      </Btn>
    </div>
  )
}

export function DesktopsSection({ desktops, now, onConnectAnother }: {
  desktops: ApiToken[]
  /** Seconds since the epoch, for drawing a recently used desktop as live. */
  now: number
  onConnectAnother: () => void
}) {
  const client = useQueryClient()
  const { confirm, confirmDialog } = useConfirm()
  const revoke = useMutation({
    mutationFn: (token: ApiToken) => portalApi.revokeToken(token.id),
    onSuccess: (_v, token) => {
      void client.invalidateQueries({ queryKey: QK.tokens })
      notify(i18nT('kiroCrewServer.home.disconnected', { name: token.name }))
    },
  })
  const ask = async (token: ApiToken) => {
    const ok = await confirm({
      title: i18nT('kiroCrewServer.home.disconnect_title', { name: token.name }),
      body: i18nT('kiroCrewServer.home.disconnect_body'),
      confirmLabel: i18nT('kiroCrewServer.home.disconnect'),
    })
    if (ok) revoke.mutate(token)
  }
  return (
    <section data-testid="home-desktops">
      <SectionTitle
        label={i18nT('kiroCrewServer.home.desktops')}
        count={desktops.length}
        trailing={(
          <Btn onClick={onConnectAnother} className={TAP} data-testid="connect-another">
            <Plus className="lucide-inline" aria-hidden="true" />{i18nT('kiroCrewServer.home.connect_another')}
          </Btn>
        )}
      />
      <ErrorNotice message={revoke.isError ? errorText(revoke.error, i18nT('kiroCrewServer.home.disconnect_failed')) : null} className="mb-3" noHandoffReason="the portal runs no agent" />
      <RowCard>
        {desktops.map(t => (
          <DesktopRow key={t.id} token={t} now={now} busy={revoke.isPending && revoke.variables?.id === t.id} onDisconnect={() => { void ask(t) }} />
        ))}
      </RowCard>
      {confirmDialog}
    </section>
  )
}
