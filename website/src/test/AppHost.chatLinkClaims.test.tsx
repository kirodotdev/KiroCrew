/**
 * Where chat-link claims are wired: which AppHost mounts may claim (only the
 * routed page while it is on screen), and the hover card layer's bridge asking
 * them. The app bundle is a stand-in that reports what `useClaimChatLinks`
 * answered; the bridge is a stand-in that records the claim it was handed.
 */
import { describe, expect, it, vi } from 'vitest'
import { screen } from '@testing-library/react'
import type { ReactNode } from 'react'

import { renderWithProviders } from './helpers'
import type { AppHostProps } from '../components/AppHost'

vi.mock('../app-sdk/shared-modules', () => ({}))
vi.mock('../app-sdk', () => ({
  AppApiProvider: (props: { children: ReactNode }) => <>{props.children}</>,
}))
vi.mock('../components/appBundleImport', async () => {
  const { useClaimChatLinks } = await import('../app-sdk/chatLinkClaims')
  function Probe() {
    const on = useClaimChatLinks(() => true)
    return <span data-testid="probe">{on ? 'claiming' : 'not claiming'}</span>
  }
  return { importAppBundle: () => Promise.resolve({ default: Probe }) }
})

const bridge = vi.hoisted(() => ({ claims: [] as unknown[] }))
vi.mock('../api/client', () => ({ api: { listApps: () => Promise.resolve([]) } }))
vi.mock('../hooks/useFrameLinkBridge', () => ({
  useFrameLinkBridge: (...args: unknown[]) => {
    bridge.claims.push(args[6])
    return null
  },
}))

import AppHost from '../components/AppHost'
import LinkPreviewLayer from '../linkPreview/LinkPreviewLayer'
import { claimChatLink } from '../app-sdk/chatLinkClaims'

const app: AppHostProps['app'] = {
  name: 'chat-wall',
  displayName: 'Chat Wall',
  version: '1.0.0',
  enabled: true,
  manifest: { version: '1.0.0', ui: { entry: 'index.js' }, permissions: {} },
}

// The probe renders through AppHost's React.lazy (LazyApp) under its Suspense
// boundary, so the find waits for that lazy bundle to load and commit.
const LAZY_APP_TIMEOUT_MS = 5000

async function probe(): Promise<string | null> {
  return (await screen.findByTestId('probe', undefined, { timeout: LAZY_APP_TIMEOUT_MS })).textContent
}

describe('AppHost and chat-link claims', () => {
  it('lets the routed page on screen claim', async () => {
    renderWithProviders(<AppHost app={app} sessionKey="dashboard:ui" />)
    expect(await probe()).toBe('claiming')
  })

  it('refuses a routed page while it is hidden', async () => {
    renderWithProviders(<AppHost app={app} sessionKey="dashboard:ui" active={false} suppressReload />)
    expect(await probe()).toBe('not claiming')
  })

  it('refuses a mount with its own entry: a side-panel tab, a startup module, a desktop window', async () => {
    renderWithProviders(<AppHost app={app} entry="panel.js" sessionKey="dashboard:chat-1-2" />)
    expect(await probe()).toBe('not claiming')
  })
})

describe('the hover card layer', () => {
  it('passes claimChatLink as its link bridge claim', () => {
    renderWithProviders(<LinkPreviewLayer />)
    expect(bridge.claims.length).toBeGreaterThan(0)
    expect(bridge.claims.every((claim) => claim === claimChatLink)).toBe(true)
  })
})
