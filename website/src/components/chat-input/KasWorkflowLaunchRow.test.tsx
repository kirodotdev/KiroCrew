/**
 * The "+" menu's "Use workflows" row: drawn only while the chat offers the option,
 * showing the chat's value in the copy keyed by value id, setting a pick for that
 * chat alone and showing the agent's answer, and keeping the earlier value when the
 * agent refuses.
 */
import { createElement } from 'react'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { api } from '../../api/client'
import { KasWorkflowLaunchRow } from './KasWorkflowLaunchRow'

vi.mock('../../api/client', () => ({
  api: { chatSlotSelectionCapabilities: vi.fn(), chatSlotWorkflowLaunch: vi.fn() },
}))

const readCapabilities = vi.mocked(api.chatSlotSelectionCapabilities)
const writeLaunch = vi.mocked(api.chatSlotWorkflowLaunch)

/** The three values with the agent's own names, as a live session reports them. */
const AGENT_OPTIONS = [
  { value: 'when-asked', name: 'When asked' },
  { value: 'large-tasks', name: 'Large tasks only' },
  { value: 'delegate-all', name: 'Delegate all work' },
]

function capabilities(setting?: { value: string; options: { value: string; name?: string }[] }) {
  return { known: true, backend: 'kas', ...(setting ? { workflow_launch: setting } : {}) }
}

function renderRow(slot: string | null = 'chat-1') {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  const view = render(createElement(QueryClientProvider, { client: queryClient }, createElement(KasWorkflowLaunchRow, { slot })))
  return { ...view, queryClient }
}

/** Render the row for chat-1 and give its button once the chat's read has answered. */
async function findRow() {
  renderRow()
  return screen.findByRole('button', { name: /Use workflows/ })
}

describe('KasWorkflowLaunchRow', () => {
  beforeEach(() => {
    readCapabilities.mockReset()
    writeLaunch.mockReset()
  })

  it('draws nothing for a chat that offers no option', async () => {
    // Given: a chat whose session offers no Use workflows option
    readCapabilities.mockResolvedValue(capabilities())

    // When: the row renders and the chat's read answers
    const { container, queryClient } = renderRow()
    await waitFor(() => expect(queryClient.getQueryData(['slot-selection-capabilities', 'chat-1'])).toBeDefined())

    // Then: there is no row and nothing in its place
    expect(container).toBeEmptyDOMElement()
  })

  it('reads nothing and draws nothing without a chat', () => {
    // Given / When: the row renders for no chat
    const { container } = renderRow(null)

    // Then: nothing is read or drawn
    expect(readCapabilities).not.toHaveBeenCalled()
    expect(container).toBeEmptyDOMElement()
  })

  it('names and checks no value while the chat\'s own is unknown, and still takes a pick', async () => {
    // Given: a chat whose saved session is not loaded yet
    readCapabilities.mockResolvedValue(capabilities({ value: '', options: AGENT_OPTIONS }))
    writeLaunch.mockResolvedValue({ ok: true, workflow_launch: { value: 'large-tasks', options: AGENT_OPTIONS } })

    // When: the row renders and unfolds
    const row = await findRow()
    expect(row.textContent).toBe('Use workflows')
    fireEvent.click(row)

    // Then: none of the values is checked, the first is the group's Tab stop, and a pick is taken
    const radios = screen.getAllByRole('radio')
    expect(radios.map(r => r.getAttribute('aria-checked'))).toEqual(['false', 'false', 'false'])
    expect(radios.map(r => r.tabIndex)).toEqual([0, -1, -1])
    fireEvent.click(radios[1])
    await waitFor(() => expect(row).toHaveTextContent('Only for large tasks'))
    expect(writeLaunch).toHaveBeenCalledWith('chat-1', 'large-tasks')
  })

  it("shows the chat's value in its own label, not the agent's name for it", async () => {
    // Given: a chat whose session runs large-tasks
    readCapabilities.mockResolvedValue(capabilities({ value: 'large-tasks', options: AGENT_OPTIONS }))

    // When: the row renders
    const row = await findRow()

    // Then: the row names the setting and the value's label
    expect(row).toHaveTextContent('Use workflows')
    expect(row).toHaveTextContent('Only for large tasks')
    expect(row).not.toHaveTextContent('Large tasks only')
  })

  it('unfolds every offered value with its label and subtitle, the current one checked', async () => {
    // Given: a chat on the default
    readCapabilities.mockResolvedValue(capabilities({ value: 'when-asked', options: AGENT_OPTIONS }))

    // When: the person opens the row
    fireEvent.click(await findRow())

    // Then: the three values show with their subtitles and the default is checked
    const group = screen.getByRole('radiogroup', { name: 'Use workflows' })
    const radios = within(group).getAllByRole('radio')
    expect(radios.map(r => r.textContent)).toEqual([
      'Only when askedKiro handles tasks in your active session and starts a workflow only when requested.',
      'Only for large tasksKiro uses workflows on its own for multi-step tasks or tasks that need more context.',
      'As much as possibleKiro will attempt to route most tasks, such as code reading, implementation, testing, and review, to workflows.',
    ])
    expect(within(group).getByRole('radio', { name: 'Only when asked' })).toHaveAttribute('aria-checked', 'true')
    expect(within(group).getByRole('radio', { name: 'As much as possible' })).toHaveAttribute('aria-checked', 'false')
    // and a line over them says what a pick reaches
    expect(screen.getByText('Applies to this chat and to new chats.')).toBeInTheDocument()
  })

  it("sends the pick through this chat and shows the agent's answer", async () => {
    // Given: a chat on the default whose agent answers the write with large-tasks
    readCapabilities.mockResolvedValue(capabilities({ value: 'when-asked', options: AGENT_OPTIONS }))
    writeLaunch.mockResolvedValue({ ok: true, workflow_launch: { value: 'large-tasks', options: AGENT_OPTIONS } })
    fireEvent.click(await findRow())

    // When: the person picks As much as possible
    fireEvent.click(screen.getByRole('radio', { name: 'As much as possible' }))

    // Then: the chat's write carries the pick and the row shows what the agent answered
    await waitFor(() => expect(screen.getByRole('button', { name: /Use workflows/ })).toHaveTextContent('Only for large tasks'))
    expect(writeLaunch).toHaveBeenCalledTimes(1)
    expect(writeLaunch).toHaveBeenCalledWith('chat-1', 'delegate-all')
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('keeps the earlier value and tells the person when the agent refuses the pick', async () => {
    // Given: a chat on the default whose agent refuses the change
    readCapabilities.mockResolvedValue(capabilities({ value: 'when-asked', options: AGENT_OPTIONS }))
    writeLaunch.mockRejectedValue(new Error('Kiro Agent did not accept the change to Use workflows. This chat keeps its earlier setting.'))
    fireEvent.click(await findRow())

    // When: the person picks Only for large tasks
    fireEvent.click(screen.getByRole('radio', { name: 'Only for large tasks' }))

    // Then: the row still shows the earlier value and says why under it
    expect(await screen.findByRole('alert')).toHaveTextContent('This chat keeps its earlier setting.')
    expect(screen.getByRole('button', { name: /Use workflows/ })).toHaveTextContent('Only when asked')
  })

  it("titles a refused pick's notice with the words a failed save of a setting shows", async () => {
    // Given: a chat on the default whose agent refuses the change
    readCapabilities.mockResolvedValue(capabilities({ value: 'when-asked', options: AGENT_OPTIONS }))
    writeLaunch.mockRejectedValue(new Error('Kiro Agent did not accept the change to Use workflows. This chat keeps its earlier setting.'))
    fireEvent.click(await findRow())

    // When: the person picks Only for large tasks
    fireEvent.click(screen.getByRole('radio', { name: 'Only for large tasks' }))

    // Then: the notice leads with "Couldn't save this setting.", then the reason
    const notice = await screen.findByRole('alert')
    expect(within(notice).getByText("Couldn't save this setting.")).toBeInTheDocument()
    expect(notice).toHaveTextContent('This chat keeps its earlier setting.')
  })

  it('says new chats will not start on a pick that could not be saved, and saves it on a second pick', async () => {
    // Given: a chat on the default whose agent takes the pick, but the gateway cannot save it
    const answer = { ok: true, workflow_launch: { value: 'delegate-all', options: AGENT_OPTIONS } }
    readCapabilities.mockResolvedValue(capabilities({ value: 'when-asked', options: AGENT_OPTIONS }))
    writeLaunch.mockResolvedValueOnce({ ...answer, not_saved: true }).mockResolvedValueOnce(answer)
    fireEvent.click(await findRow())

    // When: the person picks As much as possible
    fireEvent.click(screen.getByRole('radio', { name: 'As much as possible' }))

    // Then: the row shows the value this chat now uses and says new chats keep theirs
    const notice = await screen.findByRole('status')
    expect(notice).toHaveTextContent("This chat uses “As much as possible”, but new chats won't start on it: it couldn't be saved. Pick it again to retry.")
    expect(screen.getByRole('button', { name: /Use workflows/ })).toHaveTextContent('As much as possible')

    // When: the person picks the same value again and the save goes through
    fireEvent.click(screen.getByRole('button', { name: /Use workflows/ }))
    fireEvent.click(screen.getByRole('radio', { name: 'As much as possible' }))

    // Then: the pick is sent again and the notice goes
    await waitFor(() => expect(writeLaunch).toHaveBeenCalledTimes(2))
    expect(writeLaunch).toHaveBeenLastCalledWith('chat-1', 'delegate-all')
    await waitFor(() => expect(screen.queryByRole('status')).not.toBeInTheDocument())
  })

  it('sends the shown value again after an answer that did not say which value the chat runs', async () => {
    // Given: a chat whose last pick was answered with "could not confirm"
    readCapabilities.mockResolvedValue(capabilities({ value: 'when-asked', options: AGENT_OPTIONS }))
    writeLaunch.mockRejectedValueOnce(new Error("Couldn't confirm the change. Choose it again in a moment."))
      .mockResolvedValueOnce({ ok: true, workflow_launch: { value: 'when-asked', options: AGENT_OPTIONS } })
    fireEvent.click(await findRow())
    fireEvent.click(screen.getByRole('radio', { name: 'Only for large tasks' }))
    await screen.findByRole('alert')

    // When: the person picks the value the row shows
    fireEvent.click(screen.getByRole('button', { name: /Use workflows/ }))
    fireEvent.click(screen.getByRole('radio', { name: 'Only when asked' }))

    // Then: it is sent, so the chat ends on the value the row shows
    await waitFor(() => expect(writeLaunch).toHaveBeenLastCalledWith('chat-1', 'when-asked'))
    await waitFor(() => expect(screen.queryByRole('alert')).not.toBeInTheDocument())
  })

  it('posts nothing for a value the agent reports, nor for a pick of the current value', async () => {
    // Given: a chat whose agent reports delegate-all, a value nobody picked here
    readCapabilities.mockResolvedValue(capabilities({ value: 'delegate-all', options: AGENT_OPTIONS }))
    fireEvent.click(await findRow())

    // When: the person picks the value the chat already runs
    fireEvent.click(screen.getByRole('radio', { name: 'As much as possible' }))

    // Then: nothing is written, so nothing is remembered, and the list folds
    expect(writeLaunch).not.toHaveBeenCalled()
    expect(screen.queryByRole('radiogroup')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Use workflows/ })).toHaveTextContent('As much as possible')
  })

  it("shows the agent's own name and no subtitle for a value id with no copy", async () => {
    // Given: an agent that offers a fourth value this copy does not know
    const options = [...AGENT_OPTIONS, { value: 'review-only', name: 'Reviews only' }]
    readCapabilities.mockResolvedValue(capabilities({ value: 'review-only', options }))

    // When: the person opens the row
    const row = await findRow()
    fireEvent.click(row)

    // Then: the row and the choice use the agent's name, and the choice has no subtitle
    expect(row).toHaveTextContent('Reviews only')
    const unknown = screen.getByRole('radio', { name: 'Reviews only' })
    expect(unknown).toHaveTextContent(/^Reviews only$/)
    expect(unknown).not.toHaveAttribute('aria-describedby')
  })

  it('shows the value a new chat will start on before it has a session', async () => {
    // Given: a new chat with no session, whose first session will start on the remembered pick
    readCapabilities.mockResolvedValue(capabilities({
      value: 'delegate-all',
      options: [{ value: 'when-asked' }, { value: 'large-tasks' }, { value: 'delegate-all' }],
    }))

    // When: the row renders
    const row = await findRow()

    // Then: it shows that value's label, though only a live session has the agent's names
    expect(row).toHaveTextContent('As much as possible')
  })
})
