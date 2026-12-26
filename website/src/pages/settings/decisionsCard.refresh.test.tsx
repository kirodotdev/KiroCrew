/**
 * Every write that changes what the Decisions card says shows on the card once it lands.
 *
 * The card writes its lines from three reads that never go stale on their own. Here a fake
 * gateway answers all three from one saved state, with each point row taken from the table
 * the real gate writes (`test/test_decisions_gate_table.py`). Each case makes one write on
 * the rendered card, or changes the state elsewhere and sends the frame the gateway would,
 * and then holds every line, note, title and warning to the table's row for the new state.
 */
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { onlineManager, QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'

import { api, type DecisionsConsentData } from '../../api/client'
import { invalidateRefreshQueries } from '../../hooks/useWebSocket'
import { consentOf, decisionsSwitch, openPoint, pointRow, SCOPE_SWITCH, stubGateway } from '../../test/decisionsCardTestUtils'
import table from '../../test/fixtures/decisionsGateTable.json'
import { namedCeiling } from '../../test/namedCeiling'
import en from '../../i18n/locales/en.manual.json'
import { FeaturePreviewsSection } from './FeaturePreviewsSection'
import './DecisionsPointPanel'
import './DecisionsProviderPicker'

/** Ceiling for the card to draw a new state: its reads, and a panel behind a lazy boundary. */
const CARD_DRAWS = namedCeiling('CARD_DRAWS', 5000)
const COPY = en.pages.developer.featurePreviewsTab as Record<string, string>
const HOSTED = 'https://api.typesafe.ai/v1/systemone'
const LOCAL = 'http://127.0.0.1:8104/v1/systemone'
const WATCHING = 'Quiet check-ins: wake or skip'
const LAYA = {
  id: 'laya', name: 'Laya', model: 'laya', default_port: 8104, jev_relative_pct: 67, hard_relative_pct: 47,
  peak_ram_gb: 6, recommended_total_ram_gb: 24, p50_secs: 0.17, p95_secs: 0.51, download_bytes: 846_207_419,
}

interface Saved {
  enabled: boolean
  agreed: string
  configured: string
  share: number
  judge: string
  judgeModel: string
  tier: string
  history: number
  granted: Record<string, boolean>
  /** The points the administrator's policy refuses, by scope. */
  refused: string[]
}

const START: Saved = {
  enabled: true, agreed: HOSTED, configured: HOSTED, share: 100, judge: 'auto', judgeModel: '', tier: '', history: 0,
  refused: [],
  granted: { tool_args: false, compaction: false, memory_text: false, nudge_evidence: false, desktop_text: false, desktop_app_text: false, browser: true, browser_images: true },
}

let saved: Saved
/** The gate's own row for a scope in the saved state. Shares other than 0 and 100 are one case. */
function gateRow(scope: string) {
  const permits = saved.enabled && saved.agreed === saved.configured
  const row = table.recipients.find(r =>
    r.scope === scope && (r.row.status === 'refused') === saved.refused.includes(scope) &&
    r.provider === (scope === 'nudge_evidence' ? saved.judge : null) &&
    r.share === (saved.share === 0 || saved.share === 100 ? saved.share : 50) &&
    r.granted === (saved.enabled ? saved.granted[scope] : scope === 'browser' && saved.granted.browser) &&
    r.body.enabled === saved.enabled && r.body.permits === permits && !r.body.withdrawn)
  if (!row) throw new Error(`the gate table has no row for ${scope} in ${JSON.stringify(saved)}`)
  return row
}

function consentBody(): DecisionsConsentData {
  const images = saved.configured === HOSTED
  const browserGoes = saved.granted.browser
  const body = consentOf(saved.enabled, {
    ...saved.granted,
    endpoint: saved.enabled ? saved.agreed : '',
    configured_endpoint: saved.configured,
    permits: saved.enabled && saved.agreed === saved.configured,
    history_budget_chars: saved.history,
    browser_sends: { outlines: browserGoes, screenshots: browserGoes && saved.granted.browser_images && images },
  })
  const scopes: Record<string, string> = { 'compaction.keep': 'compaction', 'memory.recall': 'memory_text', 'nudge.wake': 'nudge_evidence', 'browser.step': 'browser' }
  const points = body.points?.map(point => {
    const scope = scopes[point.id]
    if (scope === undefined) return { ...point, status: saved.share === 0 || !body.permits ? 'off' : point.status }
    const { status, lane } = gateRow(scope).row
    const every_loop = lane === 'llm' && status === 'active' && body.permits && saved.granted.nudge_evidence
    return { ...point, status, ...(lane === null ? {} : { lane, every_loop }) }
  })
  return { ...body, points } as DecisionsConsentData
}

const sent = () => saved.enabled && saved.agreed === saved.configured && saved.share > 0
const configBody = () => ({
  decisions: {
    bucket: saved.share, model_route_derive: true, model_route: { simple: saved.tier },
    nudge_wake: { provider: saved.judge, llm_model: saved.judgeModel },
  },
})
const providerBody = () => ({
  presets: [LAYA], active: saved.configured === HOSTED ? 'jev' : saved.configured === 'none' ? 'none' : 'laya', configured_endpoint: saved.configured,
  loopback: saved.configured === LOCAL, hosted_permitted: true, local_permitted: true,
  // A policy refuses this model on the dashboard alone, so another surface still sends.
  still_sending: sent() ? { surfaces: ['slack'], unbound: false } : null,
})

let client: QueryClient
beforeEach(() => {
  saved = structuredClone(START)
  stubGateway({ enabled: true })
  vi.spyOn(api, 'getDecisionsConsent').mockImplementation(async () => consentBody())
  vi.spyOn(api, 'kirocrewConfig').mockImplementation(async () => configBody() as never)
  vi.spyOn(api, 'getDecisionsProvider').mockImplementation(async () => providerBody() as never)
  vi.spyOn(api, 'system').mockResolvedValue({ mem_total_gb: 32 } as never)
  vi.spyOn(api, 'models').mockResolvedValue([{ model_name: 'auto' }, { model_name: 'example-model' }] as never)
  vi.spyOn(api, 'saveDecisionsConsent').mockImplementation(async value => {
    saved.enabled = value === true
    if (saved.enabled) saved.agreed = saved.configured
    else for (const scope of ['tool_args', 'compaction', 'memory_text', 'nudge_evidence', 'desktop_text', 'desktop_app_text']) saved.granted[scope] = false
    return consentBody()
  })
  vi.spyOn(api, 'saveDecisionsScope').mockImplementation(async (scope, value) => {
    saved.granted[scope] = value
    return consentBody()
  })
  vi.spyOn(api, 'saveDecisionsHistoryBudget').mockImplementation(async chars => {
    saved.history = chars
    return consentBody()
  })
  vi.spyOn(api, 'patchConfig').mockImplementation(async (path, value) => {
    if (path === 'decisions.bucket') saved.share = value as number
    else if (path === 'decisions.nudge_wake.provider') saved.judge = value as string
    else if (path === 'decisions.nudge_wake.llm_model') saved.judgeModel = value as string
    else if (path === 'decisions.model_route.simple') saved.tier = value as string
    else throw new Error(`unexpected config write ${path}`)
    return configBody() as never
  })
  vi.spyOn(api, 'saveDecisionsProvider').mockImplementation(async preset => {
    saved.configured = preset === 'laya' ? LOCAL : HOSTED
    return providerBody() as never
  })
})

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
})

/** The sentence about the browser's switches, from what the gate sends now and once agreed. */
function browserLine(): string | undefined {
  // No model is chosen, so no address waits for a yes: the card says that none runs.
  if (saved.configured === 'none') return undefined
  const body = consentBody()
  const row = table.browser.find(r =>
    !r.refused &&
    r.share === (saved.share === 100 ? 100 : 50) &&
    (['enabled', 'permits', 'browser', 'browser_images'] as const).every(name => r.body[name] === body[name]) && !r.body.withdrawn &&
    JSON.stringify(r.body.browser_sends) === JSON.stringify(body.browser_sends))
  if (!row) throw new Error(`the gate table has no browser row for ${JSON.stringify(saved)}`)
  const [outlines, screenshots] = body.permits ? row.now : row.turned_on
  if (body.permits) {
    if (!outlines) return COPY.decisions_egress_browser_off
    if (screenshots) return COPY.decisions_egress_on_both
    return saved.granted.browser_images ? COPY.decisions_egress_on_no_images : COPY.decisions_egress_on_outlines
  }
  const verb = saved.enabled ? 'agree' : 'start'
  return COPY[`decisions_egress_${verb}_${!outlines ? 'none' : screenshots ? 'both' : 'outlines'}`]
}

/** What the open watching-loop panel and the card above it must say in the saved state. */
function expected() {
  const row = gateRow('nudge_evidence')
  const small = saved.judge === 'llm'
  const permits = saved.enabled && saved.agreed === saved.configured
  const moved = saved.enabled && !permits
  return {
    line: browserLine(),
    zero: saved.share === 0 && saved.configured !== 'none' ? COPY.decisions_egress_unsampled : undefined,
    moved: moved && saved.configured !== 'none',
    refused: saved.refused.length > 0 && saved.configured !== 'none',
    stillSent: sent(),
    note: row.recipient !== 'session_provider' ? null : COPY[`decisions_judge_lane_note${!permits ? '' : small ? '_on' : '_auto_on'}`],
    title: permits ? COPY.decisions_nudge_evidence : null,
    first: permits ? COPY[`decisions_nudge_evidence_desc${small ? '_small' : ''}`] : null,
    granted: permits ? String(saved.granted.nudge_evidence) : null,
    // An "off" that stops only some of what is sent says so in its own description, and
    // only while that text goes: not at a share of 0%.
    either: permits && small && row.recipient === 'session_provider',
    // Who else the yes covers, under the text for the judge that is set.
    later: permits ? `${COPY[`decisions_nudge_evidence_hint${small ? '_small' : ''}`]} ${COPY.decisions_nudge_evidence_loop} ${COPY.decisions_text_limits}` : null,
    row: row.row.status,
  }
}

function shown() {
  const panel = screen.getByRole('tabpanel')
  const toggle = panel.querySelector('[data-setting-id] [role="switch"]')
  const described = document.getElementById(toggle?.getAttribute('aria-describedby') ?? '')
  const word = pointRow(WATCHING).textContent ?? ''
  return {
    line: screen.queryByTestId('decisions-browser-line')?.textContent,
    zero: screen.queryByTestId('decisions-zero-share')?.textContent,
    moved: screen.queryByTestId('decisions-endpoint-moved') !== null,
    refused: screen.queryByTestId('decisions-points-refused') !== null,
    stillSent: screen.queryByTestId('decisions-still-sending') !== null,
    note: screen.queryByTestId('decisions-judge-lane-note')?.textContent ?? null,
    title: panel.querySelector('[data-setting-id]')?.getAttribute('data-setting-label') ?? null,
    first: [COPY.decisions_nudge_evidence_desc, COPY.decisions_nudge_evidence_desc_small].find(text => described?.textContent?.startsWith(text)) ?? null,
    granted: toggle?.getAttribute('aria-checked') ?? null,
    later: toggle?.closest('[data-setting-id]')?.querySelector('[data-settings-hint] button')?.getAttribute('title') ?? null,
    either: (described?.textContent ?? '').includes(COPY.decisions_nudge_evidence_own_small),
    row: word.endsWith('Off') ? 'off' : word.endsWith(COPY.decisions_status_refused) ? 'refused' : word.endsWith('Needs your OK') ? 'needs_scope' : 'active',
  }
}

async function settled() {
  await waitFor(() => expect(shown()).toEqual(expected()), CARD_DRAWS)
}

async function open(start: Partial<Saved>) {
  Object.assign(saved, start)
  // The dashboard's own default: nothing goes stale by itself.
  client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity } } })
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter><FeaturePreviewsSection /></MemoryRouter>
    </QueryClientProvider>,
  )
  await waitFor(() => expect(pointRow(WATCHING)).toBeInTheDocument(), CARD_DRAWS)
  openPoint(WATCHING)
  await screen.findByText('Who decides whether to wake', {}, CARD_DRAWS)
  await settled()
}

const share = (value: number) => {
  const slider = document.querySelector('input[type="range"]') as HTMLInputElement
  fireEvent.change(slider, { target: { value: String(value) } })
  fireEvent.pointerUp(slider)
}
const pick = async (name: string, option: string) => {
  fireEvent.click(await screen.findByRole('combobox', { name }))
  fireEvent.click(await screen.findByRole('option', { name: option }))
}
const flip = async (point: string, name: string) => {
  openPoint(point)
  const toggle = await screen.findByRole('switch', { name }, CARD_DRAWS)
  await waitFor(() => expect(toggle.getAttribute('aria-disabled')).not.toBe('true'), CARD_DRAWS)
  fireEvent.click(toggle)
}
const BROWSER = 'Browser steps: pick and check'
const TURN = "Model for the turn's difficulty"

const ADDRESS = { configured: LOCAL }
const WRITES: Array<[string, Partial<Saved>, () => unknown]> = [
  ['the main switch, off', {}, () => fireEvent.click(decisionsSwitch())],
  ['the main switch, on', { enabled: false, agreed: '' }, () => fireEvent.click(decisionsSwitch())],
  ['the main switch, off after the address moved', ADDRESS, () => fireEvent.click(decisionsSwitch())],
  ['the share, up from 0%', { share: 0 }, () => share(40)],
  ['the share, down to 0%', {}, () => share(0)],
  ['the share, up from 0% with the small model', { share: 0, judge: 'llm' }, () => share(100)],
  ['the judge, to the small model', {}, () => pick('Who decides whether to wake', COPY.decisions_judge_provider_llm)],
  ['the judge, from the small model to Automatic', { judge: 'llm' }, () => pick('Who decides whether to wake', COPY.decisions_judge_provider_auto)],
  ['the judge, to Jev', {}, () => pick('Who decides whether to wake', COPY.decisions_judge_provider_jev)],
  ['the judge, at 0%', { share: 0 }, () => pick('Who decides whether to wake', COPY.decisions_judge_provider_llm)],
  ["the judge's model", { judge: 'llm' }, () => pick('Model at your model provider', 'example-model')],
  ['the watching-loop switch, on', {}, () => flip(WATCHING, SCOPE_SWITCH.nudge_evidence)],
  ['the watching-loop switch, on with the small model', { judge: 'llm' }, () => flip(WATCHING, SCOPE_SWITCH.nudge_evidence)],
  ['the watching-loop switch, off', { granted: { ...START.granted, nudge_evidence: true } }, () => flip(WATCHING, SCOPE_SWITCH.nudge_evidence)],
  ['the outline switch', {}, () => flip(BROWSER, SCOPE_SWITCH.browser)],
  ['the screenshot switch', {}, () => flip(BROWSER, SCOPE_SWITCH.browser_images)],
  ['the recalled-memory switch', {}, () => flip('Which recalled memories reach the prompt', SCOPE_SWITCH.memory_text)],
  ['the compaction switch', {}, () => flip('Which tool calls a compaction would keep', SCOPE_SWITCH.compaction)],
  ['the sub-agent task switch', {}, () => flip(TURN, SCOPE_SWITCH.tool_args)],
  ['the history limit', {}, () => {
    const box = document.querySelector('input[type="number"]') as HTMLInputElement
    fireEvent.change(box, { target: { value: '4000' } })
    fireEvent.blur(box)
  }],
  ['the decision model', {}, async () => {
    fireEvent.click(await screen.findByRole('radio', { name: /Laya/ }))
    fireEvent.click(screen.getByRole('button', { name: /^Use / }))
  }],
]

describe('a write on the card shows in every line it changes', () => {
  it.each(WRITES)('%s', async (_name, start, write) => {
    await open(start)
    const before = JSON.stringify(saved)
    await write()
    await waitFor(() => expect(JSON.stringify(saved)).not.toBe(before), CARD_DRAWS)
    openPoint(WATCHING)
    await settled()
  })
})

describe('a write that waits names the address it was clicked for', () => {
  const history = () => {
    const box = document.querySelector('input[type="number"]') as HTMLInputElement
    fireEvent.change(box, { target: { value: '4000' } })
    fireEvent.blur(box)
  }
  it.each<[string, Partial<Saved>, () => unknown, () => { mock: { calls: unknown[][] } }]>([
    ['the main switch', { enabled: false, agreed: '' }, () => fireEvent.click(decisionsSwitch()), () => vi.mocked(api.saveDecisionsConsent)],
    ['the compaction switch', {}, () => flip('Which tool calls a compaction would keep', SCOPE_SWITCH.compaction), () => vi.mocked(api.saveDecisionsScope)],
    ['the screenshot switch', {}, () => flip(BROWSER, SCOPE_SWITCH.browser_images), () => vi.mocked(api.saveDecisionsScope)],
    ['the sub-agent task switch', {}, () => flip(TURN, SCOPE_SWITCH.tool_args), () => vi.mocked(api.saveDecisionsScope)],
    ['the history limit', {}, history, () => vi.mocked(api.saveDecisionsHistoryBudget)],
  ])('%s', async (_name, start, write, call) => {
    await open(start)
    onTestFinished(() => onlineManager.setOnline(true))
    onlineManager.setOnline(false)
    await write()
    await waitFor(() => expect(client.isMutating()).toBe(1), CARD_DRAWS)
    expect(call().mock.calls).toHaveLength(0)
    // Another window moved to a model on this machine and agreed to it: that answer lands first.
    Object.assign(saved, { enabled: true, configured: LOCAL, agreed: LOCAL })
    act(() => {
      client.setQueriesData({ predicate: q => (q.state.data as { permits?: boolean } | undefined)?.permits !== undefined }, consentBody())
    })
    await waitFor(() => expect(screen.getByTestId('decisions-sent-to').textContent).toContain(LOCAL), CARD_DRAWS)
    onlineManager.setOnline(true)
    await waitFor(() => expect(call().mock.calls).toHaveLength(1), CARD_DRAWS)
    expect(call().mock.calls[0].at(-1)).toBe(HOSTED)
  })
})

describe('a change made elsewhere shows once the gateway announces it', () => {
  const ELSEWHERE: Array<[string, Partial<Saved>, Partial<Saved>]> = [
    ['the share, raised from 0%', { share: 0 }, { share: 100 }],
    ['the judge', {}, { judge: 'llm' }],
    ['the address', {}, ADDRESS],
    ['the model, to none', {}, { configured: 'none' }],
    ['the policy, refusing the browser', {}, { refused: ['browser'] }],
    ['the policy, refusing the watching loop with the small model', { judge: 'llm' }, { refused: ['nudge_evidence'] }],
    ['the policy, allowing the watching loop again', { refused: ['nudge_evidence'] }, { refused: [] }],
    ['the main switch, turned off in another window', {}, { enabled: false, agreed: '' }],
  ]
  it.each(ELSEWHERE)('%s', async (_name, start, change) => {
    await open(start)
    Object.assign(saved, change)
    invalidateRefreshQueries(client, ['decisions'])
    await settled()
  })
})

describe('a history limit being typed as the address moves', () => {
  it('is sent for the address that was shown as the typing began, so the gateway can refuse it', async () => {
    await open({})
    const box = () => document.querySelector('input[type="number"]') as HTMLInputElement
    fireEvent.change(box(), { target: { value: '400' } })
    // Another window picks the local model, and consent goes with it.
    Object.assign(saved, { configured: LOCAL, agreed: LOCAL })
    invalidateRefreshQueries(client, ['decisions'])
    await settled()
    fireEvent.change(box(), { target: { value: '4000' } })
    fireEvent.blur(box())
    await waitFor(() => expect(api.saveDecisionsHistoryBudget).toHaveBeenCalledWith(4000, HOSTED), CARD_DRAWS)
  })
})

describe('what still goes out from another surface', () => {
  it('is not said of a new address from the answer about the one before', async () => {
    await open({})
    expect(screen.queryByTestId('decisions-still-sending')).not.toBeNull()
    // The consent read answers for the new address first; the provider read has not yet.
    vi.spyOn(api, 'getDecisionsProvider').mockImplementation(() => new Promise(() => {}))
    Object.assign(saved, ADDRESS)
    invalidateRefreshQueries(client, ['decisions'])
    await waitFor(() => expect(screen.queryByTestId('decisions-endpoint-moved')).not.toBeNull(), CARD_DRAWS)
    expect(screen.queryByTestId('decisions-still-sending')).toBeNull()
  })
})
