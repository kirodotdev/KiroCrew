/**
 * The loopback sign-in screen in an offline embedded pane: opening the issuer's
 * page needs no crew request, so Open again and the shown address stay live
 * while the controls that need the gateway are held.
 */
import { describe, it, expect, vi } from 'vitest'
import { act, fireEvent, screen } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import { sseConnected, sseDisconnected } from '../store/dashboardSlice'
import { OfflineWatcher } from '../components/OfflineReading'
import { OfflineInert } from '../components/OfflineInert'

vi.mock('../lib/embedded', () => ({ isEmbeddedPane: vi.fn(() => true) }))
const openAuthTab = vi.hoisted(() => vi.fn())
vi.mock('../hooks/useKasLogin', async importOriginal => ({ ...await importOriginal<typeof import('../hooks/useKasLogin')>(), openAuthTab }))

import { LoopbackWaiting } from '../components/KasLoginGate'
import type { KasLoginLoopbackSession } from '../api/client'

const session = { login_id: 'l-1', auth_url: 'https://issuer.example/authorize?x=1', port: 49152 } as unknown as KasLoginLoopbackSession

describe('LoopbackWaiting offline', () => {
  it('opens the issuer page again while the pane is offline', () => {
    const { store } = renderWithProviders(
      <><OfflineWatcher /><OfflineInert>
        <LoopbackWaiting session={session} provider={'builder_id' as never} busy={false} notice="" onUseCode={vi.fn()} onStartOver={vi.fn()} onCancel={vi.fn()} />
      </OfflineInert></>,
    )
    act(() => { store.dispatch(sseConnected()); store.dispatch(sseDisconnected()) })
    const link = screen.getByTestId('kas-login-auth-url')
    expect(link.closest('[data-offline-local]')).not.toBeNull()
    const openAgain = screen.getAllByRole('button').find(b => b.hasAttribute('data-offline-local') && b.textContent?.trim())
    expect(openAgain).toBeDefined()
    fireEvent.click(openAgain!)
    expect(openAuthTab).toHaveBeenCalledWith(session.auth_url)
  })
})
