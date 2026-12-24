/**
 * The person's secrets on one connected server, on its card in Settings →
 * Session Environments. Routes: `handlers/connected_server_secrets.py`.
 */
import { useMemo } from 'react'
import { useTranslation } from 'react-i18next'
import { api, ApiError } from '../api/client'
import { connectedServerErrorCode, connectedServerRefusalText } from '../hooks/useConnectedServers'
import { ServerSecrets } from './serverSecrets/ServerSecrets'
import type { ServerSecretsApi } from './serverSecrets/model'

/** The server's own sentence for a field it refused, which names the field. */
function serverSentence(err: unknown): string | undefined {
  if (!(err instanceof ApiError)) return undefined
  try {
    const { error } = JSON.parse(err.body) as { error?: unknown }
    return typeof error === 'string' ? error : undefined
  } catch {
    return undefined
  }
}

export default function ConnectedServerSecrets({ serverId, serverName }: { serverId: string; serverName: string }) {
  const { t } = useTranslation()
  const calls = useMemo<ServerSecretsApi>(() => ({
    list: async () => (await api.connectedServerSecrets(serverId)).secrets,
    create: async secret => (await api.connectedServerSecretCreate(serverId, secret)).secret,
    update: async (id, change) => (await api.connectedServerSecretUpdate(serverId, id, change)).secret,
    remove: id => api.connectedServerSecretRemove(serverId, id),
  }), [serverId])
  return (
    <ServerSecrets
      api={calls}
      queryKey={['connected-servers', serverId, 'secrets']}
      heading={t('components.serverSecrets.heading_on', { name: serverName })}
      errorOf={err => {
        const code = connectedServerErrorCode(err)
        return { code, text: connectedServerRefusalText(code, code === 'INVALID_FIELDS' ? serverSentence(err) : undefined) }
      }}
    />
  )
}
