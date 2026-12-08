/**
 * A failed tag-list read must not look like an empty tag list. The folder
 * dialog shows "Tags couldn't load." with a Retry link when `['chat-tags']`
 * fails, and the hook lane help names the failure. The per-chat tag picker and
 * the Manage-tags list read the same query and showed "No tags yet" or no rows,
 * so a person whose tags are saved sees them as gone and may create them again
 * (the store keeps two tags of one name).
 */
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { MemoryRouter } from 'react-router-dom'
import { createTestStore } from './helpers'
import { ThemeProvider } from '../hooks/useTheme'

vi.mock('../api/client', () => ({
  api: {
    chatTags: vi.fn(),
    setSlotTags: vi.fn().mockResolvedValue({ ok: true }),
    createChatTag: vi.fn().mockResolvedValue({ ok: true }),
    updateChatTag: vi.fn().mockResolvedValue({ ok: true }),
    adoptChatTag: vi.fn().mockResolvedValue({ ok: true }),
    deleteChatTag: vi.fn().mockResolvedValue({ ok: true }),
  },
}))

import { api } from '../api/client'
import SlotTagPopover from '../components/SlotTagPopover'
import TagManagerList from '../components/TagManagerList'
import { TagPopoverProvider } from '../hooks/useTagPopover'
import type { RootState } from '../store'

const TAGS = [
  { id: 't1', name: 'Alpha', color: '#ff0000', order: 0, agent: 'none', agent_provenanced: true, agent_store_degraded: false },
  { id: 't2', name: 'Beta', color: '#00ff00', order: 1, agent: 'none', agent_provenanced: true, agent_store_degraded: false },
]
const chatTags = api.chatTags as ReturnType<typeof vi.fn>
const ERROR_TEXT = "Tags couldn't load."

const dashboardState = {
  status: {}, connected: true, slots: [{ key: 'chat-1-100', tags: [] }], approvalMode: 'normal',
  channelTrusted: false, refreshTrigger: 0, unreadSlots: [], slotsLoaded: true, updateProgress: null,
  subagentRunning: {}, subagentDetails: {}, subagentText: {},
  sessionDefaultColor: null, sessionColorsMode: 'tint', sessionColorsPalette: 'horizon', sessionColorsIntensity: 'clear',
  enabledAppIds: [],
} as unknown as RootState['dashboard']

function mount(ui: 'picker' | 'manager') {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  const store = createTestStore({ dashboard: dashboardState })
  const body = ui === 'picker'
    ? <TagPopoverProvider initialSlotKey="chat-1-100"><SlotTagPopover /></TagPopoverProvider>
    : <TagManagerList mode="manage" />
  const view = render(
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <ThemeProvider>
          <MemoryRouter>{body}</MemoryRouter>
        </ThemeProvider>
      </Provider>
    </QueryClientProvider>,
  )
  return { qc, ...view }
}

/** A tag row: the picker prints the name, the Manage list holds it in a rename field. */
const alpha = (ui: 'picker' | 'manager') =>
  ui === 'picker' ? screen.findByText('Alpha') : screen.findByDisplayValue('Alpha')

beforeEach(() => {
  chatTags.mockReset()
})

describe.each([['picker' as const], ['manager' as const]])('tag list in the %s', (ui) => {
  it('says the tags did not load, rather than showing an empty list, when the first read fails', async () => {
    chatTags.mockRejectedValue(new Error('gateway starting'))
    mount(ui)
    expect(await screen.findByText(ERROR_TEXT)).toBeInTheDocument()
    expect(screen.queryByText(/No tags yet/)).toBeNull()
  })

  it('reads again on Retry and then lists the tags', async () => {
    chatTags.mockRejectedValueOnce(new Error('gateway starting')).mockResolvedValue(TAGS)
    mount(ui)
    fireEvent.click(await screen.findByRole('button', { name: 'Retry' }))
    expect(await alpha(ui)).toBeInTheDocument()
    expect(screen.queryByText(ERROR_TEXT)).toBeNull()
  })

  it('keeps the tags it has when a later read fails', async () => {
    chatTags.mockResolvedValueOnce(TAGS).mockRejectedValue(new Error('gateway starting'))
    const { qc } = mount(ui)
    expect(await alpha(ui)).toBeInTheDocument()
    const reads = chatTags.mock.calls.length
    await qc.invalidateQueries({ queryKey: ['chat-tags'] })
    await waitFor(() => expect(chatTags.mock.calls.length).toBeGreaterThan(reads))
    await waitFor(() => expect(qc.getQueryState(['chat-tags'])?.status).toBe('error'))
    expect(await alpha(ui)).toBeInTheDocument()
    expect(screen.queryByText(/No tags yet/)).toBeNull()
    expect(screen.queryByText(ERROR_TEXT)).toBeNull()
  })

  it('keeps Retry while it asks again, then hands focus to the text box', async () => {
    let answer: (tags: typeof TAGS) => void = () => {}
    chatTags.mockRejectedValueOnce(new Error('gateway starting'))
      .mockImplementation(() => new Promise(resolve => { answer = resolve }))
    mount(ui)
    const retry = await screen.findByRole('button', { name: 'Retry' })
    const reads = chatTags.mock.calls.length
    retry.focus()
    fireEvent.click(retry)
    await waitFor(() => expect(chatTags.mock.calls.length).toBeGreaterThan(reads))
    expect(screen.getByText(ERROR_TEXT)).toBeInTheDocument()
    expect(document.activeElement).toBe(retry)
    answer(TAGS)
    expect(await alpha(ui)).toBeInTheDocument()
    const box = ui === 'picker' ? screen.getByRole('combobox') : screen.getByPlaceholderText(/New tag/)
    await waitFor(() => expect(document.activeElement).toBe(box))
  })

  it('shows no failure notice when the read succeeds', async () => {
    chatTags.mockResolvedValue(TAGS)
    mount(ui)
    expect(await alpha(ui)).toBeInTheDocument()
    expect(screen.queryByText(ERROR_TEXT)).toBeNull()
  })
})

it('still shows the empty-state line in the picker when the person has no tags', async () => {
  chatTags.mockResolvedValue([])
  mount('picker')
  expect(await screen.findByText(/No tags yet/)).toBeInTheDocument()
  expect(screen.queryByText(ERROR_TEXT)).toBeNull()
})

it('keeps the empty-state line in the picker when a read after an empty list fails', async () => {
  chatTags.mockResolvedValueOnce([]).mockRejectedValue(new Error('gateway starting'))
  const { qc } = mount('picker')
  expect(await screen.findByText(/No tags yet/)).toBeInTheDocument()
  const reads = chatTags.mock.calls.length
  await qc.invalidateQueries({ queryKey: ['chat-tags'] })
  await waitFor(() => expect(chatTags.mock.calls.length).toBeGreaterThan(reads))
  await waitFor(() => expect(qc.getQueryState(['chat-tags'])?.status).toBe('error'))
  expect(screen.getByText(/No tags yet/)).toBeInTheDocument()
  expect(screen.queryByText(ERROR_TEXT)).toBeNull()
})

it('hands focus into the Manage list when its create box is disabled after a keyboard Retry', async () => {
  const degraded = TAGS.map(t => ({ ...t, agent_store_degraded: true }))
  chatTags.mockRejectedValueOnce(new Error('gateway starting')).mockResolvedValue(degraded)
  mount('manager')
  const retry = await screen.findByRole('button', { name: 'Retry' })
  retry.focus()
  fireEvent.click(retry)
  expect(await alpha('manager')).toBeInTheDocument()
  expect(screen.getByPlaceholderText(/New tag/)).toBeDisabled()
  await waitFor(() => expect(screen.getByTestId('tag-scroll-region')).toContainElement(document.activeElement as HTMLElement))
})
