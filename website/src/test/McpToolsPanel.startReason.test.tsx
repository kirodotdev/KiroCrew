/**
 * A failed row whose cause Kiro Crew named says only "Select Ask the agent";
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

import { DropdownMenu, DropdownMenuContent, DropdownMenuItem } from '../components/ui/dropdown-menu'
import McpToolsPanel from '../pages/chat/McpToolsPanel'

const ABS = '/Users/me/tools/my-server'
const detail = (id: string, command: string, step: string) =>
  `Case: ${id}. Server: my-server. Command as written: ${command}. What to do: ${step}`

// [case id, row text, command as written, the step the prompt must carry]
const CASES: Array<[string, string, string, string]> = [
  [
    'command-not-on-path',
    'Kiro Crew could not find the command my-server. Select Ask the agent to locate it.',
    'my-server',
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
    'stopped-before-answer',
    'the server stopped before it answered. Select Ask the agent to find out why.',
    'my-server',
    "Run the server's configured command, with its arguments, in a terminal to read its error.",
  ],
]

function mountRow(row: string, failureDetail?: string, inMenu = false) {
  const panel = (
    <McpToolsPanel
      servers={[{ name: 'my-server', enabled: true }]}
      toolsByServer={{}}
      loaded={new Set()}
      toolSearchOn={false}
      loading={false}
      menuItem={inMenu ? DropdownMenuItem : undefined}
      sessionReport={{
        configured: ['my-server'],
        ready: [],
        failed: ['my-server'],
        awaiting_auth: [],
        failures: { 'my-server': row },
        ...(failureDetail ? { failure_details: { 'my-server': failureDetail } } : {}),
      }}
    />
  )
  return render(
    inMenu ? (
      <DropdownMenu open>
        <DropdownMenuContent>{panel}</DropdownMenuContent>
      </DropdownMenu>
    ) : (
      panel
    ),
  )
}

function renderRow(row: string, failureDetail?: string) {
  mountRow(row, failureDetail)
  fireEvent.click(screen.getByRole('button', { name: 'Ask the agent' }))
  expect(sent).toHaveLength(1)
  return sent[0]
}

describe('McpToolsPanel: a named start failure hands its step to the agent', () => {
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

  it('in a menu the hand-off is its own menu item, after a passive notice', () => {
    const [id, row, command, step] = CASES[0]
    render(
      <DropdownMenu open>
        <DropdownMenuContent>
          <McpToolsPanel
            servers={[{ name: 'my-server', enabled: true }]}
            toolsByServer={{}}
            loaded={new Set()}
            toolSearchOn={false}
            loading={false}
            menuItem={DropdownMenuItem}
            sessionReport={{
              configured: ['my-server'],
              ready: [],
              failed: ['my-server'],
              awaiting_auth: [],
              failures: { 'my-server': row },
              failure_details: { 'my-server': detail(id, command, step) },
            }}
          />
        </DropdownMenuContent>
      </DropdownMenu>,
    )
    expect(screen.queryByRole('button', { name: 'Ask the agent' })).toBeNull()
    const item = screen.getByRole('menuitem', { name: /Ask the agent/ })
    const notice = document.getElementById(item.getAttribute('aria-describedby') ?? '')
    expect(notice?.textContent).toContain(row)
    fireEvent.click(item)
    expect(sent).toHaveLength(1)
    expect(sent[0]).toContain(`Case: ${id}.`)
    expect(sent[0]).toContain(step)
  })

  // The row itself says "Start a new chat.", a step the user takes; an
  // "Ask the agent" link beside it would point at a step the row does not name.
  const LAUNCH_ROW = 'Kiro Crew could not read its launch file. Start a new chat.'
  const LAUNCH_DETAIL = detail('launch-file-unreadable', '(none)', LAUNCH_ROW)

  it.each([false, true])('launch-file-unreadable has no hand-off (in a menu: %s)', inMenu => {
    mountRow(LAUNCH_ROW, LAUNCH_DETAIL, inMenu)
    expect(screen.getByText(`Failed to start in this session: ${LAUNCH_ROW}`)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /Ask the agent/ })).toBeNull()
    expect(screen.queryByRole('menuitem', { name: /Ask the agent/ })).toBeNull()
  })

  it.each(CASES)('%s keeps its hand-off as a button and as a menu item', (id, row, command, step) => {
    const { unmount } = mountRow(row, detail(id, command, step))
    expect(screen.getByRole('button', { name: 'Ask the agent' })).toBeInTheDocument()
    unmount()
    mountRow(row, detail(id, command, step), true)
    expect(screen.getByRole('menuitem', { name: /Ask the agent/ })).toBeInTheDocument()
  })

  it('a row with no detail keeps the plain prompt of its message', () => {
    const prompt = renderRow('MCP error -32000: Connection closed')
    expect(prompt).toContain('Failed to start in this session: MCP error -32000: Connection closed')
    expect(prompt).not.toContain('Case:')
  })
})
