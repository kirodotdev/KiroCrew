import { beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

const mockApi = vi.hoisted(() => ({
  workflowDefinitions: vi.fn(),
  authorWorkflow: vi.fn(),
  saveWorkflowDefinition: vi.fn(),
  updateWorkflowDefinition: vi.fn(),
  runWorkflowDefinition: vi.fn(),
  removeWorkflowDefinition: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: mockApi }))
vi.mock('../components/workflows/WorkflowSourceCode', () => ({
  default: ({
    source,
    onChange,
    ariaLabel,
  }: {
    source: string
    onChange?: (value: string) => void
    ariaLabel: string
  }) => (
    <textarea aria-label={ariaLabel} value={source} onChange={(event) => onChange?.(event.target.value)} />
  ),
}))
vi.mock('../components/workflows/WorkflowsRuns', () => ({ default: () => <div>Unified workflow runs</div> }))

import WorkflowLibraryTab from '../pages/overview/WorkflowLibraryTab'
import SidePanelLayout from '../components/SidePanelLayout'
import { i18nT } from '../i18n/t'

const base = {
  schema_version: 2,
  created_at: '2026-08-24T00:00:00Z',
  updated_at: '2026-08-24T00:00:00Z',
  revision: 2,
  format: 'python' as const,
  content_hash: 'hash',
  derived_from: null,
  revisions: [],
}
const FIRST = { ...base, id: 'wfd_1', slug: 'first', name: 'First', description: 'one', source: 'async def workflow(ctx):\n    return 1\n' }
const SECOND = { ...base, id: 'wfd_2', slug: 'second', name: 'Second', description: 'two', source: 'async def workflow(ctx):\n    return 2\n' }
const TYPED = 'async def workflow(ctx):\n    return 1\n    # forty lines of careful edits the person has not saved yet\n'

const DISCARD = i18nT('pages.artifactDetailPage.discard_unsaved_changes')
const DISCARD_BUTTON = i18nT('pages.artifactDetailPage.discard_changes_button')
const CANCEL = i18nT('components.confirmDialog.cancel')

/** The themed question that appears before unsaved source is replaced. */
const askDialog = () => screen.findByRole('dialog')
// Inside act: the answer resolves a promise whose continuation updates the editor.
const answer = async (label: string) => {
  const button = within(await askDialog()).getByRole('button', { name: label })
  await act(async () => { fireEvent.click(button) })
}
const noDialog = () => expect(screen.queryByRole('dialog')).toBeNull()

function renderTab() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <WorkflowLibraryTab />
    </QueryClientProvider>,
  )
}

const sourceBox = () => screen.getByLabelText(i18nT('pages.overview.workflowLibrary.source')) as HTMLTextAreaElement
const row = (name: string) => screen.getByRole('button', { name: new RegExp(`^${name}`) })

async function typeIntoFirst() {
  renderTab()
  await screen.findByLabelText(i18nT('pages.overview.workflowLibrary.source'))
  expect(sourceBox().value).toBe(FIRST.source)
  fireEvent.change(sourceBox(), { target: { value: TYPED } })
  expect(sourceBox().value).toBe(TYPED)
}

beforeEach(() => {
  Object.values(mockApi).forEach((mock) => mock.mockReset())
  mockApi.workflowDefinitions.mockResolvedValue({ definitions: [FIRST, SECOND] })
})

describe('WorkflowLibraryTab keeps an edited workflow until the person agrees to leave it', () => {
  it('asks before another row replaces the unsaved source, and keeps it on Cancel', async () => {
    await typeIntoFirst()
    fireEvent.click(row('Second'))
    expect(await screen.findByText(DISCARD)).toBeInTheDocument()
    await answer(CANCEL)
    expect(sourceBox().value).toBe(TYPED)
  })

  it('switches rows when the person agrees to discard', async () => {
    await typeIntoFirst()
    fireEvent.click(row('Second'))
    await answer(DISCARD_BUTTON)
    await waitFor(() => expect(sourceBox().value).toBe(SECOND.source))
  })

  it('asks before New workflow replaces the unsaved source', async () => {
    await typeIntoFirst()
    fireEvent.click(screen.getByRole('button', { name: new RegExp(i18nT('pages.overview.workflowLibrary.new_workflow')) }))
    expect(await screen.findByText(DISCARD)).toBeInTheDocument()
    await answer(CANCEL)
    expect(sourceBox().value).toBe(TYPED)
  })

  it('warns before the page unloads with an unsaved source', async () => {
    await typeIntoFirst()
    const event = new Event('beforeunload', { cancelable: true })
    window.dispatchEvent(event)
    expect(event.defaultPrevented).toBe(true)
  })

  it('does not ask when nothing was edited', async () => {
    renderTab()
    await screen.findByLabelText(i18nT('pages.overview.workflowLibrary.source'))
    fireEvent.click(row('Second'))
    await waitFor(() => expect(sourceBox().value).toBe(SECOND.source))
    noDialog()
    const event = new Event('beforeunload', { cancelable: true })
    window.dispatchEvent(event)
    expect(event.defaultPrevented).toBe(false)
  })

  it('does not ask again once the edit is back to the saved text', async () => {
    await typeIntoFirst()
    fireEvent.change(sourceBox(), { target: { value: FIRST.source } })
    fireEvent.click(row('Second'))
    await waitFor(() => expect(sourceBox().value).toBe(SECOND.source))
    noDialog()
  })

  it('asks about a generated draft, and about a 200 KB edit, the same way', async () => {
    mockApi.authorWorkflow.mockResolvedValue({
      ok: true,
      meta: { name: 'drafted', description: 'd' },
      source: 'async def workflow(ctx):\n    return 3\n',
    })
    renderTab()
    await screen.findByLabelText(i18nT('pages.overview.workflowLibrary.source'))
    fireEvent.click(screen.getByRole('button', { name: new RegExp(i18nT('pages.overview.workflowLibrary.new_workflow')) }))
    fireEvent.change(screen.getByLabelText(i18nT('pages.overview.workflowLibrary.intent')), { target: { value: 'make one' } })
    fireEvent.click(screen.getByRole('button', { name: new RegExp(i18nT('pages.overview.workflowLibrary.create_draft')) }))
    await waitFor(() => expect(sourceBox().value).toContain('return 3'))
    const big = `${sourceBox().value}# ${'x'.repeat(200_000)}\n`
    fireEvent.change(sourceBox(), { target: { value: big } })
    fireEvent.click(row('Second'))
    expect(await screen.findByText(DISCARD)).toBeInTheDocument()
    await answer(CANCEL)
    expect(sourceBox().value).toBe(big)
  })

  it('still asks about a different row after a revision conflict', async () => {
    mockApi.updateWorkflowDefinition.mockRejectedValue(Object.assign(new Error('conflict'), { status: 409 }))
    await typeIntoFirst()
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.overview.workflowLibrary.save_revision') }))
    // The refused save's message shows only once the mutation settled, after
    // its error handler marked the conflict.
    expect(await screen.findByText('conflict')).toBeInTheDocument()
    expect(mockApi.workflowDefinitions).toHaveBeenCalledTimes(2)
    fireEvent.click(row('Second'))
    expect(await screen.findByText(DISCARD)).toBeInTheDocument()
    await answer(CANCEL)
    expect(sourceBox().value).toBe(TYPED)
  })

  it('opens the row as it stands when Discard is pressed, after a refetch during the dialog', async () => {
    const refreshed = { ...SECOND, revision: 3, source: 'async def workflow(ctx):\n    return 22\n' }
    mockApi.workflowDefinitions
      .mockResolvedValueOnce({ definitions: [FIRST, SECOND] })
      .mockResolvedValue({ definitions: [FIRST, refreshed] })
    let refuseSave: (error: Error) => void = () => {}
    mockApi.updateWorkflowDefinition.mockReturnValue(new Promise((_, reject) => { refuseSave = reject }))
    await typeIntoFirst()
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.overview.workflowLibrary.save_revision') }))
    await waitFor(() => expect(mockApi.updateWorkflowDefinition).toHaveBeenCalledTimes(1))
    fireEvent.click(row('Second'))
    await askDialog()
    await act(async () => { refuseSave(Object.assign(new Error('conflict'), { status: 409 })) })
    expect(await screen.findByText('conflict')).toBeInTheDocument()
    await answer(DISCARD_BUTTON)
    await waitFor(() => expect(sourceBox().value).toBe(refreshed.source))
  })

  it('stops asking once the edit is saved as a new revision', async () => {
    mockApi.updateWorkflowDefinition.mockResolvedValue({ definition: { ...FIRST, source: TYPED, revision: 3 } })
    await typeIntoFirst()
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.overview.workflowLibrary.save_revision') }))
    await waitFor(() => expect(mockApi.updateWorkflowDefinition).toHaveBeenCalledTimes(1))
    await waitFor(() => {
      const event = new Event('beforeunload', { cancelable: true })
      window.dispatchEvent(event)
      expect(event.defaultPrevented).toBe(false)
    })
    fireEvent.click(row('Second'))
    await waitFor(() => expect(sourceBox().value).toBe(SECOND.source))
    noDialog()
  })

  function renderInRail() {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    render(
      <MemoryRouter initialEntries={['/capabilities?tab=workflows']}>
        <QueryClientProvider client={client}>
          <SidePanelLayout
            title="Customize"
            tabs={[
              { key: 'workflows', label: 'Workflows tab', icon: null },
              { key: 'other', label: 'Other tab', icon: null },
            ]}
            rememberKey="lw-w"
          >
            {(tab: string) => (tab === 'workflows' ? <WorkflowLibraryTab /> : <div data-testid="other-pane">other</div>)}
          </SidePanelLayout>
        </QueryClientProvider>
      </MemoryRouter>,
    )
  }

  it('asks before the rail switches to another tab with an unsaved source', async () => {
    renderInRail()
    await screen.findByLabelText(i18nT('pages.overview.workflowLibrary.source'))
    fireEvent.change(sourceBox(), { target: { value: TYPED } })
    fireEvent.click(screen.getAllByText('Other tab')[0])
    expect(await screen.findByText(DISCARD)).toBeInTheDocument()
    expect(screen.queryByTestId('other-pane')).toBeNull()
    await answer(CANCEL)
    expect(sourceBox().value).toBe(TYPED)
  })

  it('puts the saved source back when the person discards at the rail, so the next click leaves', async () => {
    renderInRail()
    await screen.findByLabelText(i18nT('pages.overview.workflowLibrary.source'))
    fireEvent.change(sourceBox(), { target: { value: TYPED } })
    fireEvent.click(screen.getAllByText('Other tab')[0])
    await answer(DISCARD_BUTTON)
    await waitFor(() => expect(sourceBox().value).toBe(FIRST.source))
    fireEvent.click(screen.getAllByText('Other tab')[0])
    expect(await screen.findByTestId('other-pane')).toBeInTheDocument()
    noDialog()
  })

  it('empties a new workflow draft when the person discards it at the rail', async () => {
    mockApi.authorWorkflow.mockResolvedValue({
      ok: true,
      meta: { name: 'drafted', description: 'd' },
      source: 'async def workflow(ctx):\n    return 3\n',
    })
    renderInRail()
    await screen.findByLabelText(i18nT('pages.overview.workflowLibrary.source'))
    fireEvent.click(screen.getByRole('button', { name: new RegExp(i18nT('pages.overview.workflowLibrary.new_workflow')) }))
    fireEvent.change(screen.getByLabelText(i18nT('pages.overview.workflowLibrary.intent')), { target: { value: 'make one' } })
    fireEvent.click(screen.getByRole('button', { name: new RegExp(i18nT('pages.overview.workflowLibrary.create_draft')) }))
    await waitFor(() => expect(sourceBox().value).toContain('return 3'))
    fireEvent.click(screen.getAllByText('Other tab')[0])
    await answer(DISCARD_BUTTON)
    // An empty create view has no source to show yet.
    await waitFor(() => expect(screen.queryByLabelText(i18nT('pages.overview.workflowLibrary.source'))).toBeNull())
    fireEvent.click(screen.getAllByText('Other tab')[0])
    expect(await screen.findByTestId('other-pane')).toBeInTheDocument()
  })

  it('loads the saved text as it stands when Discard is pressed, not as it was when the dialog opened', async () => {
    const saved = { ...FIRST, source: TYPED, revision: 3 }
    let finishSave: (value: { definition: typeof saved }) => void = () => {}
    mockApi.updateWorkflowDefinition.mockReturnValue(new Promise((resolve) => { finishSave = resolve }))
    renderInRail()
    await screen.findByLabelText(i18nT('pages.overview.workflowLibrary.source'))
    fireEvent.change(sourceBox(), { target: { value: TYPED } })
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.overview.workflowLibrary.save_revision') }))
    await waitFor(() => expect(mockApi.updateWorkflowDefinition).toHaveBeenCalledTimes(1))
    fireEvent.click(screen.getAllByText('Other tab')[0])
    await askDialog()
    await act(async () => { finishSave({ definition: saved }) })
    await waitFor(() => expect(screen.getByRole('button', { name: i18nT('pages.overview.workflowLibrary.save_revision') })).not.toBeDisabled())
    await answer(DISCARD_BUTTON)
    await waitFor(() => expect(sourceBox().value).toBe(TYPED))
    fireEvent.click(screen.getAllByText('Other tab')[0])
    expect(await screen.findByTestId('other-pane')).toBeInTheDocument()
    noDialog()
  })
})
