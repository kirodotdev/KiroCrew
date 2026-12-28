/**
 * A spawn prompt's reason (the sentence before its `spawn_run(`) is drawn whole
 * beside the controls that decide it: on the command-center card, the
 * notification detail panel and the notification feed row. A prompt that
 * carries none draws nothing more.
 */
import { describe, it, expect, vi } from 'vitest'
import { screen } from '@testing-library/react'

import { renderWithProviders, createTestStore } from './helpers'
import type { RootState } from '../store'
import AttentionCard from '../pages/chat/command-center/AttentionCard'
import type { AttentionItem } from '../pages/chat/command-center/model'
import NotificationDetailPanel from '../components/notifications/NotificationDetailPanel'
import NotificationFeed from '../components/notifications/NotificationFeed'
import type { Notification } from '../types'

vi.mock('../api/client', () => ({
  api: { decideApproval: vi.fn(), ackNotification: vi.fn().mockResolvedValue({}), unackNotification: vi.fn().mockResolvedValue({}), deleteNotification: vi.fn().mockResolvedValue({}) },
  ApiError: class extends Error {},
}))
vi.mock('../components/MarkdownRenderer', () => ({
  default: ({ content }: { content: string }) => <span>{content}</span>,
  Lightbox: () => null,
}))
vi.mock('../pages/chat', () => ({ CronAckBar: () => null }))
vi.mock('../pages/chat/useJevAutoSend', () => ({ useJevAutoSend: () => false }))

globalThis.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} } as unknown as typeof ResizeObserver

const REASON = 'OpenAI Codex runs guard-hooked without its preToolUse hook, and its file sets it to run before each tool call.'

const spawnItem = (tool: string): AttentionItem => ({
  id: 'approval:child:spawn:a1', kind: 'approval', slot: 'child', native: false,
  approval: { id: 'spawn:a1', instance: 'inst-a1', slot: 'dashboard:child', source: 'subagent', tool, tool_input: '' },
})

const note = (extra: Partial<Notification>): Notification => ({
  kind: 'approval', ts: '2026-12-03T12:00:00Z', title: 'Tool approval: spawn_run(build)',
  body: 'subagent', approval_id: 'spawn:a1', approval_instance: 'inst-a1', _local: true, ...extra,
})

function withNotes(items: Notification[]) {
  return createTestStore({ notifications: { items } as RootState['notifications'] })
}

describe('a spawn prompt reason beside its controls', () => {
  it.each([true, false])('command-center card (reason=%s)', reasoned => {
    const tool = reasoned ? `${REASON} spawn_run(build the docs)` : 'spawn_run(build the docs)'
    renderWithProviders(<AttentionCard item={spawnItem(tool)} title="Worker" />)
    const drawn = screen.queryByTestId('attention-approval-reason')
    if (reasoned) expect(drawn?.textContent).toBe(REASON)
    else expect(drawn).toBeNull()
  })

  it.each([true, false])('notification detail panel (reason=%s)', reasoned => {
    const n = note(reasoned ? { approval_reason: REASON } : {})
    renderWithProviders(<NotificationDetailPanel n={n} onClose={vi.fn()} />, { store: withNotes([n]) })
    const drawn = screen.queryByTestId('notif-approval-reason')
    if (reasoned) expect(drawn?.textContent).toBe(REASON)
    else expect(drawn).toBeNull()
  })

  it.each([true, false])('notification feed row (reason=%s)', reasoned => {
    const n = note(reasoned ? { approval_reason: REASON } : {})
    renderWithProviders(<NotificationFeed selectedTs={null} onSelect={() => {}} variant="panel" />, { store: withNotes([n]) })
    const drawn = screen.queryByTestId('approval-reason')
    if (reasoned) expect(drawn?.textContent).toBe(REASON)
    else expect(drawn).toBeNull()
  })
})
