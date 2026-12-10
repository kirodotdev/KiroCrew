import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'
import { renderWithProviders } from '../../test/helpers'

vi.mock('../../api/client', () => ({
  api: { mobileConnectMethods: vi.fn() },
}))

import { api } from '../../api/client'
import { MobileConnectMethodsReadError } from './MobileConnectMethodsReadError'

const METHODS_KEY = ['mobile-connect-methods']
const READ_FAILED =
  "The ways to connect your phone couldn't load. Check the connection to the gateway, then try again."
const methodsRead = api.mobileConnectMethods as ReturnType<typeof vi.fn>
const offers = (...ids: string[]) => methodsRead.mockResolvedValue({ methods: ids.map(id => ({ id, kind: id })) })

describe('MobileConnectMethodsReadError', () => {
  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('draws nothing when the methods are read', async () => {
    offers('login_link')
    const { container, queryClient } = renderWithProviders(<MobileConnectMethodsReadError />)
    await waitFor(() => expect(queryClient.getQueryState(METHODS_KEY)?.status).toBe('success'))
    expect(container).toBeEmptyDOMElement()
  })

  it('says so when the methods cannot be read, and reads them again on Try again', async () => {
    methodsRead.mockRejectedValue(new Error('offline'))
    renderWithProviders(<MobileConnectMethodsReadError />)
    expect(await screen.findByText(READ_FAILED)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Ask the agent' })).toBeInTheDocument()

    offers('login_link')
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }))
    await waitFor(() => expect(screen.queryByText(READ_FAILED)).not.toBeInTheDocument())
  })

  it('shows the notice and Try again when a later read fails after an answer', async () => {
    offers('login_link')
    const { queryClient } = renderWithProviders(<MobileConnectMethodsReadError />)
    await waitFor(() => expect(queryClient.getQueryState(METHODS_KEY)?.status).toBe('success'))
    methodsRead.mockRejectedValue(new Error('offline'))
    await act(() => queryClient.invalidateQueries({ queryKey: METHODS_KEY }))
    await waitFor(() => expect(queryClient.getQueryState(METHODS_KEY)?.status).toBe('error'))
    expect(await screen.findByText(READ_FAILED)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Try again' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Ask the agent' })).toBeInTheDocument()
    expect(queryClient.getQueryData(METHODS_KEY)).toEqual({ methods: [{ id: 'login_link', kind: 'login_link' }] })
  })
})
