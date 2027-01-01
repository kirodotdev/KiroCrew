import { describe, it, expect, vi, beforeEach } from 'vitest'
import { fireEvent, screen, waitFor, within } from '@testing-library/react'
import { renderWithProviders } from '../../test/helpers'
import { grants, setupDoc } from '../../test/computerUseSetupFixtures'

vi.mock('../../api/client', () => ({
  api: {
    getComputerUseConfig: vi.fn(),
    saveComputerUseConfig: vi.fn(),
    getComputerUseSetup: vi.fn(),
    runComputerUseSetupAction: vi.fn(),
  },
}))

import { api } from '../../api/client'
import { ComputerUseSetupStatus } from './ComputerUseSetupStatus'

const getSetup = api.getComputerUseSetup as ReturnType<typeof vi.fn>
const REREAD_FAILED = /showing the last values we read/i
const LOAD_ERROR = /could not read the computer use setup status/i
const ASK_AGENT = /ask the agent/i

describe('ComputerUseSetupStatus when only a re-read fails', () => {
  beforeEach(() => vi.clearAllMocks())

  it('keeps the status card and says the values are the last ones read', async () => {
    getSetup.mockResolvedValue(setupDoc('ready'))
    const { queryClient } = renderWithProviders(<ComputerUseSetupStatus onOpenSetup={vi.fn()} permissions={grants()} />)
    expect(await screen.findByTestId('cu-setup-status')).toBeInTheDocument()
    getSetup.mockRejectedValue(new Error('gateway busy'))
    void queryClient.invalidateQueries({ queryKey: ['computer-use-setup'] })
    await waitFor(() => expect(queryClient.getQueryState(['computer-use-setup'])?.status).toBe('error'))
    expect(screen.getByTestId('cu-setup-status')).toBeInTheDocument()
    expect(await screen.findByText(REREAD_FAILED)).toBeInTheDocument()
    expect(screen.getByTestId('cu-status-reread-error')).toHaveTextContent(REREAD_FAILED)
    expect(screen.queryByText(LOAD_ERROR)).not.toBeInTheDocument()
    getSetup.mockResolvedValue(setupDoc('ready'))
    fireEvent.click(screen.getByRole('button', { name: /check again/i }))
    await waitFor(() => expect(screen.queryByText(REREAD_FAILED)).not.toBeInTheDocument())
    expect(screen.getByTestId('cu-setup-status')).toBeInTheDocument()
  })

  it('keeps the More details when only a re-read fails, and shows no notice there', async () => {
    getSetup.mockResolvedValue(setupDoc('ready'))
    const { queryClient } = renderWithProviders(<ComputerUseSetupStatus part="details" onOpenSetup={vi.fn()} permissions={grants()} />)
    expect(await screen.findByTestId('cu-status-diagnostics')).toBeInTheDocument()
    getSetup.mockRejectedValue(new Error('gateway busy'))
    void queryClient.invalidateQueries({ queryKey: ['computer-use-setup'] })
    await waitFor(() => expect(queryClient.getQueryState(['computer-use-setup'])?.status).toBe('error'))
    expect(screen.getByTestId('cu-status-diagnostics')).toBeInTheDocument()
    expect(screen.queryByTestId('cu-status-reread-error')).not.toBeInTheDocument()
  })

  it('still shows the error card and Check again when the first read fails', async () => {
    getSetup.mockRejectedValue(new Error('gateway down'))
    renderWithProviders(<ComputerUseSetupStatus onOpenSetup={vi.fn()} permissions={grants()} />)
    expect(await screen.findByText(LOAD_ERROR)).toBeInTheDocument()
    expect(screen.queryByTestId('cu-setup-status')).not.toBeInTheDocument()
    expect(screen.queryByTestId('cu-status-reread-error')).not.toBeInTheDocument()
    expect(within(document.body).getByRole('button', { name: /check again/i })).toBeInTheDocument()
  })

  it('offers Ask the agent in the notice only when the host allows the hand-off', async () => {
    getSetup.mockResolvedValue(setupDoc('ready'))
    const withHandoff = renderWithProviders(<ComputerUseSetupStatus handoff onOpenSetup={vi.fn()} permissions={grants()} />)
    expect(await screen.findByTestId('cu-setup-status')).toBeInTheDocument()
    getSetup.mockRejectedValue(new Error('gateway busy'))
    void withHandoff.queryClient.invalidateQueries({ queryKey: ['computer-use-setup'] })
    await waitFor(() => expect(withHandoff.queryClient.getQueryState(['computer-use-setup'])?.status).toBe('error'))
    const notice = await screen.findByTestId('cu-status-reread-error')
    expect(within(notice).getByRole('button', { name: ASK_AGENT })).toBeInTheDocument()
    withHandoff.unmount()

    getSetup.mockResolvedValue(setupDoc('ready'))
    const withoutHandoff = renderWithProviders(<ComputerUseSetupStatus onOpenSetup={vi.fn()} permissions={grants()} />)
    expect(await screen.findByTestId('cu-setup-status')).toBeInTheDocument()
    getSetup.mockRejectedValue(new Error('gateway busy'))
    void withoutHandoff.queryClient.invalidateQueries({ queryKey: ['computer-use-setup'] })
    await waitFor(() => expect(withoutHandoff.queryClient.getQueryState(['computer-use-setup'])?.status).toBe('error'))
    const plain = await screen.findByTestId('cu-status-reread-error')
    expect(within(plain).queryByRole('button', { name: ASK_AGENT })).not.toBeInTheDocument()
  })
})
