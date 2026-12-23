/**
 * How soon a connected Kiro Crew Server hands back a runner of the person's once
 * their work on it stops.
 *
 * The server releases an idle runner after its own limit (the pool's, capped by
 * the shared group's). Here the person may ask for less: the minutes ride on
 * every chat's lease request to that server, which takes them only when they
 * are shorter. Empty leaves it to the server. One field on each server's card
 * in Settings → Session Environments → Kiro Crew Server, saved when it loses focus.
 *
 * Route: `handlers/connected_server_idle.py`.
 */
import { useEffect, useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { api } from '../api/client'
import { fmtNumber } from '../i18n/format'
import { connectedServerErrorCode, connectedServerRefusalText } from '../hooks/useConnectedServers'
import ErrorNotice from './ErrorNotice'
import { SettingsInput } from './settings'

export const idleKey = (serverId: string) => ['connected-servers', serverId, 'idle'] as const

/** As `MAX_IDLE_MINUTES` in `config/sections_connected_servers.py`. */
const MAX_IDLE_MINUTES = 10080

export default function ConnectedServerIdle({ serverId }: { serverId: string }) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const query = useQuery({ queryKey: idleKey(serverId), queryFn: () => api.connectedServerIdle(serverId) })
  const set = useMutation({
    mutationFn: (minutes: number) => api.connectedServerSetIdle(serverId, minutes),
    onSuccess: async data => {
      // A read started before the save would land the old value over this one.
      await queryClient.cancelQueries({ queryKey: idleKey(serverId) })
      queryClient.setQueryData(idleKey(serverId), data)
    },
  })
  const saved = query.data?.minutes ?? 0
  const [text, setText] = useState('')
  useEffect(() => { setText(saved ? String(saved) : '') }, [saved])
  const commit = () => {
    const n = Number.parseInt(text, 10)
    const minutes = Number.isFinite(n) && n > 0 ? Math.min(n, MAX_IDLE_MINUTES) : 0
    setText(minutes ? String(minutes) : '')
    if (minutes !== saved) set.mutate(minutes)
  }
  if (!query.data && !query.isError) return null
  const limit = query.data?.server_minutes
  const serverLine = limit === 0
    ? t('components.connectedServerIdle.server_never')
    : typeof limit === 'number'
      ? t('components.connectedServerIdle.server_after', { n: fmtNumber(limit) })
      : ''
  return (
    <div data-testid="connected-server-idle">
      <SettingsInput
        label={t('components.connectedServerIdle.label')}
        hint={t('components.connectedServerIdle.hint')}
        description={serverLine || undefined}
        type="number"
        min={0}
        max={limit || MAX_IDLE_MINUTES}
        placeholder={limit ? String(limit) : undefined}
        value={text}
        onChange={setText}
        onBlur={commit}
        onKeyDown={e => { if (e.key === 'Enter') commit() }}
        disabled={!query.data || set.isPending}
        configKey="connected_servers.idle_minutes"
      />
      {/* askAgent on: a saved-on-blur field holds no draft worth handing off. */}
      {(set.error ?? query.error) && (
        <ErrorNotice
          variant="inline"
          testId="connected-server-idle-error"
          message={connectedServerRefusalText(connectedServerErrorCode(set.error ?? query.error))}
          askAgent
        />
      )}
    </div>
  )
}
