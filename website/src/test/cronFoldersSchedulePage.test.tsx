import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, fireEvent, waitFor, within } from '@testing-library/react'
import { renderWithProviders } from './helpers'
import SchedulePage from '../pages/SchedulePage'
import type { CronJob } from '../types'
import { selectedName, selectionState } from '../guide/guidePredicates'

const mkJob = (id: string, name: string, folderId?: string): CronJob => ({
  id,
  name,
  message: 'msg',
  enabled: true,
  schedule: 'every 1h',
  last_status: 'ok',
  folder_id: folderId || '',
} as CronJob)

// The batch move is a submenu of the batch bar's Actions menu (Radix needs keyboard-open in jsdom).
const openBatchMove = async () => {
  fireEvent.keyDown(screen.getByLabelText('Actions for the checked jobs'), { key: 'Enter' })
  const subTrigger = await screen.findByText('Move to folder')
  fireEvent.keyDown(subTrigger, { key: 'ArrowRight' })
  return screen.findByRole('menuitem', { name: 'Ungrouped' })
}
const pickFolder = async (name: string) => {
  await waitFor(() => {
    const item = screen.getAllByRole('menuitem').find(el => el.textContent?.includes(name))
    expect(item).toBeTruthy()
    fireEvent.click(item!)
  })
}

vi.mock('../api/client', () => ({
  api: {
    crons: vi.fn(),
    deleteCron: vi.fn().mockResolvedValue({}),
    batchDeleteCron: vi.fn().mockResolvedValue({}),
    createCron: vi.fn().mockResolvedValue({}),
    models: vi.fn().mockResolvedValue([]),
    updateCron: vi.fn().mockResolvedValue({}),
    toggleCron: vi.fn().mockResolvedValue({}),
    runCron: vi.fn().mockResolvedValue({}),
    cancelCron: vi.fn().mockResolvedValue({}),
    cronToChat: vi.fn().mockResolvedValue({}),
    kirocrewAgents: vi.fn().mockResolvedValue({ agents: [], default_agent: '' }),
    agentCatalog: vi.fn().mockResolvedValue({ agents: [], default_agent: '' }),
    // The page now SAYS when the default-agent read fails; an unmocked
    // `api.defaultAgent` would surface that notice in every case here.
    defaultAgent: vi.fn().mockResolvedValue({ default_agent: '' }),
    cronFolders: vi.fn().mockResolvedValue([]),
    createCronFolder: vi.fn().mockResolvedValue({ id: 'new-folder', name: 'Test', order: 1 }),
    updateCronFolder: vi.fn().mockResolvedValue({}),
    deleteCronFolder: vi.fn().mockResolvedValue({}),
  },
}))

describe('SchedulePage cron folders', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
  })

  it('renders folder headers with correct job counts', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).cronFolders.mockResolvedValue([
      { id: 'f1', name: 'Production', order: 1 },
      { id: 'f2', name: 'Monitoring', order: 2 },
    ])
    vi.mocked(api).crons.mockResolvedValue({
      jobs: [
        mkJob('j1', 'Job A', 'f1'),
        mkJob('j2', 'Job B', 'f1'),
        mkJob('j3', 'Job C', 'f2'),
        mkJob('j4', 'Job D'),
      ],
    })

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('Production')).toBeInTheDocument())

    expect(screen.getByText('Production')).toBeInTheDocument()
    expect(screen.getByText('Monitoring')).toBeInTheDocument()
    expect(screen.getByText('Ungrouped')).toBeInTheDocument()
    // Plural key renders: job_count with { count }
    expect(screen.getByText('2 jobs')).toBeInTheDocument()
    expect(screen.getByText('1 job')).toBeInTheDocument()
  })

  it('renders empty folders (not hidden)', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({
      jobs: [mkJob('j1', 'Job A', 'f1')],
    })
    vi.mocked(api).cronFolders.mockResolvedValue([
      { id: 'f1', name: 'Production', order: 1 },
      { id: 'f2', name: 'EmptyFolder', order: 2 },
    ])

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('Production')).toBeInTheDocument())

    // Empty folder is rendered, not hidden
    expect(screen.getByText('EmptyFolder')).toBeInTheDocument()
    expect(screen.getByText('0 jobs')).toBeInTheDocument()
  })

  it('collapse hides job rows within a folder', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).cronFolders.mockResolvedValue([{ id: 'f1', name: 'Production', order: 1 }])
    vi.mocked(api).crons.mockResolvedValue({
      jobs: [mkJob('j1', 'Hidden Job', 'f1')],
    })

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('Production')).toBeInTheDocument())
    expect(screen.getByText('Hidden Job')).toBeInTheDocument()

    // Click the collapse button on the first (Production) folder header
    const collapseBtn = screen.getAllByLabelText(/Collapse folder/)[0]
    fireEvent.click(collapseBtn)

    expect(screen.queryByText('Hidden Job')).not.toBeInTheDocument()
  })

  it('the folder toggle says whether the folder is open', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).cronFolders.mockResolvedValue([{ id: 'f1', name: 'Production', order: 1 }])
    vi.mocked(api).crons.mockResolvedValue({
      jobs: [mkJob('j1', 'Hidden Job', 'f1')],
    })

    renderWithProviders(<SchedulePage />)
    // Folders load from their own query, so the job row can show before its folder header.
    const toggle = await screen.findByLabelText('Collapse folder Production')
    expect(screen.getByText('Hidden Job')).toBeInTheDocument()
    expect(toggle).toHaveAttribute('aria-expanded', 'true')

    fireEvent.click(toggle)
    expect(screen.queryByText('Hidden Job')).not.toBeInTheDocument()
    expect(screen.getByLabelText('Expand folder Production')).toHaveAttribute('aria-expanded', 'false')
  })

  it('renders folder actions menu button for each folder header', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).cronFolders.mockResolvedValue([{ id: 'f1', name: 'To Delete', order: 1 }])
    vi.mocked(api).crons.mockResolvedValue({
      jobs: [mkJob('j1', 'Some Job', 'f1')],
    })

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('To Delete')).toBeInTheDocument())

    const menuBtn = screen.getByLabelText('Folder actions')
    expect(menuBtn).toBeInTheDocument()
    expect(screen.getByText('1 job')).toBeInTheDocument()
  })

  it('exposes move-to-folder inside the row overflow menu', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({
      jobs: [mkJob('j1', 'Moveable Job')],
    })
    vi.mocked(api).cronFolders.mockResolvedValue([{ id: 'f1', name: 'Target Folder', order: 1 }])

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('Moveable Job')).toBeInTheDocument())

    // Move is no longer a row button — it lives behind the ⋯ menu, which is what
    // keeps the actions column inside the table's width.
    expect(screen.queryByLabelText('Move to folder')).not.toBeInTheDocument()

    const overflow = screen.getByLabelText('Actions')
    fireEvent.keyDown(overflow, { key: 'Enter' })

    await waitFor(() => expect(screen.getByText('Move to folder')).toBeInTheDocument())
  })

  it('tells a one-job move guide which single job is ticked, and nothing while two are', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: [mkJob('j1', 'Job A'), mkJob('j2', 'Job B')] })
    vi.mocked(api).cronFolders.mockResolvedValue([])
    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('Job A')).toBeInTheDocument())
    // Each row carries its own job's name for a guide's pick, never the row's text.
    expect(document.querySelectorAll('[data-guide-pick="Job A"]')).toHaveLength(1)
    expect(selectionState('one_job_checked')).toBe('none')
    fireEvent.click(screen.getByLabelText('Select Job A'))
    await waitFor(() => expect(selectionState('one_job_checked')).toBe('selected'))
    expect(selectedName('one_job_checked')).toBe('Job A')
    // Two ticked: the folder button would move both, so the one-job step is not done.
    fireEvent.click(screen.getByLabelText('Select Job B'))
    await waitFor(() => expect(selectionState('one_job_checked')).toBe('none'))
    expect(selectedName('one_job_checked')).toBeUndefined()
  })

  it('delete folder shows inline confirmation row', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({
      jobs: [mkJob('j1', 'Job A', 'f1')],
    })
    vi.mocked(api).cronFolders.mockResolvedValue([{ id: 'f1', name: 'My Folder', order: 1 }])

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('My Folder')).toBeInTheDocument())

    // Open folder actions menu (Radix needs keyboard-open in jsdom)
    const menuBtn = screen.getByLabelText('Folder actions')
    fireEvent.keyDown(menuBtn, { key: 'Enter' })

    // Click delete
    await waitFor(() => expect(screen.getByText('Delete folder')).toBeInTheDocument())
    fireEvent.click(screen.getByText('Delete folder'))

    // Confirm row should appear
    await waitFor(() => expect(screen.getByText(/Delete “My Folder”\? Jobs will be ungrouped\./)).toBeInTheDocument())

    // The stock transparent Btn has no edge on the row's danger tint until hovered.
    const row = within(screen.getByText(/Delete “My Folder”\?/).closest('tr')!)
    for (const name of ['Delete "My Folder"', 'Cancel']) {
      expect(row.getByRole('button', { name })).toHaveClass('bg-bg-elevated', 'border-border-strong')
      expect(row.getByRole('button', { name })).not.toHaveClass('bg-transparent')
      expect(row.getByRole('button', { name })).not.toHaveClass('border-border')
    }
  })

  it('hides empty folders when filter is active (omitEmpty)', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).cronFolders.mockResolvedValue([
      { id: 'f1', name: 'Production', order: 1 },
      { id: 'f2', name: 'EmptyFolder', order: 2 },
    ])
    vi.mocked(api).crons.mockResolvedValue({
      jobs: [mkJob('j1', 'Deploy Job', 'f1')],
    })

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('Production')).toBeInTheDocument())

    // Empty folder visible when no filter
    expect(screen.getByText('EmptyFolder')).toBeInTheDocument()

    // Type a filter
    const filterInput = screen.getByPlaceholderText('Filter jobs…')
    fireEvent.change(filterInput, { target: { value: 'Deploy' } })

    // Empty folder hidden when filter active
    await waitFor(() => expect(screen.queryByText('EmptyFolder')).not.toBeInTheDocument())
    expect(screen.getByText('Production')).toBeInTheDocument()
  })

  it('folder create modal stays open on API error', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).cronFolders.mockResolvedValue([])
    vi.mocked(api).crons.mockResolvedValue({
      jobs: [mkJob('j1', 'Some Job')],
    })
    vi.mocked(api).createCronFolder.mockRejectedValue(new Error('Network error'))

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('Some Job')).toBeInTheDocument())

    // Click new folder button
    const newFolderBtn = screen.getByRole('button', { name: /New folder/ })
    fireEvent.click(newFolderBtn)

    // Modal opens
    await waitFor(() => expect(screen.getByRole('dialog')).toBeInTheDocument())

    // Type name and submit
    const input = screen.getByLabelText('New folder name')
    fireEvent.change(input, { target: { value: 'Bad Folder' } })
    fireEvent.keyDown(input, { key: 'Enter' })

    // Modal stays open with error visible
    await waitFor(() => expect(screen.getByText('Network error')).toBeInTheDocument())
    expect(screen.getByRole('dialog')).toBeInTheDocument()
    // Name preserved
    expect(input).toHaveValue('Bad Folder')
  })

  it('a quick second Enter or click while the create is in flight sends one POST', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).cronFolders.mockResolvedValue([])
    vi.mocked(api).crons.mockResolvedValue({ jobs: [mkJob('j1', 'Some Job')] })
    // Hold the create open so the repeat lands while it is still in flight.
    let settle: (v: { id: string; name: string; order: number }) => void = () => {}
    vi.mocked(api).createCronFolder.mockImplementation(
      () => new Promise(resolve => { settle = resolve }),
    )

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('Some Job')).toBeInTheDocument())
    fireEvent.click(screen.getByRole('button', { name: /New folder/ }))
    await waitFor(() => expect(screen.getByRole('dialog')).toBeInTheDocument())

    const input = screen.getByLabelText('New folder name')
    fireEvent.change(input, { target: { value: 'Twice' } })
    const createBtn = within(screen.getByRole('dialog')).getByRole('button', { name: 'Create' })
    fireEvent.keyDown(input, { key: 'Enter' })
    fireEvent.keyDown(input, { key: 'Enter' })
    fireEvent.click(createBtn)

    expect(api.createCronFolder).toHaveBeenCalledTimes(1)
    await waitFor(() => expect(createBtn).toBeDisabled())
    // The button says the create is running, not merely switched off.
    expect(createBtn).toHaveTextContent('Creating…')
    // The dialog holds until the POST settles: Escape and Cancel do not drop it.
    const cancelBtn = within(screen.getByRole('dialog')).getByRole('button', { name: 'Cancel' })
    expect(cancelBtn).toBeDisabled()
    fireEvent.keyDown(input, { key: 'Escape' })
    expect(screen.getByRole('dialog')).toBeInTheDocument()

    settle({ id: 'f-new', name: 'Twice', order: 1 })
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(api.createCronFolder).toHaveBeenCalledTimes(1)
  })

  it('a failed create re-enables submit and keeps the typed name', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).cronFolders.mockResolvedValue([])
    vi.mocked(api).crons.mockResolvedValue({ jobs: [mkJob('j1', 'Some Job')] })
    vi.mocked(api).createCronFolder.mockRejectedValueOnce(new Error('Network error'))

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('Some Job')).toBeInTheDocument())
    fireEvent.click(screen.getByRole('button', { name: /New folder/ }))
    await waitFor(() => expect(screen.getByRole('dialog')).toBeInTheDocument())

    const input = screen.getByLabelText('New folder name')
    fireEvent.change(input, { target: { value: 'Retry Me' } })
    fireEvent.keyDown(input, { key: 'Enter' })
    await waitFor(() => expect(screen.getByText('Network error')).toBeInTheDocument())
    const createBtn = within(screen.getByRole('dialog')).getByRole('button', { name: 'Create' })
    expect(createBtn).toBeEnabled()
    expect(input).toHaveValue('Retry Me')

    // The retry goes through: the guard was released.
    fireEvent.click(createBtn)
    await waitFor(() => expect(api.createCronFolder).toHaveBeenCalledTimes(2))
  })

  it('bypasses collapsed folder state when filter is active', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).cronFolders.mockResolvedValue([{ id: 'f1', name: 'Production', order: 1 }])
    vi.mocked(api).crons.mockResolvedValue({
      jobs: [mkJob('j1', 'Hidden Job', 'f1')],
    })

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('Production')).toBeInTheDocument())
    expect(screen.getByText('Hidden Job')).toBeInTheDocument()

    // Collapse the folder
    const collapseBtn = screen.getAllByLabelText(/Collapse folder/)[0]
    fireEvent.click(collapseBtn)
    expect(screen.queryByText('Hidden Job')).not.toBeInTheDocument()

    // Type a filter that matches the hidden job
    const filterInput = screen.getByPlaceholderText('Filter jobs…')
    fireEvent.change(filterInput, { target: { value: 'Hidden' } })

    // Job should be visible despite folder being collapsed (bypass during filter)
    await waitFor(() => expect(screen.getByText('Hidden Job')).toBeInTheDocument())
  })

  it('folder modal renders shared Input component (not raw input)', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).cronFolders.mockResolvedValue([])
    vi.mocked(api).crons.mockResolvedValue({ jobs: [mkJob('j1', 'Job A')] })

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('Job A')).toBeInTheDocument())

    // Open create folder modal
    const newFolderBtn = screen.getByRole('button', { name: /New folder/ })
    fireEvent.click(newFolderBtn)
    await waitFor(() => expect(screen.getByRole('dialog')).toBeInTheDocument())

    // The input should have the shared Input styling class (bg-bg-elevated)
    const input = screen.getByLabelText('New folder name')
    expect(input).toBeInTheDocument()
    expect(input.className).toContain('bg-bg-elevated')
    expect(input.className).toContain('focus-ring')
  })

  it('keeps the row action cell to two controls so the column fits', async () => {
    // The width contract. Six controls per row (Strict, Run, View, Pause, Move,
    // Delete) did not fit the table: the cell was clipped, and once cells
    // stopped wrapping the whole column left the viewport. Only Run (or Cancel)
    // and the ⋯ menu may live in the row; Delete is the menu's last item.
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({ jobs: [mkJob('j1', 'Ordered Job')] })
    vi.mocked(api).cronFolders.mockResolvedValue([{ id: 'f1', name: 'Folder', order: 1 }])

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('Ordered Job')).toBeInTheDocument())

    const overflow = screen.getByLabelText('Actions')
    const actionCell = overflow.closest('td')!
    const labels = Array.from(actionCell.querySelectorAll('button'))
      .map(b => b.textContent?.trim() || b.getAttribute('aria-label'))
    expect(labels).toEqual(['Run', 'Actions'])
    fireEvent.keyDown(overflow, { key: 'Enter' })
    expect(await screen.findByRole('menuitem', { name: 'Delete' })).toBeInTheDocument()
  })

  it('folder headers visible with zero jobs when cronFolders exist', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).cronFolders.mockResolvedValue([
      { id: 'f1', name: 'EmptyFolderA', order: 1 },
      { id: 'f2', name: 'EmptyFolderB', order: 2 },
    ])
    vi.mocked(api).crons.mockResolvedValue({ jobs: [] })

    renderWithProviders(<SchedulePage />)
    // Folder headers should be visible even with zero jobs
    await waitFor(() => expect(screen.getByText('EmptyFolderA')).toBeInTheDocument())
    expect(screen.getByText('EmptyFolderB')).toBeInTheDocument()
    // Zero job counts rendered
    const zeroCounts = screen.getAllByText('0 jobs')
    expect(zeroCounts.length).toBe(2)
  })

  it('renders jobs even when folders API fails (#2 graceful degradation)', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).crons.mockResolvedValue({
      jobs: [mkJob('j1', 'Resilient Job'), mkJob('j2', 'Also Visible')],
    })
    vi.mocked(api).cronFolders.mockRejectedValue(new Error('Folders API down'))

    renderWithProviders(<SchedulePage />)
    // Jobs should render despite folders failure
    await waitFor(() => expect(screen.getByText('Resilient Job')).toBeInTheDocument())
    expect(screen.getByText('Also Visible')).toBeInTheDocument()
    // The failure is SAID, not swallowed: a folder-level notice sits above the
    // still-rendered list (targeted by testId — the page can show more than
    // one notice) instead of the page-level load error replacing the jobs.
    expect(await screen.findByTestId('schedule-folders-error')).toHaveTextContent('Folders API down')
  })

  it('auto-expands target folder when moving a job into a collapsed folder (#3)', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).cronFolders.mockResolvedValue([{ id: 'f1', name: 'Target', order: 1 }])
    // Initially j1 is ungrouped, j2 in folder
    let jobState = [mkJob('j1', 'Moving Job'), mkJob('j2', 'In Target', 'f1')]
    vi.mocked(api).crons.mockImplementation(async () => ({ jobs: jobState }))
    vi.mocked(api).updateCron.mockImplementation(async () => {
      // After move, j1 is now in f1 too
      jobState = [mkJob('j1', 'Moving Job', 'f1'), mkJob('j2', 'In Target', 'f1')]
      return {}
    })

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('Target')).toBeInTheDocument())
    expect(screen.getByText('In Target')).toBeInTheDocument()

    // Collapse the target folder
    const collapseBtn = screen.getAllByLabelText(/Collapse folder/)[0]
    fireEvent.click(collapseBtn)
    expect(screen.queryByText('In Target')).not.toBeInTheDocument()

    // Verify collapsed state is persisted
    const storedBefore = localStorage.getItem('kc-cron-folders-collapsed')
    expect(storedBefore).toBeTruthy()
    expect(JSON.parse(storedBefore!)).toContain('f1')

    // Trigger the move through the row's ⋯ menu, then its Move-to-folder
    // submenu (Radix needs keyboard-open in jsdom for both levels).
    const overflow = screen.getByLabelText('Actions')
    fireEvent.keyDown(overflow, { key: 'Enter' })
    const subTrigger = await screen.findByText('Move to folder')
    fireEvent.keyDown(subTrigger, { key: 'ArrowRight' })

    // Wait for menu items to appear and click the folder option
    await waitFor(() => {
      const menuItems = screen.getAllByRole('menuitem')
      const targetItem = menuItems.find(el => el.textContent?.includes('Target'))
      expect(targetItem).toBeTruthy()
      fireEvent.click(targetItem!)
    })

    // Wait for the updateCron call to be made with folder_id
    await waitFor(() => expect(vi.mocked(api).updateCron).toHaveBeenCalledWith('j1', { folder_id: 'f1' }))

    // After move completes, the folder should be auto-expanded in localStorage
    await waitFor(() => {
      const storedAfter = localStorage.getItem('kc-cron-folders-collapsed')
      // Either null (empty set) or doesn't contain f1
      if (storedAfter) {
        expect(JSON.parse(storedAfter)).not.toContain('f1')
      }
    })
  })

  it('empty-state folder headers have rename and delete actions (#4)', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).cronFolders.mockResolvedValue([
      { id: 'f1', name: 'EmptyFolder', order: 1 },
    ])
    vi.mocked(api).crons.mockResolvedValue({ jobs: [] })

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('EmptyFolder')).toBeInTheDocument())

    // Folder actions menu button should be present even in zero-job state
    const menuBtn = screen.getByLabelText('Folder actions')
    expect(menuBtn).toBeInTheDocument()

    // Open menu
    fireEvent.keyDown(menuBtn, { key: 'Enter' })

    // Should show rename and delete options
    await waitFor(() => expect(screen.getByText('Rename')).toBeInTheDocument())
    expect(screen.getByText('Delete folder')).toBeInTheDocument()

    // Click rename -- should switch to inline edit (input replaces name span)
    fireEvent.click(screen.getByText('Rename'))
    await waitFor(() => {
      const input = screen.getByDisplayValue('EmptyFolder')
      expect(input).toBeInTheDocument()
      expect(input.tagName).toBe('INPUT')
    })

    // Pressing Escape cancels inline edit
    const input = screen.getByDisplayValue('EmptyFolder')
    fireEvent.keyDown(input, { key: 'Escape' })
    await waitFor(() => expect(screen.queryByDisplayValue('EmptyFolder')).not.toBeInTheDocument())
    expect(screen.getByText('EmptyFolder')).toBeInTheDocument()
  })

  it('empty-state folder inline rename commits on Enter', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).cronFolders.mockResolvedValue([
      { id: 'f1', name: 'OldName', order: 1 },
    ])
    vi.mocked(api).crons.mockResolvedValue({ jobs: [] })

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('OldName')).toBeInTheDocument())

    // Open folder actions menu and click Rename
    const menuBtn = screen.getByLabelText('Folder actions')
    fireEvent.keyDown(menuBtn, { key: 'Enter' })
    await waitFor(() => expect(screen.getByText('Rename')).toBeInTheDocument())
    fireEvent.click(screen.getByText('Rename'))

    // Inline input should appear with current name
    const input = await waitFor(() => {
      const el = screen.getByDisplayValue('OldName')
      expect(el).toBeInTheDocument()
      return el
    })

    // Type new name and press Enter
    fireEvent.change(input, { target: { value: 'NewName' } })
    fireEvent.keyDown(input, { key: 'Enter' })

    // Should call updateCronFolder
    await waitFor(() => expect(vi.mocked(api).updateCronFolder).toHaveBeenCalledWith('f1', { name: 'NewName' }))
  })

  it('empty-state folder delete requires confirm before calling API', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).cronFolders.mockResolvedValue([
      { id: 'f1', name: 'DeleteMe', order: 1 },
    ])
    vi.mocked(api).crons.mockResolvedValue({ jobs: [] })

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('DeleteMe')).toBeInTheDocument())

    // Open folder actions menu
    const menuBtn = screen.getByLabelText('Folder actions')
    fireEvent.keyDown(menuBtn, { key: 'Enter' })

    // Click delete
    await waitFor(() => expect(screen.getByText('Delete folder')).toBeInTheDocument())
    fireEvent.click(screen.getByText('Delete folder'))

    // Confirm row should appear (not immediately deleted)
    await waitFor(() => expect(screen.getByText(/Delete “DeleteMe”\? Jobs will be ungrouped\./)).toBeInTheDocument())
    expect(vi.mocked(api).deleteCronFolder).not.toHaveBeenCalled()

    // The stock transparent Btn has no edge on the confirm's danger tint until hovered.
    const confirmRow = within(screen.getByText(/Delete “DeleteMe”\?/).parentElement!)
    for (const name of ['Delete "DeleteMe"', 'Cancel']) {
      expect(confirmRow.getByRole('button', { name })).toHaveClass('bg-bg-elevated', 'border-border-strong')
      expect(confirmRow.getByRole('button', { name })).not.toHaveClass('bg-transparent')
      expect(confirmRow.getByRole('button', { name })).not.toHaveClass('border-border')
    }

    // Confirm the delete
    const confirmDeleteBtn = screen.getAllByRole('button').find(b => b.textContent === 'Delete "DeleteMe"' && b.className.includes('danger'))
    expect(confirmDeleteBtn).toBeTruthy()
    fireEvent.click(confirmDeleteBtn!)

    await waitFor(() => expect(vi.mocked(api).deleteCronFolder).toHaveBeenCalledWith('f1'))
  })

  it('empty-state folder delete renders API error under the folder chip', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).cronFolders.mockResolvedValue([
      { id: 'f1', name: 'ErrFolder', order: 1 },
    ])
    vi.mocked(api).crons.mockResolvedValue({ jobs: [] })
    vi.mocked(api).deleteCronFolder.mockRejectedValue(new Error('Folder in use'))

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('ErrFolder')).toBeInTheDocument())

    // Open menu and click delete
    const menuBtn = screen.getByLabelText('Folder actions')
    fireEvent.keyDown(menuBtn, { key: 'Enter' })
    await waitFor(() => expect(screen.getByText('Delete folder')).toBeInTheDocument())
    fireEvent.click(screen.getByText('Delete folder'))

    // Confirm
    await waitFor(() => expect(screen.getByText(/Delete “ErrFolder”\? Jobs will be ungrouped\./)).toBeInTheDocument())
    const confirmDeleteBtn = screen.getAllByRole('button').find(b => b.textContent === 'Delete "ErrFolder"' && b.className.includes('danger'))
    fireEvent.click(confirmDeleteBtn!)

    // Error should render
    await waitFor(() => expect(screen.getByText('Folder in use')).toBeInTheDocument())
  })

  it('batch move applies folder_id to all selected jobs', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).cronFolders.mockResolvedValue([{ id: 'f1', name: 'Target', order: 1 }])
    vi.mocked(api).crons.mockResolvedValue({
      jobs: [mkJob('j1', 'Job A'), mkJob('j2', 'Job B'), mkJob('j3', 'Job C')],
    })
    vi.mocked(api).updateCron.mockResolvedValue({})

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('Job A')).toBeInTheDocument())

    fireEvent.click(screen.getByLabelText('Select Job A'))
    fireEvent.click(screen.getByLabelText('Select Job B'))

    await openBatchMove()
    await pickFolder('Target')
    await waitFor(() => expect(vi.mocked(api).updateCron).toHaveBeenCalledWith('j1', { folder_id: 'f1' }))
    expect(vi.mocked(api).updateCron).toHaveBeenCalledWith('j2', { folder_id: 'f1' })
    expect(vi.mocked(api).updateCron).not.toHaveBeenCalledWith('j3', expect.anything())
  })

  it('CronJobMoveMenu with zero folders has no double separator', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).cronFolders.mockResolvedValue([])
    vi.mocked(api).crons.mockResolvedValue({
      jobs: [mkJob('j1', 'Some Job')],
    })

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('Some Job')).toBeInTheDocument())

    fireEvent.click(screen.getByRole('checkbox', { name: /Select Some Job/ }))
    const ungrouped = await openBatchMove()

    // With zero folders: exactly 1 separator (between Ungrouped and New folder).
    const submenu = ungrouped.closest('[role="menu"]')!
    expect(submenu.querySelectorAll('[role="separator"]').length).toBe(1)
  })

  it('batch-move error renders near batch toolbar', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).cronFolders.mockResolvedValue([{ id: 'f1', name: 'Target', order: 1 }])
    vi.mocked(api).crons.mockResolvedValue({
      jobs: [mkJob('j1', 'Job A'), mkJob('j2', 'Job B')],
    })
    // Make one move fail
    vi.mocked(api).updateCron.mockRejectedValueOnce(new Error('Move failed'))
    vi.mocked(api).updateCron.mockResolvedValueOnce({})

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('Job A')).toBeInTheDocument())

    // Select both jobs via their row checkboxes (not the select-all header)
    fireEvent.click(screen.getByLabelText('Select Job A'))
    fireEvent.click(screen.getByLabelText('Select Job B'))

    await openBatchMove()
    await pickFolder('Target')

    // Error should render near the toolbar, through the shared ErrorNotice
    // (role="alert"; the message no longer sits on a text-danger span of its own).
    await waitFor(() => {
      const errorEl = screen.getByTestId('schedule-batch-move-error')
      expect(errorEl).toHaveAttribute('role', 'alert')
      expect(errorEl).toHaveTextContent(/could not be moved/)
    })
  })

  it('clears the batch-move error once a retry of the failed jobs succeeds', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).cronFolders.mockResolvedValue([{ id: 'f1', name: 'Target', order: 1 }])
    vi.mocked(api).crons.mockResolvedValue({
      jobs: [mkJob('j1', 'Job A'), mkJob('j2', 'Job B')],
    })
    vi.mocked(api).updateCron.mockRejectedValueOnce(new Error('Move failed'))
    vi.mocked(api).updateCron.mockResolvedValue({})

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('Job A')).toBeInTheDocument())
    fireEvent.click(screen.getByLabelText('Select Job A'))
    fireEvent.click(screen.getByLabelText('Select Job B'))
    await openBatchMove()
    await pickFolder('Target')
    await screen.findByTestId('schedule-batch-move-error')

    // The failed job stays selected; moving it again works.
    await openBatchMove()
    await pickFolder('Target')
    await waitFor(() => expect(vi.mocked(api).updateCron).toHaveBeenCalledTimes(3))
    await waitFor(() => expect(screen.queryByTestId('schedule-batch-move-error')).toBeNull())
  })

  it('clears a single job move error once a retried move succeeds', async () => {
    const { api } = await import('../api/client')
    vi.mocked(api).cronFolders.mockResolvedValue([{ id: 'f1', name: 'Target', order: 1 }])
    vi.mocked(api).crons.mockResolvedValue({ jobs: [mkJob('j1', 'Moving Job')] })
    vi.mocked(api).updateCron.mockRejectedValueOnce(new Error('zz-move-refused'))
    vi.mocked(api).updateCron.mockResolvedValue({})
    const moveViaRow = async () => {
      fireEvent.keyDown(screen.getByLabelText('Actions'), { key: 'Enter' })
      fireEvent.keyDown(await screen.findByText('Move to folder'), { key: 'ArrowRight' })
      await pickFolder('Target')
    }

    renderWithProviders(<SchedulePage />)
    await waitFor(() => expect(screen.getByText('Moving Job')).toBeInTheDocument())
    await moveViaRow()
    expect(await screen.findByText(/zz-move-refused/)).toBeInTheDocument()
    await moveViaRow()
    await waitFor(() => expect(vi.mocked(api).updateCron).toHaveBeenCalledTimes(2))
    await waitFor(() => expect(screen.queryByText(/zz-move-refused/)).toBeNull())
  })
})
