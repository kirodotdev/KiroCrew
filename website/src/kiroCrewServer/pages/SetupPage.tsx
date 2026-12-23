/**
 * First boot: a server with no administrator asks for one. The setup code the
 * server printed at start is asked for when the server requires it (a server
 * reachable beyond loopback).
 */
import { useState, type FormEvent } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { useNavigate } from 'react-router-dom'
import { ArrowRight } from 'lucide-react'
import { LookingGhost } from '../../assets/onboarding/LookingGhost'
import { Btn, FormSkeleton, Input } from '../../components/ui'
import ErrorNotice from '../../components/ErrorNotice'
import { i18nT } from '../../i18n/t'
import { safeSetItem } from '../../utils/safeStorage'
import { portalApi } from '../api'
import { QK, errorText } from '../queries'
import { HOME } from '../routes'
import { GateField, GateHeading, GateShell } from './GateShell'

/** Set when this browser created the first administrator; the Crews page celebrates once. */
export const FIRST_RUN_KEY = 'pcs-first-run'

export function SetupPage() {
  const client = useQueryClient()
  const navigate = useNavigate()
  const state = useQuery({ queryKey: QK.setup, queryFn: portalApi.setupState })
  const [form, setForm] = useState({ code: '', name: '', email: '', username: '', password: '', confirm: '' })
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const min = state.data?.password_min_length ?? 12
  const set = (k: keyof typeof form) => (e: { target: { value: string } }) => setForm(f => ({ ...f, [k]: e.target.value }))
  const mismatch = form.confirm !== '' && form.confirm !== form.password
  const short = form.password !== '' && form.password.length < min

  const submit = async (e: FormEvent) => {
    e.preventDefault()
    setBusy(true)
    setError('')
    try {
      const me = await portalApi.completeSetup({
        code: state.data?.code_required ? form.code.trim() : undefined,
        username: form.username.trim(),
        name: form.name.trim() || undefined,
        email: form.email.trim() || undefined,
        password: form.password,
      })
      safeSetItem(FIRST_RUN_KEY, '1')
      client.setQueryData(QK.me, me)
      await client.invalidateQueries({ queryKey: QK.info })
      navigate(HOME, { replace: true })
    } catch (err) {
      setError(errorText(err, i18nT('kiroCrewServer.setup.failed')))
    } finally {
      setBusy(false)
    }
  }

  return (
    <GateShell
      testId="portal-setup"
      aside={{
        ariaLabel: i18nT('kiroCrewServer.setup.aria'),
        panelHeadline: i18nT('kiroCrewServer.setup.panel_headline'),
        panelBody: i18nT('kiroCrewServer.setup.panel_body'),
        panelFootnote: i18nT('kiroCrewServer.setup.panel_footnote'),
      }}
    >
      <GateHeading
        mark={<LookingGhost size={64} />}
        eyebrow={i18nT('kiroCrewServer.setup.eyebrow')}
        title={i18nT('kiroCrewServer.setup.title')}
        hint={i18nT('kiroCrewServer.setup.hint')}
      />
      {/* No hand-off: nobody is signed in yet, so there is no agent to ask. */}
      <ErrorNotice message={state.isError ? errorText(state.error, i18nT('kiroCrewServer.setup.load_failed')) : error} className="mb-4" noHandoffReason="first boot: no agent session exists yet" />
      {state.isPending ? <FormSkeleton rows={['field', 'field', 'field', 'field']} /> : (
        <form className="flex flex-col gap-3" onSubmit={e => { void submit(e) }} data-testid="setup-form">
          {state.data?.code_required && (
            <GateField label={i18nT('kiroCrewServer.setup.code')} hint={i18nT('kiroCrewServer.setup.code_hint')}>
              <Input value={form.code} onChange={set('code')} autoComplete="one-time-code" className="font-mono" required />
            </GateField>
          )}
          <div className="grid gap-3 sm:grid-cols-2">
            <GateField label={i18nT('kiroCrewServer.setup.name')}>
              <Input value={form.name} onChange={set('name')} autoComplete="name" />
            </GateField>
            <GateField label={i18nT('kiroCrewServer.setup.email')}>
              <Input type="email" value={form.email} onChange={set('email')} autoComplete="email" />
            </GateField>
          </div>
          <GateField label={i18nT('kiroCrewServer.setup.username')}>
            <Input value={form.username} onChange={set('username')} autoComplete="username" required />
          </GateField>
          <GateField label={i18nT('kiroCrewServer.setup.password')} hint={short ? i18nT('kiroCrewServer.setup.password_short', { n: min }) : undefined}>
            <Input type="password" value={form.password} onChange={set('password')} autoComplete="new-password" required />
          </GateField>
          <GateField label={i18nT('kiroCrewServer.setup.confirm')} hint={mismatch ? i18nT('kiroCrewServer.setup.mismatch') : undefined}>
            <Input type="password" value={form.confirm} onChange={set('confirm')} autoComplete="new-password" required />
          </GateField>
          <Btn
            type="submit"
            primary
            busy={busy}
            disabled={busy || !form.username.trim() || short || mismatch || !form.confirm || (state.data?.code_required && !form.code.trim())}
            className="mt-2 w-full justify-center !py-2.5"
          >
            {i18nT('kiroCrewServer.setup.create')}
            <ArrowRight className="lucide-inline" aria-hidden="true" />
          </Btn>
        </form>
      )}
    </GateShell>
  )
}
