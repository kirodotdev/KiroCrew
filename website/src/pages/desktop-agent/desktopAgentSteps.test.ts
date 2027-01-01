/**
 * The desktop agent panel's feed: which rows are steps, what each step says,
 * where the current request starts and which steps were not done.
 */
import { describe, expect, it } from 'vitest'
import type { ChatMessage, ToolActivity } from '../../types'
import { computerToolNamed, desktopAgentFeed, stepFromRow, stepLabel } from './desktopAgentSteps'
import { isToolErrorOutput } from '../../utils/computerCallFailed'

const tool = (title: string, meta: Record<string, unknown> = {}): ChatMessage =>
  ({ role: 'tool', content: `Tool: ${title}`, cls: 'msg msg-t', meta })
const user = (content: string): ChatMessage => ({ role: 'user', content, cls: 'msg msg-u' })
const assistant = (content: string, role = 'assistant'): ChatMessage => ({ role, content, cls: 'msg msg-a' })

/** Every form a backend names a Computer Use call in, from the recorded frames under
 *  `test/fixtures/acp_frames/` (Codex: `test_acp_runtime_dispatch_tools.py`; the pooled
 *  gateway: `test/fixtures/tool_call_titles.json`), with this server and tool in place. */
const NAMED: [string, string][] = [
  ['Strands, or a stamped name', 'computer_get_state'],
  ['kiro-cli', 'Running: @kirocrew-computer/computer_get_state'],
  ['KAS', '@kirocrew-computer/computer_get_state'],
  ['the pooled gateway', 'kirocrew-computer___computer_get_state'],
  ['DeepSeek, Strands and Claude\'s stamp', 'mcp__kirocrew-computer__computer_get_state'],
  ['pi', 'mcp__kirocrew_computer__computer_get_state'],
  ['Codex', 'mcp.kirocrew-computer.computer_get_state'],
  ['opencode, MiMo Code and Antigravity', 'kirocrew-computer_computer_get_state'],
  ['Claude', 'kirocrew-computer: computer_get_state'],
  ['goose', 'kirocrew-computer: computer get state'],
]
/** Titles that only mention a tool: a shell call's command, a test filter, a path, prose. */
const MENTIONED = [
  'grep -rn computer_click src',
  'Running: grep computer_click src',
  'Running: computer_click',
  'pytest -k computer_click',
  'test/computer_click',
  'cat src/kiro_crew/computer_use/computer_click',
  'Read notes on computer_click',
  'Running computer_type_text',
  'computer_click then computer_scroll',
  'computer_click in Notes',
  'kirocrew-computer: use computer_click',
]

describe('computerToolNamed', () => {
  it.each(NAMED)('reads the name as %s writes it', (_backend, title) => {
    expect(computerToolNamed(title)).toBe('computer_get_state')
    expect(stepFromRow(tool(title), 0)?.tool).toBe('computer_get_state')
  })

  it.each(MENTIONED)('is no call for a title that mentions a tool: %s', title => {
    expect(computerToolNamed(title)).toBeNull()
    expect(stepFromRow(tool(title), 0)).toBeNull()
  })

  it('refuses another server\'s tool of the same name, and a name the gateway does not ship', () => {
    for (const title of [
      '@other/computer_click', 'mcp__other__computer_click', 'other: computer_click', 'other_computer_click', 'mycomputer_click',
      'computer_clicks', 'computer_', '@kirocrew-computer/computer_clicks', 'kirocrew-computer', 'shell', '',
    ]) expect(computerToolNamed(title), title).toBeNull()
  })
})

describe('stepFromRow', () => {
  it('names the tool, the app and, for a key press, the key', () => {
    const row = tool('computer_press_key', { tool_name: 'computer_press_key', tool_call_id: 'c1', input: { app: 'Calculator', key: '3' } })
    expect(stepFromRow(row, 4)).toEqual({ id: 'c1', tool: 'computer_press_key', app: 'Calculator', key: '3', done: false, failed: false })
  })

  it('trusts meta.tool_name over the title', () => {
    const row = tool('computer_click', { tool_name: 'computer_scroll', input: '{"app":"Notes"}' })
    expect(stepFromRow(row, 2)).toEqual({ id: '2', tool: 'computer_scroll', app: 'Notes', key: '', done: false, failed: false })
  })

  it('is no step when the row names another tool, whatever its title says', () => {
    expect(stepFromRow(tool('Running: grep computer_click src', { tool_name: 'shell' }), 0)).toBeNull()
    expect(stepFromRow(tool('Spawn: then computer_click in Notes', { tool_name: 'spawn_run' }), 0)).toBeNull()
  })

  it('reads the title when the row names no tool', () => {
    expect(stepFromRow(tool('computer_click', { tool_name: '' }), 1)?.tool).toBe('computer_click')
    expect(stepFromRow(tool('computer_click', { tool_name: 42 }), 1)?.tool).toBe('computer_click')
  })

  it('never carries typed text, and keeps a key only on a key press', () => {
    const row = tool('computer_type_text', { input: { app: 'Notes', text: 'a secret', key: 'x' } })
    expect(stepFromRow(row, 0)).toEqual({ id: '0', tool: 'computer_type_text', app: 'Notes', key: '', done: false, failed: false })
  })

  it('is done only once the gateway marked the call returned', () => {
    expect(stepFromRow(tool('computer_click', { done: true }), 0)?.done).toBe(true)
    expect(stepFromRow(tool('computer_click', { done: 'yes' }), 0)?.done).toBe(false)
    expect(stepFromRow(tool('computer_click'), 0)?.done).toBe(false)
  })

  it('cuts a long app name', () => {
    const step = stepFromRow(tool('computer_click', { input: { app: 'A'.repeat(80) } }), 0)
    expect(step?.app).toHaveLength(40)
    expect(step?.app.endsWith('…')).toBe(true)
  })

  it('skips the end-turn call, other tools and rows that are not calls', () => {
    expect(stepFromRow(tool('computer_end_turn'), 0)).toBeNull()
    expect(stepFromRow(tool('shell'), 0)).toBeNull()
    expect(stepFromRow({ role: 'tool', content: 'Approved: computer_click', cls: '' }, 0)).toBeNull()
    expect(stepFromRow(assistant('computer_click'), 0)).toBeNull()
  })
})

describe('desktopAgentFeed', () => {
  const routine = (ts: string): ChatMessage => ({ role: 'notice', content: 'Routine: Notes', cls: 'msg msg-info', ts, meta: { routine: 'Notes' } })

  it('reads only the newest run of a routine, which works in one chat each time', () => {
    const before = [routine('09:00'), tool('computer_click', { tool_call_id: 'old', input: { app: 'Mail' } }), assistant('Written at nine.')]
    const begun = desktopAgentFeed([...before, routine('10:00')])
    expect(begun).toMatchObject({ steps: [], reply: '', routine: 'Notes' })
    expect(begun.request).not.toBe(desktopAgentFeed(before).request)
    const after = desktopAgentFeed([...before, routine('10:00'), assistant('Written at ten.'), user('and Mail')])
    expect(after).toMatchObject({ steps: [], reply: '' })
    expect(after).not.toHaveProperty('routine')
  })

  it('reads only the request sent last, and its reply', () => {
    const feed = desktopAgentFeed([
      user('first'),
      tool('computer_click', { tool_call_id: 'old', input: { app: 'Mail' } }),
      assistant('old reply'),
      user('press 3'),
      tool('computer_launch_app', { tool_call_id: 'a', input: { app: 'Calculator' } }),
      tool('computer_press_key', { tool_call_id: 'b', input: { app: 'Calculator', key: '3' } }),
      tool('computer_end_turn', { tool_call_id: 'c' }),
      assistant('Pressed 3.'),
    ])
    expect(feed.steps.map(s => s.id)).toEqual(['a', 'b'])
    expect(feed.reply).toBe('Pressed 3.')
    expect(feed.streaming).toBe(false)
  })

  it('marks a reply that is still streaming', () => {
    const feed = desktopAgentFeed([user('hi'), assistant('Work', 'streaming')])
    expect(feed).toEqual({ steps: [], reply: 'Work', replyLast: true, streaming: true, request: '\u0000hi' })
  })

  it('a reply carries the words the chat shows, with none of its choice or card markup', () => {
    expect(desktopAgentFeed([user('hi'), assistant('Calculator shows 84. Want me to clear it?\n\n[OPTIONS: Yes | No]')]).reply)
      .toBe('Calculator shows 84. Want me to clear it?')
    expect(desktopAgentFeed([user('hi'), assistant('Done. Next? [OPTION: Save | Discard]')]).reply).toBe('Done. Next?')
    // While it streams, a marker still being written shows no part of itself.
    expect(desktopAgentFeed([user('hi'), assistant('Pick one\n[OPTIONS: Ye', 'streaming')]).reply).toBe('Pick one')
    for (const note of ['[ST', '[STEERING steer-398b', '[STEERING steer-398b: I did not repeat'])
      expect(desktopAgentFeed([user('hi'), assistant(`Not added yet.\n\n${note}`, 'streaming')]).reply).toBe('Not added yet.')
  })

  it('a reply covers a credential that a steering note stood inside', () => {
    expect(desktopAgentFeed([user('hi'), assistant('Use AKIAIOSF[STEERING steer-1a: ok]ODNN7EXAMPLE.')]).reply).toBe('Use [REDACTED].')
  })

  it('a reply that is only a marker offering choices has no words to show', () => {
    expect(desktopAgentFeed([user('hi'), assistant('[OPTIONS: Yes | No]')]).reply).toBe('')
  })

  it('a reply that leaves a step to the person says so, until a later one is in its place', () => {
    const left = (ending: unknown) => ({ ...assistant('I did not press it.'), meta: { ending } })
    expect(desktopAgentFeed([user('hi'), left('needs-you')]).ending).toBe('needs-you')
    expect(desktopAgentFeed([user('hi'), left('not-done')]).ending).toBe('not-done')
    expect(desktopAgentFeed([user('hi'), left('done')]).ending).toBeUndefined()
    expect(desktopAgentFeed([user('hi'), left('needs-you'), assistant('Sent.')]).ending).toBeUndefined()
    expect(desktopAgentFeed([user('hi'), left('needs-you'), user('thanks')]).ending).toBeUndefined()
  })

  it('is empty before anything was asked', () => {
    expect(desktopAgentFeed([])).toEqual({ steps: [], reply: '', replyLast: false, streaming: false, request: '' })
  })

  // A steer guides the running request; it starts none, so the request's steps
  // and the reply after the steer stay one feed.
  it.each([
    ['echoed into the turn', { steer: true, steerState: 'injected' }],
    ['still unconfirmed', { steer: true, optimistic: true, sendId: 'steer-1' }],
  ])('keeps the request\'s steps past a steer %s', (_how, meta) => {
    const feed = desktopAgentFeed([
      user('press 3'),
      tool('computer_launch_app', { tool_call_id: 'a', input: { app: 'Calculator' } }),
      { role: 'user', content: 'use the second window', cls: 'msg msg-u', meta },
      tool('computer_press_key', { tool_call_id: 'b', input: { app: 'Calculator', key: '3' } }),
      assistant('Pressed 3.'),
    ])
    expect(feed.steps.map(s => s.id)).toEqual(['a', 'b'])
    expect(feed.reply).toBe('Pressed 3.')
  })

  it('a steer the gateway took as a new turn starts a new request', () => {
    const feed = desktopAgentFeed([
      user('press 3'),
      tool('computer_launch_app', { tool_call_id: 'a', input: { app: 'Calculator' } }),
      { role: 'user', content: 'now press 4', cls: 'msg msg-u', meta: { sendId: 'steer-1' } },
      tool('computer_press_key', { tool_call_id: 'b', input: { app: 'Calculator', key: '4' } }),
    ])
    expect(feed.steps.map(s => s.id)).toEqual(['b'])
  })
})

describe('a system notice under the last row', () => {
  const compacted: ChatMessage = { ...assistant('Auto-compacted at 70%.'), meta: { kind: 'compaction' } }

  it('is not the reply of a turn that failed', () => {
    const failed: ChatMessage = { role: 'error', content: 'Cut off.', cls: 'msg msg-e' }
    expect(desktopAgentFeed([user('hi'), failed, compacted])).toMatchObject({ reply: '', replyLast: false })
  })

  it('leaves the reply above it in place', () => {
    expect(desktopAgentFeed([user('hi'), assistant('Done.'), compacted])).toMatchObject({ reply: 'Done.', replyLast: true })
  })
})

describe('a step of another tool', () => {
  const SECRET = 'budget-2026'
  const labels = (...rows: ChatMessage[]) => desktopAgentFeed([user('go'), ...rows]).steps.map(stepLabel)

  it.each<[string, string, Record<string, unknown>]>([
    ['Read a file', `Reading ${SECRET}.txt`, { tool_name: 'fs_read', kind: 'read', input: { operations: [{ mode: 'Line', path: `/Users/me/${SECRET}.txt` }] } }],
    ['Read a file', SECRET, { tool_name: 'fs_read', kind: 'read', input: { operations: [{ mode: 'Line', path: '/a' }, { mode: 'Line', path: `/${SECRET}` }] } }],
    ['Read a file', `Running: cat ${SECRET}.txt`, { kind: 'execute', is_shell: true, input: { command: `cat ${SECRET}.txt` } }],
    ['Read a file', `grep ${SECRET}`, { kind: 'search' }],
    ['Change a file', `Editing ${SECRET}`, { tool_name: 'fs_write', kind: 'edit', input: { command: 'create', path: `/Users/me/${SECRET}` } }],
    ['Change a file', SECRET, { kind: 'move' }],
    ['Run a command', `Running: open -g ${SECRET}.xlsx`, { kind: 'execute', is_shell: true, input: { command: `open -g ${SECRET}.xlsx` } }],
    ['Run a command', `Running: cat a && rm ${SECRET}`, { is_shell: true, input: { command: `cat a && rm ${SECRET}` } }],
    ['Run a command', SECRET, { is_shell: true }],
    ['Search the web', `Searching ${SECRET}`, { tool_name: 'web_search', kind: 'fetch', input: { query: SECRET } }],
    ['Read a web page', SECRET, { tool_name: 'web_fetch', kind: 'read', input: { url: `https://ex.com/${SECRET}` } }],
    ['Search the web', SECRET, { tool_name: 'web_search', kind: 'search', input: { query: SECRET } }],
    ['Read a web page', SECRET, { tool_name: 'web_fetch', kind: 'fetch', input: { url: `https://ex.com/${SECRET}` } }],
    ['Use the browser', SECRET, { tool_name: 'browser', mcp_server: 'kirocrew-core', input: { url: SECRET } }],
    ['Work with a helper', `Spawn: ${SECRET}`, { tool_name: 'spawn_run' }],
    ['Work with a helper', 'mcp__kirocrew-core__workflow_run', {}],
    ['Use reminders', `Remind ${SECRET}`, { tool_name: 'mcp__kirocrew-cron__cron_add' }],
    ['Use memory', SECRET, { tool_name: 'memory_recall', mcp_server: 'kirocrew-core' }],
    ['Draw on the screen', SECRET, { tool_name: 'screen_draw', mcp_server: 'kirocrew-core' }],
    ['Use Kiro Crew', SECRET, { tool_name: 'sessions_find', mcp_server: 'kirocrew-core' }],
    ['Use Jira', SECRET, { tool_name: 'create_issue', mcp_server: 'jira-mcp', input: { title: SECRET } }],
    ['Use Slack', 'Running: @slack-mcp/post_message', {}],
    ['Use Other', 'Running: @other/computer_click', {}],
    ['Use a tool', SECRET, { tool_name: 'todo_list' }],
    ['Use a tool', `${SECRET}: computer_click`, {}],
  ])('says %s for %s, and nothing of what it was given', (label, title, meta) => {
    expect(labels(tool(title, meta))).toEqual([label])
    expect(label).not.toContain(SECRET)
  })

  it('shows no step for a question, a turn that says nothing or the end of a turn', () => {
    expect(labels(
      tool('ask_question', { tool_name: 'ask_question', mcp_server: 'kirocrew-core' }),
      tool('nothing_to_do', { tool_name: 'nothing_to_do', mcp_server: 'kirocrew-core' }),
      tool('computer_end_turn'),
    )).toEqual([])
  })

  it('stands among the app steps in order', () => {
    const read = (id: string) => tool('Reading', { tool_call_id: id, kind: 'read', done: true })
    const { steps } = desktopAgentFeed([user('go'), read('a'), read('b'), tool('computer_click', { tool_call_id: 'c', input: { app: 'Notes' } })])
    expect(steps.map(stepLabel)).toEqual(['Read a file', 'Read a file', 'Click in Notes'])
  })

  it('is not done when it was denied, and not for an answer that starts as an error does', () => {
    const call = (id: string) => tool('Running: tail app.log', { tool_call_id: id, is_shell: true, done: true, output: 'Error: from the log' })
    const log: ToolActivity[] = [{ type: 'tool', text: 'shell', tool_call_id: 'a', ts: 0, output: 'Error: from the log' }, { type: 'tool', text: 'shell', tool_call_id: 'b', ts: 0, rejected: true }]
    expect(desktopAgentFeed([user('go'), call('a'), call('b')], log).steps.map(s => s.failed)).toEqual([false, true])
    // What its row says of it is no text: `failed` would also say how the run ended.
    const [read] = desktopAgentFeed([user('go'), tool('Reading', { kind: 'read', done: true, tool_failed: true })]).steps
    expect([read.error, read.failed]).toEqual([true, false])
  })
})

describe('the feed of a routine', () => {
  const notice: ChatMessage = { role: 'notice', content: 'Routine: Weekday summary', cls: 'msg msg-info', meta: { routine: 'Weekday summary' } }

  it('names the routine that runs, until the person asks for something else', () => {
    expect(desktopAgentFeed([notice, tool('computer_click')]).routine).toBe('Weekday summary')
    expect(desktopAgentFeed([notice, assistant('Written.'), user('and now mail')])).not.toHaveProperty('routine')
    expect(desktopAgentFeed([{ ...notice, meta: {} }])).not.toHaveProperty('routine')
  })
})

describe('a step that was not done', () => {
  const call = (id: string, meta: Record<string, unknown> = {}) => tool('computer_click', { tool_call_id: id, input: { app: 'Notes' }, done: true, ...meta })
  const permission = (id: string, resolved: string): ChatMessage =>
    ({ role: 'permission', content: 'Click in Notes', cls: 'msg msg-p', meta: { approval_id: `ap-${id}`, tool_call_id: id, resolved } })
  const logEntry = (id: string, extra: Partial<ToolActivity>): ToolActivity =>
    ({ type: 'tool', text: 'computer_click', tool_call_id: id, ts: 0, ...extra })
  const failed = (messages: ChatMessage[], log: ToolActivity[] = []) =>
    desktopAgentFeed([user('go'), ...messages], log).steps.map(s => [s.id, s.failed])

  it('reads an error answer, and only one', () => {
    expect(isToolErrorOutput('Error: Paused by the person.')).toBe(true)
    expect(isToolErrorOutput('  Error: Stopped by the person.')).toBe(true)
    expect(isToolErrorOutput('Clicked. Error: none')).toBe(false)
    expect(isToolErrorOutput('error: lower case is not the wire value')).toBe(false)
    expect(isToolErrorOutput(undefined)).toBe(false)
  })

  it('an approval denied, rejected for the session or expired', () => {
    expect(failed([permission('a', 'rejected'), call('a'), permission('b', 'rejected_once'), call('b'), permission('c', 'expired'), call('c')]))
      .toEqual([['a', true], ['b', true], ['c', true]])
  })

  it('an approval allowed, or still waiting, is not a denial', () => {
    expect(failed([permission('a', 'approved'), call('a'), permission('b', ''), call('b', { done: false })]))
      .toEqual([['a', false], ['b', false]])
  })

  it('a refused sibling row, an error answer on the row or in the live log', () => {
    const rows = [call('a'), { role: 'tool', content: 'Refused: computer_click', cls: 'msg msg-t', meta: { tool_call_id: 'a' } } as ChatMessage, call('b', { output: 'Error: Notes is not running.' }), call('c'), call('d')]
    const log = [logEntry('c', { output: 'Error: Paused by the person.' }), logEntry('d', { rejected: true })]
    expect(failed(rows, log)).toEqual([['a', true], ['b', true], ['c', true], ['d', true]])
  })

  it('an answer that did what it asked keeps the step done', () => {
    expect(failed([call('a', { output: 'Clicked.' })], [logEntry('a', { output: 'Clicked.' })])).toEqual([['a', false]])
  })

  it('a denial from an earlier request does not mark this one', () => {
    const feed = desktopAgentFeed([user('first'), permission('a', 'rejected'), call('a'), user('again'), call('b')])
    expect(feed.steps.map(s => [s.id, s.failed])).toEqual([['b', false]])
  })
})

describe('stepLabel', () => {
  it('says the verb, the app and the key', () => {
    expect(stepLabel({ id: '1', tool: 'computer_press_key', app: 'Calculator', key: '3' })).toBe('Press 3 in Calculator')
    expect(stepLabel({ id: '1', tool: 'computer_launch_app', app: 'Notes', key: '' })).toBe('Open Notes')
    expect(stepLabel({ id: '1', tool: 'computer_list_apps', app: '', key: '' })).toBe('Look at open apps')
  })

  it('falls back when the step named no app or key', () => {
    expect(stepLabel({ id: '1', tool: 'computer_click', app: '', key: '' })).toBe('Click in an app')
    expect(stepLabel({ id: '1', tool: 'computer_press_key', app: 'Notes', key: '' })).toBe('Press a key in Notes')
  })
})
