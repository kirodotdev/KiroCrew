import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

// Defaults live on the mocks, so vi.resetAllMocks() in beforeEach restores them
// and no test's answer outlives it.
const workerGuidance = vi.fn(() => Promise.resolve(STATE))
const setWorkerGuidance = vi.fn((_c: string, allowed: string[], fallback: string) => Promise.resolve({ ...STATE, allowed, default: fallback }))
vi.mock('../../api/client', () => ({
  api: {
    workerGuidance: (...a: unknown[]) => workerGuidance(...a),
    setWorkerGuidance: (...a: unknown[]) => setWorkerGuidance(...a),
  },
}))

const flags = new Set<string>()
vi.mock('../../hooks/usePreviewFlag', () => ({ usePreviewFlag: (flag: string) => flags.has(flag) }))

import { ItemGuidanceChip, WorkerGuidanceChip, workerGuidanceQueryKey } from './WorkerGuidanceChip'
import { PREVIEW_CONDUCTOR_WORKER_GUIDANCE } from '../../utils/previewFlags'

const STATE = {
  files: [
    { name: 'test-writer', description: 'Writes tests.', path: '/r/.kiro/crew/workers/test-writer.md', layer: 'project', ignored_keys: ['model'], error: '' },
    { name: 'broken', description: '', path: '/h/workers/broken.md', layer: 'global', ignored_keys: [], error: 'no_description' },
  ],
  omitted: 0,
  rules: ['/h/conductor.md'],
  rule_layers: [
    { layer: 'global', path: '/h/conductor.md', state: 'found' },
    { layer: 'project', path: '/r/.kiro/crew/conductor.md', state: 'missing' },
  ],
  allowed: [],
  default: '',
  workspace: '/r',
}

function mount(node: React.ReactNode) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return { ...render(<QueryClientProvider client={qc}>{node}</QueryClientProvider>), qc }
}

describe('WorkerGuidanceChip', () => {
  beforeEach(() => {
    flags.clear()
    vi.resetAllMocks()
  })

  it('draws nothing and reads nothing while the preview is off', () => {
    const { container } = mount(<WorkerGuidanceChip conductor="chat-1" />)
    expect(container).toBeEmptyDOMElement()
    expect(workerGuidance).not.toHaveBeenCalled()
  })

  it('shows unreadable files through ErrorNotice but metadata problems as hints', async () => {
    flags.add(PREVIEW_CONDUCTOR_WORKER_GUIDANCE)
    workerGuidance.mockResolvedValue({ ...STATE, files: [
      ...STATE.files,
      { name: 'unreadable', description: '', path: '/h/workers/unreadable.md', layer: 'global', ignored_keys: [], error: 'unreadable' },
    ] })
    mount(<WorkerGuidanceChip conductor="chat-1" />)
    fireEvent.click(await screen.findByTestId('worker-guidance-chip'))
    expect(await screen.findByTestId('worker-guidance-file-error-unreadable')).toBeInTheDocument()
    expect(screen.getByRole('checkbox', { name: 'unreadable' })).toBeDisabled()
    expect(screen.queryByTestId('worker-guidance-file-error-broken')).toBeNull()
    expect(screen.getByRole('checkbox', { name: 'broken' })).toBeDisabled()
  })

  it('tells how to fix a name problem, naming the file stem', async () => {
    flags.add(PREVIEW_CONDUCTOR_WORKER_GUIDANCE)
    workerGuidance.mockResolvedValue({ ...STATE, files: [{ ...STATE.files[1], error: 'name_mismatch' }] })
    mount(<WorkerGuidanceChip conductor="chat-1" />)
    fireEvent.click(await screen.findByTestId('worker-guidance-chip'))
    expect(await screen.findByText('Set `name:` to the file name (broken).')).toBeInTheDocument()
  })

  it.each(['no_description', 'unreadable'])('lets an allowed unusable file be unticked (%s)', async error => {
    flags.add(PREVIEW_CONDUCTOR_WORKER_GUIDANCE)
    const state = { ...STATE, files: [{ ...STATE.files[1], error }], allowed: ['broken'], default: 'broken' }
    workerGuidance.mockResolvedValue(state)
    setWorkerGuidance.mockImplementation((_c: string, allowed: string[], fallback: string) => Promise.resolve({ ...state, allowed, default: fallback }))
    mount(<WorkerGuidanceChip conductor="chat-1" />)
    fireEvent.click(await screen.findByTestId('worker-guidance-chip'))
    const box = await screen.findByRole('checkbox', { name: 'broken' })
    expect(box).toBeChecked()
    await waitFor(() => expect(box).toBeEnabled())
    fireEvent.click(box)
    await waitFor(() => expect(setWorkerGuidance).toHaveBeenCalledWith('chat-1', [], ''))
    await waitFor(() => expect(box).not.toBeChecked())
    expect(box).toBeDisabled()
  })

  it.each([true, false])('lets a missing allowed file be removed (empty listing: %s)', async empty => {
    flags.add(PREVIEW_CONDUCTOR_WORKER_GUIDANCE)
    const state = { ...STATE, files: empty ? [] : STATE.files, allowed: ['gone'], default: 'gone' }
    workerGuidance.mockResolvedValue(state)
    setWorkerGuidance.mockImplementation((_c: string, allowed: string[], fallback: string) => Promise.resolve({ ...state, allowed, default: fallback }))
    mount(<WorkerGuidanceChip conductor="chat-1" />)
    fireEvent.click(await screen.findByTestId('worker-guidance-chip'))
    const box = await screen.findByRole('checkbox', { name: 'gone' })
    expect(box).toBeChecked()
    await waitFor(() => expect(box).toBeEnabled())
    expect(screen.getByText('No file with this name now.')).toHaveClass('text-muted')
    fireEvent.click(box)
    await waitFor(() => expect(setWorkerGuidance).toHaveBeenCalledWith('chat-1', [], ''))
    await waitFor(() => expect(screen.queryByRole('checkbox', { name: 'gone' })).not.toBeInTheDocument())
  })

  it('disables every editable control while the opening read is fetching', async () => {
    flags.add(PREVIEW_CONDUCTOR_WORKER_GUIDANCE)
    const state = { ...STATE, allowed: ['test-writer', 'gone'], default: 'test-writer' }
    workerGuidance.mockResolvedValue(state)
    const { qc } = mount(<WorkerGuidanceChip conductor="chat-1" />)
    await waitFor(() => expect(qc.isFetching()).toBe(0))
    let resolveRead!: (value: typeof state) => void
    const staleRead = new Promise<typeof state>(resolve => { resolveRead = resolve })
    workerGuidance.mockReturnValueOnce(staleRead)
    fireEvent.click(screen.getByTestId('worker-guidance-chip'))
    const box = await screen.findByRole('checkbox', { name: 'test-writer' })
    expect(box).toBeDisabled()
    expect(screen.getByRole('checkbox', { name: 'gone' })).toBeDisabled()
    expect(screen.getByRole('combobox')).toBeDisabled()
    fireEvent.click(box)
    expect(setWorkerGuidance).not.toHaveBeenCalled()
    await act(async () => { resolveRead(state); await staleRead })
    await waitFor(() => expect(box).toBeEnabled())
    expect(screen.getByRole('checkbox', { name: 'gone' })).toBeEnabled()
    expect(screen.getByRole('combobox')).toBeEnabled()
  })

  it('keeps the saved answer when an older read resolves after the PUT', async () => {
    flags.add(PREVIEW_CONDUCTOR_WORKER_GUIDANCE)
    const state = { ...STATE, files: STATE.files.map(file => ({ ...file, error: '' })) }
    workerGuidance.mockResolvedValue(state)
    setWorkerGuidance.mockImplementation((_c: string, allowed: string[], fallback: string) => Promise.resolve({ ...state, allowed, default: fallback }))
    const { qc } = mount(<WorkerGuidanceChip conductor="chat-1" />)
    fireEvent.click(screen.getByTestId('worker-guidance-chip'))
    const box = await screen.findByRole('checkbox', { name: 'test-writer' })
    await waitFor(() => expect(box).toBeEnabled())
    let resolveRead!: (value: typeof state) => void
    const staleRead = new Promise<typeof state>(resolve => { resolveRead = resolve })
    workerGuidance.mockReturnValueOnce(staleRead)
    // Start the read and click in one render batch to cover the gap before
    // isFetching disables the controls. The mutation must cancel that read.
    act(() => {
      void qc.refetchQueries({ queryKey: workerGuidanceQueryKey('chat-1') })
      fireEvent.click(box)
    })
    await waitFor(() => expect(setWorkerGuidance).toHaveBeenCalledWith('chat-1', ['test-writer'], ''))
    await waitFor(() => expect(box).toBeChecked())
    await act(async () => { resolveRead(state); await staleRead })
    expect(qc.getQueryData(workerGuidanceQueryKey('chat-1'))).toEqual({ ...state, allowed: ['test-writer'] })
    expect(box).toBeChecked()
    await waitFor(() => expect(box).toBeEnabled())
    fireEvent.click(screen.getByRole('checkbox', { name: 'broken' }))
    await waitFor(() => expect(setWorkerGuidance).toHaveBeenLastCalledWith('chat-1', ['test-writer', 'broken'], ''))
  })

  it('lists the files and saves a ticked one to the chat', async () => {
    flags.add(PREVIEW_CONDUCTOR_WORKER_GUIDANCE)
    mount(<WorkerGuidanceChip conductor="chat-1" />)
    fireEvent.click(await screen.findByTestId('worker-guidance-chip'))
    const box = await screen.findByRole('checkbox', { name: /test-writer/ })
    expect(screen.getByRole('checkbox', { name: /broken/ })).toBeDisabled()
    await waitFor(() => expect(box).toBeEnabled())
    fireEvent.click(box)
    await waitFor(() => expect(setWorkerGuidance).toHaveBeenCalledWith('chat-1', ['test-writer'], ''))
    expect(screen.getByText('/h/conductor.md')).toBeInTheDocument()
  })

  it('names what the chip controls and keeps the fallback row in place, off while nothing is allowed', async () => {
    flags.add(PREVIEW_CONDUCTOR_WORKER_GUIDANCE)
    workerGuidance.mockResolvedValue({ ...STATE, rules: [], rule_layers: [
      { layer: 'global', path: '/h/conductor.md', state: 'missing' },
      { layer: 'project', path: '', state: 'no_workspace' },
    ] })
    mount(<WorkerGuidanceChip conductor="chat-1" />)
    const chip = await screen.findByTestId('worker-guidance-chip')
    expect(chip).toHaveAccessibleName('Worker guidance · 0')
    expect(chip).toHaveTextContent('Worker guidance · 0')
    fireEvent.click(chip)
    await screen.findByRole('checkbox', { name: 'test-writer' })
    const fallback = screen.getByRole('combobox', { name: 'Default for tasks with none picked' })
    expect(fallback).toBeDisabled()
    expect(screen.getByRole('dialog')).toHaveAccessibleName('Worker guidance for this chat only')
    // No file anywhere still names both places.
    expect(screen.getByTestId('worker-guidance-rules-global')).toHaveTextContent('GlobalNo file yetReaches every chat on a built-in conductor./h/conductor.md')
    expect(screen.getByTestId('worker-guidance-rules-project')).toHaveTextContent('This workspaceThis chat has no workspace')
  })

  it('lists both conductor.md places with who each reaches and whether it is found', async () => {
    flags.add(PREVIEW_CONDUCTOR_WORKER_GUIDANCE)
    workerGuidance.mockResolvedValue({ ...STATE, rule_layers: [
      { layer: 'global', path: '/h/conductor.md', state: 'found' },
      { layer: 'project', path: '/r/.kiro/crew/conductor.md', state: 'unusable' },
    ] })
    mount(<WorkerGuidanceChip conductor="chat-1" />)
    fireEvent.click(await screen.findByTestId('worker-guidance-chip'))
    const global = await screen.findByTestId('worker-guidance-rules-global')
    const project = screen.getByTestId('worker-guidance-rules-project')
    expect(global).toHaveTextContent('Found')
    expect(global).toHaveTextContent('Reaches every chat on a built-in conductor.')
    // There but not read: an error to fix, through ErrorNotice.
    expect(within(project).getByTestId('worker-guidance-rules-error-project')).toHaveTextContent('Not read. Check that the file is not empty')
    expect(project).toHaveTextContent('Reaches chats on a built-in conductor in this workspace.')
    expect(project).toHaveTextContent('/r/.kiro/crew/conductor.md')
    expect(global.compareDocumentPosition(project) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('opens with no tooltip over the options, so one click on the chip and one on a file ticks it', async () => {
    flags.add(PREVIEW_CONDUCTOR_WORKER_GUIDANCE)
    mount(<WorkerGuidanceChip conductor="chat-1" />)
    const chip = await screen.findByTestId('worker-guidance-chip')
    // A native title on the trigger (or inside it) opens under the pointer that just clicked.
    expect(chip).not.toHaveAttribute('title')
    expect(chip.querySelector('[title]')).toBeNull()
    fireEvent.click(chip)
    const box = await screen.findByRole('checkbox', { name: 'test-writer' })
    await waitFor(() => expect(box).toBeEnabled())
    // Opening focuses the panel; no tip may be open over the options.
    expect(screen.queryByRole('tooltip')).toBeNull()
    expect(screen.getByTestId('worker-guidance-popover').querySelector('[title]')).toBeNull()
    expect(screen.getByText('Files only add notes; they cannot give a worker new tools or access.')).toBeVisible()
    fireEvent.click(box)
    await waitFor(() => expect(setWorkerGuidance).toHaveBeenCalledWith('chat-1', ['test-writer'], ''))
  })

  it('gives workspace steering its own section and opens this chat\'s steering list', async () => {
    flags.add(PREVIEW_CONDUCTOR_WORKER_GUIDANCE)
    const onOpenSteering = vi.fn()
    mount(<WorkerGuidanceChip conductor="chat-1" onOpenSteering={onOpenSteering} />)
    fireEvent.click(await screen.findByTestId('worker-guidance-chip'))
    const section = await screen.findByTestId('worker-guidance-steering')
    expect(within(section).getByText('Workspace steering')).toBeInTheDocument()
    expect(section).toHaveTextContent('Steering files also apply to this chat.')
    // Its own block, not a line under Conductor rules.
    expect(screen.getByText('Conductor rules').parentElement).not.toContainElement(section)
    // The closing note sits apart, after every section.
    const note = screen.getByTestId('worker-guidance-edit-note')
    expect(note).toHaveTextContent('A conductor.md change reaches conductor chats started after it.')
    expect(section.compareDocumentPosition(note) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: 'See steering in this chat' }))
    expect(onOpenSteering).toHaveBeenCalledTimes(1)
    await waitFor(() => expect(screen.queryByTestId('worker-guidance-popover')).toBeNull())
  })

  it('keeps the steering line without a link when nothing can open the list', async () => {
    flags.add(PREVIEW_CONDUCTOR_WORKER_GUIDANCE)
    mount(<WorkerGuidanceChip conductor="chat-1" />)
    fireEvent.click(await screen.findByTestId('worker-guidance-chip'))
    expect(await screen.findByTestId('worker-guidance-steering')).toHaveTextContent('Steering files also apply to this chat.')
    expect(screen.queryByTestId('worker-guidance-open-steering')).toBeNull()
  })
})

describe('ItemGuidanceChip', () => {
  beforeEach(() => { flags.clear(); vi.resetAllMocks() })

  it('shows the name with the path on hover, only while the preview is on', () => {
    const guidance = { name: 'test-writer', path: '/r/x.md', hash: 'h' }
    const { rerender, container } = mount(<ItemGuidanceChip guidance={guidance} />)
    expect(container).toBeEmptyDOMElement()
    flags.add(PREVIEW_CONDUCTOR_WORKER_GUIDANCE)
    rerender(<QueryClientProvider client={new QueryClient()}><ItemGuidanceChip guidance={guidance} /></QueryClientProvider>)
    const chip = screen.getByTestId('item-guidance-chip')
    expect(chip).toHaveTextContent('test-writer')
    expect(chip.getAttribute('title')).toContain('/r/x.md')
  })

  it('shows nothing for an item that ran with none', () => {
    flags.add(PREVIEW_CONDUCTOR_WORKER_GUIDANCE)
    const { container } = mount(<ItemGuidanceChip guidance={null} />)
    expect(container).toBeEmptyDOMElement()
  })
})
