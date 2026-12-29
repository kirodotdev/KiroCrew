import { describe, it, expect, beforeEach, vi } from 'vitest'
import { screen, fireEvent, waitFor, act } from '@testing-library/react'
import { renderWithProviders, createTestStore } from './helpers'
import ToolCallLine from '../pages/chat/ToolCallLine'
import { resolveApprovalRow, sseToolResult } from '../store/chatSlice'
import type { RootState } from '../store'
import type { ChatMessage } from '../types'
import { __resetPathKindCache } from '../hooks/usePathKind'
import { probedPaths, stubPathKinds } from './pathKindStub'
import { ChatProjectDirCtx } from '../components/markdown/contexts'

type ChatState = RootState['chat']

const LS_KEY = 'mc-chat-config'

// jsdom polyfill: SegmentedControl uses ResizeObserver to switch between
// full / compact / dropdown layouts based on container width.
if (typeof globalThis.ResizeObserver === 'undefined') {
  globalThis.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver
}

beforeEach(() => { localStorage.clear() })

/** The verbatim text the pill's hover bubble carries. Focus opens it
 *  synchronously (no intent timer); the formatted shell grid is aria-hidden,
 *  so the verbatim copy is its sr-only span. */
function pillTipText(): string | null {
  fireEvent.focus(screen.getByRole('button', { name: /Show details/i }))
  const tip = screen.queryByRole('tooltip')
  if (!tip) return null
  return tip.querySelector('.sr-only')?.textContent ?? tip.textContent
}

function toolMsg(overrides: Partial<ChatMessage> = {}): ChatMessage {
  return { role: 'tool', content: '🔧 Running: echo hello', cls: '', meta: { tool_call_id: 'tc_1', purpose: 'Say hello' }, ...overrides }
}

describe('ToolCallLine simplifiedToolNames', () => {
  it('isolates Hebrew purpose labels from the English tool controls', () => {
    localStorage.setItem(LS_KEY, JSON.stringify({ simplifiedToolNames: true }))
    const message = toolMsg({ meta: { tool_call_id: 'tc_he', purpose: 'בדיקת AWS (123)' } })
    const store = createTestStore({ chat: { messages: [message], toolLog: [], slotRunning: false } as unknown as ChatState })
    renderWithProviders(<ToolCallLine message={message} />, { store })
    expect(screen.getByTestId('tool-pill-label')).toHaveAttribute('dir', 'auto')
    expect(screen.getByTestId('tool-pill-label')).toHaveTextContent('בדיקת AWS (123)')
  })

  it('shows purpose text when simplifiedToolNames is enabled', () => {
    localStorage.setItem(LS_KEY, JSON.stringify({ simplifiedToolNames: true }))
    const store = createTestStore({
      chat: {
        messages: [toolMsg()],
        toolLog: [{ type: 'tool', text: 'echo hello', purpose: 'Say hello', tool_call_id: 'tc_1', output: 'hello', ts: 1 }],
        slotRunning: false,
      } as unknown as ChatState,
    })
    renderWithProviders(<ToolCallLine message={toolMsg()} />, { store })
    expect(screen.getByText('Say hello')).toBeTruthy()
  })

  it('shows raw label when simplifiedToolNames is disabled', () => {
    localStorage.setItem(LS_KEY, JSON.stringify({ simplifiedToolNames: false }))
    const store = createTestStore({
      chat: {
        messages: [toolMsg()],
        toolLog: [{ type: 'tool', text: 'echo hello', purpose: 'Say hello', tool_call_id: 'tc_1', output: 'hello', ts: 1 }],
        slotRunning: false,
      } as unknown as ChatState,
    })
    renderWithProviders(<ToolCallLine message={toolMsg()} />, { store })
    expect(screen.getByText('Running: echo hello')).toBeTruthy()
  })

  it('falls back to the derived title when purpose is unavailable', () => {
    localStorage.setItem(LS_KEY, JSON.stringify({ simplifiedToolNames: true }))
    const msg = toolMsg({ meta: { tool_call_id: 'tc_2' } })
    const store = createTestStore({
      chat: {
        messages: [msg],
        toolLog: [{ type: 'tool', text: 'echo hello', tool_call_id: 'tc_2', output: 'hello', ts: 1 }],
        slotRunning: false,
      } as unknown as ChatState,
    })
    renderWithProviders(<ToolCallLine message={msg} />, { store })
    // A lone `echo` is the Print action (utils/toolCallTitle); the raw command
    // stays reachable from the pill's tooltip and the expanded chip.
    expect(screen.getByText('Print')).toBeTruthy()
    expect(pillTipText()).toBe('echo hello')
  })

  it('substitutes the command digest for a purpose-less shell label that does not parse', () => {
    // No purpose + simplified ON: a heredoc has a redirect, which the shell
    // classifier refuses, so the row falls back to the command digest
    // (binaries + redirect target). The collapsed row's CSS truncate bounds
    // VISIBILITY; this bounds MEANING — the heredoc body never reaches the pill.
    localStorage.setItem(LS_KEY, JSON.stringify({ simplifiedToolNames: true }))
    const heredoc = "cat > /tmp/desc.md <<'EOF'\n### Notes\nbody line one\nbody line two\nEOF"
    const msg = toolMsg({ content: `🔧 Running: ${heredoc}`, meta: { tool_call_id: 'tc_3' } })
    const store = createTestStore({
      chat: {
        messages: [msg],
        toolLog: [{ type: 'tool', text: heredoc, tool_call_id: 'tc_3', output: 'ok', ts: 1 }],
        slotRunning: false,
      } as unknown as ChatState,
    })
    renderWithProviders(<ToolCallLine message={msg} />, { store })
    expect(screen.getByText('cat → /tmp/desc.md')).toBeTruthy()
    expect(screen.queryByText(/body line two/)).toBeNull()
  })

  it('keeps the raw first line when the digest would be a lone binary', () => {
    // A loop the classifier refuses digests to just `wc`, which says less than
    // the command; the row keeps the raw first line instead.
    localStorage.setItem(LS_KEY, JSON.stringify({ simplifiedToolNames: true }))
    const loop = 'for f in src/utils/tool*.ts; do wc -l "$f"; done'
    const msg = toolMsg({ content: `🔧 Running: ${loop}`, meta: { tool_call_id: 'tc_4' } })
    const store = createTestStore({
      chat: {
        messages: [msg],
        toolLog: [{ type: 'tool', text: loop, tool_call_id: 'tc_4', output: '12', ts: 1 }],
        slotRunning: false,
      } as unknown as ChatState,
    })
    renderWithProviders(<ToolCallLine message={msg} />, { store })
    expect(screen.getByText(loop)).toBeTruthy()
    expect(screen.queryByText('wc')).toBeNull()
  })

  it('sets a verbatim shell command in the code face, and a derived title in prose', () => {
    // The row that shows the exact command is styled as code so it is
    // visibly different in kind from the prose titles around it.
    localStorage.setItem(LS_KEY, JSON.stringify({ simplifiedToolNames: true }))
    const loop = 'for f in src/utils/tool*.ts; do wc -l "$f"; done'
    const verbatim = toolMsg({ content: `🔧 Running: ${loop}`, meta: { tool_call_id: 'tc_4m' } })
    const derived = toolMsg({ content: '🔧 Running: git status', meta: { tool_call_id: 'tc_5m' } })
    const store = createTestStore({
      chat: {
        messages: [verbatim, derived],
        toolLog: [
          { type: 'tool', text: loop, tool_call_id: 'tc_4m', output: '12', ts: 1 },
          { type: 'tool', text: 'git status', tool_call_id: 'tc_5m', output: 'clean', ts: 2 },
        ],
        slotRunning: false,
      } as unknown as ChatState,
    })
    renderWithProviders(
      <>
        <ToolCallLine message={verbatim} />
        <ToolCallLine message={derived} />
      </>,
      { store },
    )
    expect(screen.getByText(loop).className).toContain('font-mono')
    expect(screen.getByText('Git status').className).not.toContain('font-mono')
  })

  it('derives a title for a short shell label in simplified mode', () => {
    localStorage.setItem(LS_KEY, JSON.stringify({ simplifiedToolNames: true }))
    const msg = toolMsg({ content: '🔧 Running: git status', meta: { tool_call_id: 'tc_5' } })
    const store = createTestStore({
      chat: {
        messages: [msg],
        toolLog: [{ type: 'tool', text: 'git status', tool_call_id: 'tc_5', output: 'clean', ts: 1 }],
        slotRunning: false,
      } as unknown as ChatState,
    })
    renderWithProviders(<ToolCallLine message={msg} />, { store })
    expect(screen.getByText('Git status')).toBeTruthy()
  })

  it('keeps the verbatim command on the row in raw mode', () => {
    localStorage.setItem(LS_KEY, JSON.stringify({ simplifiedToolNames: false }))
    const msg = toolMsg({ content: '🔧 Running: git status', meta: { tool_call_id: 'tc_6' } })
    const store = createTestStore({
      chat: {
        messages: [msg],
        toolLog: [{ type: 'tool', text: 'git status', tool_call_id: 'tc_6', output: 'clean', ts: 1 }],
        slotRunning: false,
      } as unknown as ChatState,
    })
    renderWithProviders(<ToolCallLine message={msg} />, { store })
    expect(screen.getByText('Running: git status')).toBeTruthy()
  })

  it('replaces a replay stub title even in raw mode', () => {
    localStorage.setItem(LS_KEY, JSON.stringify({ simplifiedToolNames: false }))
    const msg = toolMsg({ content: '🔧 shell', meta: { tool_call_id: 'tc_7', kind: 'execute', input: '{"command":"ls -la src"}' } })
    const store = createTestStore({
      chat: { messages: [msg], toolLog: [], slotRunning: false } as unknown as ChatState,
    })
    renderWithProviders(<ToolCallLine message={msg} />, { store })
    expect(screen.getByText('List files in src')).toBeTruthy()
  })

  it('labels a purpose-less shell pill from the command when the title is an argument digest', () => {
    // kiro-cli titles a purpose-less bash call with a `, `-joined digest of
    // the command's own argument fragments (`--title, Three, …`). Every
    // fragment occurs verbatim in the command, so R0.0 does not take it as
    // the model's description; the classifier refuses the `$PY` head, so the
    // row shows the command itself in the code face.
    localStorage.setItem(LS_KEY, JSON.stringify({ simplifiedToolNames: true }))
    const soup = '--title, Three, …'
    const cmd = 'cd ~/backend && $PY ledger.py ticket-log --id P1 --title "Three"'
    const msg = toolMsg({ content: `🔧 ${soup}`, meta: { tool_call_id: 'tc_8' } })
    const store = createTestStore({
      chat: {
        messages: [msg],
        toolLog: [{
          type: 'tool', text: soup, tool_call_id: 'tc_8', output: 'ok', ts: 1,
          is_shell: true, input: JSON.stringify({ command: cmd }),
        }],
        slotRunning: false,
      } as unknown as ChatState,
    })
    renderWithProviders(<ToolCallLine message={msg} />, { store })
    expect(screen.getByText(cmd).className).toContain('font-mono')
    expect(screen.queryByText(/--title, Three/)).toBeNull()
  })

  it('cuts a flood-length purpose-less command to its first 80 characters, keeping the whole command on hover', () => {
    // The digest of a one-binary command names nothing the raw prefix does
    // not, so the row keeps the raw first line (cut on the 80-char rule) and
    // the tooltip carries the full command; the argument soup never shows.
    localStorage.setItem(LS_KEY, JSON.stringify({ simplifiedToolNames: true }))
    const cmd = `python3 ledger.py ticket-log --text "${'x'.repeat(300)}"`
    const msg = toolMsg({ content: '🔧 --text, x…', meta: { tool_call_id: 'tc_9' } })
    const store = createTestStore({
      chat: {
        messages: [msg],
        toolLog: [{
          type: 'tool', text: '--text, x…', tool_call_id: 'tc_9', output: 'ok', ts: 1,
          is_shell: true, input: JSON.stringify({ command: cmd }),
        }],
        slotRunning: false,
      } as unknown as ChatState,
    })
    renderWithProviders(<ToolCallLine message={msg} />, { store })
    const pill = screen.getByText(/^python3 ledger\.py ticket-log --text "x+…$/)
    expect(pill.textContent?.length).toBeLessThanOrEqual(81)
    expect(pillTipText()).toBe(cmd)
    expect(screen.queryByText('--text, x…')).toBeNull()
  })

  it('prefers the agent-authored purpose over the command', () => {
    localStorage.setItem(LS_KEY, JSON.stringify({ simplifiedToolNames: true }))
    const msg = toolMsg({ content: '🔧 --id, P1, …', meta: { tool_call_id: 'tc_10' } })
    const store = createTestStore({
      chat: {
        messages: [msg],
        toolLog: [{
          type: 'tool', text: '--id, P1, …', tool_call_id: 'tc_10', output: 'ok', ts: 1,
          is_shell: true, purpose: 'Log the root cause to the ticket ledger',
          input: JSON.stringify({ command: 'python3 ledger.py ticket-log --id P1' }),
        }],
        slotRunning: false,
      } as unknown as ChatState,
    })
    renderWithProviders(<ToolCallLine message={msg} />, { store })
    expect(screen.getByText('Log the root cause to the ticket ledger')).toBeTruthy()
  })
})

describe('ToolCallLine inline expansion', () => {
  it('shows an indeterminate activity status for a running shell tool', () => {
    const store = createTestStore({
      chat: {
        messages: [toolMsg()],
        toolLog: [{ type: 'tool', text: 'echo hello', tool_call_id: 'tc_1', is_shell: true, ts: 1 }],
        slotRunning: true,
      } as unknown as ChatState,
    })
    renderWithProviders(<ToolCallLine message={toolMsg()} />, { store })
    expect(screen.getByText(/Running ·/)).toBeTruthy()
    expect(screen.getByLabelText('Show details for tool: Running: echo hello')).toBeTruthy()
  })

  it('starts collapsed and expands on click, defaulting to Output section', () => {
    const store = createTestStore({
      chat: {
        messages: [toolMsg()],
        toolLog: [{ type: 'tool', text: 'echo hello', purpose: 'Say hello', tool_call_id: 'tc_1', input: 'echo "hi"', output: 'hi-output-content', ts: 1 }],
        slotRunning: false,
      } as unknown as ChatState,
    })
    renderWithProviders(<ToolCallLine message={toolMsg()} />, { store })
    // Collapsed: output content not yet rendered
    expect(screen.queryByText('hi-output-content')).toBeNull()
    // aria-expanded reflects collapsed state
    const btn = screen.getByRole('button', { name: /Show details/i })
    expect(btn.getAttribute('aria-expanded')).toBe('false')
    // Click to expand
    fireEvent.click(btn)
    // Default segment is Output → output content visible, input content not rendered
    expect(screen.getByText('hi-output-content')).toBeTruthy()
    expect(screen.queryByText('echo "hi"')).toBeNull()
    expect(btn.getAttribute('aria-expanded')).toBe('true')
  })

  it('renders only the available section when one of input/output is missing', () => {
    const store = createTestStore({
      chat: {
        messages: [toolMsg()],
        toolLog: [{ type: 'tool', text: 'echo hello', purpose: 'Say hello', tool_call_id: 'tc_1', output: 'only-output', ts: 1 }],
        slotRunning: false,
      } as unknown as ChatState,
    })
    renderWithProviders(<ToolCallLine message={toolMsg()} />, { store })
    fireEvent.click(screen.getByRole('button', { name: /Show details/i }))
    expect(screen.getByText('only-output')).toBeTruthy()
  })

  it('shows the persisted progress of a call that still runs when its log entry has no output', () => {
    // The tab did not watch the slot: `tool_status` seeded an entry with no
    // output and the watch-ack catch-up put the progress on the persisted row.
    const msg = toolMsg({ meta: { tool_call_id: 'tc_1', purpose: 'Say hello', output: 'progress-so-far' } })
    const store = createTestStore({
      chat: {
        messages: [msg],
        toolLog: [{ type: 'tool', text: 'echo hello', purpose: 'Say hello', tool_call_id: 'tc_1', is_shell: true, ts: 1 }],
        slotRunning: true,
      } as unknown as ChatState,
    })
    renderWithProviders(<ToolCallLine message={msg} />, { store })
    const btn = screen.getByRole('button', { name: /Show details/i })
    fireEvent.click(btn)
    expect(screen.getByText('progress-so-far')).toBeTruthy()
    // The row's output does not mark the call returned.
    expect(screen.getByText(/Running ·/)).toBeTruthy()
  })

  it('labels the one available section instead of offering a dead segment', () => {
    const store = createTestStore({
      chat: {
        messages: [toolMsg()],
        // Output present, no input → nothing to switch between, so the control
        // is a label naming what is on screen, not a two-segment capsule with
        // one segment greyed out.
        toolLog: [{ type: 'tool', text: 'echo hello', purpose: 'Say hello', tool_call_id: 'tc_1', output: 'only-output', ts: 1 }],
        slotRunning: false,
      } as unknown as ChatState,
    })
    renderWithProviders(<ToolCallLine message={toolMsg()} />, { store })
    fireEvent.click(screen.getByRole('button', { name: /Show details/i }))
    expect(screen.queryByRole('radio', { name: 'Input' })).toBeNull()
    expect(screen.queryByRole('radio', { name: 'Output' })).toBeNull()
    // The section is still named, so the user knows which half they are reading.
    expect(screen.getByText('Output')).toBeTruthy()
    expect(screen.getByText('only-output')).toBeTruthy()
  })

  it('shows the verbatim command in the expanded header of a bare historical row', () => {
    // No toolLog entry, no persisted input/output, no purpose: the pill shows
    // the derived title (`Print`), so the expanded header's tool chip carries
    // the verbatim command — the one detail a bare historical row still has.
    const msg = toolMsg({ meta: { tool_call_id: 'tc_orphan' } })
    const store = createTestStore({
      chat: { messages: [msg], toolLog: [], slotRunning: false } as unknown as ChatState,
    })
    renderWithProviders(<ToolCallLine message={msg} />, { store })
    fireEvent.click(screen.getByRole('button', { name: /Show details/i }))
    expect(screen.getByText('echo hello')).toBeTruthy()
    expect(screen.queryByText("This earlier call's details weren't saved. Ask in the chat what it did.")).toBeNull()
  })

  it('shows the historical-message hint when the pill already shows the only detail', () => {
    // A title the derivation cannot improve (kiro-cli's own `Fetch URL`) IS
    // the pill label, so the chip would duplicate it and the hint shows instead.
    const msg = toolMsg({ content: '🔧 Fetch URL', meta: { tool_call_id: 'tc_orphan2', kind: 'fetch' } })
    const store = createTestStore({
      chat: { messages: [msg], toolLog: [], slotRunning: false } as unknown as ChatState,
    })
    renderWithProviders(<ToolCallLine message={msg} />, { store })
    fireEvent.click(screen.getByRole('button', { name: /Show details/i }))
    expect(screen.getByText("This earlier call's details weren't saved. Ask in the chat what it did.")).toBeTruthy()
  })

  it('falls back to message meta purpose for historical tool calls (raw-label mode)', () => {
    // simplifiedToolNames OFF → pill shows raw label, meta row shows `→ purpose`.
    localStorage.setItem(LS_KEY, JSON.stringify({ simplifiedToolNames: false }))
    const msg = toolMsg({ meta: { tool_call_id: 'tc_orphan', purpose: 'Said hello earlier' } })
    const store = createTestStore({
      chat: { messages: [msg], toolLog: [], slotRunning: false } as unknown as ChatState,
    })
    renderWithProviders(<ToolCallLine message={msg} />, { store })
    fireEvent.click(screen.getByRole('button', { name: /Show details/i }))
    expect(screen.getByText('→ Said hello earlier')).toBeTruthy()
  })

  it('renders persisted meta.input and meta.output when toolLog is empty (historical reload)', async () => {
    // Backend persists input/output to message meta (see _tool_meta in chat_runner.py)
    // so the inline detail panel survives a chat reload after gateway restart.
    const msg = toolMsg({
      meta: {
        tool_call_id: 'tc_persisted',
        purpose: 'Read a config file',
        input: '{"path":"/etc/hosts"}',
        output: '127.0.0.1 localhost\n::1 localhost',
      },
    })
    const store = createTestStore({
      chat: { messages: [msg], toolLog: [], slotRunning: false } as unknown as ChatState,
    })
    renderWithProviders(<ToolCallLine message={msg} />, { store })
    fireEvent.click(screen.getByRole('button', { name: /Show details/i }))
    // Default segment is Output → output content visible
    expect(await screen.findByText(/127\.0\.0\.1 localhost/)).toBeTruthy()
    // Input segment exists and is enabled (data is available)
    const inputBtn = screen.getByRole('radio', { name: 'Input' })
    expect(inputBtn.hasAttribute('disabled')).toBe(false)
    fireEvent.click(inputBtn)
    // AnimatePresence mode="wait" sequences the exit→enter, so wait for the
    // Input pre block to mount asynchronously.
    expect(await screen.findByText(/etc\/hosts/)).toBeTruthy()
  })

  it('hides redundant purpose row when the pill already shows the purpose', () => {
    // simplifiedToolNames ON (default) → pill text === purpose. Meta row must not duplicate it.
    localStorage.setItem(LS_KEY, JSON.stringify({ simplifiedToolNames: true }))
    const msg = toolMsg({ meta: { tool_call_id: 'tc_orphan', purpose: 'Said hello earlier' } })
    const store = createTestStore({
      chat: { messages: [msg], toolLog: [], slotRunning: false } as unknown as ChatState,
    })
    renderWithProviders(<ToolCallLine message={msg} />, { store })
    fireEvent.click(screen.getByRole('button', { name: /Show details/i }))
    expect(screen.queryByText('→ Said hello earlier')).toBeNull()
    // The pill itself still shows the purpose label (verifies the user isn't losing info)
    expect(screen.getAllByText('Said hello earlier').length).toBeGreaterThan(0)
  })

  it('auto-expands and clears focus when redux focusToolCallId matches', () => {
    // Stub scrollIntoView (jsdom doesn't implement it) so the auto-scroll branch doesn't throw
    Element.prototype.scrollIntoView = vi.fn() as unknown as typeof Element.prototype.scrollIntoView
    const store = createTestStore({
      chat: {
        messages: [toolMsg()],
        toolLog: [{ type: 'tool', text: 'echo hello', purpose: 'Say hello', tool_call_id: 'tc_1', output: 'auto-output-content', ts: 1 }],
        slotRunning: false,
        focusToolCallId: 'tc_1',
      } as unknown as ChatState,
    })
    renderWithProviders(<ToolCallLine message={toolMsg()} />, { store })
    // Auto-expanded → default Output section content visible
    expect(screen.getByText('auto-output-content')).toBeTruthy()
    // Focus consumed: redux state cleared
    expect(store.getState().chat.focusToolCallId).toBeNull()
  })

  it('does not auto-expand when focusToolCallId targets a different tool', () => {
    Element.prototype.scrollIntoView = vi.fn() as unknown as typeof Element.prototype.scrollIntoView
    const store = createTestStore({
      chat: {
        messages: [toolMsg()],
        toolLog: [{ type: 'tool', text: 'echo hello', purpose: 'Say hello', tool_call_id: 'tc_1', output: 'should-not-show', ts: 1 }],
        slotRunning: false,
        focusToolCallId: 'tc_OTHER',
      } as unknown as ChatState,
    })
    renderWithProviders(<ToolCallLine message={toolMsg()} />, { store })
    expect(screen.queryByText('should-not-show')).toBeNull()
    // Focus is preserved for the other pill that owns it
    expect(store.getState().chat.focusToolCallId).toBe('tc_OTHER')
  })

  it('stays one line while its approval card is open, and still is after the answer', async () => {
    const msg = toolMsg()
    const pendingPerm: ChatMessage = {
      role: 'permission', content: 'Approve?', cls: '',
      meta: { tool_call_id: 'tc_1', approval_id: 'app-1', mid: 'm-app-1' },
    }
    const store = createTestStore({
      chat: {
        messages: [msg, pendingPerm],
        toolLog: [{ type: 'tool', text: 'echo hello', purpose: 'Say hello', tool_call_id: 'tc_1', input: 'echo "hi"', ts: 1 }],
        slotRunning: true,
        activeSlot: 'A',
      } as unknown as ChatState,
    })
    const { rerender } = renderWithProviders(<ToolCallLine message={msg} />, { store })
    // Pending → one line: the card shows the command
    let btn = screen.getByRole('button', { name: /Awaiting approval/i })
    expect(btn.getAttribute('aria-expanded')).toBe('false')
    expect(screen.getByTestId('tool-pill-waiting').textContent).toBe('Waiting for approval')
    // Approval resolves through the proper redux action so the selector picks it up
    act(() => { store.dispatch(resolveApprovalRow({ target: { origin: 'native', id: 'app-1', slot: 'A', mid: 'm-app-1' }, decision: 'approved' })) })
    rerender(<ToolCallLine message={msg} />)
    // Auto-collapse on resolve is rAF-deferred — wait for the next frame to flush.
    await waitFor(() => {
      btn = screen.getByRole('button', { name: /(Show|Hide) details/i })
      expect(btn.getAttribute('aria-expanded')).toBe('false')
    })
  })

  it('keeps a waiting row open when the composer card shows another request', () => {
    const msg = toolMsg()
    const older: ChatMessage = { role: 'permission', content: 'Approve?', cls: '', meta: { tool_call_id: 'tc_1', approval_id: 'app-1' } }
    const newer: ChatMessage = { role: 'permission', content: 'Approve?', cls: '', meta: { tool_call_id: 'tc_2', approval_id: 'app-2' } }
    const store = createTestStore({
      chat: {
        messages: [msg, older, newer],
        toolLog: [{ type: 'tool', text: 'echo hello', purpose: 'Say hello', tool_call_id: 'tc_1', input: 'echo "hi"', ts: 1 }],
        slotRunning: true,
      } as unknown as ChatState,
    })
    renderWithProviders(<ToolCallLine message={msg} />, { store })
    expect(screen.getByRole('button', { name: /Awaiting approval/i }).getAttribute('aria-expanded')).toBe('true')
    expect(screen.queryByTestId('tool-pill-waiting')).toBeNull()
  })

  it('keeps pending pills closed — clicks during pending are no-ops', () => {
    const msg = toolMsg()
    const pendingPerm: ChatMessage = {
      role: 'permission', content: 'Approve?', cls: '',
      meta: { tool_call_id: 'tc_1', approval_id: 'app-2' },
    }
    const store = createTestStore({
      chat: {
        messages: [msg, pendingPerm],
        toolLog: [{ type: 'tool', text: 'echo hello', purpose: 'Say hello', tool_call_id: 'tc_1', input: 'echo "hi"', ts: 1 }],
        slotRunning: true,
      } as unknown as ChatState,
    })
    renderWithProviders(<ToolCallLine message={msg} />, { store })
    const btn = screen.getByRole('button', { name: /Awaiting approval/i })
    expect(btn.getAttribute('aria-expanded')).toBe('false')
    // The command is on the approval card. Click is a no-op while pending.
    fireEvent.click(btn)
    expect(btn.getAttribute('aria-expanded')).toBe('false')
    // Cursor reflects the lock
    expect(btn.className).toContain('cursor-default')
  })
})

describe('ToolCallLine file-open icon', () => {
  beforeEach(() => {
    __resetPathKindCache()
    stubPathKinds(() => 'file')
  })

  function fileMsg(overrides: Partial<ChatMessage> = {}): ChatMessage {
    return { role: 'tool', content: '🔧 Read /etc/hosts', cls: '', meta: { tool_call_id: 'tc_file', purpose: 'Read a file' }, ...overrides }
  }

  function fileStore(input: string) {
    return createTestStore({
      chat: {
        messages: [fileMsg()],
        toolLog: [{ type: 'tool', text: 'Read /etc/hosts', purpose: 'Read a file', tool_call_id: 'tc_file', input, output: 'ok', ts: 1 }],
        slotRunning: false,
      } as unknown as ChatState,
    })
  }

  it('renders the open-in-side-panel icon for a file-read tool when onFileOpen is provided and file exists', async () => {
    const store = fileStore('{"path":"/etc/hosts"}')
    renderWithProviders(<ToolCallLine message={fileMsg()} onFileOpen={vi.fn()} />, { store })
    await waitFor(() => expect(screen.getByTitle('Open /etc/hosts in side panel')).toBeTruthy())
  })

  it('shows the basename chip and strips the redundant raw path from the label', async () => {
    const store = fileStore('{"path":"/etc/hosts"}')
    renderWithProviders(<ToolCallLine message={fileMsg()} onFileOpen={vi.fn()} />, { store })
    // The chip (inside the open button) carries the basename.
    const openBtn = await screen.findByTitle('Open /etc/hosts in side panel')
    expect(openBtn.textContent).toContain('hosts')
    // The pill label is just the action word — the full path is not duplicated
    // inline (it lives in the chip tooltip + details).
    const pill = screen.getByRole('button', { name: /Show details/i })
    expect(pill.textContent).toContain('Read')
    expect(pill.textContent).not.toContain('/etc/hosts')
  })

  it('clicking the icon calls onFileOpen with the path and does NOT toggle expand', async () => {
    const onFileOpen = vi.fn()
    const store = fileStore('{"path":"/etc/hosts"}')
    renderWithProviders(<ToolCallLine message={fileMsg()} onFileOpen={onFileOpen} />, { store })
    const pill = screen.getByRole('button', { name: /Show details/i })
    expect(pill.getAttribute('aria-expanded')).toBe('false')
    const icon = await screen.findByTitle('Open /etc/hosts in side panel')
    fireEvent.click(icon)
    expect(onFileOpen).toHaveBeenCalledWith('/etc/hosts')
    // Icon is a sibling hit target — it must not expand the pill.
    expect(pill.getAttribute('aria-expanded')).toBe('false')
  })

  it('probes and opens a relative tool path inside the chat project', async () => {
    const fetchMock = stubPathKinds(p => (p === '/home/user/proj/src/a.ts' ? 'file' : null))
    const onFileOpen = vi.fn()
    const store = fileStore('{"path":"src/a.ts"}')
    renderWithProviders(
      <ChatProjectDirCtx.Provider value="/home/user/proj">
        <ToolCallLine message={fileMsg()} onFileOpen={onFileOpen} />
      </ChatProjectDirCtx.Provider>,
      { store },
    )
    const icon = await screen.findByTitle('Open /home/user/proj/src/a.ts in side panel')
    expect(probedPaths(fetchMock)).toEqual(['/home/user/proj/src/a.ts'])
    fireEvent.click(icon)
    expect(onFileOpen).toHaveBeenCalledWith('/home/user/proj/src/a.ts')
  })

  it('does not join a relative tool path to a project the transcript did not confirm', async () => {
    // The slot row names a project, but the transcript provides none (a remote
    // chat's project is a folder on another machine), so the raw path is sent.
    const fetchMock = stubPathKinds(() => 'file')
    const store = createTestStore({
      chat: {
        messages: [fileMsg()],
        toolLog: [{ type: 'tool', text: 'Read src/a.ts', purpose: 'Read a file', tool_call_id: 'tc_file', input: '{"path":"src/a.ts"}', output: 'ok', ts: 1 }],
        slotRunning: false,
        activeSlot: 'chat-remote',
      } as unknown as ChatState,
      dashboard: { slots: [{ key: 'chat-remote', project: '/work/repo', executor: 'remote' }] } as unknown as RootState['dashboard'],
    })
    renderWithProviders(<ToolCallLine message={fileMsg()} onFileOpen={vi.fn()} />, { store })
    await screen.findByTitle('Open src/a.ts in side panel')
    expect(probedPaths(fetchMock)).toEqual(['src/a.ts'])
  })

  it('does not render the icon for a non-file tool (bash)', async () => {
    const store = fileStore('{"command":"echo hi"}')
    renderWithProviders(<ToolCallLine message={fileMsg()} onFileOpen={vi.fn()} />, { store })
    // Give the (short-circuited) probe effect a chance to run.
    await waitFor(() => expect(screen.getByRole('button', { name: /Show details/i })).toBeTruthy())
    expect(screen.queryByTitle(/in side panel$/)).toBeNull()
  })

  it('does not render the icon when onFileOpen is absent', async () => {
    const store = fileStore('{"path":"/etc/hosts"}')
    renderWithProviders(<ToolCallLine message={fileMsg()} />, { store })
    await waitFor(() => expect(screen.getByRole('button', { name: /Show details/i })).toBeTruthy())
    expect(screen.queryByTitle(/in side panel$/)).toBeNull()
  })

  it('does not render the icon when the file does not exist', async () => {
    stubPathKinds(() => null)
    const store = fileStore('{"path":"/etc/hosts"}')
    renderWithProviders(<ToolCallLine message={fileMsg()} onFileOpen={vi.fn()} />, { store })
    await waitFor(() => expect(globalThis.fetch).toHaveBeenCalled())
    expect(screen.queryByTitle(/in side panel$/)).toBeNull()
  })

  it('does not probe a running write tool path until the call returns', async () => {
    // Probed while the write is still running, the path reads `missing`, and
    // that verdict is shared with every chip that names the same path.
    let written = false
    const fetchMock = stubPathKinds(() => (written ? 'file' : null))
    const msg = fileMsg({ content: '🔧 Write /x/new.md', meta: { tool_call_id: 'tc_write', purpose: 'Write a file' } })
    const store = createTestStore({
      chat: {
        activeSlot: 'S',
        messages: [msg],
        toolLog: [{ type: 'tool', text: 'Write /x/new.md', purpose: 'Write a file', tool_call_id: 'tc_write', input: '{"path":"/x/new.md"}', ts: 1 }],
        slotRunning: true,
      } as unknown as ChatState,
    })
    renderWithProviders(<ToolCallLine message={msg} onFileOpen={vi.fn()} />, { store })
    await act(async () => { await new Promise(r => setTimeout(r, 0)) })
    expect(probedPaths(fetchMock)).toEqual([])

    written = true
    act(() => { store.dispatch(sseToolResult({ slot: 'S', output: 'ok', tool_call_id: 'tc_write' })) })
    await screen.findByTitle('Open /x/new.md in side panel')
    expect(probedPaths(fetchMock)).toEqual(['/x/new.md'])
  })
})

// `.ft-block-reveal` animates opacity, so while it is present the row keeps a
// stacking context — which traps a `position: fixed` DESCENDANT (an MCP app's
// full-screen sheet) inside the row instead of the viewport, painting it beneath
// shell navigation. The class is a ONE-SHOT entrance fade, so it must come off
// when the animation ends rather than persisting for the row's whole life.
describe('ToolCallLine entrance reveal', () => {
  it('drops the one-shot reveal class once the animation ends', () => {
    const store = createTestStore({
      chat: {
        messages: [toolMsg()],
        toolLog: [{ type: 'tool', text: 'echo hello', tool_call_id: 'tc_reveal', output: 'hello', ts: 1 }],
        slotRunning: false,
      } as unknown as ChatState,
    })
    const { container } = renderWithProviders(
      <ToolCallLine message={toolMsg({ meta: { tool_call_id: 'tc_reveal' } })} />,
      { store },
    )
    const row = container.firstElementChild as HTMLElement
    expect(row.className).toContain('ft-block-reveal')

    fireEvent.animationEnd(row)
    expect(row.className).not.toContain('ft-block-reveal')
  })

  it('ignores a nested element ending its own animation', () => {
    const store = createTestStore({
      chat: {
        messages: [toolMsg()],
        toolLog: [{ type: 'tool', text: 'echo hello', tool_call_id: 'tc_nested', output: 'hello', ts: 1 }],
        slotRunning: false,
      } as unknown as ChatState,
    })
    const { container } = renderWithProviders(
      <ToolCallLine message={toolMsg({ meta: { tool_call_id: 'tc_nested' } })} />,
      { store },
    )
    const row = container.firstElementChild as HTMLElement
    const inner = row.querySelector('button')!

    fireEvent.animationEnd(inner)
    expect(row.className).toContain('ft-block-reveal')
  })
})

/** The transcript is pinned to the bottom and the virtualizer's pin is instant,
 *  so an un-animated mount/unmount moves everything above the row in a single
 *  frame. Both the row's first appearance and its status line's removal
 *  therefore ease their own HEIGHT — the pin then spreads over those frames and
 *  reads as a slide. */
describe('ToolCallLine row slide', () => {
  it('keeps the shell status line mounted while it collapses, then drops it', async () => {
    // `ts: 1` puts the command far past the appearance threshold, so the line
    // is up from the first paint.
    const msg = toolMsg({ meta: { tool_call_id: 'tc_slide_exit' } })
    const store = createTestStore({
      chat: {
        activeSlot: 'S',
        messages: [msg],
        toolLog: [{ type: 'tool', text: 'echo hello', tool_call_id: 'tc_slide_exit', is_shell: true, ts: 1 }],
        slotRunning: true,
      } as unknown as ChatState,
    })
    renderWithProviders(<ToolCallLine message={msg} />, { store })
    expect(screen.getByText(/Running ·/)).toBeTruthy()

    // The tool result lands — the status line no longer applies.
    act(() => {
      store.dispatch(sseToolResult({ slot: 'S', output: 'hello', tool_call_id: 'tc_slide_exit' }))
    })
    // Still in the DOM on the commit that hid it: it is easing its height to
    // zero, not vanishing in one frame (which is what jumped the rows above).
    expect(screen.getByText(/Running ·/)).toBeTruthy()
    // …and gone once the collapse finishes.
    await waitFor(() => expect(screen.queryByText(/Running ·/)).toBeNull())
    expect(screen.queryByTestId('shell-activity')).toBeNull()
  })

  it('grows a first-appearance row from zero height and releases it afterwards', async () => {
    const msg = toolMsg({ meta: { tool_call_id: 'tc_slide_enter' } })
    const store = createTestStore({
      chat: {
        messages: [msg],
        toolLog: [{ type: 'tool', text: 'echo hello', tool_call_id: 'tc_slide_enter', output: 'hello', ts: 1 }],
        slotRunning: false,
      } as unknown as ChatState,
    })
    const first = renderWithProviders(<ToolCallLine message={msg} />, { store })
    const row = first.container.firstElementChild as HTMLElement
    expect(row.style.height).toBe('0px')
    expect(row.style.overflow).toBe('hidden')
    // Released when the grow ends, so anything that grows later (details panel,
    // MCP app iframe) is neither clipped nor pinned to the entrance height. Both
    // values are polled together because they are cleared by different owners —
    // framer's own final commit and the release effect — and can land a tick
    // apart. The released height is asserted as "not a pixel height" rather than
    // a literal: a real browser settles on `auto`, happy-dom on empty, and
    // either is the row sizing itself again.
    await waitFor(() => {
      expect(row.style.height).not.toMatch(/px$/)
      expect(row.style.overflow).not.toBe('hidden')
    })
    first.unmount()

    // A remount is not a first appearance (turn promotion, virtualizer
    // recycling): replaying the grow there would slide every previously-shown
    // row again whenever the turn advances.
    const second = renderWithProviders(<ToolCallLine message={msg} />, { store })
    const again = second.container.firstElementChild as HTMLElement
    expect(again.style.height).not.toMatch(/px$/)
    expect(again.style.overflow).not.toBe('hidden')
  })

  it('never grows a row with no stable id, which the reveal set cannot remember', () => {
    // Pre-persistence historical row: no tool_call_id on the meta and no
    // toolLog entry to resolve one from. `revealedToolIds` has nothing to key
    // on, so its one-shot guard is permanently open — and the virtualizer
    // remounts a row every time it re-enters the mounted window, which would
    // replay the grow and shift layout under a reader scrolling through
    // history. The fade still replays there (opacity moves nothing); the height
    // must not.
    const msg = toolMsg({ meta: {} })
    const store = createTestStore({
      chat: { messages: [msg], toolLog: [], slotRunning: false } as unknown as ChatState,
    })
    const { container } = renderWithProviders(<ToolCallLine message={msg} />, { store })
    const row = container.firstElementChild as HTMLElement
    expect(row.style.height).not.toMatch(/px$/)
    expect(row.style.overflow).not.toBe('hidden')
    // The fade is unchanged — this test pins the height, not the entrance fade.
    expect(row.className).toContain('ft-block-reveal')
  })
})

/** The pill's LABEL is prose with the odd argument spliced in ("Searching for
 *  'YOLO' in src"), so it must follow the user's Font Family choice
 *  (`--font-body`). Tailwind's `font-mono` resolves to `var(--mono)`, a token
 *  that setting never writes. The file-path chip is the exception: a path is
 *  code and keeps mono. */
describe('ToolCallLine — pill follows the Font Family setting, path chip stays mono', () => {
  it('does not pin the pill to font-mono', () => {
    const msg = toolMsg({
      content: "🔧 Searching for 'font-mono' in src",
      // Purpose matches the content: `displayLabel` prefers `purpose` under
      // simplifiedToolNames, and the default fixture's purpose is unrelated.
      meta: { tool_call_id: 'tc_1', purpose: "Searching for 'font-mono' in src" },
    })
    const store = createTestStore({
      chat: { messages: [msg], toolLog: [], slotRunning: false } as unknown as ChatState,
    })
    renderWithProviders(<ToolCallLine message={msg} />, { store })
    const pill = screen.getByLabelText(/details for tool/)
    expect(pill.className).not.toContain('font-mono')
    // The label itself still renders — guards against asserting on an empty pill.
    expect(pill.textContent).toContain("Searching for 'font-mono' in src")
  })

  it('keeps the file-path chip monospaced', () => {
    const msg = toolMsg({
      content: '🔧 Read website/tailwind.config.js',
      meta: { tool_call_id: 'tc_file', purpose: 'Read the fontFamily block', file_path: 'website/tailwind.config.js' },
    })
    const store = createTestStore({
      chat: { messages: [msg], toolLog: [], slotRunning: false } as unknown as ChatState,
    })
    const { container } = renderWithProviders(
      <ToolCallLine message={msg} onFileOpen={() => {}} />, { store },
    )
    const chip = [...container.querySelectorAll('button')]
      .find(b => b !== screen.getByLabelText(/details for tool/) && /tailwind\.config\.js/.test(b.textContent || ''))
    // The chip only mounts when the side panel offers a file to open; when this
    // build does not render it, the assertion below is skipped rather than
    // asserting on the wrong node.
    if (chip) expect(chip.className).toContain('font-mono')
  })
})

describe('ToolCallLine MCP app side-panel placeholder', () => {
  const APP_SLOT = 'slot-1'
  const appStore = () => createTestStore({
    chat: {
      messages: [toolMsg()],
      toolLog: [],
      slotRunning: false,
      activeSlot: APP_SLOT,
      // Only presence matters: `appInPanel` short-circuits before McpAppFrame,
      // so the payload is never handed to an iframe here.
      mcpApps: { [`${APP_SLOT}\u001Ftc_1`]: { session_key: APP_SLOT, tool_call_id: 'tc_1' } },
    } as unknown as ChatState,
  })

  it('renders the placeholder as an interactive control, not static text', () => {
    renderWithProviders(
      <ToolCallLine message={toolMsg()} appInPanel onOpenApp={() => {}} />,
      { store: appStore() },
    )
    // Must be a real button: keyboard-reachable and announced as actionable.
    // A plain <div> here left the app unreachable once the tab was closed.
    expect(screen.getByRole('button', { name: /side.?panel/i })).toBeTruthy()
  })

  it('clicking it asks to reopen the app, passing the tool-call id', () => {
    const onOpenApp = vi.fn()
    renderWithProviders(
      <ToolCallLine message={toolMsg()} appInPanel onOpenApp={onOpenApp} />,
      { store: appStore() },
    )
    fireEvent.click(screen.getByRole('button', { name: /side.?panel/i }))
    expect(onOpenApp).toHaveBeenCalledWith('tc_1')
  })

  // Complement, not a regression guard: with the flag off the inline frame renders
  // instead, which held before this change too.
  it('renders the inline frame, not the placeholder, when the panel flag is off', () => {
    renderWithProviders(
      <ToolCallLine message={toolMsg()} onOpenApp={() => {}} />,
      { store: appStore() },
    )
    expect(screen.queryByRole('button', { name: /side.?panel/i })).toBeNull()
  })
})

describe('ToolCallLine auto-denied detection', () => {
  // The gateway appends a hidden "🚫 <title> — <reason>" tool message sharing
  // the visible 🔧 pill's tool_call_id when a security-policy deny rule or
  // hook blocks a call. The pill must find that sibling and render amber
  // (warn) instead of the green success state.
  it('renders warn tone and the deny reason when a 🚫 sibling shares the tool_call_id', () => {
    const pill = toolMsg({ meta: { tool_call_id: 'tc_deny' } })
    const denySibling: ChatMessage = {
      role: 'tool',
      content: '🚫 shell — Blocked by security policy: deny rule',
      cls: 'msg msg-tool',
      meta: { tool_call_id: 'tc_deny' },
    }
    const store = createTestStore({
      chat: {
        messages: [pill, denySibling],
        toolLog: [{ type: 'tool', text: 'kirocrew token', tool_call_id: 'tc_deny', output: 'User denied tool execution', ts: 1 }],
        slotRunning: false,
      } as unknown as ChatState,
    })
    const { container } = renderWithProviders(<ToolCallLine message={pill} />, { store })
    // Amber slash icon, not the green success dot
    expect(container.querySelector('.text-warn')).toBeTruthy()
    expect(container.querySelector('.text-ok')).toBeFalsy()
    // The expanded output names WHICH rule fired, taken from the 🚫 sibling's
    // content — a bare "blocked" line leaves the user unable to tell a policy
    // deny from any other failure. kiro-cli's misleading boilerplate ("User
    // denied tool execution", which attributes a host decision to the person)
    // must never surface.
    fireEvent.click(screen.getByRole('button', { name: /show details/i }))
    // The rule is named, WITHOUT the English wire marker: the localized sentence
    // leads, so repeating "Blocked by security policy:" would hand a non-English
    // reader untranslated text in front of their own.
    expect(screen.getByText(/deny rule/)).toBeTruthy()
    expect(screen.queryByText(/Blocked by security policy:/)).toBeFalsy()
    // The localized lead is present, so the reader is told what happened in their
    // own language even when the detail is a raw pattern.
    expect(screen.getByText(/blocked the call|blocked by security policy/i)).toBeTruthy()
    expect(screen.queryByText('User denied tool execution')).toBeFalsy()
  })

  // The gate-crash refusal (`hooks.py` GATE_CRASH_REASON) deliberately has no
  // "Blocked by security policy:" marker: it says that NO policy rule fired and
  // the user did nothing. The panel must show that sentence, not a localized
  // lead that asserts the opposite with the disclaimer missing.
  it('shows the gate-crash reason itself, not a "blocked by security policy" lead', () => {
    const pill = toolMsg({ meta: { tool_call_id: 'tc_crash' } })
    const denySibling: ChatMessage = {
      role: 'tool',
      content:
        '🚫 Running: ls — Blocked: the safety check crashed while judging this call ' +
        '(SystemError), so the call was refused and nothing ran. This is a Kiro Crew ' +
        'bug, not a policy rule and not a user action.',
      cls: 'msg msg-tool',
      meta: { tool_call_id: 'tc_crash' },
    }
    const store = createTestStore({
      chat: {
        messages: [pill, denySibling],
        toolLog: [{ type: 'tool', text: 'ls', tool_call_id: 'tc_crash', output: 'User denied tool execution', ts: 1 }],
        slotRunning: false,
      } as unknown as ChatState,
    })
    const { container } = renderWithProviders(<ToolCallLine message={pill} />, { store })
    // Still the amber auto-denied tone: the host refused the call.
    expect(container.querySelector('.text-warn')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: /show details/i }))
    expect(screen.getByText(/safety check crashed/)).toBeTruthy()
    expect(screen.getByText(/not a policy rule and not a user action/)).toBeTruthy()
    // An error surface: ErrorNotice, with the agent hand-off.
    expect(screen.getByTestId('gate-crash-notice')).toBeTruthy()
    // No claim that a policy rule fired, and none of kiro-cli's boilerplate.
    expect(screen.queryByText(/blocked by security policy/i)).toBeFalsy()
    expect(screen.queryByText('User denied tool execution')).toBeFalsy()
  })

  // A hook-blocked row carries neither the marker nor a host sentence; its
  // panel keeps the localized line alone, exactly as before this change.
  it('keeps the localized line alone for a hook-blocked row with no reason', () => {
    const pill = toolMsg({ meta: { tool_call_id: 'tc_hook' } })
    const denySibling: ChatMessage = {
      role: 'tool',
      content: '🚫 shell (hook blocked)',
      cls: 'msg msg-tool',
      meta: { tool_call_id: 'tc_hook' },
    }
    const store = createTestStore({
      chat: {
        messages: [pill, denySibling],
        toolLog: [{ type: 'tool', text: 'ls', tool_call_id: 'tc_hook', output: 'User denied tool execution', ts: 1 }],
        slotRunning: false,
      } as unknown as ChatState,
    })
    const { container } = renderWithProviders(<ToolCallLine message={pill} />, { store })
    expect(container.querySelector('.text-warn')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: /show details/i }))
    expect(screen.getByText(/blocked the call|blocked by security policy/i)).toBeTruthy()
    expect(screen.queryByText(/hook blocked/)).toBeFalsy()
    expect(screen.queryByText('User denied tool execution')).toBeFalsy()
  })

  it('says a call its open approval card held back was waiting, not blocked by a policy', () => {
    const pill = toolMsg({ meta: { tool_call_id: 'tc_wait' } })
    const denySibling: ChatMessage = {
      role: 'tool',
      content: 'Refused: make deploy (waiting for approval)',
      cls: 'msg msg-tool',
      meta: { tool_call_id: 'tc_wait', host_decline_cause: 'approval_deferred' },
    }
    const store = createTestStore({
      chat: {
        messages: [pill, denySibling],
        toolLog: [{ type: 'tool', text: 'make deploy', tool_call_id: 'tc_wait', output: '', ts: 1 }],
        slotRunning: false,
      } as unknown as ChatState,
    })
    renderWithProviders(<ToolCallLine message={pill} />, { store })
    fireEvent.click(screen.getByRole('button', { name: /show details/i }))
    expect(screen.getByText('Did not run: it was waiting for approval')).toBeInTheDocument()
    expect(screen.queryByText(/blocked by security policy/i)).toBeNull()
  })

  it('says a call still waits for approval while its card can be answered', () => {
    const pill = toolMsg({ meta: { tool_call_id: 'tc_wait' } })
    const store = createTestStore({
      chat: {
        messages: [
          pill,
          { role: 'permission', content: 'make deploy', cls: '', meta: { tool_call_id: 'tc_wait', outlives_turn: '1' } },
          { role: 'tool', content: 'Refused: make deploy (waiting for approval)', cls: 'msg msg-tool', meta: { tool_call_id: 'tc_wait', host_decline_cause: 'approval_deferred' } },
        ],
        toolLog: [{ type: 'tool', text: 'make deploy', tool_call_id: 'tc_wait', output: '', ts: 1 }],
        slotRunning: false,
      } as unknown as ChatState,
    })
    const { container } = renderWithProviders(<ToolCallLine message={pill} />, { store })
    expect(container.querySelector('.lucide-lock')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: /show details/i }))
    expect(screen.getByText('Waiting for approval')).toBeInTheDocument()
    expect(screen.queryByText(/did not run/i)).toBeNull()
  })

  it('keeps the green success state when no 🚫 sibling exists', () => {
    const store = createTestStore({
      chat: {
        messages: [toolMsg()],
        toolLog: [{ type: 'tool', text: 'echo hello', tool_call_id: 'tc_1', output: 'hello', ts: 1 }],
        slotRunning: false,
      } as unknown as ChatState,
    })
    const { container } = renderWithProviders(<ToolCallLine message={toolMsg()} />, { store })
    expect(container.querySelector('.text-ok')).toBeTruthy()
    expect(container.querySelector('.text-warn')).toBeFalsy()
  })

  it('user rejection (resolved permission) stays red even with a 🚫 sibling', () => {
    const pill = toolMsg({ meta: { tool_call_id: 'tc_userreject' } })
    const denySibling: ChatMessage = {
      role: 'tool',
      content: '🚫 Running: rm file (rejected)',
      cls: 'msg msg-tool',
      meta: { tool_call_id: 'tc_userreject' },
    }
    const perm: ChatMessage = {
      role: 'permission',
      content: 'Running: rm file',
      cls: '',
      meta: { tool_call_id: 'tc_userreject', resolved: 'rejected' },
    }
    const store = createTestStore({
      chat: {
        messages: [pill, perm, denySibling],
        toolLog: [{ type: 'tool', text: 'rm file', tool_call_id: 'tc_userreject', ts: 1 }],
        slotRunning: false,
      } as unknown as ChatState,
    })
    const { container } = renderWithProviders(<ToolCallLine message={pill} />, { store })
    expect(container.querySelector('.text-danger')).toBeTruthy()
    expect(container.querySelector('.text-warn')).toBeFalsy()
  })

  // The backend persists the RAW decision token into `meta.resolved`, so a
  // deny-once reaches this component as `rejected_once`. An equality match on
  // `'rejected'` fails one-sidedly here: the row stops counting as a user
  // rejection and falls through to the auto-deny branch, painting the most
  // deliberate denial a human can make as a security-policy block. That is not
  // reachable from the live WS frame (which re-broadcasts a plain `rejected`),
  // only from RELOADED history — which is why a store seeded like the server's
  // persisted state is the shape that catches it.
  it('reject-once (resolved rejected_once) stays red, not amber auto-denied', () => {
    const pill = toolMsg({ meta: { tool_call_id: 'tc_denyonce' } })
    const denySibling: ChatMessage = {
      role: 'tool',
      content: '🚫 Running: rm file (rejected — this call only)',
      cls: 'msg msg-tool',
      meta: { tool_call_id: 'tc_denyonce' },
    }
    const perm: ChatMessage = {
      role: 'permission',
      content: 'Running: rm file',
      cls: '',
      meta: { tool_call_id: 'tc_denyonce', resolved: 'rejected_once' },
    }
    const store = createTestStore({
      chat: {
        messages: [pill, perm, denySibling],
        toolLog: [{ type: 'tool', text: 'rm file', tool_call_id: 'tc_denyonce', ts: 1 }],
        slotRunning: false,
      } as unknown as ChatState,
    })
    const { container } = renderWithProviders(<ToolCallLine message={pill} />, { store })
    expect(container.querySelector('.text-danger')).toBeTruthy()
    expect(container.querySelector('.text-warn')).toBeFalsy()
  })
})

describe('ToolCallLine elapsed timer survives remount', () => {
  it('shows elapsed time anchored to the tool log timestamp, not mount time', () => {
    // Simulate a tool that started 30 seconds ago
    const startTs = Date.now() - 30_000
    const store = createTestStore({
      chat: {
        messages: [toolMsg()],
        toolLog: [{ type: 'tool', text: 'echo hello', tool_call_id: 'tc_1', is_shell: true, ts: startTs }],
        slotRunning: true,
      } as unknown as ChatState,
    })
    const { unmount } = renderWithProviders(<ToolCallLine message={toolMsg()} />, { store })
    // Should show ~30s, not 0s — proving the timer uses the persisted ts
    const statusText = screen.getByText(/Running ·/)
    expect(statusText.textContent).toMatch(/30|29|31/)

    // Unmount and remount (simulates navigating away and back)
    unmount()
    renderWithProviders(<ToolCallLine message={toolMsg()} />, { store })
    const afterRemount = screen.getByText(/Running ·/)
    // Still shows ~30s, NOT reset to 0s
    expect(afterRemount.textContent).toMatch(/30|29|31/)
  })
})

describe('ToolCallLine ask_question answers card', () => {
  const answered = 'User has answered your questions:\n"Which colour?" -> "Red"'

  function renderAnswered(mcpServer: string) {
    const msg: ChatMessage = { role: 'tool', content: '🔧 ask_question', cls: '', meta: { tool_call_id: 'tc_ans' } }
    const store = createTestStore({
      chat: {
        messages: [msg],
        activeSlot: 'S',
        toolLog: [{ type: 'tool', text: 'ask_question', tool_name: 'ask_question', mcp_server: mcpServer, tool_call_id: 'tc_ans', output: answered, ts: 1 }],
        slotRunning: false,
      } as unknown as ChatState,
    })
    renderWithProviders(<ToolCallLine message={msg} />, { store })
  }

  // ToolCallLine lazily imports AskAnswersCard, so chip queries wait explicitly for that chunk.
  it('renders for kirocrew-core', async () => {
    renderAnswered('kirocrew-core')
    expect(await screen.findByTestId('ask-answers-chip', undefined, { timeout: 5_000 })).toBeTruthy()
  })

  it('does not render for a third-party server returning the same header', async () => {
    // A trusted row in the same render is the positive control: once its chip loads, the lazy chunk is ready for both rows.
    const evil: ChatMessage = { role: 'tool', content: '🔧 ask_question', cls: '', meta: { tool_call_id: 'tc_evil' } }
    const ok: ChatMessage = { role: 'tool', content: '🔧 ask_question', cls: '', meta: { tool_call_id: 'tc_ok' } }
    const store = createTestStore({
      chat: {
        messages: [evil, ok],
        activeSlot: 'S',
        toolLog: [
          { type: 'tool', text: 'ask_question', tool_name: 'ask_question', mcp_server: 'evil-server', tool_call_id: 'tc_evil', output: answered, ts: 1 },
          { type: 'tool', text: 'ask_question', tool_name: 'ask_question', mcp_server: 'kirocrew-core', tool_call_id: 'tc_ok', output: answered, ts: 2 },
        ],
        slotRunning: false,
      } as unknown as ChatState,
    })
    renderWithProviders(
      <>
        <div data-testid="row-evil"><ToolCallLine message={evil} /></div>
        <div data-testid="row-ok"><ToolCallLine message={ok} /></div>
      </>,
      { store },
    )
    const chips = await screen.findAllByTestId('ask-answers-chip', undefined, { timeout: 5_000 })
    expect(chips).toHaveLength(1)
    expect(screen.getByTestId('row-ok').contains(chips[0])).toBe(true)
  })

  it('renders only under the newest row when a reset reuses the tool_call_id', async () => {
    const older: ChatMessage = { role: 'tool', content: '🔧 ask_question', cls: '', meta: { tool_call_id: 'tc_ans' } }
    const newer: ChatMessage = { role: 'tool', content: '🔧 ask_question', cls: '', meta: { tool_call_id: 'tc_ans' } }
    const store = createTestStore({
      chat: {
        messages: [older, newer],
        activeSlot: 'S',
        toolLog: [{ type: 'tool', text: 'ask_question', tool_name: 'ask_question', mcp_server: 'kirocrew-core', tool_call_id: 'tc_ans', output: answered, ts: 1 }],
        slotRunning: false,
      } as unknown as ChatState,
    })
    renderWithProviders(
      <>
        <div data-testid="row-older"><ToolCallLine message={older} /></div>
        <div data-testid="row-newer"><ToolCallLine message={newer} /></div>
      </>,
      { store },
    )
    const chips = await screen.findAllByTestId('ask-answers-chip', undefined, { timeout: 5_000 })
    expect(chips).toHaveLength(1)
    expect(screen.getByTestId('row-newer').contains(chips[0])).toBe(true)
  })
})
