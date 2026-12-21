/**
 * First run's "Load memory from another Crew instance": the list, the pick, the
 * confirm step, progress, the outcome, and every state in which nothing loads.
 * The gateway's answer drives each of them: how the page comes back from a reason
 * (`retry`), whether the terminal command is an option (`terminal_restore`), and
 * whether a refused activation kept its stage (`stage_kept`). The answer holds three
 * separate things, each drawn on its own: the list's reason (a result, a refusal or
 * a failed lookup), the retry, and the outcome of the last activation.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react'

import { renderWithProviders } from './helpers'
import FirstRunMemoryLoad, { listReasonKind, listReasonOf } from '../components/FirstRunMemoryLoad'
import { api } from '../api/client'
import { ApiError } from '../api/apiError'
import type { MemoryCloudRestoreList } from '../api/client/memory'

const NOW = Date.UTC(2026, 11, 18, 12, 0, 0)
const LAPTOP = 'a'.repeat(32)
const DESKTOP = 'b'.repeat(32)
const TWIN = 'c'.repeat(32)

type ListFields = 'instances' | 'reason' | 'retry' | 'can_restore' | 'terminal_restore' | 'loaded' | 'interrupted'

function listOf(patch: Partial<Pick<MemoryCloudRestoreList, ListFields>> = {}): MemoryCloudRestoreList {
  return {
    instances: [
      { id: LAPTOP, name: 'Old laptop', synced_at: NOW / 1000 - 2 * 3600 },
      { id: DESKTOP, name: 'Desktop', synced_at: null },
    ],
    reason: '',
    retry: '',
    can_restore: true,
    terminal_restore: true,
    loaded: null,
    interrupted: '',
    ...patch,
  }
}

/** A start that refused the staged load: the gateway says whether the stage is still there. */
const refusedStart = (reason: string, stage_kept: boolean, patch: Parameters<typeof listOf>[0] = {}): MemoryCloudRestoreList => ({
  ...listOf({ reason, ...patch }), status: 'activation_failed', stage_kept, instanceId: LAPTOP, importedRecords: 17,
})

const RESTORE_COMMAND = 'kirocrew setup --restore-memory NEW_HOME_NAME'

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

  it.each(['in_progress', 'sync_pending', 'unavailable'])('asks for another restart when a start refused with %s and kept the stage', async reason => {
    vi.spyOn(api, 'memoryCloudRestoreInstances').mockResolvedValue(refusedStart(reason, true, { instances: [] }))
    renderWithProviders(<FirstRunMemoryLoad />)
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('Run kirocrew restart --when-idle again in the same Crew home to finish loading the staged memory.')
    expect(screen.queryByText(/Records imported|Records ready to import/)).toBeNull()
    expect(screen.queryByTestId('memory-load-open')).toBeNull()
    expect(api.memoryCloudRestore).not.toHaveBeenCalled()
  })

  it('believes the gateway, not the reason, about whether the stage was kept', async () => {
    // A reason this page has never heard of, with the stage kept: still a restart.
    vi.spyOn(api, 'memoryCloudRestoreInstances').mockResolvedValue(refusedStart('a_new_reason', true, { instances: [] }))
    renderWithProviders(<FirstRunMemoryLoad />)
    expect(await screen.findByRole('alert')).toHaveTextContent('kirocrew restart --when-idle')
  })

  it('stops polling on stale refusal and lets the owner explicitly re-select before staging again', async () => {
    vi.useFakeTimers()
    vi.setSystemTime(NOW)
    vi.spyOn(api, 'memoryCloudRestoreInstances')
      .mockResolvedValueOnce(listOf())
      .mockResolvedValue(refusedStart('stage_expired', false))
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
    expect(screen.getByRole('alert')).toHaveTextContent('Choose an instance again: the staged memory was discarded without being loaded.')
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

  it('says the stage was discarded after a hard boot refusal even without a selectable source', async () => {
    vi.spyOn(api, 'memoryCloudRestoreInstances').mockResolvedValue(refusedStart('not_empty', false, { instances: [] }))
    renderWithProviders(<FirstRunMemoryLoad />)
    expect(await screen.findByRole('alert')).toHaveTextContent('Choose an instance again')
    expect(screen.queryByText(/kirocrew restart/)).toBeNull()
    expect(screen.queryByRole('button', { name: 'Load memory' })).toBeNull()
    expect(api.memoryCloudRestore).not.toHaveBeenCalled()
  })

  it.each([
    // `reason` stays the list's: the gateway names the activation's code apart.
    ['names the activation’s code apart', { activation_reason: 'sign_in_changed' }, 'not_signed_in', 'Sign in to Kiro to load memory from another Crew instance.'],
    // `reason` is the activation's code, so the list's reason is not in the answer.
    ['writes the activation’s code over the list’s reason', {}, 'sign_in_changed', null],
  ])('shows a discarded stage with why nothing can be picked and the retry, on a gateway that %s', async (_case, named, reason, sentence) => {
    vi.spyOn(api, 'memoryCloudRestoreInstances')
      .mockResolvedValueOnce({ ...refusedStart(reason, false, { instances: [], retry: 'ask' }), ...named })
      .mockResolvedValue({ ...refusedStart(named.activation_reason ? '' : reason, false), ...named })
    renderWithProviders(<FirstRunMemoryLoad />)

    // Without a press on the entry point: the retry is the owner's next step.
    expect(await screen.findByRole('alert')).toHaveTextContent('Choose an instance again: the staged memory was discarded without being loaded.')
    if (sentence) expect(screen.getByTestId('memory-load-reason')).toHaveTextContent(sentence)
    else expect(screen.queryByTestId('memory-load-reason')).toBeNull()
    expect(screen.queryByText(/kirocrew restart/)).toBeNull()

    fireEvent.click(screen.getByRole('button', { name: 'Try again' }))

    // The notice is the activation's, so it stays above the list the retry found.
    expect(await screen.findAllByRole('radio')).toHaveLength(2)
    expect(screen.getByRole('alert')).toHaveTextContent('Choose an instance again')
    expect(api.memoryCloudRestoreInstances).toHaveBeenCalledTimes(2)
    expect(api.memoryCloudRestore).not.toHaveBeenCalled()
  })

  it('shows a discarded stage and a failed lookup as two notices, with the retry', async () => {
    vi.spyOn(api, 'memoryCloudRestoreInstances').mockResolvedValue({
      ...refusedStart('cloud_unavailable', false, { instances: [], retry: 'ask' }), activation_reason: 'stage_expired',
    })
    renderWithProviders(<FirstRunMemoryLoad />)

    await waitFor(() => expect(screen.getAllByRole('alert')).toHaveLength(2))
    const [activation, lookup] = screen.getAllByRole('alert')
    expect(activation).toHaveTextContent('Choose an instance again: the staged memory was discarded without being loaded.')
    expect(lookup).toHaveTextContent('Try again: Kiro couldn’t be reached.')
    expect(screen.queryByTestId('memory-load-reason')).toBeNull()
    expect(screen.getByRole('button', { name: 'Try again' })).toBeInTheDocument()
  })

  it('says a discarded stage’s list is still being prepared when the gateway asks again by itself', async () => {
    vi.spyOn(api, 'memoryCloudRestoreInstances').mockResolvedValue(refusedStart('stage_expired', false, { instances: [], retry: 'auto' }))
    renderWithProviders(<FirstRunMemoryLoad />)

    expect(await screen.findByRole('alert')).toHaveTextContent('Choose an instance again')
    expect(screen.getByTestId('memory-load-reason')).toHaveTextContent('Crew is still getting its memory ready. Try again in a moment.')
    expect(screen.getByTestId('memory-load-reason')).toHaveAttribute('role', 'status')
    expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull()
  })

  it('reads the list’s reason apart from the activation’s', () => {
    expect(listReasonOf(listOf({ instances: [], reason: 'no_instances' }))).toBe('no_instances')
    expect(listReasonOf(receipt('completed', 3))).toBe('')
    expect(listReasonOf(refusedStart('stage_expired', false))).toBeNull()
    expect(listReasonOf({ ...refusedStart('no_instances', false), activation_reason: 'stage_expired' })).toBe('no_instances')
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
    ['not_empty', 'This Crew already holds memory.'],
    ['already_loaded', 'Memory was already loaded into this Crew.'],
    ['shared_crew', 'A Shared Crew can’t load one person’s memory.'],
    ['provider_managed', 'A memory provider replaces this Crew’s memory.'],
    ['sync_off', 'Turn on memory sync with the Kiro account in Settings → Memory to load memory.'],
    ['sync_forbidden', 'Your administrator’s security policy doesn’t allow memory sync with the Kiro account.'],
    ['sync_disabled', 'Turn on memory sync for your Kiro account to load memory.'],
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

  const GENERAL = 'Memory can’t be loaded into this Crew right now.'
  const BUSY = 'Crew is still getting its memory ready. Try again in a moment.'
  // Every reason the list route answers with: the load's own codes, and the codes
  // a failed lookup at Kiro is answered as. `retry` is what the gateway sends with each.
  it.each<[string, '' | 'auto' | 'ask', 'result' | 'refusal' | 'failure', string]>([
    ['no_instances', 'ask', 'result', 'No other Crew instance has synced memory to this Kiro account.'],
    ['unsupported', '', 'refusal', GENERAL],
    ['shared_crew', '', 'refusal', 'A Shared Crew can’t load one person’s memory.'],
    ['provider_managed', '', 'refusal', 'A memory provider replaces this Crew’s memory.'],
    ['already_loaded', '', 'refusal', 'Memory was already loaded into this Crew.'],
    ['not_empty', '', 'refusal', 'This Crew already holds memory.'],
    ['crewmate_conflict', '', 'refusal', GENERAL],
    ['interrupted', '', 'refusal', 'An earlier load stopped partway. Load the same instance again to finish it.'],
    ['sync_forbidden', '', 'refusal', 'Your administrator’s security policy doesn’t allow memory sync with the Kiro account.'],
    ['not_signed_in', 'ask', 'refusal', 'Sign in to Kiro to load memory from another Crew instance.'],
    ['sign_in_changed', 'ask', 'refusal', 'Sign in to Kiro to load memory from another Crew instance.'],
    ['sync_off', 'ask', 'refusal', 'Turn on memory sync with the Kiro account in Settings → Memory to load memory.'],
    ['sync_disabled', 'ask', 'refusal', 'Turn on memory sync for your Kiro account to load memory.'],
    ['region_unsupported', 'ask', 'refusal', GENERAL],
    ['migration_running', 'auto', 'refusal', BUSY],
    ['sync_pending', 'auto', 'refusal', BUSY],
    ['in_progress', 'auto', 'refusal', BUSY],
    ['unavailable', 'ask', 'failure', GENERAL],
    ['cloud_unavailable', 'ask', 'failure', 'Try again: Kiro couldn’t be reached.'],
    ['account_unverified', 'ask', 'failure', GENERAL],
    ['forbidden', 'ask', 'failure', GENERAL],
    ['snapshot_expired', 'ask', 'failure', GENERAL],
    ['source_changed', 'ask', 'failure', GENERAL],
    ['not_found', 'ask', 'failure', GENERAL],
    ['a_code_this_page_does_not_know', 'ask', 'refusal', GENERAL],
  ])('draws the list reason %s (retry %j) as a %s', async (reason, retry, kind, sentence) => {
    vi.spyOn(api, 'memoryCloudRestoreInstances').mockResolvedValue(listOf({ instances: [], reason, retry }))
    renderWithProviders(<FirstRunMemoryLoad />)
    open()

    expect(listReasonKind(reason)).toBe(kind)
    if (kind === 'failure') {
      // A lookup that failed is an error with a retry, never the sentence for an empty list.
      expect(await screen.findByRole('alert')).toHaveTextContent(sentence)
      expect(screen.queryByTestId('memory-load-reason')).toBeNull()
      expect(screen.getByRole('button', { name: 'Try again' })).toBeInTheDocument()
    } else {
      const line = await screen.findByTestId('memory-load-reason')
      expect(line).toHaveTextContent(sentence)
      expect(line.getAttribute('role')).toBe(retry === 'auto' ? 'status' : null)
      expect(screen.queryByRole('alert')).toBeNull()
      expect(screen.queryAllByRole('button', { name: 'Try again' })).toHaveLength(retry === 'ask' ? 1 : 0)
    }
    expect(screen.queryByRole('radiogroup')).toBeNull()
  })

  it('reports a lookup the gateway answered with a failure code and reads the list again on request', async () => {
    vi.spyOn(api, 'memoryCloudRestoreInstances')
      .mockResolvedValueOnce(listOf({ instances: [], reason: 'cloud_unavailable', retry: 'ask' }))
      .mockResolvedValue(listOf())
    renderWithProviders(<FirstRunMemoryLoad />)
    open()

    expect(await screen.findByRole('alert')).toHaveTextContent('Try again: Kiro couldn’t be reached.')
    expect(screen.queryByText('No other Crew instance has synced memory to this Kiro account.')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }))

    expect(await screen.findAllByRole('radio')).toHaveLength(2)
    expect(screen.queryByRole('alert')).toBeNull()
    expect(api.memoryCloudRestoreInstances).toHaveBeenCalledTimes(2)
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
    [409, 'not_empty', 'This Crew already holds memory.'],
    [409, 'sync_off', 'Turn on memory sync with the Kiro account in Settings → Memory to load memory.'],
    [403, 'sync_forbidden', 'Your administrator’s security policy doesn’t allow memory sync with the Kiro account.'],
    [409, 'already_loaded', 'Memory was already loaded into this Crew.'],
    [409, 'sign_in_changed', 'Sign in to Kiro to load memory from another Crew instance.'],
    [409, 'in_progress', 'Crew is still getting its memory ready. Try again in a moment.'],
    [409, 'crewmate_conflict', 'Memory can’t be loaded into this Crew right now.'],
    [500, 'interrupted', 'An earlier load stopped partway. Load the same instance again to finish it.'],
    [409, 'source_changed', 'Try again in a few minutes: that instance changed while loading.'],
    [409, 'snapshot_expired', 'Try again in a few minutes: that instance changed while loading.'],
    [502, 'cloud_unavailable', 'Try again: Kiro couldn’t be reached.'],
    [422, 'invalid_snapshot', 'Choose another instance: this one’s memory can’t be read.'],
    [409, 'account_unverified', 'That instance couldn’t be verified as yours.'],
    [500, 'failed', 'Try loading again.'],
  ])('reports a load the gateway answered %i %s in its own fixed words', async (status, code, sentence) => {
    vi.spyOn(api, 'memoryCloudRestore').mockRejectedValue(refusal(status, code))
    renderWithProviders(<FirstRunMemoryLoad />)
    open()
    fireEvent.click(await screen.findByRole('radio', { name: /Old laptop/ }))
    fireEvent.click(screen.getByRole('button', { name: 'Load memory' }))
    fireEvent.click(within(screen.getByTestId('memory-load-confirm')).getByRole('button', { name: 'Load memory' }))
    expect(await screen.findByRole('alert')).toHaveTextContent(sentence)
    // The picker is back on screen: the line does not repeat that nothing was loaded.
    expect(screen.getByRole('alert')).not.toHaveTextContent('Nothing was loaded')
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
    expect(await screen.findByRole('alert')).toHaveTextContent('Try again: Kiro couldn’t be reached.')
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }))
    await screen.findByRole('radiogroup', { name: 'Crew instance to load memory from' })
    await waitFor(() => expect(api.memoryCloudRestoreInstances).toHaveBeenCalledTimes(2))
  })

  it.each(['migration_running', 'sync_pending', 'in_progress'])('keeps asking while the gateway says %s clears by itself, then shows the list', async reason => {
    vi.useFakeTimers()
    vi.setSystemTime(NOW)
    vi.spyOn(api, 'memoryCloudRestoreInstances')
      .mockResolvedValueOnce(listOf({ instances: [], reason, retry: 'auto' }))
      .mockResolvedValueOnce(listOf({ instances: [], reason, retry: 'auto' }))
      .mockResolvedValue(listOf())
    renderWithProviders(<FirstRunMemoryLoad />)
    const tick = async (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })
    await tick(10)
    open()
    expect(screen.getByRole('status')).toHaveTextContent('Crew is still getting its memory ready.')
    // The page asks again on its own: there is nothing for the owner to press.
    expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull()
    await tick(3000)
    expect(api.memoryCloudRestoreInstances).toHaveBeenCalledTimes(2)
    expect(screen.queryByRole('radiogroup')).toBeNull()
    await tick(3000)
    expect(screen.getAllByRole('radio')).toHaveLength(2)
    expect(screen.queryByTestId('memory-load-reason')).toBeNull()
    // An answer that is not changing is not asked for again.
    await tick(12000)
    expect(api.memoryCloudRestoreInstances).toHaveBeenCalledTimes(3)
  })

  it.each(['not_signed_in', 'no_instances', 'sync_off'])('offers a retry for %s, which the owner can change elsewhere, and reads the list again', async reason => {
    vi.spyOn(api, 'memoryCloudRestoreInstances')
      .mockResolvedValueOnce(listOf({ instances: [], reason, retry: 'ask' }))
      .mockResolvedValue(listOf())
    renderWithProviders(<FirstRunMemoryLoad />)
    open()
    await screen.findByTestId('memory-load-reason')
    expect(api.memoryCloudRestoreInstances).toHaveBeenCalledTimes(1)
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }))
    expect(await screen.findAllByRole('radio')).toHaveLength(2)
    expect(api.memoryCloudRestoreInstances).toHaveBeenCalledTimes(2)
  })

  it.each(['not_empty', 'already_loaded', 'shared_crew', 'provider_managed', 'sync_forbidden'])('offers no retry for %s, which nothing on this page changes', async reason => {
    vi.spyOn(api, 'memoryCloudRestoreInstances').mockResolvedValue(listOf({ instances: [], reason, retry: '' }))
    renderWithProviders(<FirstRunMemoryLoad />)
    open()
    await screen.findByTestId('memory-load-reason')
    expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull()
    expect(screen.getByTestId('memory-load-reason')).not.toHaveAttribute('role')
  })

  it('names the terminal command on one line, beside the entry point and beside the list', async () => {
    renderWithProviders(<FirstRunMemoryLoad />)
    const command = await screen.findByText(RESTORE_COMMAND, { selector: 'code' })
    expect(command.closest('button, a, form')).toBeNull()
    expect(screen.getByTestId('memory-load-terminal')).toHaveTextContent(`Or run ${RESTORE_COMMAND} in a terminal to load into a new home.`)
    open()
    await screen.findByRole('radiogroup')
    expect(screen.getByTestId('memory-load-terminal')).toHaveTextContent(RESTORE_COMMAND)
  })

  it('offers neither its own load nor the terminal command on a host that cannot restore', async () => {
    vi.spyOn(api, 'memoryCloudRestoreInstances').mockResolvedValue(
      listOf({ instances: [], reason: 'unsupported', retry: '', can_restore: false, terminal_restore: false }),
    )
    renderWithProviders(<FirstRunMemoryLoad />)
    await waitFor(() => expect(api.memoryCloudRestoreInstances).toHaveBeenCalledTimes(1))
    expect(screen.queryByText(RESTORE_COMMAND)).toBeNull()
    open()
    expect(await screen.findByTestId('memory-load-reason')).toHaveTextContent('Loading memory needs Linux or macOS.')
    expect(screen.queryByText(RESTORE_COMMAND)).toBeNull()
    expect(screen.queryByRole('button', { name: /Load memory$|Try again/ })).toBeNull()
  })

  it.each(['sync_off', 'sync_forbidden', 'shared_crew'])('does not name the terminal command where it would refuse too: %s', async reason => {
    vi.spyOn(api, 'memoryCloudRestoreInstances').mockResolvedValue(
      listOf({ instances: [], reason, retry: '', terminal_restore: false }),
    )
    renderWithProviders(<FirstRunMemoryLoad />)
    open()
    await screen.findByTestId('memory-load-reason')
    expect(screen.queryByText(RESTORE_COMMAND)).toBeNull()
  })

  it('brings the confirm row and both of its buttons into view when it opens', async () => {
    const scrolled: Element[] = []
    const scrollIntoView = vi.fn(function (this: Element) { scrolled.push(this) })
    const original = Element.prototype.scrollIntoView
    Element.prototype.scrollIntoView = scrollIntoView
    try {
      renderWithProviders(<FirstRunMemoryLoad />)
      open()
      fireEvent.click(await screen.findByRole('radio', { name: /Old laptop/ }))
      expect(scrollIntoView).not.toHaveBeenCalled()
      fireEvent.click(screen.getByRole('button', { name: 'Load memory' }))
      const confirm = screen.getByTestId('memory-load-confirm')
      await waitFor(() => expect(scrolled).toEqual([confirm]))
      expect(scrollIntoView).toHaveBeenCalledWith({ block: 'nearest' })
      expect(within(confirm).getByRole('button', { name: 'Load memory' })).toBeInTheDocument()
      expect(within(confirm).getByRole('button', { name: 'Cancel' })).toBeInTheDocument()
    } finally {
      Element.prototype.scrollIntoView = original
    }
  })
})
