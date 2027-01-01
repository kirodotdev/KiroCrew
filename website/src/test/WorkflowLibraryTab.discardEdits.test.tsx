import { beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

const phone = vi.hoisted(() => ({ value: false }))
vi.mock('../hooks/useIsMobile', async (original) => ({
  ...(await original<typeof import('../hooks/useIsMobile')>()),
  useIsMobile: () => phone.value,
}))
const mockApi = vi.hoisted(() => ({
  workflowEngine: vi.fn(),
  kasState: vi.fn(),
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
import { KAS_ENGINE_KEY } from '../components/workflows/kas/useKasWorkflows'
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
  render(
    <MemoryRouter>
      <QueryClientProvider client={client}>
        <WorkflowLibraryTab />
      </QueryClientProvider>
    </MemoryRouter>,
  )
  return client
}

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
  vi.resetAllMocks()
  phone.value = false
  mockApi.workflowEngine.mockResolvedValue({ engine: 'crew' })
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

const engine = (name: 'kiro_agent' | 'crew_scripts') => screen.getByRole('radio', { name: i18nT(`apps.workflows.kas.${name}`) })
const kiroAgentSide = () => screen.queryByTestId('kas-workflows-panel')

describe('WorkflowLibraryTab asks before the engine switch closes an edited Crew script', () => {
  /** The Kiro Agent side first, as it opens, then its Crew scripts side with the first script loaded. */
  async function openCrewScripts(renderIt: () => void = renderTab) {
    mockApi.workflowEngine.mockResolvedValue({ engine: 'kas' })
    mockApi.kasState.mockResolvedValue({ runs: [], approvals: [], revision: 0 })
    renderIt()
    await screen.findByTestId('kas-workflows-panel')
    fireEvent.click(engine('crew_scripts'))
    await screen.findByLabelText(i18nT('pages.overview.workflowLibrary.source'))
    noDialog()
  }
  const type = (value: string) => fireEvent.change(sourceBox(), { target: { value } })

  it('keeps the text, the selected script and the Crew side on Cancel', async () => {
    await openCrewScripts()
    fireEvent.click(row('Second'))
    await waitFor(() => expect(sourceBox().value).toBe(SECOND.source))
    type(TYPED)
    fireEvent.click(engine('kiro_agent'))
    expect(await screen.findByText(DISCARD)).toBeInTheDocument()
    await answer(CANCEL)
    expect(kiroAgentSide()).toBeNull()
    expect(engine('crew_scripts')).toBeChecked()
    expect(row('Second')).toHaveAttribute('aria-pressed', 'true')
    expect(sourceBox().value).toBe(TYPED)
  })

  it('opens the Kiro Agent side on Discard', async () => {
    await openCrewScripts()
    type(TYPED)
    fireEvent.click(engine('kiro_agent'))
    expect(kiroAgentSide()).toBeNull()
    await answer(DISCARD_BUTTON)
    expect(await screen.findByTestId('kas-workflows-panel')).toBeInTheDocument()
    expect(engine('kiro_agent')).toBeChecked()
  })

  /** A new script in the editor, drafted and never saved. */
  async function draftNewScript() {
    mockApi.authorWorkflow.mockResolvedValue({ ok: true, meta: { name: 'drafted', description: 'd' }, source: FIRST.source })
    fireEvent.click(screen.getByRole('button', { name: new RegExp(i18nT('pages.overview.workflowLibrary.new_workflow')) }))
    fireEvent.change(screen.getByLabelText(i18nT('pages.overview.workflowLibrary.intent')), { target: { value: 'make one' } })
    fireEvent.click(screen.getByRole('button', { name: new RegExp(i18nT('pages.overview.workflowLibrary.create_draft')) }))
    await screen.findByLabelText(i18nT('pages.overview.workflowLibrary.source'))
  }

  it('asks about a new script that was never saved', async () => {
    await openCrewScripts()
    await draftNewScript()
    type(TYPED)
    fireEvent.click(engine('kiro_agent'))
    await answer(CANCEL)
    expect(sourceBox().value).toBe(TYPED)
  })

  it.each([
    ['nothing was changed', []],
    ['the text is back to its original', [TYPED, FIRST.source]],
  ])('does not ask when %s', async (_when, edits) => {
    await openCrewScripts()
    edits.forEach(type)
    fireEvent.click(engine('kiro_agent'))
    expect(await screen.findByTestId('kas-workflows-panel')).toBeInTheDocument()
    noDialog()
  })

  const NEW = new RegExp(i18nT('pages.overview.workflowLibrary.new_workflow'))
  const runInput = () => screen.getByLabelText(i18nT('pages.overview.workflowLibrary.run_input'))
  const intent = () => screen.getByLabelText(i18nT('pages.overview.workflowLibrary.intent'))

  it('asks about a typed run input, and no longer once a run has taken it', async () => {
    mockApi.runWorkflowDefinition.mockResolvedValue({ run_id: 'run-1' })
    await openCrewScripts()
    fireEvent.change(runInput(), { target: { value: 'pr 7' } })
    fireEvent.click(engine('kiro_agent'))
    await answer(CANCEL)
    expect(runInput()).toHaveValue('pr 7')
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.overview.workflowLibrary.run') }))
    await waitFor(() => expect(mockApi.runWorkflowDefinition).toHaveBeenCalledTimes(1))
    await waitFor(noDialog)
    fireEvent.click(engine('kiro_agent'))
    expect(await screen.findByTestId('kas-workflows-panel')).toBeInTheDocument()
    noDialog()
  })

  it('asks about a new workflow being described, not about an empty description', async () => {
    await openCrewScripts()
    fireEvent.click(screen.getByRole('button', { name: NEW }))
    fireEvent.change(intent(), { target: { value: 'make one' } })
    fireEvent.click(engine('kiro_agent'))
    await answer(CANCEL)
    expect(intent()).toHaveValue('make one')
    await waitFor(noDialog)
    fireEvent.change(intent(), { target: { value: '' } })
    fireEvent.click(engine('kiro_agent'))
    expect(await screen.findByTestId('kas-workflows-panel')).toBeInTheDocument()
    noDialog()
  })

  it('does not ask when the side already shown is pressed again', async () => {
    await openCrewScripts()
    type(TYPED)
    fireEvent.click(engine('crew_scripts'))
    noDialog()
    expect(sourceBox().value).toBe(TYPED)
  })

  describe('around a save', () => {
    const LATER = 'async def workflow(ctx):\n    return 12\n'
    const field = (key: 'name' | 'slug' | 'workflow_description') => screen.getByLabelText(i18nT(`pages.overview.workflowLibrary.${key}`))
    const dialogGone = () => waitFor(noDialog)

    const REVISION = {
      open: async () => {},
      call: mockApi.updateWorkflowDefinition,
      button: 'pages.overview.workflowLibrary.save_revision',
      undo: () => type(FIRST.source),
      stored: { ...FIRST, source: TYPED, revision: 3 },
      library: [{ ...FIRST, source: TYPED, revision: 3 }, SECOND],
    }
    const drafted = { ...base, id: 'wfd_3', slug: 'drafted', name: 'drafted', description: 'd', source: TYPED, revision: 1 }
    const NEW_SCRIPT: typeof REVISION = {
      open: draftNewScript,
      call: mockApi.saveWorkflowDefinition,
      button: 'pages.overview.workflowLibrary.save_to_library',
      // The source last: the fields go with it.
      undo: () => {
        for (const key of ['name', 'slug', 'workflow_description'] as const) fireEvent.change(field(key), { target: { value: '' } })
        type('')
      },
      stored: drafted,
      library: [FIRST, SECOND, drafted],
    }
    const EACH_SAVE: [string, typeof REVISION][] = [['a revision', REVISION], ['a new script', NEW_SCRIPT]]

    /** Types `text` and presses Save. The save runs until `finish` or `fail` gives its answer. */
    async function startSave(kind: typeof REVISION, text = TYPED) {
      let resolve: (value: { definition: typeof FIRST }) => void = () => {}
      let reject: (error: Error) => void = () => {}
      kind.call.mockReturnValueOnce(new Promise((yes, no) => { resolve = yes; reject = no }))
      type(text)
      const save = screen.getByRole('button', { name: i18nT(kind.button) })
      fireEvent.click(save)
      await waitFor(() => expect(save).toBeDisabled())
      return {
        finish: async () => {
          mockApi.workflowDefinitions.mockResolvedValue({ definitions: kind.library })
          await act(async () => { resolve({ definition: { ...kind.stored, source: text } }) })
        },
        fail: (error: Error) => act(async () => { reject(error) }),
      }
    }

    it.each(EACH_SAVE)('asks when the change was undone by hand before the save of %s is back, and Cancel keeps the text', async (_kind, kind) => {
      await openCrewScripts()
      await kind.open()
      await startSave(kind)
      kind.undo()
      const kept = screen.queryByLabelText<HTMLTextAreaElement>(i18nT('pages.overview.workflowLibrary.source'))?.value
      fireEvent.click(engine('kiro_agent'))
      await answer(CANCEL)
      expect(kiroAgentSide()).toBeNull()
      expect(screen.queryByLabelText<HTMLTextAreaElement>(i18nT('pages.overview.workflowLibrary.source'))?.value).toBe(kept)
    })

    it.each(EACH_SAVE)('asks when the text was changed again while the save of %s runs', async (_kind, kind) => {
      await openCrewScripts()
      await kind.open()
      await startSave(kind)
      type(LATER)
      fireEvent.click(engine('kiro_agent'))
      await answer(CANCEL)
      expect(sourceBox().value).toBe(LATER)
    })

    it.each(EACH_SAVE)('asks once while the save of %s with this very text runs, as it can still fail, and Discard does not stop it', async (_kind, kind) => {
      await openCrewScripts()
      await kind.open()
      const save = await startSave(kind)
      fireEvent.click(engine('kiro_agent'))
      await answer(DISCARD_BUTTON)
      await screen.findByTestId('kas-workflows-panel')
      noDialog()
      await save.finish()
      fireEvent.click(engine('crew_scripts'))
      fireEvent.click(await screen.findByRole('button', { name: new RegExp(`^${kind.stored.name}`) }))
      await waitFor(() => expect(sourceBox().value).toBe(TYPED))
    })

    it.each(EACH_SAVE)('does not ask once the save of %s is back and nothing differs', async (_kind, kind) => {
      await openCrewScripts()
      await kind.open()
      const save = await startSave(kind)
      await save.finish()
      await waitFor(() => expect(screen.getByRole('button', { name: i18nT(REVISION.button) })).toBeEnabled())
      expect(sourceBox().value).toBe(TYPED)
      fireEvent.click(engine('kiro_agent'))
      expect(await screen.findByTestId('kas-workflows-panel')).toBeInTheDocument()
      noDialog()
    })

    it.each<[string, typeof REVISION, Error]>([
      ['a revision', REVISION, new Error('refused')],
      ['a revision with a conflict', REVISION, Object.assign(new Error('refused'), { status: 409 })],
      ['a new script', NEW_SCRIPT, new Error('refused')],
    ])('asks after the save of %s failed', async (_kind, kind, error) => {
      await openCrewScripts()
      await kind.open()
      const save = await startSave(kind)
      await save.fail(error)
      expect(await screen.findByText('refused')).toBeInTheDocument()
      fireEvent.click(engine('kiro_agent'))
      await answer(CANCEL)
      expect(sourceBox().value).toBe(TYPED)
    })

    describe.each([
      ['the text as it was saved', TYPED],
      ['the change undone by hand', FIRST.source],
    ])('that comes back while the question is open, with %s', (_what, text) => {
      async function saveBackDuringQuestion() {
        await openCrewScripts()
        const save = await startSave(REVISION)
        type(text)
        fireEvent.click(engine('kiro_agent'))
        await askDialog()
        await save.finish()
      }

      it('keeps the text in the editor on Cancel', async () => {
        await saveBackDuringQuestion()
        await answer(CANCEL)
        await dialogGone()
        expect(kiroAgentSide()).toBeNull()
        expect(sourceBox().value).toBe(text)
      })

      it('goes on to Kiro Agent on Discard, with no second question', async () => {
        await saveBackDuringQuestion()
        await answer(DISCARD_BUTTON)
        expect(await screen.findByTestId('kas-workflows-panel')).toBeInTheDocument()
        noDialog()
      })
    })

    it('does not ask again, after Cancel, about the text the save has stored meanwhile', async () => {
      await openCrewScripts()
      const save = await startSave(REVISION)
      fireEvent.click(engine('kiro_agent'))
      await askDialog()
      await save.finish()
      await answer(CANCEL)
      await dialogGone()
      fireEvent.click(engine('kiro_agent'))
      expect(await screen.findByTestId('kas-workflows-panel')).toBeInTheDocument()
      noDialog()
    })

    it('compares with the last save still running when an earlier one is back late', async () => {
      await openCrewScripts()
      const first = await startSave(REVISION)
      // Reading the script again lets go of the first save, so Save can be pressed again.
      fireEvent.click(row('First'))
      await answer(DISCARD_BUTTON)
      await dialogGone()
      await startSave(REVISION, LATER)
      await first.finish()
      // The text of the first save, which the library now holds and the second will replace.
      type(TYPED)
      fireEvent.click(engine('kiro_agent'))
      await answer(CANCEL)
      expect(sourceBox().value).toBe(TYPED)
    })
  })

  it.each([
    ['Cancel', () => answer(CANCEL)],
    ['Escape', () => userEvent.keyboard('{Escape}')],
  ])('puts the focus on the switch after %s, also when the press did not move it there (Safari)', async (_key, dismiss) => {
    await openCrewScripts()
    type(TYPED)
    act(() => { sourceBox().focus() })
    act(() => { sourceBox().blur() })
    fireEvent.click(engine('kiro_agent'))
    await askDialog()
    await dismiss()
    await waitFor(noDialog)
    expect(engine('crew_scripts')).toHaveFocus()
  })

  it('works from the keyboard, and the focus comes back to the switch', async () => {
    const user = userEvent.setup()
    await openCrewScripts()
    type(TYPED)
    expect(engine('crew_scripts')).toHaveFocus()
    await user.keyboard('{ArrowLeft}')
    // The arrow only moves the focus.
    expect(engine('kiro_agent')).toHaveFocus()
    noDialog()
    await user.keyboard('{Enter}')
    await askDialog()
    await user.keyboard('{Escape}')
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull())
    expect(engine('crew_scripts')).toHaveFocus()
    expect(sourceBox().value).toBe(TYPED)

    await user.keyboard('{ArrowLeft} ')
    act(() => within(screen.getByRole('dialog')).getByRole('button', { name: DISCARD_BUTTON }).focus())
    await user.keyboard('{Enter}')
    await screen.findByTestId('kas-workflows-panel')
    expect(engine('kiro_agent')).toBeChecked()
    expect(engine('kiro_agent')).toHaveFocus()
  })

  it('asks the same way inside Customize on a phone', async () => {
    phone.value = true
    await openCrewScripts(renderInRail)
    type(TYPED)
    fireEvent.click(engine('kiro_agent'))
    await answer(CANCEL)
    expect(sourceBox().value).toBe(TYPED)
    fireEvent.click(engine('kiro_agent'))
    await answer(DISCARD_BUTTON)
    expect(await screen.findByTestId('kas-workflows-panel')).toBeInTheDocument()
  })
})

describe('WorkflowLibraryTab keeps Crew text when Kiro Workflows is turned on or off elsewhere', () => {
  const RUN_INPUT = 'pages.overview.workflowLibrary.run_input'

  /** The tab as it opens while Kiro Workflows is `engine`, the Crew side with the first script loaded. */
  async function openCrew(engineNow: 'crew' | 'kas') {
    mockApi.workflowEngine.mockResolvedValue({ engine: engineNow })
    mockApi.kasState.mockResolvedValue({ runs: [], approvals: [], revision: 0 })
    const client = renderTab()
    if (engineNow === 'kas') {
      await screen.findByTestId('kas-workflows-panel')
      fireEvent.click(engine('crew_scripts'))
    }
    await screen.findByLabelText(i18nT('pages.overview.workflowLibrary.source'))
    // Both sides draw the switch while it is on, so the switch says the new answer is on screen.
    return {
      turn: async (to: 'crew' | 'kas') => {
        client.setQueryData(KAS_ENGINE_KEY, { engine: to })
        await waitFor(() => expect(screen.queryAllByRole('radio', { name: i18nT('apps.workflows.kas.crew_scripts') })).toHaveLength(to === 'kas' ? 1 : 0))
      },
    }
  }
  const type = (value: string) => fireEvent.change(sourceBox(), { target: { value } })

  it('keeps the edited source, the selected script and the focus when it is turned on, and offers the switch', async () => {
    const { turn } = await openCrew('crew')
    fireEvent.click(row('Second'))
    await waitFor(() => expect(sourceBox().value).toBe(SECOND.source))
    act(() => sourceBox().focus())
    type(TYPED)
    await turn('kas')
    expect(kiroAgentSide()).toBeNull()
    expect(sourceBox().value).toBe(TYPED)
    expect(sourceBox()).toHaveFocus()
    expect(row('Second')).toHaveAttribute('aria-pressed', 'true')
    expect(engine('crew_scripts')).toBeChecked()
    // The switch then asks, as it does for any edited script.
    fireEvent.click(engine('kiro_agent'))
    await answer(DISCARD_BUTTON)
    expect(await screen.findByTestId('kas-workflows-panel')).toBeInTheDocument()
  })

  it('stays on the script once its text is saved or undone', async () => {
    const { turn } = await openCrew('crew')
    type(TYPED)
    await turn('kas')
    type(FIRST.source)
    expect(kiroAgentSide()).toBeNull()
    expect(sourceBox().value).toBe(FIRST.source)
  })

  it('keeps the edited source when it is turned off on the Crew side, and back on', async () => {
    const { turn } = await openCrew('kas')
    type(TYPED)
    await turn('crew')
    expect(sourceBox().value).toBe(TYPED)
    await turn('kas')
    expect(kiroAgentSide()).toBeNull()
    expect(sourceBox().value).toBe(TYPED)
  })

  it('keeps text typed after it was turned off on the Kiro Agent side, when it is turned on again', async () => {
    const { turn } = await openCrew('kas')
    fireEvent.click(engine('kiro_agent'))
    await screen.findByTestId('kas-workflows-panel')
    await turn('crew')
    await screen.findByLabelText(i18nT('pages.overview.workflowLibrary.source'))
    type(TYPED)
    await turn('kas')
    expect(kiroAgentSide()).toBeNull()
    expect(sourceBox().value).toBe(TYPED)
  })

  it('keeps a typed run input', async () => {
    const { turn } = await openCrew('crew')
    fireEvent.change(screen.getByLabelText(i18nT(RUN_INPUT)), { target: { value: '{"pr": 7}' } })
    await turn('kas')
    expect(kiroAgentSide()).toBeNull()
    expect(screen.getByLabelText(i18nT(RUN_INPUT))).toHaveValue('{"pr": 7}')
  })

  it('keeps a new workflow being described', async () => {
    const { turn } = await openCrew('crew')
    fireEvent.click(screen.getByRole('button', { name: new RegExp(i18nT('pages.overview.workflowLibrary.new_workflow')) }))
    const intent = () => screen.getByLabelText(i18nT('pages.overview.workflowLibrary.intent'))
    fireEvent.change(intent(), { target: { value: 'make one' } })
    await turn('kas')
    expect(kiroAgentSide()).toBeNull()
    expect(intent()).toHaveValue('make one')
  })

  it('opens the Kiro Agent side when it is turned on and nothing was typed', async () => {
    const { turn } = await openCrew('crew')
    await turn('kas')
    expect(await screen.findByTestId('kas-workflows-panel')).toBeInTheDocument()
  })
})
