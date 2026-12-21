/**
 * In an embedded pane that is offline, every control that needs the gateway
 * carries the offline mark (`data-offline`), so it reads as unavailable and the
 * capture guard refuses it. A control that works without the gateway is named
 * here on purpose: a new control that does neither fails this sweep.
 */
import { describe, it, expect, vi } from 'vitest'
import { act } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import ChatInput from '../components/ChatInput'
import { sseConnected, sseDisconnected } from '../store/dashboardSlice'

vi.mock('../lib/embedded', () => ({ isEmbeddedPane: vi.fn(() => true) }))

const CONTROLS = 'button, [role="button"], [role="switch"], [role="combobox"], select'

function unmarked(root: HTMLElement): string[] {
  return [...root.querySelectorAll<HTMLElement>(CONTROLS)]
    .filter(el => !(el as HTMLButtonElement).disabled && el.getAttribute('aria-disabled') !== 'true')
    .filter(el => !el.hasAttribute('data-offline') && !el.closest('[data-offline-inert]') && !el.hasAttribute('data-offline-local'))
    .map(el => el.getAttribute('aria-label') || el.textContent?.trim() || el.outerHTML.slice(0, 80))
}

describe('an offline embedded pane marks every write control', () => {
  it('leaves no enabled composer control that needs the gateway unmarked', () => {
    const { container, store } = renderWithProviders(
      <ChatInput value="a draft kept while offline" onChange={vi.fn()} onSend={vi.fn()} connected={false} sessionId="s1" />,
    )
    act(() => { store.dispatch(sseConnected()); store.dispatch(sseDisconnected()) })
    expect(unmarked(container)).toEqual([])
  })
})
