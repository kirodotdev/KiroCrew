import { describe, it, expect, vi, beforeEach } from 'vitest'

vi.mock("@radix-ui/react-dropdown-menu", async () => await import("./__mocks__/@radix-ui/react-dropdown-menu"))
vi.mock("@radix-ui/react-popover", async () => await import("./__mocks__/@radix-ui/react-popover"))
vi.mock('../lib/basePath', async (original) => ({
  ...await original<typeof import('../lib/basePath')>(),
  isRelayedPane: vi.fn(() => false),
}))
vi.mock('../pierre', async () => {
  const actual = await vi.importActual<typeof import('../pierre')>('../pierre')
  const { PlainCodeFallback } = await vi.importActual<typeof import('../pierre/PlainCodeFallback')>('../pierre/PlainCodeFallback')
  return { ...actual, PierreCode: ({ file }: { file: { contents: string } }) => <PlainCodeFallback text={file.contents} /> }
})

import { screen, fireEvent, waitFor } from '@testing-library/react'
import { renderWithProviders, createTestStore } from './helpers'
import ChatInput from '../components/ChatInput'
import { api } from '../api/client'
import { i18nT } from '../i18n/t'
import { defaultProps, stateWithApproval } from './approvalCardFixtures'
import { isRelayedPane } from '../lib/basePath'

vi.mock('../api/client', () => {
  class MockApiError extends Error {
    readonly status: number
    readonly body: string
    constructor(status: number, message: string, body = '') {
      super(message)
      this.name = 'ApiError'
      this.status = status
      this.body = body
    }
  }
  return {
    api: {
      resolveApproval: vi.fn(() => Promise.resolve({})),
      decideApproval: vi.fn(() => Promise.resolve({})),
      approveChatSlot: vi.fn(() => Promise.resolve({})),
      createLesson: vi.fn(() => Promise.resolve({ ok: true, outcome: 'inserted', reason: '' })),
      spawnList: vi.fn(() => Promise.resolve({ agents: [] })),
      setSoftConfirmRow: vi.fn(() => Promise.resolve({ rows: [] })),
      addSoftConfirmAllow: vi.fn(() => Promise.resolve({ rows: [] })),
      sharedCrewCapabilities: vi.fn(() => Promise.resolve(null)),
      sharedCrewMode: vi.fn(() => Promise.resolve(null)),
      sharedCrewPeople: vi.fn(() => Promise.resolve(null)),
      sharedCrewViewer: vi.fn(() => Promise.resolve(null)),
    },
    ApiError: MockApiError,
  }
})

const REASON = () => i18nT('components.rejectDropdown.reason_placeholder')
const REMEMBER = () => i18nT('components.rejectDropdown.remember_this')
const LESSON = 'Rejected "ls /tmp": list the project folder instead'

function renderCard(memoryMode?: string, linkedSessionKey?: string, slotMemoryMode?: string, approvalMeta: Record<string, unknown> = {}) {
  const state = stateWithApproval()
  const card = (state.chat!.messages as { meta?: Record<string, unknown> }[])[1]
  card.meta = { ...card.meta, rejection_reason_accepted: '1', ...approvalMeta }
  const slot = state.dashboard!.slots[0] as { linked_session_key?: string; memory_mode?: string }
  if (linkedSessionKey) slot.linked_session_key = linkedSessionKey
  if (slotMemoryMode) slot.memory_mode = slotMemoryMode
  const store = createTestStore(state)
  renderWithProviders(<ChatInput {...defaultProps} {...(memoryMode ? { memoryMode } : {})} />, { store })
}

function rejectWithReason(tick: boolean) {
  fireEvent.click(screen.getByRole('button', { name: 'Reject' }))
  fireEvent.change(screen.getByRole('textbox', { name: REASON() }), { target: { value: 'list the project folder instead' } })
  if (tick) fireEvent.click(screen.getByRole('checkbox', { name: REMEMBER() }))
  fireEvent.click(screen.getAllByRole('menuitem').find(b => b.textContent?.startsWith('Reject once'))!)
}

beforeEach(() => {
  vi.clearAllMocks()
  vi.mocked(isRelayedPane).mockReturnValue(false)
  vi.mocked(api.approveChatSlot).mockReset()
  vi.mocked(api.approveChatSlot).mockResolvedValue({} as never)
  vi.mocked(api.createLesson).mockReset()
  vi.mocked(api.createLesson).mockResolvedValue({ ok: true, outcome: 'inserted', reason: '' } as never)
  vi.mocked(api.sharedCrewCapabilities).mockResolvedValue(null as never)
  vi.mocked(api.sharedCrewMode).mockResolvedValue(null as never)
  vi.mocked(api.sharedCrewPeople).mockResolvedValue(null as never)
})

describe('Remember this on the chat approval card', () => {
  it('saves the lesson for this chat once the rejection has landed', async () => {
    renderCard()
    rejectWithReason(true)
    // As the chat's session, the key a Bot's store is bound under, never the bare slot.
    await waitFor(() => expect(api.createLesson).toHaveBeenCalledWith(LESSON, 'tool', undefined, 'dashboard:slot-1'))
    expect(api.approveChatSlot).toHaveBeenCalledWith('slot-1', 'rejected_once', expect.objectContaining({ reason: 'list the project folder instead' }))
    expect(vi.mocked(api.approveChatSlot).mock.invocationCallOrder[0])
      .toBeLessThan(vi.mocked(api.createLesson).mock.invocationCallOrder[0])
    expect(await screen.findByTestId('approval-receipt')).toHaveTextContent(i18nT('components.chatInput.receipt_rejected_once_remembered'))
  })

  it('saves the lesson as the linked channel session for a chat that runs on one', async () => {
    renderCard(undefined, 'slack:1700000000.000100')
    rejectWithReason(true)
    await waitFor(() => expect(api.createLesson).toHaveBeenCalledWith(LESSON, 'tool', undefined, 'slack:1700000000.000100'))
    expect(api.approveChatSlot).toHaveBeenCalledWith('slot-1', 'rejected_once', expect.anything())
  })

  it('offers no Remember this in a relayed pane', async () => {
    vi.mocked(isRelayedPane).mockReturnValue(true)
    renderCard()
    fireEvent.click(screen.getByRole('button', { name: 'Reject' }))
    const reason = screen.getByRole('textbox', { name: REASON() })
    expect(screen.queryByRole('checkbox', { name: REMEMBER() })).toBeNull()
    fireEvent.change(reason, { target: { value: 'list the project folder instead' } })
    fireEvent.click(screen.getAllByRole('menuitem').find(b => b.textContent?.startsWith('Reject once'))!)
    await waitFor(() => expect(api.approveChatSlot).toHaveBeenCalled())
    expect(api.createLesson).not.toHaveBeenCalled()
  })

  it('names an MCP call by server and tool, not the agent purpose', async () => {
    renderCard(undefined, undefined, undefined, {
      is_shell: '',
      tool_purpose: 'List open issues',
      mcp_server: 'github',
      tool_name: 'list_issues',
      full_command: undefined,
      base_command: undefined,
    })
    expect(screen.getByTestId('approval-title')).toHaveTextContent('List open issues')
    rejectWithReason(true)
    const lesson = i18nT('components.rejectDropdown.lesson_rule', {
      call: '@github/list_issues',
      reason: 'list the project folder instead',
    })
    await waitFor(() => expect(api.createLesson).toHaveBeenCalledWith(lesson, 'tool', undefined, 'dashboard:slot-1'))
  })

  it('names a browser site grant call by its tool with its host in parentheses', async () => {
    // A site grant's `full_command` is the host, the grant's scope, not the call.
    // The lesson is written in the user's language, so the join is punctuation.
    renderCard(undefined, undefined, undefined, {
      is_shell: '',
      tool_purpose: 'Open the docs',
      mcp_server: 'kirocrew-core',
      tool_name: 'browser',
      full_command: 'example.org',
      base_command: undefined,
      browser_trust_class: 'act',
    })
    rejectWithReason(true)
    const lesson = i18nT('components.rejectDropdown.lesson_rule', {
      call: '@kirocrew-core/browser (example.org)',
      reason: 'list the project folder instead',
    })
    await waitFor(() => expect(api.createLesson).toHaveBeenCalledWith(lesson, 'tool', undefined, 'dashboard:slot-1'))
  })

  it('posts no lesson when Remember this is not ticked', async () => {
    renderCard()
    rejectWithReason(false)
    await waitFor(() => expect(api.approveChatSlot).toHaveBeenCalled())
    expect(await screen.findByTestId('approval-receipt')).toHaveTextContent(i18nT('components.chatInput.receipt_rejected_once'))
    expect(api.createLesson).not.toHaveBeenCalled()
  })

  it('keeps the submitted draft when the rejection send can be retried', async () => {
    vi.mocked(api.approveChatSlot).mockRejectedValueOnce(new Error('network'))
    renderCard()
    rejectWithReason(true)
    await screen.findByTestId('approval-decision-error')
    fireEvent.click(screen.getByRole('button', { name: 'Reject' }))
    expect(screen.getByRole('textbox', { name: REASON() })).toHaveValue('list the project folder instead')
    expect(screen.getByRole('checkbox', { name: REMEMBER() })).toBeChecked()
    expect(api.createLesson).not.toHaveBeenCalled()
  })

  it('says the lesson was not saved, as an error, and keeps the rejection, when the lessons route refuses it', async () => {
    vi.mocked(api.createLesson).mockRejectedValueOnce(new Error('Memory writes are not allowed in this session mode.'))
    renderCard()
    rejectWithReason(true)
    const notice = await screen.findByTestId('approval-decision-error')
    expect(notice).toHaveAttribute('role', 'alert')
    expect(notice).toHaveTextContent(i18nT('components.chatInput.receipt_rejected_lesson_failed', {
      error: 'Memory writes are not allowed in this session mode.',
    }))
    expect(api.approveChatSlot).toHaveBeenCalledTimes(1)
    expect(screen.queryByRole('button', { name: 'Reject' })).toBeNull()
  })

  it('says so when the store declines the lesson', async () => {
    vi.mocked(api.createLesson).mockResolvedValueOnce({ ok: false, outcome: 'refused', reason: 'volatile_session_fact' } as never)
    renderCard()
    rejectWithReason(true)
    expect(await screen.findByTestId('approval-decision-error'))
      .toHaveTextContent(i18nT('components.chatInput.receipt_rejected_lesson_failed', { error: 'volatile_session_fact' }))
  })

  it('is not offered in a chat that keeps no memory', () => {
    renderCard('incognito')
    fireEvent.click(screen.getByRole('button', { name: 'Reject' }))
    expect(screen.getByRole('textbox', { name: REASON() })).toBeInTheDocument()
    expect(screen.queryByRole('checkbox', { name: REMEMBER() })).toBeNull()
  })

  it.each(['incognito', 'temporary'])('is not offered when the slot row is %s and no memory mode prop is passed', (memoryMode) => {
    renderCard(undefined, undefined, memoryMode)
    fireEvent.click(screen.getByRole('button', { name: 'Reject' }))
    expect(screen.getByRole('textbox', { name: REASON() })).toBeInTheDocument()
    expect(screen.queryByRole('checkbox', { name: REMEMBER() })).toBeNull()
  })
})
