/**
 * Settings -> Security -> Defense-in-depth architecture (`SecurityPanelLayers.tsx`).
 *
 * The section is a static list rendered from `FEATURES`: one row per feature,
 * each with its catalog label and description and the badge of the layer it
 * belongs to. These pins read the expected copy through `i18nT`, so they hold
 * in any test locale. Each waits for the section heading first: the providers'
 * theme settles after the first render, and the asserts read the settled tree.
 */
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { act, screen, waitFor, within } from '@testing-library/react'

import { api, type PostureControl } from '../../api/client'
import { renderWithProviders } from '../../test/helpers'
import { i18nT } from '../../i18n/t'
import { FEATURES, FEATURE_DESCRIPTION_KEY, FEATURE_LABEL_KEY, LayersSection } from './SecurityPanelLayers'
import { PostureSection } from './SecurityPanelPosture'

const HEADING = () => i18nT('pages.settings.securityPanel.defense_in_depth_architecture')

const audit = (over: Partial<PostureControl> = {}) => ({
  controls: [{
    key: 'audit_surfaces', label: 'SEL audit logging', unit: 'session-key surfaces', summary: '', source: '',
    count: 1, items: [{ label: 'cli', detail: '' }], unavailable: false, recording_problem: '', ...over,
  }],
  counts: {},
})

/** The SEL row's outer element: its label sits three levels down. */
const selRow = () => screen.getByText(i18nT(FEATURE_LABEL_KEY.sel_audit)).closest('.group') as HTMLElement
const checks = (el: HTMLElement) => el.querySelectorAll('svg.text-ok')

beforeEach(() => { vi.spyOn(api, 'securityPosture').mockResolvedValue(audit()) })
afterEach(() => { vi.restoreAllMocks() })

describe('SecurityPanel defense-in-depth: the SEL row follows the live log', () => {
  it('shows the check while the log records', async () => {
    renderWithProviders(<LayersSection />)
    await waitFor(() => expect(checks(selRow())).toHaveLength(1))
    expect(within(selRow()).queryByText('Not recording')).not.toBeInTheDocument()
  })

  it('warns with the reason, and no check, while the log drops events', async () => {
    vi.spyOn(api, 'securityPosture').mockResolvedValue(audit({ recording_problem: 'The key is too short.' }))
    const { container } = renderWithProviders(<LayersSection />)
    expect(await screen.findByText('Not recording')).toHaveClass('text-warn-text')
    expect(within(selRow()).getByText('The key is too short.')).toBeInTheDocument()
    expect(checks(selRow())).toHaveLength(0)
    expect(checks(container)).toHaveLength(FEATURES.length - 1)
  })

  it('says the end of the log is missing, and claims no check, while the log records', async () => {
    vi.spyOn(api, 'securityPosture').mockResolvedValue(audit({ history_notice: 'An entry is not there now.' }))
    renderWithProviders(<LayersSection />)
    expect(await screen.findByText('An entry is not there now.')).toBeInTheDocument()
    expect(within(selRow()).queryByText('Not recording')).not.toBeInTheDocument()
    expect(checks(selRow())).toHaveLength(0)
  })

  it('says both when the log drops events and its end is missing', async () => {
    vi.spyOn(api, 'securityPosture').mockResolvedValue(audit({ recording_problem: 'The disk is full.', history_notice: 'An entry is not there now.' }))
    renderWithProviders(<LayersSection />)
    expect(await screen.findByText('The disk is full.')).toBeInTheDocument()
    expect(within(selRow()).getByText('An entry is not there now.')).toBeInTheDocument()
  })

  it.each([
    ['the read fails', () => vi.spyOn(api, 'securityPosture').mockRejectedValue(new Error('down')), 'down'],
    ['the control is unavailable', () => vi.spyOn(api, 'securityPosture').mockResolvedValue(audit({ unavailable: true, count: null })),
      'The live count for this control is currently unavailable.'],
  ])('says unavailable and why, with no check, when %s', async (_name, arrange, message) => {
    arrange()
    renderWithProviders(<LayersSection />)
    expect(await screen.findByText('unavailable')).toHaveClass('text-warn-text')
    expect(within(selRow()).getByText(message)).toBeInTheDocument()
    expect(within(selRow()).getByRole('button', { name: /ask the agent/i })).toBeInTheDocument()
    expect(checks(selRow())).toHaveLength(0)
  })

  it.each([['Defense-in-Depth', LayersSection], ['posture', PostureSection]])(
    'reads the log state again when %s opens and while it stays open', async (_name, Section) => {
      vi.useFakeTimers({ shouldAdvanceTime: true })
      onTestFinished(() => { vi.useRealTimers() })
      const read = vi.spyOn(api, 'securityPosture').mockResolvedValue(audit({ recording_problem: 'The disk is full.' }))
      const { queryClient, rerender } = renderWithProviders(<div />, { queryDefaults: { staleTime: Infinity } })
      queryClient.setQueryData(['security-posture'], audit())
      rerender(<Section />)
      expect(await screen.findByText('Not recording')).toBeInTheDocument()

      read.mockResolvedValue(audit())
      await act(() => vi.advanceTimersByTimeAsync(30_000))
      await waitFor(() => expect(screen.queryByText('Not recording')).not.toBeInTheDocument())
    })

  it('claims nothing while the read is in flight', async () => {
    vi.spyOn(api, 'securityPosture').mockReturnValue(new Promise(() => {}))
    renderWithProviders(<LayersSection />)
    await screen.findByText(HEADING())
    expect(checks(selRow())).toHaveLength(0)
    expect(screen.queryByText('unavailable')).not.toBeInTheDocument()
  })
})

describe('SecurityPanel defense-in-depth layers', () => {
  it('renders one row per feature with its label and description', async () => {
    renderWithProviders(<LayersSection />)
    await screen.findByText(HEADING())
    for (const f of FEATURES) {
      expect(screen.getByText(i18nT(FEATURE_LABEL_KEY[f.key]))).toBeInTheDocument()
      expect(screen.getByText(i18nT(FEATURE_DESCRIPTION_KEY[f.key]))).toBeInTheDocument()
    }
  })

  it('never calls the dashboard sign-in tokens single-use', async () => {
    // A sign-in link can be opened again until its link window ends
    // (dashboard-token-auth.md, "Link re-exchange is deliberately allowed").
    renderWithProviders(<LayersSection />)
    await screen.findByText(HEADING())
    const description = i18nT(FEATURE_DESCRIPTION_KEY.token_auth)
    expect(screen.getByText(description)).toBeInTheDocument()
    expect(description).not.toMatch(/single[- ]use|one[- ]time/i)
  })

  it('links the denied-commands row to its section instead of pointing below', async () => {
    renderWithProviders(<LayersSection />)
    await screen.findByText(HEADING())
    expect(screen.getByRole('link', { name: 'Open Denied Commands' })).toHaveAttribute('href', '/settings/security/rules?highlight=security.denied-commands')
    for (const f of FEATURES) expect(i18nT(FEATURE_DESCRIPTION_KEY[f.key])).not.toMatch(/\bbelow\b/)
  })

  it('badges each row with the layer its feature belongs to', async () => {
    renderWithProviders(<LayersSection />)
    await screen.findByText(HEADING())
    for (const f of FEATURES) {
      const label = screen.getByText(i18nT(FEATURE_LABEL_KEY[f.key]))
      const row = label.parentElement as HTMLElement
      const badge = f.layer === 'auth'
        ? i18nT('pages.settings.securityPanel.layer_auth')
        : i18nT('pages.settings.securityPanel.layer_n', { n: f.layer })
      expect(within(row).getByText(badge)).toBeInTheDocument()
    }
  })

  it('names the section by its rail heading', async () => {
    renderWithProviders(<LayersSection />)
    expect(await screen.findByText(HEADING())).toBeInTheDocument()
  })
})
