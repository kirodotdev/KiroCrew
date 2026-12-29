/**
 * Irreversible cloud commands (Settings -> Security), a view over
 * `/api/security/soft-confirm`. Pinned here: the rows the owner turned off are
 * listed first with a switch that turns asking back on, the full list filters by
 * command text, Turn all off asks first and writes the one flag while every switch
 * stays editable, Turn all on undoes it, the narrower allows a card made are listed
 * with a Remove each, and a failed read shows an error, never an empty list.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, fireEvent, waitFor, cleanup, within } from '@testing-library/react'

import { renderWithProviders } from '../../test/helpers'
import type { SoftConfirmData } from '../../api/client'

vi.mock('../../api/client', async () => ({
  ApiError: (await vi.importActual<typeof import('../../api/apiError')>('../../api/apiError')).ApiError,
  api: {
    viewerOwnerOk: vi.fn(async () => false),
    deniedCommands: vi.fn(),
    kirocrewConfig: vi.fn(),
    tailnetStatus: vi.fn(),
    softConfirm: vi.fn(),
    setSoftConfirmRow: vi.fn(),
    setSoftConfirmAll: vi.fn(),
    removeSoftConfirmAllow: vi.fn(),
  },
}))

const held = vi.hoisted(() => ({ on: false }))
vi.mock('../../hooks/sharedCrew/useOwnerOnlyAction', () => ({ useOwnerOnlyAction: () => held.on }))

import { api } from '../../api/client'
import { SecurityPanel } from './SecurityPanel'

const S3 = { id: 'aws-s3-rm-rb', cli: 'aws', command: 'aws s3', verbs: ['rb', 'rm'], why: 'Deletes the bucket.', source: 'https://example.com', enabled: true }
const AZ = { id: 'az-group-irreversible', cli: 'az', command: 'az group', verbs: ['delete'], why: 'Deletes the group.', source: 'https://example.com', enabled: false }

function mocked(fn: unknown) {
  return fn as ReturnType<typeof vi.fn>
}

async function render(data: SoftConfirmData) {
  mocked(api.softConfirm).mockResolvedValue(data)
  renderWithProviders(<SecurityPanel />, { route: '/?section=soft_confirm', queryDefaults: { retryDelay: 0 } })
  await screen.findAllByTestId('soft-confirm-row')
}

describe('SecurityPanel - irreversible cloud commands', () => {
  beforeEach(() => {
    held.on = false
    cleanup()
    vi.resetAllMocks()
    mocked(api.deniedCommands).mockResolvedValue({
      builtins: [], user_added: [], disable_all: false, effective_count: 0, governance_locked: false,
    })
    mocked(api.kirocrewConfig).mockResolvedValue({})
    mocked(api.tailnetStatus).mockResolvedValue({
      enabled: false, governance_pinned: false, host: '', origin: '', resolved_at: 0, state: 'off',
    })
  })

  it('lists the rows the owner turned off and turns one back on', async () => {
    mocked(api.setSoftConfirmRow).mockResolvedValue({ rows: [S3, { ...AZ, enabled: true }], all_off: false })
    await render({ rows: [S3, AZ], all_off: false })
    const off = screen.getByTestId('soft-confirm-off')
    expect(within(off).getByText(/az group/)).toBeInTheDocument()
    expect(within(off).queryByText(/aws s3/)).not.toBeInTheDocument()
    fireEvent.click(within(off).getByRole('switch'))
    await waitFor(() => expect(api.setSoftConfirmRow).toHaveBeenCalledWith('az-group-irreversible', true))
    await waitFor(() => expect(screen.queryByTestId('soft-confirm-off')).not.toBeInTheDocument())
  })

  it('lets a teammate search the list, and change nothing in it', async () => {
    held.on = true
    await render({ rows: [S3, { ...AZ, enabled: true }], all_off: false })
    expect(await screen.findByTestId('owner-only-notice')).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('Filter commands'), { target: { value: 'group' } })
    const rows = screen.getAllByTestId('soft-confirm-row')
    expect(rows).toHaveLength(1)
    expect(within(rows[0]).getByRole('switch')).toHaveAttribute('aria-disabled', 'true')
  })

  it('filters the full list by command text', async () => {
    await render({ rows: [S3, { ...AZ, enabled: true }], all_off: false })
    expect(screen.getAllByText('Ask first')).toHaveLength(2)
    fireEvent.change(screen.getByLabelText('Filter commands'), { target: { value: 'group' } })
    const rows = screen.getAllByTestId('soft-confirm-row')
    expect(rows).toHaveLength(1)
    expect(rows[0]).toHaveTextContent('az group')
  })

  it('asks before Turn all off, writes it once, and keeps every switch editable', async () => {
    const offAll = { rows: [{ ...S3, enabled: false }, AZ], all_off: true }
    mocked(api.setSoftConfirmAll).mockResolvedValue(offAll)
    await render({ rows: [S3, { ...AZ, enabled: true }], all_off: false })
    fireEvent.click(screen.getByRole('button', { name: 'Turn all off' }))
    const dialog = await screen.findByRole('dialog')
    expect(dialog).toHaveTextContent('The commands in these 2 rows then follow your approval settings')
    expect(api.setSoftConfirmAll).not.toHaveBeenCalled()
    fireEvent.click(within(dialog).getByRole('button', { name: 'Turn all off' }))
    await waitFor(() => expect(api.setSoftConfirmAll).toHaveBeenCalledTimes(1))
    expect(api.setSoftConfirmAll).toHaveBeenCalledWith(false)
    await screen.findByTestId('soft-confirm-all-off')
    expect(screen.getByRole('button', { name: 'Turn all on' })).toBeInTheDocument()
    mocked(api.setSoftConfirmRow).mockResolvedValue({ rows: [S3, AZ], all_off: true })
    fireEvent.change(screen.getByLabelText('Filter commands'), { target: { value: 's3' } })
    const row = screen.getByTestId('soft-confirm-row')
    expect(within(row).getByRole('switch')).not.toBeDisabled()
    fireEvent.click(within(row).getByRole('switch'))
    await waitFor(() => expect(api.setSoftConfirmRow).toHaveBeenCalledWith('aws-s3-rm-rb', true))
  })

  it('cancel in the confirm step writes nothing', async () => {
    await render({ rows: [S3], all_off: false })
    fireEvent.click(screen.getByRole('button', { name: 'Turn all off' }))
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: 'Cancel' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(api.setSoftConfirmAll).not.toHaveBeenCalled()
  })

  it('Turn all on undoes Turn all off without a confirm step', async () => {
    mocked(api.setSoftConfirmAll).mockResolvedValue({ rows: [S3], all_off: false })
    await render({ rows: [{ ...S3, enabled: false }], all_off: true })
    fireEvent.click(screen.getByRole('button', { name: 'Turn all on' }))
    await waitFor(() => expect(api.setSoftConfirmAll).toHaveBeenCalledWith(true))
    expect(await screen.findByRole('button', { name: 'Turn all off' })).toBeInTheDocument()
    expect(screen.queryByTestId('soft-confirm-all-off')).not.toBeInTheDocument()
  })

  it('lists the narrower allows and removes one', async () => {
    const exact = { scope: 'exact' as const, rule: 'aws-s3-rm-rb', words: ['aws', 's3', 'rb', 's3://old'], label: 'aws s3 rb s3://old' }
    const root = { scope: 'root' as const, rule: 'aws-s3-rm-rb', words: ['aws', 's3', 'rb'], label: 'aws s3 rb' }
    mocked(api.removeSoftConfirmAllow).mockResolvedValue({ rows: [S3], all_off: false, allows: [exact] })
    await render({ rows: [S3], all_off: false, allows: [exact, root] })
    const list = screen.getByTestId('soft-confirm-allows')
    expect(within(list).getAllByTestId('soft-confirm-allow')).toHaveLength(2)
    expect(within(list).getByText('aws s3 rb')).toBeInTheDocument()
    fireEvent.click(within(list).getByRole('button', { name: /“aws s3 rb”/ }))
    await waitFor(() => expect(api.removeSoftConfirmAllow).toHaveBeenCalledWith({ scope: 'root', rule: 'aws-s3-rm-rb', words: ['aws', 's3', 'rb'] }))
    await waitFor(() => expect(screen.getAllByTestId('soft-confirm-allow')).toHaveLength(1))
  })

  it('shows no allows list when there is none', async () => {
    await render({ rows: [S3], all_off: false, allows: [] })
    expect(screen.queryByTestId('soft-confirm-allows')).not.toBeInTheDocument()
  })

  it('shows an error on a failed read, not an empty list', async () => {
    mocked(api.softConfirm).mockRejectedValue(new Error('boom'))
    renderWithProviders(<SecurityPanel />, { route: '/?section=soft_confirm', queryDefaults: { retryDelay: 0, retry: false } })
    await screen.findByTestId('soft-confirm-read-failed')
    expect(screen.queryByTestId('soft-confirm-row')).not.toBeInTheDocument()
  })
})
