/**
 * Connect to a Kiro Crew Server: Settings → Session Environments.
 *
 * Three steps, in a modal or in place (`inline`). The person types the server's address and the
 * gateway reads what the server calls itself (name, logo). *Sign in* opens the
 * server's own sign-in and consent page in a new tab. Then either the server
 * sends that tab back to this gateway, which finishes by itself while this
 * dialog polls the connect's outcome (a dashboard on this computer), or the
 * server shows a code the person types here (a phone, a remote browser).
 *
 * The gateway holds the PKCE verifier and the token; nothing secret passes
 * through this page. Flow and routes: `handlers/connected_servers.py`.
 */
import { useEffect, useId, useState, type KeyboardEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowLeft, ExternalLink, LogIn } from 'lucide-react'
import { api, type ConnectedServer, type ConnectedServerInfo } from '../api/client'
import {
  CONNECT_STATUS_POLL_MS, CONNECTED_SERVERS_KEY, connectOrigin, expectsPastedCode,
  openInNewTab, connectedServerErrorCode, connectedServerRefusalText,
} from '../hooks/useConnectedServers'
import Modal from './Modal'
import { useImeGuard } from '../hooks/useImeGuard'
import { Btn, Input } from './ui'
import ErrorNotice from './ErrorNotice'
import StatusNotice from './StatusNotice'
import ConnectedServerHarnessSignIns from './ConnectedServerHarnessSignIns'

/** A loopback host, the only one a server may be reached on over plain http. */
const LOOPBACK = /^(localhost|127(?:\.\d{1,3}){3}|\[::1\]|::1)$/i

/** The addresses ``raw`` may mean, most likely first. With a scheme it is taken as
 *  typed. Without one it is https, except on this machine (localhost), where a
 *  trial server runs on http: there http comes first and https after. */
export function serverAddressCandidates(raw: string): string[] {
  const text = raw.trim().replace(/\/+$/, '')
  if (!text || /^[a-z][a-z0-9+.-]*:\/\//i.test(text)) return [text]
  const host = text.startsWith('[') ? text.slice(0, text.indexOf(']') + 1) : text.split(/[:/]/)[0]
  return LOOPBACK.test(host) ? [`http://${text}`, `https://${text}`] : [`https://${text}`]
}

/** A server's mark: its initial on a tile. */
export function ServerMark({ name, size = 32 }: { name: string; size?: number }) {
  return (
    <span
      aria-hidden
      className="shrink-0 grid place-items-center rounded-md bg-accent-subtle text-accent text-sm font-semibold"
      style={{ width: size, height: size }}
    >
      {(name.trim()[0] ?? '?').toUpperCase()}
    </span>
  )
}

type Flow = { state: string; pasteCode: boolean }

export default function ConnectServerDialog({ onClose, initialUrl = '', inline = false, hideCancel = false }: {
  onClose: () => void
  /** Connect again to a server already listed: its address, read at once. */
  initialUrl?: string
  /** Render the steps in place, in the page that opened them, instead of in a
   *  modal (Settings → Session Environments). */
  inline?: boolean
  /** In place with nothing to go back to (no profile yet): no Cancel. */
  hideCancel?: boolean
}) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const ime = useImeGuard()
  const urlId = useId()
  const codeId = useId()
  const [url, setUrl] = useState(initialUrl)
  const [server, setServer] = useState<ConnectedServerInfo | null>(null)
  const [flow, setFlow] = useState<Flow | null>(null)
  const [code, setCode] = useState('')
  const [error, setError] = useState<string | null>(null)
  const [connected, setConnected] = useState<ConnectedServer | null>(null)
  const connectedName = connected?.name ?? null

  const probe = useMutation({
    // An address typed without a scheme is tried as each one it may mean, in turn;
    // the first refusal is the one shown.
    mutationFn: async (address: string) => {
      const [first, ...rest] = serverAddressCandidates(address)
      try {
        return await api.connectedServerProbe(first)
      } catch (err) {
        for (const other of rest) {
          try { return await api.connectedServerProbe(other) } catch { /* the first refusal stands */ }
        }
        throw err
      }
    },
    onMutate: () => setError(null),
    onSuccess: res => setServer(res.server),
    onError: err => setError(connectedServerRefusalText(connectedServerErrorCode(err))),
  })
  // Connect again starts on the server step: the address is known.
  useEffect(() => {
    if (initialUrl) probe.mutate(initialUrl)
    // Once, for the address the dialog opened with.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const done = (row: ConnectedServer) => {
    setConnected(row)
    void queryClient.invalidateQueries({ queryKey: CONNECTED_SERVERS_KEY })
    // In place, the page lists the new server with its harness sign-ins at once.
    if (inline) onClose()
  }

  // While the person signs in in the other tab, ask how the connect ended.
  const polling = !!flow && !flow.pasteCode && connectedName === null
  const status = useQuery({
    queryKey: ['connected-servers', 'connect', flow?.state ?? ''],
    queryFn: () => api.connectedServerConnectStatus(flow!.state),
    enabled: polling,
    refetchInterval: query => (query.state.data && query.state.data.status !== 'pending' ? false : CONNECT_STATUS_POLL_MS),
  })
  const outcome = status.data
  useEffect(() => {
    if (!polling || !outcome) return
    if (outcome.status === 'connected') done(outcome.server)
    else if (outcome.status === 'failed') setError(connectedServerRefusalText(outcome.code, outcome.error))
    else if (outcome.status === 'expired') setError(connectedServerRefusalText('FLOW_EXPIRED'))
    // done() only writes state and the query cache.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [outcome, polling])

  const [signingIn, setSigningIn] = useState(false)
  const signIn = () => {
    if (!server) return
    setError(null)
    setSigningIn(true)
    void openInNewTab(async () => {
      const started = await api.connectedServerConnect(server.url, connectOrigin())
      setFlow({ state: started.state, pasteCode: started.pasteCode })
      setCode('')
      return started.authorizeUrl
    }).then(res => {
      setSigningIn(false)
      if (!res.ok) setError(connectedServerRefusalText(res.error))
    })
  }

  const finish = useMutation({
    mutationFn: () => api.connectedServerConnectFinish(flow!.state, code.trim()),
    onMutate: () => setError(null),
    onSuccess: res => done(res.server),
    onError: err => {
      const failed = connectedServerErrorCode(err)
      setError(connectedServerRefusalText(failed))
      // The flow is spent by any finish; a new code needs a new sign-in.
      setFlow(null)
    },
  })

  const step: 'address' | 'server' | 'waiting' | 'done' =
    connectedName !== null ? 'done' : flow ? 'waiting' : server ? 'server' : 'address'
  const back = () => {
    setError(null)
    if (step === 'waiting') setFlow(null)
    else { setServer(null); setFlow(null) }
  }
  // No <form>: in place, these steps render inside the settings page's own form,
  // and a nested form's submit would navigate the whole app. Enter submits instead.
  const submitAddress = () => {
    if (url.trim() && !probe.isPending) probe.mutate(url.trim())
  }
  const submitCode = () => {
    if (code.trim() && flow && !finish.isPending) finish.mutate()
  }
  const onEnter = (submit: () => void) => (e: KeyboardEvent<HTMLInputElement>) => {
    // claimEnter cancels the key it is given, so only Enter may reach it: any
    // other key would never type.
    if (e.key === 'Enter' && ime.claimEnter(e)) submit()
  }
  const busy = probe.isPending || finish.isPending || signingIn

  const footer = (
        // Three buttons do not fit a phone's dialog in one row: Back keeps its
        // name for a screen reader but shows only its arrow there, the labels
        // never break inside a button, and a row still too long (a longer
        // language) wraps the actions under Back instead of running past the edge.
        <div className="flex w-full flex-wrap items-center justify-between gap-2 [&_button]:whitespace-nowrap" data-testid="connected-server-connect-footer">
          {step === 'server' || step === 'waiting' ? (
            <Btn onClick={back} disabled={busy}>
              <ArrowLeft className="lucide-inline" aria-hidden /> <span className="sr-only sm:not-sr-only">{t('app.nav_back')}</span>
            </Btn>
          ) : <span />}
          <div className="ml-auto flex items-center gap-2">
            {step !== 'done' && !hideCancel && <Btn onClick={onClose}>{t('components.connectedServers.cancel')}</Btn>}
            {/* The step's one primary action sits on the right, as in every dashboard dialog. */}
            {step === 'address' && (
              <Btn primary onClick={submitAddress} busy={probe.isPending} disabled={!url.trim() || probe.isPending} data-testid="connected-server-continue">
                {t('components.connectedServers.continue')}
              </Btn>
            )}
            {step === 'server' && (
              // Focus follows the step: the address field it replaced is gone.
              <Btn primary onClick={signIn} busy={signingIn} disabled={signingIn} data-testid="connected-server-sign-in" autoFocus>
                <LogIn className="lucide-inline" /> {t('components.connectedServers.sign_in')} <ExternalLink className="lucide-inline" aria-hidden />
              </Btn>
            )}
            {step === 'waiting' && flow?.pasteCode && (
              <Btn primary onClick={submitCode} busy={finish.isPending} disabled={!code.trim() || finish.isPending} data-testid="connected-server-finish">
                {t('components.connectedServers.connect')}
              </Btn>
            )}
            {step === 'done' && (
              <Btn primary onClick={onClose} data-testid="connected-server-connect-done" autoFocus>{t('components.connectedServers.done')}</Btn>
            )}
          </div>
        </div>
  )
  const body = (
      <div className="space-y-3" data-testid="connected-server-connect" data-step={step}>
        {step === 'address' && (
          <div className="space-y-3">
            <p className="text-[13px] text-muted">{t('components.connectedServers.connect_desc')}</p>
            <div className="space-y-1">
              <label htmlFor={urlId} className="block text-[13px] font-medium text-text">{t('components.connectedServers.address_label')}</label>
              <Input
                id={urlId}
                type="text"
                inputMode="url"
                autoComplete="url"
                autoCapitalize="none"
                spellCheck={false}
                placeholder="https://crews.example.com"
                value={url}
                onChange={e => setUrl(e.target.value)}
                onKeyDown={onEnter(submitAddress)}
                {...ime.bindComposition()}
                data-testid="connected-server-url"
                className="w-full"
                // In place, the form can be on screen when the page opens; focus stays put there.
                autoFocus={!inline}
              />
            </div>
          </div>
        )}

        {server && step !== 'address' && (
          <div className="flex items-center gap-3 rounded-lg border border-border px-3.5 py-3" data-testid="connected-server-identity">
            <ServerMark name={server.productName} size={40} />
            <div className="min-w-0">
              <div className="text-sm font-medium text-text-strong truncate">{server.productName}</div>
              <div className="text-[12px] text-muted truncate">{server.url}</div>
            </div>
          </div>
        )}

        {step === 'server' && (
          <>
            <p className="text-[13px] text-muted">{t('components.connectedServers.sign_in_desc', { name: server!.productName })}</p>
            {/* Data that may leave the machine: said before the person signs in. */}
            <p className="text-[13px] text-muted" data-testid="connected-server-share-notice">{t('components.connectedServers.share_notice', { name: server!.productName })}</p>
            {expectsPastedCode() && (
              <p className="text-[12px] text-muted" data-testid="connected-server-paste-hint">{t('components.connectedServers.paste_hint')}</p>
            )}
          </>
        )}

        {step === 'waiting' && flow && !flow.pasteCode && (
          <StatusNotice tone="info" testId="connected-server-waiting" message={t('components.connectedServers.waiting')} />
        )}

        {step === 'waiting' && flow?.pasteCode && (
          <div className="space-y-3">
            <p className="text-[13px] text-muted">{t('components.connectedServers.paste_desc')}</p>
            <div className="space-y-1">
              <label htmlFor={codeId} className="block text-[13px] font-medium text-text">{t('components.connectedServers.code_label')}</label>
              <Input
                id={codeId}
                autoComplete="one-time-code"
                autoCapitalize="characters"
                spellCheck={false}
                value={code}
                onChange={e => setCode(e.target.value)}
                onKeyDown={onEnter(submitCode)}
                {...ime.bindComposition()}
                data-testid="connected-server-code"
                className="w-full font-mono tracking-wider"
                autoFocus
              />
            </div>
          </div>
        )}

        {step === 'done' && (
          <StatusNotice tone="ok" testId="connected-server-connected" message={t('components.connectedServers.connected', { name: connectedName })} />
        )}
        {/* Last step: whether your agent sign-ins are shared with it, one switch. */}
        {step === 'done' && connected && <ConnectedServerHarnessSignIns serverId={connected.id} serverName={connected.name} />}

        {/* No hand-off: the typed address or code is an unsaved draft the hand-off would leave. */}
        {error && <ErrorNotice variant="inline" message={error} testId="connected-server-connect-error" />}
      </div>
  )
  if (inline) {
    return (
      <section className="space-y-3" aria-label={t('components.connectedServers.connect_title')} data-testid="connected-server-connect-inline">
        {body}
        {footer}
      </section>
    )
  }
  return (
    <Modal
      deferInitialFocus
      open
      onClose={onClose}
      title={t('components.connectedServers.connect_title')}
      maxWidth={480}
      // The address and the code are typed values; a stray click must not drop them.
      guardAccidentalDismiss={step !== 'done'}
      footer={footer}
    >
      {body}
    </Modal>
  )
}
