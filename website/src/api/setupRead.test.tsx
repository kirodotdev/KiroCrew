/** A browser that never finished setup waits for the setup gate, so the gate's reads go out first. */
import { useQuery } from '@tanstack/react-query'
import { screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import KiroPrerequisiteGate from '../components/KiroPrerequisiteGate'
import { beginFirstScreen, firstScreenOver } from '../lib/firstScreen'
import { renderWithProviders } from '../test/helpers'
import { status } from '../test/KiroPrerequisiteGateTestUtils'
import { SETUP_COMPLETE_KEY } from '../utils/setupComplete'
import { api } from './client'
import { gatedRead } from './readGate'

type W = Window & { __mcShortList?: Promise<Response> }
const json = (body: unknown) => new Response(JSON.stringify(body), { status: 200, headers: { 'Content-Type': 'application/json' } })
const ANSWERS: Record<string, unknown> = {
  '/api/kiro-prerequisite': status({ initial_setup_complete: false }),
  '/api/config/kirocrew': { agent: { acp_backend: 'kiro' } },
  '/api/acp-backends': { backends: [] },
  '/api/kas-bundle': { engine_choice: 'kiro_cli', enabled: false },
}
let asked: string[]

beforeEach(() => {
  localStorage.clear()
  asked = []
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    const path = String(url).split('?')[0]
    asked.push(path)
    return path in ANSWERS ? json(ANSWERS[path]) : new Response('', { status: 404 })
  }))
  // A gateway that is still starting: the first screen then waits for the socket, on no timer.
  ;(window as W).__mcShortList = Promise.resolve(new Response('[]', { headers: { 'X-Crew-Start': '1' } }))
  window.history.replaceState(null, '', '/chat')
  beginFirstScreen()
})
afterEach(() => {
  window.history.replaceState(null, '', '/')
  vi.unstubAllGlobals()
  localStorage.clear()
  delete (window as W).__mcShortList
})

/** The app behind the gate reads the config before the gate does, on the same query. */
function App() {
  useQuery({ queryKey: ['kirocrewConfig'], queryFn: () => api.kirocrewConfig() })
  return <div data-testid="app" />
}
const renderGate = () => {
  void gatedRead('/api/skills', undefined, () => fetch('/api/skills'))
  renderWithProviders(<KiroPrerequisiteGate><App /></KiroPrerequisiteGate>)
}

describe('the setup gate\'s reads during the first screen', () => {
  it('go out in a browser that never finished setup, and nothing else does', async () => {
    renderGate()
    // The chain: status, then config and harness probe, then the engine read of the hold.
    await waitFor(() => expect(asked).toEqual(expect.arrayContaining(Object.keys(ANSWERS))), { timeout: 10_000 })
    expect(asked).not.toContain('/api/skills')
    expect(firstScreenOver()).toBe(false)
  })

  it('so does the sign-in the setup screen is drawn from', () => {
    void api.kasLoginStatus().catch(() => undefined)
    void gatedRead('/api/skills', undefined, () => fetch('/api/skills'))
    expect(asked).toEqual(['/api/kas-login'])
  })

  it('wait for it in a browser that remembers a finished setup', async () => {
    localStorage.setItem(SETUP_COMPLETE_KEY, '1')
    renderGate()
    expect(await screen.findByTestId('app')).toBeVisible()
    void api.kasLoginStatus().catch(() => undefined)
    expect(asked.filter(path => path in ANSWERS || path === '/api/kas-login')).toEqual([])
    expect(asked).not.toContain('/api/skills')
  })
})
