/**
 * Settings > Kiro account > Model gateway.
 *
 * The claims: the card shows only while KAS sends model requests through a
 * gateway; a typed key goes to the gateway URL the read showed, trimmed; a saved
 * key is never shown, and Remove asks first; a refused write names its reason;
 * with no running agent the card says so and takes no key.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

import { api } from '../../api/client'
import { ApiError } from '../../api/apiError'
import type { GatewayKeyStatus } from '../../api/client/gatewayKey'
import { ModelGatewayCard } from './ModelGatewayCard'

const URL = 'https://gateway.example.com/v1'

let status: GatewayKeyStatus

function renderCard() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={client}>
      <ModelGatewayCard />
    </QueryClientProvider>,
  )
}

const refusal = (code: string, httpStatus = 409) =>
  new ApiError(httpStatus, code, JSON.stringify({ error: code, code }))

beforeEach(() => {
  status = {
    state: 'enforced',
    url: URL,
    enforcedDate: '',
    key: { stored: false, updatedBy: '', updatedAt: '' },
    canEnterKey: true,
  }
  vi.spyOn(api, 'gatewayKeyStatus').mockImplementation(async () => structuredClone(status))
})

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

describe('ModelGatewayCard', () => {
  it.each(['none', 'disabled', 'unknown'] as const)('renders nothing for a %s gateway', async state => {
    status = { ...status, state, url: '' }
    const { container } = renderCard()
    await waitFor(() => expect(api.gatewayKeyStatus).toHaveBeenCalled())
    expect(container).toBeEmptyDOMElement()
  })

  it('shows the gateway and saves the trimmed key for its URL', async () => {
    const save = vi.spyOn(api, 'gatewayKeySave').mockImplementation(async () => ({
      ...status,
      key: { stored: true, updatedBy: 'user', updatedAt: '' },
    }))
    renderCard()
    expect(await screen.findByTestId('model-gateway-url')).toHaveTextContent(URL)
    expect(screen.getByText('No key saved.')).toBeInTheDocument()
    fireEvent.change(screen.getByLabelText('Gateway key'), { target: { value: '  sk-not-real  ' } })
    fireEvent.click(screen.getByTestId('model-gateway-save'))
    await waitFor(() => expect(save).toHaveBeenCalledWith(URL, 'sk-not-real'))
    expect(await screen.findByText('Saved by you.')).toBeInTheDocument()
    expect(screen.queryByDisplayValue('sk-not-real')).not.toBeInTheDocument()
  })

  it('says when the gateway becomes required during grace', async () => {
    status = { ...status, state: 'grace', enforcedDate: '2027-01-15' }
    renderCard()
    expect(await screen.findByText(/a key is required/)).toBeInTheDocument()
  })

  it('names an administrator-saved key and asks before removing it', async () => {
    status = { ...status, key: { stored: true, updatedBy: 'admin', updatedAt: '' } }
    const remove = vi.spyOn(api, 'gatewayKeyRemove').mockImplementation(async () => ({
      ...status,
      key: { stored: false, updatedBy: '', updatedAt: '' },
    }))
    renderCard()
    expect(await screen.findByText('Saved by your organization.')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Remove' }))
    expect(remove).not.toHaveBeenCalled()
    expect(screen.getByText(/Remove the gateway key\?/)).toBeInTheDocument()
    fireEvent.click(screen.getByTestId('model-gateway-remove-confirm'))
    await waitFor(() => expect(remove).toHaveBeenCalledWith(URL))
    expect(await screen.findByText('No key saved.')).toBeInTheDocument()
  })

  it.each([
    ['url_changed', /gateway changed/],
    ['insecure_url', /https:\/\//],
    ['key_file_unwritable', /can't write its gateway key file/],
    ['enter_key_on_this_computer', /computer that runs Kiro Crew/],
  ])('names a refused save (%s)', async (code, text) => {
    vi.spyOn(api, 'gatewayKeySave').mockRejectedValue(refusal(code))
    renderCard()
    fireEvent.change(await screen.findByLabelText('Gateway key'), { target: { value: 'sk-not-real' } })
    fireEvent.click(screen.getByTestId('model-gateway-save'))
    expect(await screen.findByText(text)).toBeInTheDocument()
  })

  it.each([
    ['no agent is running', {}, /Start a chat/],
    ['the dashboard came through the relay', { relayed: true }, /computer that runs Kiro Crew/],
    ['the gateway URL is not https', { url: 'http://gateway.example.com', insecureUrl: true }, /https:\/\//],
  ])('takes no key while %s', async (_case, extra, text) => {
    status = { ...status, canEnterKey: false, ...extra }
    renderCard()
    expect(await screen.findByTestId('model-gateway-no-entry')).toHaveTextContent(text)
    expect(screen.queryByLabelText('Gateway key')).not.toBeInTheDocument()
    expect(screen.queryByTestId('model-gateway-save')).not.toBeInTheDocument()
  })
})
