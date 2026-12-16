/**
 * Editing a hook keeps every line of a stored multi-line command.
 *
 * The command field was a single-line `<input>`, which drops line breaks from
 * its value, so the first edit saved the command with its lines joined.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { i18nT } from '../i18n/t'

const updateHook = vi.fn().mockResolvedValue({})
const STORED = 'echo pre-check\nguard.cmd\nexit 0'

vi.mock('../api/client', () => ({
  api: new Proxy({} as Record<string, unknown>, {
    get: (_t, prop: string) => {
      if (prop === 'hooks') {
        return vi.fn(async () => ({
          hooks: [{ id: 'h1', name: 'guard', event: 'Stop', matcher: '', command: STORED, enabled: true, timeout: 30, skills: [] }],
        }))
      }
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

beforeEach(() => vi.clearAllMocks())

async function openEdit() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter>
        <HooksPage />
      </MemoryRouter>
    </QueryClientProvider>,
  )
  const more = await screen.findByRole('button', { name: 'More actions' })
  fireEvent.keyDown(more, { key: 'Enter' })
  fireEvent.click(await screen.findByRole('menuitem', { name: 'Edit' }))
  return screen.findByLabelText(i18nT('pages.hooksPage.command'))
}

describe('hooks page — multi-line command', () => {
  it('shows every line of a stored command', async () => {
    const command = await openEdit()
    expect(command.tagName).toBe('TEXTAREA')
    expect(command).toHaveValue(STORED)
  })

  it('keeps every line when the command is edited and saved', async () => {
    const command = await openEdit()
    // What the browser reports after one typed character: the field's own value plus it.
    fireEvent.change(command, { target: { value: `${(command as HTMLTextAreaElement).value} #` } })
    fireEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(updateHook).toHaveBeenCalledTimes(1))
    expect(updateHook.mock.calls[0][1]).toMatchObject({ command: `${STORED} #` })
  })
})
