import { describe, it, expect, vi } from 'vitest'
import { fireEvent, screen } from '@testing-library/react'
import { renderWithProviders } from '../../test/helpers'
import { ConnectionCard } from './ConnectionsPageCard'
import { OAuthDraftsContext } from './OAuthAppPanel'
import {
  CONNECTION_PROVIDERS,
  isTenantTemplated,
  normalizeTenant,
  providerOwningRow,
  resolveTenantUrl,
  tenantHostSuffix,
  type ConnectionProvider,
} from './registry'
import type { McpServer } from '../../types'

const dynatrace = CONNECTION_PROVIDERS.find(p => p.slug === 'dynatrace') as ConnectionProvider
const RESOLVED = 'https://abc12345.apps.dynatrace.com/platform-reserved/mcp-gateway/v0.1/servers/dynatrace-mcp/mcp'

describe('per-tenant registry helpers', () => {
  it('ships Dynatrace as a templated, visible entry', () => {
    expect(dynatrace).toBeDefined()
    expect(isTenantTemplated(dynatrace)).toBe(true)
    expect(tenantHostSuffix(dynatrace)).toBe('apps.dynatrace.com')
    const notion = CONNECTION_PROVIDERS.find(p => p.slug === 'notion') as ConnectionProvider
    expect(isTenantTemplated(notion)).toBe(false)
    expect(normalizeTenant(notion, 'abc')).toBeUndefined()
  })

  it.each([
    ['abc12345', 'abc12345'],
    [' ABC12345 ', 'abc12345'],
    ['abc12345.apps.dynatrace.com', 'abc12345'],
    ['https://abc12345.apps.dynatrace.com/ui/apps?x=1', 'abc12345'],
  ])('normalizes %s', (typed, label) => {
    expect(normalizeTenant(dynatrace, typed)).toBe(label)
  })

  it.each([
    '', 'abc.apps.dynatrace.com.evil.com', 'evil.com/abc.apps.dynatrace.com',
    'https://u@abc.apps.dynatrace.com', 'abc.apps.dynatrace.com:443', 'http://abc.apps.dynatrace.com',
    'xn--80ak6aa92e', 'äbc', 'abc.evil.apps.dynatrace.com', '-abc', 'abc/def',
  ])('refuses %s', typed => {
    expect(normalizeTenant(dynatrace, typed)).toBeUndefined()
  })

  it('resolves only a valid label and owns only a row on the vendor domain', () => {
    expect(resolveTenantUrl(dynatrace, 'abc12345')).toBe(RESOLVED)
    expect(resolveTenantUrl(dynatrace, 'evil.com/x')).toBeUndefined()
    const row = (url: string) => ({ name: 'dynatrace', url }) as unknown as McpServer
    expect(providerOwningRow(row(RESOLVED))?.slug).toBe('dynatrace')
    expect(providerOwningRow(row(RESOLVED.replace('abc12345', 'evil.com/x')))).toBeUndefined()
    expect(providerOwningRow(row(dynatrace.mcp_url))).toBeUndefined()
  })
})

function card(onConnect: (tenant?: string) => Promise<unknown>, tenant?: string) {
  return (
    <ConnectionCard
      provider={dynatrace}
      state="not-connected"
      feedbackSlots={[]}
      highlighted={false}
      tenant={tenant}
      onConnect={onConnect}
      onCancel={() => Promise.resolve()}
      onDisconnect={() => Promise.resolve()}
      onReconnect={() => Promise.resolve()}
      onTest={() => Promise.resolve()}
      onRelay={() => Promise.resolve(true)}
    />
  )
}

function renderCard(onConnect = vi.fn(() => Promise.resolve()), tenant?: string) {
  renderWithProviders(card(onConnect, tenant))
  return onConnect
}

describe('per-tenant card', () => {
  it('holds Connect until an address on the vendor domain is entered, then previews it', async () => {
    const onConnect = renderCard()
    const input = screen.getByLabelText('Your Dynatrace address')
    const connect = screen.getByRole('button', { name: 'Connect' })
    expect(connect).toBeDisabled()
    expect(input).toHaveAttribute('placeholder', 'abc12345.apps.dynatrace.com')

    fireEvent.change(input, { target: { value: 'abc.apps.dynatrace.com.evil.com' } })
    expect(screen.getByRole('alert')).toHaveTextContent('Enter your Dynatrace address, for example abc12345.apps.dynatrace.com.')
    expect(input).toHaveAttribute('aria-invalid', 'true')
    expect(connect).toBeDisabled()

    fireEvent.change(input, { target: { value: 'https://ABC12345.apps.dynatrace.com/ui' } })
    expect(screen.queryByRole('alert')).toBeNull()
    expect(screen.getByText(`Connects to ${RESOLVED}`)).toBeInTheDocument()
    expect(connect).toBeEnabled()
    fireEvent.click(connect)
    await vi.waitFor(() => expect(onConnect).toHaveBeenCalledWith('https://ABC12345.apps.dynatrace.com/ui'))
  })

  it('opens with the saved address', () => {
    renderCard(undefined, 'abc12345')
    expect(screen.getByLabelText('Your Dynatrace address')).toHaveValue('abc12345')
    expect(screen.getByText(`Connects to ${RESOLVED}`)).toBeInTheDocument()
  })

  it('follows a changed saved address while the field is untouched', () => {
    const onConnect = vi.fn(() => Promise.resolve())
    const { rerender } = renderWithProviders(card(onConnect, 'abc12345'))
    const input = screen.getByLabelText('Your Dynatrace address')
    expect(input).toHaveValue('abc12345')
    // Another tab saved a new address; this tab's next status read brings it.
    rerender(card(onConnect, 'other99'))
    expect(input).toHaveValue('other99')
  })

  it('keeps an edit the user made when the saved address changes', () => {
    const onConnect = vi.fn(() => Promise.resolve())
    const { rerender } = renderWithProviders(card(onConnect, 'abc12345'))
    const input = screen.getByLabelText('Your Dynatrace address')
    fireEvent.change(input, { target: { value: 'mine42' } })
    rerender(card(onConnect, 'other99'))
    expect(input).toHaveValue('mine42')
  })

  it('holds the chat hand-off while a typed address is unused', () => {
    const report = vi.fn()
    const onConnect = vi.fn(() => Promise.resolve())
    renderWithProviders(
      <OAuthDraftsContext.Provider value={report}>{card(onConnect, 'abc12345')}</OAuthDraftsContext.Provider>,
    )
    expect(report).toHaveBeenLastCalledWith('tenant:dynatrace', false)
    const input = screen.getByLabelText('Your Dynatrace address')
    fireEvent.change(input, { target: { value: 'mine42' } })
    expect(report).toHaveBeenLastCalledWith('tenant:dynatrace', true)
    // The saved address pasted as a URL is the same address: no draft.
    fireEvent.change(input, { target: { value: 'https://ABC12345.apps.dynatrace.com/ui' } })
    expect(report).toHaveBeenLastCalledWith('tenant:dynatrace', false)
  })
})
