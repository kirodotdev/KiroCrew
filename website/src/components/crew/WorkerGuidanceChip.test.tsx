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

// The chips draw wherever conductor mode is offered: every build but LTS.
const crewMode = { on: true }
vi.mock('../../hooks/usePreviewFlag', () => ({ useCrewMode: () => crewMode.on }))

import { ItemGuidanceChip, WorkerGuidanceChip } from './WorkerGuidanceChip'
import { WORKER_GUIDANCE_DOC } from '../../lib/workerGuidance'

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
    crewMode.on = true
    vi.resetAllMocks()
  })

  it('draws nothing and reads nothing in a build without conductor mode (LTS)', () => {
    crewMode.on = false
    const { container } = mount(<WorkerGuidanceChip conductor="chat-1" />)
    expect(container).toBeEmptyDOMElement()
    expect(workerGuidance).not.toHaveBeenCalled()
  })

  it('shows unreadable files through ErrorNotice but metadata problems as hints', async () => {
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
    workerGuidance.mockResolvedValue({ ...STATE, files: [{ ...STATE.files[2], error: 'name_mismatch' }] })
    mount(<WorkerGuidanceChip conductor="chat-1" />)
    fireEvent.click(await screen.findByTestId('worker-guidance-chip'))
    expect(await screen.findByText('Set `name:` to the file name (broken).')).toBeInTheDocument()
  })

  it('counts the usable files and lists each under its layer, nothing to tick', async () => {
    mount(<WorkerGuidanceChip conductor="chat-1" />)
    const chip = await screen.findByTestId('worker-guidance-chip')
    await waitFor(() => expect(chip).toHaveAccessibleName('Worker guidance · 2'))
    expect(chip).toHaveTextContent('Worker guidance · 2')
    fireEvent.click(chip)
    const global = await screen.findByTestId('worker-guidance-layer-global')
    const project = screen.getByTestId('worker-guidance-layer-project')
    expect(within(global).getByText('Global')).toBeInTheDocument()
    expect(global).toHaveTextContent('Offered to every conductor chat.')
    expect(within(global).getByTestId('worker-guidance-file-docs')).toBeInTheDocument()
    expect(within(global).getByTestId('worker-guidance-file-broken')).toBeInTheDocument()
    expect(within(global).queryByTestId('worker-guidance-file-test-writer')).toBeNull()
    expect(within(project).getByText('This workspace')).toBeInTheDocument()
    expect(project).toHaveTextContent('Offered to conductor chats in this workspace.')
    expect(within(project).getByTestId('worker-guidance-file-test-writer')).toBeInTheDocument()
    expect(global.compareDocumentPosition(project) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    // The layer is the heading now, not a pill on each row.
    expect(screen.getByTestId('worker-guidance-file-docs')).not.toHaveTextContent(/global/i)
    expect(screen.getByRole('dialog')).toHaveAccessibleName('Worker guidance files')
    expect(screen.queryByRole('checkbox')).toBeNull()
    expect(screen.queryByRole('combobox')).toBeNull()
  })

  it('folds each file under its name row and opens it by click or keyboard', async () => {
    mount(<WorkerGuidanceChip conductor="chat-1" />)
    fireEvent.click(await screen.findByTestId('worker-guidance-chip'))
    const toggle = await screen.findByRole('button', { name: 'docs' })
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByText('Updates the docs.')).toBeNull()
    expect(screen.queryByText('/h/workers/docs.md')).toBeNull()
    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-expanded', 'true')
    const details = screen.getByTestId('worker-guidance-file-details-docs')
    expect(toggle).toHaveAttribute('aria-controls', details.id)
    expect(details).toHaveTextContent('Updates the docs./h/workers/docs.md')
    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByText('Updates the docs.')).toBeNull()
    // A native button: Enter and Space reach it as a click, and it sits in the tab order.
    expect(toggle.tagName).toBe('BUTTON')
    expect(toggle).not.toHaveAttribute('tabindex', '-1')
    const other = screen.getByRole('button', { name: 'test-writer' })
    other.focus()
    expect(other).toHaveFocus()
    fireEvent.click(other)
    expect(screen.getByTestId('worker-guidance-file-details-test-writer')).toHaveTextContent('Writes tests./r/.kiro/crew/workers/test-writer.mdIgnored settings: model')
  })

  it('folds how the conductor picks behind its own toggle', async () => {
    mount(<WorkerGuidanceChip conductor="chat-1" />)
    fireEvent.click(await screen.findByTestId('worker-guidance-chip'))
    const toggle = await screen.findByRole('button', { name: 'How the conductor picks' })
    expect(toggle).toHaveAttribute('aria-expanded', 'false')
    expect(screen.queryByTestId('worker-guidance-how')).toBeNull()
    fireEvent.click(toggle)
    expect(screen.getByTestId('worker-guidance-how')).toHaveTextContent(
      'Each turn, the conductor reads the names and descriptions below. It picks one for each task whose work fits the description, or none when nothing fits.',
    )
    expect(screen.getByText('Each task on the board shows a label with the guidance it ran with.')).toBeInTheDocument()
  })

  it('keeps the shadow note visible on a folded row', async () => {
    mount(<WorkerGuidanceChip conductor="chat-1" />)
    fireEvent.click(await screen.findByTestId('worker-guidance-chip'))
    const row = await screen.findByTestId('worker-guidance-file-test-writer')
    expect(within(row).getByRole('button', { name: 'test-writer' })).toHaveAttribute('aria-expanded', 'false')
    expect(within(row).getByTestId('worker-guidance-hides-test-writer')).toHaveTextContent('Hides the global file of the same name.')
    expect(screen.queryByTestId('worker-guidance-hides-docs')).toBeNull()
  })

  it('reads an older gateway that still sends allowed and default without showing them', async () => {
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
    workerGuidance.mockResolvedValue({ ...STATE, files: [], rules: [], rule_layers: [
      { layer: 'global', path: '/h/conductor.md', state: 'missing' },
      { layer: 'project', path: '', state: 'no_workspace' },
    ] })
    mount(<WorkerGuidanceChip conductor="chat-1" />)
    fireEvent.click(await screen.findByTestId('worker-guidance-chip'))
    expect(await screen.findByTestId('worker-guidance-layer-global')).toHaveTextContent('GlobalNo file yetOffered to every conductor chat.~/.kiro/crew/workers/')
    expect(screen.getByTestId('worker-guidance-layer-project')).toHaveTextContent('This workspaceNo file yetOffered to conductor chats in this workspace..kiro/crew/workers/')
    expect(screen.queryByTestId('worker-guidance-how-toggle')).toBeNull()
    expect(screen.getByTestId('worker-guidance-rules-global')).toHaveTextContent('GlobalNo file yetReaches every chat on a built-in conductor./h/conductor.md')
    expect(screen.getByTestId('worker-guidance-rules-project')).toHaveTextContent('This workspaceThis chat has no workspace')
  })

  it('says a chat with no workspace has no workspace layer of guidance', async () => {
    workerGuidance.mockResolvedValue({ ...STATE, files: [STATE.files[0]], workspace: '' })
    mount(<WorkerGuidanceChip conductor="chat-1" />)
    fireEvent.click(await screen.findByTestId('worker-guidance-chip'))
    const project = await screen.findByTestId('worker-guidance-layer-project')
    expect(project).toHaveTextContent('This workspaceThis chat has no workspaceOffered to conductor chats in this workspace.')
    expect(project).not.toHaveTextContent('.kiro/crew/workers/')
    expect(screen.getByTestId('worker-guidance-layer-global')).not.toHaveTextContent('No file yet')
  })

  it('lists both conductor.md places with who each reaches and whether it is found', async () => {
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
    mount(<WorkerGuidanceChip conductor="chat-1" />)
    const chip = await screen.findByTestId('worker-guidance-chip')
    // A native title on the trigger (or inside it) opens under the pointer that just clicked.
    expect(chip).not.toHaveAttribute('title')
    expect(chip.querySelector('[title]')).toBeNull()
    fireEvent.click(chip)
    await screen.findByTestId('worker-guidance-file-docs')
    expect(screen.queryByRole('tooltip')).toBeNull()
    expect(screen.getByTestId('worker-guidance-popover').querySelector('[title]')).toBeNull()
    expect(screen.getByText(/Files only add notes, never tools or access\.$/)).toBeVisible()
  })

  it('says where conductor.md and the workers/ folder go and links the doc on both', async () => {
    mount(<WorkerGuidanceChip conductor="chat-1" />)
    fireEvent.click(await screen.findByTestId('worker-guidance-chip'))
    const popover = await screen.findByTestId('worker-guidance-popover')
    expect(popover).toHaveTextContent('A conductor chat follows conductor.md from ~/.kiro/crew/ (by default) or the workspace\'s .kiro/crew/, and can hand a worker notes from ~/.kiro/crew/workers/ (by default) or the workspace\'s .kiro/crew/workers/')
    const link = within(popover).getByRole('link', { name: 'How conductor.md and the workers/ folder work' })
    expect(link).toHaveAttribute('href', WORKER_GUIDANCE_DOC)
    expect(link).toHaveAttribute('target', '_blank')
    expect(link).toHaveAttribute('rel', 'noopener noreferrer')
    expect(WORKER_GUIDANCE_DOC).toMatch(/\/src\/kiro_crew\/docs\/conductor-rules-and-worker-guidance\.md$/)
  })

  it('gives workspace steering its own section and opens this chat\'s steering list', async () => {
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
    mount(<WorkerGuidanceChip conductor="chat-1" />)
    fireEvent.click(await screen.findByTestId('worker-guidance-chip'))
    expect(await screen.findByTestId('worker-guidance-steering')).toHaveTextContent('Steering files also apply to this chat.')
    expect(screen.queryByTestId('worker-guidance-open-steering')).toBeNull()
  })
})

describe('ItemGuidanceChip', () => {
  beforeEach(() => { crewMode.on = true; vi.resetAllMocks() })

  it('shows the name with the path on hover, only in a build with conductor mode', () => {
    const guidance = { name: 'test-writer', path: '/r/x.md', hash: 'h' }
    crewMode.on = false
    const { rerender, container } = mount(<ItemGuidanceChip guidance={guidance} />)
    expect(container).toBeEmptyDOMElement()
    crewMode.on = true
    rerender(<QueryClientProvider client={new QueryClient()}><ItemGuidanceChip guidance={guidance} /></QueryClientProvider>)
    const chip = screen.getByTestId('item-guidance-chip')
    expect(chip).toHaveTextContent('test-writer')
    expect(chip.getAttribute('title')).toContain('/r/x.md')
  })

  it('shows nothing for an item that ran with none', () => {
    const { container } = mount(<ItemGuidanceChip guidance={null} />)
    expect(container).toBeEmptyDOMElement()
  })
})
