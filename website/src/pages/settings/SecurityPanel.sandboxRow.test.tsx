/**
 * Settings → Security → Live Security Posture: the Process Sandbox row.
 *
 * The row shows what the gateway's spawn path does to a new session's process
 * (`posture.sandbox`), never a value of its own: the ok colour only when a
 * sandbox is enforced, the danger colour and a next step in every other state,
 * and no state at all when the gateway sent none.
 */
vi.mock('../../api/client', () => ({
  ApiError: class ApiError extends Error {},
  api: {
    deniedCommands: vi.fn(),
    governancePolicy: vi.fn(),
    securityPosture: vi.fn(),
    kirocrewConfig: vi.fn(),
    patchConfig: vi.fn(),
    tailnetStatus: vi.fn(),
    status: vi.fn(),
  },
}))

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, screen, within } from '@testing-library/react'
import { renderWithProviders, createTestStore } from '../../test/helpers'
import { api } from '../../api/client'
import type { SandboxPosture } from '../../api/client'
import { sseStatus } from '../../store/dashboardSlice'
import type { StatusData } from '../../types'
import { i18nT } from '../../i18n/t'
import { TAILNET_OFF, snapshot, posture, govNoPolicy } from '../../test/SecurityPanelTestUtils'
import { AGENT_SANDBOX_PATH } from '../overview/agentSandboxLink'
import { LINUX_SANDBOX_GUIDE_URL, OS_SANDBOX_DOC_URL } from '../../utils/docsLink'
import { CATALOGS } from '../../i18n/catalogs'
import { SUPPORTED_LANGUAGES } from '../../i18n/languages'
import { SecurityPanel } from './SecurityPanel'

const mocked = (fn: unknown) => fn as ReturnType<typeof vi.fn>
const K = 'pages.settings.securityPanel'
const OK_CLS = 'text-ok-text'
const DANGER_CLS = 'text-danger-text'
/** The pseudolocale is generated from English, so it says what English says. */
const GENERATED = new Set(SUPPORTED_LANGUAGES.filter(l => l.devOnly).map(l => l.code))

const state = (overrides: Partial<SandboxPosture>): SandboxPosture => ({
  state: 'enforced',
  tier: 'standard',
  raised_by_policy: false,
  ...overrides,
})

/** Mount the posture section and hand back its card. The card, not the row: the
 *  row is drawn again once the posture read lands, so a row captured before
 *  that is no longer in the document. */
async function mountRow(platform?: string) {
  const store = createTestStore()
  if (platform) {
    store.dispatch(sseStatus({
      uptime: '1h', sessions: 0, messages: 0, cron_jobs: 0, subagents: 0, lessons: 0, yolo: false, platform,
    } as StatusData))
  }
  renderWithProviders(<SecurityPanel />, { route: '/?section=posture', store })
  const label = await screen.findByText(i18nT(`${K}.process_sandbox`))
  return label.closest('[data-setting-label]') as HTMLElement
}

/** The badge carrying *text* in the card, once the posture read has landed. */
const badge = (row: HTMLElement, text: string) => within(row).findByText(text)

describe('SecurityPanel — Process Sandbox row', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mocked(api.deniedCommands).mockResolvedValue(snapshot())
    mocked(api.governancePolicy).mockResolvedValue(govNoPolicy())
    mocked(api.kirocrewConfig).mockResolvedValue({})
    mocked(api.tailnetStatus).mockResolvedValue(TAILNET_OFF)
    mocked(api.status).mockRejectedValue(new Error('probe off'))
  })

  it.each([
    ['standard', `${K}.standard`],
    ['strict', `${K}.strict`],
  ])('an enforced %s tier shows its name in the ok colour, with nothing under it', async (tier, key) => {
    mocked(api.securityPosture).mockResolvedValue(posture({ sandbox: state({ tier }) }))
    const row = await mountRow()

    expect(await badge(row, i18nT(key))).toHaveClass(OK_CLS)
    expect(screen.queryByTestId('sandbox-row-note')).not.toBeInTheDocument()
    expect(screen.queryByTestId('sandbox-row-link')).not.toBeInTheDocument()
  })

  it('a tier with no catalog name shows as the gateway spells it', async () => {
    mocked(api.securityPosture).mockResolvedValue(posture({ sandbox: state({ tier: 'cc' }) }))
    const row = await mountRow()

    expect(await badge(row, 'cc')).toHaveClass(OK_CLS)
  })

  it('a tier a policy raised above the setting says so', async () => {
    mocked(api.securityPosture).mockResolvedValue(
      posture({ sandbox: state({ tier: 'strict', raised_by_policy: true }) }),
    )
    const row = await mountRow()

    expect(await badge(row, i18nT(`${K}.strict`))).toHaveClass(OK_CLS)
    expect(screen.getByTestId('sandbox-row-note')).toHaveTextContent(i18nT(`${K}.sandbox_raised_note`))
  })

  it('off is the danger colour and links to the setting that turns it on', async () => {
    mocked(api.securityPosture).mockResolvedValue(posture({ sandbox: state({ state: 'off', tier: 'off' }) }))
    const row = await mountRow()

    expect(await badge(row, i18nT(`${K}.sandbox_off`))).toHaveClass(DANGER_CLS)
    expect(within(row).queryByText(i18nT(`${K}.standard`))).not.toBeInTheDocument()
    expect(screen.getByTestId('sandbox-row-note')).toHaveTextContent(i18nT(`${K}.sandbox_off_note`))
    const link = screen.getByTestId('sandbox-row-link')
    expect(link).toHaveTextContent(i18nT(`${K}.ssh_agent_sandbox_link`))
    expect(link).toHaveAttribute('href', AGENT_SANDBOX_PATH)
  })

  it('a tier the host cannot build reads not enforced, never as the tier', async () => {
    mocked(api.securityPosture).mockResolvedValue(posture({ sandbox: state({ state: 'unenforced' }) }))
    const row = await mountRow()

    expect(await badge(row, i18nT(`${K}.sandbox_unenforced`))).toHaveClass(DANGER_CLS)
    expect(within(row).queryByText(i18nT(`${K}.standard`))).not.toBeInTheDocument()
    expect(screen.getByTestId('sandbox-row-note')).toHaveTextContent(i18nT(`${K}.sandbox_unenforced_note`))
    const link = screen.getByTestId('sandbox-row-link')
    expect(link).toHaveTextContent(i18nT(`${K}.sandbox_guide_link`))
    expect(link).toHaveAttribute('href', OS_SANDBOX_DOC_URL)
  })

  it('on a Linux host the guide is the Linux sandbox section', async () => {
    mocked(api.securityPosture).mockResolvedValue(posture({ sandbox: state({ state: 'unenforced' }) }))
    const row = await mountRow('linux')

    await badge(row, i18nT(`${K}.sandbox_unenforced`))
    expect(screen.getByTestId('sandbox-row-link')).toHaveAttribute('href', LINUX_SANDBOX_GUIDE_URL)
  })

  it('a host that refuses the spawn reads refused, with the guide', async () => {
    mocked(api.securityPosture).mockResolvedValue(posture({ sandbox: state({ state: 'refused' }) }))
    const row = await mountRow()

    expect(await badge(row, i18nT(`${K}.sandbox_unavailable`))).toHaveClass(DANGER_CLS)
    expect(screen.getByTestId('sandbox-row-note')).toHaveTextContent(i18nT(`${K}.sandbox_refused_note`))
    expect(screen.getByTestId('sandbox-row-link')).toHaveAttribute('href', OS_SANDBOX_DOC_URL)
  })

  it('in every language the refused badge shares its word with neither the read failure nor not enforced', () => {
    const clashes: string[] = []
    for (const lang of Object.keys(CATALOGS).filter(code => !GENERATED.has(code))) {
      const settings = (CATALOGS[lang].translation.pages as Record<string, Record<string, Record<string, unknown>>>).settings
      const word = (value: unknown) => String(value).toLocaleLowerCase(lang)
      const refused = word(settings.securityPanel.sandbox_unavailable)
      if (refused === word(settings.postureDisclosure.unavailable)) clashes.push(`${lang}: refused reads as the read failure`)
      if (refused === word(settings.securityPanel.sandbox_unenforced)) clashes.push(`${lang}: refused reads as not enforced`)
    }
    expect(clashes).toEqual([])
  })

  it.each([
    ['a gateway that sends no sandbox state', () => mocked(api.securityPosture).mockResolvedValue(posture({ sandbox: undefined }))],
    ['a state the gateway could not read', () => mocked(api.securityPosture).mockResolvedValue(posture({ sandbox: null }))],
    ['a posture read that fails', () => mocked(api.securityPosture).mockRejectedValue(new Error('down'))],
  ])('%s names no tier', async (_name, arrange) => {
    arrange()
    const row = await mountRow()

    expect(await badge(row, i18nT('pages.settings.postureDisclosure.unavailable'))).not.toHaveClass(OK_CLS)
    expect(within(row).queryByText(i18nT(`${K}.standard`))).not.toBeInTheDocument()
  })

  it('a failed refetch replaces the cached enforced tier with unavailable', async () => {
    mocked(api.securityPosture).mockResolvedValue(posture({ sandbox: state({}) }))
    const { queryClient } = renderWithProviders(<SecurityPanel />, { route: '/?section=posture' })
    const label = await screen.findByText(i18nT(`${K}.process_sandbox`))
    const row = label.closest('[data-setting-label]') as HTMLElement

    expect(await badge(row, i18nT(`${K}.standard`))).toHaveClass(OK_CLS)

    mocked(api.securityPosture).mockRejectedValue(new Error('down'))
    await act(async () => {
      await queryClient.invalidateQueries({ queryKey: ['security-posture'] })
    })

    expect(await badge(row, i18nT('pages.settings.postureDisclosure.unavailable'))).not.toHaveClass(OK_CLS)
    expect(within(row).queryByText(i18nT(`${K}.standard`))).not.toBeInTheDocument()
    expect(within(row).queryByText(i18nT(`${K}.strict`))).not.toBeInTheDocument()
  })

  it('shows no state while the read is in flight', async () => {
    mocked(api.securityPosture).mockReturnValue(new Promise(() => {}))
    const row = await mountRow()

    expect(within(row).queryByText(i18nT(`${K}.standard`))).not.toBeInTheDocument()
    expect(within(row).queryByText(i18nT('pages.settings.postureDisclosure.unavailable'))).not.toBeInTheDocument()
  })
})
