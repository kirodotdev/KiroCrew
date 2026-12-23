import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { Provider } from 'react-redux'
import { http, HttpResponse } from 'msw'
import { server } from '../../../integration/mocks/server'
import { createTestStore } from '../../test/helpers'
import { PREVIEW_SESSION_ENVIRONMENTS } from '../../utils/previewFlags'
import { CONNECTED_SERVERS_KEY } from '../../hooks/useConnectedServers'

vi.mock('./DecisionsCard', () => ({ DecisionsCard: () => null }))
vi.mock('./ConnectedServerEnvironments', () => ({ default: () => <div data-testid="connected-server-environments" /> }))

import { SessionEnvironmentsCard } from './SessionEnvironmentsCard'

let qc: QueryClient

/** Renders the card over a saved section and a connected-servers answer. */
function renderCard(section: object, servers: Response | (() => Response)) {
  localStorage.setItem(PREVIEW_SESSION_ENVIRONMENTS, '1')
  server.use(
    http.get('*/api/config/kirocrew', () => HttpResponse.json({ session_environments: section })),
    http.get('*/api/session-environments/templates', () => HttpResponse.json({ templates: [] })),
    http.get('*/api/session-environments/workspaces', () => HttpResponse.json({ workspaces: [] })),
    http.get('*/api/connected-servers', () => typeof servers === 'function' ? servers() : servers),
  )
  qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  render(<Provider store={createTestStore()}><QueryClientProvider client={qc}><MemoryRouter><SessionEnvironmentsCard /></MemoryRouter></QueryClientProvider></Provider>)
}
afterEach(() => { cleanup(); qc.clear(); localStorage.clear() })

const coder = { coder_url: 'https://coder.example.test', profiles: [{ id: 'dev', name: 'Dev', template: 't', workdir: '' }] }
const signedIn = { id: 's1', name: 'Crew', url: 'https://crew.example.test', signedIn: true }

describe('SessionEnvironmentsCard Kiro Crew Server choice', () => {
  it('is a provider choice that swaps the steps for the connected servers', async () => {
    renderCard(coder, HttpResponse.json({ servers: [] }))
    const radio = await screen.findByRole('radio', { name: 'Kiro Crew Server' })
    expect(screen.getByRole('radio', { name: 'Coder' })).toBeChecked()
    expect(screen.queryByTestId('connected-server-environments')).toBeNull()
    fireEvent.click(radio)
    expect(await screen.findByTestId('connected-server-environments')).toBeInTheDocument()
    expect(screen.getByLabelText('Coder URL').closest('section')).not.toBeVisible()
    fireEvent.click(screen.getByRole('radio', { name: 'Coder' }))
    expect(screen.queryByTestId('connected-server-environments')).toBeNull()
    expect(screen.getByLabelText('Coder URL')).toBeVisible()
  })

  it('opens on it when a server is connected and no machine provider is saved', async () => {
    renderCard({ coder_url: '', profiles: [] }, HttpResponse.json({ servers: [signedIn] }))
    expect(await screen.findByTestId('connected-server-environments')).toBeInTheDocument()
    expect(screen.getByRole('radio', { name: 'Kiro Crew Server' })).toBeChecked()
  })

  it('is not offered while this build hides Kiro Crew Servers', async () => {
    renderCard(coder, HttpResponse.json({ error: 'off', code: 'CONNECTED_SERVERS_OFF' }, { status: 404 }))
    await screen.findByRole('radio', { name: 'Coder' })
    // The refusal has landed, so the absence is the answer, not a pending read.
    await waitFor(() => expect(qc.getQueryState(CONNECTED_SERVERS_KEY)?.status).toBe('error'))
    expect(screen.queryByRole('radio', { name: 'Kiro Crew Server' })).toBeNull()
  })
})
