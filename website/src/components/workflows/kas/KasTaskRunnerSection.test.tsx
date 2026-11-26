import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, screen, waitFor, within } from '@testing-library/react'

import { api } from '../../../api/client'
import { renderWithProviders } from '../../../test/helpers'
import { kasControls, kasRow } from '../../../test/kasFixtures'
import KasTaskRunnerSection from './KasTaskRunnerSection'
import { KAS_PROJECT_STORAGE_KEY } from './KasWorkflowsPanel'
import { getKasSelection, resetKasSelections } from './kasSelection'

const finished = (i: number) =>
  kasRow({
    workflowId: `done-${i}`,
    name: `Done ${i}`,
    slotKey: 'chat-1',
    status: 'completed',
    updatedAt: `2026-10-15T10:${String(i).padStart(2, '0')}:00Z`,
    controls: kasControls({ display: 'completed', primary: null, canStop: false, canDelete: true }),
  })

const paused = (i: number) =>
  kasRow({
    workflowId: `paused-${i}`,
    name: `Paused ${i}`,
    slotKey: 'chat-1',
    status: 'paused',
    controls: kasControls({ display: 'paused', primary: 'resume' }),
  })

beforeEach(() => {
  resetKasSelections()
  localStorage.setItem(KAS_PROJECT_STORAGE_KEY, '/p')
  vi.spyOn(api, 'workflowEngine').mockResolvedValue({ engine: 'kas', backend: 'kas', kas_backend: true, kas_workflows: true })
  vi.spyOn(api, 'kasRecipes').mockResolvedValue({ recipes: [] })
  vi.spyOn(api, 'kasState').mockResolvedValue({ runs: [], approvals: [], revision: 1, recipesRevision: 1 })
  vi.spyOn(api, 'kasRuns').mockResolvedValue({ runs: [], approvals: [], revision: 1 })
})

afterEach(() => {
  vi.restoreAllMocks()
  localStorage.clear()
})

describe('KasTaskRunnerSection runs', () => {
  it("lists the picked project's runs by status, with the five newest finished before Show more", async () => {
    // Given: a project whose history holds ten paused runs and eight finished ones, and a live run of another project
    vi.spyOn(api, 'kasRuns').mockResolvedValue({
      runs: [...Array.from({ length: 8 }, (_, i) => finished(i)), ...Array.from({ length: 10 }, (_, i) => paused(i))],
      approvals: [],
      revision: 1,
    })
    vi.spyOn(api, 'kasState').mockResolvedValue({
      runs: [kasRow({ workflowId: 'elsewhere', name: 'Elsewhere', slotKey: 'chat-2' })],
      approvals: [],
      revision: 1,
      recipesRevision: 1,
    })
    // When: the Task Runner's Workflows section lists them
    renderWithProviders(<KasTaskRunnerSection />)
    await waitFor(() => expect(screen.getAllByTestId('kas-run-section')).toHaveLength(2))
    // Then: Paused before Completed, each with its count, as one-line rows
    expect(api.kasRuns).toHaveBeenCalledWith('/p')
    expect(screen.getAllByTestId('kas-section-heading').map(el => el.textContent)).toEqual(['Paused (10)', 'Completed (8)'])
    expect(screen.queryByTestId('kas-run-card')).toBeNull()
    // and Completed shows its five newest, then Show more with the three it holds besides
    const completed = screen.getAllByTestId('kas-run-section')[1]
    expect(within(completed).getAllByTestId('kas-panel-row').map(r => r.getAttribute('data-workflow-id'))).toEqual(['done-7', 'done-6', 'done-5', 'done-4', 'done-3'])
    expect(within(completed).getByTestId('kas-show-more-count')).toHaveTextContent('3')
    // and the other project's run is not listed
    expect(screen.queryByText('Elsewhere')).toBeNull()
  })

  it('Show more lists every finished run and becomes a Show less pinned to the bottom of the page', async () => {
    // Given: a project with eight finished runs
    vi.spyOn(api, 'kasRuns').mockResolvedValue({ runs: Array.from({ length: 8 }, (_, i) => finished(i)), approvals: [], revision: 1 })
    renderWithProviders(<KasTaskRunnerSection />)
    const more = await screen.findByTestId('kas-show-more')
    // When: the person presses Show more
    fireEvent.click(more)
    // Then: all eight show, and Show less sticks to the page's bottom edge
    expect(screen.getAllByTestId('kas-panel-row')).toHaveLength(8)
    expect(more).toHaveTextContent('Show less')
    const row = screen.getByTestId('kas-show-more-row')
    expect(row).toHaveAttribute('data-pinned', 'true')
    expect(row.className.split(' ')).toEqual(expect.arrayContaining(['sticky', 'bottom-0']))
  })

  it("opens a run in its chat's Workflows tab", async () => {
    // Given: a project with one finished run its chat launched
    vi.spyOn(api, 'kasRuns').mockResolvedValue({ runs: [finished(1)], approvals: [], revision: 1 })
    const { store } = renderWithProviders(<KasTaskRunnerSection />)
    // When: the person clicks the run's row
    fireEvent.click(await screen.findByRole('button', { name: /open done 1/i }))
    // Then: the chat's side panel opens on its Workflows tab with that run selected
    expect(getKasSelection('chat-1')).toEqual({ workflowId: 'done-1' })
    expect(store.getState().chat.activityTab).toBe('workflows')
    expect(store.getState().chat.activityOpen).toBe(true)
  })

  it('draws a run no chat launched as plain text', async () => {
    // Given: a project run with no chat of this dashboard behind it
    vi.spyOn(api, 'kasRuns').mockResolvedValue({ runs: [{ ...finished(1), slotKey: null }], approvals: [], revision: 1 })
    renderWithProviders(<KasTaskRunnerSection />)
    // When: the section lists it
    const row = await screen.findByTestId('kas-panel-row')
    // Then: the line names the run and opens nothing
    expect(row).toHaveTextContent('Done 1')
    expect(within(row).queryByRole('button', { name: /open done 1/i })).toBeNull()
  })

  it('says so when the project has no runs', async () => {
    // Given: a project with no runs
    renderWithProviders(<KasTaskRunnerSection />)
    // When / Then: the section shows the empty line
    expect(await screen.findByTestId('kas-runs-empty')).toBeInTheDocument()
    expect(screen.queryByTestId('kas-run-section')).toBeNull()
  })
})
