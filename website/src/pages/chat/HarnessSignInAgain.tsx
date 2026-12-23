/**
 * A chat on a connected Kiro Crew Server's runner that stopped because its harness is
 * signed out there: the shared sign-in expired or was revoked, or there never was one.
 * A chat on this machine keeps its plain row and Kiro's own sign-in cards.
 *
 * The row's `meta` (`chat_turn/sign_in_row.py`) names the harness and the server. The
 * harness runs on the sign-in this computer shares with the server, so the card signs in
 * here, inline and never in a modal (Claude Code's account sign-in for Kiro Crew Servers,
 * `RemoteSignInCard`, when the harness has one), and shares the new sign-in with that
 * server as soon as it lands. *Share* sends what this computer has now, for a key that
 * was changed in Agent Harness. Resume sits beside it: once shared, the same turn runs
 * again.
 */
import { useContext, type ReactNode } from 'react'
import { useTranslation } from 'react-i18next'
import { QueryClientContext, useMutation, useQuery } from '@tanstack/react-query'
import { RefreshCw } from 'lucide-react'

import { api } from '../../api/client'
import { acpBackendName } from '../../api/acpBackend'
import ErrorNotice from '../../components/ErrorNotice'
import { harnessSignInsKey } from '../../components/ConnectedServerHarnessSignIns'
import { SettingsLink } from '../../components/SettingsLink'
import { Btn } from '../../components/ui'
import { connectedServerErrorCode, connectedServerRefusalText } from '../../hooks/useConnectedServers'
import { AGENT_HARNESS_SETTINGS_TAB } from '../developer/kiroSignInLink'
import { REMOTE_LOGINS_KEY, RemoteSignInCard } from '../developer/RemoteSignInCard'

/** What a runner chat's `sign_in_required` row says about its sign-in. */
export interface HarnessSignIn {
  harness: string
  /** The server whose runner the chat ran on, with its name. */
  server: string
  serverName: string
}

/** The row's sign-in, or null for any other row, a chat's on this machine included. */
export function harnessSignInOf(meta: unknown): HarnessSignIn | null {
  if (!meta || typeof meta !== 'object') return null
  const { kind, harness, server, serverName } = meta as Record<string, unknown>
  if (kind !== 'sign_in_required') return null
  if (typeof harness !== 'string' || !harness || typeof server !== 'string' || !server) return null
  return { harness, server, serverName: typeof serverName === 'string' && serverName ? serverName : server }
}

export default function HarnessSignInAgain({ signIn, resume }: { signIn: HarnessSignIn; resume?: ReactNode }) {
  const { t } = useTranslation()
  const queryClient = useContext(QueryClientContext)
  const { harness, server, serverName } = signIn
  const name = acpBackendName({ id: harness })
  const remote = useQuery({
    queryKey: REMOTE_LOGINS_KEY,
    queryFn: () => api.harnessRemoteLogins(),
    retry: false,
  })
  const share = useMutation({
    mutationFn: () => api.connectedServerSetHarnessSignIn(server, harness, { fromThisComputer: true }),
    onSettled: () => void queryClient?.invalidateQueries({ queryKey: harnessSignInsKey(server) }),
  })
  const accountSignIn = !!remote.data?.harnesses[harness]
  const shareCode = share.error ? connectedServerErrorCode(share.error) : ''
  return (
    <div
      className="bg-danger-subtle ring-1 ring-inset forced-colors:border ring-danger/20 rounded-md self-center w-full max-w-full min-w-0 px-3 py-2 flex flex-col gap-2 animate-scale-in"
      data-testid="error-card"
      data-harness-sign-in="server"
    >
      <div className="text-danger text-[13px] leading-5 min-w-0" style={{ overflowWrap: 'anywhere' }}>
        <div className="font-semibold">{t('pages.chat.harnessSignIn.server_title', { harness: name, server: serverName })}</div>
        <div>{t('pages.chat.harnessSignIn.server_body', { harness: name, server: serverName })}</div>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        {accountSignIn && (
          <div className="min-w-0 has-[form]:basis-full" data-testid="harness-sign-in-account">
            <RemoteSignInCard harness={harness} onSignedIn={() => share.mutate()} reauth />
          </div>
        )}
        <Btn onClick={() => share.mutate()} busy={share.isPending} data-testid="harness-sign-in-share">
          <RefreshCw className="lucide-inline" aria-hidden="true" /> {t('pages.chat.harnessSignIn.share', { server: serverName })}
        </Btn>
        {!accountSignIn && (
          <SettingsLink tab={AGENT_HARNESS_SETTINGS_TAB} className="rounded text-[13px] font-medium text-accent hover:underline focus-ring-accent">
            {t('pages.chat.harnessSignIn.update_in_settings')}
          </SettingsLink>
        )}
        <span className="ml-auto">{resume}</span>
      </div>
      {share.isSuccess && (
        <div className="text-[13px] leading-5 text-text" role="status" data-testid="harness-sign-in-shared">
          {t('pages.chat.harnessSignIn.shared', { server: serverName })}
        </div>
      )}
      {share.error != null && (
        // No hand-off: the composer under this card may hold an unsent draft.
        <ErrorNotice
          variant="inline"
          message={shareCode === 'NOTHING_LOCAL'
            ? t('pages.chat.harnessSignIn.nothing_here', { harness: name })
            : connectedServerRefusalText(shareCode)}
          testId="harness-sign-in-share-failed"
        />
      )}
    </div>
  )
}
