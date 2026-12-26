/** Tests for the job form's "Start each run in a new chat" switch (issue #22701).
 *
 *  The switch is `new_chat_per_run`: every run of a stateless agent job opens its
 *  own chat tab on its own fresh session. It is offered on a new job and on a
 *  job with "Fresh session each run" on, and refused on a job that keeps one
 *  session until that switch is turned on.
 */

import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'

import { renderWithProviders } from './helpers'
import JobForm, { buildBody, parseJobDefaults } from '../components/JobForm'
import type { ChatFolder, CronJob } from '../types'
import { api } from '../api/client'

vi.mock('../api/client', () => ({
  api: {
    updateCron: vi.fn(),
    createCron: vi.fn(),
    models: vi.fn().mockResolvedValue({ models: [] }),
    kirocrewAgents: vi.fn().mockResolvedValue({ agents: [], default_agent: '' }),
    chatFolders: vi.fn(),
    kirocrewConfig: vi.fn(),
  },
}))

const FOLDERS: ChatFolder[] = [{ id: 'work', name: 'Work', order: 0 }, { id: 'home', name: 'Home', order: 1 }]
const SWITCH = 'Start each run in a new chat'
const FRESH = 'Fresh session each run'

function makeJob(overrides: Partial<CronJob> = {}): CronJob {
  return {
    id: 'nc1', name: 'monthly status', message: 'Draft the status update.', schedule: '', enabled: true,
    cron_expr: '0 9 8 * *', ...overrides,
  } as CronJob
}

beforeEach(() => {
  vi.mocked(api.chatFolders).mockResolvedValue(FOLDERS)
  vi.mocked(api.kirocrewConfig).mockResolvedValue({ dashboard: { folder_sort: 'custom' } })
  // Reset, not only answered: the tests read `mock.calls[0]`, which `restoreMocks`
  // leaves holding an earlier test's save.
  vi.mocked(api.createCron).mockReset().mockResolvedValue({})
  vi.mocked(api.updateCron).mockReset().mockResolvedValue({})
})

describe('the new-chat-per-run switch', () => {
  it('creates a job whose runs each open a new chat, filed into the picked folder', async () => {
    const onSaved = vi.fn()
    renderWithProviders(<JobForm layout="vertical" agents={[]} onSaved={onSaved} />)
    await userEvent.type(await screen.findByLabelText('Name'), 'monthly status')
    await userEvent.type(screen.getByLabelText('Message'), 'Draft the status update.')
    const toggle = screen.getByLabelText(SWITCH)
    expect(toggle).not.toBeChecked()
    await userEvent.click(toggle)
    expect(toggle).toBeChecked()
    // A new chat per run already starts each run fresh: that switch reads on and takes no input.
    expect(screen.getByLabelText(FRESH)).toBeChecked()
    expect(screen.getByLabelText(FRESH)).toHaveAttribute('aria-disabled', 'true')
    // The reason for the lock takes the description's place.
    expect(screen.getByText(/each of those runs already starts a fresh session/)).toBeVisible()
    expect(screen.queryByText(/opens no chat tab/)).not.toBeInTheDocument()
    // Each run's new tab is filed, so the picker takes input and says where it goes.
    const picker = screen.getByLabelText('Chat folder')
    expect(picker).toBeEnabled()
    expect(screen.getByText(/each new tab goes into the folder you pick/)).toBeVisible()
    expect(screen.getByText(/Chats from earlier runs stay where they are/)).toBeVisible()
    await userEvent.click(picker)
    await userEvent.click(await screen.findByText('Work'))
    await userEvent.click(screen.getByRole('button', { name: 'Create' }))
    await waitFor(() => expect(onSaved).toHaveBeenCalledOnce())
    expect(api.createCron).toHaveBeenCalledWith(expect.objectContaining({ new_chat_per_run: true, chat_folder_id: 'work' }))
    // The create route already makes a per-run job stateless, so the form leaves that to it.
    expect(vi.mocked(api.createCron).mock.calls[0][0]).not.toHaveProperty('persistent_session')
  })

  it('creates a stateless job that runs often with Fresh session each run', async () => {
    const onSaved = vi.fn()
    renderWithProviders(<JobForm layout="vertical" agents={[]} onSaved={onSaved} />)
    await userEvent.type(await screen.findByLabelText('Name'), 'poller')
    await userEvent.type(screen.getByLabelText('Message'), 'Check the queue.')
    // The row says what sets it apart from a new chat per run; the rest sits in the tips.
    expect(screen.getByText('For jobs that run often: each run starts with no chat history and opens no chat tab.')).toBeVisible()
    expect(screen.getByTitle(/Results you acknowledged are still given to later runs/)).toBeVisible()
    expect(screen.getByTitle(/turn on “Fresh session each run”/)).toBeVisible()
    await userEvent.click(screen.getByLabelText(FRESH))
    // No tab to file, so the picker is refused.
    expect(screen.getByLabelText('Chat folder')).toBeDisabled()
    await userEvent.click(screen.getByRole('button', { name: 'Create' }))
    await waitFor(() => expect(onSaved).toHaveBeenCalledOnce())
    expect(api.createCron).toHaveBeenCalledWith(expect.objectContaining({ persistent_session: false, new_chat_per_run: false }))
    // The emptied form does not carry the choice into the next job.
    expect(screen.getByLabelText(FRESH)).not.toBeChecked()
  })

  it('turns an existing job stateless, and leaves the setting alone on an unrelated save', async () => {
    const onSaved = vi.fn()
    renderWithProviders(<JobForm layout="vertical" agents={[]} onSaved={onSaved} job={makeJob({ persistent_session: true })} />)
    const fresh = await screen.findByLabelText(FRESH)
    expect(fresh).not.toBeChecked()
    await userEvent.click(screen.getByLabelText('Strict schedule'))
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(onSaved).toHaveBeenCalledOnce())
    expect(vi.mocked(api.updateCron).mock.calls[0][1]).not.toHaveProperty('persistent_session')
    await userEvent.click(fresh)
    // With a fresh session per run, a new chat per run is offered again.
    expect(screen.getByLabelText(SWITCH)).not.toHaveAttribute('aria-disabled')
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(2))
    expect(api.updateCron).toHaveBeenLastCalledWith('nc1', expect.objectContaining({ persistent_session: false }))
  })

  it('does not undo a fresh session saved elsewhere when a refresh swaps the job under an open form', async () => {
    const onSaved = vi.fn()
    const job = makeJob({ persistent_session: true, chat_folder_id: 'work' })
    const { rerender } = renderWithProviders(<JobForm layout="vertical" agents={[]} onSaved={onSaved} job={job} />)
    await screen.findByLabelText(FRESH)
    // The store clears the folder of a job made stateless elsewhere.
    rerender(<JobForm layout="vertical" agents={[]} onSaved={onSaved} job={{ ...job, persistent_session: false, chat_folder_id: '' }} />)
    // The untouched switch follows the stored job, and so does the folder gate.
    expect(screen.getByLabelText(FRESH)).toBeChecked()
    expect(screen.getByLabelText('Chat folder')).toBeDisabled()
    await userEvent.click(screen.getByLabelText('Strict schedule'))
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(onSaved).toHaveBeenCalledOnce())
    expect(vi.mocked(api.updateCron).mock.calls[0][1]).not.toHaveProperty('persistent_session')
    expect(api.updateCron).toHaveBeenLastCalledWith('nc1', expect.objectContaining({ chat_folder_id: '' }))
  })

  it('follows both switches turned off elsewhere, so neither locks the other', async () => {
    const onSaved = vi.fn()
    const job = makeJob({ persistent_session: false, new_chat_per_run: true })
    const { rerender } = renderWithProviders(<JobForm layout="vertical" agents={[]} onSaved={onSaved} job={job} />)
    expect(await screen.findByLabelText(SWITCH)).toBeChecked()
    rerender(<JobForm layout="vertical" agents={[]} onSaved={onSaved} job={{ ...job, persistent_session: true, new_chat_per_run: false }} />)
    expect(screen.getByLabelText(SWITCH)).not.toBeChecked()
    expect(screen.getByLabelText(FRESH)).not.toBeChecked()
    expect(screen.getByLabelText(FRESH)).not.toHaveAttribute('aria-disabled')
    await userEvent.click(screen.getByLabelText('Strict schedule'))
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(onSaved).toHaveBeenCalledOnce())
    expect(vi.mocked(api.updateCron).mock.calls[0][1]).toMatchObject({ new_chat_per_run: false })
    expect(vi.mocked(api.updateCron).mock.calls[0][1]).not.toHaveProperty('persistent_session')
  })

  it('keeps a new chat per run picked here, with its fresh session, when a refresh stores one session', async () => {
    const onSaved = vi.fn()
    const job = makeJob({ persistent_session: false })
    const { rerender } = renderWithProviders(<JobForm layout="vertical" agents={[]} onSaved={onSaved} job={job} />)
    await userEvent.click(await screen.findByLabelText(SWITCH))
    rerender(<JobForm layout="vertical" agents={[]} onSaved={onSaved} job={{ ...job, persistent_session: true }} />)
    expect(screen.getByLabelText(SWITCH)).toBeChecked()
    // Still the reader's to turn off.
    expect(screen.getByLabelText(SWITCH)).not.toHaveAttribute('aria-disabled')
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(onSaved).toHaveBeenCalledOnce())
    expect(api.updateCron).toHaveBeenLastCalledWith('nc1', expect.objectContaining({ new_chat_per_run: true, persistent_session: false }))
  })

  it('leaves one session saved elsewhere alone once a new chat per run picked here is undone', async () => {
    const onSaved = vi.fn()
    const job = makeJob({ persistent_session: false })
    const { rerender } = renderWithProviders(<JobForm layout="vertical" agents={[]} onSaved={onSaved} job={job} />)
    await userEvent.click(await screen.findByLabelText(SWITCH))
    rerender(<JobForm layout="vertical" agents={[]} onSaved={onSaved} job={{ ...job, persistent_session: true }} />)
    await userEvent.click(screen.getByLabelText(SWITCH))
    expect(screen.getByLabelText(FRESH)).not.toBeChecked()
    await userEvent.click(screen.getByLabelText('Strict schedule'))
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(onSaved).toHaveBeenCalledOnce())
    expect(vi.mocked(api.updateCron).mock.calls[0][1]).toMatchObject({ new_chat_per_run: false })
    expect(vi.mocked(api.updateCron).mock.calls[0][1]).not.toHaveProperty('persistent_session')
  })

  it('leaves a new chat per run saved elsewhere alone once one session picked here is undone', async () => {
    const onSaved = vi.fn()
    const job = makeJob({ persistent_session: false })
    const { rerender } = renderWithProviders(<JobForm layout="vertical" agents={[]} onSaved={onSaved} job={job} />)
    await userEvent.click(await screen.findByLabelText(FRESH))
    rerender(<JobForm layout="vertical" agents={[]} onSaved={onSaved} job={{ ...job, new_chat_per_run: true }} />)
    expect(screen.getByLabelText(SWITCH)).not.toBeChecked()
    await userEvent.click(screen.getByLabelText(FRESH))
    expect(screen.getByLabelText(SWITCH)).toBeChecked()
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(onSaved).toHaveBeenCalledOnce())
    expect(vi.mocked(api.updateCron).mock.calls[0][1]).toMatchObject({ new_chat_per_run: true })
    expect(vi.mocked(api.updateCron).mock.calls[0][1]).not.toHaveProperty('persistent_session')
  })

  it('keeps a folder picked elsewhere on an unrelated save, and a folder picked here over it', async () => {
    const onSaved = vi.fn()
    const job = makeJob({ persistent_session: false })
    const perRun = { ...job, new_chat_per_run: true, chat_folder_id: 'work' }
    const { rerender } = renderWithProviders(<JobForm layout="vertical" agents={[]} onSaved={onSaved} job={job} />)
    await screen.findByLabelText(SWITCH)
    rerender(<JobForm layout="vertical" agents={[]} onSaved={onSaved} job={perRun} />)
    await waitFor(() => expect(screen.getByLabelText('Chat folder')).toHaveTextContent('Work'))
    await userEvent.click(screen.getByLabelText('Strict schedule'))
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(onSaved).toHaveBeenCalledOnce())
    expect(api.updateCron).toHaveBeenLastCalledWith('nc1', expect.objectContaining({ new_chat_per_run: true, chat_folder_id: 'work' }))
    await userEvent.click(screen.getByLabelText('Chat folder'))
    await userEvent.click(await screen.findByText('Home'))
    rerender(<JobForm layout="vertical" agents={[]} onSaved={onSaved} job={{ ...perRun, chat_folder_id: '' }} />)
    expect(screen.getByLabelText('Chat folder')).toHaveTextContent('Home')
  })

  it('keeps one session picked here when a refresh stores a new chat per run', async () => {
    const onSaved = vi.fn()
    const job = makeJob({ persistent_session: false })
    const { rerender } = renderWithProviders(<JobForm layout="vertical" agents={[]} onSaved={onSaved} job={job} />)
    await userEvent.click(await screen.findByLabelText(FRESH))
    rerender(<JobForm layout="vertical" agents={[]} onSaved={onSaved} job={{ ...job, new_chat_per_run: true }} />)
    expect(screen.getByLabelText(FRESH)).not.toBeChecked()
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(onSaved).toHaveBeenCalledOnce())
    expect(api.updateCron).toHaveBeenLastCalledWith('nc1', expect.objectContaining({ new_chat_per_run: false, persistent_session: true }))
  })

  it.each(['vertical', 'horizontal'] as const)('offers only a fresh session on a job that runs a sequence of agents (%s)', async (layout) => {
    renderWithProviders(<JobForm layout={layout} agents={[]} onSaved={() => {}} job={makeJob({ agent_sequence: ['a', 'b'] })} />)
    await userEvent.click(await screen.findByLabelText(FRESH))
    expect(screen.getByLabelText(FRESH)).toBeChecked()
    expect(screen.queryByLabelText(SWITCH)).not.toBeInTheDocument()
  })

  it("keeps an existing per-run job's folder on save, and drops it with the switch", async () => {
    const onSaved = vi.fn()
    renderWithProviders(<JobForm
      layout="vertical" agents={[]} onSaved={onSaved}
      job={makeJob({ persistent_session: false, new_chat_per_run: true, chat_folder_id: 'work' })}
    />)
    const picker = await screen.findByLabelText('Chat folder')
    expect(picker).toBeEnabled()
    await waitFor(() => expect(picker).toHaveTextContent('Work'))
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(onSaved).toHaveBeenCalledOnce())
    expect(api.updateCron).toHaveBeenLastCalledWith('nc1', expect.objectContaining({ new_chat_per_run: true, chat_folder_id: 'work' }))
    // Off, the job opens no tab: the picker is refused and the save sends the clear.
    await userEvent.click(screen.getByLabelText(SWITCH))
    expect(screen.getByLabelText('Chat folder')).toBeDisabled()
    expect(screen.getByText(/opens no chat tab, so there is nothing to file/)).toBeVisible()
    // Hide in chat keeps a folder only for a job with a tab; this save still drops it.
    await userEvent.click(screen.getByLabelText('Hide in chat'))
    expect(screen.getByText(/opens no chat tab, so there is nothing to file/)).toBeVisible()
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(onSaved).toHaveBeenCalledTimes(2))
    expect(api.updateCron).toHaveBeenLastCalledWith('nc1', expect.objectContaining({ new_chat_per_run: false, chat_folder_id: '' }))
  })

  it('loads the saved switch on a fresh-session job and saves turning it off', async () => {
    const onSaved = vi.fn()
    renderWithProviders(<JobForm
      layout="vertical" agents={[]} onSaved={onSaved}
      job={makeJob({ persistent_session: false, new_chat_per_run: true })}
    />)
    const toggle = await screen.findByLabelText(SWITCH)
    expect(toggle).toBeChecked()
    // The switch is a `role="switch"` div, so its disabled state is aria-disabled.
    expect(toggle).not.toHaveAttribute('aria-disabled')
    await userEvent.click(toggle)
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(onSaved).toHaveBeenCalledOnce())
    expect(api.updateCron).toHaveBeenCalledWith('nc1', expect.objectContaining({ new_chat_per_run: false }))
  })

  it('refuses the switch on a job that keeps one session, and says why', async () => {
    renderWithProviders(<JobForm layout="vertical" agents={[]} onSaved={() => {}} job={makeJob({ persistent_session: true })} />)
    const toggle = await screen.findByLabelText(SWITCH)
    expect(toggle).toHaveAttribute('aria-disabled', 'true')
    expect(screen.getByText(/keeps one conversation across all its runs/)).toBeVisible()
    await userEvent.click(toggle)
    expect(toggle).not.toBeChecked()
  })

  it.each(['vertical', 'horizontal'] as const)('offers a reminder no session switch, and its save leaves the session alone (%s layout)', async (layout) => {
    renderWithProviders(<JobForm layout={layout} agents={[]} onSaved={() => {}} job={makeJob({ notify_only: true, persistent_session: true })} />)
    expect(await screen.findByLabelText('Hide in chat')).toBeInTheDocument()
    expect(screen.queryByLabelText(FRESH)).toBeNull()
    expect(screen.queryByLabelText(SWITCH)).toBeNull()
    // No tip sends the reader to the switch that is not there.
    expect(screen.queryByTitle(/turn on “Fresh session each run”/)).toBeNull()
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(api.updateCron).toHaveBeenCalledOnce())
    expect(vi.mocked(api.updateCron).mock.calls[0][1]).not.toHaveProperty('persistent_session')
  })

  it('lets a reminder that has a new chat per run stored turn it off', async () => {
    renderWithProviders(<JobForm layout="vertical" agents={[]} onSaved={() => {}} job={makeJob({ notify_only: true, persistent_session: false, new_chat_per_run: true })} />)
    await userEvent.click(await screen.findByLabelText(SWITCH))
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    await waitFor(() => expect(api.updateCron).toHaveBeenCalledWith('nc1', expect.objectContaining({ new_chat_per_run: false })))
  })

  it('leaves the switch off a script job, which never opens a chat', () => {
    const f = { ...parseJobDefaults(makeJob({ script: '~/.kiro/crew/crons/f.py:run', message: '' })), newChatPerRun: true }
    expect(buildBody(f, 'UTC', () => {})!.new_chat_per_run).toBeUndefined()
  })
})
