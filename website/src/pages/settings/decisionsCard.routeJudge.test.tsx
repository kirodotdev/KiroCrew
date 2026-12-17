/**
 * The Decisions card's routing judge: `model.route`'s two-lane row, its two pickers
 * (`decisions.model_route_judge.provider` and `.llm_model`) and the small-model lane
 * note. decisionsCard.test.tsx covers the wake judge's pickers; the fixtures both
 * files use are in src/test/decisionsCardTestUtils.tsx.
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

/** The gateway's rows with `model.route` on the small-model lane at *status*, consent off. */
const routeOnSmallModel = (status: 'active' | 'off' = 'active') =>
  pointsOf(false).map(row => (row.id === 'model.route' ? { ...row, status, lane: 'llm' } : row))

const routeJudgeConfig = (provider: string) => ({
  decisions: { bucket: 100, model_route_judge: { provider, llm_model: '' } },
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
    expect(screen.getByText('Rated by the small model')).toBeInTheDocument()
    // Never the word that sends a reader to a consent this lane does not use.
    expect(screen.queryByText('Needs your OK')).not.toBeInTheDocument()
  })

  it('offers model.route its judge pickers beside the tiers, reachable with consent off', async () => {
    stubGateway({ enabled: false, points: routeOnSmallModel() }, routeJudgeConfig('llm'))
    renderSection()
    await openRoutePanel()
    expect(screen.getByText('Model for rating turns')).toBeInTheDocument()
    // The tier pickers stay: the judge picks a level, the map says what it runs on.
    expect(screen.getByText('Model for a hard turn')).toBeInTheDocument()
    const panelText = screen.getByRole('tabpanel').textContent ?? ''
    expect(panelText).toContain('Small model (your provider), while the Decisions switch is on')
    expect(panelText).toContain("Default (the rating agent's model)")
    expect(panelText).toContain('The small model is rating this one')
    // The wake judge's own pickers are not drawn on this point.
    expect(screen.queryByText('Which judge answers')).not.toBeInTheDocument()
  })

  it('reads a routing-judge provider word as the backend does, trimmed and in any case', async () => {
    stubGateway({ enabled: false, points: routeOnSmallModel() }, routeJudgeConfig(' LLM '))
    renderSection()
    await openRoutePanel()
    expect(screen.getByRole('tabpanel').textContent ?? '').toContain(
      'Small model (your provider), while the Decisions switch is on',
    )
  })

  it('withholds the lane note on a model.route row that names the small model but is off', async () => {
    // `provider = llm` under a switch that is off names its configured lane under an
    // Off chip; the note would describe a judge that is not asked.
    stubGateway({ enabled: false, points: routeOnSmallModel('off') }, routeJudgeConfig('llm'))
    renderSection()
    await openRoutePanel()
    expect(screen.getByRole('tabpanel').textContent ?? '').not.toContain(
      'The small model is rating this one',
    )
    // The row itself reads Off, never the lane word that claims a judge is asked.
    const row = within(pointRow(ROUTE_POINT))
    expect(row.getByText('Off')).toBeInTheDocument()
    expect(row.queryByText('Rated by the small model')).not.toBeInTheDocument()
  })

  it('opens model.route when a link asks for the routing judge', async () => {
    stubGateway({ enabled: false, points: routeOnSmallModel() }, routeJudgeConfig('llm'))
    const entries = SETTINGS_REGISTRY.filter(e => e.configKey?.startsWith('decisions.model_route_judge.'))
    expect(entries.map(e => e.configKey).sort()).toEqual([
      'decisions.model_route_judge.llm_model',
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

  it('writes the routing judge to its own config path, never to the wake judge', async () => {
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
    fireEvent.change(screen.getByRole('combobox', { name: 'Model for rating turns' }), {
      target: { value: '' },
    })
    await waitFor(() => {
      expect(patch).toHaveBeenCalledWith('decisions.model_route_judge.llm_model', '')
    })
    expect(patch.mock.calls.map(c => c[0])).not.toContain('decisions.nudge_wake.provider')
  })
})
