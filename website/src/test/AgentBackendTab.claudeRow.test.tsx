/**
 * Settings > Agent Harness: the words only the open Claude Code row uses. Another
 * agent with the same data keeps the shared ones.
 */
import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { cleanup, screen, waitFor, within } from '@testing-library/react'

const mockApi = vi.hoisted(() => ({
  kirocrewConfig: vi.fn(),
  acpBackends: vi.fn(),
  kasLoginStatus: vi.fn(),
  kiroPrerequisite: vi.fn(),
  members: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: mockApi }))
vi.mock('../components/settingRef/useConfigSchema', () => ({
  useConfigSchema: () => schemaWith(['kas', 'claude', 'codex']),
}))

import { card, highlight, probeRow, row, schemaWith, wrap } from './AgentBackendTabTestUtils'

const line = (id: string, available = true) => ({ id, available })
const signsIn = (run: string) => ({ sign_in_remedy: `Remedy ${run}`, signs_in_separately: true, sign_in_steps: [run] })
/** What the server sends for Claude Code; the same data is given to another agent below. */
const data = card({
  capabilities: [
    'crew_tools', 'member_thread_tools', 'side_chat_tools', 'mid_turn_steer', 'manual_compact',
    'reasoning_effort', 'model_switch',
  ].map(id => line(id)),
  details: [line('member_saved_agent'), line('subagent_continuation', false), line('markdown_agents', false)],
  operator_notes: ['own_credential_store'],
  tool_approval: 'seeded_settings',
  mcp: { per_tool_deny: 'settings-file', ineffective: ['auto_approve', 'hooks_pre_tool_use'] },
})
const backends = (claude: Record<string, unknown> = {}) => ({
  backends: [
    probeRow('kas', card()),
    probeRow('claude', { auth: signsIn('claude'), ...data, ...claude }),
    probeRow('codex', { auth: signsIn('codex login'), ...data }),
  ],
})

beforeEach(() => {
  mockApi.kirocrewConfig.mockResolvedValue({ agent: { acp_backend: 'kas' } })
  mockApi.kasLoginStatus.mockResolvedValue({ authenticated: true })
  mockApi.kiroPrerequisite.mockResolvedValue({})
  mockApi.members.mockResolvedValue({ members: [] })
  mockApi.acpBackends.mockResolvedValue(backends())
})
afterEach(cleanup)

const open = async (name: string) => {
  wrap()
  await waitFor(() => expect(row(name)).toBeInTheDocument())
  await waitFor(() => expect(within(row(name)).queryByText(/Installed|Check failed/)).not.toBeNull())
  highlight(name)
  return screen.getByTestId('agent-harness-detail')
}
const items = (el: Element) => [...el.querySelectorAll('li')].map(li => li.textContent)

it('says each thing about Claude Code once, in its own words', async () => {
  const detail = await open('Claude Code')
  expect(within(detail).getByTestId('agent-harness-description')).toHaveTextContent(
    /^Claude Code uses its own sign-in, not your Kiro account\.$/)
  expect(within(detail).getByTestId('agent-harness-sign-in')).toHaveTextContent(
    "To sign in, run claude in a terminal on the computer that runs this Crew. If you have access to this Crew's Terminal panel, you can run it there.")
  expect(within(detail).getByTestId('agent-harness-about-summary').textContent).toBe(
    'About Claude Code\u00a0· 7 of 7 main features\u00a0· Some tools may run without asking')
  expect(within(detail).getByText(/normally needs approval/).textContent).toBe(
    "Claude Code normally needs approval before it runs commands, changes files or opens web pages. It reads files, and uses other tools your Claude settings allow, without asking. Kiro Crew doesn't check or log those. If Claude Code's Auto mode is on, Claude may approve commands, file changes and web pages without asking you.")
  expect(within(detail).getByText('Main features')).toBeInTheDocument()
  expect(within(detail).getByText('Other features')).toBeInTheDocument()
  const ignored = within(detail).getByText(/These Kiro Crew agent settings don't work with Claude Code:/)
  expect(items(ignored)).toEqual([
    "Auto-approve in a Bot's settings, under Approvals: these tools can still ask first.",
    "preToolUse hooks in the agent's config file: these don't run.",
  ])
  expect(items(detail).slice(0, 9)).toEqual([
    'Available.Kiro Crew tools work in the chat',
    'Available.Bots can open and manage other chats',
    'Available.Side Chat can look things up',
    'Available.You can add a message while it works',
    'Available./compact shortens a long chat',
    'Available.Thinking effort can be changed',
    'Available.The model can be changed in a chat',
    'Available.Bots load their saved settings',
    'Not available.Agents from markdown (.md) files work',
  ])
  // The sign-in remedy, the store note, the approval sentence and "is installed" repeat it.
  expect(detail.textContent).not.toMatch(/Remedy|Signs in with its own file|took effect|is installed|safety note/)
})

it('keeps the sign-in steps when the install check failed, since a pick is still possible', async () => {
  mockApi.acpBackends.mockResolvedValue(backends({ installed: 'unknown' }))
  const detail = await open('Claude Code')
  expect(within(detail).getByTestId('agent-harness-sign-in')).toHaveTextContent('run claude in a terminal')
})

it('leaves the words of another agent with the same data alone', async () => {
  const detail = await open('OpenAI Codex')
  for (const text of [
    'To sign in, run codex login in a terminal on the gateway host.', 'OpenAI Codex is installed.', 'Remedy codex login',
    '7 of 7 features', '1 safety note', 'Bot chats get session tools', 'The /compact command works',
    'Other differences (not counted)', 'A subagent chat can be picked up later', 'Signs in with its own file',
    'These settings in your agent config file will not take effect on OpenAI Codex',
  ]) expect(detail.textContent).toContain(text)
  expect(within(detail).queryByText('Experimental')).toBeNull()
  expect(within(row('OpenAI Codex')).getByText('Experimental')).toBeInTheDocument()
})

it('lets row badges wrap below the full harness name', async () => {
  mockApi.kirocrewConfig.mockResolvedValue({ agent: { acp_backend: 'claude' } })
  await open('Claude Code')
  const label = within(row('Claude Code')).getByText('Claude Code')
  const badges = within(row('Claude Code')).getByText('Experimental').parentElement
  expect(label).not.toHaveClass('truncate')
  expect(label).toHaveClass('shrink-0')
  expect(label.parentElement).toHaveClass('flex-wrap')
  expect(badges?.parentElement).toBe(label.parentElement)
  expect(badges).toHaveClass('flex-wrap', 'max-w-full')
})

it.each(['Claude Code', 'OpenAI Codex'])('describes %s as installed and experimental', async name => {
  await open(name)
  expect(row(name)).toHaveAccessibleDescription('Installed and Experimental')
})

it('shows Experimental on closed rows without a probe and only once when opened', async () => {
  mockApi.acpBackends.mockResolvedValue({ backends: [] })
  wrap()
  await waitFor(() => expect(row('Claude Code')).toBeInTheDocument())
  for (const name of ['Claude Code', 'OpenAI Codex']) {
    expect(row(name)).toHaveAttribute('aria-expanded', 'false')
    expect(within(row(name)).getByText('Experimental')).toBeInTheDocument()
    highlight(name)
    expect(within(screen.getByTestId('agent-harness-detail')).queryByText('Experimental')).toBeNull()
    expect(within(row(name)).getByText('Experimental')).toBeInTheDocument()
  }
})

it.each([
  ['a security note', { security_notes: ['host_credential_to_child'] }],
  ['another limit it ignores', { mcp: { per_tool_deny: 'settings-file', ineffective: ['auto_approve', 'hooks_pre_tool_use', 'denied_tools'] } }],
])('counts %s in the closed summary of Claude Code', async (_what, sent) => {
  mockApi.acpBackends.mockResolvedValue(backends(sent))
  await open('Claude Code')
  expect(screen.getByTestId('agent-harness-about-summary').textContent).toContain('1 safety note')
})
