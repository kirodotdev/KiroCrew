import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

// Defaults live on the mocks, so vi.resetAllMocks() in beforeEach restores them
// and no test's answer outlives it.
const workerGuidance = vi.fn(() => Promise.resolve(STATE))
vi.mock('../../api/client', () => ({
  api: {
    workerGuidance: (...a: unknown[]) => workerGuidance(...a),
  },
}))

const flags = new Set<string>()
vi.mock('../../hooks/usePreviewFlag', () => ({ usePreviewFlag: (flag: string) => flags.has(flag) }))

import { ItemGuidanceChip, WorkerGuidanceChip } from './WorkerGuidanceChip'
import { PREVIEW_CONDUCTOR_WORKER_GUIDANCE } from '../../utils/previewFlags'

const STATE = {
  files: [
    { name: 'docs', description: 'Updates the docs.', path: '/h/workers/docs.md', layer: 'global', ignored_keys: [], error: '', hides: '' },
    { name: 'test-writer', description: 'Writes tests.', path: '/r/.kiro/crew/workers/test-writer.md', layer: 'project', ignored_keys: ['model'], error: '', hides: '/h/workers/test-writer.md' },
    { name: 'broken', description: '', path: '/h/workers/broken.md', layer: 'global', ignored_keys: [], error: 'no_description', hides: '' },
  ],
  omitted: 0,
  rules: ['/h/conductor.md'],
  rule_layers: [
    { layer: 'global', path: '/h/conductor.md', state: 'found' },
    { layer: 'project', path: '/r/.kiro/crew/conductor.md', state: 'missing' },
  ],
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
      { name: 'unreadable', description: '', path: '/h/workers/unreadable.md', layer: 'global', ignored_keys: [], error: 'unreadable', hides: '' },
    ] })
    mount(<WorkerGuidanceChip conductor="chat-1" />)
    fireEvent.click(await screen.findByTestId('worker-guidance-chip'))
    expect(await screen.findByTestId('worker-guidance-file-error-unreadable')).toBeInTheDocument()
    expect(screen.queryByTestId('worker-guidance-file-error-broken')).toBeNull()
    expect(screen.getByTestId('worker-guidance-file-broken')).toHaveTextContent("Add a `description:` line to the file's front matter.")
  })

  it('tells how to fix a name problem, naming the file stem', async () => {
    flags.add(PREVIEW_CONDUCTOR_WORKER_GUIDANCE)
    workerGuidance.mockResolvedValue({ ...STATE, files: [{ ...STATE.files[2], error: 'name_mismatch' }] })
    mount(<WorkerGuidanceChip conductor="chat-1" />)
    fireEvent.click(await screen.findByTestId('worker-guidance-chip'))
    expect(await screen.findByText('Set `name:` to the file name (broken).')).toBeInTheDocument()
  })

  it('counts the usable files and lists every file with its layer, name and description, nothing to tick', async () => {
    flags.add(PREVIEW_CONDUCTOR_WORKER_GUIDANCE)
    mount(<WorkerGuidanceChip conductor="chat-1" />)
    const chip = await screen.findByTestId('worker-guidance-chip')
    await waitFor(() => expect(chip).toHaveAccessibleName('Worker guidance · 2'))
    expect(chip).toHaveTextContent('Worker guidance · 2')
    fireEvent.click(chip)
    const docs = await screen.findByTestId('worker-guidance-file-docs')
    expect(docs).toHaveTextContent('docsglobalUpdates the docs./h/workers/docs.md')
    const tests = screen.getByTestId('worker-guidance-file-test-writer')
    expect(tests).toHaveTextContent('test-writerworkspaceWrites tests./r/.kiro/crew/workers/test-writer.md')
    expect(screen.getByRole('dialog')).toHaveAccessibleName('Worker guidance files')
    expect(screen.queryByRole('checkbox')).toBeNull()
    expect(screen.queryByRole('combobox')).toBeNull()
    expect(screen.queryByText(/Default for tasks/)).toBeNull()
  })

  it('says how the conductor picks and where its pick shows', async () => {
    flags.add(PREVIEW_CONDUCTOR_WORKER_GUIDANCE)
    mount(<WorkerGuidanceChip conductor="chat-1" />)
    fireEvent.click(await screen.findByTestId('worker-guidance-chip'))
    expect(await screen.findByTestId('worker-guidance-how')).toHaveTextContent(
      'Each turn, the conductor reads the names and descriptions below. It picks one for each task whose work fits the description, or none when nothing fits.',
    )
    expect(screen.getByText('Each task on the board shows a label with the guidance it ran with.')).toBeInTheDocument()
  })

  it('says on the row when a workspace file hides a global one', async () => {
    flags.add(PREVIEW_CONDUCTOR_WORKER_GUIDANCE)
    mount(<WorkerGuidanceChip conductor="chat-1" />)
    fireEvent.click(await screen.findByTestId('worker-guidance-chip'))
    const row = await screen.findByTestId('worker-guidance-file-test-writer')
    expect(within(row).getByTestId('worker-guidance-hides-test-writer')).toHaveTextContent('Hides the global file of the same name.')
    expect(screen.queryByTestId('worker-guidance-hides-docs')).toBeNull()
  })

  it('reads an older gateway that still sends allowed and default without showing them', async () => {
    flags.add(PREVIEW_CONDUCTOR_WORKER_GUIDANCE)
    const older = { ...STATE, files: STATE.files.map(({ hides: _h, ...f }) => f), allowed: ['docs'], default: 'docs' }
    workerGuidance.mockResolvedValue(older as never)
    mount(<WorkerGuidanceChip conductor="chat-1" />)
    const chip = await screen.findByTestId('worker-guidance-chip')
    await waitFor(() => expect(chip).toHaveTextContent('Worker guidance · 2'))
    fireEvent.click(chip)
    await screen.findByTestId('worker-guidance-file-docs')
    expect(screen.queryByRole('checkbox')).toBeNull()
    expect(screen.queryByTestId('worker-guidance-hides-test-writer')).toBeNull()
  })

  it('names both conductor.md places even with no file anywhere', async () => {
    flags.add(PREVIEW_CONDUCTOR_WORKER_GUIDANCE)
    workerGuidance.mockResolvedValue({ ...STATE, files: [], rules: [], rule_layers: [
      { layer: 'global', path: '/h/conductor.md', state: 'missing' },
      { layer: 'project', path: '', state: 'no_workspace' },
    ] })
    mount(<WorkerGuidanceChip conductor="chat-1" />)
    fireEvent.click(await screen.findByTestId('worker-guidance-chip'))
    expect(await screen.findByTestId('worker-guidance-empty')).toBeInTheDocument()
    expect(screen.queryByTestId('worker-guidance-how')).toBeNull()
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

  it('opens with no tooltip over the list', async () => {
    flags.add(PREVIEW_CONDUCTOR_WORKER_GUIDANCE)
    mount(<WorkerGuidanceChip conductor="chat-1" />)
    const chip = await screen.findByTestId('worker-guidance-chip')
    // A native title on the trigger (or inside it) opens under the pointer that just clicked.
    expect(chip).not.toHaveAttribute('title')
    expect(chip.querySelector('[title]')).toBeNull()
    fireEvent.click(chip)
    await screen.findByTestId('worker-guidance-file-docs')
    expect(screen.queryByRole('tooltip')).toBeNull()
    expect(screen.getByTestId('worker-guidance-popover').querySelector('[title]')).toBeNull()
    expect(screen.getByText('Files only add notes; they cannot give a worker new tools or access.')).toBeVisible()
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
