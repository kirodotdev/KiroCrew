/**
 * Settings > Agent Harness: a harness's account sign-in for Kiro Crew Servers.
 *
 * A chat on a Kiro Crew Server's runner signs its harness in with what
 * the person keeps on that server. Claude Code can sign such a machine in with
 * the person's own Claude account instead of an API key: the gateway runs
 * `claude setup-token` on this computer, which opens the account's sign-in page
 * here, and keeps the token it prints in Secrets
 * (`handlers/harness_remote_login.py`). A Kiro Crew Server's *Enable* then sends it
 * to that server; this computer's own chats keep their own sign-in.
 *
 * Shown for a harness the gateway lists, and only while Kiro Crew Server is
 * on (the routes answer the connected-servers gate, so a build without it hides
 * the card). Inline, never a modal: the address, the code field and the result
 * all sit in the card.
 */
import { useState, type FormEvent } from 'react'
import { useTranslation } from 'react-i18next'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Cloud, ExternalLink, LogIn, Trash2 } from 'lucide-react'
import { api, type HarnessRemoteLogin } from '../../api/client'
import { acpBackendName } from '../../api/acpBackend'
import ErrorNotice from '../../components/ErrorNotice'
import { Badge, Btn, Input } from '../../components/ui'
import { CONNECTED_SERVERS_KEY, connectedServerErrorCode, connectedServerRefusalText, useConnectedServers } from '../../hooks/useConnectedServers'

export const REMOTE_LOGINS_KEY = ['harness-remote-login'] as const
/** One sign-in's poll: its own key, so refreshing the status above never refetches it. */
const pollKey = (harness: string, id: string | undefined) => ['harness-remote-login-poll', harness, id] as const
/** How often an open sign-in asks whether the browser finished it. */
export const REMOTE_LOGIN_POLL_MS = 1_500

/** *onSignedIn* runs once a sign-in this card started finishes, after the token
 *  is kept: a signed-out chat's card shares it with its server from there.
 *  *reauth* is that card's form: a kept token is the one that stopped working (there
 *  may be none), so it shows the sign-in alone, with no heading, state badge or Remove. */
export function RemoteSignInCard({ harness, onSignedIn, reauth = false }: { harness: string; onSignedIn?: () => void; reauth?: boolean }) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const servers = useConnectedServers()
  const hidden = servers.hidden || servers.loading
  const status = useQuery({
    queryKey: REMOTE_LOGINS_KEY,
    queryFn: () => api.harnessRemoteLogins(),
    enabled: !hidden,
    retry: false,
  })
  // The sign-in this card started; the poll below answers where it is now.
  const [login, setLogin] = useState<HarnessRemoteLogin | null>(null)
  const [code, setCode] = useState('')
  const settled = () => {
    void queryClient.invalidateQueries({ queryKey: REMOTE_LOGINS_KEY, exact: true })
    // A Kiro Crew Server's rows read what this computer keeps.
    void queryClient.invalidateQueries({ queryKey: CONNECTED_SERVERS_KEY })
  }
  const isOpen = (l: HarnessRemoteLogin | null | undefined) => !!l && (l.state === 'starting' || l.state === 'waiting')
  const poll = useQuery({
    queryKey: pollKey(harness, login?.id),
    queryFn: async () => {
      const read = (await api.harnessRemoteLoginRead(harness, login!.id)).login
      if (read.state === 'done') { settled(); onSignedIn?.() }
      return read
    },
    enabled: isOpen(login),
    refetchInterval: q => (isOpen(q.state.data) ? REMOTE_LOGIN_POLL_MS : false),
    gcTime: 0,
  })
  const current = poll.data && poll.data.id === login?.id ? poll.data : login
  const open = isOpen(current) ? current : null
  const start = useMutation({
    mutationFn: () => api.harnessRemoteLoginStart(harness),
    onSuccess: r => { setCode(''); setLogin(r.login) },
  })
  const send = useMutation({
    mutationFn: () => api.harnessRemoteLoginCode(harness, open!.id, code.trim()),
    onSuccess: () => setCode(''),
  })
  const cancel = useMutation({
    mutationFn: () => api.harnessRemoteLoginCancel(harness, open!.id),
    onSettled: () => setLogin(null),
  })
  const forget = useMutation({
    mutationFn: () => api.harnessRemoteLoginForget(harness),
    onSuccess: () => { setLogin(null); settled() },
  })

  const entry = status.data?.harnesses[harness]
  if (hidden || !entry) return null
  const name = acpBackendName({ id: harness })
  const title = t('pages.developer.remoteSignIn.title')
  const failed = start.error ?? send.error ?? forget.error
  const submit = (e: FormEvent) => {
    e.preventDefault()
    if (code.trim()) send.mutate()
  }
  return (
    <section aria-label={title} className={reauth ? undefined : 'border-t border-border pt-3'} data-testid="remote-sign-in-card" data-harness={harness}>
      {!reauth && <h3 className="mb-1 flex items-center gap-1.5 text-[13px] font-semibold text-text-strong">
        <Cloud className="lucide-inline" aria-hidden="true" />
        {title}
      </h3>}
      <div className="flex flex-wrap items-center gap-2">
        {reauth ? null : entry.signedIn ? (
          <Badge variant="ok" className="text-[12px] px-1.5 py-0" data-testid="remote-sign-in-kept">{t('pages.developer.remoteSignIn.signed_in')}</Badge>
        ) : (
          <Badge variant="muted" className="text-[12px] px-1.5 py-0" data-testid="remote-sign-in-missing">{t('pages.developer.remoteSignIn.not_signed_in')}</Badge>
        )}
        <div className={reauth ? 'flex items-center gap-2' : 'flex items-center gap-2 ml-auto'}>
          {!open && (
            <Btn onClick={() => start.mutate()} busy={start.isPending} disabled={forget.isPending} data-testid="remote-sign-in-start">
              <LogIn className="lucide-inline" /> {entry.signedIn ? t('pages.developer.remoteSignIn.sign_in_again') : t('pages.developer.remoteSignIn.sign_in', { name })}
            </Btn>
          )}
          {entry.signedIn && !open && !reauth && (
            <Btn onClick={() => forget.mutate()} busy={forget.isPending} disabled={start.isPending} aria-label={t('pages.developer.remoteSignIn.remove_label', { name })} data-testid="remote-sign-in-remove">
              <Trash2 className="lucide-inline" /> {t('pages.developer.remoteSignIn.remove')}
            </Btn>
          )}
        </div>
      </div>
      {open && (
        <form onSubmit={submit} className="mt-2 space-y-2" data-testid="remote-sign-in-open">
          {open.url && (
            <a href={open.url} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 text-[13px] text-accent underline" data-testid="remote-sign-in-url">
              <ExternalLink className="lucide-inline" aria-hidden="true" /> {t('pages.developer.remoteSignIn.open_page')}
            </a>
          )}
          <label className="block text-[12px] text-muted">
            {t('pages.developer.remoteSignIn.code_label')}
            <Input
              autoComplete="off"
              spellCheck={false}
              value={code}
              onChange={e => setCode(e.target.value)}
              className="mt-1 block w-full max-w-md"
              data-testid="remote-sign-in-code"
            />
          </label>
          <div className="flex justify-end gap-2">
            <Btn type="button" onClick={() => cancel.mutate()} busy={cancel.isPending} data-testid="remote-sign-in-cancel">{t('pages.developer.remoteSignIn.cancel')}</Btn>
            <Btn primary type="submit" busy={send.isPending} disabled={!code.trim()} data-testid="remote-sign-in-send">{t('pages.developer.remoteSignIn.send_code')}</Btn>
          </div>
        </form>
      )}
      {current?.state === 'failed' && current.error && (
        <ErrorNotice variant="inline" message={current.error} testId="remote-sign-in-failed" />
      )}
      {/* No hand-off: the code field may hold an unsent code. */}
      {failed && <ErrorNotice variant="inline" message={connectedServerRefusalText(connectedServerErrorCode(failed))} testId="remote-sign-in-error" />}
    </section>
  )
}
