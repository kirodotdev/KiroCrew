import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, fireEvent, within, waitFor } from '@testing-library/react'
import type { McpServer } from '../types'
import { findRow, groupOf, listedServers, openRowMenu, reasonOf, renderMcpTab, rowOf, statusIn } from './McpTabTestUtils'
import { waitForMenuFocusRestore } from './focusRestore'

/* A "Check all" round reads each server once, early, and answers only when its
 * slowest server has. A check of one server that answers in between is the newer
 * reading of that server, so the late round must not paint its older row back
 * over it. While the round runs a row reads Checking… and offers no Reconnect until a
 * check of its own answers, so such a check is one started before the round or the one
 * a saved setup runs. */

const mockApi = vi.hoisted(() => ({
  mcpServers: vi.fn(),
  mcpProbe: vi.fn(),
  mcpProbeOne: vi.fn(),
  mcpCustomGet: vi.fn(),
  mcpCustomUpdate: vi.fn(),
  mcpGlobalScopes: vi.fn(),
  mcpResetProbeFailures: vi.fn(),
  kirocrewConfig: vi.fn(),
  acpBackends: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: mockApi }))

// Each wait covers one chain: a mocked api call resolving, React Query writing the
// list and the rows re-rendering. None of them is timed; the bound only ends a lost run.
const ROW_WAIT = { timeout: 5000 }

const failing: McpServer = {
  name: 'alpha',
  command: 'alpha-cmd',
  status: 'error',
  error: 'connection refused',
  source: 'user',
  enabled: true,
  tools: [],
}
const fixed: McpServer = { ...failing, status: 'ok', error: '', tools: ['search'] }
const stopped: McpServer = { ...failing, status: 'outdated', error: '', probeFailures: 3, probeFailing: true }
const slow: McpServer = { ...failing, name: 'beta', command: 'beta-cmd', status: 'ok', error: '', tools: ['fetch'] }
/** beta with *n* tools: a count on its row names which answer reached the page. */
const slowWith = (n: number): McpServer => ({ ...slow, tools: ['fetch', 'list', 'post'].slice(0, n) })

beforeEach(() => {
  vi.resetAllMocks()
  mockApi.mcpGlobalScopes.mockResolvedValue({ scopes: [] })
  mockApi.mcpServers.mockResolvedValue([failing, slow])
  mockApi.acpBackends.mockResolvedValue({ backends: [] })
  mockApi.kirocrewConfig.mockResolvedValue({})
})

/** Presses Check all and leaves the round running until the returned call answers it.
 *  The list read that follows a round stays open, so what shows is the round's answer. */
async function startRound(): Promise<(rows: McpServer[]) => void> {
  let finish: (rows: McpServer[]) => void = () => {}
  mockApi.mcpProbe.mockReturnValue(new Promise<McpServer[]>(resolve => { finish = resolve }))
  fireEvent.click(screen.getByRole('button', { name: 'Check all' }))
  await waitFor(() => expect(mockApi.mcpProbe).toHaveBeenCalledTimes(1), ROW_WAIT)
  await waitFor(() => expect(statusIn(rowOf('beta'))).toHaveTextContent('Checking…'), ROW_WAIT)
  return rows => {
    mockApi.mcpServers.mockReturnValue(new Promise(() => {}))
    finish(rows)
  }
}

const expectStatus = (name: string, status: string) =>
  waitFor(() => expect(statusIn(rowOf(name)).textContent).toBe(status), ROW_WAIT)
const expectTools = (name: string, line: string) => waitFor(() => expect(reasonOf(name)).toBe(line), ROW_WAIT)

const pressReconnect = () => fireEvent.click(within(rowOf('alpha')).getByRole('button', { name: 'Reconnect' }))

/** Edits alpha's setup and saves it, which checks alpha at once. */
async function saveAlphaSetup() {
  mockApi.mcpCustomGet.mockResolvedValue({ name: 'alpha', spec: { command: 'alpha-cmd' }, enabled: true })
  mockApi.mcpCustomUpdate.mockResolvedValue({ ok: true })
  fireEvent.click(within(await openRowMenu('alpha')).getByRole('menuitem', { name: 'Edit setup' }))
  await waitForMenuFocusRestore()
  const dialog = within(await screen.findByRole('dialog', undefined, ROW_WAIT))
  await waitFor(() => expect(dialog.getByRole('button', { name: 'Save and check' })).toBeEnabled(), ROW_WAIT)
  fireEvent.click(dialog.getByRole('button', { name: 'Save and check' }))
  await waitFor(() => expect(mockApi.mcpProbeOne).toHaveBeenCalledWith('alpha'), ROW_WAIT)
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull(), ROW_WAIT)
}

describe('McpTab: a round that answers after a check of one server', () => {
  it('keeps the checked row instead of the round\'s older reading of it', async () => {
    mockApi.mcpServers.mockResolvedValue([{ ...failing, kirocrewManaged: true }, slow])
    mockApi.mcpProbeOne.mockResolvedValue({ ...fixed, kirocrewManaged: true, probedAt: 1700000100 })
    renderMcpTab()
    expect(statusIn(await findRow('alpha'))).toHaveTextContent("Can't start")

    // The round has read alpha (still failing) and waits on slow server beta.
    const finishRound = await startRound()
    // The person fixes alpha's setup while the round still runs: its check passes.
    mockApi.mcpServers.mockResolvedValue([{ ...fixed, kirocrewManaged: true }, slowWith(2)])
    await saveAlphaSetup()
    await expectTools('beta', '2 tools')
    await expectTools('alpha', '1 tool')
    // alpha has its answer and says so; beta still waits for the round.
    await expectStatus('alpha', 'Connected')
    await expectStatus('beta', 'Checking…')

    // The round now answers with the reading it took before the fix.
    finishRound([{ ...failing, kirocrewManaged: true }, slowWith(3)])
    await expectTools('beta', '3 tools')
    await expectStatus('beta', 'Connected')

    // alpha still shows the newer reading.
    await expectStatus('alpha', 'Connected')
    expect(groupOf('alpha')).toBe('ready')
  })

  it('keeps the row a check released from its stop while the round ran', async () => {
    mockApi.mcpServers.mockResolvedValue([{ ...stopped, kirocrewManaged: true }, slow])
    mockApi.mcpResetProbeFailures.mockResolvedValue({ ok: true, name: 'alpha', released: true })
    mockApi.mcpProbeOne.mockResolvedValue({ ...fixed, kirocrewManaged: true })
    renderMcpTab()
    await findRow('alpha')
    const finishRound = await startRound()

    // The save releases alpha and its check passes; the gateway's list now says so
    // too. Its refetch is marked by beta's second tool, so it has landed before the round.
    mockApi.mcpServers.mockResolvedValue([{ ...fixed, kirocrewManaged: true }, slowWith(2)])
    await saveAlphaSetup()
    expect(mockApi.mcpResetProbeFailures).toHaveBeenCalledWith('alpha')
    await expectTools('beta', '2 tools')

    // The round answers with the stopped reading it took before the release;
    // beta's third tool marks the round's answer reaching the page.
    finishRound([{ ...stopped, kirocrewManaged: true }, slowWith(3)])
    await expectTools('beta', '3 tools')
    await expectStatus('alpha', 'Connected')
  })

  it('keeps a reconnected row whose release was still running when the round started', async () => {
    mockApi.mcpServers.mockResolvedValue([stopped, slow])
    let finishRelease: () => void = () => {}
    mockApi.mcpResetProbeFailures.mockReturnValue(new Promise(resolve => { finishRelease = () => resolve({ ok: true, name: 'alpha', released: true }) }))
    mockApi.mcpProbeOne.mockResolvedValue(fixed)
    renderMcpTab()
    await findRow('alpha')
    pressReconnect()
    await waitFor(() => expect(mockApi.mcpResetProbeFailures).toHaveBeenCalled(), ROW_WAIT)
    const finishRound = await startRound()

    // The release answers after the round started, so the one-server check runs during it.
    mockApi.mcpServers.mockResolvedValue([fixed, slowWith(2)])
    finishRelease()
    await expectTools('beta', '2 tools')
    await expectTools('alpha', '1 tool')

    finishRound([stopped, slowWith(3)])
    await expectTools('beta', '3 tools')
    await expectStatus('alpha', 'Connected')
  })

  it('takes the round\'s row when no other check answered during it', async () => {
    mockApi.mcpServers.mockResolvedValue([{ ...failing, status: 'ok', error: '' }, slow])
    renderMcpTab()
    expect(statusIn(await findRow('alpha'))).toHaveTextContent('Connected')
    const finishRound = await startRound()
    finishRound([failing, slow])

    await expectStatus('alpha', "Can't start")
  })

  it('takes the round\'s row for a server checked before the round started', async () => {
    mockApi.mcpProbeOne.mockResolvedValue(fixed)
    renderMcpTab()
    await findRow('alpha')
    pressReconnect()
    await expectStatus('alpha', 'Connected')

    const finishRound = await startRound()
    finishRound([failing, slow])
    await expectStatus('alpha', "Can't start")
  })

  it('takes the round\'s row for a server whose check started before the round and answered during it', async () => {
    // A local server's checks share one lock, so the round reads it after the first one.
    let finishCheck: (row: McpServer) => void = () => {}
    mockApi.mcpProbeOne.mockReturnValue(new Promise<McpServer>(resolve => { finishCheck = resolve }))
    renderMcpTab()
    await findRow('alpha')
    pressReconnect()
    await waitFor(() => expect(mockApi.mcpProbeOne).toHaveBeenCalled(), ROW_WAIT)
    const finishRound = await startRound()

    finishCheck(fixed)
    await expectTools('alpha', '1 tool')
    // The round may replace this reading, so the row does not present it as its answer.
    await expectStatus('alpha', 'Checking…')

    finishRound([failing, slow])
    await expectStatus('alpha', "Can't start")
  })
})

describe('McpTab: the round that opening the page starts', () => {
  const aged: McpServer = { ...slow, status: 'outdated', probedAt: 1_700_000_000 }

  it('runs when the first list holds a reading that is too old', async () => {
    mockApi.mcpServers.mockResolvedValueOnce([failing, aged]).mockResolvedValue([failing, slow])
    mockApi.mcpProbe.mockResolvedValue([failing, slow])
    renderMcpTab()
    await waitFor(() => expect(mockApi.mcpProbe).toHaveBeenCalledTimes(1), ROW_WAIT)
    await expectStatus('beta', 'Connected')
  })

  it('does not run for a server whose reading is old because its setup was just saved', async () => {
    mockApi.mcpServers.mockResolvedValue([{ ...failing, kirocrewManaged: true }, slow])
    let finishCheck: (row: McpServer) => void = () => {}
    mockApi.mcpProbeOne.mockReturnValue(new Promise<McpServer>(resolve => { finishCheck = resolve }))
    renderMcpTab()
    await findRow('alpha')
    // The gateway's next list has alpha's old reading, which no longer counts.
    mockApi.mcpServers.mockResolvedValue([{ ...failing, status: 'outdated', error: '', probedAt: 1_700_000_000, kirocrewManaged: true }, slowWith(2)])
    await saveAlphaSetup()
    await expectTools('beta', '2 tools')
    finishCheck({ ...fixed, kirocrewManaged: true })
    await expectStatus('alpha', 'Connected')
    await expectStatus('beta', 'Connected')
    expect(mockApi.mcpProbe).not.toHaveBeenCalled()
  })
})

// The round answers with the servers it found when it started.
describe('McpTab: the list changed while a round ran', () => {
  it('reads the list after the round, so a removed server does not come back and an added one stays', async () => {
    let finish: (rows: McpServer[]) => void = () => {}
    mockApi.mcpProbe.mockReturnValue(new Promise<McpServer[]>(resolve => { finish = resolve }))
    renderMcpTab()
    await findRow('alpha')
    fireEvent.click(screen.getByRole('button', { name: 'Check all' }))
    await waitFor(() => expect(mockApi.mcpProbe).toHaveBeenCalledTimes(1), ROW_WAIT)

    mockApi.mcpServers.mockResolvedValue([slow, { ...slow, name: 'gamma' }])
    finish([failing, slow])
    await waitFor(() => expect(listedServers()).toEqual(['beta', 'gamma']), ROW_WAIT)
  })
})
