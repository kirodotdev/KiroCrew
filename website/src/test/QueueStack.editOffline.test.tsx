/**
 * In an embedded pane that goes offline with a queued message's editor open,
 * Save, Enter and blur keep the editor and the edited words, and Save says it
 * is held: the save could not reach the gateway, so closing would drop the
 * edit. Once the pane is back the same Save commits it.
 */
import { describe, it, expect, vi } from 'vitest'
import { act, fireEvent, screen } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import QueueStack from '../components/QueueStack'
import { sseConnected, sseDisconnected } from '../store/dashboardSlice'
import type { ChatMessage } from '../types'

vi.mock('../lib/embedded', () => ({ isEmbeddedPane: vi.fn(() => true) }))

const queued = (content: string): ChatMessage =>
  ({ role: 'queued', content, cls: 'msg msg-queued', ts: '', meta: { queueId: 'q1' } }) as ChatMessage

describe('QueueStack editor offline', () => {
  it('keeps an edit made before the drop until the pane is back', () => {
    const onEdit = vi.fn()
    const { store } = renderWithProviders(<QueueStack messages={[queued('run the tests')]} onEdit={onEdit} />)
    act(() => { store.dispatch(sseConnected()) })
    fireEvent.click(screen.getByLabelText('Edit queued message'))
    const input = () => screen.getByRole('textbox', { name: 'Edit queued message' }) as HTMLTextAreaElement
    fireEvent.change(input(), { target: { value: 'run the tests twice' } })
    act(() => { store.dispatch(sseDisconnected()) })

    const save = screen.getByRole('button', { name: /save edit/i })
    expect(save.getAttribute('aria-disabled')).toBe('true')
    fireEvent.click(save)
    fireEvent.keyDown(input(), { key: 'Enter' })
    fireEvent.blur(input())
    expect(onEdit).not.toHaveBeenCalled()
    expect(input().value).toBe('run the tests twice')

    act(() => { store.dispatch(sseConnected()) })
    fireEvent.click(screen.getByRole('button', { name: /save edit/i }))
    expect(onEdit).toHaveBeenCalledWith('q1', 'run the tests twice')
  })
})
