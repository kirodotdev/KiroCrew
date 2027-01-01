/**
 * The remote-crew viewport's two pane cards: the non-loopback card names the
 * crew and says why the pane cannot load, and the reconnect bar leaves the pane
 * in place and starts it over only when the person presses Reconnect.
 */
import { describe, it, expect, vi } from 'vitest'
import { fireEvent, screen } from '@testing-library/react'

import { renderWithProviders } from './helpers'
import { NonLoopbackCard, RelayMintErrorCard, RelayReconnectBar } from '../components/PaneRelayCards'
import { i18nT } from '../i18n/t'

describe('PaneRelayCards', () => {
  it('names the crew and why its pane needs a local address', () => {
    renderWithProviders(<NonLoopbackCard name="devbox" dragStrip={null} />)
    expect(screen.getByText('devbox')).toBeInTheDocument()
    expect(screen.getByText(i18nT('components.instancesViewport.pane_needs_loopback_origin'))).toBeInTheDocument()
    // The card shows the command that turns the relay on, ready to copy.
    expect(screen.getByText('kirocrew config set instances.pane_relay true')).toBeInTheDocument()
  })

  it('names the pod in the command when this dashboard is a pod', () => {
    renderWithProviders(<NonLoopbackCard name="devbox" pod="demo" dragStrip={null} />)
    expect(screen.getByText('kirocrew pod exec demo -- config set instances.pane_relay true')).toBeInTheDocument()
  })

  it('targets the attached host registry and quotes its paths', () => {
    const paths = { root: '/host/pod homes', registry: "/host/owner's pods", launcher: '/host/work tree/.venv/bin/kirocrew' }
    renderWithProviders(<NonLoopbackCard name="devbox" pod="demo" podPaths={paths} dragStrip={null} />)
    expect(screen.getByText(`KIROCREW_POD_ROOT='/host/pod homes' KIROCREW_POD_ENV_DIR='/host/owner'"'"'s pods' '/host/work tree/.venv/bin/kirocrew' pod exec demo -- config set instances.pane_relay true`)).toBeInTheDocument()
  })

  it('says what the command turns on, then numbers the steps on the gateway machine', () => {
    renderWithProviders(<NonLoopbackCard name="devbox" dragStrip={null} />)
    expect(screen.getByText(i18nT('components.instancesViewport.pane_relay_enable_what'))).toBeInTheDocument()
    const steps = screen.getAllByRole('listitem')
    expect(steps).toHaveLength(2)
    // Step 1 names the gateway computer and carries the command; step 2 reloads.
    expect(steps[0]).toHaveTextContent(i18nT('components.instancesViewport.pane_relay_enable_step_run'))
    expect(steps[0]).toHaveTextContent('kirocrew config set instances.pane_relay true')
    expect(steps[1]).toHaveTextContent(i18nT('components.instancesViewport.pane_relay_enable_step_reload'))
  })

  it('behind a front that signs in every request, names the localhost route instead of the relay steps', () => {
    renderWithProviders(<NonLoopbackCard name="devbox" front="signin" dragStrip={null} />)
    expect(screen.getByText('devbox')).toBeInTheDocument()
    expect(screen.getByText(i18nT('components.instancesViewport.pane_relay_signin_front'))).toBeInTheDocument()
    expect(screen.getByText(i18nT('components.instancesViewport.pane_relay_signin_front_how'))).toBeInTheDocument()
    // Turning the relay on cannot help here, so the card does not offer it.
    expect(screen.queryByText('kirocrew config set instances.pane_relay true')).toBeNull()
    expect(screen.queryAllByRole('listitem')).toHaveLength(0)
  })

  it.each([['open'], ['unknown'], [null]] as const)('keeps the relay steps when the probe answered %s', (front) => {
    renderWithProviders(<NonLoopbackCard name="devbox" front={front} dragStrip={null} />)
    expect(screen.getByText('kirocrew config set instances.pane_relay true')).toBeInTheDocument()
    expect(screen.queryByText(i18nT('components.instancesViewport.pane_relay_signin_front_how'))).toBeNull()
  })

  it('shows a refused mint with its reason and a Retry', () => {
    const onRetry = vi.fn()
    renderWithProviders(
      <RelayMintErrorCard name="devbox" error="the remote crew runs another version" onRetry={onRetry} onHandoff={() => {}} dragStrip={null} />,
    )
    expect(screen.getByText(i18nT('components.instancesViewport.relay_pane_unavailable'))).toBeInTheDocument()
    expect(screen.getByTestId('instances-viewport-relay-mint-error')).toHaveTextContent('the remote crew runs another version')
    fireEvent.click(screen.getByRole('button', { name: i18nT('components.instancesViewport.relay_pane_retry') }))
    expect(onRetry).toHaveBeenCalledTimes(1)
    expect(screen.getByText(i18nT('components.askAgent.ask_the_agent'))).toBeInTheDocument()
  })

  it('reconnects only on the button', () => {
    const onReconnect = vi.fn()
    renderWithProviders(<RelayReconnectBar onReconnect={onReconnect} />)
    expect(screen.getByRole('status')).toHaveTextContent(i18nT('components.instancesViewport.relay_pane_expired'))
    // A card at the top, never a bar over the pane's composer and rail at the bottom.
    expect(screen.getByRole('status').className).not.toMatch(/\bbottom-0\b|\bleft-0\b/)
    expect(onReconnect).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: i18nT('components.instancesViewport.relay_pane_reconnect') }))
    expect(onReconnect).toHaveBeenCalledTimes(1)
  })

  it('folds the reconnect card to its title and Reconnect, and opens it again', () => {
    const onReconnect = vi.fn()
    renderWithProviders(<RelayReconnectBar onReconnect={onReconnect} />)
    const hide = screen.getByRole('button', { name: i18nT('components.instancesViewport.relay_pane_expired_hide') })
    expect(hide).toHaveAttribute('aria-expanded', 'true')
    fireEvent.click(hide)
    // Still one card: its title and Reconnect stay, the explanation is only hidden.
    expect(screen.getByRole('status')).toHaveTextContent(i18nT('components.instancesViewport.relay_pane_expired'))
    expect(screen.getByText(i18nT('components.instancesViewport.relay_pane_expired_how')).closest('[aria-hidden]'))
      .toHaveAttribute('aria-hidden', 'true')
    const show = screen.getByRole('button', { name: i18nT('components.instancesViewport.relay_pane_expired_show') })
    expect(show).toHaveAttribute('aria-expanded', 'false')
    fireEvent.click(screen.getByRole('button', { name: i18nT('components.instancesViewport.relay_pane_reconnect') }))
    expect(onReconnect).toHaveBeenCalledTimes(1)
    fireEvent.click(show)
    expect(screen.getByText(i18nT('components.instancesViewport.relay_pane_expired_how')).closest('[aria-hidden]'))
      .toHaveAttribute('aria-hidden', 'false')
  })
})
