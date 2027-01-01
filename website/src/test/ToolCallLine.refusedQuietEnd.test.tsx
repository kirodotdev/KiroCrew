/**
 * A `nothing_to_do` call the gateway refused reads as refused, not as a quiet
 * end that landed.
 *
 * The applier refuses the quiet end on a turn a person opened
 * (`_nothing_to_do` in `src/kiro_crew/dashboard/session_directive_apply_slot.py`):
 * the row is done, carries no `meta.ends_turn`, and its output is the
 * applier's `Error: ...` line. An applied call's row has `ends_turn` and an
 * output that leads with the quiet-end outcome line. These tests drive the
 * replayed row (persisted meta only) and the live row (a tool-log entry) across
 * the applied, refused, applier-error, pre-`ends_turn` and third-party cases.
 */
import { describe, it, expect, beforeEach } from 'vitest'
import { screen, fireEvent } from '@testing-library/react'
import { renderWithProviders, createTestStore } from './helpers'
import ToolCallLine from '../pages/chat/ToolCallLine'
import type { RootState } from '../store'
import type { ChatMessage } from '../types'

type ChatState = RootState['chat']

const LS_KEY = 'mc-chat-config'
const TC = 'tc_quiet'

const REFUSED_OUTPUT =
  'Error: nothing_to_do was not applied — a person opened this turn, so it owes them a reply. Answer them in text now, in this same turn (even one line), before it ends. Do not call nothing_to_do again in this turn.'
const APPLIED_OUTPUT = 'Nothing new to report. patrol: no new activity on the watched PRs'
const APPLIER_ERROR_OUTPUT = 'Error applying nothing_to_do: boom'

if (typeof globalThis.ResizeObserver === 'undefined') {
  globalThis.ResizeObserver = class {
    observe() {}
    unobserve() {}
    disconnect() {}
  } as unknown as typeof ResizeObserver
}

beforeEach(() => {
  localStorage.clear()
  localStorage.setItem(LS_KEY, JSON.stringify({ simplifiedToolNames: true }))
})

/** A replayed tool row as the transcript persists it. */
function row(meta: Record<string, unknown>, content = 'Tool: @kirocrew-core/nothing_to_do'): ChatMessage {
  return {
    role: 'tool',
    content,
    cls: null as unknown as string,
    meta: { tool_call_id: TC, kind: 'other', mcp_server: 'kirocrew-core', done: true, ...meta },
  }
}

function renderRow(msg: ChatMessage, toolLog: unknown[] = []) {
  const store = createTestStore({
    chat: { activeSlot: 'A', messages: [msg], toolLog, slotRunning: false } as unknown as ChatState,
  })
  return renderWithProviders(<ToolCallLine message={msg} />, { store })
}

const statusIcon = (container: HTMLElement) => container.querySelector('svg.shrink-0[style]') as SVGElement | null

describe('ToolCallLine refused quiet end', () => {
  it('shows a refused call as refused, with no success mark', () => {
    const { container } = renderRow(row({ output: REFUSED_OUTPUT }))
    expect(screen.getByText('Quiet end refused')).toBeInTheDocument()
    expect(screen.queryByText('Nothing to report')).not.toBeInTheDocument()
    const icon = statusIcon(container)
    expect(icon?.getAttribute('class')).toContain('text-warn')
    expect(icon?.getAttribute('class')).not.toContain('text-ok')
  })

  it('opens on an error notice that offers the agent hand-off', () => {
    renderRow(row({ output: REFUSED_OUTPUT }))
    fireEvent.click(screen.getByRole('button', { name: /Show details/i }))
    const notice = screen.getByTestId('quiet-end-refused-notice')
    expect(notice.textContent).toContain('nothing_to_do was not applied')
    expect(screen.getByText('Ask the agent')).toBeInTheDocument()
  })

  it('shows no error notice on an applied call', () => {
    renderRow(row({ ends_turn: true, output: APPLIED_OUTPUT }))
    fireEvent.click(screen.getByRole('button', { name: /Show details/i }))
    expect(screen.queryByTestId('quiet-end-refused-notice')).toBeNull()
  })

  it('keeps the applied call exactly as before', () => {
    const { container } = renderRow(row({ ends_turn: true, output: APPLIED_OUTPUT }))
    expect(screen.getByText('Nothing to report')).toBeInTheDocument()
    expect(screen.queryByText('Quiet end refused')).not.toBeInTheDocument()
    expect(statusIcon(container)?.getAttribute('class')).toContain('text-ok')
  })

  it('shows an applier error as not applied too', () => {
    renderRow(row({ output: APPLIER_ERROR_OUTPUT }))
    expect(screen.getByText('Quiet end refused')).toBeInTheDocument()
  })

  it('keeps an applied row written before ends_turn existed as applied', () => {
    // Older transcripts carry no flag on any row; only the refusal's own
    // Error line marks a refused one.
    renderRow(row({ output: 'Quiet end requested for this turn.\n\nNothing new to report.' }))
    expect(screen.getByText('Nothing to report')).toBeInTheDocument()
  })

  it('reads a refusal from a live tool-log entry as well', () => {
    const msg = row({})
    const entry = {
      type: 'tool', text: '@kirocrew-core/nothing_to_do', tool_call_id: TC, kind: 'other',
      mcp_server: 'kirocrew-core', tool_name: 'nothing_to_do', output: REFUSED_OUTPUT, status: 'completed', ts: 1,
    }
    renderRow(msg, [entry])
    expect(screen.getByText('Quiet end refused')).toBeInTheDocument()
  })

  it('classifies each occurrence of a reused call id by its own row', () => {
    // A transcript-preserving reset can reuse an id: the live log entry belongs
    // to the newest row, so the older, unrelated call keeps its own look.
    const older: ChatMessage = {
      role: 'tool', content: 'Tool: @kirocrew-core/session_send', cls: null as unknown as string,
      meta: { tool_call_id: TC, kind: 'other', mcp_server: 'kirocrew-core', tool_name: 'session_send', done: true, output: 'Sent.' },
    }
    const newer = row({ tool_name: 'nothing_to_do', output: REFUSED_OUTPUT })
    const entry = {
      type: 'tool', text: '@kirocrew-core/nothing_to_do', tool_call_id: TC, kind: 'other',
      mcp_server: 'kirocrew-core', tool_name: 'nothing_to_do', output: REFUSED_OUTPUT, status: 'completed', ts: 2,
    }
    const store = createTestStore({
      chat: { activeSlot: 'A', messages: [older, newer], toolLog: [entry], slotRunning: false } as unknown as ChatState,
    })
    const first = renderWithProviders(<ToolCallLine message={older} />, { store })
    expect(first.queryByText('Quiet end refused')).toBeNull()
    first.unmount()
    renderWithProviders(<ToolCallLine message={newer} />, { store })
    expect(screen.getByText('Quiet end refused')).toBeInTheDocument()
  })

  it('leaves a same-named tool on another server alone', () => {
    renderRow(row({ mcp_server: 'other-server', output: 'Error: something' }, 'Tool: @other-server/nothing_to_do'))
    expect(screen.queryByText('Quiet end refused')).not.toBeInTheDocument()
  })
})
