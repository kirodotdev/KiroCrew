/**
 * What the card says about the browser's two switches before and after the main one is
 * turned on, and about a switch whose earlier grant lapsed. Both come from the gateway's
 * own reading of the record: `test/test_decisions_browser_sends.py` holds that reading
 * against what the gate then sends, for every record, address and model.
 */
import { describe, it, expect, vi } from 'vitest'
import { cleanup, fireEvent, screen, waitFor } from '@testing-library/react'

import { api, type DecisionsConsentData } from '../../api/client'
import {
  consentOf,
  decisionsSwitch,
  egressNote,
  openPoint,
  pointRow,
  pointsOf,
  renderSection,
  SCOPE_SWITCH,
  stubGateway,
  stubHostedProvider,
} from '../../test/decisionsCardTestUtils'
import { namedCeiling } from '../../test/namedCeiling'
import table from '../../test/fixtures/decisionsGateTable.json'
import en from '../../i18n/locales/en.manual.json'
import { browserEgressLine, judgeLaneNote, readDecisions } from './decisionsPreview'
// Loaded up front for the reason decisionsCard.scopes.test.tsx gives: no case waits on a
// cold lazy chunk.
import './DecisionsPointPanel'
import './DecisionsProviderPicker'

/** Ceiling for the card's reads to land and, for a panel, its lazy boundary to resolve. */
const CARD_DRAWS = namedCeiling('CARD_DRAWS', 5000)

const COPY = en.pages.developer.featurePreviewsTab as Record<string, string>
/** The moved warning's whole text where it names both addresses. */
const movedText = (agreed: string, current: string) => COPY.decisions_endpoint_moved
  + COPY.decisions_endpoint_moved_agreed.replace('{{address}}', agreed)
  + COPY.decisions_endpoint_moved_current.replace('{{address}}', current)
const HOSTED = 'https://api.typesafe.ai/v1/systemone'
const LOCAL = 'http://127.0.0.1:8102/v1/systemone'
const SAGEMAKER = 'sagemaker://decisions?region=us-west-2'
const BOOLS = [true, false]
const SHARES = [0, 50, 100]

/** The card's one view of a consent answer and a share of sessions. */
const viewOf = (body: unknown, share = 100) => readDecisions(body, { decisions: { bucket: share } })

/** The gateway's answer for one record, address and model (`consent.browser_sends`). */
function answer(
  enabled: boolean,
  browser: boolean,
  images: boolean | null,
  address: string,
  takesImages: boolean,
  moved = false,
): DecisionsConsentData {
  const permits = enabled && !moved
  const sagemaker = address === SAGEMAKER
  const granted = sagemaker ? images === true && permits : images !== false
  return consentOf(enabled, {
    endpoint: enabled ? (moved ? 'https://other.example/v1/systemone' : address) : '',
    configured_endpoint: address,
    permits,
    browser,
    browser_images: images ?? !(sagemaker && enabled && !moved),
    browser_sends: { outlines: browser, screenshots: browser && takesImages && granted },
  })
}

/** Which sentence is right for what goes, spelled out rather than read from the card. */
function expected(data: DecisionsConsentData): string {
  const { outlines, screenshots } = data.browser_sends ?? { outlines: false, screenshots: false }
  const verb = data.enabled ? 'agree' : 'start'
  if (!outlines) return data.permits ? 'off' : `${verb}_none`
  if (!data.permits) return screenshots ? `${verb}_both` : `${verb}_outlines`
  if (screenshots) return 'on_both'
  return data.browser_images ? 'on_no_images' : 'on_outlines'
}

const CASES = [HOSTED, LOCAL, SAGEMAKER].flatMap(address =>
  BOOLS.flatMap(enabled =>
    BOOLS.flatMap(moved =>
      BOOLS.flatMap(browser =>
        [null, true, false].flatMap(images =>
          (address === LOCAL ? [false] : BOOLS).flatMap(takesImages =>
            SHARES.map(share => ({ address, enabled, moved, browser, images, takesImages, share })),
          ),
        ),
      ),
    ),
  ),
).filter(c => c.enabled || !c.moved)

describe('the line about the browser switches, for every record, address, model and share', () => {
  it.each(CASES)('$address enabled=$enabled moved=$moved browser=$browser images=$images takes=$takesImages share=$share', c => {
    const data = answer(c.enabled, c.browser, c.images, c.address, c.takesImages, c.moved)
    expect(browserEgressLine(viewOf(data, c.share))).toBe(expected(data))
  })

  it.each(SHARES)('is empty when the administrator refuses the model, at a share of %s', share => {
    expect(browserEgressLine(viewOf(consentOf(true, { permits: false, withdrawn: true }), share))).toBeNull()
  })

  // An earlier gateway reports the two scopes and nothing about the model.
  it.each([
    ['off', { enabled: false }, 'start_both', 'start_none'],
    // Consent for a SageMaker address reads no screenshots by default, and says nothing of this one.
    ['on for another address', { enabled: true, permits: false }, 'agree_both', 'agree_none'],
  ])('predicts no screenshots from a gateway without browser_sends: %s', (_name, body, line, none) => {
    for (const share of SHARES) for (const browser_images of BOOLS) {
      const of = (browser: boolean) => browserEgressLine(viewOf(consentOf(body.enabled, { ...body, browser, browser_images, browser_sends: undefined }), share))
      expect([of(true), of(false)]).toEqual([line, none])
    }
  })

  it('takes the scopes of such a gateway as they are where consent stands', () => {
    const of = (browser: boolean, browser_images: boolean) => browserEgressLine(viewOf(consentOf(true, { browser, browser_images, browser_sends: undefined })))
    expect([of(true, true), of(true, false), of(false, true), of(false, false)]).toEqual(['on_both', 'on_outlines', 'off', 'off'])
  })

  it('is empty for a gateway with no browser scopes', () => {
    expect(browserEgressLine(viewOf(consentOf(true, { browser: undefined, browser_images: undefined, browser_sends: undefined })))).toBeNull()
  })
})

/** The sentence behind each note about the small model. */
const NOTE_COPY = {
  no_switch: 'decisions_judge_lane_note',
  every_loop: 'decisions_judge_lane_note_every_loop',
  chosen_on: 'decisions_judge_lane_note_on',
  automatic_on: 'decisions_judge_lane_note_auto_on',
} as const

/** What each sentence says is sent, `[outlines, screenshots]`: as things are, and once the
 *  reader does what the card says (turns Decisions on, or off and on after a move). */
const SAYS: Record<string, { now?: boolean[]; turned_on?: boolean[] }> = {
  start_both: { now: [false, false], turned_on: [true, true] },
  start_outlines: { now: [false, false], turned_on: [true, false] },
  start_none: { now: [false, false], turned_on: [false, false] },
  agree_both: { now: [false, false], turned_on: [true, true] },
  agree_outlines: { now: [false, false], turned_on: [true, false] },
  agree_none: { now: [false, false], turned_on: [false, false] },
  on_both: { now: [true, true] },
  on_outlines: { now: [true, false] },
  on_no_images: { now: [true, false] },
  off: { now: [false, false] },
  none: { now: [false, false], turned_on: [false, false] },
}

describe('each sentence says what the gate does (test_decisions_gate_table.py writes the table)', () => {
  it.each(table.browser.map(row => ({ ...row, name: JSON.stringify([row.share, row.body]) })))('the browser line: $name', row => {
    const line = browserEgressLine(viewOf(row.body, row.share)) ?? 'none'
    // Dashboard chats send nothing under a policy that refuses the row there, which the line
    // after this one says. This one says what the switches allow anywhere else.
    if (row.refused) expect([row.now, row.turned_on]).toEqual([[false, false], [false, false]])
    else if (row.share === 0) {
      // Nothing goes yet, and the line says what does once the share is raised, which asks
      // nothing: the state of the table that differs in the share alone.
      expect([row.now, row.turned_on]).toEqual([[false, false], [false, false]])
      const raised = table.browser.find(other => other.share === 100 && !other.refused && JSON.stringify(other.body) === JSON.stringify(row.body))
      expect({ now: raised?.now, turned_on: raised?.turned_on }).toMatchObject(SAYS[line])
    } else expect({ now: row.now, turned_on: row.turned_on }).toMatchObject(SAYS[line])
    expect(line === 'none').toBe(row.body.withdrawn)
  })

  it('meets every sentence in the table', () => {
    const met = new Set(table.browser.map(row => browserEgressLine(viewOf(row.body, row.share)) ?? 'none'))
    expect([...met].sort()).toEqual(Object.keys(SAYS).sort())
  })

  /** What the watching-loop panel draws in a state of the table. */
  const judgeState = (row: (typeof table.judge)[number]) => {
    const view = viewOf(row.body)
    const drawn = view.enabled && !view.endpointMoved && !view.withdrawn
    const [point] = readDecisions({ ...row.body, points: [{ id: 'nudge.wake', ...row.row }] }, {}).points
    return { view, drawn, note: judgeLaneNote(point, row.provider, drawn, row.granted) }
  }
  const judgeRows = table.judge.map(row => ({ ...row, name: JSON.stringify([row.provider, row.share, row.model_chosen, row.granted, row.messages_refused, row.row, row.body]) }))

  it.each(judgeRows)('the note about the small model: $name', row => {
    const { drawn, note } = judgeState(row)
    // Drawn exactly while the small model judges, or no reader learns who does.
    expect(note !== null).toBe(row.now.own === 'llm')
    if (note === null || row.both_on === null || row.both_on.own === null) return
    // The step the switches offer, where the card draws one.
    if (row.provider === 'auto') expect([row.now.none, row.both_on.own, row.both_on.none]).toEqual([null, 'jev', 'jev'])
    if (row.provider === 'llm') {
      expect(row.now.none).toBe(drawn && row.granted ? 'llm' : null)
      expect([row.both_on.own, row.both_on.none]).toEqual(['llm', 'llm'])
    }
  })

  // Both directions, for every line that speaks of now rather than of a switch: text that
  // goes has a line that says so, and no line says that text goes, or that none does, in a
  // state where the gate answers otherwise.
  it.each(judgeRows)('no line says more or less than the gate sends: $name', row => {
    const { view, drawn, note } = judgeState(row)
    const lines = {
      // The small model's switch brings its own sentence about these loops with its note.
      own: { no_switch: true, every_loop: true, chosen_on: true, automatic_on: true }[note ?? ''] ?? false,
      none: note === 'every_loop',
    }
    expect(lines.own).toBe(row.now.own === 'llm')
    // Where the switch is drawn, its own position says what goes for these loops.
    if (!drawn) expect(lines.none).toBe(row.now.none !== null)
    else expect(lines.none).toBe(false)
    // The note under the main switch: true once consent stands and the share admits a
    // session, but for the rows a policy refuses, which the line after it takes out.
    const messagesGo = view.enabled && row.body.permits && row.share > 0 && !row.messages_refused
    expect(row.now.messages !== null).toBe(messagesGo)
    // The way out the moved warning gives leads somewhere only where a model is chosen.
    if (view.endpointMoved) expect(row.both_on !== null).toBe(row.model_chosen)
    // A row marked as not allowed sends nothing, to either model.
    if (row.row.status === 'refused') expect([row.now.own, row.now.none, row.both_on?.own ?? null, row.both_on?.none ?? null]).toEqual([null, null, null, null])
    // Lines that say nothing goes: to the decision model, or at a share of 0% to anybody.
    if (view.endpointMoved || !row.model_chosen) expect([row.now.messages, row.now.own === 'jev', row.now.none === 'jev']).toEqual([null, false, false])
    if (row.share === 0) expect(row.now).toEqual({ own: null, none: null, messages: null })
  })

  it('says in each of those lines who gets what, and until when', () => {
    const TO = 'to your model provider'
    const STOP = 'To stop that, stop the loop in its chat.'
    for (const key of ['decisions_judge_lane_note', 'decisions_judge_lane_note_auto_on']) {
      expect(COPY[key]).toContain(TO)
      expect(COPY[key]).toContain(STOP)
    }
    expect(COPY.decisions_judge_lane_note_every_loop).toMatch(/^Watching loops send what they read to your model provider/)
    expect(COPY.decisions_judge_lane_note_every_loop).toContain(`Turning off ${COPY.decisions} stops this for loops with no conditions. To stop the others, stop each loop in its chat.`)
    // A moved address and "No model" stop the decision model alone.
    expect(COPY.decisions_endpoint_moved).toContain('nothing is being sent to the decision model')
    expect(COPY.decisions_provider_none_detail).toContain('nothing is sent to one')
    expect(COPY.decisions_provider_none_detail).toContain('except where what a watching loop reads goes to your model provider, which then decides')
    expect(COPY.decisions_egress_unsampled).toBe(`Raise the share of sessions in ${COPY.decisions_global} to start sending.`)
  })

  /** Every other string of the card that speaks of sending, and why it needs no such row. */
  const ELSEWHERE: Record<string, readonly string[]> = {
    'what a switch, a limit or an option does': [
      'egress', 'egress_local', 'egress_others', 'tool_args', 'tool_args_desc', 'compaction', 'compaction_desc', 'memory_text', 'memory_text_desc', 'history_desc', 'history_desc_summary',
      'history_pointer', 'provider_jev_detail', 'provider_sagemaker_detail',
      'nudge_evidence', 'nudge_evidence_desc', 'nudge_evidence_desc_small', 'nudge_evidence_hint', 'judge_provider_auto_desc',
      'browser', 'browser_desc', 'browser_desc_fast', 'browser_desc_limits', 'browser_images', 'browser_images_desc', 'desktop_app_text_desc', 'desktop_app_text_hint', 'desktop_app_text_guard', 'desktop_app_text_hint_password', 'text_keys', 'text_limits',
    ],
    'held to the table by SAYS above': ['egress_start_both', 'egress_start_outlines', 'egress_agree_both', 'egress_agree_outlines', 'egress_on_both', 'egress_on_outlines', 'egress_on_no_images'],
    'held to the table by the rule above': ['judge_lane_note', 'judge_lane_note_auto_on', 'judge_lane_note_every_loop', 'nudge_evidence_own_small', 'endpoint_moved', 'provider_none_detail', 'point_refused', 'points_refused'],
    'held by test_decisions_gate_table.py or test_decisions_browser_sends.py': ['still_sent', 'browser_images_no_effect'],
    'held by the cards drawn below': ['egress_unsampled', 'egress_images_if_taken'],
    'held by decisionsCard.hold.test.tsx': ['address_changed', 'egress_not_running', 'browser_images_resume'],
    'about one model or address only, or about what was sent before': [
      'configured_blocked_consent', 'custom_loopback_no_key', 'entry_saved_unavailable', 'provider_sagemaker_not_sending', 'runtime_running_off', 'scope_lapsed_memory_text', 'scope_lapsed_nudge_evidence', 'sent_to',
    ],
  }
  it('leaves no string about sending unread', () => {
    const speaks = Object.keys(COPY).filter(key => key.startsWith('decisions_') && typeof COPY[key] === 'string' && /\b(sends?|sent|sending|can go|can still go)\b/i.test(COPY[key]))
    expect(speaks.map(key => key.slice('decisions_'.length)).sort()).toEqual(Object.values(ELSEWHERE).flat().sort())
  })

  it.each(table.recipients.map(row => ({ ...row, name: JSON.stringify([row.scope, row.provider, row.share, row.granted, row.row, row.body]) })))('who gets the text: $name', row => {
    const view = viewOf(row.body)
    const blocked = view.endpointMoved || view.withdrawn
    const drawn = view.enabled && !blocked
    // Only the table of who judges tells who else is judged where no switch is drawn.
    const note = row.scope === 'nudge_evidence' ? judgeLaneNote({ ...row.row, everyLoop: false }, row.provider ?? '', drawn, row.granted) : null
    const said = note === null ? null : COPY[NOTE_COPY[note]]
    // The switch's own first sentence, in the variant the chosen judge draws.
    const first = COPY[`decisions_${row.scope}_desc${row.provider === 'llm' ? '_small' : ''}`]
    const named = first.startsWith('Sends the decision model ') ? 'decision_model' : first.includes('sends your model provider ') ? 'session_provider' : ''
    expect(named).not.toBe('')
    if (row.row.status === 'refused') {
      // The panel says that nothing is sent for it, whatever its switch reads.
      expect([row.recipient, row.recipient_turned_on, said]).toEqual([null, null, null])
      return
    }
    if (row.recipient !== null) expect(row.recipient).toBe(said === null ? 'decision_model' : 'session_provider')
    if (said !== null) expect(row.recipient).toBe('session_provider')
    // A switch that reads off, or is not drawn, while a loop's text goes: a line says so.
    if (row.recipient !== null && !(drawn && row.granted)) {
      const lines = [said, note === 'chosen_on' ? COPY.decisions_nudge_evidence_own_small : null].filter(Boolean).join(' ')
      expect(lines).toMatch(/with its own (wake or quiet )?conditions sends/)
      expect(lines).toContain('To stop that, stop the loop in its chat.')
      if (drawn) expect(lines).toMatch(/even while this is off|while this is off, .* sends this to your model provider/)
      else expect(lines).toContain('sends what it reads to your model provider')
    }
    // Where the page draws the switch, what it says of turning it on.
    if (!view.enabled || blocked) return
    // At a share of 0% nobody gets it yet; the sentence must still name who will.
    const later = row.recipient_turned_on ?? table.recipients.find(other =>
      other.share === 100 && other.scope === row.scope && other.provider === row.provider && other.granted === row.granted && other.row.status !== 'refused' &&
      JSON.stringify(other.body) === JSON.stringify(row.body))?.recipient_turned_on
    expect(later).toBe(named)
    // With the small model chosen, sentence and note name one destination, never two;
    // the other one stands in its own block, about a later change.
    if (row.provider === 'llm') {
      expect(`${COPY.decisions_nudge_evidence} ${first} ${said ?? ''}`).not.toContain('decision model')
      expect(row.recipient === null || row.recipient === named).toBe(true)
    }
    // With Decisions on, the note names nothing that is on already.
    if (view.enabled && said !== null) expect(said).not.toContain('Decisions')
    // The small model's switch is about the loops the gate asks it for, and no others.
    if (row.provider === 'llm') {
      expect(first).toContain('with no wake or quiet conditions of their own')
    }
  })

  /** What the reader has in front of them when they say yes, sentence by sentence. */
  const textOf = (row: (typeof table.later)[number]): string[] => {
    if (row.switch === 'main') return [row.given.address === 'internet' ? COPY.decisions_egress : COPY.decisions_egress_local]
    const small = row.given.judge === 'llm' ? '_small' : ''
    return [`decisions_${row.switch}`, `decisions_${row.switch}_desc${small}`, ...(row.switch === 'nudge_evidence' ? [`decisions_nudge_evidence_hint${small}`] : [])].map(key => COPY[key] ?? '')
  }
  /** Who a sentence names, and for which loops: all of them unless it says which. */
  const namedIn = (text: string): string[] => {
    const who = [
      // The screenshot switch names every address that takes them, this machine's included.
      ...(/the decision model|hosted, on your own SageMaker endpoint or at an address you set/.test(text) ? ['decision_model', 'decision_model_here'] : []),
      ...(/to the model server at the address below, on this machine/.test(text) ? ['decision_model_here'] : []),
      ...(text.includes('your model provider') ? ['session_provider'] : []),
    ]
    const loops = /with no wake or quiet conditions/.test(text) ? ['none'] : ['none', 'own', 'any']
    return who.flatMap(name => loops.map(loop => `${loop} ${name}`))
  }

  // The stored yes holds no recipient and most settings are read live, so a later change can
  // send the text to someone else with no new question. Each of them stands in the text.
  it.each(table.later.map(row => ({ ...row, name: JSON.stringify([row.switch, row.given]) })))('a yes names everyone it can reach later: $name', row => {
    const named = new Set(textOf(row).flatMap(namedIn))
    // The browser's yes outlives Decisions being turned off; the main switch asks again then.
    const reached = row.recipients.map(([loops, who]) => `${loops} ${who}`)
    expect(reached.filter(one => !named.has(one))).toEqual([])
    // And the watching loop's tip claims no more than the yes decides: the row says that loops
    // with conditions of their own go to the model provider with the switch off too.
    if (row.switch === 'nudge_evidence') {
      const tip = COPY[`decisions_nudge_evidence_hint${row.given.judge === 'llm' ? '_small' : ''}`]
      expect(namedIn(tip).filter(one => one.endsWith('session_provider') && !reached.includes(one))).toEqual([])
    }
  })

  it('meets both recipients in the table', () => {
    expect(new Set(table.recipients.map(row => row.recipient))).toEqual(new Set(['decision_model', 'session_provider', null]))
  })

  it('meets every note, and a row that is off beside each lane', () => {
    const notes = table.judge.map(row => judgeState(row).note)
    expect(new Set(notes)).toEqual(new Set(['no_switch', 'every_loop', 'automatic_on', 'chosen_on', null]))
    expect(new Set(table.judge.filter(row => row.row.status === 'off').map(row => row.row.lane))).toEqual(new Set(['jev', 'llm']))
    expect(table.judge.some(row => row.row.status === 'refused') && table.judge.some(row => row.messages_refused)).toBe(true)
  })
})

/** The sentence each answer draws, word for word. */
const START_BOTH = "Turning this on also lets outlines and screenshots of the agent's browser tab be sent. You can turn each off below afterwards."
const START_OUTLINES = "Turning this on also lets outlines of the agent's browser tab be sent, but no screenshots. You can turn outlines off below afterwards."

/** What the switch is described by: the state on its own row by its words, the rest by id. */
const describedBy = () =>
  (decisionsSwitch().getAttribute('aria-describedby') ?? '').split(' ').map(id => {
    const held = document.getElementById(id)?.querySelector('[data-testid="decisions-held-by"]')
    return held ? held.textContent : id
  })

describe("the main switch's own row says why nothing goes while it reads on", () => {
  const NONE = { active: 'none', configured_endpoint: 'none' }
  const REFUSED = { active: 'jev', hosted_permitted: false, provider_permitted: { jev: false } }
  it.each([
    ['the share is 0%', answer(true, true, null, HOSTED, true), 0, {}, 'decisions_state_zero_share'],
    ['no model is chosen', { ...answer(true, true, null, HOSTED, true), configured_endpoint: 'none' }, 100, NONE, 'decisions_state_no_model'],
    ['the address moved', answer(true, true, null, HOSTED, true, true), 100, {}, 'decisions_state_moved'],
    ['the address moved, at a share of 0%', answer(true, true, null, HOSTED, true, true), 0, {}, 'decisions_state_moved'],
    ['the model is refused', answer(true, true, null, HOSTED, true), 100, REFUSED, 'decisions_state_not_allowed'],
    ['nothing holds it', answer(true, true, null, HOSTED, true), 100, {}, null],
    ['Decisions is off, at a share of 0%', answer(false, true, null, HOSTED, true), 0, {}, null],
    ['Decisions is off and no model is chosen', { ...answer(false, true, null, HOSTED, true), configured_endpoint: 'none' }, 100, NONE, null],
  ])('%s', async (_name, data, share, provider, key) => {
    cleanup()
    stubGateway(data, { decisions: { bucket: share } })
    stubHostedProvider({ configured_endpoint: data.configured_endpoint, ...provider })
    renderSection()
    await waitFor(() => expect(screen.queryByTestId('decisions-provider-hosted-entry')).not.toBeNull(), CARD_DRAWS)
    await waitFor(() => expect(screen.queryByTestId('decisions-held-by')?.textContent ?? null).toBe(key === null ? null : COPY[key]), CARD_DRAWS)
    const held = screen.queryByTestId('decisions-held-by')
    if (held === null) return
    expect(held.closest('[data-setting-label]')?.contains(decisionsSwitch())).toBe(true)
    expect(describedBy()[0]).toBe(held.textContent)
    // The switch keeps its name, and stays free to be turned off.
    expect(decisionsSwitch().getAttribute('aria-disabled')).not.toBe('true')
  })
})

describe('the card draws that line under the note', () => {
  it.each([
    ['off, both', answer(false, true, null, HOSTED, true), START_BOTH],
    ['off, a recorded no to screenshots', answer(false, true, false, HOSTED, true), START_OUTLINES],
    ['off, a SageMaker endpoint', answer(false, true, null, SAGEMAKER, true), START_OUTLINES],
    ['off, a recorded no to outlines', answer(false, false, null, HOSTED, true), COPY.decisions_egress_start_none],
    ['on, a recorded no to outlines', answer(true, false, null, HOSTED, true), COPY.decisions_egress_browser_off],
    ['moved, both', answer(true, true, null, HOSTED, true, true), COPY.decisions_egress_agree_both],
    ['moved, a SageMaker endpoint', answer(true, true, null, SAGEMAKER, true, true), COPY.decisions_egress_agree_outlines],
    ['moved, a recorded no to outlines', answer(true, false, null, HOSTED, true, true), COPY.decisions_egress_agree_none],
    ['on, both', answer(true, true, null, HOSTED, true), COPY.decisions_egress_on_both],
    ['on, no screenshots', answer(true, true, false, HOSTED, true), COPY.decisions_egress_on_outlines],
    ['on, a model that reads no images', answer(true, true, null, LOCAL, false), COPY.decisions_egress_on_no_images],
  ])('%s', async (_name, data, line) => {
    cleanup()
    stubGateway(data)
    stubHostedProvider({ configured_endpoint: data.configured_endpoint, loopback: data.configured_endpoint === LOCAL })
    renderSection()
    const drawn = await screen.findByTestId('decisions-browser-line', {}, CARD_DRAWS)
    await waitFor(() => expect(drawn.textContent).toBe(line), CARD_DRAWS)
  })

  it.each([
    ['off, both', { enabled: false }, START_BOTH, true],
    ['on, both', { enabled: true }, COPY.decisions_egress_on_both, true],
    ['on for another address', { enabled: true, permits: false }, COPY.decisions_egress_agree_both, true],
    ['off, a no to screenshots', { enabled: false, browser_images: false }, START_BOTH, true],
    ['on for another address, a no to screenshots', { enabled: true, permits: false, browser_images: false }, COPY.decisions_egress_agree_both, true],
    ['on, a no to screenshots', { enabled: true, browser_images: false }, COPY.decisions_egress_on_outlines, false],
    ['on, a no to outlines', { enabled: true, browser: false }, COPY.decisions_egress_browser_off, false],
  ])('for an earlier gateway names what its scopes allow: %s', async (_name, body, line, images) => {
    cleanup()
    stubGateway(consentOf(body.enabled, { ...body, configured_endpoint: HOSTED, browser_sends: undefined }))
    stubHostedProvider()
    renderSection()
    const drawn = await screen.findByTestId('decisions-browser-line', {}, CARD_DRAWS)
    await waitFor(() => expect(drawn.textContent).toBe(images ? `${line} ${COPY.decisions_egress_images_if_taken}` : line), CARD_DRAWS)
    expect(COPY.decisions_egress_images_if_taken).toBe('Screenshots are sent only to a model that takes them.')
  })

  it.each([
    ['both', answer(true, true, null, HOSTED, true, true), COPY.decisions_egress_agree_both],
    ['outlines alone', answer(true, true, false, HOSTED, true, true), COPY.decisions_egress_agree_outlines],
    ['outlines alone, a model that reads no images', answer(true, true, null, LOCAL, false, true), COPY.decisions_egress_agree_outlines],
    ['neither', answer(true, false, null, HOSTED, true, true), COPY.decisions_egress_agree_none],
  ])('after the address moved, says so and how to agree under the switch: %s', async (_name, data, line) => {
    cleanup()
    stubGateway(data)
    stubHostedProvider({ configured_endpoint: data.configured_endpoint, loopback: data.configured_endpoint === LOCAL })
    renderSection()
    const moved = await screen.findByTestId('decisions-endpoint-moved', {}, CARD_DRAWS)
    expect(moved.textContent).toBe(
      movedText('https://other.example/v1/systemone', data.configured_endpoint),
    )
    // The warning, then what agreeing starts, then the note, now with its condition.
    const note = moved.nextElementSibling
    expect(note?.id).toBe('decisions-egress-note')
    const egress = egressNote(COPY, data.configured_endpoint === LOCAL)
    await waitFor(() => expect(note?.textContent).toBe(`${line}${COPY.decisions_egress_after_agreeing}${egress}`), CARD_DRAWS)
    // The switch reads on, is free to be turned off, and is described by both.
    expect(decisionsSwitch().getAttribute('aria-checked')).toBe('true')
    expect(decisionsSwitch().getAttribute('aria-disabled')).not.toBe('true')
    expect(describedBy()).toEqual([COPY.decisions_state_moved, moved.id, note?.id])
    // The warning says how to agree, so no line repeats it.
    expect(COPY.decisions_endpoint_moved).toContain('Turn this off and on again to agree to the new address.')
    expect(line).not.toContain('off and on again')
    expect(line).toContain('gree')
  })

  it.each([
    ['a user name, a password, a query and a fragment', 'https://reader:hunter2@old.example:8443/v1/systemone?key=hunter2#hunter2', 'https://old.example:8443/v1/systemone'],
    ['a SageMaker address', 'sagemaker://old?region=eu-west-1&key=hunter2', 'sagemaker://old?region=eu-west-1'],
    ["an edition's entry", 'edition://house', 'House model'],
    ['none recorded', '', null],
    ['no address', 'reader:hunter2@old.example', null],
    ['one that differs only in what is not shown', `${HOSTED}?key=hunter2`, null],
  ])('names the address agreed to earlier without what may be secret: %s', async (_name, endpoint, shown) => {
    cleanup()
    stubGateway({ ...answer(true, true, null, HOSTED, true, true), endpoint })
    stubHostedProvider({ configured_endpoint: HOSTED, entries: [{ id: 'house', label: 'House model' }] })
    renderSection()
    const moved = await screen.findByTestId('decisions-endpoint-moved', {}, CARD_DRAWS)
    const text = shown === null
      ? COPY.decisions_endpoint_moved
      : movedText(shown, HOSTED)
    await waitFor(() => expect(moved.textContent).toBe(text), CARD_DRAWS)
    expect(document.body.innerHTML).not.toContain('hunter2')
  })

  it.each([
    ['off', answer(false, true, null, HOSTED, true), START_BOTH],
    ['on', answer(true, true, null, HOSTED, true), COPY.decisions_egress_on_both],
    ['on, for a model on this machine', answer(true, true, null, LOCAL, false), COPY.decisions_egress_on_no_images],
    ['on for another address', answer(true, true, null, HOSTED, true, true), COPY.decisions_egress_agree_both],
  ])('at a share of 0%% says how to start, and still what the consent allows: %s', async (name, data, said) => {
    cleanup()
    stubGateway(data, { decisions: { bucket: 0 } })
    stubHostedProvider({ configured_endpoint: data.configured_endpoint, loopback: data.configured_endpoint === LOCAL })
    renderSection()
    const line = await screen.findByTestId('decisions-browser-line', {}, CARD_DRAWS)
    const note = line.closest('#decisions-egress-note')
    expect(line.textContent).toBe(said)
    const local = data.configured_endpoint === LOCAL
    const text = name === 'on for another address' ? `${said}${COPY.decisions_egress_after_agreeing}${egressNote(COPY, local)}` : egressNote(COPY, local, said)
    await waitFor(() => expect(note?.textContent).toBe(`${COPY.decisions_egress_unsampled}${text}`), CARD_DRAWS)
    expect(screen.getByTestId('decisions-zero-share').textContent).toBe(COPY.decisions_egress_unsampled)
    expect(decisionsSwitch().getAttribute('aria-describedby')).toContain(note?.id)
  })

  it.each([
    ['no model is chosen', { active: 'none', configured_endpoint: 'none' }, 'none', COPY.decisions_provider_none_detail, 'decisions_state_no_model'],
    ['the administrator refuses the chosen one', { active: 'jev', hosted_permitted: false, provider_permitted: { jev: false } }, HOSTED, '', 'decisions_state_not_allowed'],
  ])('after the address moved, gives no way out that leads nowhere: %s', async (_name, provider, configured, said, state) => {
    cleanup()
    stubGateway({ ...answer(true, true, null, HOSTED, true, true), configured_endpoint: configured })
    stubHostedProvider(provider)
    renderSection()
    const note = await waitFor(() => {
      const found = document.getElementById('decisions-egress-note')
      expect(found?.textContent).toBe(said)
      return found
    }, CARD_DRAWS)
    // Off would drop every saved agreement, and on would be held: neither is advised.
    expect(screen.queryByTestId('decisions-endpoint-moved')).toBeNull()
    expect(describedBy()).toEqual([COPY[state], note?.id])
    expect(decisionsSwitch().getAttribute('aria-checked')).toBe('true')
    expect(decisionsSwitch().getAttribute('aria-disabled')).not.toBe('true')
  })

  it.each([100, 0])('says nothing is on its way to a refused model at a share of 0%% (share %s)', async share => {
    cleanup()
    stubGateway(consentOf(true, { permits: false, withdrawn: true }), { decisions: { bucket: share } })
    renderSection()
    // With a session to ask, another surface can still send under the recorded consent.
    await waitFor(() => expect(document.getElementById('decisions-egress-note')?.textContent).toBe(share === 0 ? '' : egressNote(COPY, false)), CARD_DRAWS)
  })

  it.each([
    ['off', false],
    ['on', true],
  ])('says that dashboard chats send nothing for the browser where the policy refuses it, with Decisions %s', async (_name, enabled) => {
    cleanup()
    const data = answer(enabled, true, null, HOSTED, true)
    const points = pointsOf(enabled, false, false).map(row => (row.id === 'browser.step' ? { ...row, status: 'refused' } : row))
    stubGateway({ ...data, points })
    stubHostedProvider()
    renderSection()
    const refused = await screen.findByTestId('decisions-points-refused', {}, CARD_DRAWS)
    expect(refused.textContent).toBe(COPY.decisions_points_refused)
    expect(refused.closest('#decisions-egress-note')?.textContent).toBe(`${egressNote(COPY, false, enabled ? COPY.decisions_egress_on_both : START_BOTH)}${COPY.decisions_points_refused}`)
    expect(COPY.decisions_points_refused).toContain(`“${COPY.decisions_status_refused}”`)
    const row = pointRow('Browser steps: pick and check')
    expect(row.textContent).toContain(COPY.decisions_status_refused)
    openPoint('Browser steps: pick and check')
    expect((await screen.findByTestId('decisions-point-refused', {}, CARD_DRAWS)).textContent).toBe(COPY.decisions_point_refused)
    // The owner's own answer stays theirs to change.
    expect(screen.queryByRole('switch', { name: SCOPE_SWITCH.browser }) !== null).toBe(enabled)
  })

  it('draws no warning and no condition while consent stands, or with Decisions off', async () => {
    for (const data of [answer(true, true, null, HOSTED, true), answer(false, true, null, HOSTED, true)]) {
      cleanup()
      stubGateway(data)
      stubHostedProvider()
      renderSection()
      await screen.findByTestId('decisions-browser-line', {}, CARD_DRAWS)
      expect(screen.queryByTestId('decisions-endpoint-moved')).toBeNull()
      expect(screen.queryByTestId('decisions-after-agreeing')).toBeNull()
    }
  })

  it('draws none while no model is chosen', async () => {
    cleanup()
    stubGateway(consentOf(false, { configured_endpoint: 'none' }))
    stubHostedProvider({ active: 'none', configured_endpoint: 'none' })
    renderSection()
    await screen.findByText(COPY.decisions_no_model_note, {}, CARD_DRAWS)
    expect(screen.queryByTestId('decisions-browser-line')).toBeNull()
  })
})

const PANEL: Record<string, string> = {
  memory_text: 'Which recalled memories reach the prompt',
  nudge_evidence: 'Quiet check-ins: wake or skip',
}

async function openSwitch(point: string, scope: string) {
  await waitFor(() => expect(pointRow(point)).toBeInTheDocument(), CARD_DRAWS)
  openPoint(point)
  return screen.findByRole('switch', { name: SCOPE_SWITCH[scope] }, CARD_DRAWS)
}

describe('a switch whose earlier grant lapsed says why it is off', () => {
  it.each(Object.keys(PANEL))('%s, on its own panel alone', async scope => {
    cleanup()
    stubGateway(consentOf(true, { lapsed_scopes: [scope] }))
    renderSection()
    const toggle = await openSwitch(PANEL[scope], scope)
    expect(toggle.getAttribute('aria-checked')).toBe('false')
    expect(screen.getByTestId('decisions-scope-lapsed').textContent).toBe(COPY[`decisions_scope_lapsed_${scope}`])
    const other = scope === 'memory_text' ? 'nudge_evidence' : 'memory_text'
    await openSwitch(PANEL[other], other)
    expect(screen.queryByTestId('decisions-scope-lapsed')).toBeNull()
  })

  /** What a screen reader hears of a point's row, after its name. */
  const described = (scope: string) =>
    document.getElementById(pointRow(PANEL[scope]).getAttribute('aria-describedby') ?? '')?.textContent ?? ''

  it.each(Object.keys(PANEL))('%s, on its row in the list, in words and to a screen reader', async scope => {
    cleanup()
    stubGateway(consentOf(true, { lapsed_scopes: [scope] }))
    renderSection()
    const mark = await screen.findByTestId('decisions-row-lapsed', {}, CARD_DRAWS)
    expect(pointRow(PANEL[scope]).contains(mark)).toBe(true)
    expect(mark.textContent).toBe(COPY.decisions_point_ok_lapsed)
    expect(described(scope)).toMatch(new RegExp(` ${COPY.decisions_point_ok_lapsed}$`))
  })

  it.each([
    ['never on', consentOf(true)],
    ['on again', consentOf(true, { memory_text: true, lapsed_scopes: ['memory_text'] })],
    ['Decisions off', consentOf(false, { lapsed_scopes: ['memory_text'] })],
    ['the address moved', consentOf(true, { permits: false, lapsed_scopes: ['memory_text'] })],
  ])('its row says nothing where its panel says nothing: %s', async (_name, data) => {
    cleanup()
    stubGateway(data)
    renderSection()
    await waitFor(() => expect(pointRow(PANEL.memory_text)).toBeInTheDocument(), CARD_DRAWS)
    expect(screen.queryByTestId('decisions-row-lapsed')).toBeNull()
    expect(described('memory_text')).not.toContain(COPY.decisions_point_ok_lapsed)
  })

  it('says nothing to an owner who never turned it on, or who has turned it on again', async () => {
    for (const data of [consentOf(true), consentOf(true, { memory_text: true, lapsed_scopes: ['memory_text'] })]) {
      cleanup()
      stubGateway(data)
      renderSection()
      await openSwitch(PANEL.memory_text, 'memory_text')
      expect(screen.queryByTestId('decisions-scope-lapsed')).toBeNull()
    }
  })
})

describe('the screenshot switch agrees with the line when the model reads no images', () => {
  it.each([
    ['a model that reads none', answer(true, true, null, LOCAL, false), true],
    ['a model that reads them', answer(true, true, null, HOSTED, true), false],
    ['a recorded no', answer(true, true, false, LOCAL, false), false],
  ])('%s', async (_name, data, said) => {
    cleanup()
    stubGateway(data)
    renderSection()
    await openSwitch('Browser steps: pick and check', 'browser')
    const line = screen.queryByTestId('decisions-browser-images-no-effect')
    expect(line?.textContent ?? null).toBe(said ? COPY.decisions_browser_images_no_effect : null)
    const toggle = screen.getByRole('switch', { name: SCOPE_SWITCH.browser_images })
    // The stored answer shows and stays the owner's to take back, whatever the model takes.
    expect(toggle.getAttribute('aria-checked')).toBe(String(data.browser_images))
    if (said) expect(toggle.getAttribute('aria-describedby')).toContain(line?.id)
    const save = vi.spyOn(api, 'saveDecisionsScope').mockResolvedValue(data)
    fireEvent.click(toggle)
    await waitFor(() => expect(save).toHaveBeenCalledWith('browser_images', !data.browser_images, data.configured_endpoint))
    save.mockRestore()
  })
})

describe('the browser switch keeps the run check in its tip, and no other row does', () => {
  it.each([
    ['browser', 'Browser steps: pick and check', COPY.decisions_browser_hint],
    ['memory_text', PANEL.memory_text, null],
  ])('%s', async (scope, point, hint) => {
    cleanup()
    stubGateway(consentOf(true))
    renderSection()
    const toggle = await openSwitch(point, scope)
    const tip = toggle.closest('[data-setting-label]')?.querySelector('[data-settings-hint] button')
    expect(tip?.getAttribute('title') ?? null).toBe(hint)
    // The recalled-memory switch says where the check is explained.
    if (hint === null) expect(COPY.decisions_memory_text_desc).toContain('run check is on (off by default; see Browser steps)')
    else expect(hint).toMatch(/off by default: see Decisions in the user guide\.$/i)
  })

  it('names the run check by what it does, never by its config key', () => {
    expect(Object.keys(COPY).filter(key => COPY[key].includes?.('task_judge'))).toEqual([])
  })

  it('names the two that can get a loop\'s text by one name each', () => {
    const panel = Object.keys(COPY).filter(key => /^decisions_(judge_|nudge_|.*nudge_wake|status_judged|scope_lapsed_nudge)/.test(key))
    expect(panel.length).toBeGreaterThan(18)
    expect(panel.filter(key => /\bjev\b|small model|small-model|\bthe judge\b|current (model )?provider/i.test(COPY[key]))).toEqual([])
  })

  it('opens with what the run check is for', () => {
    expect(COPY.decisions_browser_hint.startsWith('After a Fast mode run, the decision model can check whether the goal was met')).toBe(true)
  })
})

describe('each switch that sends free text says it in three blocks', () => {
  it.each([
    ['browser', 'Browser steps: pick and check', 'decisions_browser_desc', 'decisions_browser_desc_limits', 'decisions_browser_desc_fast'],
    ['compaction', 'Which tool calls a compaction would keep (measured only)', 'decisions_compaction_desc', 'decisions_text_limits'],
    ['memory_text', PANEL.memory_text, 'decisions_memory_text_desc', 'decisions_text_limits'],
  ])('%s: what is sent, what can still go, what happens to a key', async (scope, point, sent, limits, ...more: string[]) => {
    cleanup()
    stubGateway(consentOf(true))
    renderSection()
    const toggle = await openSwitch(point, scope)
    const description = document.getElementById(toggle.getAttribute('aria-describedby') ?? '')
    const blocks = [...(description?.querySelectorAll('span.block') ?? [])].map(b => b.textContent ?? '')
    const said = (key: string) => COPY[key].split('{{productName}}').join('Kiro Crew')
    expect(blocks).toEqual([said(sent), ...more.map(said), said(limits), said('decisions_text_keys')])
  })

  it.each([
    ['auto', '', ''],
    ['llm', '_small', ` ${COPY.decisions_nudge_evidence_own_small}`],
  ])('the watching loop with %s: two paragraphs on the row, the rest in the tip', async (provider, small, own) => {
    cleanup()
    stubGateway(consentOf(true, { points: pointsOf(true, false, false, provider, false) }), { decisions: { bucket: 100, nudge_wake: { provider } } })
    renderSection()
    const toggle = await openSwitch(PANEL.nudge_evidence, 'nudge_evidence')
    const description = document.getElementById(toggle.getAttribute('aria-describedby') ?? '')
    expect([...(description?.querySelectorAll('span.block') ?? [])].map(b => b.textContent)).toEqual([
      `${COPY[`decisions_nudge_evidence_desc${small}`]}${own}`,
      COPY.decisions_text_keys,
    ])
    const tip = toggle.closest('[data-setting-label]')?.querySelector('[data-settings-hint] button')
    expect(tip?.getAttribute('title')).toBe(`${COPY[`decisions_nudge_evidence_hint${small}`]} ${COPY.decisions_nudge_evidence_loop} ${COPY.decisions_text_limits}`)
    // Short enough to read before the answer, and the comments' authors are on the row.
    if (provider === 'auto') expect(description?.textContent?.split(' ').length).toBeLessThan(72)
    expect(description?.textContent).toContain('comments and reviews with their authors')
  })

  it.each([
    ['browser', 'Browser steps: pick and check'],
    ['compaction', 'Which tool calls a compaction would keep (measured only)'],
    ['memory_text', PANEL.memory_text],
    ['nudge_evidence', PANEL.nudge_evidence],
  ])('%s: says nothing of keys for an older gateway, which can send one whole', async (scope, point) => {
    for (const [body, said] of [[{ browser_sends: undefined }, false], [{}, true]] as const) {
      cleanup()
      stubGateway(consentOf(true, body))
      renderSection()
      const toggle = await openSwitch(point, scope)
      const text = document.getElementById(toggle.getAttribute('aria-describedby') ?? '')?.textContent ?? ''
      expect(text).toContain('Sends the decision model')
      expect(text.includes(COPY.decisions_text_keys)).toBe(said)
    }
  })

  it('says what is sent first, then the default, then Fast mode in a block of its own', () => {
    expect(COPY.decisions_browser_desc_fast.startsWith('In Fast mode, ')).toBe(true)
    const text = COPY.decisions_browser_desc
    expect(text.startsWith('Sends the decision model')).toBe(true)
    expect(text.endsWith('On by default once a decision model is on. Turn it off and the browser works exactly as before.')).toBe(true)
  })
})

/** `gate.judge_lane`: the owner's pick, or on Automatic the decision model once armed. */
const judgeLane = (provider: string, armed: boolean) =>
  provider === 'llm' ? 'llm' : provider === 'jev' || armed ? 'jev' : 'llm'

describe('the note about the small model follows the rule that picks the lane', () => {
  const RECORDS = ['auto', 'llm', 'jev'].flatMap(provider =>
    BOOLS.flatMap(enabled => BOOLS.flatMap(granted => (enabled ? BOOLS : [false]).map(moved => ({ provider, enabled, granted: enabled && granted, moved })))),
  )
  it.each(RECORDS)('$provider enabled=$enabled granted=$granted moved=$moved', ({ provider, enabled, granted, moved }) => {
    const lane = judgeLane(provider, enabled && !moved && granted)
    const drawn = enabled && !moved
    const note = judgeLaneNote({ lane, status: 'active', everyLoop: false }, provider, drawn)
    expect(judgeLaneNote({ lane, status: 'off', everyLoop: false }, provider, drawn)).toBeNull()
    // Where no switch is drawn, the gateway's word on every loop picks the note; elsewhere not.
    expect(judgeLaneNote({ lane, status: 'active', everyLoop: true }, provider, drawn)).toBe(note === 'no_switch' ? 'every_loop' : note)
    // Turning both switches on moves the lane exactly where the note says it does.
    const moves = lane === 'llm' && !moved && judgeLane(provider, true) === 'jev'
    expect(note).toBe(lane !== 'llm' ? null : !drawn ? 'no_switch' : moves ? 'automatic_on' : 'chosen_on')
    // A switch that reads on: the gateway's word on every loop says which of them send.
    if (drawn && note) {
      expect(judgeLaneNote({ lane, status: 'active', everyLoop: false }, provider, drawn, true)).toBe('no_switch')
      expect(judgeLaneNote({ lane, status: 'active', everyLoop: true }, provider, drawn, true)).toBe(note)
    }
  })

  it.each([
    ['auto', false, [], 'decisions_judge_lane_note_auto_on'],
    ['auto', false, ['nudge_evidence'], 'decisions_judge_lane_note_auto_on'],
    ['auto', true, [], null],
    ['llm', false, ['nudge_evidence'], 'decisions_judge_lane_note_on'],
    ['llm', true, [], 'decisions_judge_lane_note_on'],
    ['jev', false, ['nudge_evidence'], null],
  ])('%s, switch on: %s, lapsed: %s', async (provider, granted, lapsed_scopes, key) => {
    cleanup()
    stubGateway(
      consentOf(true, { nudge_evidence: granted, lapsed_scopes, points: pointsOf(true, false, false, provider, granted) }),
      { decisions: { bucket: 100, nudge_wake: { provider } } },
    )
    renderSection()
    await waitFor(() => expect(pointRow(PANEL.nudge_evidence)).toBeInTheDocument(), CARD_DRAWS)
    openPoint(PANEL.nudge_evidence)
    await screen.findByRole('switch', { name: SCOPE_SWITCH.nudge_evidence }, CARD_DRAWS)
    const note = screen.queryByTestId('decisions-judge-lane-note')
    expect(note?.textContent ?? null).toBe(key === null ? null : COPY[key])
    expect(screen.queryByTestId('decisions-scope-lapsed') !== null).toBe(lapsed_scopes.length > 0)
  })
})
