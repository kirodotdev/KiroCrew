/**
 * Surfaces already open when an embedded pane goes offline: the Edit & Resend
 * editor's Send reads as unavailable, and an elicitation that is already
 * resolved is not held as if it still waited for an answer.
 */
import { describe, it, expect, vi } from 'vitest'
import { act, fireEvent, screen } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import UserMessage from '../pages/chat/UserMessage'
import ElicitationCard from '../pages/chat/ElicitationCard'
import { sseConnected, sseDisconnected } from '../store/dashboardSlice'
import type { ChatMessage } from '../types'

vi.mock('../lib/embedded', () => ({ isEmbeddedPane: vi.fn(() => true) }))

describe('surfaces open when the pane goes offline', () => {
  it('marks the open Edit & Resend editor Send offline, so the press is refused', () => {
    const onEditResend = vi.fn()
    const { store } = renderWithProviders(
      <UserMessage content="first draft" renderContent={c => <span>{c}</span>} canEdit onEditResend={onEditResend} />,
    )
    act(() => { store.dispatch(sseConnected()) })
    fireEvent.click(screen.getByTitle('Edit & Resend'))
    act(() => { store.dispatch(sseDisconnected()) })
    const send = screen.getAllByRole('button').find(b => b.hasAttribute('data-offline') && b.closest('[data-role="user"]'))
    expect(send).toBeTruthy()
    expect(send!.getAttribute('aria-disabled')).toBe('true')
  })

  it('holds a pending elicitation offline and leaves a resolved one as it is', () => {
    const card = (resolved?: string) => ({
      role: 'assistant', content: '', ts: '2026-12-22T01:00:00Z',
      meta: { kind: 'elicitation', mode: 'form', server: 'weather', message: 'Which city?', request_id: 'e1', mid: 'm-e1', resolved,
        fields: [{ name: 'city', kind: 'string', required: true, title: 'City' }] },
    }) as unknown as ChatMessage
    const { store } = renderWithProviders(<><ElicitationCard message={card()} slot="s1" /><ElicitationCard message={card('accept')} slot="s1" /></>)
    act(() => { store.dispatch(sseConnected()); store.dispatch(sseDisconnected()) })
    expect(screen.getAllByText('Answer when back online')).toHaveLength(1)
  })
})
