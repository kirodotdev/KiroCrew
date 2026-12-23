/**
 * Evidence for the signed-out harness row.
 *
 * BEFORE: a Claude Code turn that stopped signed out drew a plain error row,
 * on this machine and on a server's runner alike, and the runner's row pointed
 * at a terminal on this machine.
 *
 * AFTER: the row names the harness (and server). On this machine the card
 * offers Claude Code's own sign-in command with Resume; on a server's runner it
 * says the shared sign-in lapsed, shows the account sign-in inline and shares
 * the result with the server; a harness with no account sign-in gets Share
 * again and the Agent Harness link.
 *
 *   ?theme=dark|light
 */
import { createRoot } from 'react-dom/client'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

import { api } from '../src/api/client'
import { initI18n } from '../src/i18n/all'
import { ErrorCard } from '../src/pages/chat/ErrorCard'
import { harnessSignInOf } from '../src/pages/chat/HarnessSignInAgain'
import '../src/index.css'

const params = new URLSearchParams(location.search)
const theme = params.get('theme') === 'light' ? 'light' : 'dark'
document.documentElement.setAttribute('data-theme', theme === 'light' ? 'kiro-light' : 'kiro-dark')

Object.assign(api, {
  connectedServers: async () => ({ servers: [] }),
  harnessRemoteLogins: async () => ({ harnesses: { claude: { env: 'CLAUDE_CODE_OAUTH_TOKEN', signedIn: true } } }),
  connectedServerSetHarnessSignIn: async (_id: string, harness: string) => ({ harness: { harness, variables: [] } }),
  harnessRemoteLoginStart: async (harness: string) => ({ login: { id: 'L1', harness, state: 'waiting', url: 'https://claude.ai/oauth/authorize?code=true' } }),
  harnessRemoteLoginRead: async (harness: string) => ({ login: { id: 'L1', harness, state: 'waiting', url: 'https://claude.ai/oauth/authorize?code=true' } }),
})

await initI18n(params.get('lang') || 'en')

const LOCAL_TEXT =
  'Claude Code is not signed in. Run `claude` in a terminal on the gateway host and complete its sign-in, then start a new chat.'
const RUNNER_BEFORE =
  'Error: Claude Code is not signed in. Run `claude` in a terminal on the gateway host and complete its sign-in, then start a new chat.'
const RUNNER_AFTER =
  'Claude Code is signed out on Team box: the sign-in this computer shared with Team box has expired or was revoked.'

function Label({ children }: { children: string }) {
  return (
    <div style={{ fontSize: 11, letterSpacing: '0.08em', textTransform: 'uppercase', opacity: 0.55, margin: '18px 0 6px', fontFamily: 'ui-sans-serif, system-ui, sans-serif' }}>
      {children}
    </div>
  )
}

const ep = (name: string, node: JSX.Element) => (
  <div data-episode={name} style={{ display: 'flex', flexDirection: 'column' }}>{node}</div>
)

function Scene() {
  return (
    <div data-capture-root style={{ maxWidth: 760, margin: '0 auto', padding: '20px 24px 28px', background: 'var(--bg)', color: 'var(--text)' }}>
      <Label>BEFORE — this machine: a plain row naming a terminal</Label>
      {ep('before-local', <ErrorCard content={LOCAL_TEXT} meta={{ kind: 'sign_in_required' }} onContinue={() => {}} />)}
      <Label>AFTER — this machine: the harness's own sign-in, then Resume</Label>
      {ep('after-local', <ErrorCard
        content={LOCAL_TEXT}
        meta={{ kind: 'sign_in_required', harness: 'claude', signInCommand: 'claude auth login' }}
        harnessSignIn={harnessSignInOf({ kind: 'sign_in_required', harness: 'claude', signInCommand: 'claude auth login' })!}
        onContinue={() => {}}
      />)}
      <Label>BEFORE — server runner: the same row, pointing at this machine</Label>
      {ep('before-server', <ErrorCard content={RUNNER_BEFORE} meta={{ kind: 'sign_in_required' }} onContinue={() => {}} />)}
      <Label>AFTER — server runner: sign in again inline, shared with the server when it lands</Label>
      {ep('after-server', <ErrorCard
        content={RUNNER_AFTER}
        meta={{ kind: 'sign_in_required', harness: 'claude', server: 'ps-0123456789ab', serverName: 'Team box' }}
        harnessSignIn={harnessSignInOf({ kind: 'sign_in_required', harness: 'claude', server: 'ps-0123456789ab', serverName: 'Team box' })!}
        onContinue={() => {}}
      />)}
      <Label>AFTER — server runner, a key-only harness: Share again and Agent Harness</Label>
      {ep('after-server-key', <ErrorCard
        content={RUNNER_AFTER}
        meta={{ kind: 'sign_in_required', harness: 'codex', server: 'ps-0123456789ab', serverName: 'Team box' }}
        harnessSignIn={harnessSignInOf({ kind: 'sign_in_required', harness: 'codex', server: 'ps-0123456789ab', serverName: 'Team box' })!}
        onContinue={() => {}}
      />)}
    </div>
  )
}

const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
createRoot(document.getElementById('root')!).render(
  <MemoryRouter><QueryClientProvider client={client}><Scene /></QueryClientProvider></MemoryRouter>,
)
