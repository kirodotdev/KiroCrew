/**
 * An embedded pane that drops its socket keeps the Kiro sign-in dialog open, so
 * a device-code login under way survives the reconnect. Its controls are held
 * while offline, and nothing cancels the login.
 */
import { describe, it, expect, vi } from 'vitest'
import { act, fireEvent, screen } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import { sseConnected, sseDisconnected } from '../store/dashboardSlice'
import { KiroSignInDialog } from '../components/KiroSignInDialog'
import { OfflineWatcher } from '../components/OfflineReading'

vi.mock('../lib/embedded', () => ({ isEmbeddedPane: vi.fn(() => true) }))
const cancel = vi.hoisted(() => vi.fn(async () => ({})))
vi.mock('../api/client', async importOriginal => {
  const mod = await importOriginal<typeof import('../api/client')>()
  return { ...mod, api: { ...mod.api, kasLoginCancel: cancel, viewerOwnerOk: vi.fn(async () => true) } }
})

describe('KiroSignInDialog in an offline embedded pane', () => {
  it('stays open across a drop, holds its controls offline and cancels nothing', async () => {
    const onOpenChange = vi.fn()
    const { store } = renderWithProviders(<><OfflineWatcher /><KiroSignInDialog open onOpenChange={onOpenChange} /></>)
    act(() => { store.dispatch(sseConnected()) })
    const dialog = await screen.findByTestId('kiro-sign-in-dialog')
    act(() => { store.dispatch(sseDisconnected()) })
    expect(onOpenChange).not.toHaveBeenCalledWith(false)
    expect(screen.getByTestId('kiro-sign-in-dialog')).toBe(dialog)
    const held = dialog.querySelector('[data-offline-inert]')
    expect(held).not.toBeNull()
    const controls = Array.from(held!.querySelectorAll('button'))
    expect(controls.length).toBeGreaterThan(0)
    const held2 = controls.filter(b => !b.closest('[data-offline-local]'))
    expect(held2.length).toBeGreaterThan(0)
    for (const b of held2) expect(b.getAttribute('aria-disabled')).toBe('true')
    fireEvent.click(held2[0])
    expect(cancel).not.toHaveBeenCalled()
    act(() => { store.dispatch(sseConnected()) })
    expect(screen.getByTestId('kiro-sign-in-dialog')).toBe(dialog)
  })
})
