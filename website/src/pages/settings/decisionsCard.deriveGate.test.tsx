/**
 * The Decisions card's sub-agent task switch (the `tool_args` scope on the model-routing
 * panel) is drawn only while `decisions.model_route_derive` is on, and a Settings link
 * to it opens that panel. Kept beside decisionsCard.test.tsx, which holds the switch's
 * own behaviour, so that file does not grow; the fixtures both use are in
 * src/test/decisionsCardTestUtils.tsx.
 */
import { describe, it, expect, afterEach, vi } from 'vitest'
import { screen, cleanup, waitFor } from '@testing-library/react'

import { SUB_AGENT_TASKS_SETTING_ID } from '../../components/commandPalette/settingsSearchCore'
import {
  renderSection,
  decisionsSwitch,
  pointRow,
  openPoint,
  toolArgsSwitch,
  DERIVE_ON_CONFIG,
  PANEL_DRAWS,
  stubGateway,
} from '../../test/decisionsCardTestUtils'
// DecisionsCard loads these two panes with React.lazy; importing them here gives the
// first case a warm chunk instead of a cold load inside a short waitFor.
import './DecisionsPointPanel'
import './DecisionsProviderPicker'

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  localStorage.clear()
})

describe('the sub-agent task switch is drawn only while decisions.model_route_derive routes a sub-agent start', () => {
  // `routed_spawn_model` asks nothing while that config-only key is off, and
  // `gate.model_route_derive` reads only a literal `true` as on. A switch drawn
  // in any other state would look like it works and gate nothing.
  //
  // Each case waits for the config read itself, for consent to read as on, and
  // for the panel's tier pickers, so an absent switch cannot be one of those
  // still pending.
  const openRoutingPanel = async (config: unknown) => {
    stubGateway({ enabled: true }, config)
    const { client } = renderSection()
    await waitFor(() => {
      expect(client.getQueryState(['kirocrewConfig'])?.status).toBe('success')
    })
    await waitFor(() => {
      expect(decisionsSwitch().getAttribute('aria-checked')).toBe('true')
    })
    await waitFor(() => {
      expect(pointRow("Model for the turn's difficulty")).toBeInTheDocument()
    })
    openPoint("Model for the turn's difficulty")
    await waitFor(() => {
      expect(screen.getByText('Model for a simple turn')).toBeInTheDocument()
    }, PANEL_DRAWS)
    // The panel's last line, so an absent switch is read off a fully drawn panel.
    await waitFor(() => {
      expect(screen.getByTitle(/logged as/i)).toBeInTheDocument()
    }, PANEL_DRAWS)
  }

  it.each([
    ['absent', { decisions: { bucket: 100 } }],
    ['false', { decisions: { bucket: 100, model_route_derive: false } }],
    ['the string "true"', { decisions: { bucket: 100, model_route_derive: 'true' } }],
  ])('is absent with the key %s', async (_name, config) => {
    await openRoutingPanel(config)
    expect(screen.queryByRole('switch', { name: /sub-agent tasks/ })).toBeNull()
  })

  it('is present with the key true', async () => {
    await openRoutingPanel(DERIVE_ON_CONFIG)
    expect(toolArgsSwitch()).toBeInTheDocument()
  })
})

describe('a Settings link to the sub-agent task switch', () => {
  it('opens the model-routing panel', async () => {
    // The card shows the first row's panel until another row is chosen, so the link
    // must select the model-routing row for the switch to mount.
    stubGateway({ enabled: true }, DERIVE_ON_CONFIG)
    renderSection(
      '/settings/developer/feature-previews?highlight=' + encodeURIComponent(SUB_AGENT_TASKS_SETTING_ID),
    )
    expect(await screen.findByRole('switch', { name: /sub-agent tasks/ }, PANEL_DRAWS)).toBeInTheDocument()
    expect(pointRow("Model for the turn's difficulty").getAttribute('aria-selected')).toBe('true')
  })
})
