/**
 * #62458: a failed row whose cause Kiro Crew named says only "Select Ask the agent";
 * that button's prompt must carry the case, the command as written and the real
 * step (`failure_details`), so the agent it opens can do the step.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'

const sent = vi.hoisted(() => [] as string[])
vi.mock('../utils/errorReport', async importOriginal => ({
  ...(await importOriginal<typeof import('../utils/errorReport')>()),
  isGatewayConnected: () => true,
  sendErrorToChat: (prompt: string) => {
    sent.push(prompt)
    return true
  },
}))

import McpToolsPanel from '../pages/chat/McpToolsPanel'

const ABS = '/Users/me/.aim/mcp-servers/builder-mcp'
const detail = (id: string, command: string, step: string) =>
  `Case: ${id}. Server: builder-mcp. Command as written: ${command}. What to do: ${step}`

// [case id, row text, command as written, the step the prompt must carry]
const CASES: Array<[string, string, string, string]> = [
  [
    'command-not-on-path',
    'Kiro Crew could not find the command builder-mcp. Select Ask the agent to locate it.',
    'builder-mcp',
    "Add the folder that holds it to the mcp.extra_path_dirs setting in Kiro Crew's config.json, then restart Kiro Crew.",
  ],
  [
    'file-missing',
    `the file ${ABS} does not exist. Select Ask the agent to correct the path.`,
    ABS,
    'Correct the command path in the agent file, then start a new chat.',
  ],
  [
    'file-not-executable',
    `the file ${ABS} is not allowed to run. Select Ask the agent to fix it.`,
    ABS,
    'Set its executable bit (chmod +x), then start a new chat.',
  ],
  [
    'launch-file-unreadable',
    'Kiro Crew could not read its launch file. Start a new chat.',
    '(none)',
    'Kiro Crew could not read its launch file. Start a new chat.',
  ],
  [
    'stopped-before-answer',
    'the server stopped before it answered. Select Ask the agent to find out why.',
    'builder-mcp',
    'Run builder-mcp in a terminal to read its error.',
  ],
]

function renderRow(row: string, failureDetail?: string) {
  render(
    <McpToolsPanel
      servers={[{ name: 'builder-mcp', enabled: true }]}
      toolsByServer={{}}
      loaded={new Set()}
      toolSearchOn={false}
      loading={false}
      sessionReport={{
        configured: ['builder-mcp'],
        ready: [],
        failed: ['builder-mcp'],
        awaiting_auth: [],
        failures: { 'builder-mcp': row },
        ...(failureDetail ? { failure_details: { 'builder-mcp': failureDetail } } : {}),
      }}
    />,
  )
  fireEvent.click(screen.getByRole('button', { name: 'Ask the agent' }))
  expect(sent).toHaveLength(1)
  return sent[0]
}

describe('McpToolsPanel: a named start failure hands its step to the agent (#62458)', () => {
  beforeEach(() => {
    sent.length = 0
  })

  it.each(CASES)('%s: the prompt carries the case, the command and the step', (id, row, command, step) => {
    const prompt = renderRow(row, detail(id, command, step))
    expect(screen.getByText(`Failed to start in this session: ${row}`)).toBeInTheDocument()
    expect(prompt).toContain(`Failed to start in this session: ${row}`)
    expect(prompt).toContain(`Case: ${id}.`)
    expect(prompt).toContain(`Command as written: ${command}.`)
    expect(prompt).toContain(step)
  })

  it('a row with no detail keeps the plain prompt of its message', () => {
    const prompt = renderRow('MCP error -32000: Connection closed')
    expect(prompt).toContain('Failed to start in this session: MCP error -32000: Connection closed')
    expect(prompt).not.toContain('Case:')
  })
})
