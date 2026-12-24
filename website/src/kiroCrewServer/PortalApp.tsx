/**
 * The portal's top level: who is here decides the screen. A server with no
 * administrator shows first-boot setup; a visitor who is not signed in sees
 * sign-in (a set-password link works without signing in); a member gets the
 * shell and its pages, administrators the admin pages too.
 */
import { useEffect, type ReactNode } from 'react'
import { Navigate, Route, Routes, useLocation } from 'react-router-dom'
import { getProductName } from '../i18n'
import { i18nT } from '../i18n/t'
import { BrandingValueProvider } from '../hooks/useBranding'
import ErrorNotice from '../components/ErrorNotice'
import { Btn } from '../components/ui'
import { portalBranding } from './branding'
import { BootScreen } from './GhostLoader'
import { errorText, useMe, useServerInfo, useSignOutOnUnauthorized } from './queries'
import { HOME, ROUTES } from './routes'
import { PortalShell } from './shell/PortalShell'
import { SignInPage } from './pages/SignInPage'
import { SetupPage } from './pages/SetupPage'
import { SetPasswordPage } from './pages/SetPasswordPage'
import { KeysPage } from './pages/KeysPage'
import { SecretsPage } from './pages/SecretsPage'
import { MembersPage } from './pages/MembersPage'
import { HomePage } from './pages/HomePage'
import { RunnersPage } from './pages/RunnersPage'
import { RunnerPage } from './pages/RunnerPage'
import { MonitoringPage } from './pages/MonitoringPage'
import { AuditPage } from './pages/AuditPage'
import { NotFoundPage } from './pages/NotFoundPage'
import { SettingsPage } from './settings/SettingsPage'
import type { Member } from './types'

function AdminOnly({ member, children }: { member: Member; children: ReactNode }) {
  return member.role === 'admin' ? <>{children}</> : <NotFoundPage />
}

function MemberRoutes({ member }: { member: Member }) {
  return (
    <PortalShell member={member}>
      <Routes>
        <Route path={ROUTES.home} element={<HomePage member={member} />} />
        <Route path={ROUTES.keys} element={<KeysPage />} />
        <Route path={ROUTES.secrets} element={<SecretsPage />} />
        <Route path={ROUTES.members} element={<AdminOnly member={member}><MembersPage self={member} /></AdminOnly>} />
        <Route path={ROUTES.runners} element={<AdminOnly member={member}><RunnersPage /></AdminOnly>} />
        <Route path={`${ROUTES.runners}/:id`} element={<AdminOnly member={member}><RunnerPage /></AdminOnly>} />
        <Route path={ROUTES.monitoring} element={<AdminOnly member={member}><MonitoringPage /></AdminOnly>} />
        <Route path={ROUTES.audit} element={<AdminOnly member={member}><AuditPage /></AdminOnly>} />
        <Route path={`${ROUTES.settings}/*`} element={<AdminOnly member={member}><SettingsPage /></AdminOnly>} />
        {/* Signed in already: the gate screens land on the home page. */}
        <Route path={ROUTES.signIn} element={<Navigate replace to={HOME} />} />
        <Route path={ROUTES.setup} element={<Navigate replace to={HOME} />} />
        <Route path="*" element={<NotFoundPage />} />
      </Routes>
    </PortalShell>
  )
}

function Unreachable({ error, onRetry }: { error: unknown; onRetry: () => void }) {
  return (
    <div className="flex h-dvh items-center justify-center bg-bg p-6" data-testid="portal-unreachable">
      <div className="w-full max-w-md">
        {/* No hand-off: the server that would run the agent is what failed. */}
        <ErrorNotice
          title={i18nT('kiroCrewServer.app.unreachable_title')}
          message={errorText(error, i18nT('kiroCrewServer.app.unreachable_body'))}
          noHandoffReason="the portal's own server did not answer"
          actions={<Btn onClick={onRetry}>{i18nT('kiroCrewServer.common.retry')}</Btn>}
        />
      </div>
    </div>
  )
}

export function PortalApp() {
  useSignOutOnUnauthorized()
  const info = useServerInfo()
  const setupRequired = info.data?.setup_required ?? false
  const me = useMe(info.isSuccess && !setupRequired)
  const { pathname } = useLocation()
  const productName = info.data?.product_name || getProductName()

  useEffect(() => { document.title = productName }, [productName])

  let screen: ReactNode
  if (info.isPending) screen = <BootScreen label={i18nT('kiroCrewServer.app.loading')} />
  else if (info.isError) screen = <Unreachable error={info.error} onRetry={() => { void info.refetch() }} />
  else if (pathname.startsWith(ROUTES.setPassword)) screen = <SetPasswordPage />
  else if (setupRequired) screen = <SetupPage />
  else if (me.isPending) screen = <BootScreen label={i18nT('kiroCrewServer.app.loading')} />
  else if (me.isError) screen = <Unreachable error={me.error} onRetry={() => { void me.refetch() }} />
  else if (!me.data) screen = <SignInPage info={info.data} />
  else screen = <MemberRoutes member={me.data.member} />

  return <BrandingValueProvider value={portalBranding(productName)}>{screen}</BrandingValueProvider>
}
