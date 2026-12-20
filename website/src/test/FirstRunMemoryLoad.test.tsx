/**
 * First run's "Load memory from another Crew instance": the list, the pick, the
 * confirm step, progress, the outcome, and every state in which nothing loads.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'

import { renderWithProviders } from './helpers'
import FirstRunMemoryLoad from '../components/FirstRunMemoryLoad'
import { api } from '../api/client'
import { ApiError } from '../api/apiError'
import type { MemoryCloudRestoreList } from '../api/client/memory'

const NOW = Date.UTC(2026, 11, 18, 12, 0, 0)
const LAPTOP = 'a'.repeat(32)
const DESKTOP = 'b'.repeat(32)
const TWIN = 'c'.repeat(32)

function listOf(patch: Partial<Pick<MemoryCloudRestoreList, 'instances' | 'reason' | 'loaded' | 'interrupted'>> = {}): MemoryCloudRestoreList {
  return {
    instances: [
      { id: LAPTOP, name: 'Old laptop', synced_at: NOW / 1000 - 2 * 3600 },
      { id: DESKTOP, name: 'Desktop', synced_at: null },
    ],
    reason: '',
    loaded: null,
    interrupted: '',
    ...patch,
  }
}

const staged = (count: number) => ({
  ok: true, loaded: count, crewmates_added: 0,
  status: 'restart_required' as const, instanceId: LAPTOP, importedRecords: count,
})
const receipt = (status: 'restart_required' | 'completed', importedRecords: number): MemoryCloudRestoreList => ({
  ...listOf({ instances: [] }), status, instanceId: LAPTOP, importedRecords,
})

const refusal = (status: number, code: string) =>
  new ApiError(status, 'fixed gateway wording', JSON.stringify({ error: 'fixed gateway wording', code }))

const open = () => fireEvent.click(screen.getByRole('button', { name: 'Load memory from another Crew instance' }))

beforeEach(() => {
  vi.setSystemTime(NOW)
  vi.spyOn(api, 'memoryCloudRestoreInstances').mockResolvedValue(listOf())
  vi.spyOn(api, 'memoryCloudRestore').mockResolvedValue(staged(7))
})
afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
})

describe('the first-run memory load', () => {
  it('reads status on mount without selecting or importing a source', async () => {
    renderWithProviders(<FirstRunMemoryLoad />)
    expect(screen.getByRole('button', { name: 'Load memory from another Crew instance' })).toBeInTheDocument()
    await waitFor(() => expect(api.memoryCloudRestoreInstances).toHaveBeenCalledTimes(1))
    expect(api.memoryCloudRestore).not.toHaveBeenCalled()
  })

  it('lists each instance with its name and last sync, and marks repeated names apart', async () => {
    vi.spyOn(api, 'memoryCloudRestoreInstances').mockResolvedValue(listOf({
      instances: [
        { id: LAPTOP, name: 'Old laptop', synced_at: NOW / 1000 - 2 * 3600 },
        { id: TWIN, name: 'Old laptop', synced_at: NOW / 1000 - 3 * 86400 },
        { id: DESKTOP, name: '', synced_at: null },
      ],
    }))
    renderWithProviders(<FirstRunMemoryLoad />)
    open()
    expect(screen.getByText('Looking for your Crew instances…')).toBeInTheDocument()
    const group = await screen.findByRole('radiogroup', { name: 'Crew instance to load memory from' })
    const rows = within(group).getAllByRole('radio')
    expect(rows).toHaveLength(3)
    expect(rows[0]).toHaveTextContent('Old laptop · aaaaaaaa')
    expect(rows[0]).toHaveTextContent('Last synced 2 hours ago')
    expect(rows[1]).toHaveTextContent('Old laptop · cccccccc')
    expect(rows[1]).toHaveTextContent('Last synced 3 days ago')
    expect(rows[2]).toHaveTextContent('Unnamed instance')
    expect(rows[2]).toHaveTextContent('Not synced yet')
    // Nothing is chosen for the owner.
    expect(rows.every(row => row.getAttribute('aria-checked') === 'false')).toBe(true)
    expect(screen.getByRole('button', { name: 'Load memory' })).toBeDisabled()
  })

  it('stages the picked instance only after confirmation and gives the manual restart instruction', async () => {
    let finish: (value: ReturnType<typeof staged>) => void = () => {}
    vi.spyOn(api, 'memoryCloudRestore').mockReturnValue(new Promise(resolve => { finish = resolve }))
    renderWithProviders(<FirstRunMemoryLoad />)
    open()
    fireEvent.click(await screen.findByRole('radio', { name: /Old laptop/ }))
    expect(screen.getByRole('radio', { name: /Old laptop/ })).toHaveAttribute('aria-checked', 'true')

    fireEvent.click(screen.getByRole('button', { name: 'Load memory' }))
    const confirm = screen.getByTestId('memory-load-confirm')
    expect(confirm).toHaveTextContent('Load the memory of “Old laptop” into this Crew? It is copied once. The two stay separate afterwards.')
    expect(confirm).toHaveTextContent('after you restart this Crew')
    expect(api.memoryCloudRestore).not.toHaveBeenCalled()

    // Cancel goes back to the list with nothing sent.
    fireEvent.click(within(confirm).getByRole('button', { name: 'Cancel' }))
    expect(screen.queryByTestId('memory-load-confirm')).toBeNull()
    expect(api.memoryCloudRestore).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole('button', { name: 'Load memory' }))
    fireEvent.click(within(screen.getByTestId('memory-load-confirm')).getByRole('button', { name: 'Load memory' }))
    expect(await screen.findByTestId('memory-load-running')).toHaveTextContent('Loading memory…')
    expect(api.memoryCloudRestore).toHaveBeenCalledExactlyOnceWith(LAPTOP)
    expect(screen.queryByRole('radiogroup')).toBeNull()

    finish(staged(1234))
    await screen.findByRole('heading', { name: 'Restart required' })
    expect(screen.getByTestId('memory-load')).toHaveTextContent('Records ready to import: 1,234')
    expect(screen.getByTestId('memory-load')).toHaveTextContent('kirocrew restart --when-idle')
    expect(screen.queryByRole('heading', { name: 'Import complete' })).toBeNull()
    expect(screen.queryByRole('button', { name: 'Load memory' })).toBeNull()
  })

  it('recovers pending on mount, survives restart downtime, then stops polling on completion', async () => {
    vi.useFakeTimers()
    vi.setSystemTime(NOW)
    // Legacy fields, even a nonzero loaded count, cannot override the explicit status.
    vi.spyOn(api, 'memoryCloudRestoreInstances')
      .mockResolvedValueOnce({ ...receipt('restart_required', 17), loaded: { count: 99, loaded_at: null } })
      .mockRejectedValueOnce(new TypeError('Gateway restarting'))
      .mockResolvedValue(receipt('completed', 17))
    renderWithProviders(<FirstRunMemoryLoad />)
    const tick = async (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })
    await tick(10)
    expect(screen.getByRole('heading', { name: 'Restart required' })).toBeInTheDocument()
    expect(screen.getByTestId('memory-load')).toHaveTextContent('Records ready to import: 17')
    await tick(3000)
    expect(api.memoryCloudRestoreInstances).toHaveBeenCalledTimes(2)
    expect(screen.getByRole('heading', { name: 'Restart required' })).toBeInTheDocument()
    expect(screen.queryByRole('radiogroup')).toBeNull()
    await tick(3000)
    expect(screen.getByRole('heading', { name: 'Import complete' })).toBeInTheDocument()
    expect(screen.getByTestId('memory-load')).toHaveTextContent('Records imported: 17')
    await tick(12000)
    expect(api.memoryCloudRestoreInstances).toHaveBeenCalledTimes(3)
    expect(api.memoryCloudRestore).not.toHaveBeenCalled()
  })

  it.each(['in_progress', 'cloud_unavailable'])('shows restart recovery on mount after a %s boot refusal', async reason => {
    vi.spyOn(api, 'memoryCloudRestoreInstances').mockResolvedValue({
      ...listOf({ instances: [], reason }), status: 'activation_failed', instanceId: LAPTOP, importedRecords: 17,
    })
    renderWithProviders(<FirstRunMemoryLoad />)
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('Your original memory is unchanged')
    expect(alert).toHaveTextContent('kirocrew restart --when-idle')
    expect(alert).toHaveTextContent('reload this page')
    expect(screen.queryByText(/Records imported|Records ready to import/)).toBeNull()
    expect(screen.queryByTestId('memory-load-open')).toBeNull()
    expect(api.memoryCloudRestore).not.toHaveBeenCalled()
  })

  it('stops polling on stale refusal and lets the owner explicitly re-select before staging again', async () => {
    vi.useFakeTimers()
    vi.setSystemTime(NOW)
    vi.spyOn(api, 'memoryCloudRestoreInstances')
      .mockResolvedValueOnce(listOf())
      .mockResolvedValue({ ...listOf({ reason: 'source_changed' }), status: 'activation_failed', instanceId: LAPTOP, importedRecords: 7 })
    renderWithProviders(<FirstRunMemoryLoad />)
    const tick = async (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })
    await tick(10)
    open()
    fireEvent.click(screen.getByRole('radio', { name: /Old laptop/ }))
    fireEvent.click(screen.getByRole('button', { name: 'Load memory' }))
    fireEvent.click(within(screen.getByTestId('memory-load-confirm')).getByRole('button', { name: 'Load memory' }))
    await tick(10)
    expect(screen.getByRole('heading', { name: 'Restart required' })).toBeInTheDocument()
    await tick(3000)
    expect(screen.getByRole('alert')).toHaveTextContent('Your original memory is unchanged')
    expect(screen.getByRole('alert')).toHaveTextContent('Reload this page and select a source again')
    expect(screen.queryByText(/kirocrew restart|Import complete|Records imported/)).toBeNull()
    expect(screen.getByRole('button', { name: 'Load memory' })).toBeDisabled()
    expect(screen.queryByTestId('memory-load-confirm')).toBeNull()
    await tick(12000)
    expect(api.memoryCloudRestoreInstances).toHaveBeenCalledTimes(2)
    expect(api.memoryCloudRestore).toHaveBeenCalledExactlyOnceWith(LAPTOP)
    fireEvent.click(screen.getByRole('radio', { name: /Desktop/ }))
    fireEvent.click(screen.getByRole('button', { name: 'Load memory' }))
    expect(screen.getByTestId('memory-load-confirm')).toHaveTextContent('Desktop')
    expect(api.memoryCloudRestore).toHaveBeenCalledTimes(1)
  })

  it('explains how to reload after a hard boot refusal even without a selectable source', async () => {
    vi.spyOn(api, 'memoryCloudRestoreInstances').mockResolvedValue({
      ...listOf({ instances: [], reason: 'not_empty' }), status: 'activation_failed', instanceId: LAPTOP, importedRecords: 0,
    })
    renderWithProviders(<FirstRunMemoryLoad />)
    expect(await screen.findByRole('alert')).toHaveTextContent('Reload this page and select a source again')
    expect(screen.queryByRole('button', { name: 'Load memory' })).toBeNull()
    expect(api.memoryCloudRestore).not.toHaveBeenCalled()
  })

  it('shows the durable completion receipt on a fresh page without opening the picker', async () => {
    vi.spyOn(api, 'memoryCloudRestoreInstances').mockResolvedValue(receipt('completed', 0))
    renderWithProviders(<FirstRunMemoryLoad />)
    await screen.findByRole('heading', { name: 'Import complete' })
    expect(screen.getByTestId('memory-load')).toHaveTextContent('Records imported: 0')
    expect(screen.queryByTestId('memory-load-open')).toBeNull()
    expect(api.memoryCloudRestore).not.toHaveBeenCalled()
  })

  it.each([
    ['not_signed_in', 'Sign in to Kiro to load memory from another Crew instance.'],
    ['no_instances', 'No other Crew instance has synced memory to this Kiro account.'],
    ['not_empty', 'This Crew already holds memory, so nothing can be loaded into it.'],
    ['already_loaded', 'Memory was already loaded into this Crew.'],
    ['shared_crew', 'A Shared Crew can’t load one person’s memory.'],
    ['provider_managed', 'A memory provider replaces this Crew’s memory, so nothing can be loaded.'],
    ['migration_running', 'Crew is still getting its memory ready. Try again in a moment.'],
    ['sync_pending', 'Crew is still getting its memory ready. Try again in a moment.'],
    ['unsupported', 'Memory can’t be loaded into this Crew right now.'],
    ['a_code_this_page_does_not_know', 'Memory can’t be loaded into this Crew right now.'],
  ])('says why there is nothing to pick: %s', async (reason, sentence) => {
    vi.spyOn(api, 'memoryCloudRestoreInstances').mockResolvedValue(listOf({ instances: [], reason }))
    renderWithProviders(<FirstRunMemoryLoad />)
    open()
    expect(await screen.findByTestId('memory-load-reason')).toHaveTextContent(sentence)
    expect(screen.queryByRole('radiogroup')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Load memory' })).toBeNull()
  })

  it('offers the list again for a load that stopped partway, and says how to finish it', async () => {
    vi.spyOn(api, 'memoryCloudRestoreInstances').mockResolvedValue(listOf({ interrupted: LAPTOP }))
    renderWithProviders(<FirstRunMemoryLoad />)
    open()
    expect(await screen.findByTestId('memory-load-reason')).toHaveTextContent(
      'An earlier load stopped partway. Load the same instance again to finish it.',
    )
    expect(screen.getAllByRole('radio')).toHaveLength(2)
  })

  it.each([
    [409, 'not_empty', 'This Crew already holds memory, so nothing can be loaded into it.'],
    [409, 'already_loaded', 'Memory was already loaded into this Crew.'],
    [409, 'sign_in_changed', 'Sign in to Kiro to load memory from another Crew instance.'],
    [409, 'in_progress', 'Crew is still getting its memory ready. Try again in a moment.'],
    [409, 'crewmate_conflict', 'Memory can’t be loaded into this Crew right now.'],
    [500, 'interrupted', 'An earlier load stopped partway. Load the same instance again to finish it.'],
    [409, 'source_changed', 'That instance changed while loading. Nothing was loaded. Try again in a few minutes.'],
    [409, 'snapshot_expired', 'That instance changed while loading. Nothing was loaded. Try again in a few minutes.'],
    [502, 'cloud_unavailable', 'Kiro couldn’t be reached. Nothing was loaded.'],
    [422, 'invalid_snapshot', 'That instance’s memory can’t be read. Nothing was loaded.'],
    [409, 'account_unverified', 'That instance couldn’t be verified as yours. Nothing was loaded.'],
    [500, 'failed', 'The load didn’t finish. Nothing was loaded.'],
  ])('reports a load the gateway answered %i %s in its own fixed words', async (status, code, sentence) => {
    vi.spyOn(api, 'memoryCloudRestore').mockRejectedValue(refusal(status, code))
    renderWithProviders(<FirstRunMemoryLoad />)
    open()
    fireEvent.click(await screen.findByRole('radio', { name: /Old laptop/ }))
    fireEvent.click(screen.getByRole('button', { name: 'Load memory' }))
    fireEvent.click(within(screen.getByTestId('memory-load-confirm')).getByRole('button', { name: 'Load memory' }))
    expect(await screen.findByRole('alert')).toHaveTextContent(sentence)
    // The gateway's own sentence is never shown: the page words every code itself.
    expect(screen.queryByText(/fixed gateway wording/)).toBeNull()
    expect(screen.queryByRole('heading', { name: 'Import complete' })).toBeNull()
    // The owner can pick again.
    expect(screen.getAllByRole('radio')).toHaveLength(2)
  })

  it('reports a list that could not be read and reads it again on request', async () => {
    vi.spyOn(api, 'memoryCloudRestoreInstances').mockRejectedValueOnce(refusal(502, 'cloud_unavailable'))
    renderWithProviders(<FirstRunMemoryLoad />)
    open()
    expect(await screen.findByRole('alert')).toHaveTextContent('Kiro couldn’t be reached. Nothing was loaded.')
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }))
    await screen.findByRole('radiogroup', { name: 'Crew instance to load memory from' })
    await waitFor(() => expect(api.memoryCloudRestoreInstances).toHaveBeenCalledTimes(2))
  })
})
