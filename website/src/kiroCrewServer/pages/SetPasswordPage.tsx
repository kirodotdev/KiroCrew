/**
 * The page a set-password link opens: an administrator created a local account
 * (or reset one) and handed the person this one-time link.
 */
import { useState, type FormEvent } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useLocation, useNavigate } from 'react-router-dom'
import { ArrowRight, KeyRound } from 'lucide-react'
import { LookingGhost } from '../../assets/onboarding/LookingGhost'
import { Btn, FormSkeleton, Input } from '../../components/ui'
import ErrorNotice from '../../components/ErrorNotice'
import { i18nT } from '../../i18n/t'
import { portalApi } from '../api'
import { QK, errorText } from '../queries'
import { HOME, ROUTES } from '../routes'
import { GateField, GateHeading, GateShell } from './GateShell'

export function SetPasswordPage({ minLength = 12 }: { minLength?: number }) {
  // In the fragment, so the server's and a proxy's logs never hold it.
  const { hash } = useLocation()
  const token = new URLSearchParams(hash.slice(1)).get('token') ?? ''
  const client = useQueryClient()
  const navigate = useNavigate()
  const account = useQuery({
    queryKey: ['pcs', 'password-link', token],
    queryFn: () => portalApi.passwordLink(token),
    enabled: !!token,
    retry: false,
  })
  const [password, setPassword] = useState('')
  const [confirm, setConfirm] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const short = password !== '' && password.length < minLength
  const mismatch = confirm !== '' && confirm !== password

  const submit = async (e: FormEvent) => {
    e.preventDefault()
    setBusy(true)
    setError('')
    try {
      const me = await portalApi.setPassword(token, password)
      client.setQueryData(QK.me, me)
      navigate(HOME, { replace: true })
    } catch (err) {
      setError(errorText(err, i18nT('kiroCrewServer.setPassword.failed')))
    } finally {
      setBusy(false)
    }
  }

  const expired = !token || account.isError
  return (
    <GateShell
      testId="portal-set-password"
      aside={{
        ariaLabel: i18nT('kiroCrewServer.setPassword.aria'),
        panelHeadline: i18nT('kiroCrewServer.setPassword.panel_headline'),
        panelBody: i18nT('kiroCrewServer.setPassword.panel_body'),
        panelFootnote: '',
      }}
    >
      <GateHeading
        mark={<LookingGhost size={64} />}
        eyebrow={i18nT('kiroCrewServer.setPassword.eyebrow')}
        title={account.data ? i18nT('kiroCrewServer.setPassword.title_named', { name: account.data.name || account.data.username }) : i18nT('kiroCrewServer.setPassword.title')}
        hint={account.data?.email || undefined}
      />
      {/* No hand-off: nobody is signed in yet, so there is no agent to ask. */}
      <ErrorNotice
        message={expired ? (account.isError ? errorText(account.error, i18nT('kiroCrewServer.setPassword.expired')) : i18nT('kiroCrewServer.setPassword.expired')) : error}
        className="mb-4"
        noHandoffReason="signed out: no agent session exists yet"
      />
      {expired ? (
        <Btn onClick={() => navigate(ROUTES.signIn, { replace: true })} className="w-full justify-center">
          {i18nT('kiroCrewServer.setPassword.to_sign_in')}
        </Btn>
      ) : account.isPending ? <FormSkeleton rows={['field', 'field']} /> : (
        <form className="flex flex-col gap-3" onSubmit={e => { void submit(e) }} data-testid="set-password-form">
          <GateField label={i18nT('kiroCrewServer.setPassword.password')} hint={short ? i18nT('kiroCrewServer.setup.password_short', { n: minLength }) : undefined}>
            <Input type="password" autoComplete="new-password" value={password} onChange={e => setPassword(e.target.value)} required />
          </GateField>
          <GateField label={i18nT('kiroCrewServer.setup.confirm')} hint={mismatch ? i18nT('kiroCrewServer.setup.mismatch') : undefined}>
            <Input type="password" autoComplete="new-password" value={confirm} onChange={e => setConfirm(e.target.value)} required />
          </GateField>
          <Btn type="submit" primary busy={busy} disabled={busy || !password || short || mismatch || !confirm} className="mt-2 w-full justify-center !py-2.5">
            <KeyRound className="lucide-inline" aria-hidden="true" />
            {i18nT('kiroCrewServer.setPassword.save')}
            <ArrowRight className="lucide-inline" aria-hidden="true" />
          </Btn>
        </form>
      )}
    </GateShell>
  )
}
