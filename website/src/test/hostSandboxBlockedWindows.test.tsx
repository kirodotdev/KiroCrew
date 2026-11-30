/**
 * A host that cannot build the sandbox is worded by the gateway's OS: on native
 * Windows it never can, so the line says the agent does not run there and names
 * what to do instead, never "right now ... until it can".
 */
import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import '../i18n/all'
import type { AcpBackendProbe } from '../api/client'
import { harnessList } from '../components/agentHarness/harnessList'
import { AgentNotReadyDetail } from '../components/agentHarness/AgentNotReadyDetail'
import { KIRO_PREREQUISITE_KEY } from '../hooks/useKiroPrerequisite'

const TEMPORARY = /right now/
const WINDOWS = /cannot build that sandbox on native Windows, so OpenCode does not run here\. Choose an agent on this page that runs on Windows, or run Kiro Crew under WSL, on Linux or on macOS/

const probe = (sandbox_refusal: '' | 'host' | 'setting'): AcpBackendProbe =>
  ({ id: 'opencode', policy_id: 'OpenCode', selectable: true, installed: 'installed', sandbox_refusal }) as AcpBackendProbe

const list = (gatewayPlatform?: 'windows' | 'darwin' | 'other', refusal: '' | 'host' | 'setting' = 'host') =>
  harnessList({ backends: [probe(refusal)], selectable: undefined, current: 'kiro', gatewayPlatform })

describe('host sandbox refusal wording', () => {
  it('names native Windows and a way forward on a Windows gateway', () => {
    const { text } = list('windows').status('opencode')
    expect(text).toMatch(WINDOWS)
    expect(text).not.toMatch(TEMPORARY)
  })

  it('keeps the host line elsewhere, and when the platform is unknown', () => {
    expect(list('other').status('opencode').text).toMatch(TEMPORARY)
    expect(list(undefined).status('opencode').text).toMatch(TEMPORARY)
  })

  it('leaves the setting cause alone on Windows', () => {
    expect(list('windows', 'setting').status('opencode').text).toMatch(/turned off/)
  })

  it.each([
    ['Windows', WINDOWS],
    ['Linux', TEMPORARY],
  ])('the first-run detail on a %s gateway', (platform, line) => {
    const client = new QueryClient()
    client.setQueryData(KIRO_PREREQUISITE_KEY, { platform })
    render(
      <QueryClientProvider client={client}>
        <AgentNotReadyDetail reason="sandbox_blocked" name="OpenCode" probe={probe('host')} />
      </QueryClientProvider>,
    )
    expect(screen.getByRole('status').textContent).toMatch(line)
  })
})
