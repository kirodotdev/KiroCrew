/**
 * Fixtures and queries shared by decisionsCard.test.tsx, decisionsCard.scopes.test.tsx and
 * decisionsCard.deriveGate.test.tsx: the section render, the main and tool-argument
 * switches, the gateway's consent payload and point rows, the ceiling for a point's panel
 * to draw, and the stub for the gateway reads every case starts from.
 */
import { vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { MemoryRouter } from 'react-router-dom'
import { api, type DecisionsConsentData } from '../api/client'
import { FeaturePreviewsSection } from '../pages/settings/FeaturePreviewsSection'
import { namedCeiling } from './namedCeiling'

/** Rendered through the whole section, because that is where the card ships. */
export function renderSection(path = '/') {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const view = render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[path]}><FeaturePreviewsSection /></MemoryRouter>
    </QueryClientProvider>,
  )
  // The client too, so a test can play a live policy change through its reads.
  return Object.assign(view, { client })
}

/** The card's own switch. Named in full so "Decisions" cannot match another row. */
export const decisionsSwitch = () => screen.getByRole('switch', { name: 'Decisions' })

export const ENDPOINT = 'https://api.typesafe.ai/v1/systemone'

/**
 * The point rows the gateway projects, in the order its registry lists them.
 *
 * Spelled out here rather than derived, because what the card must do with them is
 * exactly to draw whatever arrives: a test that built these from the same table the
 * card reads would assert nothing about the projection.
 */
export const pointsOf = (
  enabled: boolean,
  compaction = false,
  memoryText = false,
  judgeProvider = 'auto',
  nudgeEvidence = false,
  browser = true,
  desktopText = false,
  desktopAppText = false,
) => {
  const granted: Record<string, boolean> = {
    compaction,
    memory_text: memoryText,
    nudge_evidence: nudgeEvidence,
    browser,
    desktop_text: desktopText,
    desktop_app_text: desktopAppText,
  }
  const status = (scope: string | null) =>
    !enabled ? 'off' : scope && !granted[scope] ? 'needs_scope' : 'active'
  // The gate's own resolution, not a second reading of the switch: `auto` picks Jev
  // when Jev is ARMED -- consent plus this point's scope -- and the small model
  // otherwise, so a pinned lane is honoured and `auto` follows the grant.
  const jevArmed = enabled && nudgeEvidence
  const judgeLane =
    judgeProvider === 'jev' ? 'jev' : judgeProvider === 'llm' ? 'llm' : jevArmed ? 'jev' : 'llm'
  return [
    { id: 'skills.select', needs_scope: null, status: status(null) },
    { id: 'message.steer', needs_scope: null, status: status(null) },
    { id: 'model.route', needs_scope: null, status: status(null) },
    { id: 'compaction.keep', needs_scope: 'compaction', status: status('compaction') },
    { id: 'memory.recall', needs_scope: 'memory_text', status: status('memory_text') },
    // The judge, whose row the gateway resolves from the LANE as well as the keystone.
    // Its small-model lane needs neither the endpoint consent nor a scope, so that lane
    // reports active with the switch off. The Jev lane sends this point's own evidence,
    // so it runs only on the `nudge_evidence` scope, and `auto` resolves the same way
    // the gate's own resolver does -- against whether Jev is ARMED, which is consent
    // plus that grant. Present here because this fixture stands in for the gateway's
    // `DECISION_POINT_NAMES` projection, and a fixture that omits a shipped point lets
    // its row and its switch go untested -- which is how the missing switch reached QA.
    {
      id: 'nudge.wake',
      needs_scope: 'nudge_evidence',
      lane: judgeLane,
      status: judgeLane === 'jev' ? status('nudge_evidence') : 'active',
      every_loop: judgeLane === 'llm' && jevArmed,
    },
    // The browser point. Its outline scope is the one the gateway reports granted when
    // the keystone does not mention it, so the fixture's default is `true`.
    { id: 'browser.step', needs_scope: 'browser', status: status('browser') },
    // The desktop agent's addressee check, on its strict scope.
    { id: 'voice.addressed', needs_scope: 'desktop_text', status: status('desktop_text') },
    // Its fast runs, on a strict scope of their own.
    { id: 'computer.task', needs_scope: 'desktop_app_text', status: status('desktop_app_text') },
  ]
}

/** A consent payload as the gateway returns it, bound to the default endpoint. */
export const consentOf = (enabled: boolean, overrides: Partial<DecisionsConsentData> = {}): DecisionsConsentData => ({
  enabled,
  endpoint: enabled ? ENDPOINT : '',
  configured_endpoint: ENDPOINT,
  permits: enabled,
  // The tool-argument egress scope a sub-agent start's routing question needs. FALSE
  // by default here on purpose: that is what a keystone recorded before the scope
  // existed reads as, and it is the state the overwhelming majority of consented
  // installs are in.
  tool_args: false,
  // The whole-transcript egress scope, false by default for the same reason: it is
  // what a keystone recorded before the scope existed reads as, and no narrower yes
  // grants it.
  compaction: false,
  // And the recalled-memory scope, false on the same terms.
  memory_text: false,
  // The wake judge's evidence scope, false on the same terms.
  nudge_evidence: false,
  // What is said near the desktop agent, false on the same terms.
  desktop_text: false,
  // The text of the window a fast desktop run works in, false on the same terms.
  desktop_app_text: false,
  // The browser point's two scopes: both on by default once consent stands.
  browser: true,
  browser_images: true,
  browser_sends: { outlines: true, screenshots: true },
  lapsed_scopes: [],
  points: pointsOf(
    enabled,
    overrides.compaction === true,
    overrides.memory_text === true,
    overrides.nudge_evidence === true,
    false,
    overrides.browser !== false,
    overrides.desktop_text === true,
    overrides.desktop_app_text === true,
  ),
  ...overrides,
})

/** The row for one point, by the plain-words name the reader sees. */
export const pointRow = (name: string) =>
  screen.getByRole('tab', {
    name: new RegExp(name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'i'),
  })

/** Open a point's own panel. Highlighting is not selection: nothing else moves. */
export const openPoint = (name: string) => fireEvent.click(pointRow(name))

/**
 * Ceiling for the point panel to draw, behind the React.lazy DecisionsPointPanel boundary.
 * `openPoint` is a bare click and returns before that panel draws, so the first read of
 * the panel after it waits under this ceiling.
 */
export const PANEL_DRAWS = namedCeiling('PANEL_DRAWS', 5000)

/** The accessible name of each scope's consent switch, as the card labels it. */
export const SCOPE_SWITCH: Record<string, string> = {
  tool_args: 'Also send sub-agent tasks so the decision model can pick their model',
  compaction: 'Also send the conversation and tool-call inputs so the decision model can score compaction',
  memory_text:
    'Also send snippets of recalled memories so the decision model can drop the ones that do not help',
  nudge_evidence: 'Also send what a loop reads from the session or pull request it watches',
  desktop_text:
    'Also send what Kiro Crew hears on the desktop so the decision model can tell whether it was meant for it',
  desktop_app_text:
    'Also send the text of the app window so the decision model can do short desktop tasks fast. It acts without asking at each step, and stops before send, buy, delete or sign-in',
  browser: "Send outlines of the agent's browser tab",
  browser_images: "Also send screenshots of the agent's browser tab",
}

/** The tool-argument consent switch, on `model.route`'s panel. */
export const toolArgsSwitch = () => screen.getByRole('switch', { name: SCOPE_SWITCH.tool_args })

/**
 * The config with `decisions.model_route_derive` on: the only state in which a
 * sub-agent start is routed, so the only one in which the card draws the switch above.
 * A case that opens that switch passes it to `stubGateway`.
 */
export const DERIVE_ON_CONFIG = { decisions: { bucket: 100, model_route_derive: true } }

/**
 * Stub all three reads: the governance answer that decides whether the card is
 * drawn, the keystone (or a rejection), and the config's bucket.
 *
 * `decisions_enabled: true` is the ungoverned default every case assumes —
 * a case that wants the withdrawn state passes `decisions_enabled: false` and gets the
 * administrator's notice in place of the card's controls.
 */
export function stubGateway(
  consent: DecisionsConsentData | (Partial<DecisionsConsentData> & { enabled: boolean }) | Error,
  config: unknown = { decisions: { bucket: 100 } },
  dashboard: unknown = { decisions_enabled: true },
) {
  vi.spyOn(api, 'dashboardConfig').mockResolvedValue(dashboard as never)
  vi.spyOn(api, 'kirocrewConfig').mockResolvedValue(config as never)
  // Names only, which is all the vault ever hands back: the card shows set or unset
  // and never holds the credential. Stubbed in every case so no test reaches the
  // network for a field most of them do not open.
  vi.spyOn(api, 'secretsList').mockResolvedValue({ names: [] } as never)
  // The KAS engine card shares this section; answered so its own read-failure
  // notice does not add a second alert beside this card's.
  vi.spyOn(api, 'kasBundleStatus').mockResolvedValue({
    enabled: false,
    pinned_version: '0.66.33',
    runs_version: '0.66.33',
    installed: null,
    installing: false,
    progress: { done: 0, total: 0 },
    error: '',
  } as never)
  // The provider picker's own read answers "no such route" unless a case stubs a
  // provider, so the cases see the card as an older gateway draws it.
  vi.spyOn(api, 'getDecisionsProvider').mockRejectedValue(Object.assign(new Error('not found'), { status: 404 }))
  if (consent instanceof Error) {
    vi.spyOn(api, 'getDecisionsConsent').mockRejectedValue(consent)
  } else {
    // The short form forwards its OTHER fields too, not just the switch: a case
    // that stubs a recorded ceiling or a projected row list must not have it
    // silently replaced by the default the switch alone implies.
    const full =
      'permits' in consent
        ? (consent as DecisionsConsentData)
        : consentOf(consent.enabled, consent)
    vi.spyOn(api, 'getDecisionsConsent').mockResolvedValue(full)
  }
}

/**
 * The hosted provider configured and allowed, so the picker opens its entry and draws
 * the API key field inside it (`DecisionsHostedKeyField`).
 */
export const stubHostedProvider = (overrides: Record<string, unknown> = {}) =>
  vi.spyOn(api, 'getDecisionsProvider').mockResolvedValue({
    presets: [],
    active: 'jev',
    configured_endpoint: 'https://api.typesafe.ai/v1/systemone',
    loopback: false,
    hosted_permitted: true,
    local_permitted: true,
    sagemaker_available: true,
    sagemaker_permitted: true,
    ...overrides,
  } as never)

/** The note beside the main switch as it reads for an address that nothing holds: the lead,
 *  the list, *browser* (the line about the browser's switches, where it comes after the
 *  list) and what ends it. */
export const egressNote = (copy: Record<string, string>, local: boolean, browser = '') =>
  `${local ? copy.decisions_egress_local : copy.decisions_egress}${copy.decisions_egress_own}${copy.decisions_egress_others}${copy.decisions_egress_skills}${browser}` +
  `${local ? `${copy.decisions_egress_local_use} ` : ''}${copy.decisions_egress_stop}`
