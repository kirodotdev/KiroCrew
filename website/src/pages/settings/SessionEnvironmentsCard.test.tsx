import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { Provider } from 'react-redux'
import { http, HttpResponse } from 'msw'
import { server } from '../../../integration/mocks/server'
import { createTestStore } from '../../test/helpers'
import { PREVIEW_SESSION_ENVIRONMENTS } from '../../utils/previewFlags'

const guardSpy = vi.hoisted(() => vi.fn())
vi.mock('../../components/SidePanelLayout', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../components/SidePanelLayout')>()
  return {
    ...actual,
    useSidePanelLeaveGuard: (guard: (proceed?: () => void) => boolean, atStake?: boolean, alsoGuardAppShell?: boolean) => {
      guardSpy(guard, atStake)
      return actual.useSidePanelLeaveGuard(guard, atStake, alsoGuardAppShell)
    },
  }
})
vi.mock('./DecisionsCard', () => ({ DecisionsCard: () => null }))
// The Kiro Crew Server choice has its own file; here this build shows no Kiro Crew Servers.
vi.mock('../../hooks/useConnectedServers', () => ({ useConnectedServers: () => ({ hidden: true, loading: false, servers: [], error: null }) }))

import { SessionEnvironmentsCard } from './SessionEnvironmentsCard'

const profile = { id: 'dev', name: 'Development', template: 'python-dev', workdir: '/workspace/repo' }
let stored: unknown
let qc: QueryClient

/** The most recent registration: [guard, atStake]. */
const lastGuard = () => guardSpy.mock.calls[guardSpy.mock.calls.length - 1] as [(proceed?: () => void) => boolean, boolean | undefined]
/** Runs that guard as a leave does. A refusal opens the discard dialog, so it runs inside act. */
const mayLeave = (proceed?: () => void) => {
  let answer: boolean | undefined
  act(() => { answer = lastGuard()[0](proceed) })
  return answer
}

beforeEach(() => {
  localStorage.setItem(PREVIEW_SESSION_ENVIRONMENTS, '1')
  guardSpy.mockClear()
  stored = { session_environments: { coder_url: 'https://coder.example.test', profiles: [{ ...profile }] } }
  server.use(
    http.get('*/api/config/kirocrew', () => HttpResponse.json(stored)),
    http.patch('*/api/config/kirocrew', async ({ request }) => {
      const body = await request.json() as { value: unknown }
      stored = { session_environments: body.value }
      return HttpResponse.json(stored)
    }),
    http.get('*/api/session-environments/templates', () => HttpResponse.json({ templates: [] })),
    http.get('*/api/session-environments/workspaces', () => HttpResponse.json({ workspaces: [] })),
  )
  qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  render(<Provider store={createTestStore()}><QueryClientProvider client={qc}><MemoryRouter><SessionEnvironmentsCard /></MemoryRouter></QueryClientProvider></Provider>)
})
afterEach(() => { cleanup(); qc.clear(); localStorage.clear() })

describe('SessionEnvironmentsCard leave guard', () => {
  it('is not at stake until the draft is edited', async () => {
    await screen.findByLabelText('Coder URL')
    expect(lastGuard()[1]).toBe(false)
    expect(mayLeave()).toBe(true)
  })

  it('is at stake after an edit, refusing the leave while the discard dialog asks', async () => {
    fireEvent.change(await screen.findByLabelText('Coder URL'), { target: { value: 'https://new.example.test' } })
    expect(lastGuard()[1]).toBe(true)
    expect(mayLeave()).toBe(false)
    expect(await screen.findByText('Discard unsaved changes?')).toBeInTheDocument()
  })

  it('is no longer at stake once the draft is saved', async () => {
    fireEvent.change(await screen.findByLabelText('Coder URL'), { target: { value: 'https://new.example.test' } })
    expect(lastGuard()[1]).toBe(true)
    fireEvent.click(screen.getByRole('button', { name: 'Save settings' }))
    await screen.findByText('Settings saved.')
    await waitFor(() => expect(lastGuard()[1]).toBe(false))
  })

  it('names the card in the dialog, and finishes the leave once on a confirmed discard', async () => {
    const url = await screen.findByLabelText('Coder URL') as HTMLInputElement
    fireEvent.change(url, { target: { value: 'https://new.example.test' } })
    const proceed = vi.fn()
    expect(mayLeave(proceed)).toBe(false)
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByText('Session Environments')).toBeInTheDocument()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Discard changes' }))
    await waitFor(() => expect(proceed).toHaveBeenCalledTimes(1))
    expect((screen.getByLabelText('Coder URL') as HTMLInputElement).value).toBe('https://coder.example.test')
    await waitFor(() => expect(lastGuard()[1]).toBe(false))
  })

  it('keeps the draft and does not finish the leave on Cancel', async () => {
    fireEvent.change(await screen.findByLabelText('Coder URL'), { target: { value: 'https://new.example.test' } })
    const proceed = vi.fn()
    expect(mayLeave(proceed)).toBe(false)
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByText('Discard unsaved changes?')).toBeNull())
    expect(proceed).not.toHaveBeenCalled()
    expect((screen.getByLabelText('Coder URL') as HTMLInputElement).value).toBe('https://new.example.test')
    expect(lastGuard()[1]).toBe(true)
  })
})

describe('SessionEnvironmentsCard save over an unreadable config.json', () => {
  it('names the file, not the gateway line, in the save notice', async () => {
    server.use(http.patch('*/api/config/kirocrew', () => HttpResponse.json(
      { error: 'failed to read config file', code: 'config_unreadable' }, { status: 500 },
    )))
    fireEvent.change(await screen.findByLabelText('Coder URL'), { target: { value: 'https://new.example.test' } })
    fireEvent.click(screen.getByRole('button', { name: 'Save settings' }))
    expect(await screen.findByText("Failed to save. config.json can't be read.")).toBeInTheDocument()
    expect(screen.queryByText(/failed to read config file/)).toBeNull()
  })
})
