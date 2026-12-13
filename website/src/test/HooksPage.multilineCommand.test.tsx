/**
 * The hook form edits the command in a multi-line field: a stored command with a
 * line break is shown as written, and an edit saves it with that line break kept.
 * A single-line input strips the break from its value, so the field showed the
 * lines joined and the first keystroke saved the joined text.
 */
import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { i18nT } from '../i18n/t'

const STORED = 'echo pre-check\nguard.cmd'
const updateHook = vi.fn(async (_id: string, _body: object) => ({ ok: true }))
const hooksResponse = {
  hooks: [
    {
      id: 'h1', name: 'two-line', event: 'UserPromptSubmit', matcher: '', matcher_mode: 'glob',
      command: STORED, skills: [], timeout: 30, enabled: true,
      last_run: 0, last_status: '', last_error: '', run_count: 0,
    },
  ],
}

vi.mock('../hooks/useIsMobile', () => ({ useIsMobile: () => false }))

vi.mock('../api/client', () => ({
  api: new Proxy({} as Record<string, unknown>, {
    get: (_t, prop: string) => {
      if (prop === 'hooks') return vi.fn(async () => hooksResponse)
      if (prop === 'updateHook') return updateHook
      return vi.fn().mockResolvedValue({})
    },
  }),
}))

vi.mock('../providers', () => ({
  useProvider: () => ({
    id: 'acp',
    capabilities: { hooks: false },
    labels: { hooksSection: 'Provider hooks' },
    fetchProviderHooks: () => Promise.resolve({}),
  }),
}))

import HooksPage from '../pages/HooksPage'

function renderPage() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <HooksPage />
      </MemoryRouter>
    </QueryClientProvider>,
  )
}

describe('hooks page — multi-line command', () => {
  it('shows a stored two-line command as written and saves an edit with its line break', async () => {
    renderPage()
    const row = (await screen.findByText('two-line')).closest('tr')!
    fireEvent.keyDown(row.querySelector('button[aria-label="' + i18nT('pages.hooksPage.more_actions') + '"]')!, { key: 'Enter' })
    fireEvent.click(await screen.findByRole('menuitem', { name: i18nT('pages.hooksPage.edit') }))

    const command = await screen.findByLabelText(i18nT('pages.hooksPage.command'))
    expect(command).toHaveValue(STORED)
    // One typed character after what the field shows, then Save.
    fireEvent.change(command, { target: { value: (command as HTMLTextAreaElement).value + ' ' } })
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.hooksPage.save') }))
    await waitFor(() => expect(updateHook).toHaveBeenCalledTimes(1))
    expect(updateHook.mock.calls[0][0]).toBe('h1')
    expect(updateHook.mock.calls[0][1]).toMatchObject({ command: STORED + ' ' })
  })
})
