/**
 * Why the decision model gets nothing, in every state the two gateway answers can be in.
 * One function names the reason (`decisionsHold`), and the badge on the main switch's row
 * and the note under it both follow it: no state may show a badge for one reason and a
 * note that says messages are on their way.
 */
import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, screen, waitFor } from '@testing-library/react'

import { api } from '../../api/client'
import { ApiError } from '../../api/apiError'
import type { DecisionsProviderData, DecisionsRuntimeState } from '../../api/client/decisions'
import { consentOf, decisionsSwitch, openPoint, pointRow, renderSection, SCOPE_SWITCH, stubGateway } from '../../test/decisionsCardTestUtils'
import { namedCeiling } from '../../test/namedCeiling'
import en from '../../i18n/locales/en.manual.json'
import './DecisionsPointPanel'
import './DecisionsProviderPicker'

const CARD_DRAWS = namedCeiling('CARD_DRAWS', 5000)
const COPY = en.pages.developer.featurePreviewsTab as Record<string, string>
const HOSTED = 'https://api.typesafe.ai/v1/systemone'
const LOCAL = 'http://127.0.0.1:8102/v1/systemone'
const SAGEMAKER = 'sagemaker://decisions?region=us-west-2'
const ENTRY = 'edition://team'

const preset = { id: 'laya', label: 'Laya', hf_id: '', quality_pct: 90, quality_pct_hard: 80, latency_ms: 100, ram_gb: 4, recommended_total_ram_gb: 8, port: 8102, installed: true, downloaded: true }
const runtimeOf = (state: DecisionsRuntimeState, id = 'laya') => ({ preset: id, state, port: 8102, bytes_done: 0, bytes_total: 0, error: '' })
const entryOf = (available: boolean) => ({ id: 'team', label: 'Team model', description: '', consent_text: '', position: 'first', available, reason: '', action: null })
const local = (more: Record<string, unknown>) => ({ active: 'laya', configured_endpoint: LOCAL, loopback: true, ...more })

/** Each answer of the provider read, and what then holds the model back on its own. */
const MODELS: Array<[string, Record<string, unknown>, string | null]> = [
  ['hosted', { active: 'jev', configured_endpoint: HOSTED }, null],
  ['hosted, refused', { active: 'none', configured_endpoint: HOSTED, hosted_permitted: false, provider_permitted: { jev: false } }, 'not_allowed'],
  ['no model', { active: 'none', configured_endpoint: 'none' }, 'no_model'],
  ['an address set by hand', { active: 'custom', configured_endpoint: 'https://model.example/v1' }, null],
  ['a local address set by hand', { active: 'custom', configured_endpoint: 'http://127.0.0.1:9/v1', loopback: true }, null],
  ['SageMaker', { active: 'sagemaker', configured_endpoint: SAGEMAKER }, null],
  ['SageMaker, refused', { active: 'none', configured_endpoint: SAGEMAKER, configured_refused: true, provider_permitted: { sagemaker: false } }, 'not_allowed'],
  ['an edition model', { active: 'team', configured_endpoint: ENTRY, saved_entry: 'team', entries: [entryOf(true)], provider_permitted: { team: true } }, null],
  ['an edition model, not available', { active: 'none', configured_endpoint: ENTRY, saved_entry: 'team', entries: [entryOf(false)], provider_permitted: { team: true } }, 'unavailable'],
  ['an edition model, refused', { active: 'none', configured_endpoint: ENTRY, saved_entry: 'team', entries: [entryOf(false)], provider_permitted: { team: false } }, 'not_allowed'],
  ['a local preset, refused', local({ provider_permitted: { laya: false }, runtime: runtimeOf('running') }), 'not_allowed'],
  ['a local preset this machine cannot run', local({ runtime: runtimeOf('idle', ''), host_glibc: { found: '2.17', required: '2.28' } }), 'unavailable'],
  ['a local preset, from an older gateway', local({}), null],
  ['a local preset, another one running', local({ runtime: runtimeOf('running', 'other') }), 'not_answering'],
  ['a local preset, idle', local({ runtime: runtimeOf('idle') }), 'not_answering'],
  ...(['downloading', 'installing', 'starting'] as const).map((state): [string, Record<string, unknown>, string] => [`a local preset, ${state}`, local({ runtime: runtimeOf(state) }), 'preparing']),
  ['a local preset, failed', local({ runtime: runtimeOf('error') }), 'failed'],
  ['a local preset, running', local({ runtime: runtimeOf('running') }), null],
  ['a local preset, running on another port', local({ runtime: { ...runtimeOf('running'), port: 8103 } }), 'not_answering'],
]
/** The gateway folds a refusal, and an edition model that is not available, into `withdrawn`. */
const WITHDRAWS = (name: string, own: string | null) => own === 'not_allowed' || name === 'an edition model, not available'

const CASES = MODELS.flatMap(([name, provider, own]) =>
  [true, false].flatMap(enabled => (enabled ? [false, true] : [false]).flatMap(moved => [0, 100].map(share => ({ name, provider, own, enabled, moved, share })))))

/** The gate's verdict, as `gate.preset_answers` gives it: the preset runs, on that port. */
const servingOf = ({ runtime }: Record<string, unknown>) => {
  const status = runtime as ReturnType<typeof runtimeOf> | undefined
  return status === undefined ? undefined : status.preset === 'laya' && status.state === 'running' && status.port === 8102
}

function stub(provider: Record<string, unknown>, consent: Record<string, unknown>, enabled: boolean, share = 100) {
  stubGateway(consentOf(enabled, { configured_endpoint: provider.configured_endpoint as string, loopback: provider.loopback === true, serving: servingOf(provider), ...consent }), { decisions: { bucket: share } })
  const answer = { presets: [preset], loopback: false, hosted_permitted: true, local_permitted: true, sagemaker_available: true, sagemaker_permitted: true, ...provider } as unknown as DecisionsProviderData
  vi.spyOn(api, 'getDecisionsProvider').mockResolvedValue(answer)
  vi.spyOn(api, 'getDecisionsLocalRuntime').mockResolvedValue({ runtime: answer.runtime, installed: [] } as never)
}
const note = () => document.getElementById('decisions-egress-note')
const settled = () => waitFor(() => expect(document.querySelector('[data-provider-option], [data-testid="decisions-provider-hosted-entry"]')).not.toBeNull(), CARD_DRAWS)

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

describe('the badge and the note give one reason, in every state', () => {
  it.each(CASES)('$name, enabled=$enabled moved=$moved share=$share', async ({ name, provider, own, enabled, moved, share }) => {
    const withdrawn = WITHDRAWS(name, own)
    stub(provider, { permits: enabled && !moved && !withdrawn, withdrawn }, enabled, share)
    renderSection()
    await settled()
    const held = own === 'preparing' || own === 'failed' || own === 'not_answering'
    const first = held ? null : own
    const reason = first ?? (moved ? 'moved' : share === 0 ? 'zero_share' : own)
    await waitFor(() => expect(screen.queryByTestId('decisions-held-by')?.textContent ?? null).toBe(enabled && reason ? COPY[`decisions_state_${reason}`] : null), CARD_DRAWS)

    const text = note()?.textContent ?? ''
    const saysSent = text.includes(COPY.decisions_egress) || text.includes(COPY.decisions_egress_local)
    // Nobody sends to a model that is not available, or to none.
    if (own === 'unavailable' || own === 'no_model') expect(saysSent).toBe(false)
    // A local model that does not run: the note is there, under the line that qualifies it.
    const down = screen.queryByTestId('decisions-model-down')
    expect(down !== null).toBe(enabled && held)
    if (down) expect(text.indexOf(COPY.decisions_egress_not_running)).toBeLessThan(text.indexOf(COPY.decisions_egress_local))
    // The list and the way to end it stand exactly where a line introduces them.
    expect(screen.queryByTestId('decisions-egress-list') !== null).toBe(saysSent)
    expect(screen.queryByTestId('decisions-egress-stop') !== null).toBe(saysSent)
    // Nothing holds it: the note stands with no reservation.
    if (reason === null) expect(saysSent).toBe(true)
  })
})

describe('what a poll of a model being prepared says', () => {
  it('is newer than the provider answer: a failed start reads as failed', async () => {
    stub(local({ runtime: runtimeOf('starting') }), {}, true)
    vi.spyOn(api, 'getDecisionsLocalRuntime').mockResolvedValue({ runtime: runtimeOf('error'), installed: ['laya'] } as never)
    renderSection()
    await waitFor(() => expect(screen.getByTestId('decisions-held-by').textContent).toBe(COPY.decisions_state_failed), CARD_DRAWS)
  })
})

describe('the note is about the address the switch authorizes', () => {
  it.each([
    ['hosted now, the provider answer still local', HOSTED, false, local({ runtime: runtimeOf('running') }), 'decisions_egress'],
    ['local now, the provider answer still hosted', LOCAL, true, { active: 'jev', configured_endpoint: HOSTED, loopback: false }, 'decisions_egress_local'],
  ])('%s', async (_name, address, loopback, provider, key) => {
    stub(provider, { configured_endpoint: address, loopback }, false)
    const save = vi.spyOn(api, 'saveDecisionsConsent').mockResolvedValue(consentOf(true) as never)
    renderSection()
    await settled()
    await waitFor(() => expect(note()?.textContent).toContain(COPY[key]), CARD_DRAWS)
    fireEvent.click(decisionsSwitch())
    await waitFor(() => expect(save).toHaveBeenCalledWith(true, address), CARD_DRAWS)
  })

  it('an older gateway gives no such answer: the provider answer counts, for the same address alone', async () => {
    stub(local({ runtime: runtimeOf('running') }), { loopback: undefined }, false)
    renderSection()
    await waitFor(() => expect(note()?.textContent).toContain(COPY.decisions_egress_local), CARD_DRAWS)
  })
})

describe('turning outlines back on also lets screenshots go', () => {
  it.each([
    ['outlines off, screenshots still on', false, true, true],
    ['both off', false, false, false],
    ['outlines on', true, true, false],
  ])('%s', async (_name, browser, images, said) => {
    stub({ active: 'jev', configured_endpoint: HOSTED }, { browser, browser_images: images, browser_sends: { outlines: browser, screenshots: browser && images } }, true)
    renderSection()
    await waitFor(() => expect(pointRow('Browser steps: pick and check')).toBeInTheDocument(), CARD_DRAWS)
    openPoint('Browser steps: pick and check')
    const toggle = await screen.findByRole('switch', { name: SCOPE_SWITCH.browser }, CARD_DRAWS)
    const line = screen.queryByTestId('decisions-browser-images-resume')
    expect(line?.textContent ?? null).toBe(said ? COPY.decisions_browser_images_resume : null)
    if (line) expect(toggle.getAttribute('aria-describedby')?.split(' ')).toContain(line.id)
  })
})

describe('a yes is for the address the switch was shown for', () => {
  const WATCHING = 'Which recalled memories reach the prompt'
  it.each([
    [false, true, ['memory_text', true, LOCAL]],
    [true, false, ['memory_text', false, LOCAL]],
  ])('from %s to %s names it', async (granted, _value, sent) => {
    stub({ active: 'custom', configured_endpoint: LOCAL, loopback: true }, { memory_text: granted }, true)
    const save = vi.spyOn(api, 'saveDecisionsScope').mockResolvedValue(consentOf(true) as never)
    renderSection()
    await waitFor(() => expect(pointRow(WATCHING)).toBeInTheDocument(), CARD_DRAWS)
    openPoint(WATCHING)
    fireEvent.click(await screen.findByRole('switch', { name: SCOPE_SWITCH.memory_text }, CARD_DRAWS))
    await waitFor(() => expect(save).toHaveBeenCalledWith(...sent), CARD_DRAWS)
  })

  it('refused because it moved in another window: the card reads again, shows the new one and says why', async () => {
    stub({ active: 'custom', configured_endpoint: LOCAL, loopback: true }, {}, true)
    vi.spyOn(api, 'saveDecisionsScope').mockImplementation(async () => {
      stub({ active: 'jev', configured_endpoint: HOSTED }, {}, true)
      throw new ApiError(409, 'changed', JSON.stringify({ error: 'changed', code: 'decisions_consent_endpoint_changed' }))
    })
    renderSection()
    await waitFor(() => expect(pointRow(WATCHING)).toBeInTheDocument(), CARD_DRAWS)
    openPoint(WATCHING)
    fireEvent.click(await screen.findByRole('switch', { name: SCOPE_SWITCH.memory_text }, CARD_DRAWS))
    expect((await screen.findByTestId('decisions-save-error', {}, CARD_DRAWS)).textContent).toContain(COPY.decisions_address_changed)
    await waitFor(() => expect(screen.getByTestId('decisions-sent-to').textContent).toContain(HOSTED), CARD_DRAWS)
  })
})
