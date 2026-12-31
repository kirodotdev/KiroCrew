/**
 * In an embedded pane that goes offline with the Reject menu open, a choice is
 * refused in its row: the menu stays open, the typed reason is kept and no
 * rejection is handed on, so it can be sent once the pane is back.
 */
import { describe, it, expect, vi } from 'vitest'
import { act, fireEvent, screen } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import RejectDropdown from '../components/RejectDropdown'
import { sseConnected, sseDisconnected } from '../store/dashboardSlice'
import { i18nT } from '../i18n/t'

vi.mock('../lib/embedded', () => ({ isEmbeddedPane: vi.fn(() => true) }))

describe('RejectDropdown offline', () => {
  it('keeps the menu and the typed reason when a choice is made offline', async () => {
    const onAction = vi.fn()
    const { store } = renderWithProviders(<RejectDropdown takesReason onAction={onAction} />)
    act(() => { store.dispatch(sseConnected()) })
    fireEvent.keyDown(screen.getByRole('button', { name: i18nT('components.chatInput.reject') }), { key: 'Enter' })
    await screen.findByRole('menu')
    const box = screen.getByRole('textbox', { name: i18nT('components.rejectDropdown.reason_placeholder') })
    fireEvent.change(box, { target: { value: 'wrong folder' } })
    act(() => { store.dispatch(sseDisconnected()) })
    for (const name of [i18nT('components.rejectDropdown.reject_once'), i18nT('components.rejectDropdown.reject_all')]) {
      const row = screen.getAllByRole('menuitem').find(b => b.textContent?.startsWith(name))!
      expect(row.getAttribute('aria-disabled')).toBe('true')
      fireEvent.click(row)
    }
    expect(onAction).not.toHaveBeenCalled()
    expect(screen.getByRole('menu')).toBeTruthy()
    expect(box).toHaveValue('wrong folder')
    act(() => { store.dispatch(sseConnected()) })
    fireEvent.click(screen.getAllByRole('menuitem').find(b => b.textContent?.startsWith(i18nT('components.rejectDropdown.reject_once')))!)
    expect(onAction).toHaveBeenCalledWith('rejected_once', 'wrong folder')
  })
})
