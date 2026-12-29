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

  it('holds a rule at the policy minimum and says why', async () => {
    const data = scoped()
    data.user_added[1] = { ...data.user_added[1], scope: 'trust', scope_min: 'trust' }
    await renderPanel(data)
    const name = i18nT('pages.settings.securityPanel.denyScope.slider_label', { name: NOTED_PATTERN })
    fireEvent.click(screen.getByRole('button', { name }))
    expect(screen.getByTestId('deny-scope-min-lock')).toHaveTextContent(
      i18nT('pages.settings.securityPanel.denyScope.min_lock', {
        off: i18nT('pages.settings.securityPanel.denyScope.stop_off'),
        stop: i18nT('pages.settings.securityPanel.denyScope.stop_trust'),
      }),
    )
    // The line names Off as allowed and leaves the locked stops to the strikethrough.
    expect(screen.getByTestId('deny-scope-min-lock').textContent).toBe(
      "Your organization's policy allows Off or Trust and higher for this rule.",
    )
    const slider = screen.getByRole('slider', { name })
    // A stop below the minimum snaps back up to it, so nothing is written.
    fireEvent.keyDown(slider, { key: 'ArrowLeft' })
    fireEvent.keyUp(slider, { key: 'ArrowLeft' })
    expect(api.setDeniedCommandScope).not.toHaveBeenCalled()
    fireEvent.keyDown(slider, { key: 'ArrowRight' })
    fireEvent.keyUp(slider, { key: 'ArrowRight' })
    await waitFor(() => expect(api.setDeniedCommandScope).toHaveBeenCalledWith('yolo', ['user-2']))
  })

  it('gives a rule held for a person a switch and no slider, and says it asks even in YOLO', async () => {
    const data = scoped()
    data.builtins[0] = { ...data.builtins[0], scope: 'yolo', scope_min: 'yolo', scope_max: 'yolo', scope_held: true }
    data.user_added[1] = { ...data.user_added[1], scope: 'yolo', scope_min: 'yolo', scope_max: 'yolo', scope_held: true }
    await renderPanel(data)
    for (const name of [TOGGLE_DESC, NOTED_PATTERN]) {
      const toggle = screen.getByRole('switch', { name })
      expect(within(toggle.closest('span.flex') as HTMLElement).getByTestId('deny-scope-chip')).toHaveTextContent('Asks even in YOLO')
    }
    fireEvent.click(screen.getAllByRole('button', { name: 'Show pattern' })[0])
    expect(screen.queryByRole('slider', {
      name: i18nT('pages.settings.securityPanel.denyScope.slider_label', { name: TOGGLE_DESC }),
    })).toBeNull()
    fireEvent.click(screen.getByRole('switch', { name: NOTED_PATTERN }))
    await waitFor(() => expect(api.toggleUserDeniedCommand).toHaveBeenCalledWith('user-2', false))
  })

  it('stops an ordinary rule, and Set all rules, at Trust', async () => {
    const data = scoped()
    data.builtins = data.builtins.map(r => ({ ...r, scope_max: r.scope_fixed ? 'yolo' as const : 'trust' as const }))
    data.user_added = data.user_added.map(r => ({ ...r, scope: 'normal' as const, scope_max: 'trust' as const }))
    await renderPanel(data)
    const name = i18nT('pages.settings.securityPanel.denyScope.slider_label', { name: NOTED_PATTERN })
    fireEvent.click(screen.getByRole('button', { name }))
    const slider = screen.getByRole('slider', { name })
    fireEvent.keyDown(slider, { key: 'End' })
    fireEvent.keyUp(slider, { key: 'End' })
    await waitFor(() => expect(api.setDeniedCommandScope).toHaveBeenCalledWith('trust', ['user-2']))
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.settings.securityPanel.denyScope.set_all') }))
    const dialog = await screen.findByRole('dialog')
    expect(within(dialog).queryByText(i18nT('pages.settings.securityPanel.denyScope.stop_yolo'))).toBeNull()
    const all = within(dialog).getByRole('slider')
    fireEvent.keyDown(all, { key: 'End' })
    fireEvent.keyUp(all, { key: 'End' })
    fireEvent.click(within(dialog).getByRole('button', { name: i18nT('pages.settings.securityPanel.denyScope.apply_all', { stop: 'Trust' }) }))
    await waitFor(() => expect(api.setDeniedCommandScope).toHaveBeenLastCalledWith('trust', undefined))
  })

  it('names Trust alone when it is both the policy minimum and the highest stop', async () => {
    const data = scoped()
    data.user_added[1] = { ...data.user_added[1], scope: 'trust', scope_min: 'trust', scope_max: 'trust' }
    await renderPanel(data)
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.settings.securityPanel.denyScope.slider_label', { name: NOTED_PATTERN }) }))
    expect(screen.getByTestId('deny-scope-min-lock').textContent).toBe("Your organization's policy allows Off or Trust for this rule.")
  })

  it('marks each locked stop and drops "or higher" at the YOLO minimum', async () => {
    const data = scoped()
    data.user_added[1] = { ...data.user_added[1], scope: 'yolo', scope_min: 'yolo' }
    await renderPanel(data)
    const name = i18nT('pages.settings.securityPanel.denyScope.slider_label', { name: NOTED_PATTERN })
    fireEvent.click(screen.getByRole('button', { name }))
    expect(screen.getByTestId('deny-scope-min-lock')).toHaveTextContent(
      i18nT('pages.settings.securityPanel.denyScope.min_lock_top', {
        off: i18nT('pages.settings.securityPanel.denyScope.stop_off'),
        stop: i18nT('pages.settings.securityPanel.denyScope.stop_yolo'),
      }),
    )
    expect(screen.getByTestId('deny-scope-min-lock').textContent).toBe(
      "Your organization's policy allows Off or YOLO for this rule.",
    )
    // Normal, Approve for me and Trust are locked; Off and YOLO are not.
    expect(screen.getAllByTestId('deny-scope-locked-stop').map(s => s.textContent)).toEqual([
      i18nT('pages.settings.securityPanel.denyScope.stop_normal'),
      i18nT('pages.settings.securityPanel.denyScope.stop_approve_for_me'),
      i18nT('pages.settings.securityPanel.denyScope.stop_trust'),
    ])
  })

  it('shows no lock line with no policy minimum', async () => {
    await renderPanel()
    const name = i18nT('pages.settings.securityPanel.denyScope.slider_label', { name: NOTED_PATTERN })
    fireEvent.click(screen.getByRole('button', { name }))
    expect(screen.queryByTestId('deny-scope-min-lock')).not.toBeInTheDocument()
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

  it('steps down past the locked stops to Off with the arrow keys', async () => {
    const data = scoped()
    data.user_added[1] = { ...data.user_added[1], scope: 'trust', scope_min: 'trust' }
    await renderPanel(data)
    const name = i18nT('pages.settings.securityPanel.denyScope.slider_label', { name: NOTED_PATTERN })
    fireEvent.click(screen.getByRole('button', { name }))
    const slider = screen.getByRole('slider', { name })
    fireEvent.keyDown(slider, { key: 'ArrowLeft' })
    fireEvent.keyUp(slider, { key: 'ArrowLeft' })
    await waitFor(() => expect(api.setDeniedCommandScope).toHaveBeenCalledWith('off', ['user-2']))
  })

  it('a click on a locked stop snaps up to the minimum and never turns the rule off', async () => {
    const data = scoped()
    data.user_added[1] = { ...data.user_added[1], scope: 'yolo', scope_min: 'trust' }
    await renderPanel(data)
    const name = i18nT('pages.settings.securityPanel.denyScope.slider_label', { name: NOTED_PATTERN })
    fireEvent.click(screen.getByRole('button', { name }))
    const slider = screen.getByRole('slider', { name })
    // An 18 px knob on a 418 px track: each of the five stops is 100 px apart.
    const rect = vi.spyOn(Element.prototype, 'getBoundingClientRect').mockReturnValue(
      { left: 0, width: 418, top: 0, height: 10, right: 418, bottom: 10, x: 0, y: 0, toJSON: () => ({}) } as DOMRect,
    )
    // Approve for me, a stop the Trust minimum locks.
    fireEvent.pointerDown(slider, { clientX: 209, pointerId: 1 })
    fireEvent.pointerUp(slider, { clientX: 209, pointerId: 1 })
    rect.mockRestore()
    await waitFor(() => expect(api.setDeniedCommandScope).toHaveBeenCalledWith('trust', ['user-2']))
    expect(api.setDeniedCommandScope).not.toHaveBeenCalledWith('off', expect.anything())
  })

  it('a step-down key the slider ignored does not make a later click turn the rule off', async () => {
    const data = scoped()
    data.user_added[1] = { ...data.user_added[1], scope: 'off', scope_min: 'trust' }
    await renderPanel(data)
    const name = i18nT('pages.settings.securityPanel.denyScope.slider_label', { name: NOTED_PATTERN })
    fireEvent.click(screen.getByRole('button', { name }))
    const slider = screen.getByRole('slider', { name })
    // Already at Off: ArrowLeft moves nothing, so the slider reports no change.
    fireEvent.keyDown(slider, { key: 'ArrowLeft' })
    const rect = vi.spyOn(Element.prototype, 'getBoundingClientRect').mockReturnValue(
      { left: 0, width: 418, top: 0, height: 10, right: 418, bottom: 10, x: 0, y: 0, toJSON: () => ({}) } as DOMRect,
    )
    fireEvent.pointerDown(slider, { clientX: 209, pointerId: 1 })
    fireEvent.pointerUp(slider, { clientX: 209, pointerId: 1 })
    rect.mockRestore()
    await waitFor(() => expect(api.setDeniedCommandScope).toHaveBeenCalledWith('trust', ['user-2']))
  })

  it('Set all rules names the stop a policy minimum holds a rule at', async () => {
    const data = scoped()
    // user-1 sits at YOLO with an Approve for me minimum; a pick of Normal sends it there.
    data.user_added[0] = { ...data.user_added[0], scope: 'yolo', scope_min: 'approve_for_me' }
    await renderPanel(data)
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.settings.securityPanel.denyScope.set_all') }))
    const dialog = await screen.findByRole('dialog')
    const slider = within(dialog).getByRole('slider')
    fireEvent.keyDown(slider, { key: 'Home' })
    fireEvent.keyDown(slider, { key: 'ArrowRight' })
    fireEvent.keyUp(slider, { key: 'ArrowRight' })
    expect(within(dialog).getByTestId('deny-scope-set-all-held')).toHaveTextContent(
      i18nT('pages.settings.securityPanel.denyScope.set_all_held', {
        phrase: i18nT('pages.settings.securityPanel.denyScope.stop_phrase_approve_for_me'), count: '1',
      }),
    )
    // The headline counts every rule that changes, the held one included; the
    // held line above breaks it down. 2 change + 4 kept = 6.
    const count = within(dialog).getByTestId('deny-scope-set-all-count')
    expect(count).toHaveTextContent(
      i18nT('pages.settings.securityPanel.denyScope.set_all_count', {
        phrase: i18nT('pages.settings.securityPanel.denyScope.stop_phrase_normal'), changed: '2', total: '6', kept: '4',
      }),
    )
    expect(count.textContent).toMatch(/^Rules that change: 2 of 6, to “.+” unless noted below\. Rules left as they are: 4\.$/)
  })

  it('Set all rules counts a rule sharing a pattern by the stop the server shows', async () => {
    const data = scoped()
    // A built-in the policy holds at YOLO, and an enabled custom rule with its
    // pattern: after Set all to Normal the custom rule writes Trust, yet both
    // rows still show YOLO, the strictest stop for that pattern.
    data.builtins[2] = {
      ...data.builtins[2], enabled: true, scope: 'yolo', scope_min: 'yolo',
      scope_after: { off: 'off', normal: 'yolo', approve_for_me: 'yolo', trust: 'yolo', yolo: 'yolo' },
    }
    data.user_added[0] = {
      ...data.user_added[0], pattern: 'chmod 777.*', scope: 'yolo', scope_min: 'trust',
      scope_after: { off: 'off', normal: 'yolo', approve_for_me: 'yolo', trust: 'yolo', yolo: 'yolo' },
    }
    await renderPanel(data)
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.settings.securityPanel.denyScope.set_all') }))
    const dialog = await screen.findByRole('dialog')
    const slider = within(dialog).getByRole('slider')
    fireEvent.keyDown(slider, { key: 'Home' })
    fireEvent.keyDown(slider, { key: 'ArrowRight' })
    fireEvent.keyUp(slider, { key: 'ArrowRight' })
    // Only the built-in at Trust moves; the shared pair stays at YOLO.
    expect(within(dialog).queryByTestId('deny-scope-set-all-held')).not.toBeInTheDocument()
    expect(within(dialog).getByTestId('deny-scope-set-all-count')).toHaveTextContent(
      i18nT('pages.settings.securityPanel.denyScope.set_all_count', {
        phrase: i18nT('pages.settings.securityPanel.denyScope.stop_phrase_normal'), changed: '1', total: '6', kept: '5',
      }),
    )
  })

  it('Set all rules names the policy for a custom rule whose pattern spells a built-in id', async () => {
    const data = scoped()
    // The built-in at YOLO with a Trust minimum, and an enabled custom rule whose
    // pattern is its id: the server reads both rows through the built-in, so a pick
    // of Normal shows both at Trust, held there by the policy.
    const after = { off: 'off', normal: 'trust', approve_for_me: 'trust', trust: 'trust', yolo: 'yolo' } as const
    const held = { off: false, normal: true, approve_for_me: true, trust: true, yolo: false }
    data.builtins[2] = { ...data.builtins[2], enabled: true, scope: 'yolo', scope_min: 'trust', scope_after: after, scope_after_held: held }
    data.user_added[0] = {
      ...data.user_added[0], pattern: 'local-destructive-chmod-777', scope: 'yolo', scope_min: 'normal',
      scope_after: after, scope_after_held: held,
    }
    await renderPanel(data)
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.settings.securityPanel.denyScope.set_all') }))
    const dialog = await screen.findByRole('dialog')
    const slider = within(dialog).getByRole('slider')
    fireEvent.keyDown(slider, { key: 'Home' })
    fireEvent.keyDown(slider, { key: 'ArrowRight' })
    fireEvent.keyUp(slider, { key: 'ArrowRight' })
    expect(within(dialog).getByTestId('deny-scope-set-all-held')).toHaveTextContent(
      i18nT('pages.settings.securityPanel.denyScope.set_all_held', {
        phrase: i18nT('pages.settings.securityPanel.denyScope.stop_phrase_trust'), count: '2',
      }),
    )
    // The built-in at Trust moves to Normal, and the pair moves from YOLO to Trust.
    expect(within(dialog).getByTestId('deny-scope-set-all-count')).toHaveTextContent(
      i18nT('pages.settings.securityPanel.denyScope.set_all_count', {
        phrase: i18nT('pages.settings.securityPanel.denyScope.stop_phrase_normal'), changed: '3', total: '6', kept: '3',
      }),
    )
  })

  it('Set all rules names the policy only for a stop a policy minimum set', async () => {
    const data = scoped()
    // No policy minimum anywhere: a row the server reads back at Trust after a pick
    // of Normal is counted as changing, never as held by the organization's policy.
    data.user_added[0] = {
      ...data.user_added[0],
      scope_after: { off: 'off', normal: 'trust', approve_for_me: 'trust', trust: 'trust', yolo: 'yolo' },
    }
    await renderPanel(data)
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.settings.securityPanel.denyScope.set_all') }))
    const dialog = await screen.findByRole('dialog')
    const slider = within(dialog).getByRole('slider')
    fireEvent.keyDown(slider, { key: 'Home' })
    fireEvent.keyDown(slider, { key: 'ArrowRight' })
    fireEvent.keyUp(slider, { key: 'ArrowRight' })
    expect(within(dialog).queryByTestId('deny-scope-set-all-held')).not.toBeInTheDocument()
    expect(within(dialog).getByTestId('deny-scope-set-all-count')).toHaveTextContent(
      i18nT('pages.settings.securityPanel.denyScope.set_all_count', {
        phrase: i18nT('pages.settings.securityPanel.denyScope.stop_phrase_normal'), changed: '2', total: '6', kept: '4',
      }),
    )
  })

  it('Set all rules still applies a stop a shared pattern hides from the row', async () => {
    const data = scoped()
    const held = { off: 'off', normal: 'yolo', approve_for_me: 'yolo', trust: 'yolo', yolo: 'yolo' } as const
    // Only the shared pair is on: no row's shown stop changes, but the custom
    // rule's own stop does, so Apply still writes it.
    data.builtins[0] = { ...data.builtins[0], enabled: false, scope: 'off' }
    data.builtins[2] = { ...data.builtins[2], enabled: true, scope: 'yolo', scope_min: 'yolo', scope_after: held }
    data.user_added[0] = { ...data.user_added[0], pattern: 'chmod 777.*', scope: 'yolo', scope_min: 'trust', scope_after: held }
    data.user_added[1] = { ...data.user_added[1], enabled: false, scope: 'off' }
    await renderPanel(data)
    fireEvent.click(screen.getByRole('button', { name: i18nT('pages.settings.securityPanel.denyScope.set_all') }))
    const dialog = await screen.findByRole('dialog')
    const slider = within(dialog).getByRole('slider')
    fireEvent.keyDown(slider, { key: 'Home' })
    fireEvent.keyDown(slider, { key: 'ArrowRight' })
    fireEvent.keyUp(slider, { key: 'ArrowRight' })
    expect(within(dialog).getByTestId('deny-scope-set-all-count')).toHaveTextContent(
      i18nT('pages.settings.securityPanel.denyScope.set_all_count', {
        phrase: i18nT('pages.settings.securityPanel.denyScope.stop_phrase_normal'), changed: '0', total: '6', kept: '6',
      }),
    )
    fireEvent.click(within(dialog).getByRole('button', { name: i18nT('pages.settings.securityPanel.denyScope.apply_all', { stop: 'Normal' }) }))
    await waitFor(() => expect(api.setDeniedCommandScope).toHaveBeenCalledWith('normal', undefined))
  })
})
