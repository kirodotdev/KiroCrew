/**
 * `AttentionCard`'s `bare` form, drawn inside the bell's inbox row: no frame,
 * header or help lines of its own, the same answer controls. Without `bare`
 * (the Command Center) the card is unchanged.
 */
import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { api } from '../../../api/client'
import AttentionCard from './AttentionCard'
import type { AttentionItem } from './model'
import { createTestStore } from '../../../test/helpers'

const ITEM: AttentionItem = {
  id: 'approval:s1:a1:i1', slot: 's1', kind: 'approval', native: false, approvalMode: 'normal',
  approval: { id: 'a1', instance: 'i1', slot: 's1', tool: 'shell', tool_input: 'git push origin HEAD', tool_purpose: 'Push the branch' },
}

function renderCard(bare?: boolean) {
  return render(<QueryClientProvider client={new QueryClient()}><Provider store={createTestStore()}><MemoryRouter>
    <AttentionCard item={ITEM} title="Runtime Fabric" bare={bare} />
  </MemoryRouter></Provider></QueryClientProvider>)
}

describe('AttentionCard bare', () => {
  it('keeps the Command Center card as it is', () => {
    const { container } = renderCard()
    expect(container.querySelector('section')).toHaveClass('rounded-lg', 'border', 'bg-card', 'p-3')
    expect(screen.getByRole('link', { name: /Open session/ })).toBeInTheDocument()
    expect(screen.getByText('From session: Runtime Fabric')).toBeInTheDocument()
    expect(screen.getByText('Push the branch')).toBeInTheDocument()
    expect(screen.getByText('Reject once refuses this request. Permission mode stays the same.')).toBeInTheDocument()
    expect(screen.getByText('Only your explicit submission sends an answer or approval.')).toBeInTheDocument()
  })

  it('drops the frame, header and help lines inside a host row and keeps the answer', () => {
    const { container } = renderCard(true)
    expect(container.querySelector('section')).not.toHaveClass('border')
    expect(screen.queryByRole('link', { name: /Open session/ })).toBeNull()
    expect(screen.queryByText('From session: Runtime Fabric')).toBeNull()
    expect(screen.queryByText('Reject once refuses this request. Permission mode stays the same.')).toBeNull()
    expect(screen.queryByText('Only your explicit submission sends an answer or approval.')).toBeNull()
    // The host row draws the purpose as its brief's "why you" part.
    expect(screen.queryByText('Push the branch')).toBeNull()
    expect(screen.getByRole('button', { name: 'Approve once' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Reject once' })).toBeInTheDocument()
  })

  it.each([
    [new TypeError('Failed to fetch'), "This decision may not have been recorded because the request failed. Try again: pressing Approve or Reject again won't apply your decision twice."],
    [new Error('Approvals are paused'), 'Approvals are paused'],
  ])('says a lost request in its own words and that a second press is safe, and a refusal in the words it came with', async (error, said) => {
    vi.spyOn(api, 'decideApproval').mockRejectedValueOnce(error)
    renderCard(true)
    fireEvent.click(screen.getByRole('button', { name: 'Approve once' }))
    expect(await screen.findByText(said)).toBeInTheDocument()
    expect(screen.queryByText('Failed to fetch')).toBeNull()
    expect(screen.getByRole('button', { name: 'Approve once' })).toBeEnabled()
  })

  it('leaves the Command Center card its own words for a lost request', async () => {
    vi.spyOn(api, 'decideApproval').mockRejectedValueOnce(new TypeError('Failed to fetch'))
    renderCard()
    fireEvent.click(screen.getByRole('button', { name: 'Approve once' }))
    expect(await screen.findByText('Failed to fetch')).toBeInTheDocument()
  })

  it('an item only its chat can answer says so and leads there', () => {
    const onOpenSession = vi.fn()
    render(<QueryClientProvider client={new QueryClient()}><Provider store={createTestStore()}><MemoryRouter>
      <AttentionCard item={{ id: 'chat:s1', slot: 's1', kind: 'question' }} title="Runtime Fabric" bare onOpenSession={onOpenSession} />
    </MemoryRouter></Provider></QueryClientProvider>)
    expect(screen.getByText('This can only be answered in its chat.')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Open chat' }))
    expect(onOpenSession).toHaveBeenCalledWith('s1')
  })
})
