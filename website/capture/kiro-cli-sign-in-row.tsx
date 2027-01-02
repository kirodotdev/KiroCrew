/**
 * Evidence: the chat's kiro-cli sign-in row before and after a Check sign-in again
 * that finds kiro-cli signed in, with every API answered locally.
 *
 * - ?scene=before   the row as the failed turn left it: the commands and Check sign-in again
 * - ?scene=after    the same row once Check sign-in again (pressed on load) reads signed in
 * ?theme=dark|light  ?lang=en|de
 */
import { useEffect } from 'react'
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { store } from '../src/store'
import { api } from '../src/api/client'
import { initI18n } from '../src/i18n/all'
import { i18nT } from '../src/i18n/t'
import KiroCliSignInRow from '../src/pages/chat/KiroCliSignInRow'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const mode = params.get('theme') === 'light' ? 'light' : 'dark'
const scene = params.get('scene') || 'after'
document.documentElement.setAttribute('data-theme', mode === 'light' ? 'kiro-light' : 'kiro-dark')
initI18n(params.get('lang') === 'de' ? 'de' : 'en')

const status = (authenticated: boolean) => ({
  platform: 'Linux',
  installed: true,
  authenticated,
  login_command: 'kiro-cli login',
  sso_login_command: 'kiro-cli login --use-device-flow --license pro',
  bundled_cli: false,
})
const loose = api as unknown as Record<string, unknown>
// The boot read says signed out; the explicit probe a press makes says signed in.
loose.kiroPrerequisite = async (refresh?: unknown) => status(refresh === 'explicit')
loose.viewerOwnerOk = async () => true
// The row's Kiro Crew sign-in opens the real dialog: its status and login calls are
// answered here too, so pressing through it never starts a login on a gateway.
const session = {
  login_id: 'capture-login-1',
  user_code: 'KWXR-VBTM',
  verification_uri_complete: 'about:blank',
  auth_url: 'about:blank',
  port: 3128,
  expires_at: new Date(Date.now() + 5 * 60_000).toISOString(),
}
loose.kasLoginStatus = async () => ({ authenticated: false, provider: null, identity: null, transport: 'device' })
loose.kasLoginBeginDevice = async () => session
loose.kasLoginBeginLoopback = async () => session
loose.kasLoginPoll = async () => ({ status: 'pending' })
loose.kasLoginCancel = async () => ({ ok: true })
window.open = () => null

const WIRE = "KAS runs through kiro-cli's relay. Not signed in to Kiro."

function PressCheckOnLoad() {
  useEffect(() => {
    if (scene !== 'after') return
    const timer = setInterval(() => {
      const label = i18nT('components.kiroPrerequisiteGate.check_sign_in_again')
      const button = [...document.querySelectorAll<HTMLButtonElement>('[data-kiro-cli-sign-in] button:not([disabled])')]
        .find(b => b.textContent?.includes(label))
      if (!button) return
      clearInterval(timer)
      button.click()
    }, 50)
    return () => clearInterval(timer)
  }, [])
  return null
}

const qc = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })

createRoot(document.getElementById('root')!).render(
  <MemoryRouter>
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <div data-capture-root className="bg-bg text-text p-4" style={{ width: 760 }}>
          <KiroCliSignInRow fallback={WIRE} crewSignIn />
          <PressCheckOnLoad />
        </div>
      </Provider>
    </QueryClientProvider>
  </MemoryRouter>,
)
