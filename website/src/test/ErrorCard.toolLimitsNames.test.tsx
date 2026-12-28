import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { createTestStore } from './helpers'
import { ErrorCard } from '../pages/chat/ErrorCard'
import type { ChatMessage } from '../types'
import type { AcpBackendProbe } from '../api/client'
import type { SchemaEntry } from '../components/settingRef/resolveSettingRef'
import { i18nT } from '../i18n/t'
import { api } from '../api/client'
import { ApiError } from '../api/apiError'

const GN = 'pages.chat.gatewayNotice'
const name = { kas: 'pages.developer.agentBackendTab.kas_kiro_agent', kiro: 'pages.developer.agentBackendTab.kiro_cli', claude: 'pages.developer.agentBackendTab.claude_code' }

/** A probe row Settings → Agent Harness offers. */
const offered = (id: string): AcpBackendProbe => ({ id, installed: 'installed', selectable: true }) as AcpBackendProbe

type Read = 'ok' | 'pending' | 'error'

/** The tool-limits card, with the Agent Harness page's three queries answered
 *  (`ok`), in flight (`pending`) or failed (`error`, a 403). An id in *missing*
 *  probes as not installed, so the page disables its Use button; one in
 *  *buildOff* is not offered by this build, so the page shows it with no Use
 *  button. */
function card(args: Record<string, unknown>, { member, fallback = 'FALLBACK', current = 'codex', enumIds = ['kas', 'kiro', 'claude', 'codex'], config = 'ok', probe = 'ok', missing = [], buildOff = [] }: {
  member?: string; fallback?: string; current?: string; enumIds?: string[]; config?: Read; probe?: Read; missing?: string[]; buildOff?: string[]
} = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity, retry: false } } })
  const never = () => new Promise<never>(() => undefined)
  const refused = () => Promise.reject(new ApiError(403, 'forbidden'))
  const row = (id: string): AcpBackendProbe => ({
    ...offered(id),
    ...(missing.includes(id) ? { installed: 'missing' as const } : {}),
    ...(buildOff.includes(id) ? { offered_by_build: false } : {}),
  })
  if (probe === 'ok') client.setQueryData(['acpBackends'], { backends: ['kas', 'kiro', 'claude', 'codex'].map(row) })
  else vi.spyOn(api, 'acpBackends').mockImplementation(probe === 'pending' ? never : refused)
  if (config === 'ok') client.setQueryData(['kirocrewConfig'], { agent: { acp_backend: current } })
  else vi.spyOn(api, 'kirocrewConfig').mockImplementation(config === 'pending' ? never : refused)
  client.setQueryData(['config-schema'], new Map<string, SchemaEntry>([['agent.acp_backend', { path: 'agent.acp_backend', type: 'enum', enum: enumIds }]]))
  const meta = { notice: 'capability_tool_limits_unsupported', notice_args: { setting: 'Codex', ...args }, ...(member ? { member } : {}) } as ChatMessage['meta']
  render(
    <Provider store={createTestStore()}>
      <QueryClientProvider client={client}>
        <ErrorCard content={fallback} meta={meta} onOpenToolLimits={() => undefined} />
      </QueryClientProvider>
    </Provider>,
  )
  return screen.getByTestId('error-card')
}

const joined = (ids: (keyof typeof name)[]) => new Intl.ListFormat('en', { type: 'disjunction' }).format(ids.map(id => i18nT(name[id])))

describe('the tool-limits card names the harnesses Settings → Agent Harness lists', () => {
  afterEach(() => { cleanup(); vi.restoreAllMocks() })

  it('names the row\'s ids by the page\'s own names, in the page\'s order', () => {
    const el = card({ picked: 1, harnesses: JSON.stringify(['claude', 'kas']) })
    expect(el).toHaveTextContent(i18nT(`${GN}.capability_tool_limits_unsupported_picked_named`, { setting: 'Codex', harnesses: joined(['kas', 'claude']) }))
    expect(screen.getByTestId('error-card-open-agent-harness')).toBeInTheDocument()
  })

  it('drops Kiro CLI, which the page lists only as the saved choice', () => {
    const el = card({ picked: 1, harnesses: JSON.stringify(['claude', 'kas', 'kiro']) })
    expect(el).toHaveTextContent(i18nT(`${GN}.capability_tool_limits_unsupported_picked_named`, { setting: 'Codex', harnesses: joined(['kas', 'claude']) }))
    expect(el).not.toHaveTextContent(i18nT(name.kiro))
  })

  it('names none, and keeps the button, when no id is left after the page\'s filter', () => {
    const el = card({ picked: 1, harnesses: JSON.stringify(['kiro', 'not-offered']) })
    expect(el).toHaveTextContent('FALLBACK')
    expect(screen.getByTestId('error-card-open-agent-harness')).toBeInTheDocument()
  })

  it('keeps the row\'s own copy on a row main wrote (no ids, no `picked`, no `member`)', () => {
    const el = card({})
    expect(el).toHaveTextContent('FALLBACK')
    expect(screen.getByTestId('error-card-open-agent-harness')).toBeInTheDocument()
  })

  it('names them on a bot\'s card too, beside the bot\'s button', () => {
    const el = card({ harnesses: JSON.stringify(['claude', 'kas']) }, { member: 'reviewer' })
    expect(el).toHaveTextContent(i18nT(`${GN}.capability_tool_limits_unsupported_named`, { setting: 'Codex', harnesses: joined(['kas', 'claude']) }))
    expect(screen.getByTestId('error-card-open-bot')).toBeInTheDocument()
  })
  it('keeps the saved choice\'s row: Kiro CLI as `current` is named', () => {
    const el = card({ picked: 1, harnesses: JSON.stringify(['claude', 'kas', 'kiro']) }, { current: 'kiro' })
    expect(el).toHaveTextContent(i18nT(`${GN}.capability_tool_limits_unsupported_picked_named`, { setting: 'Codex', harnesses: joined(['kas', 'claude', 'kiro']) }))
  })

  it('drops a harness the policy denies (absent from the schema enum)', () => {
    const el = card({ picked: 1, harnesses: JSON.stringify(['claude', 'kas']) }, { enumIds: ['kas', 'kiro', 'codex'] })
    expect(el).toHaveTextContent(i18nT(`${GN}.capability_tool_limits_unsupported_picked_named`, { setting: 'Codex', harnesses: joined(['kas']) }))
    expect(el).not.toHaveTextContent(i18nT(name.claude))
  })

  it('drops a harness whose Use button the page disables (not installed)', () => {
    const el = card({ picked: 1, harnesses: JSON.stringify(['claude', 'kas']) }, { missing: ['claude'] })
    expect(el).toHaveTextContent(i18nT(`${GN}.capability_tool_limits_unsupported_picked_named`, { setting: 'Codex', harnesses: joined(['kas']) }))
    expect(el).not.toHaveTextContent(i18nT(name.claude))
  })

  it('drops a harness this build does not offer, which the page lists with no Use button', () => {
    const el = card({ picked: 1, harnesses: JSON.stringify(['claude', 'kas']) }, { enumIds: ['kas', 'kiro', 'codex'], buildOff: ['claude'] })
    expect(el).toHaveTextContent(i18nT(`${GN}.capability_tool_limits_unsupported_picked_named`, { setting: 'Codex', harnesses: joined(['kas']) }))
    expect(el).not.toHaveTextContent(i18nT(name.claude))
  })

  it('names none, and keeps the button, when every named harness has its Use button disabled', () => {
    const el = card({ picked: 1, harnesses: JSON.stringify(['claude']) }, { missing: ['claude'] })
    expect(el).toHaveTextContent('FALLBACK')
    expect(el).not.toHaveTextContent(i18nT(name.claude))
    expect(screen.getByTestId('error-card-open-agent-harness')).toBeInTheDocument()
  })

  it('names none while the config loads, as the page lists no rows then', () => {
    const el = card({ picked: 1, harnesses: JSON.stringify(['claude', 'kas']) }, { config: 'pending' })
    expect(el).toHaveTextContent('FALLBACK')
  })

  it('names none when the config read fails, as the page shows only its error then', async () => {
    const el = card({ picked: 1, harnesses: JSON.stringify(['claude', 'kas']) }, { config: 'error' })
    await waitFor(() => expect(api.kirocrewConfig).toHaveBeenCalled())
    await new Promise(r => setTimeout(r, 0))
    expect(el).toHaveTextContent('FALLBACK')
  })

  it('names none while the probe is in flight, so a row it would hide is never named', () => {
    const el = card({ picked: 1, harnesses: JSON.stringify(['claude', 'kas', 'kiro']) }, { probe: 'pending' })
    expect(el).toHaveTextContent('FALLBACK')
    expect(el).not.toHaveTextContent(i18nT(name.kiro))
  })

  it('falls open on a refused probe (403), as the page does: the floor and the schema rows are named', async () => {
    const el = card({ picked: 1, harnesses: JSON.stringify(['claude', 'kas', 'kiro']) }, { probe: 'error' })
    await waitFor(() => expect(el).toHaveTextContent(i18nT(`${GN}.capability_tool_limits_unsupported_picked_named`, { setting: 'Codex', harnesses: joined(['kas', 'claude']) })))
    expect(el).not.toHaveTextContent(i18nT(name.kiro))
  })
})
