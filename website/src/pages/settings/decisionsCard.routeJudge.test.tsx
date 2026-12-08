/**
 * The Decisions card's routing judge: `model.route`'s two-lane row, its provider
 * picker (`decisions.model_route_judge.provider`) and the small-model lane note.
 * decisionsCard.test.tsx covers the wake judge's pickers; the fixtures both files
 * use are in src/test/decisionsCardTestUtils.tsx.
 */
import { describe, it, expect, beforeEach, afterEach, onTestFinished, vi } from 'vitest'
import { act, screen, cleanup, fireEvent, waitFor, within } from '@testing-library/react'

import { api } from '../../api/client'
import { namedCeiling } from '../../test/namedCeiling'
import { renderSection, pointsOf, pointRow, stubGateway } from '../../test/decisionsCardTestUtils'
import { SETTINGS_REGISTRY } from '../../components/commandPalette/settingsRegistry.gen'

/** Ceiling for the lazy `DecisionsPointPanel` to replace its Suspense fallback. */
const POINT_PANEL_DRAWS = () => namedCeiling('POINT_PANEL_DRAWS', 5000)

const ROUTE_POINT = "Model for the turn's difficulty"
const ROUTE_LANE_NOTE =
  "The message goes only to your sessions' model provider. Sessions on another agent backend are not routed."

/** The gateway's rows with `model.route` on the small-model lane at *status*, consent off. */
const routeOnSmallModel = (status: 'active' | 'off' | 'refused' = 'active') =>
  pointsOf(false).map(row => (row.id === 'model.route' ? { ...row, status, lane: 'llm' } : row))

const routeJudgeConfig = (provider: string) => ({
  decisions: { bucket: 100, model_route_judge: { provider } },
})

/**
 * Draw `SettingsSelect` as its native `<select>` (the touch-device branch), the one
 * path a change event drives; the Radix popup shares the same `onChange`.
 */
function useNativeSelects() {
  const original = window.matchMedia
  Object.defineProperty(window, 'matchMedia', {
    writable: true,
    configurable: true,
    value: (query: string) => ({
      matches: query === '(pointer: coarse)' || query === '(hover: none)',
      media: query,
      addEventListener: () => {},
      removeEventListener: () => {},
      dispatchEvent: () => false,
    }),
  })
  onTestFinished(() => {
    Object.defineProperty(window, 'matchMedia', { writable: true, configurable: true, value: original })
  })
}

async function openRoutePanel() {
  await waitFor(() => {
    expect(pointRow(ROUTE_POINT)).toBeInTheDocument()
  })
  // Inside act, unlike the shared helper's DOM click: the row's state update and the
  // lazy panel's first chunk load both land inside it.
  await act(async () => {
    fireEvent.click(pointRow(ROUTE_POINT))
    await import('./DecisionsPointPanel')
  })
  await waitFor(
    () => {
      expect(screen.getByText('Which judge rates the turn')).toBeInTheDocument()
    },
    POINT_PANEL_DRAWS(),
  )
}

describe('Decisions card: the routing judge', () => {
  beforeEach(() => {
    localStorage.clear()
  })

  afterEach(() => {
    cleanup()
    vi.restoreAllMocks()
  })

  it('names the lane on the model.route row when the small model rates the turn', async () => {
    // Under the "while this is on" heading, the generic active word with the switch
    // OFF would claim the endpoint is in use; the row names the judge instead.
    stubGateway({ enabled: false, points: routeOnSmallModel() }, routeJudgeConfig('llm'))
    renderSection()
    await waitFor(() => {
      expect(pointRow(ROUTE_POINT)).toBeInTheDocument()
    })
    // The card's two lazy children load on first paint even with no row opened;
    // their chunks resolve inside act so the suspense update lands before cleanup.
    await act(async () => {
      await import('./DecisionsPointPanel')
      await import('./DecisionsProviderPicker')
    })
    expect(within(pointRow(ROUTE_POINT)).getByText('Your model provider decides')).toBeInTheDocument()
    // Never the word that sends a reader to a consent this lane does not use.
    expect(screen.queryByText('Needs your OK')).not.toBeInTheDocument()
  })

  it('names the picker entry Auto (small model) on the small-model lane', async () => {
    // The chat's model picker labels its entry from the same row lane, so the panel
    // line and the sr-only sentence must quote the picker's own words.
    stubGateway({ enabled: false, points: routeOnSmallModel() }, routeJudgeConfig('llm'))
    const { container } = renderSection()
    await openRoutePanel()
    const panelText = screen.getByRole('tabpanel').textContent ?? ''
    expect(panelText).toContain('Auto (small model)')
    expect(panelText).not.toContain('Auto (decision model)')
    const srText = container.querySelector('.sr-only')?.textContent ?? ''
    expect(srText).toContain('Auto (small model)')
    expect(srText).not.toContain('Auto (decision model)')
  })

  it('keeps Auto (decision model) on the endpoint lane', async () => {
    const points = pointsOf(false).map(row =>
      row.id === 'model.route' ? { ...row, lane: 'jev' } : row,
    )
    stubGateway({ enabled: false, points }, routeJudgeConfig('jev'))
    const { container } = renderSection()
    await openRoutePanel()
    const panelText = screen.getByRole('tabpanel').textContent ?? ''
    expect(panelText).toContain('Auto (decision model)')
    expect(panelText).not.toContain('Auto (small model)')
    expect(container.querySelector('.sr-only')?.textContent ?? '').toContain(
      'Auto (decision model)',
    )
  })

  it('shows the model.route lane disclosure beside the main switch', async () => {
    stubGateway({ enabled: false, points: routeOnSmallModel() }, routeJudgeConfig('llm'))
    renderSection()
    await act(async () => {
      await import('./DecisionsPointPanel')
      await import('./DecisionsProviderPicker')
    })

    const note = await screen.findByText(ROUTE_LANE_NOTE)
    expect(note.previousElementSibling).toHaveAttribute('id', 'decisions-egress-note')
  })

  it.each([
    ['the Jev lane', 'jev'],
    ['no lane', undefined],
  ])('does not show the model.route lane disclosure for %s', async (_case, lane) => {
    const points = pointsOf(false).map(row =>
      row.id === 'model.route' ? { ...row, lane } : row,
    )
    stubGateway({ enabled: false, points }, routeJudgeConfig('llm'))
    renderSection()

    await waitFor(() => {
      expect(pointRow(ROUTE_POINT)).toBeInTheDocument()
    })
    expect(screen.queryByText(ROUTE_LANE_NOTE)).not.toBeInTheDocument()
  })

  it('offers model.route its judge provider beside the tiers, reachable with consent off', async () => {
    stubGateway({ enabled: false, points: routeOnSmallModel() }, routeJudgeConfig('llm'))
    renderSection()
    await openRoutePanel()
    expect(screen.queryByText('Model for rating turns')).not.toBeInTheDocument()
    // The tier pickers stay: the judge picks a level, the map says what it runs on.
    expect(screen.getByText('Model for a hard turn')).toBeInTheDocument()
    const panelText = screen.getByRole('tabpanel').textContent ?? ''
    expect(panelText).toContain('Small model on your provider')
    expect(panelText).toContain("The message goes only to your sessions' model provider")
    // The wake judge's own pickers are not drawn on this point.
    expect(screen.queryByText('Who decides whether to wake')).not.toBeInTheDocument()
  })

  it('reads a routing-judge provider word as the backend does, trimmed and in any case', async () => {
    stubGateway({ enabled: false, points: routeOnSmallModel() }, routeJudgeConfig(' LLM '))
    renderSection()
    await openRoutePanel()
    expect(screen.getByRole('tabpanel').textContent ?? '').toContain(
      'Small model on your provider',
    )
  })

  it('hides the lane note on a model.route row that names the small model while off', async () => {
    // The small-model lane needs the Decisions switch, so an Off row sends nothing and
    // a note about where the message goes would read as routing that is live.
    stubGateway({ enabled: false, points: routeOnSmallModel('off') }, routeJudgeConfig('llm'))
    renderSection()
    await openRoutePanel()
    expect(screen.queryByText(ROUTE_LANE_NOTE)).not.toBeInTheDocument()
    expect(screen.getByRole('tabpanel').textContent ?? '').toContain(
      'Both work only while Decisions is switched on.',
    )
    // The row itself still reads Off, never the lane word that claims a judge is asked.
    const row = within(pointRow(ROUTE_POINT))
    expect(row.getByText('Off')).toBeInTheDocument()
    expect(row.queryByText('Your model provider decides')).not.toBeInTheDocument()
  })

  it('hides the lane note on a model.route row the administrator refuses', async () => {
    // A refused point sends nothing, so no line may say where its message goes.
    stubGateway({ enabled: true, points: routeOnSmallModel('refused') }, routeJudgeConfig('llm'))
    renderSection()
    await openRoutePanel()
    expect(screen.queryByText(ROUTE_LANE_NOTE)).not.toBeInTheDocument()
  })

  it('opens model.route when a link asks for the routing judge', async () => {
    stubGateway({ enabled: false, points: routeOnSmallModel() }, routeJudgeConfig('llm'))
    const entries = SETTINGS_REGISTRY.filter(e => e.configKey?.startsWith('decisions.model_route_judge.'))
    expect(entries.map(e => e.configKey)).toEqual([
      'decisions.model_route_judge.provider',
    ])
    for (const target of entries.flatMap(e => [e.id, `key:${e.configKey}`])) {
      const { unmount } = renderSection(
        `/settings/developer/feature-previews?highlight=${encodeURIComponent(target)}`,
      )
      expect(
        await screen.findByText('Which judge rates the turn', {}, POINT_PANEL_DRAWS()),
      ).toBeInTheDocument()
      unmount()
    }
  })

  it('reports a refused routing-judge provider write', async () => {
    useNativeSelects()
    const patch = vi.spyOn(api, 'patchConfig').mockRejectedValue(new Error('refused'))
    stubGateway({ enabled: false, points: routeOnSmallModel() }, routeJudgeConfig('auto'))
    renderSection()
    await openRoutePanel()
    const provider = screen.getByRole('combobox', { name: 'Which judge rates the turn' })
    fireEvent.change(provider, { target: { value: 'llm' } })
    await waitFor(() => {
      expect(screen.getByTestId('decisions-save-error')).toBeInTheDocument()
    })
    expect(patch).toHaveBeenCalledWith('decisions.model_route_judge.provider', 'llm')
  })

  it('offers two routing judges and shows a stored auto as the default decision model', async () => {
    // `auto` is the decision model at this point, so a third entry would be a
    // second name for the same behaviour.
    useNativeSelects()
    stubGateway({ enabled: false, points: routeOnSmallModel() }, routeJudgeConfig('auto'))
    renderSection()
    await openRoutePanel()
    const provider = screen.getByRole('combobox', { name: 'Which judge rates the turn' })
    const options = within(provider).getAllByRole('option')
    expect(options.map(o => o.textContent)).toEqual([
      'Decision model (default)',
      'Small model on your provider',
    ])
    expect(provider).toHaveValue('jev')
    expect(within(provider).queryByText('Auto')).not.toBeInTheDocument()
  })

  it('writes jev when the decision model is picked from the small model', async () => {
    useNativeSelects()
    const patch = vi.spyOn(api, 'patchConfig').mockResolvedValue({} as never)
    stubGateway({ enabled: false, points: routeOnSmallModel() }, routeJudgeConfig('llm'))
    renderSection()
    await openRoutePanel()
    fireEvent.change(screen.getByRole('combobox', { name: 'Which judge rates the turn' }), {
      target: { value: 'jev' },
    })
    await waitFor(() => {
      expect(patch).toHaveBeenCalledWith('decisions.model_route_judge.provider', 'jev')
    })
  })

  it('writes the routing judge provider to its own config path', async () => {
    // Two sibling knobs with the same three words: a picker writing the other's path
    // would move the wrong judge with no visible error.
    useNativeSelects()
    const patch = vi.spyOn(api, 'patchConfig').mockResolvedValue({} as never)
    stubGateway({ enabled: false, points: routeOnSmallModel() }, routeJudgeConfig('auto'))
    const consent = vi.mocked(api.getDecisionsConsent)
    renderSection()
    await openRoutePanel()
    fireEvent.change(screen.getByRole('combobox', { name: 'Which judge rates the turn' }), {
      target: { value: 'llm' },
    })
    await waitFor(() => {
      expect(patch).toHaveBeenCalledWith('decisions.model_route_judge.provider', 'llm')
    })
    // The row's status is the gate's resolution of this provider, so the points refetch.
    await waitFor(() => {
      expect(consent).toHaveBeenCalledTimes(2)
    })
    expect(patch.mock.calls.map(c => c[0])).not.toContain('decisions.nudge_wake.provider')
  })
})
