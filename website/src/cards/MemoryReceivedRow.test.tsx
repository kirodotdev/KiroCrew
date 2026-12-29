/**
 * Memories a `memory.send` card copied into a bot's memory, drawn as one quiet
 * line in that bot's chat: the row reads its reference off the card meta, names
 * the sender or Global memory, and a malformed row draws nothing.
 */
import { afterEach, describe, it, expect } from 'vitest'
import { cleanup, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { Provider } from 'react-redux'
import { store as reduxStore } from '../store'
import '../api/client'
import { i18nT } from '../i18n/t'
import ConversationCard, { readCardRef, readLessonSavedRef, readMemoryReceivedRef } from './ConversationCard'
import type { ChatMessage } from '../types'

const SLOT = 'member-alice-thread'

afterEach(() => cleanup())

function row(card: Record<string, unknown>): ChatMessage {
  return {
    role: 'card',
    content: '5 memories arrived here from bob.',
    cls: 'msg msg-card',
    ts: '2026-12-06T10:00:00Z',
    meta: { mid: 'm-1', card: { surface: 'received', id: 'r1', slot: SLOT, sender: 'bob', count: 5, ...card } },
  }
}

function renderRow(message: ChatMessage) {
  return render(
    <Provider store={reduxStore}>
      <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
        <MemoryRouter>
          <ConversationCard message={message} slot={SLOT} />
        </MemoryRouter>
      </QueryClientProvider>
    </Provider>,
  )
}

describe('reading the row', () => {
  it('reads a received row and no other reader claims it', () => {
    expect(readMemoryReceivedRef(row({}))).toEqual({ surface: 'received', id: 'r1', slot: SLOT, sender: 'bob', count: 5 })
    expect(readCardRef(row({}))).toBeNull()
    expect(readLessonSavedRef(row({}))).toBeNull()
    expect(readMemoryReceivedRef({ ...row({}), role: 'assistant' })).toBeNull()
    expect(readMemoryReceivedRef(row({ surface: 'lesson' }))).toBeNull()
  })

  it('refuses a count that is not a whole number', () => {
    for (const count of [undefined, '5', -1, 1.5, Number.NaN]) {
      expect(readMemoryReceivedRef(row({ count }))).toBeNull()
    }
  })
})

describe('the line', () => {
  it('names the sender and how many arrived, as one sentence with nothing to press', () => {
    renderRow(row({}))
    const line = screen.getByTestId('memory-received-row')
    expect(screen.getByTestId('memory-received-text').textContent).toBe(
      i18nT('components.changeCards.memory_received_from', { name: 'bob', count: 5, formatted: '5' }),
    )
    expect(line.querySelector('button, a, [tabindex]')).toBeNull()
  })

  it('names Global memory when no bot sent them', () => {
    renderRow(row({ sender: '', count: 1 }))
    expect(screen.getByTestId('memory-received-text').textContent).toBe(
      i18nT('components.changeCards.memory_received_global', { count: 1, formatted: '1' }),
    )
  })

  it('draws nothing once an undo has left none of the send’s copies', () => {
    expect(readMemoryReceivedRef(row({ status: 'undone' }))).toBeNull()
    const { container } = renderRow(row({ status: 'undone' }))
    expect(container.textContent).toBe('')
  })

  it('draws nothing for a malformed row', () => {
    const { container } = renderRow(row({ count: 'many' }))
    expect(container.textContent).toBe('')
  })
})
