/**
 * Settings > Evermind: the switch calls the backend, the memory browser zooms
 * line by line down to a message's text, and the two destructive actions go
 * through the confirm dialog to the right endpoints.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, fireEvent, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { createTestStore } from '../../test/helpers'

const api = vi.hoisted(() => ({
  evermind: vi.fn(),
  evermindView: vi.fn(),
  evermindBrowse: vi.fn(),
  setEvermindEnabled: vi.fn(),
  clearEvermind: vi.fn(),
  removeEvermind: vi.fn(),
  evermindExport: vi.fn(),
  importToEvermind: vi.fn(),
  chatSlots: vi.fn(),
  kirocrewConfig: vi.fn(),
  patchConfig: vi.fn(),
  models: vi.fn(),
}))
vi.mock('../../api/client', () => ({ api }))
const picked = vi.hoisted(() => ({ file: null as File | null }))
vi.mock('../../components/ImportSessionItem', () => ({
  pickSessionFile: (onFile: (file: File) => void) => { if (picked.file) onFile(picked.file) },
}))
vi.mock('@radix-ui/react-select', async () => await import('../../test/__mocks__/@radix-ui/react-select'))

import { EvermindPanel } from './EvermindPanel'

const INFO = { enabled: false, slot_exists: false, messages: 1234, pending_summaries: 2, view_bytes: 2500, view_lines: 3 }
const VIEW = {
  count: 3,
  lines: [
    { id: 1, n: 4, ref: '1+4', text: 'Planning the launch', built: true },
    { id: 5, n: 1, ref: '5+1', text: 'Ship it on Friday', built: true },
    { id: 6, n: 2, ref: '6+2', text: '', built: false },
  ],
}

function renderPanel() {
  const store = createTestStore({})
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <Provider store={store}>
        <EvermindPanel />
      </Provider>
    </QueryClientProvider>,
  )
}

/** Both reads land before a test asserts on either. */
async function ready() {
  await screen.findByTestId('evermind-stats')
  await screen.findByTestId('evermind-browser')
}

beforeEach(() => {
  api.evermind.mockResolvedValue(INFO)
  api.evermindView.mockResolvedValue(VIEW)
  api.setEvermindEnabled.mockResolvedValue({ enabled: true })
  api.clearEvermind.mockResolvedValue({ ok: true })
  api.removeEvermind.mockResolvedValue({ ok: true })
  api.chatSlots.mockResolvedValue([])
  api.kirocrewConfig.mockResolvedValue({ agent: { role_models: { background: 'model-large' } } })
  api.patchConfig.mockResolvedValue({})
  api.models.mockResolvedValue([{ model_name: 'auto' }, { model_name: 'model-small' }, { model_name: 'model-large' }])
  api.evermindBrowse.mockImplementation((id: number, n: number, at?: number) => {
    if (id === 1 && n === 4) return Promise.resolve({ text: '1+2|First half\n3+2|Second half' })
    if (id === 1 && n === 2) return Promise.resolve({ text: '1+1|Hello there\n2+1|General Kenobi' })
    if (id === 1 && n === 1 && !at) return Promise.resolve({ text: 'Hello there, the opening line', next_at: 200 })
    if (id === 1 && n === 1 && at === 200) return Promise.resolve({ text: 'and the rest of it', next_at: null })
    // A message that only quotes a pager line has no next page.
    if (id === 5 && n === 1) return Promise.resolve({ text: 'it said [9 more characters: zoom with at=999]', next_at: null })
    return Promise.resolve({ text: '' })
  })
})
afterEach(() => vi.clearAllMocks())

describe('Settings > Evermind', () => {
  it('shows the stats and the view, with unbuilt lines muted', async () => {
    renderPanel()
    await ready()
    const stats = screen.getByTestId('evermind-stats')
    expect(stats).toHaveTextContent('1,234')
    expect(stats).toHaveTextContent('2.5')
    const unbuilt = screen.getByTestId('evermind-line-6+2')
    expect(unbuilt).toHaveAttribute('data-built', 'false')
    expect(unbuilt).toHaveTextContent('not summarized yet')
  })

  it('the Enabled switch posts the new state', async () => {
    renderPanel()
    await ready()
    const toggle = screen.getByRole('switch', { name: 'Enabled' })
    expect(toggle).toHaveAttribute('aria-checked', 'false')
    fireEvent.click(toggle)
    await waitFor(() => expect(api.setEvermindEnabled).toHaveBeenCalledWith(true))
    // The status is re-read so the sidebar and this page see the new state.
    await waitFor(() => expect(api.evermind).toHaveBeenCalledTimes(2))
  })

  it('zooms recursively down to a message, and pages its text', async () => {
    renderPanel()
    await ready()
    fireEvent.click(within(screen.getByTestId('evermind-line-1+4')).getByRole('button', { name: 'Zoom into 1+4' }))
    expect(await screen.findByTestId('evermind-line-1+2')).toHaveTextContent('First half')
    expect(screen.getByTestId('evermind-line-3+2')).toHaveTextContent('Second half')
    expect(api.evermindBrowse).toHaveBeenCalledWith(1, 4)

    fireEvent.click(within(screen.getByTestId('evermind-line-1+2')).getByRole('button', { name: 'Zoom into 1+2' }))
    expect(await screen.findByTestId('evermind-line-1+1')).toHaveTextContent('Hello there')

    fireEvent.click(within(screen.getByTestId('evermind-line-1+1')).getByRole('button', { name: 'Zoom into 1+1' }))
    const message = await screen.findByTestId('evermind-message-1')
    expect(await within(message).findByText(/the opening line/)).toBeTruthy()
    fireEvent.click(within(message).getByRole('button', { name: 'Load more' }))
    expect(await within(message).findByText('and the rest of it')).toBeTruthy()
    expect(api.evermindBrowse).toHaveBeenCalledWith(1, 1, 200)

    // A message that quotes "zoom with at=N" gets no Load more: the offset is a field.
    fireEvent.click(within(screen.getByTestId('evermind-line-5+1')).getByRole('button', { name: 'Zoom into 5+1' }))
    const quoted = await screen.findByTestId('evermind-message-5')
    expect(await within(quoted).findByText(/zoom with at=999/)).toBeTruthy()
    expect(within(quoted).queryByRole('button', { name: 'Load more' })).toBeNull()

    // Closing a line hides its children again.
    const top = within(screen.getByTestId('evermind-line-1+4')).getByRole('button', { name: 'Close 1+4' })
    expect(top).toHaveAttribute('aria-expanded', 'true')
    fireEvent.click(top)
    expect(top).toHaveAttribute('aria-expanded', 'false')
  })

  it('Clear memory asks first, then posts clear; Cancel posts nothing', async () => {
    renderPanel()
    await ready()
    fireEvent.click(screen.getByTestId('evermind-clear'))
    const dialog = await screen.findByRole('dialog')
    expect(dialog).toHaveTextContent('The chat transcript stays visible')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(api.clearEvermind).not.toHaveBeenCalled()

    fireEvent.click(screen.getByTestId('evermind-clear'))
    const again = await screen.findByRole('dialog')
    fireEvent.click(within(again).getByRole('button', { name: 'Clear memory' }))
    await waitFor(() => expect(api.clearEvermind).toHaveBeenCalledTimes(1))
  })

  it('Remove Evermind posts forget=false by default and forget=true with the box ticked', async () => {
    api.evermind.mockResolvedValue({ ...INFO, enabled: true, slot_exists: true })
    renderPanel()
    await ready()
    fireEvent.click(screen.getByTestId('evermind-remove'))
    let dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Remove Evermind' }))
    await waitFor(() => expect(api.removeEvermind).toHaveBeenCalledWith(false))
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())

    fireEvent.click(screen.getByTestId('evermind-remove'))
    dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByTestId('evermind-remove-forget'))
    fireEvent.click(within(dialog).getByRole('button', { name: 'Remove Evermind' }))
    await waitFor(() => expect(api.removeEvermind).toHaveBeenLastCalledWith(true))
  })

  it('Import a chat says how many lines it adds before it writes, then posts the same file', async () => {
    api.evermind.mockResolvedValue({ ...INFO, enabled: true })
    const plan = { title: 'Old chat', messages: 21, adds: 22, skipped_empty: 0, summary_calls: 17, first: '2026-12-09T02:38:44+00:00', last: '2026-12-09T04:20:55+00:00' }
    api.importToEvermind.mockImplementation((_f: File, dry: boolean) => Promise.resolve(dry ? { ...plan, duplicate: false } : plan))
    picked.file = new File([new Uint8Array([0x1f, 0x8b])], 'chat.kcsession.json.gz')
    renderPanel()
    await ready()
    await waitFor(() => expect(screen.getByTestId('evermind-import')).not.toBeDisabled())
    fireEvent.click(screen.getByTestId('evermind-import'))
    const dialog = await screen.findByRole('dialog')
    expect(dialog).toHaveTextContent('Old chat')
    expect(dialog).toHaveTextContent('goes up to 1,256')
    expect(within(dialog).getByTestId('evermind-import-cost')).toHaveTextContent('about 17 model calls')
    expect(api.importToEvermind).toHaveBeenCalledTimes(1)
    expect(api.importToEvermind).toHaveBeenLastCalledWith(picked.file, true)
    fireEvent.click(within(dialog).getByRole('button', { name: 'Import' }))
    await waitFor(() => expect(api.importToEvermind).toHaveBeenLastCalledWith(picked.file, false))
  })

  it('Import a chat is off while Evermind is off', async () => {
    renderPanel()
    await ready()
    expect(screen.getByTestId('evermind-import')).toBeDisabled()
  })

  it('a chat already imported is reported and nothing is written', async () => {
    api.evermind.mockResolvedValue({ ...INFO, enabled: true })
    api.importToEvermind.mockResolvedValue({ title: 'Old chat', messages: 2, adds: 3, skipped_empty: 0, first: '', last: '', duplicate: true })
    picked.file = new File(['{}'], 'chat.json')
    renderPanel()
    await ready()
    await waitFor(() => expect(screen.getByTestId('evermind-import')).not.toBeDisabled())
    fireEvent.click(screen.getByTestId('evermind-import'))
    expect(await screen.findByText("This chat is already in Evermind's memory.")).toBeInTheDocument()
    expect(screen.queryByRole('dialog')).toBeNull()
    expect(api.importToEvermind).toHaveBeenCalledTimes(1)
  })

  it('a failed action is reported, not swallowed', async () => {
    api.setEvermindEnabled.mockRejectedValue(new Error('gateway said no'))
    renderPanel()
    await ready()
    fireEvent.click(screen.getByRole('switch', { name: 'Enabled' }))
    expect(await screen.findByTestId('evermind-action-error')).toHaveTextContent('gateway said no')
  })

  it('the Summary model select writes agent.role_models.evermind, apart from the other roles', async () => {
    renderPanel()
    await ready()
    const select = await screen.findByRole('combobox', { name: 'Summary model' })
    await waitFor(() => expect(select).not.toHaveAttribute('data-disabled'))
    // Unpinned reads as Auto -- not the background role's pin, not the chat model.
    expect(select).toHaveTextContent('Auto (provider picks)')
    fireEvent.click(select)
    const list = screen.getAllByRole('listbox').find(l => !l.closest('nav'))!
    await waitFor(() => expect(within(list).getAllByRole('option').map(o => o.textContent))
      .toEqual(['Auto (provider picks)', 'model-small', 'model-large']))
    fireEvent.click(within(list).getByRole('option', { name: 'model-small' }))
    await waitFor(() => expect(api.patchConfig).toHaveBeenCalledWith('agent.role_models.evermind', 'model-small'))
    expect(api.patchConfig).toHaveBeenCalledTimes(1)
  })

  it('a failed summary-model save is reported', async () => {
    api.patchConfig.mockRejectedValue(new Error('nope'))
    renderPanel()
    await ready()
    const select = await screen.findByRole('combobox', { name: 'Summary model' })
    await waitFor(() => expect(select).not.toHaveAttribute('data-disabled'))
    fireEvent.click(select)
    const list = screen.getAllByRole('listbox').find(l => !l.closest('nav'))!
    fireEvent.click(await within(list).findByRole('option', { name: 'model-large' }))
    expect(await screen.findByTestId('evermind-summary-model-error')).toHaveTextContent('Could not save the summary model')
  })
})
