/**
 * SecurityPanel's Denied Commands section: each rule's scope stop. A rule with a
 * stop shows it as a chip and the slider when expanded; "Set all rules" states how
 * many rules change and skips rules with no stop. The api mock copies
 * SecurityPanel.deniedCommands.test.tsx's.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, fireEvent, waitFor, within } from '@testing-library/react'
import { renderWithProviders } from '../../test/helpers'
import type { DeniedCommandsData } from '../../api/client'

vi.mock('../../api/client', () => ({
  ApiError: class ApiError extends Error {
    status: number
    body: string
    constructor(status: number, message: string, body = '') {
      super(message)
      this.name = 'ApiError'
      this.status = status
      this.body = body
    }
  },
  api: {
    deniedCommands: vi.fn(),
    toggleBuiltinDeniedCommand: vi.fn(),
    setDeniedCommandScope: vi.fn(),
    setDeniedCommandsDisableAll: vi.fn(),
    addUserDeniedCommand: vi.fn(),
    toggleUserDeniedCommand: vi.fn(),
    editUserDeniedCommand: vi.fn(),
    deleteUserDeniedCommand: vi.fn(),
    redactionAllowedHosts: vi.fn(),
    redactionRevokeHost: vi.fn(),
    governancePolicy: vi.fn(),
    securityPosture: vi.fn(),
    kirocrewConfig: vi.fn(),
    patchConfig: vi.fn(),
    tailnetStatus: vi.fn(),
    listTrustedApps: vi.fn(),
    trustApp: vi.fn(),
    untrustApp: vi.fn(),
    setTrustAllApps: vi.fn(),
    listTrustedRegistries: vi.fn(),
    grantTrustedRegistry: vi.fn(),
    revokeTrustedRegistry: vi.fn(),
  },
}))

import { api } from '../../api/client'
import { SecurityPanel } from './SecurityPanel'
import { i18nT } from '../../i18n/t'
import {
  PINNED_DESC, TOGGLE_DESC, USER_PATTERN, NOTED_PATTERN, TAILNET_OFF, snapshot, posture, govNoPolicy,
} from '../../test/SecurityPanelTestUtils'

const FIXED_DESC = 'Blocks reading cloud credential files'

/** Two built-ins with a stop (one at Trust, one off), a pinned and a self-guard
 *  rule with none, and two custom rules (one at YOLO, one at Normal). */
function scoped(): DeniedCommandsData {
  const base = snapshot()
  return {
    ...base,
    builtins: [
      { ...base.builtins[0], scope: 'trust', scope_fixed: false },
      { ...base.builtins[1], scope: 'yolo', scope_fixed: true },
      {
        id: 'local-destructive-chmod-777', pattern: 'chmod 777.*', category: 'aws-destructive',
        description: 'Blocks chmod 777', enabled: false, pinned: false, scope: 'off', scope_fixed: false,
      },
      {
        id: 'credential-exfil-cat-aws', pattern: 'cat .*\\.aws.*', category: 'aws-destructive',
        description: FIXED_DESC, enabled: true, pinned: false, scope: 'yolo', scope_fixed: true,
      },
    ],
    user_added: [
      { id: 'user-1', pattern: USER_PATTERN, enabled: true, scope: 'yolo', scope_fixed: false },
      { id: 'user-2', pattern: NOTED_PATTERN, enabled: true, scope: 'normal', scope_fixed: false },
    ],
  }
}

async function renderPanel(data: DeniedCommandsData = scoped()) {
  ;(api.deniedCommands as ReturnType<typeof vi.fn>).mockResolvedValue(data)
  renderWithProviders(<SecurityPanel />, { route: '/?section=rules' })
  fireEvent.click(await screen.findByRole('button', { name: 'Expand all' }))
  await screen.findByText(TOGGLE_DESC)
}

describe('SecurityPanel — deny rule scope', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    ;(api.setDeniedCommandScope as ReturnType<typeof vi.fn>).mockReset().mockResolvedValue(scoped())
    ;(api.toggleBuiltinDeniedCommand as ReturnType<typeof vi.fn>).mockReset().mockResolvedValue(scoped())
    ;(api.governancePolicy as ReturnType<typeof vi.fn>).mockResolvedValue(govNoPolicy())
    ;(api.securityPosture as ReturnType<typeof vi.fn>).mockResolvedValue(posture())
    ;(api.kirocrewConfig as ReturnType<typeof vi.fn>).mockResolvedValue({})
    ;(api.tailnetStatus as ReturnType<typeof vi.fn>).mockResolvedValue(TAILNET_OFF)
  })

  it('shows a stop chip in place of the switch, and keeps the switch on a rule with no stop', async () => {
    await renderPanel()
    expect(screen.queryByRole('switch', { name: TOGGLE_DESC })).not.toBeInTheDocument()
    expect(screen.getByRole('switch', { name: PINNED_DESC })).toBeInTheDocument()
    expect(screen.getByRole('switch', { name: FIXED_DESC })).toBeInTheDocument()
    const chips = screen.getAllByTestId('deny-scope-chip').map(c => c.textContent)
    // The chip says what the rule does, not just the stop's name.
    expect(chips).toContain(i18nT('pages.settings.securityPanel.denyScope.stop_phrase_trust'))
    expect(chips).toContain(i18nT('pages.settings.securityPanel.denyScope.stop_phrase_yolo'))
  })

  it('says in red that YOLO approves every rule not at the YOLO stop', async () => {
    await renderPanel()
    const hint = screen.getByTestId('denied-yolo-unlocked')
    expect(hint).toHaveTextContent(i18nT('pages.settings.securityPanel.denyScope.yolo_true'))
    expect(hint.className).toContain('text-danger')
    expect(screen.getByTestId('deny-scope-caption')).toHaveTextContent(
      i18nT('pages.settings.securityPanel.denyScope.caption'),
    )
  })

  it('says what the stop does in plain words and which way is stricter', async () => {
    await renderPanel()
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.settings.securityPanel.denyScope.set_all') }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).getByTestId('deny-scope-phrase')).toHaveTextContent(
      i18nT('pages.settings.securityPanel.denyScope.stop_phrase_trust'),
    )
    expect(within(dialog).getByText(i18nT('pages.settings.securityPanel.denyScope.stricter'))).toBeInTheDocument()
    const slider = within(dialog).getByRole('slider')
    fireEvent.keyDown(slider, { key: 'End' })
    expect(within(dialog).getByTestId('deny-scope-phrase')).toHaveTextContent(
      i18nT('pages.settings.securityPanel.denyScope.stop_phrase_yolo'),
    )
  })

  it('moves a custom rule from its expanded slider', async () => {
    await renderPanel()
    const name = i18nT('pages.settings.securityPanel.denyScope.slider_label', { name: NOTED_PATTERN })
    fireEvent.click(screen.getByRole('button', { name }))
    const slider = screen.getByRole('slider', { name })
    fireEvent.keyDown(slider, { key: 'ArrowRight' })
    fireEvent.keyDown(slider, { key: 'ArrowRight' })
    // A drag or held key across stops writes once, on release.
    expect(api.setDeniedCommandScope).not.toHaveBeenCalled()
    fireEvent.keyUp(slider, { key: 'ArrowRight' })
    await waitFor(() => expect(api.setDeniedCommandScope).toHaveBeenCalledWith('trust', ['user-2']))
    expect(api.setDeniedCommandScope).toHaveBeenCalledTimes(1)
  })

  it('holds every slider while a stop is being saved, so writes land in pick order', async () => {
    let finish: (data: DeniedCommandsData) => void = () => {}
    ;(api.setDeniedCommandScope as ReturnType<typeof vi.fn>).mockImplementationOnce(
      () => new Promise<DeniedCommandsData>(resolve => { finish = resolve }),
    )
    await renderPanel()
    const name = i18nT('pages.settings.securityPanel.denyScope.slider_label', { name: NOTED_PATTERN })
    fireEvent.click(screen.getByRole('button', { name }))
    const slider = screen.getByRole('slider', { name })
    fireEvent.keyDown(slider, { key: 'ArrowRight' })
    fireEvent.keyUp(slider, { key: 'ArrowRight' })
    await waitFor(() => expect(slider).toHaveAttribute('aria-disabled', 'true'))
    // A second pick while the first save is out sends nothing.
    fireEvent.keyDown(slider, { key: 'End' })
    fireEvent.keyUp(slider, { key: 'End' })
    expect(api.setDeniedCommandScope).toHaveBeenCalledTimes(1)
    finish(scoped())
    await waitFor(() => expect(slider).not.toHaveAttribute('aria-disabled'))
  })

  it('holds every slider while a confirmed Off is being saved', async () => {
    let finish: (data: DeniedCommandsData) => void = () => {}
    ;(api.toggleBuiltinDeniedCommand as ReturnType<typeof vi.fn>).mockImplementationOnce(
      () => new Promise<DeniedCommandsData>(resolve => { finish = resolve }),
    )
    await renderPanel()
    fireEvent.click(screen.getAllByRole('button', { name: 'Show pattern' })[0])
    const slider = screen.getByRole('slider', {
      name: i18nT('pages.settings.securityPanel.denyScope.slider_label', { name: TOGGLE_DESC }),
    })
    fireEvent.keyDown(slider, { key: 'Home' })
    fireEvent.keyUp(slider, { key: 'Home' })
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('checkbox'))
    fireEvent.click(within(dialog).getByRole('button', { name: 'Disable' }))
    await waitFor(() => expect(slider).toHaveAttribute('aria-disabled', 'true'))
    fireEvent.keyDown(slider, { key: 'End' })
    fireEvent.keyUp(slider, { key: 'End' })
    expect(api.setDeniedCommandScope).not.toHaveBeenCalled()
    finish(scoped())
    await waitFor(() => expect(slider).not.toHaveAttribute('aria-disabled'))
  })

  it('asks before a built-in slider moves to Off', async () => {
    await renderPanel()
    fireEvent.click(screen.getAllByRole('button', { name: 'Show pattern' })[0])
    const name = i18nT('pages.settings.securityPanel.denyScope.slider_label', { name: TOGGLE_DESC })
    const slider = screen.getByRole('slider', { name })
    fireEvent.keyDown(slider, { key: 'Home' })
    fireEvent.keyUp(slider, { key: 'Home' })
    const dialog = await screen.findByRole('dialog')
    expect(api.setDeniedCommandScope).not.toHaveBeenCalled()
    fireEvent.click(within(dialog).getByRole('checkbox'))
    fireEvent.click(within(dialog).getByRole('button', { name: 'Disable' }))
    await waitFor(() =>
      expect(api.toggleBuiltinDeniedCommand).toHaveBeenCalledWith('aws-destructive-cfn-delete-stack', false),
    )
  })

  it('Set all rules can apply the stop it opens on once it is picked', async () => {
    await renderPanel()
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.settings.securityPanel.denyScope.set_all') }))
    const dialog = await screen.findByRole('dialog')
    const apply = within(dialog).getByRole('button', { name: i18nT('pages.settings.securityPanel.denyScope.apply_all', { stop: 'Trust' }) })
    expect(apply).toBeDisabled()
    // A press on the slider picks the stop it already shows (Trust).
    fireEvent.pointerUp(within(dialog).getByRole('group'))
    expect(apply).toBeEnabled()
    fireEvent.click(apply)
    await waitFor(() => expect(api.setDeniedCommandScope).toHaveBeenCalledWith('trust', undefined))
  })

  it('Set all rules waits for a pick, counts only rules that are on, and applies once', async () => {
    await renderPanel()
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.settings.securityPanel.denyScope.set_all') }))
    const dialog = await screen.findByRole('dialog')
    const apply = within(dialog).getByRole('button', { name: i18nT('pages.settings.securityPanel.denyScope.apply_all', { stop: 'Trust' }) })
    // Opening the dialog moves nothing: Apply waits for a pick.
    expect(apply).toBeDisabled()
    const slider = within(dialog).getByRole('slider')
    fireEvent.keyDown(slider, { key: 'End' })
    fireEvent.keyUp(slider, { key: 'End' })
    // Three rules are on with a stop; at YOLO, two are elsewhere and change. The
    // rule that is off, the pinned and the self-guard rule stay as they are: the
    // line names the result, and its numbers add up to every rule (2 + 4 = 6).
    expect(within(dialog).getByTestId('deny-scope-set-all-count')).toHaveTextContent(
      i18nT('pages.settings.securityPanel.denyScope.set_all_count', {
        phrase: i18nT('pages.settings.securityPanel.denyScope.stop_phrase_yolo'), changed: '2', total: '6', kept: '4',
      }),
    )
    fireEvent.click(apply)
    await waitFor(() => expect(api.setDeniedCommandScope).toHaveBeenCalledWith('yolo', undefined))
    expect(api.setDeniedCommandScope).toHaveBeenCalledTimes(1)
  })
})
