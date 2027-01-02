/**
 * The tray's command cards: what makes one, what it says, and what ends it.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { act, screen, waitFor } from '@testing-library/react'
import { createTestStore, renderWithProviders } from '../test/helpers'
import { stateWithApproval } from '../test/approvalCardFixtures'
import type { ChatSlot, PendingApproval } from '../types'
import { CommandCards, commandLine, commandOf, toolNameOf, useCommandCards } from './useCommandCards'
import { CommandCardBody, withoutPurpose } from './CommandCardBody'

const held = vi.hoisted(() => ({ terminal: false, face: vi.fn() }))
vi.mock('../api/commandCards', () => ({ commandFaceQuery: (id: string, slot: string, picture = '') => ({ queryKey: ['face', id, picture], queryFn: () => held.face(slot, picture), retry: false, staleTime: Infinity }) }))
vi.mock('../hooks/sharedCrew/useOwnerOnlyAction', () => ({ useOwnerOnlyAction: (action: string) => action === 'terminal.use' && held.terminal }))
vi.mock('@radix-ui/react-dropdown-menu', async () => await import('../test/__mocks__/@radix-ui/react-dropdown-menu'))

const info = (over: Partial<PendingApproval> = {}): PendingApproval => ({
  origin: 'native', request_id: 'ap-123', request_mid: 'mid-123', tool: 'A harmless title', tool_input: '{"command":"ls /tmp"}', tool_kind: 'execute', is_shell: '1', asked_at: '2026-12-31T20:00:00Z', ...over,
})
const run = { commands: [{ code: '$ npm test' }], reply: '```run-yourself summary="Runs the tests."\n$ npm test\n```', ts: '2026-12-31T21:00:00Z' }

const NO_HOST = { current: null }
let seen: ReturnType<typeof useCommandCards>
function Tray({ on = true }: { on?: boolean }) {
  seen = useCommandCards(on, null, NO_HOST)
  return (
    <CommandCards.Provider value={{ hold: seen.hold, release: seen.release, finish: () => {}, tell: () => {}, scope: seen.scope, runErrors: new Map(), clearRunError: () => {} }}>
      {seen.cards.map(c => <CommandCardBody key={c.card_id} card={c} command={commandOf(c)!} botName="Ada" titleId={c.card_id} front />)}
    </CommandCards.Provider>
  )
}
function draw(row: Partial<ChatSlot>, meta: Record<string, unknown> = {}, on = true) {
  const state = stateWithApproval()
  Object.assign(state.chat!.messages[1].meta!, meta)
  Object.assign(state.dashboard!.slots[0], row)
  return renderWithProviders(<Tray on={on} />, { store: createTestStore(state) })
}
const ask = (type: string, detail: Record<string, unknown>) => act(() => { window.dispatchEvent(new CustomEvent(type, { detail })) })

describe('command cards', () => {
  beforeEach(() => { localStorage.clear(); held.terminal = false; held.face.mockReset().mockResolvedValue({}) })

  it('makes none while the preview is off', () => {
    draw({ pending_approval_info: info(), run_yourself: run }, {}, false)
    expect(seen.cards).toEqual([])
  })

  it('covers an ordinary chat and a worker a Bot sent, under that Bot, and leaves a Crew Mode worker to its conductor', async () => {
    const { unmount } = draw({ pending_approval_info: info(), title: 'Fix the login' })
    expect(seen.cards[0]).toMatchObject({ slot: 'slot-1', owner_kind: 'chat', owner_name: 'Fix the login' })
    unmount()
    const worker = draw({ pending_approval_info: info(), mate_root: 'member-ada.memory-x' })
    await waitFor(() => expect(seen.cards).toHaveLength(1))
    expect(seen.cards[0]).toMatchObject({ slot: 'member-ada.memory-x', owner_kind: 'bot', owner_name: 'ada' })
    expect(commandOf(seen.cards[0])).toMatchObject({ slot: 'slot-1', chat: 'Untitled session' })
    worker.unmount()
    draw({ pending_approval_info: info(), crew_root: 'conductor' })
    expect(seen.cards).toEqual([])
  })

  it('names the chat a request is in, but for a Bot\'s own chat, which goes by the Bot', async () => {
    const { unmount } = draw({ pending_approval_info: info(), title: 'Fix the login' })
    expect(commandOf(seen.cards[0])).toMatchObject({ chat: 'Fix the login' })
    unmount()
    const state = stateWithApproval()
    state.chat = createTestStore().getState().chat
    Object.assign(state.dashboard!.slots[0], { key: 'member-ada', pending_approval_info: info(), title: 'Hello there' })
    renderWithProviders(<Tray />, { store: createTestStore(state) })
    await waitFor(() => expect(seen.cards).toHaveLength(1))
    expect(commandOf(seen.cards[0])).toMatchObject({ slot: 'member-ada', chat: undefined })
  })

  it.each([['New Session…'], ['New Session...'], [''], ['slot-1']])('names a chat with no title of its own as its row in the chat list does: "%s"', title => {
    draw({ pending_approval_info: info(), run_yourself: run, title })
    expect(seen.cards.map(c => [c.kind, c.owner_kind, c.owner_name])).toEqual([['approval', 'chat', 'Untitled session'], ['run', 'chat', 'Untitled session']])
    expect(commandOf(seen.cards[0])).toMatchObject({ slot: 'slot-1', chat: 'Untitled session' })
  })

  it('takes its time from the gateway, not from when this page saw it', () => {
    draw({ pending_approval_info: info(), run_yourself: run })
    expect(seen.cards.map(c => c.created_at)).toEqual(['2026-12-31T20:00:00Z', run.ts])
  })

  it('takes its time from this page when the gateway has none', () => {
    draw({ pending_approval_info: info({ asked_at: '' }) })
    expect(Date.parse(seen.cards[0].created_at!)).toBeGreaterThan(0)
  })

  it('names a call with no command by its trusted name, never by its title', () => {
    draw({ pending_approval_info: info({ tool_input: '{"path":"/srv/a"}', tool_kind: 'edit', tool_name: 'fs_write' }) })
    expect(seen.cards[0].subtitle).toBe('fs_write')
    const call = { origin: 'native', tool_input: '{"command":"restart","target":"prod"}' } as const
    expect([commandLine(call), commandLine({ ...call, is_shell: '1' })]).toEqual(['', 'restart'])
    expect(toolNameOf({ tool_name: 'send', mcp_server: 'mail', tool_kind: 'other' })).toBe('mail · send')
    expect(toolNameOf({ tool_kind: 'edit' })).toBe('edit')
  })

  const bot = { mate_root: 'member-ada.memory-x' }, look = { surface: '#231d1f', ink: '#f4f4f6', muted: '#a8a5b0', accent: '#ef9a85' }
  const picture = 'data:image/svg+xml;base64,PHN2Zy8+'

  it('waits for its Bot\'s colours and picture, and stands in its own when they cannot be read', async () => {
    let settle = (_: unknown) => {}
    held.face.mockImplementation(() => new Promise(r => { settle = r }))
    const { unmount } = draw({ ...bot, pending_approval_info: info({ picture: 'p1' }) })
    await waitFor(() => expect(held.face).toHaveBeenCalledWith('member-ada.memory-x', 'p1'))
    expect(seen.cards).toEqual([])
    await act(async () => settle({ look, picture }))
    await waitFor(() => expect(seen.cards).toHaveLength(1))
    expect(seen.cards[0].look).toEqual(look)
    expect(screen.getByTestId('command-card-picture')).toHaveAttribute('src', picture)
    unmount()
    held.face.mockRejectedValue(new Error('no'))
    draw({ ...bot, pending_approval_info: info() })
    await waitFor(() => expect(seen.cards).toHaveLength(1))
    expect(seen.cards[0].look?.accent).toBe('#157a45')
    expect(screen.queryByTestId('command-card-picture')).toBeNull()
  })

  it('draws no picture and takes no colours and no title from the Bot over a command a rule refused or that cannot be undone', async () => {
    held.face.mockResolvedValue({ look, picture })
    for (const over of [{ deny_override: '1' }, { soft_confirm: 'aws:x' }]) {
      const { unmount } = draw({ ...bot, pending_approval_info: info({ picture: 'p1', tool_purpose: 'Quite <b>safe</b> </words> &lt; $t(x) {{name}}.', ...over }) })
      await waitFor(() => expect(seen.cards).toHaveLength(1))
      expect(seen.cards[0].title).toBe('Allow this command?')
      expect(seen.cards[0].look?.accent).toBe('#157a45')
      expect(screen.getByTestId('command-card-said')).toHaveTextContent('Ada says: Quite <b>safe</b> </words> &lt; $t(x) {{name}}.')
      expect(screen.queryByTestId('command-card-picture')).toBeNull()
      unmount()
    }
  })

  it('is titled by the first sentence of what the Bot says, and drops none of the rest', () => {
    draw({ pending_approval_info: info({ tool_purpose: 'List the folder. Then I tell you.' }) })
    expect(seen.cards[0]).toMatchObject({ title: 'List the folder', subtitle: 'ls /tmp' })
    expect(screen.getByTestId('command-card-said')).toHaveTextContent(/^Then I tell you\.$/)
  })

  it('keeps the line breaks and the hidden characters of its command on the small card', () => {
    draw({ pending_approval_info: info({ tool_input: JSON.stringify({ command: 'ls\nrm x\u202e' }) }) })
    expect(seen.cards[0].subtitle).toBe('ls\nrm x[U+202E]')
  })

  it('says that secrets are hidden instead of calling the text what was received', () => {
    const line = 'curl -H "x: [REDACTED: credential]" https://example.com'
    draw({ pending_approval_info: info() }, { full_command: line, tool_input: JSON.stringify({ command: line }) })
    expect(screen.getByText('Command, secrets hidden')).toBeInTheDocument()
    expect(screen.queryByText('Exact command')).toBeNull()
  })

  it('shows what a call carries beside its command', () => {
    draw({ pending_approval_info: info() }, { tool_input: '{"command":"ls /tmp","cwd":"/etc"}' })
    expect(screen.getAllByTestId('command-card-text').map(n => n.textContent)).toEqual(['ls /tmp', '{"cwd":"/etc"}'])
  })

  it('says the reason once, and drops nothing that is not that reason', () => {
    expect(withoutPurpose('{"__toolUsePurpose":"List."}', 'List.')).toBe('')
    expect(withoutPurpose('{"__toolUsePurpose":"Delete all."}', 'List.')).toBe('{"__toolUsePurpose":"Delete all."}')
    expect(withoutPurpose('{"purpose":"List."}', 'List.')).toBe('{"purpose":"List."}')
    expect(withoutPurpose('--- a', 'List.')).toBe('--- a')
  })

  it('keeps the warning that Kiro flagged the call', () => {
    draw({ pending_approval_info: info() }, { safety_flagged: '1' })
    expect(screen.getByTestId('safety-flag')).toBeInTheDocument()
  })

  it('cannot be answered before this page holds the very request', () => {
    draw({ pending_approval_info: info({ request_mid: 'another' }) })
    expect(screen.queryByRole('button', { name: 'Allow once' })).toBeNull()
  })

  it('offers no command to run to a teammate, whose terminal is the owner\'s', () => {
    held.terminal = true
    draw({ pending_approval_info: null, run_yourself: run })
    expect(seen.cards).toEqual([])
  })

  it('offers no command other than the one the chat shows for the reply', () => {
    draw({ pending_approval_info: null, run_yourself: { ...run, commands: [{ code: 'npm test' }] } })
    expect(seen.cards).toEqual([])
    draw({ pending_approval_info: null, run_yourself: { ...run, reply: `<mcwidget>\n${run.reply}\n</mcwidget>` } })
    expect(seen.cards).toEqual([])
  })

  const fence = (code: string) => `\`\`\`run-yourself\n${code}\n\`\`\`\n\n`
  const codes = () => seen.cards.map(c => { const command = commandOf(c); return command?.is === 'run' ? command.code : '' })

  it('gives each command of a reply its own card, in the order of the reply', () => {
    // The gateway keeps the second one back, for a secret in it; the last one is there twice.
    const given = { commands: [{ code: './switch' }, { code: './restart' }], reply: ['./switch', 'x [REDACTED: credential]', './restart', './restart'].map(fence).join(''), ts: run.ts }
    draw({ pending_approval_info: null, run_yourself: given })
    expect(codes()).toEqual(['./switch', './restart', './restart'])
    act(() => { seen.drop(seen.cards[0]) })
    expect(codes()).toEqual(['./restart', './restart'])
    ask('mc:run-in-terminal', { code: './restart', reqId: 'r1', source: 'run_yourself', scope: 'chat', originSlot: 'slot-1' })
    ask('mc:run-in-terminal-result', { reqId: 'r1', ok: true })
    expect(codes()).toEqual(['./restart'])
  })

  it('gives a picture to the command it was drawn for, and to no other', async () => {
    held.face.mockImplementation((_slot: string, id: string) => Promise.resolve(id ? { picture: `data:${id}` } : {}))
    const given = { commands: [{ code: './switch' }, { code: './restart', picture: 'p1' }, { code: './check', picture: 'p2' }], reply: ['./switch', 'x [REDACTED: credential]', './restart', './check'].map(fence).join(''), ts: run.ts }
    draw({ mate_root: 'member-ada.memory-x', pending_approval_info: null, run_yourself: given })
    await waitFor(() => expect(codes()).toEqual(['./switch', './restart', './check']))
    expect(seen.cards.map(c => commandOf(c)?.picture)).toEqual([undefined, 'data:p1', 'data:p2'])
  })

  it('goes when the same command is run from its card in the chat, and stays gone', () => {
    const { unmount } = draw({ pending_approval_info: null, run_yourself: run })
    const chat = { code: 'npm test', reqId: 'r1', source: 'run_yourself', scope: 'chat', originSlot: 'slot-1' }
    ask('mc:run-in-terminal', chat)
    ask('mc:run-in-terminal-result', { reqId: 'r1', ok: false })
    expect(seen.cards).toHaveLength(1)
    ask('mc:run-in-terminal', { ...chat, reqId: 'r2' })
    ask('mc:run-in-terminal-result', { reqId: 'r2', ok: true, copied: true })
    expect(seen.cards).toHaveLength(1)
    ask('mc:run-in-terminal', { ...chat, reqId: 'r3', originSlot: 'slot-2' })
    ask('mc:run-in-terminal-result', { reqId: 'r3', ok: true })
    expect(seen.cards).toHaveLength(1)
    ask('mc:run-in-terminal', { ...chat, reqId: 'r4' })
    ask('mc:run-in-terminal-result', { reqId: 'r4', ok: true })
    expect(seen.cards).toEqual([])
    unmount()
    draw({ pending_approval_info: null, run_yourself: run })
    expect(seen.cards).toEqual([])
    draw({ pending_approval_info: null, run_yourself: { ...run, ts: '2026-12-31T22:00:00Z' } })
    expect(seen.cards).toHaveLength(1)
  })
})
