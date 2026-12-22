/**
 * The two Knowledge reads behind the audience feature say when they fail
 * instead of going quiet: the Memory page's "Knowledge for this bot" line, and
 * the bot list of the Knowledge page's audience picker. The picker also
 * shrinks to fit a narrow screen.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'

vi.mock('./api', () => ({
  knowledgeApi: vi.fn(async () => { throw new Error('gateway said no') }),
}))

import { AudienceLabel, AudiencePicker, useAudienceBots } from './audience'
import { knowledgeApi } from './api'
import { KnowledgeDocsLine, knowledgeForBotPath } from '../overview/memoryPage/KnowledgeDocsLine'

function wrapper({ children }: { children: ReactNode }) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return <QueryClientProvider client={client}>{children}</QueryClientProvider>
}

// A one-time answer a test sets must not reach the next test.
beforeEach(() => { vi.resetAllMocks() })
afterEach(cleanup)

describe('Knowledge audience reads', () => {
  it('shows an error on the Memory page when the sources read fails', async () => {
    render(<KnowledgeDocsLine bot="ada" onOpen={() => {}} />, { wrapper })
    expect(await screen.findByTestId('memory-knowledge-docs-error')).toBeTruthy()
    expect(screen.queryByTestId('memory-knowledge-docs-line')).toBeNull()
  })

  it('says a failed refresh failed and keeps the count read before under it', async () => {
    vi.mocked(knowledgeApi).mockResolvedValueOnce([{ id: 's1', audience: 'member-ada', audience_bot: 'ada' }])
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <QueryClientProvider client={client}><KnowledgeDocsLine bot="ada" onOpen={() => {}} /></QueryClientProvider>,
    )
    expect((await screen.findByTestId('memory-knowledge-docs-line')).textContent).toContain('1')
    vi.mocked(knowledgeApi).mockRejectedValueOnce(new Error('gateway said no'))
    await client.refetchQueries({ queryKey: ['knowledge-sources'] })
    expect(await screen.findByTestId('memory-knowledge-docs-error')).toBeTruthy()
    expect(screen.getByTestId('memory-knowledge-docs-line').textContent).toContain('1')
  })

  it("counts only this bot's own sources and opens Knowledge with the bot picked", async () => {
    vi.mocked(knowledgeApi).mockResolvedValueOnce([
      { id: 's1', audience: 'member-ada', audience_bot: 'ada' },
      { id: 's2', audience: 'member-ada', audience_bot: 'ada' },
      { id: 's3', audience: 'member-bram', audience_bot: 'bram' },
      { id: 's4', audience: null, audience_bot: null },
    ])
    const onOpen = vi.fn()
    render(<KnowledgeDocsLine bot="ada" onOpen={onOpen} />, { wrapper })
    const line = await screen.findByTestId('memory-knowledge-docs-line')
    expect(line.textContent).toContain('2')
    expect(line.textContent).not.toContain('4')
    fireEvent.click(screen.getByRole('button'))
    expect(onOpen).toHaveBeenCalledWith(knowledgeForBotPath('ada'))
    expect(knowledgeForBotPath('a b')).toBe('/capabilities?tab=knowledge&audience=a%20b')
  })

  it('reports the bot list read failing instead of an empty list alone', async () => {
    const { result } = renderHook(() => useAudienceBots(), { wrapper })
    await waitFor(() => expect(result.current.error).toBeTruthy())
    expect(result.current.bots).toEqual([])
  })

  it('lets a long bot name on a card shrink to an ellipsis, with the whole name on hover', () => {
    const long = 'Ada_the_very_long_unbroken_bot_display_name'
    render(<AudienceLabel source={{ audience: 'member-ada', audience_bot: 'ada' }} bots={[{ name: 'ada', label: long }]} />)
    const label = screen.getByTestId('knowledge-source-audience')
    expect(label.className).toContain('truncate')
    expect(label.className).toContain('min-w-0')
    expect(label.className).not.toContain('shrink-0')
    expect(label.getAttribute('title')).toContain(long)
  })

  it('lets the picker shrink below its desktop width on a narrow row', () => {
    const { container } = render(<AudiencePicker value="" onChange={() => {}} bots={[]} />)
    const styled = container.querySelector('[style*="min-width"]') as HTMLElement | null
    expect(styled?.style.minWidth).toBe('min(180px, 100%)')
  })

  it('wraps long bot names in the open list instead of cutting them off', async () => {
    const a = 'research-assistant-for-quarterly-planning-north'
    const b = 'research-assistant-for-quarterly-planning-south'
    render(<AudiencePicker value="" onChange={() => {}}
      bots={[{ name: a, label: a }, { name: b, label: b }]} />)
    fireEvent.click(screen.getByRole('combobox'))
    const listbox = await screen.findByRole('listbox')
    expect(listbox.className).toContain('[&_[role=option]]:[overflow-wrap:anywhere]')
    expect(screen.getByRole('option', { name: b })).toBeInTheDocument()
  })
})
