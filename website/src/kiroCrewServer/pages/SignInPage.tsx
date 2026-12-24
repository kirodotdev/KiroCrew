/**
 * Sign in: the organization's single sign-on providers, a local account's
 * password, and (on a loopback development server only) the dev sign-in.
 */
import { useState, type FormEvent } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { useLocation } from 'react-router-dom'
import { ArrowRight, FlaskConical, LogIn } from 'lucide-react'
import { LookingGhost } from '../../assets/onboarding/LookingGhost'
import { Btn, Input } from '../../components/ui'
import ErrorNotice from '../../components/ErrorNotice'
import StatusNotice from '../../components/StatusNotice'
import { i18nT } from '../../i18n/t'
import { portalApi } from '../api'
import { QK, errorText } from '../queries'
import { HOME, ROUTES } from '../routes'
import type { ServerInfo } from '../types'
import { GateField, GateHeading, GateShell } from './GateShell'

/** Where to land after signing in: the address that asked, never a gate screen. */
export function nextPath(pathname: string, search: string): string {
  const gates: string[] = [ROUTES.signIn, ROUTES.setup, ROUTES.setPassword]
  if (pathname === '/' || gates.some(g => pathname.startsWith(g))) return HOME
  return `${pathname}${search}`
}

function hostOf(url: string): string {
  try { return new URL(url).host } catch { return '' }
}

export function SignInPage({ info }: { info: ServerInfo }) {
  const client = useQueryClient()
  const { pathname, search } = useLocation()
  const next = nextPath(pathname, search)
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [devEmail, setDevEmail] = useState('')
  const [devName, setDevName] = useState('')
  const [busy, setBusy] = useState<'' | 'password' | 'dev'>('')
  // The dev sign-in folds behind one row when another way in exists, so the
  // real sign-in fits the panel without scrolling past a dashed box.
  const [devOpen, setDevOpen] = useState(info.providers.length === 0 && !info.local_login)
  const [error, setError] = useState('')
  const host = hostOf(info.public_url)
  const noWay = info.providers.length === 0 && !info.local_login && !info.dev_login

  const passwordSignIn = async (e: FormEvent) => {
    e.preventDefault()
    setBusy('password')
    setError('')
    try {
      const me = await portalApi.passwordLogin(username.trim(), password, next)
      client.setQueryData(QK.me, me)
    } catch (err) {
      setError(errorText(err, i18nT('kiroCrewServer.signIn.password_failed')))
    } finally {
      setBusy('')
    }
  }
  const devSignIn = async (e: FormEvent) => {
    e.preventDefault()
    setBusy('dev')
    setError('')
    try {
      await portalApi.devLogin(devEmail.trim(), devName.trim())
      await client.invalidateQueries({ queryKey: QK.me })
    } catch (err) {
      setError(errorText(err, i18nT('kiroCrewServer.signIn.dev_failed')))
    } finally {
      setBusy('')
    }
  }

  return (
    <GateShell
      testId="portal-sign-in"
      aside={{
        ariaLabel: i18nT('kiroCrewServer.signIn.aria'),
        panelHeadline: i18nT('kiroCrewServer.signIn.panel_headline'),
        panelBody: i18nT('kiroCrewServer.signIn.panel_body'),
        panelFootnote: host,
      }}
    >
      <GateHeading
        mark={<LookingGhost size={64} />}
        eyebrow={i18nT('kiroCrewServer.signIn.eyebrow')}
        title={i18nT('kiroCrewServer.signIn.title')}
        hint={i18nT('kiroCrewServer.signIn.hint')}
      />
      {/* No hand-off: the person is not signed in, so there is no agent to ask. */}
      <ErrorNotice message={error} className="mb-4" noHandoffReason="signed out: no agent session exists yet" />
      {noWay && <StatusNotice message={i18nT('kiroCrewServer.signIn.no_methods')} className="mb-4" />}
      {info.providers.length > 0 && (
        <div className="flex flex-col gap-2" data-testid="sign-in-providers">
          {info.providers.map((p, i) => (
            <Btn
              key={p.id}
              primary={i === 0}
              className="w-full justify-center !py-2.5"
              onClick={() => window.location.assign(portalApi.loginUrl(p.id, next))}
            >
              <LogIn className="lucide-inline" aria-hidden="true" />
              {i18nT('kiroCrewServer.signIn.continue_with', { name: p.name })}
            </Btn>
          ))}
        </div>
      )}
      {info.local_login && (
        <>
          {info.providers.length > 0 && <Divider label={i18nT('kiroCrewServer.signIn.or_password')} />}
          <form className="flex flex-col gap-3" onSubmit={e => { void passwordSignIn(e) }} data-testid="sign-in-password">
            <GateField label={i18nT('kiroCrewServer.signIn.username')}>
              <Input autoComplete="username" value={username} onChange={e => setUsername(e.target.value)} required />
            </GateField>
            <GateField label={i18nT('kiroCrewServer.signIn.password')}>
              <Input type="password" autoComplete="current-password" value={password} onChange={e => setPassword(e.target.value)} required />
            </GateField>
            <Btn type="submit" primary={info.providers.length === 0} busy={busy === 'password'} disabled={!!busy} className="mt-1 w-full justify-center !py-2.5">
              {i18nT('kiroCrewServer.signIn.sign_in')}
              <ArrowRight className="lucide-inline" aria-hidden="true" />
            </Btn>
          </form>
        </>
      )}
      {info.dev_login && (
        <>
          <Divider label={i18nT('kiroCrewServer.signIn.or_dev')} />
          {!devOpen && (
            <Btn className="w-full justify-center" onClick={() => setDevOpen(true)} aria-expanded={false} data-testid="sign-in-dev-open">
              <FlaskConical className="lucide-inline text-warn" aria-hidden="true" />
              {i18nT('kiroCrewServer.signIn.dev_open')}
            </Btn>
          )}
          {devOpen && (
          <form className="flex flex-col gap-3 rounded-xl border border-dashed border-warn/50 bg-warn/5 p-4" onSubmit={e => { void devSignIn(e) }} data-testid="sign-in-dev">
            <div className="flex items-center gap-2 text-[13px] font-semibold text-text-strong">
              <FlaskConical size={14} className="text-warn" aria-hidden="true" />
              {i18nT('kiroCrewServer.signIn.dev_title')}
            </div>
            <p className="text-[12px] text-muted">{i18nT('kiroCrewServer.signIn.dev_hint')}</p>
            <GateField label={i18nT('kiroCrewServer.signIn.email')}>
              <Input type="email" value={devEmail} onChange={e => setDevEmail(e.target.value)} required />
            </GateField>
            <GateField label={i18nT('kiroCrewServer.signIn.name')}>
              <Input value={devName} onChange={e => setDevName(e.target.value)} />
            </GateField>
            <Btn type="submit" busy={busy === 'dev'} disabled={!!busy} className="w-full justify-center">
              {i18nT('kiroCrewServer.signIn.dev_sign_in')}
            </Btn>
          </form>
          )}
        </>
      )}
    </GateShell>
  )
}

function Divider({ label }: { label: string }) {
  return (
    <div className="my-5 flex items-center gap-3 text-[12px] text-muted" aria-hidden="true">
      <span className="h-px flex-1 bg-border" />
      {label}
      <span className="h-px flex-1 bg-border" />
    </div>
  )
}
